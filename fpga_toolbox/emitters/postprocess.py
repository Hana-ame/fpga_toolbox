"""生成 TB 的后处理：`lint_off` 注入、波形 dump 注入、Verilator 运行脚本。

从原 ``emitters/orchestrator.py`` 拆出 —— 编排层（``emit_protocol_testbench``）
此前把「选模板」和「后处理 + 落盘」都堆在一个 477 行的函数里。这三件事对所有
协议**完全一致**（不依赖具体协议语义），拆到独立文件后：

  * 编排层专注「选哪个模板 + 三道闸门」；
  * 后处理集中在 ``postprocess.py``，新增协议无需改动。
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any, List, Optional, Tuple

from .pcie import _PCIE_GENS, _PCIE_LANES


def add_lint_off(tb_src: str) -> str:
    """在生成的 TB 里关掉 PINMISSING。

    DUT 常带有 TB 不关心的额外端口（调试口、test_mode、scan_en 等）。模板用
    `.*` 通配连接，只覆盖 TB 里声明了同名变量的端口，其余会触发 Verilator 的
    PINMISSING 警告——而 `emit` 的 run 脚本默认把 warning 当错误，构建直接
    "Exiting due to 1 warning(s)" 失败，工具却已返回 ok=True。
    """
    out = []
    in_header = False
    for line in tb_src.splitlines(keepends=True):
        out.append(line)
        if line.startswith("module tb_"):
            # module 头可能是单行 `module tb_x;`，也可能是多行参数化形式
            # （module 名后跟 #( ... );）——后者要等到 `);` 才结束。
            if line.rstrip().endswith(";"):
                in_header = False
                out.append(
                    "  // DUT 可能有 TB 不关心的额外端口（调试/测试/scan），\n"
                    "  // 显式连接覆盖不到会触发 PINMISSING，故显式关闭。\n"
                    "  /* verilator lint_off PINMISSING */\n"
                )
            else:
                in_header = True
        elif in_header and line.rstrip().endswith(";"):
            in_header = False
            out.append(
                "  // DUT 可能有 TB 不关心的额外端口（调试/测试/scan），\n"
                "  // 显式连接覆盖不到会触发 PINMISSING，故显式关闭。\n"
                "  /* verilator lint_off PINMISSING */\n"
            )
    return "".join(out)


def add_waveform_dump(tb_src: str, top_module: str) -> str:
    """给生成的 TB 在 initial 块最前面注入 $dumpfile / $dumpvars。

    为什么要用环境变量控制：波形是可选的（会让仿真慢、文件大），不该默认开启。
    但 TB 一旦编译成二进制，dump 目标就在运行期固定了——所以这里用
    `$value$plusargs` 从仿真命令行读 +WAVE / +WAVE_FILE，无需重新生成 TB。

    关键事实（实测）：Verilator 在**没有** `--trace` 时只打一条
    `-Info: $dumpvar ignored, as Verilated without --trace`，仿真照常
    PASS、exit 0，波形文件根本不存在。$dumpvars 写在 TB 里只是必要条件，
    run 脚本必须同时加 --trace（由 WAVE=1 控制），二者缺一不可。

    注入位置：第一个 `initial begin` 之后的第一行。此时 timescale/clk 已定义，
    且在任何激励之前开始记录，不会漏掉开头几个周期的信号。
    """
    snippet = (
        "    // ---- waveform dump (optional; enable with +WAVE on the sim command line) ----\n"
        '    if ($test$plusargs("WAVE")) begin\n'
        '      if ($value$plusargs("WAVE_FILE=%s", wave_path)) begin\n'
        '        $dumpfile(wave_path);\n'
        "      end else begin\n"
        '        $dumpfile("wave.vcd");\n'
        "      end\n"
        f"      $dumpvars(0, {top_module});\n"
        "    end\n"
    )
    # 在第一个 initial begin 之后插入
    marker = "  initial begin\n"
    idx = tb_src.find(marker)
    if idx < 0:
        return tb_src  # 模板形态变了：不静默破坏，保持原样
    insert_at = idx + len(marker)
    out = tb_src[:insert_at] + snippet + tb_src[insert_at:]

    # $value$plusargs 的目标必须是一个已声明的变量（Verilator 会报
    # "Can't find definition of variable: 'wave_path'" 直接拒绝编译——
    # 这是实际跑一遍才发现的）。声明放在 module 顶部、endmodule 之前。
    decl = '  string wave_path;\n'
    if decl not in out:
        close = out.rfind("endmodule")
        if close > 0:
            out = out[:close] + decl + out[close:]
    return out


def add_extra_clocks(tb_src: str, extra_clocks: List[Tuple[str, float]],
                     extra_resets: List[Tuple[str, bool]],
                     rst: str) -> Tuple[str, List[str]]:
    """给「多时钟域 DUT」的单协议 TB 补上其余时钟/复位，使其**不死锁**。

    背景（用户审计的第 4 条工程难点）：协议模板天生只有**一个**时钟
    `{clk}`，而真实 DUT 常常有 2~3 个时钟域（`pclk`/`aclk`/`user_clk`）。
    旧实现遇到多时钟直接拒绝生成（宁可显式失败也不产出死锁 TB）——这比
    静默 tie-off 好，但**用户拿到的是「工具不支持」而不是能跑的 TB**。

    真正的修法：模板仍然只有在**主时钟域**（协议所在域）跑激励，但其余
    时钟域必须被**真实驱动**——它们的时钟要翻转、复位要释放。这样：
      * 主域的逻辑照常被验证（激励不变，测试语义零回归）；
      * 其它域不是被 tie 死，而是空转等待：只要 DUT 的跨域逻辑不依赖这些
        域上的总线事务，仿真就能正常跑完而不是永久挂起；
      * 跨域握手若真的需要激励，用户能直接在这份 TB 上补（比从零写省事）。

    参数：
      extra_clocks: [(port_name, half_period_ns)]，非主时钟，各自周期可不同
                     （half_period 可为 float：200MHz 的真实半周期是 2.5ns，
                     `#2.5` 在 timescale 1ns/1ps 下合法，取整会名不副实）
                     （多时钟域的意义就在于频率不同，不能三份全 #5）。
      extra_resets: [(port_name, active_low)]，非主复位端口名**及其极性**。
                     极性必须逐个携带：DUT 里 `presetn`(active-low) 与
                     `user_rst`(active-high) 会**同时存在**。旧实现一律按
                     active-low 处理（声明 `= 0`、释放成 `= 1`），对
                     `user_rst` 恰好反相 —— 该域永远停在复位，DUT 内部
                     逻辑永不启动，而 TB 照常跑完、报 PASS。这是"看起来
                     通过、实际没验证"的假通过，比编译失败危险得多。
      rst:          主复位名，仅用于定位"释放"那一行的位置与缩进。

    返回 (改后的 TB 源码, 注入的诊断说明列表)。若模板形态变了导致无法安全
    注入，返回**原样源码 + 说明**，由调用方决定是否降级为拒绝——绝不静默
    产出一份「看起来支持多时钟、实际没接线」的 TB。
    """
    if not extra_clocks and not extra_resets:
        return tb_src, []
    notes: List[str] = []
    out = tb_src

    # ---- 1) 声明：主时钟那行 `logic clk = 0, rst = 0;` 之后追加声明 ----
    # 不能简单追加到 module 顶部：模板里 `int errs = 0;` 等声明位置不一，
    # 找一个**确定存在**的锚点更稳。用第一个 `always #`（时钟生成行）。
    _clk_gen = re.search(r"^([ \t]*)always\s+#", out, flags=re.M)
    if _clk_gen is None:
        return tb_src, [
            "multi-clock support SKIPPED: could not find the template's clock "
            "generator (`always #...`) to anchor the extra clock declarations; "
            "the emitted TB drives only the primary clock domain."
        ]

    decl_lines: List[str] = []
    # 额外时钟：logic <n> = 0;
    # 正则用 \Z 而非 $：Python 的 $ 也匹配「末尾换行符之前」的位置，
    # `clk\n` 能通过校验，随后注入的 `logic clk\n = 0;` 把声明劈成两行，
    # 后半行（` = 0;`）成为独立语句 —— 与审计 P0-4 同型的换行绕过。
    for _name, _half in extra_clocks:
        if not re.match(r"[A-Za-z_][A-Za-z0-9_$]*\Z", _name):
            return tb_src, [f"multi-clock support SKIPPED: invalid clock port name {_name!r}"]
        decl_lines.append(f"  logic {_name} = 0;")
    for _name, _alow in extra_resets:
        if not re.match(r"[A-Za-z_][A-Za-z0-9_$]*\Z", _name):
            return tb_src, [f"multi-clock support SKIPPED: invalid reset port name {_name!r}"]
        # 初始值 = "处于复位中"的合法电平：active-low 是 0，active-high 是 1。
        # 若这里不看极性，active-high 复位会被声明成 0（=已释放），后面又
        # "释放"成 1（=重新复位）—— 整份 TB 里该域从未真正复位过。
        _init = 0 if _alow else 1
        decl_lines.append(f"  logic {_name} = {_init};")

    # 2) 时钟翻转
    toggles: List[str] = []
    for _name, _half in extra_clocks:
        # 保留小数（200MHz -> #2.5），不要 int 掉；下限 0.5ns 防止退化成 #0
        _h = max(0.5, float(_half))
        _hs = f"{_h:g}"
        toggles.append(f"  always #{_hs} {_name} = ~{_name};")

    # **声明与翻转必须一次性插好、且声明在前**。分两次插在同一个 ins_at
    # 会让后插的翻转语句跑到先插的声明**之前**（第二次插入点把偏移推后），
    # 生成 `always #4 aclk = ~aclk;` 出现在 `logic aclk = 0;` 上方 ——
    # 编译报 `Can't find definition of variable: 'aclk'`。这个错误只在
    # 真跑一遍模板时才暴露，静读代码看不出来。
    ins_at = _clk_gen.start()
    block = "\n".join(decl_lines + toggles) + "\n"
    out = out[:ins_at] + block + out[ins_at:]
    notes.append(
        f"declared {len(extra_clocks)} extra clock(s) {[c[0] for c in extra_clocks]} "
        f"and {len(extra_resets)} extra reset(s) {extra_resets}"
    )
    notes.append(
        "extra clocks now toggle independently: "
        + ", ".join(f"{n} (half-period {max(0.5, float(h)):g}ns)" for n, h in extra_clocks)
    )

    # ---- 3) DUT 例化的端口连接 ----
    # 模板例化形如：
    #   {mod} dut (
    #     .{clk}({clk}), .{rst}({rst}), ...
    #   );
    # 需要把多余时钟/复位接进去，否则 Verilator 报 PINMISSING（或更糟：
    # DUT 内部这些端口悬空，域内逻辑行为未定义）。
    # 只认 `<TypeName> dut (` 形态，且 `dut` 后面紧跟 `(`。像
    # `dut u_dut_hack;` 这类以 dut 起头的**声明**不能误匹配。
    _inst = re.search(r"^([ \t]*)(\w+)\s+dut\s*\(\s*$", out, flags=re.M)
    if _inst is None:
        # 形态变了：回滚全部注入，宁可原样返回也不产出半接线 TB
        return tb_src, [
            "multi-clock support SKIPPED: could not locate the DUT instantiation "
            "(`<mod> dut (`), so the extra clocks cannot be connected; refusing to "
            "emit a TB that declares but does not wire them."
        ]
    # 找该例化的结束 `);`
    _open = out.index("(", _inst.start())
    _depth, _close = 0, -1
    for _i in range(_open, len(out)):
        if out[_i] == "(":
            _depth += 1
        elif out[_i] == ")":
            _depth -= 1
            if _depth == 0:
                _close = _i
                break
    if _close < 0:
        return tb_src, ["multi-clock support SKIPPED: unbalanced parentheses in DUT instantiation"]
    _body = out[_open + 1:_close]
    _conns = []
    for _name, _half in extra_clocks:
        _conns.append(f".{_name}({_name})")
    for _name, _alow in extra_resets:
        _conns.append(f".{_name}({_name})")
    # 已有连接以 `,` 结尾吗
    _stripped = _body.rstrip().rstrip(",")
    _new_body = _stripped + ", " + ", ".join(_conns) + "\n  "
    out = out[:_open + 1] + _new_body + out[_close:]
    notes.append(f"wired into DUT: {', '.join(_conns)}")

    # ---- 4) 复位释放：主复位释放那一行后面同步释放其余复位 ----
    # 模板形态：`  {rst} = 1;`（active-low 下语义是「释放」；极性改写在前
    # 一步已完成，所以这里只按**当前文本**里 rst 的那条赋值抄一份）。
    if extra_resets:
        _m = re.search(rf"^([ \t]*){re.escape(rst)}\s*=\s*([01])\s*;", out, flags=re.M)
        if _m is None:
            return tb_src, [
                "multi-clock support SKIPPED: could not find the primary reset "
                f"assignment (`{rst} = 0/1;`) to mirror onto the extra resets "
                f"{[n for n, _ in extra_resets]}; refusing to leave them stuck in reset."
            ]
        _indent = _m.group(1)
        # 插在**整行之后**：`_m.end()` 已经是 `;` 之后（正则含 `;`），
        # 再加 1 会跳过换行符、把镜像语句挤到同一行尾，生成
        # `presetn = 1;    aresetn = 1;` 之后又接上下一行 —— 实测形态
        # `presetn = 1;\n    presetn = 1;\n    aresetn = 1;` 里出现的
        # 重复与错位就来自这里。正确锚点是行尾换行处。
        _line_end = out.find("\n", _m.end())
        if _line_end < 0:
            _line_end = len(out)
        # **逐个按自己极性**写释放电平：active-low 释放 = 1，active-high = 0。
        # 直接抄主复位的字面值会在混合极性的 DUT 上把某个域永久钉在复位。
        _mirror = "".join(
            f"{_indent}{n} = {1 if _alow else 0};\n" for n, _alow in extra_resets)
        out = out[:_line_end + 1] + _mirror + out[_line_end + 1:]
        notes.append(
            "extra resets released together with "
            f"'{rst}': "
            + ", ".join(f"{n} -> {1 if alow else 0} "
                        f"({'active-low' if alow else 'active-high'})"
                        for n, alow in extra_resets))

    return out, notes


def _bash_path(p: Any) -> str:
    """把路径转成 **bash 脚本里可用**的形式（正斜杠）。

    生成的 run.sh 是 bash 脚本，在 WSL / git-bash / Linux 上执行。Windows 上
    `pathlib.Path` 产出反斜杠（`D:\\a\\proj\\sub.sv`），直接拼进脚本后：
      * 被 shlex.quote 包成单引号时不会破坏 shell 语法，但
      * **verilator/iverilog 不认 Windows 反斜杠路径**（它们按 POSIX 解析），
        报 `Cannot find file`。

    这与仓库里既有的跨平台教训同源（changelog/154 的 `.py` 转换器 WinError
    193、noexec /tmp）：**生成物是给目标平台用的，不能用宿主平台的路径表示**。
    """
    raw = str(p)
    # 只在看起来像 Windows 路径时转换，避免破坏含反斜杠的合法 POSIX 文件名
    if re.match(r"^[A-Za-z]:[\\/]", raw) or "\\" in raw:
        return raw.replace("\\", "/")
    return raw


def _emit_run_script(
    proto: str,
    mod: str,
    rtl_abs: Path,
    tb_abs: Path,
    *,
    pcie_suites: Optional[List[str]] = None,
    pcie_matrix: bool = False,
    extra_rtl_files: Optional[List[str]] = None,
    compile_args: Optional[List[str]] = None,
) -> str:
    """生成 suite 派发脚本。

    suite 列表必须与 TB 模板**实际支持的配置**一致：
    * TB 走 3x3 矩阵（DUT 声明了 GEN/LANES）时才是 9 个 suite，且必须把
      ``-GGEN`` / ``-GLANES`` 传给 verilator 才能覆盖参数；
    * TB 是固定配置时只有一个 suite，**不能**再传 ``-GGEN/-GLANES``——
      对没有该参数的设计跑 ``verilator -GGEN=3`` 会得到
      ``Parameters from the command line were not found in the design`` 并以
      非 0 退出，9 个「suite」全部是编译失败（旧 `sim.sh` 就踩过这个）。

    **多文件依赖闭包（真实工程）**：旧实现只把单个 `rtl_abs` 传给 verilator。
    真实项目里几乎没有单文件子模块 —— DUT 只要例化了子模块或 import package，
    生成的 `/tmp/.../run.sh` 就必然编译失败（`%Error: Cannot find file
    containing module ...`）。

    ``extra_rtl_files`` 来自 `resolve_deps` 的闭包 / `ProjectContext` 的文件集；
    ``compile_args`` 是宏与 include 目录（`-D`/`+define+`、`-I`/`+incdir+`）。
    两者都直接拼进 verilator 命令行，且在**目标文件之前**（参数顺序对
    verilator 无影响，但让日志先显示配置、便于排查）。
    """
    # top 必须等于 TB 文件里实际声明的 module 名。直接取 tb_abs.stem ——
    # 调用方保证文件名 == module 名（协议模板与桥接模板都遵守），这样桥接
    # TB（module 名是 tb_<mod>_bridge 而非 tb_<mod>_<proto>）也能正确驱动。
    # 旧实现用 f"tb_{mod}_{proto}" 硬算，桥接下会生成 --top-module tb_x_axi4
    # 而实际 module 是 tb_x_bridge，Verilator 报 "not found in design"。
    top = tb_abs.stem
    # **依赖闭包与编译参数**：拼成 shell 安全的参数串，插在目标文件之前。
    # 去重且排除 rtl_abs 自身（避免 verilator 报 duplicate module）。
    _rtl_self = str(rtl_abs)
    # 只做**非空**与去自身过滤，不要求文件此刻存在：emit 阶段调用方可能
    # 给的是即将写入沙箱的路径（copy_sandbox 之后再生成脚本）。存在性由
    # 调用方保证 —— 这里硬要求 is_file() 会把合法调用静默变成"只用单文件"，
    # 而那正是本次要修的缺陷（实测：`_extra` 被过滤空，命令退化成单文件）。
    _extra = [f for f in (extra_rtl_files or [])
              if f and str(f) != _rtl_self]
    _seen = set()
    _extra = [f for f in _extra if not (str(f) in _seen or _seen.add(str(f)))]
    # **顺序**：`_extra` 里可能含 package 定义，而 SystemVerilog 要求 package
    # 必须在 importer **之前**编译。DUT 自身是 importer，所以 extra 排在
    # rtl_abs 之前。实测：顺序反了会报
    # `%Error-PKGNODECL: Package/class 'apb_pkg' not found`。
    _extra_s = (" " + " ".join(shlex.quote(_bash_path(f)) for f in _extra)) if _extra else ""
    # 编译参数（宏/include）：原样拼接，调用方负责保证每个 token 已安全
    # （`ProjectContext.compile_args()` 输出的是 `-D`/值成对的形式）。
    _cargs = [str(a) for a in (compile_args or []) if str(a)]
    _cargs_s = (" " + " ".join(shlex.quote(a) for a in _cargs)) if _cargs else ""
    if proto == "pcie":
        names = list(pcie_suites or [])
        if not names:
            names = [f"pcie_g{g}x{n}" for g in _PCIE_GENS for n in _PCIE_LANES]
        cases: List[str] = []
        for sname in names:
            flags = ""
            if pcie_matrix:
                # suite 名形如 pcie_g4x16，直接解析出需要覆盖的参数值。
                mm = re.match(r"pcie_g(\d+)x(\d+)$", sname)
                if mm:
                    flags = f" -GGEN={mm.group(1)} -GLANES={mm.group(2)}"
            cases.append(
                f'  {sname}) run_one {sname} {top}{flags}{_cargs_s} '
                f'{_extra_s} {shlex.quote(_bash_path(rtl_abs))} '
                f'{shlex.quote(_bash_path(tb_abs))} ;;')
        all_s = " ".join(names)
    else:
        all_s = proto
        cases = [
            f'  {proto}) run_one {proto} {top}{_cargs_s} '
            f'{_extra_s} {shlex.quote(_bash_path(rtl_abs))} '
            f'{shlex.quote(_bash_path(tb_abs))} ;;']
    cases_s = "\n".join(cases)

    return f"""#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
VLT="${{VERILATOR:-verilator}}"

# 波形开关：WAVE=1 时给 verilator 加 --trace / --trace-fst，并让 TB 的
# $dumpfile 落到 WAVE_DIR（默认脚本目录）。
# 注意：Verilator 在没有 --trace 时**静默忽略** $dumpvars（只打一条 -Info），
# 仿真仍 PASS、exit 0，但波形文件不存在。所以 --trace 必须与 TB 里的
# $dumpfile/$dumpvars 配对，run_sim 再用 require_waveform 对产物做断言。
WAVE="${{WAVE:-0}}"
WAVE_FORMAT="${{WAVE_FORMAT:-vcd}}"
TRACE_FLAG=""
if [ "$WAVE" = "1" ]; then
  case "$WAVE_FORMAT" in
    fst) TRACE_FLAG="--trace-fst" ;;
    *)   TRACE_FLAG="--trace" ;;
  esac
fi

run_one() {{
  local name="$1"; shift
  local top="$1"; shift
  local out="$HERE/obj_$name"
  local bin="$out/V$top"
  # 波形开关变化必须重建：带 --trace / --trace-fst 与不带是三套二进制。
  # 复用旧 binary 会造成两种假成功：
  #   * 加了 WAVE=1 却没有波形（旧 binary 无 trace）
  #   * WAVE_FORMAT=fst 却产出 VCD 内容（旧 binary 是 --trace 编的）
  # 所以标记文件里记下**格式**，不只是"开没开"。
  #
  # want_tag 必须在 if/else **之外**声明：若放在某一支里，另一支根本不执行
  # 声明，而脚本用 `set -u`，之后 `printf '%s' "$want_tag"` 报
  # `unbound variable` 并以 rc=1 失败。实测踩坑：全新目录**首次**构建
  # （走 then 分支，binary 不存在）100% 失败；第二次运行 binary 已存在、
  # 走 else 分支反而正常 —— 这个反差把缺陷完全掩盖住了。
  local want_tag="off"
  if [ "$WAVE" = "1" ]; then want_tag="$WAVE_FORMAT"; fi
  local need_build=0
  if [ ! -x "$bin" ]; then
    need_build=1
  else
    for arg in "$@"; do
      if [ -f "$arg" ] && [ "$arg" -nt "$bin" ]; then
        need_build=1
      fi
    done
    local have_tag=""
    if [ -f "$out/.wave_mode" ]; then have_tag="$(cat "$out/.wave_mode" 2>/dev/null || true)"; fi
    if [ "$want_tag" != "$have_tag" ]; then
      need_build=1
    fi
  fi
  echo "== sim: $name (top=$top) =="
  if [ "$need_build" -eq 1 ]; then
    rm -rf "$out"
    # --timescale 1ns/1ps：TB 头部写了 `timescale，但大量真实 RTL 把它交给
    # 编译选项、文件里不写。Verilator 5.x 对「部分模块有 timescale、部分没有」
    # 报 TIMESCALEMOD，并在默认配置下当 error 处理（"Exiting due to N
    # warning(s)"），于是一个完全合法的 DUT 直接构建失败 —— 实测无 timescale
    # 的 APB 从机 emit 返回 ok=True 但 run 脚本 rc!=0。
    # 这里用 --timescale 统一给**所有**模块同一个 timescale（与 tb_emitter 的
    # COMPILE_ARGS 口径一致），比 -Wno-TIMESCALEMOD 更正确：既不压制告警，
    # 又让 DUT 的时间单位真正确定下来。
    "$VLT" --binary --build-jobs 4 $TRACE_FLAG --timescale 1ns/1ps -Wno-UNUSED -Wno-UNUSEDSIGNAL -Wno-DECLFILENAME -Wno-PINMISSING --top-module "$top" -Mdir "$out" "$@" >/dev/null
    printf '%s' "$want_tag" > "$out/.wave_mode"
  fi
  if [ "$WAVE" = "1" ]; then
    # +WAVE 让 TB 里的 $dumpvars 真正执行；+WAVE_FILE 指定落盘路径。
    # 只用环境变量不生效：TB 读的是 plusargs，不是 env。
    local wave_file="${{WAVE_DIR:-$HERE}}/wave_${{name}}.${{WAVE_FORMAT:-vcd}}"
    "$bin" +WAVE "+WAVE_FILE=$wave_file"
  else
    "$bin"
  fi
}}

case "${{1:-all}}" in
{cases_s}
  all)
    for s in {all_s}; do
      bash "$0" "$s"
    done
    ;;
  *) echo "Unknown suite: $1" >&2; exit 2 ;;
esac
"""


def _emit_icarus_script(
    proto: str,
    mod: str,
    rtl_abs: Path,
    tb_abs: Path,
    *,
    pcie_suites: Optional[List[str]] = None,
    pcie_matrix: bool = False,
    extra_rtl_files: Optional[List[str]] = None,
    compile_args: Optional[List[str]] = None,
) -> str:
    """生成 Icarus Verilog（iverilog + vvp）派发脚本，**必须带 -g2012**。

    为什么要有这个：协议模板大量使用 SystemVerilog（``logic`` / ``always_comb`` /
    ``typedef enum``），而 Icarus 默认按 Verilog-2005 解析，实测报
    ``Net data type requires SystemVerilog`` —— emit ok=True 但 iverilog rc!=0。
    ``-g2012`` 启用 SystemVerilog-2012，零额外依赖即可编译。

    与 Verilator 脚本（``_emit_run_script``）的差异：
      * 不产波形（Icarus 的 vvp dump 需要 TB 自己写 $dumpfile，模板未写），故
        无 WAVE / WAVE_FORMAT 逻辑，避免"假波形"假成功；
      * 编译产物是 ``.vvp``，由 ``vvp`` 解释执行（不是 binary）；
      * suite 仍按 Verilator 口径（pcie 走 g/LANES 参数），保持 run_sim 调用方
        无需感知后端差异。
    """
    top = tb_abs.stem
    if proto == "pcie":
        # pcie 且 pcie_suites 为空时必须回退到 9 组合矩阵，否则 names 为空 ->
        # `all)` 分支空循环、脚本 exit 0 却**一个仿真都没跑**（静默假通过）。
        # 与 _emit_run_script 的回退口径保持一致。
        names = list(pcie_suites or [])
        if not names:
            names = [f"pcie_g{g}x{n}" for g in _PCIE_GENS for n in _PCIE_LANES]
    else:
        names = [proto]
    # 依赖闭包与编译参数（同 _emit_run_script 的理由：单文件脚本在真实项目里
    # 必然编译失败）。iverilog 的宏/include 用 `-D` / `-I` 形式。
    _self = str(rtl_abs)
    _extra = [f for f in (extra_rtl_files or []) if f and str(f) != _self]
    _seen_f: set = set()
    _extra = [f for f in _extra if not (str(f) in _seen_f or _seen_f.add(str(f)))]
    _extra_s = (" " + " ".join(shlex.quote(_bash_path(f)) for f in _extra)) if _extra else ""
    # 调用方给的 compile_args 可能是 verilator 形式（+define+/+incdir+）；
    # iverilog 只认 `-D`/`-I`，必须转换，否则宏**静默不生效**。
    _cargs: List[str] = []
    for _a in (compile_args or []):
        _a = str(_a)
        if _a.startswith("+define+"):
            _cargs.extend(["-D", _a[len("+define+"):]])
        elif _a.startswith("+incdir+"):
            _cargs.extend(["-I", _a[len("+incdir+"):]])
        elif _a:
            _cargs.append(_a)
    _cargs_s = (" " + " ".join(shlex.quote(a) for a in _cargs)) if _cargs else ""
    cases: List[str] = []
    for sname in names:
        flags = ""
        if proto == "pcie" and pcie_matrix:
            mm = re.match(r"pcie_g(\d+)x(\d+)$", sname)
            if mm:
                # iverilog 用 `-P<top>.<param>=<val>` 覆盖 parameter；`-G<param>=`
                # 是 **Verilator** 语法，iverilog 会直接报
                # `invalid option -- 'G'` 并 exit 1（实测确认），整条脚本必然失败。
                flags = (f" -P{top}.GEN={mm.group(1)}"
                         f" -P{top}.LANES={mm.group(2)}")
        # 路径用 shlex.quote 而不是双引号：双引号内 `$`、反引号、`\` 仍会被 bash
        # 展开。实测路径 `/tmp/a$b"x` 生成 `"/tmp/a$b"x/dut.sv"`，`$b` 会被展开
        # （bash 注入面）。shlex.quote 产出单引号安全形式。
        cases.append(
            f'  {sname}) run_one {sname} {top}{_cargs_s} '
            f'{_extra_s} {shlex.quote(_bash_path(rtl_abs))} '
            f'{shlex.quote(_bash_path(tb_abs))}{flags} ;;')
    cases_s = "\n".join(cases)
    all_s = " ".join(names)

    return f"""#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
# -g2012 启用 SystemVerilog-2012：协议模板用 logic / always_comb / typedef enum，
# Icarus 默认 Verilog-2005 解析会报 "Net data type requires SystemVerilog"。
IVL="${{IVERILOG:-iverilog}}"
VVP="${{VVP:-vvp}}"

run_one() {{
  local name="$1"; shift
  local top="$1"; shift
  local out="$HERE/ivobj_$name"
  mkdir -p "$out"
  echo "== sim: $name (top=$top, iverilog -g2012) =="
  "$IVL" -g2012 -o "$out/$top.vvp" "$@" >/dev/null
  "$VVP" "$out/$top.vvp"
}}

case "${{1:-all}}" in
{cases_s}
  all)
    for s in {all_s}; do
      bash "$0" "$s"
    done
    ;;
  *) echo "Unknown suite: $1" >&2; exit 2 ;;
esac
"""

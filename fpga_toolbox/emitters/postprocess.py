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
from typing import Any, List, Optional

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

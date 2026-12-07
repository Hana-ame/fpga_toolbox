"""Yosys 有界形式验证（sat -prove-asserts）+ 反例导出。

从 `eda_campaign.py` 拆出（P0-2）。
"""

from __future__ import annotations

import re
from shlex import quote as shlex_quote
from typing import Any, Dict, List, Optional

from ..core.types import err_result, ok_result
from .cex import parse_counterexample_vcd
from .parsers import yosys_frontend_error_hint
from .yosys import _safe_yosys_top

# 带千分位逗号的数字模式（真实 VCS/DC 日志常写 `10,000`）。若只写 (\d+)，
# `delivered=10,000` 会被截成 10，导致**静默错判通过**。


# **代码审查 F-12（P2）**：这里**不能**加 `@_requires_tool("yosys")`。
# `parse_formal_result` 是纯文本解析（输入是日志字符串），本身不需要 yosys。
# 误加装饰器会让 zero-EDA 环境下把它从 Layer 4 覆盖率分母里排除 ——
# 于是「解析器有没有被测到」变成不可见。真正需要 yosys 的只是采集日志那一步。
def parse_formal_result(log_text: str) -> Dict[str, Any]:
    """解析 Yosys ``sat -prove-asserts`` 的输出，判定断言是否被证明。

    **为什么必须解析文本而不是看 returncode**：实测 Yosys 0.33 在断言被证伪时
    依然 ``returncode == 0``（打印 ``SAT proof finished - model found: FAIL!``
    后正常退出）。任何以退出码为准的门禁都会把「断言被推翻」静默判成通过 ——
    这正是本项目要拦的 anti-false-pass 场景。

    判定口径：
      * 日志出现 ``no model found: SUCCESS`` -> 该 assert 被证明；
      * 日志出现 ``model found: FAIL``      -> 找到反例，断言被推翻（E080）；
      * 两者都没有                        -> 无法判定，fail-closed（E081）。
    """
    text = log_text or ""
    data: Dict[str, Any] = {
        "proved": [],
        "falsified": [],
        "undetermined": False,
        "asserts_total": 0,
    }
    diags: List[Dict[str, Any]] = []

    # `-seq <depth>` 会把每个 assert 复制成 depth 份（每步一份），所以直接数
    # "Import proof for assert" 行会得到 depth × 真实条数。实测 2 条 assert 在
    # depth=4 下出现 8 行。用**去重后的 assert 名**还原源码里的真实条数
    # （`$formal$file:line$N_CHECK` 在每一步都相同），否则用户会看到
    # "asserts_total: 20" 而以为自己的 RTL 里有 20 条断言。
    _imported = re.findall(r"Import proof for assert: (.+?)(?:\s+when\b|$)", text)
    _unique = []
    for _name in _imported:
        _n = _name.strip()
        if _n and _n not in _unique:
            _unique.append(_n)
    data["asserts_total"] = len(_unique)
    data["assert_proof_instances"] = len(_imported)

    proved = re.findall(r"no model found: SUCCESS", text)
    falsified = re.findall(r"model found: FAIL", text)

    if falsified:
        data["falsified"] = [f"SAT counterexample #{i+1}"
                             for i in range(len(falsified))]
        diags.append({
            "severity": "ERROR", "code": "E080", "path": "formal.assert",
            "message": (f"{len(falsified)} assertion(s) could not be proven - "
                        "a counterexample model was found. Yosys still exits 0 "
                        "here, so this MUST be reported from the log, not the "
                        "return code."),
        })
        return err_result("run_formal", "Formal proof failed: assertion(s) falsified.",
                          diagnostics=diags, data=data)

    if proved:
        # 关键：Yosys 在**电路里根本没有 assert** 时也会打印
        # `no model found: SUCCESS!`（无可证伪之物 = 空洞真）。
        # 若不校验 asserts_total，一个没有任何断言的 RTL 会「通过形式验证」——
        # 这正是「验证了 0 条性质」被当成「设计正确」的反例，必须拦掉。
        if data["asserts_total"] == 0:
            data["undetermined"] = True
            data["vacuous_success"] = True
            diags.append({
                "severity": "ERROR", "code": "E081", "path": "formal.assert",
                "message": ("Yosys reported SUCCESS but the design contains no "
                            "assert statements - this is a vacuous proof "
                            "(nothing was verified). Add SVA asserts; verifying "
                            "zero properties is not a pass."),
            })
            return err_result(
                "run_formal",
                "Vacuous formal success: no assert statement was found in the RTL.",
                diagnostics=diags, data=data)
        data["proved"] = [f"assert #{i+1}" for i in range(len(proved))]
        return ok_result("run_formal", data, diagnostics=diags)

    # 既没有 SUCCESS 也没有 FAIL：没跑到断言 / Yosys 前端就挂了 -> fail-closed
    data["undetermined"] = True
    diags.append({
        "severity": "ERROR", "code": "E081", "path": "formal.assert",
        "message": ("Could not determine the proof outcome (no SUCCESS/FAIL "
                    "marker in the Yosys log). Treat as failure - a formal "
                    "gate must never pass by absence of evidence."),
    })
    return err_result("run_formal", "Formal proof outcome undetermined.",
                      diagnostics=diags, data=data)

def tool_run_formal(
    rtl_file: str,
    top: str = "",
    timeout: int = 180,
    depth: int = 20,
    dump_cex: bool = True,
) -> Dict[str, Any]:
    """对含 SVA ``assert`` 的 RTL 跑 Yosys **有界**形式验证（bounded model check）。

    P1「形式化验证」的落地：**不依赖 SymbiYosys/sby**（本机未安装），直接用
    Yosys 内建的 ``sat`` pass。流程：

        read_verilog -formal -sv <file>
        prep -top <top>     # 处理完 always/process
        async2sync          # 异步复位等转为同步
        sat -seq <depth> -set-init-zero -prove-asserts

    这里有两个曾经踩过的坑，都会让时序断言**静默失效**：

    1) 缺 ``-seq``：``sat -prove-asserts`` 默认只检查**单个时间步**。纯组合
       断言能用，但任何依赖寄存器的性质（计数器不溢出、握手互斥等）都会因为
       ``ERROR: Failed to import cell $dff/$sdff to SAT database`` 而无法判定 ——
       工具对时序设计事实上完全无效，却只报「undetermined」，看不出是能力缺失。
       实测：一个自增计数器，``cnt <= 3``（假）与 ``cnt <= 15``（真）都返回 E081。

    2) 缺 ``-set-init-zero``：``sat -seq`` 默认把寄存器初值当作**任意值**，等价于
       从不可达状态开始检查。实测一个真不变量「计数器 0→1→2→3→0 循环，永不超过 3」
       在 ``-seq 10`` 下报 FAIL（假失败），因为模型可以把 cnt 初始化为 12 之类
       的不可达值。加 ``-set-init-zero`` 后正确返回 SUCCESS。

    **这是有界验证，不是完备证明**：结论只在最初 ``depth`` 个周期内成立。实测
    8 位自增计数器上的 ``assert cnt != 200``（要到第 201 周期才翻转）在
    ``depth=10`` 和 ``depth=50`` 下都报 SUCCESS —— 那是**漏报**，靠加深 ``depth``
    到 210 才抓到。所以结果里显式带 ``bounded: True`` 与 ``depth``，并在通过时
    给出 W064 提示用户这不是全时序证明。

    关键：Yosys 在断言被证伪时**退出码仍为 0**，所以这里用 parse_formal_result
    解析日志判定，绝不看 returncode（否则等于把 E080 静默放过）。

    不含任何 ``assert`` 的 RTL 会得到 E081（无法判定），这是刻意 fail-closed：
    「没有断言可证」不等于「设计正确」。
    """
    import shutil as _sh
    import tempfile as _tempfile
    from pathlib import Path as _P

    if _sh.which("yosys") is None:
        return err_result(
            "run_formal",
            "Yosys is not installed (or not on PATH); it is required for the "
            "built-in formal (sat) backend.",
            diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.yosys",
                          "message": "yosys not found on PATH"}],
        )
    p = _P(rtl_file)
    if not p.is_file():
        if not str(rtl_file or "").strip():
            return err_result(
                "run_formal",
                "rtl_file is empty: provide the path to the RTL (.v/.sv) file.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": "rtl_file", "message": "rtl_file is empty."}],
            )
        return err_result(
            "run_formal",
            f"RTL file not found: {rtl_file}",
            diagnostics=[{"severity": "ERROR", "code": "E010", "path": rtl_file,
                          "message": "The RTL path does not exist or is not a file."}],
        )

    # depth 必须先做边界校验，否则会走进两条**错误的**静默路径：
    #   depth == 0  -> `sat -seq 0` 退化成组合模式，时序设计导入 $sdff 失败；
    #   depth < 0   -> Yosys 直接跳过 SAT pass，却仍打印
    #                  "no model found: SUCCESS!" —— 于是 E081 把它当「RTL 里没有
    #                  assert」报出来，把一个非法的**参数**说成是用户 RTL 的问题。
    try:
        depth = int(depth)
    except (TypeError, ValueError):
        return err_result(
            "run_formal",
            f"depth must be a positive integer, got {depth!r}.",
            diagnostics=[{"severity": "ERROR", "code": "E010",
                          "path": "formal.depth",
                          "message": f"depth is not an integer ({depth!r})."}],
        )
    if depth < 1:
        return err_result(
            "run_formal",
            f"depth must be >= 1 (got {depth}): the bounded model check unrolls "
            "the design that many cycles. depth=0 degenerates to a single-step "
            "combinational check (sequential assertions then fail to import DFFs), "
            "and a negative depth makes Yosys skip the SAT pass entirely while "
            "still printing a vacuous SUCCESS marker.",
            diagnostics=[{"severity": "ERROR", "code": "E010", "path": "formal.depth",
                          "message": f"depth must be >= 1, got {depth}."}],
        )
    safe_top = _safe_yosys_top(top)
    if safe_top is None:
        return err_result(
            "run_formal",
            f"Invalid 'top' module name {top!r}: it is injected into a Yosys "
            "`-p` script, so only a strict SV identifier is allowed "
            "(letters/digits/_/$, not starting with a digit).",
            diagnostics=[{"severity": "ERROR", "code": "E026",
                          "path": "formal.top",
                          "message": "top is not a strict SV identifier"}],
        )
    # 层次化设计必须 flatten，否则 SAT 直接报错退出。实测一个 child+top 的两模块
    # 文件（断言在 child 里）：裸 `prep` 会选中**两个**模块，
    #   ERROR: Only one module must be selected for the SAT pass! (selected: child and top)
    # 日志里既无 SUCCESS 也无 FAIL，于是被归成 E081「无法判定」——而默认 top=""
    # （让 Yosys 自动推断）恰恰是最常见的调用方式，等于多模块文件默认无法验证。
    #
    # `prep` 不能省：它才是把 always/assert 展开成 $assert 单元的 pass。实测
    # 只用 `hierarchy -top fv; flatten; async2sync; sat ...`（漏掉 prep）会把一个
    # **恒真**的组合断言 `y == (a & b)` 判成 FAIL（假反例），因为断言进程还是
    # always 块形态，sat 看不到 $assert。加上 prep 后正确返回 SUCCESS。
    # （prep 与 flatten 的先后顺序本身在单模块下无影响，两者都验证过。）
    if safe_top:
        top_arg = f"hierarchy -top {safe_top}; prep; flatten;"
    else:
        top_arg = "hierarchy -auto-top; prep; flatten;"
    # 反例导出（P1-1）：`-dump_vcd <path>` 让 Yosys 在证伪时把 SAT 模型写成 VCD。
    # **`-show-all` 不能省** —— 实测不加它时 VCD 里只有 #0 和 #1 两拍，整条反例
    # 时间线被截断（信息量还不如不给）。这是实现本功能时实际踩到的坑。
    # 临时目录用 ExitStack 登记，保证**任何**出口（正常返回 / 超时 / 中途抛异常）
    # 都会清理。旧实现靠两处手写 `_sh.rmtree`（正常 + 超时），但 `parse_formal_result`
    # / `parse_counterexample_vcd` 若抛异常，mkdtemp 建的目录就永久泄漏 —— 反例 VCD
    # 可能很大，长跑进程会慢慢堆积。ExitStack 把清理绑定到作用域，漏不掉。
    import contextlib
    with contextlib.ExitStack() as _cleanup:
        _cex_dir = _tempfile.mkdtemp(prefix="fpga_cex_")
        _cleanup.callback(_sh.rmtree, _cex_dir, True)
        _cex_path = _P(_cex_dir) / "counterexample.vcd"
        _sat_cmd = f"sat -seq {depth} -set-init-zero -prove-asserts"
        if dump_cex:
            _sat_cmd += f" -dump_vcd {shlex_quote(str(_cex_path))} -show-all"
        script = (f"read_verilog -formal -sv {shlex_quote(str(p))}; "
                  f"{top_arg} async2sync; {_sat_cmd}")

        import subprocess
        try:
            proc = subprocess.run(
                ["yosys", "-p", script],
                capture_output=True, text=True, timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            return err_result(
                "run_formal",
                f"Formal proof timed out after {timeout}s.",
                diagnostics=[{"severity": "ERROR", "code": "E052",
                              "path": "formal.assert", "message": "yosys sat timed out"}],
            )

        log = (proc.stdout or "") + "\n" + (proc.stderr or "")
        res = parse_formal_result(log)
        data = res.get("data") or {}
        data["yosys_returncode"] = proc.returncode
        data["rtl_file"] = str(p.resolve())

        # ---- 反例闭环（P1-1）：证伪时把 SAT 模型解成「首个违规拍」快照 ----
        # 这是 run_formal 与 diagnose_waveform 之间的桥：过去用户拿到 E080 只知
        # 「有反例」却要自己再跑一遍 Yosys 找波形；现在直接把违规拍和进入该拍前的
        # 信号取值给出，可读性从「一行 ERROR」变成「哪一拍、哪些信号是什么值」。
        _cex: Optional[Dict[str, Any]] = None
        if dump_cex and _cex_path.is_file() and _cex_path.stat().st_size > 0:
            _cex = parse_counterexample_vcd(_cex_path)
            _cex["vcd_path"] = None  # 临时目录已删，不返回失效路径
            data["counterexample"] = _cex
            _vt = _cex.get("violation_time")
            if _vt is not None and res.get("ok") is False:
                # 把违规拍写进 E080 的消息里，让「只看 diagnostics 的调用方」
                # 也能立刻知道是哪一拍炸的。
                for _d in res.get("diagnostics") or []:
                    if _d.get("code") == "E080":
                        _d["message"] += (f" First violation at cycle t={_vt}; "
                                          f"counterexample snapshot attached under "
                                          f"data.counterexample.")
        # （临时目录的 rmtree 由 ExitStack 在 with 块结束时执行，正常/异常都覆盖）
        if top:
            data["top"] = top
        # 明确标注「有界」：结论只在最初 depth 个周期内成立，不是全时序证明。
        # 不带这个字段就是在暗示用户「已完备证明」，而实测 assert cnt != 200 在
        # depth=10/50 下都报 SUCCESS（漏报），depth=210 才抓到。
        data["bounded"] = True
        data["depth"] = depth
        out = dict(res)
        out["data"] = data
        # 前端错误（语法/找不到 assert 模块）即便解析出 SUCCESS 也要 fail-closed
        if proc.returncode != 0 and res.get("ok"):
            # 错误消息可操作性：把 Yosys stderr 里的确切原因（行号 + 原因）带出来，
            # 而不是只回 "see log"（调用方拿不到 log）。三处工具共用提取逻辑。
            _hint = yosys_frontend_error_hint(getattr(proc, "stderr", "") or "")
            return err_result(
                "run_formal",
                f"Yosys exited {proc.returncode} (front-end error).{_hint}",
                diagnostics=[{"severity": "ERROR", "code": "E072", "path": "formal.assert",
                              "message": (f"Yosys exited non-zero ({proc.returncode})."
                                          + _hint)}],
                data=data,
            )
        # 通过时补一条 W064：避免「跑通了形式验证」被读成「设计已被完整证明」。
        if out.get("ok"):
            diags = list(out.get("diagnostics") or [])
            diags.append({
                "severity": "WARNING", "code": "W064", "path": "formal.depth",
                "message": (f"Bounded model check passed for the first {depth} cycle(s) only; "
                            "this is NOT a complete temporal proof. A property whose FIRST "
                            f"violation happens after cycle {depth} is silently reported as "
                            "passing. Measured: with depth=20 an 8-bit free-running counter's "
                            "`assert cnt != 19` (first violated at cycle 20) already passes "
                            "undetected, while depth=160 costs well under a second on the "
                            "same design. Raise depth to at least one full rollover of every "
                            "counter in the design (e.g. 2**W cycles for a W-bit counter) if "
                            "such properties are in scope."),
            })
            out["diagnostics"] = diags
        return out

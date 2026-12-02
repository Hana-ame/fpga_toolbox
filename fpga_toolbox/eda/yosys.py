"""Yosys 综合 lint（可执行侧，需 Yosys 二进制）。

从 `eda_campaign.py` 拆出（P0-2）。与 `parsers` 分工：那边只解析日志，
这边真的跑 `yosys -p ... proc; opt; stat; check` 并判定 latch/组合环。
"""

from __future__ import annotations

import re
from pathlib import Path
from shlex import quote as shlex_quote
from typing import Any, Dict, Optional

from ..core.types import err_result
from .parsers import parse_yosys_lint, yosys_frontend_error_hint

# 带千分位逗号的数字模式（真实 VCS/DC 日志常写 `10,000`）。若只写 (\d+)，
# `delivered=10,000` 会被截成 10，导致**静默错判通过**。


# 严格的 SystemVerilog 标识符：只允许字母/数字/下划线/$，且不能以数字开头。
# 为什么必须这么严：`top` 会被**直接拼进** `yosys -p "<script>"`。Yosys 的 -p
# 脚本用 `;` 分隔命令，所以 `top="dut; write_verilog /tmp/x"` 会把后面的命令
# 当成独立 Yosys 命令执行 —— **实测可通过 run_yosys_lint 写出任意文件并返回
# ok=True**。这不是理论风险。（注：Yosys 0.33 没有 `!cmd` shell 转义，所以
# 这里是「任意 Yosys 命令 / 任意文件写」，不是 shell 执行；但危害同样严重。）
_SV_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


# **不应加 `@_requires_tool("yosys")`**（由 scripts/check_requires_tool.py 检出）：
# 这是一个纯正则校验（防 Yosys 脚本注入），不启动任何子进程。
# 安全相关的校验函数尤其必须被测试覆盖 —— 把它移出覆盖率分母是反效果。
def _safe_yosys_top(top: str) -> Optional[str]:
    """校验并返回可用于 Yosys 脚本的 top 名；非法返回 None。

    空字符串返回 ""（表示「未指定」，调用方按无 top 处理）。
    """
    t = (top or "").strip()
    if not t:
        return ""
    return t if _SV_IDENT_RE.match(t) else None

def tool_run_yosys_lint(
    rtl_file: str,
    timeout: int = 120,
    top: str = "",
) -> Dict[str, Any]:
    """对 RTL 跑 Yosys 综合（含 latch/组合环检测）并过 lint 门禁。

    P2「可综合性与 Lint 门禁」的**可执行**侧：不止解析日志，直接对 RTL 跑
    ``yosys -p 'read_verilog -sv ...; hierarchy -check; proc; opt; stat; check'``，
    再用 parse_yosys_lint 判定。推断出 Latch（E070）或组合环（E071）即 fail-closed。

    ``top`` 可选 —— 给了就 ``hierarchy -top``；不给则由 Yosys 自动推断顶层。
    需要本机装 Yosys（``shutil.which('yosys')``），缺失给 E020 指明。
    """
    import shutil as _sh
    if _sh.which("yosys") is None:
        return err_result(
            "run_yosys_lint",
            "Yosys is not installed (or not on PATH); it is required to run the "
            "synthesis lint gate.",
            diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.yosys",
                          "message": "yosys not found on PATH"}],
        )
    p = Path(rtl_file)
    if not p.is_file():
        if not str(rtl_file or "").strip():
            return err_result(
                "run_yosys_lint",
                "rtl_file is empty: provide the path to the RTL (.v/.sv) file.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": "rtl_file", "message": "rtl_file is empty."}],
            )
        return err_result(
            "run_yosys_lint",
            f"RTL file not found: {rtl_file}",
            diagnostics=[{"severity": "ERROR", "code": "E010", "path": rtl_file,
                          "message": "The RTL path does not exist or is not a file."}],
        )

    import subprocess
    safe_top = _safe_yosys_top(top)
    if safe_top is None:
        return err_result(
            "run_yosys_lint",
            f"Invalid 'top' module name {top!r}: it is injected into a Yosys "
            "`-p` script, so only a strict SV identifier is allowed "
            "(letters/digits/_/$, not starting with a digit). ';' and other "
            "script metacharacters would let it run additional Yosys commands.",
            diagnostics=[{"severity": "ERROR", "code": "E026",
                          "path": "yosys.top",
                          "message": "top is not a strict SV identifier"}],
        )
    top_cmd = f"hierarchy -check -top {safe_top};" if safe_top else "hierarchy -check;"
    script = (f"read_verilog -sv {shlex_quote(str(p))}; "
              f"{top_cmd} proc; opt; stat; check")
    try:
        proc = subprocess.run(
            ["yosys", "-p", script],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        return err_result(
            "run_yosys_lint",
            f"Yosys synthesis lint timed out after {timeout}s.",
            diagnostics=[{"severity": "ERROR", "code": "E052",
                          "path": "yosys.lint", "message": "yosys run timed out"}],
        )
    log = (proc.stdout or "") + "\n" + (proc.stderr or "")
    res = parse_yosys_lint(log)
    data = res.get("data") or {}
    data["yosys_returncode"] = proc.returncode
    # 合成前端报错（语法错等）也要 fail-closed —— 那是「没综合成」，不能算通过。
    if proc.returncode != 0 and res.get("ok"):
        # 错误消息可操作性：从 log 里提取确切的 Yosys 报错行（见 parsers 的
        # yosys_frontend_error_hint）。"see log" 对调用方没有信息量 —— 它拿不到
        # 当时的 stderr。
        _hint = yosys_frontend_error_hint(proc.stderr or "")
        return err_result(
            "run_yosys_lint",
            f"Yosys exited {proc.returncode} (synthesis front-end error).{_hint}",
            diagnostics=list(res.get("diagnostics") or []) + [{
                "severity": "ERROR", "code": "E072", "path": "yosys.lint",
                "message": (f"Yosys exited non-zero ({proc.returncode})." + _hint),
            }],
            data=data,
        )
    out = dict(res)
    out["data"] = data
    return out

"""兼容 shim：`self_auditor` 的实现已移至 `fpga_toolbox.validation.self_auditor`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.self_auditor"]` 换成实现模块对象本身，`import fpga_toolbox.self_auditor
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.self_auditor import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.validation.self_auditor`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/self_auditor.py ...`），sys.path[0] 是
# fpga_toolbox/ 而非 repo root，下面的 fpga_toolbox.* import 会 ModuleNotFoundError
# （CI 实测）。故在任何 fpga_toolbox import 之前先把 repo root 插进 sys.path。
# 这必须位于顶部 import 之前，故本文件顶部 import 触发 E402 —— 由 pyproject 的
# per-file-ignores 针对本 shim 显式豁免（与 tests/* 豁免 E501 同一机制）。
from __future__ import annotations  # noqa: E402

import sys as _sys  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

from fpga_toolbox._compat_shim import _coverage_exempt, install_alias  # noqa: E402
from fpga_toolbox.validation.self_auditor import *  # noqa: F401,F403,E402
from fpga_toolbox.validation.self_auditor import (
    _REAL_LOG,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Path,  # noqa: F401
    _check_a1,  # noqa: F401
    _check_a2,  # noqa: F401
    _check_a3,  # noqa: F401
    _check_a4,  # noqa: F401
    _check_a5,  # noqa: F401
    _check_a6,  # noqa: F401
    _check_a7,  # noqa: F401
    _check_a8,  # noqa: F401
    _check_a9,  # noqa: F401
    _check_a10,  # noqa: F401
    _check_a11,  # noqa: F401
    _check_a12,  # noqa: F401
    annotations,  # noqa: F401
    err_result,  # noqa: F401
    ok_result,  # noqa: F401
    probe_eda_env,  # noqa: F401
    re,  # noqa: F401
    sys,  # noqa: F401
    tempfile,  # noqa: F401
    tool_audit_harness,  # noqa: F401
    tool_copy_sandbox,  # noqa: F401
    tool_emit_testbench,  # noqa: F401
    tool_lint_tb,  # noqa: F401
    tool_normalize_sim_result,  # noqa: F401
    tool_render_visual_report,  # noqa: F401
    tool_run_mutation,  # noqa: F401
    tool_run_sim,  # noqa: F401
    verify_suite_identities,  # noqa: F401
)

install_alias("fpga_toolbox.self_auditor", "fpga_toolbox.validation.self_auditor")



@_coverage_exempt
def _cli() -> int:
    """`python fpga_toolbox/self_auditor.py ...`：委派给实现的 __main__（保留条件分支）。"""
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.validation.self_auditor")
    return 0


if __name__ == "__main__":
    _cli()

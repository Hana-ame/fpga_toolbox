"""兼容 shim：`result_normalizer` 的实现已移至 `fpga_toolbox.report.result_normalizer`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.result_normalizer"]` 换成实现模块对象本身，`import fpga_toolbox.result_normalizer
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.result_normalizer import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.report.result_normalizer`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/result_normalizer.py ...`），sys.path[0] 是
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
from fpga_toolbox.report.result_normalizer import *  # noqa: F401,F403,E402
from fpga_toolbox.report.result_normalizer import (
    _ANSI_ESCAPE_RE,  # noqa: F401
    _ENGINE_VER_RE,  # noqa: F401
    _JUNIT_ROOTS,  # noqa: F401
    _SIM_ERROR_PATTERNS,  # noqa: F401
    _SIM_FATAL_PATTERNS,  # noqa: F401
    _STATUS_MAP,  # noqa: F401
    _SUITE_SUMMARY_RE,  # noqa: F401
    _SVA_ERR_RE,  # noqa: F401
    _SVA_HBEAT_RE,  # noqa: F401
    _UVM_ERROR_LINE_RE,  # noqa: F401
    _UVM_SUMMARY_COUNT_RE,  # noqa: F401
    ET,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Tuple,  # noqa: F401
    _detect_engine,  # noqa: F401
    _from_json,  # noqa: F401
    _from_xml,  # noqa: F401
    _norm_completed,  # noqa: F401
    _norm_status,  # noqa: F401
    _parse_verilator_checks,  # noqa: F401
    _scan_native_sim_errors,  # noqa: F401
    annotations,  # noqa: F401
    datetime,  # noqa: F401
    err_result,  # noqa: F401
    json,  # noqa: F401
    ok_result,  # noqa: F401
    re,  # noqa: F401
    timezone,  # noqa: F401
    tool_normalize_sim_result,  # noqa: F401
    verify_suite_identities,  # noqa: F401
)

install_alias("fpga_toolbox.result_normalizer", "fpga_toolbox.report.result_normalizer")



@_coverage_exempt
def _cli() -> int:
    """`python fpga_toolbox/result_normalizer.py ...`：委派给实现的 __main__（保留条件分支）。"""
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.report.result_normalizer")
    return 0


if __name__ == "__main__":
    _cli()

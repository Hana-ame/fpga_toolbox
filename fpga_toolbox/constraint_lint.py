"""兼容 shim：`constraint_lint` 的实现已移至 `fpga_toolbox.rtl.constraint_lint`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.constraint_lint"]` 换成实现模块对象本身，`import fpga_toolbox.constraint_lint
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.constraint_lint import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.rtl.constraint_lint`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/constraint_lint.py ...`），sys.path[0] 是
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
from fpga_toolbox.rtl.constraint_lint import *  # noqa: F401,F403,E402
from fpga_toolbox.rtl.constraint_lint import (
    _CMD_TOKEN_RE,  # noqa: F401
    _COMMENT_RE,  # noqa: F401
    _CONSTRAINT_SUFFIXES,  # noqa: F401
    _GET_RE,  # noqa: F401
    _LINE_SPLIT_RE,  # noqa: F401
    _NUMERIC_SWITCHES,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Set,  # noqa: F401
    Tuple,  # noqa: F401
    _all_switches,  # noqa: F401
    _check_broad_false_path,  # noqa: F401
    _closest,  # noqa: F401
    _collect_constraint_files,  # noqa: F401
    _command_name,  # noqa: F401
    _join_continuations,  # noqa: F401
    _objects_of,  # noqa: F401
    _rtl_clock_names,  # noqa: F401
    _rtl_port_names,  # noqa: F401
    _strip_comments,  # noqa: F401
    _switch_value,  # noqa: F401
    annotations,  # noqa: F401
    err_result,  # noqa: F401
    ok_result,  # noqa: F401
    re,  # noqa: F401
    scan_constraint_file,  # noqa: F401
    tool_lint_constraints,  # noqa: F401
)

install_alias("fpga_toolbox.constraint_lint", "fpga_toolbox.rtl.constraint_lint")



@_coverage_exempt
def _cli() -> int:
    """`python fpga_toolbox/constraint_lint.py ...`：委派给实现的 __main__（保留条件分支）。"""
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.rtl.constraint_lint")
    return 0


if __name__ == "__main__":
    _cli()

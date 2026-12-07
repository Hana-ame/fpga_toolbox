"""兼容 shim：`coverage_gate` 的实现已移至 `fpga_toolbox.validation.coverage_gate`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.coverage_gate"]` 换成实现模块对象本身，`import fpga_toolbox.coverage_gate
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.coverage_gate import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.coverage_gate`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.validation.coverage_gate import *  # noqa: F401,F403
from fpga_toolbox.validation.coverage_gate import (
    _FILE_KEY_RE,  # noqa: F401
    _LINE_KEY_RE,  # noqa: F401
    _PAGE_KIND_RE,  # noqa: F401
    _POINT_RE,  # noqa: F401
    _QUOTE_POINT_RE,  # noqa: F401
    _SUMMARY_RE,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    _parse_coverage_dat,  # noqa: F401
    _parse_coverage_text,  # noqa: F401
    annotations,  # noqa: F401
    check_coverage_floor,  # noqa: F401
    err_result,  # noqa: F401
    extract_covered_lines,  # noqa: F401
    ok_result,  # noqa: F401
    re,  # noqa: F401
    shutil,  # noqa: F401
    tool_coverage_gate,  # noqa: F401
)

install_alias("fpga_toolbox.coverage_gate", "fpga_toolbox.validation.coverage_gate")


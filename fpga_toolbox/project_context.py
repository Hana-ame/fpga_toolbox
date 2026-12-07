"""兼容 shim：`project_context` 的实现已移至 `fpga_toolbox.rtl.project_context`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.project_context"]` 换成实现模块对象本身，`import fpga_toolbox.project_context
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.project_context import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.project_context`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.rtl.project_context import *  # noqa: F401,F403
from fpga_toolbox.rtl.project_context import (
    _MAX_NEST_DEPTH,  # noqa: F401
    _OPT_PREFIXES,  # noqa: F401
    RTL_SUFFIXES,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    ProjectContext,  # noqa: F401
    Tuple,  # noqa: F401
    _glob,  # noqa: F401
    annotations,  # noqa: F401
    dataclass,  # noqa: F401
    field,  # noqa: F401
    re,  # noqa: F401
)

install_alias("fpga_toolbox.project_context", "fpga_toolbox.rtl.project_context")


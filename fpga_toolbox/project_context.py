"""兼容 shim：`project_context` 的实现已移至 `fpga_toolbox.rtl.project_context`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.project_context"]` 换成实现模块对象本身，`import fpga_toolbox.project_context
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.project_context import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.project_context`。
"""

from __future__ import annotations

from fpga_toolbox.rtl.project_context import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.rtl.project_context import annotations  # noqa: F401
from fpga_toolbox.rtl.project_context import _glob  # noqa: F401
from fpga_toolbox.rtl.project_context import re  # noqa: F401
from fpga_toolbox.rtl.project_context import dataclass  # noqa: F401
from fpga_toolbox.rtl.project_context import field  # noqa: F401
from fpga_toolbox.rtl.project_context import Path  # noqa: F401
from fpga_toolbox.rtl.project_context import Any  # noqa: F401
from fpga_toolbox.rtl.project_context import Dict  # noqa: F401
from fpga_toolbox.rtl.project_context import List  # noqa: F401
from fpga_toolbox.rtl.project_context import Optional  # noqa: F401
from fpga_toolbox.rtl.project_context import Tuple  # noqa: F401
from fpga_toolbox.rtl.project_context import RTL_SUFFIXES  # noqa: F401
from fpga_toolbox.rtl.project_context import _OPT_PREFIXES  # noqa: F401
from fpga_toolbox.rtl.project_context import _MAX_NEST_DEPTH  # noqa: F401
from fpga_toolbox.rtl.project_context import ProjectContext  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.project_context", "fpga_toolbox.rtl.project_context")

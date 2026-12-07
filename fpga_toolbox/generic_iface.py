"""兼容 shim：`generic_iface` 的实现已移至 `fpga_toolbox.rtl.generic_iface`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.generic_iface"]` 换成实现模块对象本身，`import fpga_toolbox.generic_iface
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.generic_iface import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.generic_iface`。
"""

from __future__ import annotations

from fpga_toolbox.rtl.generic_iface import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.rtl.generic_iface import annotations  # noqa: F401
from fpga_toolbox.rtl.generic_iface import re  # noqa: F401
from fpga_toolbox.rtl.generic_iface import dataclass  # noqa: F401
from fpga_toolbox.rtl.generic_iface import field  # noqa: F401
from fpga_toolbox.rtl.generic_iface import Any  # noqa: F401
from fpga_toolbox.rtl.generic_iface import Dict  # noqa: F401
from fpga_toolbox.rtl.generic_iface import List  # noqa: F401
from fpga_toolbox.rtl.generic_iface import Optional  # noqa: F401
from fpga_toolbox.rtl.generic_iface import Sequence  # noqa: F401
from fpga_toolbox.rtl.generic_iface import Set  # noqa: F401
from fpga_toolbox.rtl.generic_iface import Tuple  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _DIR_SUFFIX_RE  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _VALID_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _READY_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _HANDSHAKE_DATA_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _MEM_EN_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _MEM_ADDR_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _MEM_WDATA_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _MEM_RDATA_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _MEM_REN_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _CTRL_START_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _CTRL_STATUS_TOKENS  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _CFG_PREFIX_RE  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _norm  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _tokens  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _tail_match  # noqa: F401
from fpga_toolbox.rtl.generic_iface import GenericInterface  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _drive_hint  # noqa: F401
from fpga_toolbox.rtl.generic_iface import _is_cfg_port  # noqa: F401
from fpga_toolbox.rtl.generic_iface import classify_generic  # noqa: F401
from fpga_toolbox.rtl.generic_iface import summarize_unanchored  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.generic_iface", "fpga_toolbox.rtl.generic_iface")

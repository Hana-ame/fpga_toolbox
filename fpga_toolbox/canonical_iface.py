"""兼容 shim：`canonical_iface` 的实现已移至 `fpga_toolbox.rtl.canonical_iface`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.canonical_iface"]` 换成实现模块对象本身，`import fpga_toolbox.canonical_iface
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.canonical_iface import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.canonical_iface`。
"""

from __future__ import annotations

from fpga_toolbox.rtl.canonical_iface import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.rtl.canonical_iface import annotations  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import re  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import dataclass  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import field  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import Any  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import Dict  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import List  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import Optional  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import Sequence  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import Tuple  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _DIR_WORDS  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _POLARITY_WORDS  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _CAMEL_RE  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import tokenize_port_name  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _strip_trailing_dir  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _match_suffix  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import CanonSignal  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import CanonInterface  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _BIND_PRIORITY  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import bind_order  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _sig  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import CANONICAL_INTERFACES  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import BoundSignal  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import BoundInterface  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _filter_group_tokens  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _tokens_ok  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _preference  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import _spelling_index  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import bind_protocol  # noqa: F401
from fpga_toolbox.rtl.canonical_iface import interface_score  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.canonical_iface", "fpga_toolbox.rtl.canonical_iface")

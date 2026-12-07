"""兼容 shim：`vendor_stub` 的实现已移至 `fpga_toolbox.rtl.vendor_stub`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.vendor_stub"]` 换成实现模块对象本身，`import fpga_toolbox.vendor_stub
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.vendor_stub import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.vendor_stub`。
"""

from __future__ import annotations

from fpga_toolbox.rtl.vendor_stub import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.rtl.vendor_stub import annotations  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import re  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import dataclass  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import field  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import Any  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import Dict  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import List  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import Optional  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import Set  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import Tuple  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import STUB_BANNER  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import STUB_BANNER_BEHAVIORAL  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import STUB_BANNER_FROM_VHDL  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import StubPort  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import StubModule  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import _INST_RE  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import _NAMED_CONN_RE  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import _strip_comments_and_strings  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import _parse_params  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import infer_signal_usage  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import _NUM_LITERAL_RE  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import _idents  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import _VERILOG_KEYWORDS  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import infer_stubs  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import _infer_direction  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import stubs_from_vhdl_entities  # noqa: F401
from fpga_toolbox.rtl.vendor_stub import render_stub_files  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.vendor_stub", "fpga_toolbox.rtl.vendor_stub")

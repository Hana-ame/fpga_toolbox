"""兼容 shim：`vhdl_parser` 的实现已移至 `fpga_toolbox.rtl.vhdl_parser`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.vhdl_parser"]` 换成实现模块对象本身，`import fpga_toolbox.vhdl_parser
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.vhdl_parser import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.vhdl_parser`。
"""

from __future__ import annotations

from fpga_toolbox.rtl.vhdl_parser import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.rtl.vhdl_parser import annotations  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import re  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import dataclass  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import field  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import Path  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import Any  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import Dict  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import List  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import Optional  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import Tuple  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import eval_int_expr  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import VHDL_EXTS  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _ENTITY_RE  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _END_ENTITY_RE  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _ARCH_RE  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _GENERIC_RE  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _PORT_RE  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _DIR_MAP  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import VhdlPort  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import VhdlEntity  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _balanced_paren  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _strip_vhdl_comments  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import vhdl_type_width  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _VHDL_EXPR_OK_RE  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _eval_vhdl_int  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _parse_generics  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _split_top_level  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import _parse_ports  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import parse_vhdl_file  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import parse_vhdl_text  # noqa: F401
from fpga_toolbox.rtl.vhdl_parser import vhdl_ports_as_verilog  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.vhdl_parser", "fpga_toolbox.rtl.vhdl_parser")

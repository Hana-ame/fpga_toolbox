"""兼容 shim：`vhdl_parser` 的实现已移至 `fpga_toolbox.rtl.vhdl_parser`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.vhdl_parser"]` 换成实现模块对象本身，`import fpga_toolbox.vhdl_parser
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.vhdl_parser import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.vhdl_parser`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.rtl.vhdl_parser import *  # noqa: F401,F403
from fpga_toolbox.rtl.vhdl_parser import (
    _ARCH_RE,  # noqa: F401
    _DIR_MAP,  # noqa: F401
    _END_ENTITY_RE,  # noqa: F401
    _ENTITY_RE,  # noqa: F401
    _GENERIC_RE,  # noqa: F401
    _PORT_RE,  # noqa: F401
    _VHDL_EXPR_OK_RE,  # noqa: F401
    VHDL_EXTS,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Tuple,  # noqa: F401
    VhdlEntity,  # noqa: F401
    VhdlPort,  # noqa: F401
    _balanced_paren,  # noqa: F401
    _eval_vhdl_int,  # noqa: F401
    _parse_generics,  # noqa: F401
    _parse_ports,  # noqa: F401
    _split_top_level,  # noqa: F401
    _strip_vhdl_comments,  # noqa: F401
    annotations,  # noqa: F401
    dataclass,  # noqa: F401
    eval_int_expr,  # noqa: F401
    field,  # noqa: F401
    parse_vhdl_file,  # noqa: F401
    parse_vhdl_text,  # noqa: F401
    re,  # noqa: F401
    vhdl_ports_as_verilog,  # noqa: F401
    vhdl_type_width,  # noqa: F401
)

install_alias("fpga_toolbox.vhdl_parser", "fpga_toolbox.rtl.vhdl_parser")


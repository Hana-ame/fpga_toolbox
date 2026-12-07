"""兼容 shim：`canonical_iface` 的实现已移至 `fpga_toolbox.rtl.canonical_iface`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.canonical_iface"]` 换成实现模块对象本身，`import fpga_toolbox.canonical_iface
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.canonical_iface import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.canonical_iface`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.rtl.canonical_iface import *  # noqa: F401,F403
from fpga_toolbox.rtl.canonical_iface import (
    _BIND_PRIORITY,  # noqa: F401
    _CAMEL_RE,  # noqa: F401
    _DIR_WORDS,  # noqa: F401
    _POLARITY_WORDS,  # noqa: F401
    CANONICAL_INTERFACES,  # noqa: F401
    Any,  # noqa: F401
    BoundInterface,  # noqa: F401
    BoundSignal,  # noqa: F401
    CanonInterface,  # noqa: F401
    CanonSignal,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Sequence,  # noqa: F401
    Tuple,  # noqa: F401
    _filter_group_tokens,  # noqa: F401
    _match_suffix,  # noqa: F401
    _preference,  # noqa: F401
    _sig,  # noqa: F401
    _spelling_index,  # noqa: F401
    _strip_trailing_dir,  # noqa: F401
    _tokens_ok,  # noqa: F401
    annotations,  # noqa: F401
    bind_order,  # noqa: F401
    bind_protocol,  # noqa: F401
    dataclass,  # noqa: F401
    field,  # noqa: F401
    interface_score,  # noqa: F401
    re,  # noqa: F401
    tokenize_port_name,  # noqa: F401
)

install_alias("fpga_toolbox.canonical_iface", "fpga_toolbox.rtl.canonical_iface")


"""兼容 shim：`generic_iface` 的实现已移至 `fpga_toolbox.rtl.generic_iface`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.generic_iface"]` 换成实现模块对象本身，`import fpga_toolbox.generic_iface
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.generic_iface import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.rtl.generic_iface`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/generic_iface.py ...`），sys.path[0] 是
# fpga_toolbox/ 而非 repo root，下面的 fpga_toolbox.* import 会 ModuleNotFoundError
# （CI 实测）。故在任何 fpga_toolbox import 之前先把 repo root 插进 sys.path。
# 这必须位于顶部 import 之前，故本文件顶部 import 触发 E402 —— 由 pyproject 的
# per-file-ignores 针对本 shim 显式豁免（与 tests/* 豁免 E501 同一机制）。
from __future__ import annotations  # noqa: E402

import sys as _sys  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

from fpga_toolbox._compat_shim import install_alias  # noqa: E402
from fpga_toolbox.rtl.generic_iface import *  # noqa: F401,F403,E402
from fpga_toolbox.rtl.generic_iface import (
    _CFG_PREFIX_RE,  # noqa: F401
    _CTRL_START_TOKENS,  # noqa: F401
    _CTRL_STATUS_TOKENS,  # noqa: F401
    _DIR_SUFFIX_RE,  # noqa: F401
    _HANDSHAKE_DATA_TOKENS,  # noqa: F401
    _MEM_ADDR_TOKENS,  # noqa: F401
    _MEM_EN_TOKENS,  # noqa: F401
    _MEM_RDATA_TOKENS,  # noqa: F401
    _MEM_REN_TOKENS,  # noqa: F401
    _MEM_WDATA_TOKENS,  # noqa: F401
    _READY_TOKENS,  # noqa: F401
    _VALID_TOKENS,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    GenericInterface,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Sequence,  # noqa: F401
    Set,  # noqa: F401
    Tuple,  # noqa: F401
    _drive_hint,  # noqa: F401
    _is_cfg_port,  # noqa: F401
    _norm,  # noqa: F401
    _tail_match,  # noqa: F401
    _tokens,  # noqa: F401
    annotations,  # noqa: F401
    classify_generic,  # noqa: F401
    dataclass,  # noqa: F401
    field,  # noqa: F401
    re,  # noqa: F401
    summarize_unanchored,  # noqa: F401
)

install_alias("fpga_toolbox.generic_iface", "fpga_toolbox.rtl.generic_iface")


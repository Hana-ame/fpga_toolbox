"""兼容 shim：`vendor_stub` 的实现已移至 `fpga_toolbox.rtl.vendor_stub`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.vendor_stub"]` 换成实现模块对象本身，`import fpga_toolbox.vendor_stub
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.vendor_stub import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.rtl.vendor_stub`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/vendor_stub.py ...`），sys.path[0] 是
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
from fpga_toolbox.rtl.vendor_stub import *  # noqa: F401,F403,E402
from fpga_toolbox.rtl.vendor_stub import (
    _INST_RE,  # noqa: F401
    _NAMED_CONN_RE,  # noqa: F401
    _NUM_LITERAL_RE,  # noqa: F401
    _VERILOG_KEYWORDS,  # noqa: F401
    STUB_BANNER,  # noqa: F401
    STUB_BANNER_BEHAVIORAL,  # noqa: F401
    STUB_BANNER_FROM_VHDL,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Set,  # noqa: F401
    StubModule,  # noqa: F401
    StubPort,  # noqa: F401
    Tuple,  # noqa: F401
    _idents,  # noqa: F401
    _infer_direction,  # noqa: F401
    _parse_params,  # noqa: F401
    _strip_comments_and_strings,  # noqa: F401
    annotations,  # noqa: F401
    dataclass,  # noqa: F401
    field,  # noqa: F401
    infer_signal_usage,  # noqa: F401
    infer_stubs,  # noqa: F401
    re,  # noqa: F401
    render_stub_files,  # noqa: F401
    stubs_from_vhdl_entities,  # noqa: F401
)

install_alias("fpga_toolbox.vendor_stub", "fpga_toolbox.rtl.vendor_stub")


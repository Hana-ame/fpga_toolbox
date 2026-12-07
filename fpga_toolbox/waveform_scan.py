"""兼容 shim：`waveform_scan` 的实现已移至 `fpga_toolbox.report.waveform_scan`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.waveform_scan"]` 换成实现模块对象本身，`import fpga_toolbox.waveform_scan
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.waveform_scan import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.report.waveform_scan`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/waveform_scan.py ...`），sys.path[0] 是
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
from fpga_toolbox.report.waveform_scan import *  # noqa: F401,F403,E402
from fpga_toolbox.report.waveform_scan import (
    _AXI_CHANNELS,  # noqa: F401
    _AXIS_VALID,  # noqa: F401
    _ENDDEF_RE,  # noqa: F401
    _HS_KIND_CACHE,  # noqa: F401
    _MAX_TRANSITIONS_PER_SIGNAL,  # noqa: F401
    _READY_OF,  # noqa: F401
    _RESET_ACTIVE_HIGH,  # noqa: F401
    _RESET_ACTIVE_LOW,  # noqa: F401
    _RESET_NAME_CACHE,  # noqa: F401
    _SCOPE_RE,  # noqa: F401
    _TIME_RE,  # noqa: F401
    _UPSCOPE_RE,  # noqa: F401
    _VALUE_CHANGE,  # noqa: F401
    _VAR_RE,  # noqa: F401
    _VECTOR_CHANGE,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Tuple,  # noqa: F401
    _detect_format,  # noqa: F401
    _find_ahb_deadlocks,  # noqa: F401
    _find_apb_deadlocks,  # noqa: F401
    _find_handshake_deadlocks,  # noqa: F401
    _find_protocol_transactions,  # noqa: F401
    _is_reset_name,  # noqa: F401
    _is_unknown,  # noqa: F401
    _ready_of,  # noqa: F401
    _scan,  # noqa: F401
    _value_at,  # noqa: F401
    annotations,  # noqa: F401
    gzip,  # noqa: F401
    re,  # noqa: F401
)

install_alias("fpga_toolbox.waveform_scan", "fpga_toolbox.report.waveform_scan")


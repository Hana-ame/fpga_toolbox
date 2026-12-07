"""兼容 shim：`waveform_diag` 的实现已移至 `fpga_toolbox.report.waveform_diag`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.waveform_diag"]` 换成实现模块对象本身，`import fpga_toolbox.waveform_diag
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.waveform_diag import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.report.waveform_diag`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/waveform_diag.py ...`），sys.path[0] 是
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
from fpga_toolbox.report.waveform_diag import *  # noqa: F401,F403,E402
from fpga_toolbox.report.waveform_diag import (
    _ENV_CONVERTER,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Tuple,  # noqa: F401
    _convert_to_vcd,  # noqa: F401
    _detect_format,  # noqa: F401
    _find_ahb_deadlocks,  # noqa: F401
    _find_apb_deadlocks,  # noqa: F401
    _find_converter,  # noqa: F401
    _find_handshake_deadlocks,  # noqa: F401
    _find_protocol_transactions,  # noqa: F401
    _ready_of,  # noqa: F401
    _render_signal_slice,  # noqa: F401
    _scan,  # noqa: F401
    annotations,  # noqa: F401
    diagnose_waveform,  # noqa: F401
    err_result,  # noqa: F401
    ok_result,  # noqa: F401
    os,  # noqa: F401
    shutil,  # noqa: F401
    subprocess,  # noqa: F401
    sys,  # noqa: F401
    tempfile,  # noqa: F401
    tool_diagnose_waveform,  # noqa: F401
)

install_alias("fpga_toolbox.waveform_diag", "fpga_toolbox.report.waveform_diag")


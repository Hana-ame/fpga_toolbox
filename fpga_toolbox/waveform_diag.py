"""兼容 shim：`waveform_diag` 的实现已移至 `fpga_toolbox.report.waveform_diag`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.waveform_diag"]` 换成实现模块对象本身，`import fpga_toolbox.waveform_diag
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.waveform_diag import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.report.waveform_diag`。
"""

from __future__ import annotations

from fpga_toolbox.report.waveform_diag import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.report.waveform_diag import annotations  # noqa: F401
from fpga_toolbox.report.waveform_diag import os  # noqa: F401
from fpga_toolbox.report.waveform_diag import shutil  # noqa: F401
from fpga_toolbox.report.waveform_diag import subprocess  # noqa: F401
from fpga_toolbox.report.waveform_diag import sys  # noqa: F401
from fpga_toolbox.report.waveform_diag import tempfile  # noqa: F401
from fpga_toolbox.report.waveform_diag import Path  # noqa: F401
from fpga_toolbox.report.waveform_diag import Any  # noqa: F401
from fpga_toolbox.report.waveform_diag import Dict  # noqa: F401
from fpga_toolbox.report.waveform_diag import List  # noqa: F401
from fpga_toolbox.report.waveform_diag import Optional  # noqa: F401
from fpga_toolbox.report.waveform_diag import Tuple  # noqa: F401
from fpga_toolbox.report.waveform_diag import err_result  # noqa: F401
from fpga_toolbox.report.waveform_diag import ok_result  # noqa: F401
from fpga_toolbox.report.waveform_diag import _detect_format  # noqa: F401
from fpga_toolbox.report.waveform_diag import _find_ahb_deadlocks  # noqa: F401
from fpga_toolbox.report.waveform_diag import _find_apb_deadlocks  # noqa: F401
from fpga_toolbox.report.waveform_diag import _find_handshake_deadlocks  # noqa: F401
from fpga_toolbox.report.waveform_diag import _find_protocol_transactions  # noqa: F401
from fpga_toolbox.report.waveform_diag import _ready_of  # noqa: F401
from fpga_toolbox.report.waveform_diag import _scan  # noqa: F401
from fpga_toolbox.report.waveform_diag import _render_signal_slice  # noqa: F401
from fpga_toolbox.report.waveform_diag import _ENV_CONVERTER  # noqa: F401
from fpga_toolbox.report.waveform_diag import _find_converter  # noqa: F401
from fpga_toolbox.report.waveform_diag import _convert_to_vcd  # noqa: F401
from fpga_toolbox.report.waveform_diag import diagnose_waveform  # noqa: F401
from fpga_toolbox.report.waveform_diag import tool_diagnose_waveform  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.waveform_diag", "fpga_toolbox.report.waveform_diag")

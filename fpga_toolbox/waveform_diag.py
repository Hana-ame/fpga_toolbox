"""兼容转发 shim：真实实现已移至 `fpga_toolbox.report.waveform_diag`。

见 `fpga_toolbox.report.__init__` 的说明。本文件**只做转发**，让全库既有的
`from fpga_toolbox.waveform_diag import ...`（含测试直接 import 私有名）**零改动**仍工作。
新代码请直接 import `fpga_toolbox.report.waveform_diag`。
"""

from fpga_toolbox.report.waveform_diag import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字（如 waveform_diag
# 命名空间里也有 _ready_of），但既有调用方会直接 import 它们，故按实现文件顶层
# 绑定的**全部**名字（def/class/常量/import 进来的）显式 re-export。AST 枚举，勿手改。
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

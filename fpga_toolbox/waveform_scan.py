"""兼容转发 shim：真实实现已移至 `fpga_toolbox.report.waveform_scan`。

见 `fpga_toolbox.report.__init__` 的说明。本文件**只做转发**，让全库既有的
`from fpga_toolbox.waveform_scan import ...`（含测试直接 import 私有名）**零改动**仍工作。
新代码请直接 import `fpga_toolbox.report.waveform_scan`。
"""

from fpga_toolbox.report.waveform_scan import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字（如 waveform_diag
# 命名空间里也有 _ready_of），但既有调用方会直接 import 它们，故按实现文件顶层
# 绑定的**全部**名字（def/class/常量/import 进来的）显式 re-export。AST 枚举，勿手改。
from fpga_toolbox.report.waveform_scan import annotations  # noqa: F401
from fpga_toolbox.report.waveform_scan import gzip  # noqa: F401
from fpga_toolbox.report.waveform_scan import re  # noqa: F401
from fpga_toolbox.report.waveform_scan import Path  # noqa: F401
from fpga_toolbox.report.waveform_scan import Any  # noqa: F401
from fpga_toolbox.report.waveform_scan import Dict  # noqa: F401
from fpga_toolbox.report.waveform_scan import List  # noqa: F401
from fpga_toolbox.report.waveform_scan import Optional  # noqa: F401
from fpga_toolbox.report.waveform_scan import Tuple  # noqa: F401
from fpga_toolbox.report.waveform_scan import _VAR_RE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _SCOPE_RE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _UPSCOPE_RE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _ENDDEF_RE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _VALUE_CHANGE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _VECTOR_CHANGE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _TIME_RE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _is_unknown  # noqa: F401
from fpga_toolbox.report.waveform_scan import _RESET_ACTIVE_LOW  # noqa: F401
from fpga_toolbox.report.waveform_scan import _RESET_ACTIVE_HIGH  # noqa: F401
from fpga_toolbox.report.waveform_scan import _RESET_NAME_CACHE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _HS_KIND_CACHE  # noqa: F401
from fpga_toolbox.report.waveform_scan import _is_reset_name  # noqa: F401
from fpga_toolbox.report.waveform_scan import _READY_OF  # noqa: F401
from fpga_toolbox.report.waveform_scan import _ready_of  # noqa: F401
from fpga_toolbox.report.waveform_scan import _detect_format  # noqa: F401
from fpga_toolbox.report.waveform_scan import _MAX_TRANSITIONS_PER_SIGNAL  # noqa: F401
from fpga_toolbox.report.waveform_scan import _scan  # noqa: F401
from fpga_toolbox.report.waveform_scan import _value_at  # noqa: F401
from fpga_toolbox.report.waveform_scan import _find_handshake_deadlocks  # noqa: F401
from fpga_toolbox.report.waveform_scan import _AXI_CHANNELS  # noqa: F401
from fpga_toolbox.report.waveform_scan import _AXIS_VALID  # noqa: F401
from fpga_toolbox.report.waveform_scan import _find_protocol_transactions  # noqa: F401
from fpga_toolbox.report.waveform_scan import _find_apb_deadlocks  # noqa: F401
from fpga_toolbox.report.waveform_scan import _find_ahb_deadlocks  # noqa: F401

"""兼容 shim：`waveform_scan` 的实现已移至 `fpga_toolbox.report.waveform_scan`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.waveform_scan"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.waveform_scan as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.waveform_scan import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.report.waveform_scan`。
"""

from __future__ import annotations

from fpga_toolbox.report.waveform_scan import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.waveform_scan import <私有名>` 在别名替换前后都能解析。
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

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.waveform_scan", "fpga_toolbox.report.waveform_scan")

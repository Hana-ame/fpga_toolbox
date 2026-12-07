"""兼容转发 shim：真实实现已移至 `fpga_toolbox.report.result_normalizer`。

见 `fpga_toolbox.report.__init__` 的说明。本文件**只做转发**，让全库既有的
`from fpga_toolbox.result_normalizer import ...`（含测试直接 import 私有名）**零改动**仍工作。
新代码请直接 import `fpga_toolbox.report.result_normalizer`。
"""

from fpga_toolbox.report.result_normalizer import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字（如 waveform_diag
# 命名空间里也有 _ready_of），但既有调用方会直接 import 它们，故按实现文件顶层
# 绑定的**全部**名字（def/class/常量/import 进来的）显式 re-export。AST 枚举，勿手改。
from fpga_toolbox.report.result_normalizer import annotations  # noqa: F401
from fpga_toolbox.report.result_normalizer import json  # noqa: F401
from fpga_toolbox.report.result_normalizer import re  # noqa: F401
from fpga_toolbox.report.result_normalizer import ET  # noqa: F401
from fpga_toolbox.report.result_normalizer import datetime  # noqa: F401
from fpga_toolbox.report.result_normalizer import timezone  # noqa: F401
from fpga_toolbox.report.result_normalizer import Path  # noqa: F401
from fpga_toolbox.report.result_normalizer import Any  # noqa: F401
from fpga_toolbox.report.result_normalizer import Dict  # noqa: F401
from fpga_toolbox.report.result_normalizer import List  # noqa: F401
from fpga_toolbox.report.result_normalizer import Optional  # noqa: F401
from fpga_toolbox.report.result_normalizer import Tuple  # noqa: F401
from fpga_toolbox.report.result_normalizer import err_result  # noqa: F401
from fpga_toolbox.report.result_normalizer import ok_result  # noqa: F401
from fpga_toolbox.report.result_normalizer import verify_suite_identities  # noqa: F401
from fpga_toolbox.report.result_normalizer import _SVA_ERR_RE  # noqa: F401
from fpga_toolbox.report.result_normalizer import _SVA_HBEAT_RE  # noqa: F401
from fpga_toolbox.report.result_normalizer import _SUITE_SUMMARY_RE  # noqa: F401
from fpga_toolbox.report.result_normalizer import _STATUS_MAP  # noqa: F401
from fpga_toolbox.report.result_normalizer import _norm_status  # noqa: F401
from fpga_toolbox.report.result_normalizer import _norm_completed  # noqa: F401
from fpga_toolbox.report.result_normalizer import _JUNIT_ROOTS  # noqa: F401
from fpga_toolbox.report.result_normalizer import _from_xml  # noqa: F401
from fpga_toolbox.report.result_normalizer import _from_json  # noqa: F401
from fpga_toolbox.report.result_normalizer import _ENGINE_VER_RE  # noqa: F401
from fpga_toolbox.report.result_normalizer import _detect_engine  # noqa: F401
from fpga_toolbox.report.result_normalizer import _SIM_ERROR_PATTERNS  # noqa: F401
from fpga_toolbox.report.result_normalizer import _ANSI_ESCAPE_RE  # noqa: F401
from fpga_toolbox.report.result_normalizer import _UVM_ERROR_LINE_RE  # noqa: F401
from fpga_toolbox.report.result_normalizer import _UVM_SUMMARY_COUNT_RE  # noqa: F401
from fpga_toolbox.report.result_normalizer import _SIM_FATAL_PATTERNS  # noqa: F401
from fpga_toolbox.report.result_normalizer import _scan_native_sim_errors  # noqa: F401
from fpga_toolbox.report.result_normalizer import _parse_verilator_checks  # noqa: F401
from fpga_toolbox.report.result_normalizer import tool_normalize_sim_result  # noqa: F401

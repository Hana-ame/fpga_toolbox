"""兼容 shim：`result_normalizer` 的实现已移至 `fpga_toolbox.report.result_normalizer`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.result_normalizer"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.result_normalizer as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.result_normalizer import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.report.result_normalizer`。
"""

from __future__ import annotations

from fpga_toolbox.report.result_normalizer import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.result_normalizer import <私有名>` 在别名替换前后都能解析。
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

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.result_normalizer", "fpga_toolbox.report.result_normalizer")

"""兼容 shim：`self_auditor` 的实现已移至 `fpga_toolbox.validation.self_auditor`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.self_auditor"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.self_auditor as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.self_auditor import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.self_auditor`。
"""

from __future__ import annotations

from fpga_toolbox.validation.self_auditor import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.self_auditor import <私有名>` 在别名替换前后都能解析。
from fpga_toolbox.validation.self_auditor import annotations  # noqa: F401
from fpga_toolbox.validation.self_auditor import re  # noqa: F401
from fpga_toolbox.validation.self_auditor import sys  # noqa: F401
from fpga_toolbox.validation.self_auditor import tempfile  # noqa: F401
from fpga_toolbox.validation.self_auditor import Path  # noqa: F401
from fpga_toolbox.validation.self_auditor import Any  # noqa: F401
from fpga_toolbox.validation.self_auditor import Dict  # noqa: F401
from fpga_toolbox.validation.self_auditor import List  # noqa: F401
from fpga_toolbox.validation.self_auditor import err_result  # noqa: F401
from fpga_toolbox.validation.self_auditor import ok_result  # noqa: F401
from fpga_toolbox.validation.self_auditor import probe_eda_env  # noqa: F401
from fpga_toolbox.validation.self_auditor import tool_run_mutation  # noqa: F401
from fpga_toolbox.validation.self_auditor import tool_normalize_sim_result  # noqa: F401
from fpga_toolbox.validation.self_auditor import tool_copy_sandbox  # noqa: F401
from fpga_toolbox.validation.self_auditor import tool_run_sim  # noqa: F401
from fpga_toolbox.validation.self_auditor import verify_suite_identities  # noqa: F401
from fpga_toolbox.validation.self_auditor import tool_emit_testbench  # noqa: F401
from fpga_toolbox.validation.self_auditor import tool_lint_tb  # noqa: F401
from fpga_toolbox.validation.self_auditor import tool_render_visual_report  # noqa: F401
from fpga_toolbox.validation.self_auditor import _REAL_LOG  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a1  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a2  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a3  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a4  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a5  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a6  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a7  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a8  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a9  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a12  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a11  # noqa: F401
from fpga_toolbox.validation.self_auditor import _check_a10  # noqa: F401
from fpga_toolbox.validation.self_auditor import tool_audit_harness  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.self_auditor", "fpga_toolbox.validation.self_auditor")

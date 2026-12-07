"""兼容 shim：`coverage_gate` 的实现已移至 `fpga_toolbox.validation.coverage_gate`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.coverage_gate"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.coverage_gate as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.coverage_gate import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.coverage_gate`。
"""

from __future__ import annotations

from fpga_toolbox.validation.coverage_gate import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.coverage_gate import <私有名>` 在别名替换前后都能解析。
from fpga_toolbox.validation.coverage_gate import annotations  # noqa: F401
from fpga_toolbox.validation.coverage_gate import re  # noqa: F401
from fpga_toolbox.validation.coverage_gate import shutil  # noqa: F401
from fpga_toolbox.validation.coverage_gate import Path  # noqa: F401
from fpga_toolbox.validation.coverage_gate import Any  # noqa: F401
from fpga_toolbox.validation.coverage_gate import Dict  # noqa: F401
from fpga_toolbox.validation.coverage_gate import List  # noqa: F401
from fpga_toolbox.validation.coverage_gate import Optional  # noqa: F401
from fpga_toolbox.validation.coverage_gate import err_result  # noqa: F401
from fpga_toolbox.validation.coverage_gate import ok_result  # noqa: F401
from fpga_toolbox.validation.coverage_gate import _QUOTE_POINT_RE  # noqa: F401
from fpga_toolbox.validation.coverage_gate import _PAGE_KIND_RE  # noqa: F401
from fpga_toolbox.validation.coverage_gate import _FILE_KEY_RE  # noqa: F401
from fpga_toolbox.validation.coverage_gate import _LINE_KEY_RE  # noqa: F401
from fpga_toolbox.validation.coverage_gate import _POINT_RE  # noqa: F401
from fpga_toolbox.validation.coverage_gate import _SUMMARY_RE  # noqa: F401
from fpga_toolbox.validation.coverage_gate import extract_covered_lines  # noqa: F401
from fpga_toolbox.validation.coverage_gate import _parse_coverage_text  # noqa: F401
from fpga_toolbox.validation.coverage_gate import _parse_coverage_dat  # noqa: F401
from fpga_toolbox.validation.coverage_gate import check_coverage_floor  # noqa: F401
from fpga_toolbox.validation.coverage_gate import tool_coverage_gate  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.coverage_gate", "fpga_toolbox.validation.coverage_gate")

"""兼容 shim：`tb_linter` 的实现已移至 `fpga_toolbox.validation.tb_linter`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.tb_linter"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.tb_linter as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.tb_linter import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.tb_linter`。
"""

from __future__ import annotations

from fpga_toolbox.validation.tb_linter import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.tb_linter import <私有名>` 在别名替换前后都能解析。
from fpga_toolbox.validation.tb_linter import annotations  # noqa: F401
from fpga_toolbox.validation.tb_linter import re  # noqa: F401
from fpga_toolbox.validation.tb_linter import Path  # noqa: F401
from fpga_toolbox.validation.tb_linter import Any  # noqa: F401
from fpga_toolbox.validation.tb_linter import Dict  # noqa: F401
from fpga_toolbox.validation.tb_linter import List  # noqa: F401
from fpga_toolbox.validation.tb_linter import Optional  # noqa: F401
from fpga_toolbox.validation.tb_linter import Sequence  # noqa: F401
from fpga_toolbox.validation.tb_linter import Tuple  # noqa: F401
from fpga_toolbox.validation.tb_linter import err_result  # noqa: F401
from fpga_toolbox.validation.tb_linter import ok_result  # noqa: F401
from fpga_toolbox.validation.tb_linter import _STR_LIT_RE  # noqa: F401
from fpga_toolbox.validation.tb_linter import _IFACE_RE  # noqa: F401
from fpga_toolbox.validation.tb_linter import _WAIT_RE  # noqa: F401
from fpga_toolbox.validation.tb_linter import _READY_OF  # noqa: F401
from fpga_toolbox.validation.tb_linter import _ready_of  # noqa: F401
from fpga_toolbox.validation.tb_linter import _strip_comment  # noqa: F401
from fpga_toolbox.validation.tb_linter import scan_clocking  # noqa: F401
from fpga_toolbox.validation.tb_linter import scan_handshake  # noqa: F401
from fpga_toolbox.validation.tb_linter import _scan_s1_sv_function_stubs  # noqa: F401
from fpga_toolbox.validation.tb_linter import scan_sv_silent_pass  # noqa: F401
from fpga_toolbox.validation.tb_linter import scan_silent_pass  # noqa: F401
from fpga_toolbox.validation.tb_linter import _collect_targets  # noqa: F401
from fpga_toolbox.validation.tb_linter import tool_lint_tb  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.tb_linter", "fpga_toolbox.validation.tb_linter")

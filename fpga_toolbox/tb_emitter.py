"""兼容 shim：`tb_emitter` 的实现已移至 `fpga_toolbox.validation.tb_emitter`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.tb_emitter"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.tb_emitter as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.tb_emitter import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.tb_emitter`。
"""

from __future__ import annotations

from fpga_toolbox.validation.tb_emitter import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.tb_emitter import <私有名>` 在别名替换前后都能解析。
from fpga_toolbox.validation.tb_emitter import annotations  # noqa: F401
from fpga_toolbox.validation.tb_emitter import json  # noqa: F401
from fpga_toolbox.validation.tb_emitter import os  # noqa: F401
from fpga_toolbox.validation.tb_emitter import re  # noqa: F401
from fpga_toolbox.validation.tb_emitter import asdict  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Path  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Any  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Dict  # noqa: F401
from fpga_toolbox.validation.tb_emitter import List  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Optional  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Tuple  # noqa: F401
from fpga_toolbox.validation.tb_emitter import OPTIONAL_AXIL_SIGNALS  # noqa: F401
from fpga_toolbox.validation.tb_emitter import REQUIRED_APB_SIGNALS  # noqa: F401
from fpga_toolbox.validation.tb_emitter import REQUIRED_AXIL_SIGNALS  # noqa: F401
from fpga_toolbox.validation.tb_emitter import CompiledUnitIR  # noqa: F401
from fpga_toolbox.validation.tb_emitter import err_result  # noqa: F401
from fpga_toolbox.validation.tb_emitter import ok_result  # noqa: F401
from fpga_toolbox.validation.tb_emitter import build_and_validate_ir  # noqa: F401
from fpga_toolbox.validation.tb_emitter import load_raw_spec  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _MODULE_NAME_RE  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _APB_CANON_WIDTH  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _has_dual_apb_master  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_apb_slave_model  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_wrap  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_sva  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_bind  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_cocotb  # noqa: F401
from fpga_toolbox.validation.tb_emitter import tool_validate_contract  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_cocotb_makefile  # noqa: F401
from fpga_toolbox.validation.tb_emitter import tool_emit_testbench  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.tb_emitter", "fpga_toolbox.validation.tb_emitter")

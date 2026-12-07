"""兼容 shim：`mutation_runner` 的实现已移至 `fpga_toolbox.validation.mutation_runner`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.mutation_runner"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.mutation_runner as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.mutation_runner import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.mutation_runner`。
"""

from __future__ import annotations

from fpga_toolbox.validation.mutation_runner import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.mutation_runner import <私有名>` 在别名替换前后都能解析。
from fpga_toolbox.validation.mutation_runner import annotations  # noqa: F401
from fpga_toolbox.validation.mutation_runner import json  # noqa: F401
from fpga_toolbox.validation.mutation_runner import os  # noqa: F401
from fpga_toolbox.validation.mutation_runner import subprocess  # noqa: F401
from fpga_toolbox.validation.mutation_runner import Path  # noqa: F401
from fpga_toolbox.validation.mutation_runner import Any  # noqa: F401
from fpga_toolbox.validation.mutation_runner import Callable  # noqa: F401
from fpga_toolbox.validation.mutation_runner import Dict  # noqa: F401
from fpga_toolbox.validation.mutation_runner import List  # noqa: F401
from fpga_toolbox.validation.mutation_runner import Optional  # noqa: F401
from fpga_toolbox.validation.mutation_runner import Tuple  # noqa: F401
from fpga_toolbox.validation.mutation_runner import yaml  # noqa: F401
from fpga_toolbox.validation.mutation_runner import err_result  # noqa: F401
from fpga_toolbox.validation.mutation_runner import ok_result  # noqa: F401
from fpga_toolbox.validation.mutation_runner import load_mutations  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _JOURNAL_NAME  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _LOCK_NAME  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _PID_ALIVE_UNKNOWN_IS_ALIVE  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _pid_alive  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _STILL_ACTIVE  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _pid_alive_windows  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _read_lock_pid  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _acquire_dir_lock  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _release_dir_lock  # noqa: F401
from fpga_toolbox.validation.mutation_runner import check_residual_mutations  # noqa: F401
from fpga_toolbox.validation.mutation_runner import _resolve_mutation_target  # noqa: F401
from fpga_toolbox.validation.mutation_runner import tool_run_mutation  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.mutation_runner", "fpga_toolbox.validation.mutation_runner")

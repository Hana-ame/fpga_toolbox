"""兼容 shim：`eda_env` 的实现已移至 `fpga_toolbox.eda.eda_env`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.eda_env"]` 换成实现模块对象本身，`import fpga_toolbox.eda_env
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.eda_env import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.eda.eda_env`。
"""

from __future__ import annotations

from fpga_toolbox.eda.eda_env import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.eda.eda_env import annotations  # noqa: F401
from fpga_toolbox.eda.eda_env import os  # noqa: F401
from fpga_toolbox.eda.eda_env import re  # noqa: F401
from fpga_toolbox.eda.eda_env import shutil  # noqa: F401
from fpga_toolbox.eda.eda_env import subprocess  # noqa: F401
from fpga_toolbox.eda.eda_env import Path  # noqa: F401
from fpga_toolbox.eda.eda_env import Any  # noqa: F401
from fpga_toolbox.eda.eda_env import Dict  # noqa: F401
from fpga_toolbox.eda.eda_env import Optional  # noqa: F401
from fpga_toolbox.eda.eda_env import Tuple  # noqa: F401
from fpga_toolbox.eda.eda_env import MIN_VERILATOR_VERSION  # noqa: F401
from fpga_toolbox.eda.eda_env import parse_verilator_version  # noqa: F401
from fpga_toolbox.eda.eda_env import find_verilator  # noqa: F401
from fpga_toolbox.eda.eda_env import _is_owned_by_me  # noqa: F401
from fpga_toolbox.eda.eda_env import probe_eda_env  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.eda_env", "fpga_toolbox.eda.eda_env")

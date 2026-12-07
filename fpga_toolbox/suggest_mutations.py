"""兼容 shim：`suggest_mutations` 的实现已移至 `fpga_toolbox.validation.suggest_mutations`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.suggest_mutations"]` 换成实现模块对象本身，`import fpga_toolbox.suggest_mutations
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.suggest_mutations import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.suggest_mutations`。
"""

from __future__ import annotations

from fpga_toolbox.validation.suggest_mutations import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.validation.suggest_mutations import annotations  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import json  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import random  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import re  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import Path  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import Any  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import Dict  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import List  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import Optional  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import err_result  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import ok_result  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import _MUTATION_OPS  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import _mask_comments_and_strings  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import _suggest_from_source  # noqa: F401
from fpga_toolbox.validation.suggest_mutations import tool_suggest_mutations  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.suggest_mutations", "fpga_toolbox.validation.suggest_mutations")

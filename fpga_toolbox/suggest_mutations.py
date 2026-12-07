"""兼容 shim：`suggest_mutations` 的实现已移至 `fpga_toolbox.validation.suggest_mutations`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.suggest_mutations"]` 换成实现模块对象本身，`import fpga_toolbox.suggest_mutations
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.suggest_mutations import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.suggest_mutations`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.validation.suggest_mutations import *  # noqa: F401,F403
from fpga_toolbox.validation.suggest_mutations import (
    _MUTATION_OPS,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    _mask_comments_and_strings,  # noqa: F401
    _suggest_from_source,  # noqa: F401
    annotations,  # noqa: F401
    err_result,  # noqa: F401
    json,  # noqa: F401
    ok_result,  # noqa: F401
    random,  # noqa: F401
    re,  # noqa: F401
    tool_suggest_mutations,  # noqa: F401
)

install_alias("fpga_toolbox.suggest_mutations", "fpga_toolbox.validation.suggest_mutations")


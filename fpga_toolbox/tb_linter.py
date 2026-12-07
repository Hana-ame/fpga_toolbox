"""兼容 shim：`tb_linter` 的实现已移至 `fpga_toolbox.validation.tb_linter`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.tb_linter"]` 换成实现模块对象本身，`import fpga_toolbox.tb_linter
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.tb_linter import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.tb_linter`。
"""

from __future__ import annotations

from fpga_toolbox.validation.tb_linter import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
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


def _cli() -> int:
    """`python fpga_toolbox/tb_linter.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 执行实现模块自己的 __main__ 块（而非复制其逻辑）：有些入口带条件
    分支（如 repo_indexer 按 --target-module 决定走 index_repo 还是 resolve_deps），
    复制会漏。runpy 保留全部条件逻辑。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.validation.tb_linter")
    return 0


if __name__ == "__main__":
    _cli()

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.tb_linter", "fpga_toolbox.validation.tb_linter")

"""兼容 shim：`constraint_lint` 的实现已移至 `fpga_toolbox.rtl.constraint_lint`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.constraint_lint"]` 换成实现模块对象本身，`import fpga_toolbox.constraint_lint
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.constraint_lint import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.constraint_lint`。
"""

from __future__ import annotations

from fpga_toolbox.rtl.constraint_lint import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.rtl.constraint_lint import annotations  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import re  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import Path  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import Any  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import Dict  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import List  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import Optional  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import Set  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import Tuple  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import err_result  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import ok_result  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _CONSTRAINT_SUFFIXES  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _COMMENT_RE  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _LINE_SPLIT_RE  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _GET_RE  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _CMD_TOKEN_RE  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _NUMERIC_SWITCHES  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _strip_comments  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _join_continuations  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _objects_of  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _switch_value  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _all_switches  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _command_name  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _rtl_port_names  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _rtl_clock_names  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import scan_constraint_file  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _closest  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _check_broad_false_path  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import _collect_constraint_files  # noqa: F401
from fpga_toolbox.rtl.constraint_lint import tool_lint_constraints  # noqa: F401


def _cli() -> int:
    """`python fpga_toolbox/constraint_lint.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 执行实现模块自己的 __main__ 块（而非复制其逻辑）：有些入口带条件
    分支（如 repo_indexer 按 --target-module 决定走 index_repo 还是 resolve_deps），
    复制会漏。runpy 保留全部条件逻辑。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.rtl.constraint_lint")
    return 0


if __name__ == "__main__":
    _cli()

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.constraint_lint", "fpga_toolbox.rtl.constraint_lint")

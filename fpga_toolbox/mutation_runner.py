"""兼容 shim：`mutation_runner` 的实现已移至 `fpga_toolbox.validation.mutation_runner`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.mutation_runner"]` 换成实现模块对象本身，`import fpga_toolbox.mutation_runner
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.mutation_runner import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.mutation_runner`。
"""

from __future__ import annotations

from fpga_toolbox.validation.mutation_runner import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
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


def _cli() -> int:
    """`python fpga_toolbox/mutation_runner.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 执行实现模块自己的 __main__ 块（而非复制其逻辑）：有些入口带条件
    分支（如 repo_indexer 按 --target-module 决定走 index_repo 还是 resolve_deps），
    复制会漏。runpy 保留全部条件逻辑。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.validation.mutation_runner")
    return 0


if __name__ == "__main__":
    _cli()

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.mutation_runner", "fpga_toolbox.validation.mutation_runner")

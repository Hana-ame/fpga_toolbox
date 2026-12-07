"""兼容 shim：`sim_runner` 的实现已移至 `fpga_toolbox.eda.sim_runner`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.sim_runner"]` 换成实现模块对象本身，`import fpga_toolbox.sim_runner
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.sim_runner import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.eda.sim_runner`。
"""

from __future__ import annotations

from fpga_toolbox.eda.sim_runner import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.eda.sim_runner import annotations  # noqa: F401
from fpga_toolbox.eda.sim_runner import re  # noqa: F401
from fpga_toolbox.eda.sim_runner import shutil  # noqa: F401
from fpga_toolbox.eda.sim_runner import subprocess  # noqa: F401
from fpga_toolbox.eda.sim_runner import tempfile  # noqa: F401
from fpga_toolbox.eda.sim_runner import Path  # noqa: F401
from fpga_toolbox.eda.sim_runner import Any  # noqa: F401
from fpga_toolbox.eda.sim_runner import Dict  # noqa: F401
from fpga_toolbox.eda.sim_runner import List  # noqa: F401
from fpga_toolbox.eda.sim_runner import Optional  # noqa: F401
from fpga_toolbox.eda.sim_runner import err_result  # noqa: F401
from fpga_toolbox.eda.sim_runner import ok_result  # noqa: F401
from fpga_toolbox.eda.sim_runner import probe_eda_env  # noqa: F401
from fpga_toolbox.eda.sim_runner import _SUITE_SUMMARY_RE  # noqa: F401
from fpga_toolbox.eda.sim_runner import verify_suite_identities  # noqa: F401
from fpga_toolbox.eda.sim_runner import _collect_waveforms  # noqa: F401
from fpga_toolbox.eda.sim_runner import _collect_logs  # noqa: F401
from fpga_toolbox.eda.sim_runner import _fst_available  # noqa: F401
from fpga_toolbox.eda.sim_runner import tool_run_sim  # noqa: F401


def _cli() -> int:
    """`python fpga_toolbox/sim_runner.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 执行实现模块自己的 __main__ 块（而非复制其逻辑）：有些入口带条件
    分支（如 repo_indexer 按 --target-module 决定走 index_repo 还是 resolve_deps），
    复制会漏。runpy 保留全部条件逻辑。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.eda.sim_runner")
    return 0


if __name__ == "__main__":
    _cli()

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.sim_runner", "fpga_toolbox.eda.sim_runner")

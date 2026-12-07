"""兼容 shim：`sim_runner` 的实现已移至 `fpga_toolbox.eda.sim_runner`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.sim_runner"]` 换成实现模块对象本身，`import fpga_toolbox.sim_runner
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.sim_runner import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.eda.sim_runner`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.eda.sim_runner import *  # noqa: F401,F403
from fpga_toolbox.eda.sim_runner import (
    _SUITE_SUMMARY_RE,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    _collect_logs,  # noqa: F401
    _collect_waveforms,  # noqa: F401
    _fst_available,  # noqa: F401
    annotations,  # noqa: F401
    err_result,  # noqa: F401
    ok_result,  # noqa: F401
    probe_eda_env,  # noqa: F401
    re,  # noqa: F401
    shutil,  # noqa: F401
    subprocess,  # noqa: F401
    tempfile,  # noqa: F401
    tool_run_sim,  # noqa: F401
    verify_suite_identities,  # noqa: F401
)

install_alias("fpga_toolbox.sim_runner", "fpga_toolbox.eda.sim_runner")



def _cli() -> int:
    """`python fpga_toolbox/sim_runner.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 之外的方式（见 _compat_shim.run_impl_main）：取实现 __main__ 块源码、
    把相对 import 重写成绝对后 exec，忠实复刻入口（含 repo_indexer 条件分支），
    且不触发 runpy 的双导入 RuntimeWarning。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.eda.sim_runner")
    return 0


if __name__ == "__main__":
    _cli()

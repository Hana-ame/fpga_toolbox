"""兼容 shim：`mutation_runner` 的实现已移至 `fpga_toolbox.validation.mutation_runner`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.mutation_runner"]` 换成实现模块对象本身，`import fpga_toolbox.mutation_runner
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.mutation_runner import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.mutation_runner`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.validation.mutation_runner import *  # noqa: F401,F403
from fpga_toolbox.validation.mutation_runner import (
    _JOURNAL_NAME,  # noqa: F401
    _LOCK_NAME,  # noqa: F401
    _PID_ALIVE_UNKNOWN_IS_ALIVE,  # noqa: F401
    _STILL_ACTIVE,  # noqa: F401
    Any,  # noqa: F401
    Callable,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Tuple,  # noqa: F401
    _acquire_dir_lock,  # noqa: F401
    _pid_alive,  # noqa: F401
    _pid_alive_windows,  # noqa: F401
    _read_lock_pid,  # noqa: F401
    _release_dir_lock,  # noqa: F401
    _resolve_mutation_target,  # noqa: F401
    annotations,  # noqa: F401
    check_residual_mutations,  # noqa: F401
    err_result,  # noqa: F401
    json,  # noqa: F401
    load_mutations,  # noqa: F401
    ok_result,  # noqa: F401
    os,  # noqa: F401
    subprocess,  # noqa: F401
    tool_run_mutation,  # noqa: F401
    yaml,  # noqa: F401
)

install_alias("fpga_toolbox.mutation_runner", "fpga_toolbox.validation.mutation_runner")



def _cli() -> int:
    """`python fpga_toolbox/mutation_runner.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 之外的方式（见 _compat_shim.run_impl_main）：取实现 __main__ 块源码、
    把相对 import 重写成绝对后 exec，忠实复刻入口（含 repo_indexer 条件分支），
    且不触发 runpy 的双导入 RuntimeWarning。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.validation.mutation_runner")
    return 0


if __name__ == "__main__":
    _cli()

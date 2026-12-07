"""兼容 shim：`tb_linter` 的实现已移至 `fpga_toolbox.validation.tb_linter`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.tb_linter"]` 换成实现模块对象本身，`import fpga_toolbox.tb_linter
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.tb_linter import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.tb_linter`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.validation.tb_linter import *  # noqa: F401,F403
from fpga_toolbox.validation.tb_linter import (
    _IFACE_RE,  # noqa: F401
    _READY_OF,  # noqa: F401
    _STR_LIT_RE,  # noqa: F401
    _WAIT_RE,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Sequence,  # noqa: F401
    Tuple,  # noqa: F401
    _collect_targets,  # noqa: F401
    _ready_of,  # noqa: F401
    _scan_s1_sv_function_stubs,  # noqa: F401
    _strip_comment,  # noqa: F401
    annotations,  # noqa: F401
    err_result,  # noqa: F401
    ok_result,  # noqa: F401
    re,  # noqa: F401
    scan_clocking,  # noqa: F401
    scan_handshake,  # noqa: F401
    scan_silent_pass,  # noqa: F401
    scan_sv_silent_pass,  # noqa: F401
    tool_lint_tb,  # noqa: F401
)

install_alias("fpga_toolbox.tb_linter", "fpga_toolbox.validation.tb_linter")



def _cli() -> int:
    """`python fpga_toolbox/tb_linter.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 之外的方式（见 _compat_shim.run_impl_main）：取实现 __main__ 块源码、
    把相对 import 重写成绝对后 exec，忠实复刻入口（含 repo_indexer 条件分支），
    且不触发 runpy 的双导入 RuntimeWarning。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.validation.tb_linter")
    return 0


if __name__ == "__main__":
    _cli()

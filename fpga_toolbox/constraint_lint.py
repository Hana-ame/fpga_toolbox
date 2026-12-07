"""兼容 shim：`constraint_lint` 的实现已移至 `fpga_toolbox.rtl.constraint_lint`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.constraint_lint"]` 换成实现模块对象本身，`import fpga_toolbox.constraint_lint
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.constraint_lint import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.constraint_lint`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.rtl.constraint_lint import *  # noqa: F401,F403
from fpga_toolbox.rtl.constraint_lint import (
    _CMD_TOKEN_RE,  # noqa: F401
    _COMMENT_RE,  # noqa: F401
    _CONSTRAINT_SUFFIXES,  # noqa: F401
    _GET_RE,  # noqa: F401
    _LINE_SPLIT_RE,  # noqa: F401
    _NUMERIC_SWITCHES,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Set,  # noqa: F401
    Tuple,  # noqa: F401
    _all_switches,  # noqa: F401
    _check_broad_false_path,  # noqa: F401
    _closest,  # noqa: F401
    _collect_constraint_files,  # noqa: F401
    _command_name,  # noqa: F401
    _join_continuations,  # noqa: F401
    _objects_of,  # noqa: F401
    _rtl_clock_names,  # noqa: F401
    _rtl_port_names,  # noqa: F401
    _strip_comments,  # noqa: F401
    _switch_value,  # noqa: F401
    annotations,  # noqa: F401
    err_result,  # noqa: F401
    ok_result,  # noqa: F401
    re,  # noqa: F401
    scan_constraint_file,  # noqa: F401
    tool_lint_constraints,  # noqa: F401
)

install_alias("fpga_toolbox.constraint_lint", "fpga_toolbox.rtl.constraint_lint")



def _cli() -> int:
    """`python fpga_toolbox/constraint_lint.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 之外的方式（见 _compat_shim.run_impl_main）：取实现 __main__ 块源码、
    把相对 import 重写成绝对后 exec，忠实复刻入口（含 repo_indexer 条件分支），
    且不触发 runpy 的双导入 RuntimeWarning。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.rtl.constraint_lint")
    return 0


if __name__ == "__main__":
    _cli()

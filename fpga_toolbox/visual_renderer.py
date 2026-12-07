"""兼容 shim：`visual_renderer` 的实现已移至 `fpga_toolbox.report.visual_renderer`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.visual_renderer"]` 换成实现模块对象本身，`import fpga_toolbox.visual_renderer
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.visual_renderer import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.report.visual_renderer`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.report.visual_renderer import *  # noqa: F401,F403
from fpga_toolbox.report.visual_renderer import (
    _SV_KW_RE,  # noqa: F401
    _SV_NUM_RE,  # noqa: F401
    _SV_SYS_RE,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Path,  # noqa: F401
    _badge,  # noqa: F401
    _build_svg,  # noqa: F401
    _check_html_consistency,  # noqa: F401
    _check_report_data_consistency,  # noqa: F401
    _highlight_sv,  # noqa: F401
    _render_capability_section,  # noqa: F401
    _render_checks_rows,  # noqa: F401
    _render_mutation_section,  # noqa: F401
    _render_project_panel,  # noqa: F401
    annotations,  # noqa: F401
    err_result,  # noqa: F401
    html,  # noqa: F401
    ok_result,  # noqa: F401
    re,  # noqa: F401
    tool_render_visual_report,  # noqa: F401
)

install_alias("fpga_toolbox.visual_renderer", "fpga_toolbox.report.visual_renderer")



def _cli() -> int:
    """`python fpga_toolbox/visual_renderer.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 之外的方式（见 _compat_shim.run_impl_main）：取实现 __main__ 块源码、
    把相对 import 重写成绝对后 exec，忠实复刻入口（含 repo_indexer 条件分支），
    且不触发 runpy 的双导入 RuntimeWarning。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.report.visual_renderer")
    return 0


if __name__ == "__main__":
    _cli()

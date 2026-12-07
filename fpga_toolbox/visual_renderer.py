"""兼容 shim：`visual_renderer` 的实现已移至 `fpga_toolbox.report.visual_renderer`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.visual_renderer"]` 换成实现模块对象本身，`import fpga_toolbox.visual_renderer
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.visual_renderer import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.report.visual_renderer`。
"""

from __future__ import annotations

from fpga_toolbox.report.visual_renderer import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.report.visual_renderer import annotations  # noqa: F401
from fpga_toolbox.report.visual_renderer import html  # noqa: F401
from fpga_toolbox.report.visual_renderer import re  # noqa: F401
from fpga_toolbox.report.visual_renderer import Path  # noqa: F401
from fpga_toolbox.report.visual_renderer import Any  # noqa: F401
from fpga_toolbox.report.visual_renderer import Dict  # noqa: F401
from fpga_toolbox.report.visual_renderer import List  # noqa: F401
from fpga_toolbox.report.visual_renderer import err_result  # noqa: F401
from fpga_toolbox.report.visual_renderer import ok_result  # noqa: F401
from fpga_toolbox.report.visual_renderer import _build_svg  # noqa: F401
from fpga_toolbox.report.visual_renderer import _check_report_data_consistency  # noqa: F401
from fpga_toolbox.report.visual_renderer import _check_html_consistency  # noqa: F401
from fpga_toolbox.report.visual_renderer import _SV_KW_RE  # noqa: F401
from fpga_toolbox.report.visual_renderer import _SV_NUM_RE  # noqa: F401
from fpga_toolbox.report.visual_renderer import _SV_SYS_RE  # noqa: F401
from fpga_toolbox.report.visual_renderer import _highlight_sv  # noqa: F401
from fpga_toolbox.report.visual_renderer import _badge  # noqa: F401
from fpga_toolbox.report.visual_renderer import _render_checks_rows  # noqa: F401
from fpga_toolbox.report.visual_renderer import _render_capability_section  # noqa: F401
from fpga_toolbox.report.visual_renderer import _render_mutation_section  # noqa: F401
from fpga_toolbox.report.visual_renderer import _render_project_panel  # noqa: F401
from fpga_toolbox.report.visual_renderer import tool_render_visual_report  # noqa: F401


def _cli() -> int:
    """`python fpga_toolbox/visual_renderer.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 执行实现模块自己的 __main__ 块（而非复制其逻辑）：有些入口带条件
    分支（如 repo_indexer 按 --target-module 决定走 index_repo 还是 resolve_deps），
    复制会漏。runpy 保留全部条件逻辑。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.report.visual_renderer")
    return 0


if __name__ == "__main__":
    _cli()

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.visual_renderer", "fpga_toolbox.report.visual_renderer")

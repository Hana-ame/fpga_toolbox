"""兼容 shim：`visual_renderer` 的实现已移至 `fpga_toolbox.report.visual_renderer`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.visual_renderer"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.visual_renderer as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.visual_renderer import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.report.visual_renderer`。
"""

from __future__ import annotations

from fpga_toolbox.report.visual_renderer import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.visual_renderer import <私有名>` 在别名替换前后都能解析。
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

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.visual_renderer", "fpga_toolbox.report.visual_renderer")

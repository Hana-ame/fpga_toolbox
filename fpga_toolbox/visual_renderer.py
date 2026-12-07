"""兼容转发 shim：真实实现已移至 `fpga_toolbox.report.visual_renderer`。

见 `fpga_toolbox.report.__init__` 的说明。本文件**只做转发**，让全库既有的
`from fpga_toolbox.visual_renderer import ...`（含测试直接 import 私有名）**零改动**仍工作。
新代码请直接 import `fpga_toolbox.report.visual_renderer`。
"""

from fpga_toolbox.report.visual_renderer import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字（如 waveform_diag
# 命名空间里也有 _ready_of），但既有调用方会直接 import 它们，故按实现文件顶层
# 绑定的**全部**名字（def/class/常量/import 进来的）显式 re-export。AST 枚举，勿手改。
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

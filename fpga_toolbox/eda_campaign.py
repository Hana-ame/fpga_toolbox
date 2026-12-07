"""兼容 shim：`eda_campaign` 的实现已移至 `fpga_toolbox.eda.eda_campaign`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.eda_campaign"]` 换成实现模块对象本身，`import fpga_toolbox.eda_campaign
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.eda_campaign import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.eda.eda_campaign`。
"""

from __future__ import annotations

from fpga_toolbox.eda.eda_campaign import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.eda.eda_campaign import annotations  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _requires_tool  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _parse_rtlil_comb_drivers  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _parse_rtlil_derived_clocks  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _parse_rtlil_dff_domains  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _resolve_cross_domain_source  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _rtlil_bare  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_detect_cdc  # noqa: F401
from fpga_toolbox.eda.eda_campaign import parse_formal_result  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_run_formal  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _flatten_nets  # noqa: F401
from fpga_toolbox.eda.eda_campaign import clean_netlist_for_pt  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_clean_pt_netlist  # noqa: F401
from fpga_toolbox.eda.eda_campaign import verify_paired_baseline_reproducibility  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _first_float_v  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _first_int_v  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _parse_clock_period  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _parse_timing_table  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _read_text_arg  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _to_float  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _to_int  # noqa: F401
from fpga_toolbox.eda.eda_campaign import aggregate_seed_medians  # noqa: F401
from fpga_toolbox.eda.eda_campaign import parse_dc_pt_qor  # noqa: F401
from fpga_toolbox.eda.eda_campaign import parse_uvm_log  # noqa: F401
from fpga_toolbox.eda.eda_campaign import parse_vivado_qor  # noqa: F401
from fpga_toolbox.eda.eda_campaign import parse_yosys_lint  # noqa: F401
from fpga_toolbox.eda.eda_campaign import parse_yosys_stat  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_aggregate_seed_medians  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_parse_dc_pt_qor  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_parse_uvm_log  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_parse_vivado_qor  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_parse_yosys_lint  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_parse_yosys_stat  # noqa: F401
from fpga_toolbox.eda.eda_campaign import generate_remote_run_script  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_generate_remote_run_script  # noqa: F401
from fpga_toolbox.eda.eda_campaign import _safe_yosys_top  # noqa: F401
from fpga_toolbox.eda.eda_campaign import tool_run_yosys_lint  # noqa: F401
from fpga_toolbox.eda.eda_campaign import __all__  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.eda_campaign", "fpga_toolbox.eda.eda_campaign")

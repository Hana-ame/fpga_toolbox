"""兼容 shim：`eda_campaign` 的实现已移至 `fpga_toolbox.eda.eda_campaign`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.eda_campaign"]` 换成实现模块对象本身，`import fpga_toolbox.eda_campaign
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.eda_campaign import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.eda.eda_campaign`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.eda.eda_campaign import *  # noqa: F401,F403
from fpga_toolbox.eda.eda_campaign import (
    __all__,  # noqa: F401
    _first_float_v,  # noqa: F401
    _first_int_v,  # noqa: F401
    _flatten_nets,  # noqa: F401
    _parse_clock_period,  # noqa: F401
    _parse_rtlil_comb_drivers,  # noqa: F401
    _parse_rtlil_derived_clocks,  # noqa: F401
    _parse_rtlil_dff_domains,  # noqa: F401
    _parse_timing_table,  # noqa: F401
    _read_text_arg,  # noqa: F401
    _requires_tool,  # noqa: F401
    _resolve_cross_domain_source,  # noqa: F401
    _rtlil_bare,  # noqa: F401
    _safe_yosys_top,  # noqa: F401
    _to_float,  # noqa: F401
    _to_int,  # noqa: F401
    aggregate_seed_medians,  # noqa: F401
    annotations,  # noqa: F401
    clean_netlist_for_pt,  # noqa: F401
    generate_remote_run_script,  # noqa: F401
    parse_dc_pt_qor,  # noqa: F401
    parse_formal_result,  # noqa: F401
    parse_uvm_log,  # noqa: F401
    parse_vivado_qor,  # noqa: F401
    parse_yosys_lint,  # noqa: F401
    parse_yosys_stat,  # noqa: F401
    tool_aggregate_seed_medians,  # noqa: F401
    tool_clean_pt_netlist,  # noqa: F401
    tool_detect_cdc,  # noqa: F401
    tool_generate_remote_run_script,  # noqa: F401
    tool_parse_dc_pt_qor,  # noqa: F401
    tool_parse_uvm_log,  # noqa: F401
    tool_parse_vivado_qor,  # noqa: F401
    tool_parse_yosys_lint,  # noqa: F401
    tool_parse_yosys_stat,  # noqa: F401
    tool_run_formal,  # noqa: F401
    tool_run_yosys_lint,  # noqa: F401
    verify_paired_baseline_reproducibility,  # noqa: F401
)

install_alias("fpga_toolbox.eda_campaign", "fpga_toolbox.eda.eda_campaign")


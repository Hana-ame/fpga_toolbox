"""兼容 shim：`eda_campaign` 的实现已移至 `fpga_toolbox.eda.eda_campaign`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.eda_campaign"]` 换成实现模块对象本身，`import fpga_toolbox.eda_campaign
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.eda_campaign import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.eda.eda_campaign`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/eda_campaign.py ...`），sys.path[0] 是
# fpga_toolbox/ 而非 repo root，下面的 fpga_toolbox.* import 会 ModuleNotFoundError
# （CI 实测）。故在任何 fpga_toolbox import 之前先把 repo root 插进 sys.path。
# 这必须位于顶部 import 之前，故本文件顶部 import 触发 E402 —— 由 pyproject 的
# per-file-ignores 针对本 shim 显式豁免（与 tests/* 豁免 E501 同一机制）。
from __future__ import annotations  # noqa: E402

import sys as _sys  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

from fpga_toolbox._compat_shim import install_alias  # noqa: E402
from fpga_toolbox.eda.eda_campaign import *  # noqa: F401,F403,E402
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


"""Synopsys VCS/UVM, DC K-2015.06 & PrimeTime K-2015.06 Campaign Automation & Pitfall Guards.

Codifies production workflows and hard-won tool-boundary guards for ASIC/FPGA paper reproduction:
  * Remote csh-safe SSH/SCP runner generation with /dev/shm tmpfs staging & checkpoint/resume
  * VCS/UVM 1.2 golden log parser (delivered/fid_bad/NP_LAT/retry/UVM_ERROR/win_span/calibration)
  * DC K-2015.06 & PrimeTime K-2015.06 QoR/timing parser with fake-success & UID-423/119/530 guards
  * PrimeTime Verilog netlist blackbox cleaner (RDBUS/CLKCROSSBUS/CLKCROSSDFF -> scalar assign = 1'b0)
  * Paired-baseline bit-exact reproducibility verification

**本文件是门面（facade）**：上述实现已于 P0-2 拆分到 `fpga_toolbox/eda/` 子包
（``parsers`` / ``yosys`` / ``formal`` / ``cdc`` / ``netlist`` / ``remote``），
这里只做重导出，保持 ``from fpga_toolbox.eda_campaign import X`` 的既有调用点
零改动。原本 2,360 行的单文件现在 100 行左右。

重导出的都是**同一个对象**（不是各留一份副本）—— 副本会随时间漂移，而门面
的价值恰恰是「调用方看到的和实现里的是同一个东西」。
"""

from __future__ import annotations

from .core.slang_backend import _requires_tool  # noqa: F401
from .eda.cdc import (  # noqa: F401
    _parse_rtlil_comb_drivers,
    _parse_rtlil_derived_clocks,
    _parse_rtlil_dff_domains,
    _resolve_cross_domain_source,
    _rtlil_bare,
    tool_detect_cdc,
)
from .eda.formal import (  # noqa: F401
    parse_formal_result,
    tool_run_formal,
)
from .eda.netlist import (  # noqa: F401
    _flatten_nets,
    clean_netlist_for_pt,
    tool_clean_pt_netlist,
    verify_paired_baseline_reproducibility,
)
from .eda.parsers import (  # noqa: F401
    _first_float_v,
    _first_int_v,
    _parse_clock_period,
    _parse_timing_table,
    _read_text_arg,
    _to_float,
    _to_int,
    aggregate_seed_medians,
    parse_dc_pt_qor,
    parse_uvm_log,
    parse_vivado_qor,
    parse_yosys_lint,
    parse_yosys_stat,
    tool_aggregate_seed_medians,
    tool_parse_dc_pt_qor,
    tool_parse_uvm_log,
    tool_parse_vivado_qor,
    tool_parse_yosys_lint,
    tool_parse_yosys_stat,
)
from .eda.remote import (  # noqa: F401
    generate_remote_run_script,
    tool_generate_remote_run_script,
)
from .eda.yosys import (  # noqa: F401
    _safe_yosys_top,
    tool_run_yosys_lint,
)

__all__ = [
    # parsers
    "_to_int",
    "_to_float",
    "parse_uvm_log",
    "aggregate_seed_medians",
    "parse_dc_pt_qor",
    "parse_vivado_qor",
    "parse_yosys_stat",
    "parse_yosys_lint",
    "_first_float_v",
    "_first_int_v",
    "_parse_clock_period",
    "_parse_timing_table",
    "verify_paired_baseline_reproducibility",
    "_read_text_arg",
    "tool_parse_uvm_log",
    "tool_parse_dc_pt_qor",
    "tool_parse_vivado_qor",
    "tool_parse_yosys_stat",
    "tool_parse_yosys_lint",
    "tool_aggregate_seed_medians",
    # netlist
    "_flatten_nets",
    "clean_netlist_for_pt",
    "tool_clean_pt_netlist",
    # remote
    "generate_remote_run_script",
    "tool_generate_remote_run_script",
    # yosys
    "_safe_yosys_top",
    "tool_run_yosys_lint",
    # cdc
    "_parse_rtlil_dff_domains",
    "_parse_rtlil_derived_clocks",
    "_rtlil_bare",
    "_parse_rtlil_comb_drivers",
    "_resolve_cross_domain_source",
    "tool_detect_cdc",
    # formal
    "parse_formal_result",
    "tool_run_formal",
]

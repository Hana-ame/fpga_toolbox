"""兼容 shim：`iface_extractor` 的实现已移至 `fpga_toolbox.rtl.iface_extractor`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.iface_extractor"]` 换成实现模块对象本身，`import fpga_toolbox.iface_extractor
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.iface_extractor import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.iface_extractor`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.rtl.iface_extractor import *  # noqa: F401,F403
from fpga_toolbox.rtl.iface_extractor import (
    _AHB_PATS,  # noqa: F401
    _APB_PATS,  # noqa: F401
    _AXI4_BURST_PATS,  # noqa: F401
    _AXIL_PATS,  # noqa: F401
    _AXIS_PATS,  # noqa: F401
    _CLK_PORT_RE,  # noqa: F401
    _CLK_RE,  # noqa: F401
    _DDR3_PATS,  # noqa: F401
    _DDR4_PATS,  # noqa: F401
    _DIR_SUFFIX_RE,  # noqa: F401
    _ETH_PATS,  # noqa: F401
    _HBM_PATS,  # noqa: F401
    _I2C_PATS,  # noqa: F401
    _PCIE_PATS,  # noqa: F401
    _RST_PORT_RE,  # noqa: F401
    _RST_RE,  # noqa: F401
    _SPI_PATS,  # noqa: F401
    _UART_PATS,  # noqa: F401
    _WB_PATS,  # noqa: F401
    CANONICAL_INTERFACES,  # noqa: F401
    REQUIRED_APB_SIGNALS,  # noqa: F401
    REQUIRED_AXIL_SIGNALS,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Set,  # noqa: F401
    SVModuleAST,  # noqa: F401
    SVPortAST,  # noqa: F401
    Tuple,  # noqa: F401
    _apply_param_overrides,  # noqa: F401
    _clock_domain_map,  # noqa: F401
    _infer_sv_iface_protocol,  # noqa: F401
    _is_clock,  # noqa: F401
    _is_reset,  # noqa: F401
    _norm_prefix,  # noqa: F401
    _reset_active_low,  # noqa: F401
    annotations,  # noqa: F401
    bind_order,  # noqa: F401
    bind_protocol,  # noqa: F401
    classify_generic,  # noqa: F401
    classify_module,  # noqa: F401
    err_result,  # noqa: F401
    interface_score,  # noqa: F401
    ok_result,  # noqa: F401
    parse_sv_file,  # noqa: F401
    re,  # noqa: F401
    summarize_unanchored,  # noqa: F401
    tool_extract_interfaces,  # noqa: F401
    yaml,  # noqa: F401
)

install_alias("fpga_toolbox.iface_extractor", "fpga_toolbox.rtl.iface_extractor")



def _cli() -> int:
    """`python fpga_toolbox/iface_extractor.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 之外的方式（见 _compat_shim.run_impl_main）：取实现 __main__ 块源码、
    把相对 import 重写成绝对后 exec，忠实复刻入口（含 repo_indexer 条件分支），
    且不触发 runpy 的双导入 RuntimeWarning。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.rtl.iface_extractor")
    return 0


if __name__ == "__main__":
    _cli()

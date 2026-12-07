"""兼容 shim：`iface_extractor` 的实现已移至 `fpga_toolbox.rtl.iface_extractor`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.iface_extractor"]` 换成实现模块对象本身，`import fpga_toolbox.iface_extractor
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.iface_extractor import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.iface_extractor`。
"""

from __future__ import annotations

from fpga_toolbox.rtl.iface_extractor import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.rtl.iface_extractor import annotations  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import re  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import Path  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import Any  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import Dict  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import List  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import Optional  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import Set  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import Tuple  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import yaml  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import CANONICAL_INTERFACES  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import bind_order  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import bind_protocol  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import interface_score  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import SVPortAST  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import SVModuleAST  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import parse_sv_file  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import REQUIRED_APB_SIGNALS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import REQUIRED_AXIL_SIGNALS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import err_result  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import ok_result  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import classify_generic  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import summarize_unanchored  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _AXIL_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _AXI4_BURST_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _AXIS_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _DIR_SUFFIX_RE  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _APB_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _AHB_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _DDR3_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _DDR4_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _HBM_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _SPI_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _ETH_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _PCIE_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _UART_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _I2C_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _WB_PATS  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _CLK_RE  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _RST_RE  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _norm_prefix  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _is_clock  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _is_reset  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _reset_active_low  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _infer_sv_iface_protocol  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import classify_module  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _CLK_PORT_RE  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _RST_PORT_RE  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _clock_domain_map  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import _apply_param_overrides  # noqa: F401
from fpga_toolbox.rtl.iface_extractor import tool_extract_interfaces  # noqa: F401


def _cli() -> int:
    """`python fpga_toolbox/iface_extractor.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 执行实现模块自己的 __main__ 块（而非复制其逻辑）：有些入口带条件
    分支（如 repo_indexer 按 --target-module 决定走 index_repo 还是 resolve_deps），
    复制会漏。runpy 保留全部条件逻辑。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.rtl.iface_extractor")
    return 0


if __name__ == "__main__":
    _cli()

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.iface_extractor", "fpga_toolbox.rtl.iface_extractor")

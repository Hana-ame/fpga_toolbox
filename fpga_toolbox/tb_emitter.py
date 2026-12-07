"""兼容 shim：`tb_emitter` 的实现已移至 `fpga_toolbox.validation.tb_emitter`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.tb_emitter"]` 换成实现模块对象本身，`import fpga_toolbox.tb_emitter
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.tb_emitter import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.tb_emitter`。
"""

from __future__ import annotations

from fpga_toolbox.validation.tb_emitter import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.validation.tb_emitter import annotations  # noqa: F401
from fpga_toolbox.validation.tb_emitter import json  # noqa: F401
from fpga_toolbox.validation.tb_emitter import os  # noqa: F401
from fpga_toolbox.validation.tb_emitter import re  # noqa: F401
from fpga_toolbox.validation.tb_emitter import asdict  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Path  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Any  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Dict  # noqa: F401
from fpga_toolbox.validation.tb_emitter import List  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Optional  # noqa: F401
from fpga_toolbox.validation.tb_emitter import Tuple  # noqa: F401
from fpga_toolbox.validation.tb_emitter import OPTIONAL_AXIL_SIGNALS  # noqa: F401
from fpga_toolbox.validation.tb_emitter import REQUIRED_APB_SIGNALS  # noqa: F401
from fpga_toolbox.validation.tb_emitter import REQUIRED_AXIL_SIGNALS  # noqa: F401
from fpga_toolbox.validation.tb_emitter import CompiledUnitIR  # noqa: F401
from fpga_toolbox.validation.tb_emitter import err_result  # noqa: F401
from fpga_toolbox.validation.tb_emitter import ok_result  # noqa: F401
from fpga_toolbox.validation.tb_emitter import build_and_validate_ir  # noqa: F401
from fpga_toolbox.validation.tb_emitter import load_raw_spec  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _MODULE_NAME_RE  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _APB_CANON_WIDTH  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _has_dual_apb_master  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_apb_slave_model  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_wrap  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_sva  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_bind  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_cocotb  # noqa: F401
from fpga_toolbox.validation.tb_emitter import tool_validate_contract  # noqa: F401
from fpga_toolbox.validation.tb_emitter import _emit_cocotb_makefile  # noqa: F401
from fpga_toolbox.validation.tb_emitter import tool_emit_testbench  # noqa: F401


def _cli() -> int:
    """`python fpga_toolbox/tb_emitter.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 执行实现模块自己的 __main__ 块（而非复制其逻辑）：有些入口带条件
    分支（如 repo_indexer 按 --target-module 决定走 index_repo 还是 resolve_deps），
    复制会漏。runpy 保留全部条件逻辑。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.validation.tb_emitter")
    return 0


if __name__ == "__main__":
    _cli()

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.tb_emitter", "fpga_toolbox.validation.tb_emitter")

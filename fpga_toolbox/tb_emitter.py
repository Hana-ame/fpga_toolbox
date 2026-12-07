"""兼容 shim：`tb_emitter` 的实现已移至 `fpga_toolbox.validation.tb_emitter`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.tb_emitter"]` 换成实现模块对象本身，`import fpga_toolbox.tb_emitter
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.tb_emitter import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.validation.tb_emitter`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.validation.tb_emitter import *  # noqa: F401,F403
from fpga_toolbox.validation.tb_emitter import (
    _APB_CANON_WIDTH,  # noqa: F401
    _MODULE_NAME_RE,  # noqa: F401
    OPTIONAL_AXIL_SIGNALS,  # noqa: F401
    REQUIRED_APB_SIGNALS,  # noqa: F401
    REQUIRED_AXIL_SIGNALS,  # noqa: F401
    Any,  # noqa: F401
    CompiledUnitIR,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Tuple,  # noqa: F401
    _emit_apb_slave_model,  # noqa: F401
    _emit_bind,  # noqa: F401
    _emit_cocotb,  # noqa: F401
    _emit_cocotb_makefile,  # noqa: F401
    _emit_sva,  # noqa: F401
    _emit_wrap,  # noqa: F401
    _has_dual_apb_master,  # noqa: F401
    annotations,  # noqa: F401
    asdict,  # noqa: F401
    build_and_validate_ir,  # noqa: F401
    err_result,  # noqa: F401
    json,  # noqa: F401
    load_raw_spec,  # noqa: F401
    ok_result,  # noqa: F401
    os,  # noqa: F401
    re,  # noqa: F401
    tool_emit_testbench,  # noqa: F401
    tool_validate_contract,  # noqa: F401
)

install_alias("fpga_toolbox.tb_emitter", "fpga_toolbox.validation.tb_emitter")



def _cli() -> int:
    """`python fpga_toolbox/tb_emitter.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 之外的方式（见 _compat_shim.run_impl_main）：取实现 __main__ 块源码、
    把相对 import 重写成绝对后 exec，忠实复刻入口（含 repo_indexer 条件分支），
    且不触发 runpy 的双导入 RuntimeWarning。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.validation.tb_emitter")
    return 0


if __name__ == "__main__":
    _cli()

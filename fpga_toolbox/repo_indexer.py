"""兼容 shim：`repo_indexer` 的实现已移至 `fpga_toolbox.rtl.repo_indexer`。

这是**别名 shim**（不是转发）：末尾 `install_alias()` 把
`sys.modules["fpga_toolbox.repo_indexer"]` 换成实现模块对象本身，`import fpga_toolbox.repo_indexer
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.repo_indexer import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.repo_indexer`。
"""

from __future__ import annotations

from fpga_toolbox.rtl.repo_indexer import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐。
from fpga_toolbox.rtl.repo_indexer import annotations  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import hashlib  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import json  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import re  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import tempfile  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import deque  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import Path  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import Any  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import Dict  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import List  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import Optional  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import Set  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import Tuple  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import SVModuleAST  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import parse_sv_file  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import slang_instantiation_targets  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import sv_tokenize  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import err_result  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import ok_result  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import VHDL_EXTS  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import parse_vhdl_file  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import RTL_EXTS  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _DEFAULT_IGNORE_DIRS  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _walk_source_files  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import HDR_EXTS  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _INC_RE  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _PKG_DEF_RE  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _PKG_IMPORT_RE  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _IFACE_DEF_RE  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _NON_INST  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _find_instantiations  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _parse_param_override  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _find_instantiation_params  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _module_body  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _build_index_context  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _compute_repo_fingerprint  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import tool_index_repo  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _resolve_include  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _collect_header  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import _stub_rel_set  # noqa: F401
from fpga_toolbox.rtl.repo_indexer import tool_resolve_deps  # noqa: F401


def _cli() -> int:
    """`python fpga_toolbox/repo_indexer.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 执行实现模块自己的 __main__ 块（而非复制其逻辑）：有些入口带条件
    分支（如 repo_indexer 按 --target-module 决定走 index_repo 还是 resolve_deps），
    复制会漏。runpy 保留全部条件逻辑。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.rtl.repo_indexer")
    return 0


if __name__ == "__main__":
    _cli()

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.repo_indexer", "fpga_toolbox.rtl.repo_indexer")

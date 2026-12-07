"""兼容 shim：`repo_indexer` 的实现已移至 `fpga_toolbox.rtl.repo_indexer`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.repo_indexer"]` 换成实现模块对象本身，`import fpga_toolbox.repo_indexer
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.repo_indexer import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.rtl.repo_indexer`。
"""

from __future__ import annotations

from fpga_toolbox._compat_shim import install_alias
from fpga_toolbox.rtl.repo_indexer import *  # noqa: F401,F403
from fpga_toolbox.rtl.repo_indexer import (
    _DEFAULT_IGNORE_DIRS,  # noqa: F401
    _IFACE_DEF_RE,  # noqa: F401
    _INC_RE,  # noqa: F401
    _NON_INST,  # noqa: F401
    _PKG_DEF_RE,  # noqa: F401
    _PKG_IMPORT_RE,  # noqa: F401
    HDR_EXTS,  # noqa: F401
    RTL_EXTS,  # noqa: F401
    VHDL_EXTS,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Set,  # noqa: F401
    SVModuleAST,  # noqa: F401
    Tuple,  # noqa: F401
    _build_index_context,  # noqa: F401
    _collect_header,  # noqa: F401
    _compute_repo_fingerprint,  # noqa: F401
    _find_instantiation_params,  # noqa: F401
    _find_instantiations,  # noqa: F401
    _module_body,  # noqa: F401
    _parse_param_override,  # noqa: F401
    _resolve_include,  # noqa: F401
    _stub_rel_set,  # noqa: F401
    _walk_source_files,  # noqa: F401
    annotations,  # noqa: F401
    deque,  # noqa: F401
    err_result,  # noqa: F401
    hashlib,  # noqa: F401
    json,  # noqa: F401
    ok_result,  # noqa: F401
    parse_sv_file,  # noqa: F401
    parse_vhdl_file,  # noqa: F401
    re,  # noqa: F401
    slang_instantiation_targets,  # noqa: F401
    sv_tokenize,  # noqa: F401
    tempfile,  # noqa: F401
    tool_index_repo,  # noqa: F401
    tool_resolve_deps,  # noqa: F401
)

install_alias("fpga_toolbox.repo_indexer", "fpga_toolbox.rtl.repo_indexer")



def _cli() -> int:
    """`python fpga_toolbox/repo_indexer.py ...` 直接跑本 shim 时，委派给实现的 __main__。

    用 runpy 之外的方式（见 _compat_shim.run_impl_main）：取实现 __main__ 块源码、
    把相对 import 重写成绝对后 exec，忠实复刻入口（含 repo_indexer 条件分支），
    且不触发 runpy 的双导入 RuntimeWarning。
    """
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.rtl.repo_indexer")
    return 0


if __name__ == "__main__":
    _cli()

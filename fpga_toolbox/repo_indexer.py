"""兼容 shim：`repo_indexer` 的实现已移至 `fpga_toolbox.rtl.repo_indexer`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.repo_indexer"]` 换成实现模块对象本身，`import fpga_toolbox.repo_indexer
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.repo_indexer import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.rtl.repo_indexer`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/repo_indexer.py ...`），sys.path[0] 是
# fpga_toolbox/ 而非 repo root，下面的 fpga_toolbox.* import 会 ModuleNotFoundError
# （CI 实测）。故在任何 fpga_toolbox import 之前先把 repo root 插进 sys.path。
# 这必须位于顶部 import 之前，故本文件顶部 import 触发 E402 —— 由 pyproject 的
# per-file-ignores 针对本 shim 显式豁免（与 tests/* 豁免 E501 同一机制）。
from __future__ import annotations  # noqa: E402

import sys as _sys  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

from fpga_toolbox._compat_shim import _coverage_exempt, install_alias  # noqa: E402
from fpga_toolbox.rtl.repo_indexer import *  # noqa: F401,F403,E402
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



@_coverage_exempt
def _cli() -> int:
    """`python fpga_toolbox/repo_indexer.py ...`：委派给实现的 __main__（保留条件分支）。"""
    from fpga_toolbox._compat_shim import run_impl_main
    run_impl_main("fpga_toolbox.rtl.repo_indexer")
    return 0


if __name__ == "__main__":
    _cli()

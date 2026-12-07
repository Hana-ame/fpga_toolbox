"""兼容 shim：`suggest_mutations` 的实现已移至 `fpga_toolbox.validation.suggest_mutations`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.suggest_mutations"]` 换成实现模块对象本身，`import fpga_toolbox.suggest_mutations
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.suggest_mutations import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.validation.suggest_mutations`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/suggest_mutations.py ...`），sys.path[0] 是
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
from fpga_toolbox.validation.suggest_mutations import *  # noqa: F401,F403,E402
from fpga_toolbox.validation.suggest_mutations import (
    _MUTATION_OPS,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    _mask_comments_and_strings,  # noqa: F401
    _suggest_from_source,  # noqa: F401
    annotations,  # noqa: F401
    err_result,  # noqa: F401
    json,  # noqa: F401
    ok_result,  # noqa: F401
    random,  # noqa: F401
    re,  # noqa: F401
    tool_suggest_mutations,  # noqa: F401
)

install_alias("fpga_toolbox.suggest_mutations", "fpga_toolbox.validation.suggest_mutations")


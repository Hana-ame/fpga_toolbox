"""域重组的兼容层：让旧模块路径直接「别名」到新位置的实现模块。

## 为什么需要（不是简单的转发 shim）

架构归类把实现移进了域子包（``report/`` / ``validation/`` / ``rtl/`` ...），
但全库有 170+ 处 ``from fpga_toolbox.<旧模块> import ...``，其中**测试会直接
monkeypatch 旧模块的属性**，例如::

    import fpga_toolbox.self_auditor as _sa
    _sa.tool_lint_tb = lambda *a, **k: {...}   # 打桩，看 audit_harness 会不会抓到

若旧路径只是「``import *`` + 显式 re-export」的转发 shim，则 shim 与实现是
**两个不同模块对象**：patch 的是 shim 的属性，而实现模块在 ``from ..tb_linter
import tool_lint_tb`` 时已经把函数绑进**自己的**命名空间，patch 根本影响不到
实现 —— 测试会静默地测了个寂寞（实测 ``test_regression`` 的 E040 用例就是这么
被抓住的）。移动前二者是同一文件，patch 天然生效。

## 解法：sys.modules 别名

让旧路径在导入完成后，用**实现模块对象本身**替换 ``sys.modules`` 里的旧条目::

    sys.modules['fpga_toolbox.self_auditor'] = <validation.self_auditor 模块对象>

于是 ``import fpga_toolbox.self_auditor as _sa`` 拿到的**就是实现模块对象**，
``_sa`` 与 ``fpga_toolbox.validation.self_auditor`` 是同一对象，monkeypatch、
``isinstance``、模块级缓存全部与移动前**逐字节等价**。shim 文件里先显式把实现的
名字搬进来（让 ``from fpga_toolbox.<旧> import X`` 在别名替换前也能解析到 X），
执行到 ``alias_to_impl(...)`` 时再整体换成实现对象。

每个 shim 文件末尾都会调用 :func:`install_alias`；各域包的 ``__init__`` 会
import 自己的 shim，保证「先 import 子模块再 import 旧路径」的顺序下别名也已就位。
"""

from __future__ import annotations

import ast
import importlib
import re
import sys
from pathlib import Path
from typing import List


def _coverage_exempt(fn):
    """标记「覆盖率不可达」的胶水函数（供 verify_invariants Layer 4 识别）。

    no-op 装饰器：只在源码里留一个可被门禁 AST 识别的记号。Layer 4 的
    ``_iter_functions_with_tool_requirements`` 看到 ``@_coverage_exempt`` 就把该
    函数从覆盖率分母剔除（列入 skipped，保持可见而非静默放宽）。

    为什么需要：shim 的 ``_cli`` / 本模块的 ``run_impl_main`` 只在「把 shim 当
    脚本跑（子进程）」时执行，而 Layer 4 的 ``trace`` 只统计进程内执行，故它们
    永远算未覆盖 —— 属**结构性不可达**，不是真缺口。
    """
    return fn


def top_level_bindings(impl_module_file: Path) -> List[str]:
    """枚举实现模块顶层绑定的全部名字：def/class/常量 + import 进来的名字。

    必须包含 **import 进来的**名字 —— 例如旧 ``waveform_diag`` 命名空间里有
    ``_ready_of``（它 ``from .waveform_scan import _ready_of``），既有调用方
    会 ``from fpga_toolbox.waveform_diag import _ready_of``，漏掉就 ImportError。
    """
    tree = ast.parse(impl_module_file.read_text(encoding="utf-8"))
    names: List[str] = []
    seen = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            cand = [node.name]
        elif isinstance(node, ast.Assign):
            cand = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            cand = [node.target.id]
        elif isinstance(node, ast.ImportFrom):
            cand = [a.asname or a.name for a in node.names if a.name != "*"]
        elif isinstance(node, ast.Import):
            cand = [a.asname or a.name.split(".")[0] for a in node.names]
        else:
            continue
        for n in cand:
            if n and n not in seen:
                seen.add(n)
                names.append(n)
    return names


def install_alias(old_name: str, impl_name: str) -> None:
    """把 ``sys.modules[old_name]`` 替换成实现模块对象（就地别名），并搬入名字。

    必须由 shim 模块**自身**在末尾调用（此时 ``old_name`` 已在 ``sys.modules``
    且指向 shim），把 shim 的位置换成实现对象。
    """
    impl = importlib.import_module(impl_name)
    shim = sys.modules.get(old_name)
    if shim is not None:
        for n in top_level_bindings(Path(impl.__file__)):
            if hasattr(impl, n):
                setattr(shim, n, getattr(impl, n))
    # 关键：让旧路径从此指向实现模块对象本身（同一对象）
    sys.modules[old_name] = impl


@_coverage_exempt
def run_impl_main(impl_name: str) -> None:
    """执行实现模块自己的 ``__main__`` 块（给 shim 的 ``__main__`` 入口用）。

    ``python fpga_toolbox/<old>.py ...`` 会把 shim 当 ``__main__`` 执行。不能复制
    实现的入口逻辑（有的是带条件分支的，如 repo_indexer 按 ``--target-module``
    决定走 index_repo 还是 resolve_deps），要**跑实现模块的 ``__main__`` 块本身**。

    不能用 ``runpy.run_module``：实现模块已被 shim 的 re-export 加载进
    ``sys.modules``，runpy 再执行会触发 ``RuntimeWarning: found in sys.modules``
    （CI 有专门守卫查这个）。改用 AST 取出实现的 ``__main__`` 块源码，把其中的
    **相对 import 重写成绝对**（``from ..cli`` -> ``from fpga_toolbox.cli``，
    shim 在包顶层，``..`` 越界），再在实现模块的全局命名空间里 exec —— 既忠实
    复刻实现的入口逻辑，又不重复加载模块。

    :param impl_name: 实现模块全名，如 ``fpga_toolbox.rtl.repo_indexer``。
    """
    impl = importlib.import_module(impl_name)
    tree = ast.parse(Path(impl.__file__).read_text(encoding="utf-8"))
    main_src = None
    for node in tree.body:
        if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            main_src = ast.unparse(node.body)
            break
    if main_src is None:
        return
    # 重写相对 import：`from ..X` / `from .X` -> `from fpga_toolbox.X`（shim 在顶层，
    # 相对层级越界；实现的 __main__ 里只可能 import cli/core 这类跨域模块）。
    main_src = re.sub(r"from \.+([a-z_]+)", r"from fpga_toolbox.\1", main_src)
    exec(compile(main_src, impl.__file__, "exec"), vars(impl))
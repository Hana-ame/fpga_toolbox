"""Verilog-2001 / SystemVerilog 词法 + 递归下降解析 + 可选 slang AST 后端。

门面模块（v0.8.0）：实现已拆为三个聚焦层 ——
  * ``core/lexer.py``          — 词法层 + 共享 AST 节点 + 常量表达式求值
  * ``core/builtin_parser.py`` — 内置递归下降解析器 + interface/modport 补齐
  * ``core/slang_backend.py``  — 可选 slang 子进程 AST 后端
本模块原样 re-export 稳定公共 API，所有既有 import 点无需改动。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, List, Optional

from .builtin_parser import SVModuleParser, _enrich_from_builtin, _read_rtl
from .lexer import SVModuleAST, SVPortAST, SVToken, eval_int_expr, sv_tokenize
from .slang_backend import (
    # 刻意的再导出：tests/test_repo_and_sandbox_coverage.py 按
    # `from fpga_toolbox.core.sv_parser import _find_slang_context` 取它。
    # ruff F401 会删掉（已实测打断测试），故 noqa 保留。
    _find_slang_context,  # noqa: F401
    _parse_with_slang,
    slang_instantiation_targets,
)


def parse_sv_file(
    rtl_path: Path,
    backend: str = "auto",
    diagnostics: Optional[List[str]] = None,
    staged_rtl_files: Optional[List[str]] = None,
    project_ctx: Any = None,
    defines: Optional[List[str]] = None,
) -> List[SVModuleAST]:
    """Parse an RTL file using slang AST when available (backend='auto'/'slang'), else builtin parser.

    当 slang 不可用或解析失败而回退到 builtin 时，把原因追加到 `diagnostics`
    （若调用方提供该 list）。这样「slang 后端没生效」对调用方是可见信号，
    而不是静默回退——否则「可选 slang AST 后端」就是虚报。
    """
    if backend in ("auto", "slang"):
        slang_bin = shutil.which("slang")
        if slang_bin:
            slang_mods, slang_diags = _parse_with_slang(
                rtl_path, slang_bin, staged_rtl_files, project_ctx)
            if slang_mods:
                # 已知限制（实测）：slang 12.x 的 ast-json 不导出 InterfacePort
                # 的 interfaceDef/modport。用 builtin 补齐 slang 结果里为空的
                # interface 端口。
                slang_list = list(slang_mods)
                _enrich_from_builtin(rtl_path, slang_list)
                if diagnostics is not None:
                    diagnostics.extend(slang_diags)
                return slang_list
            if diagnostics is not None:
                diagnostics.extend(slang_diags)
                diagnostics.append(
                    f"slang backend produced no modules for {rtl_path.name}; "
                    "falling back to builtin parser"
                )
        elif diagnostics is not None:
            diagnostics.append("slang not found on PATH; using builtin parser")
        if backend == "slang":
            raise RuntimeError("Requested parser backend 'slang' is unavailable or failed to parse.")
    # ---- builtin 后端的条件编译支持（审计一.1）----
    # slang 后端通过 `-D` 支持宏；builtin 后端此前**完全不支持**（`strip_comments`
    # 把所有 ` 开头的行整行丢弃），于是 `` `ifdef `` 切换的端口位宽会解析成 1。
    # 这在零 EDA / 无 slang 的机器上是**默认行为**，而 README 承诺「零 EDA 强
    # 依赖，仅 PyYAML」—— 等于把审计承诺绑死在一个可选依赖上。
    #
    # 宏来源优先级：显式 `defines` 参数 > project_ctx.defines（filelist 的
    # `+define+` / -D）。两者都为空时**仍然预处理** —— "没有任何宏"正意味着
    # "所有 `ifdef 都不成立"，那是有效结论，不能跳过（第一版跳过，结果两个
    # 分支的内容都被保留）。
    _defines = list(defines or [])
    if not _defines and project_ctx is not None:
        _defines = [str(d) for d in (getattr(project_ctx, "defines", None) or [])]
    return SVModuleParser(
        sv_tokenize(_read_rtl(rtl_path, diagnostics), _defines or None),
        str(rtl_path)).parse_all()


__all__ = [
    "SVToken",
    "SVPortAST",
    "SVModuleAST",
    "sv_tokenize",
    "eval_int_expr",
    "SVModuleParser",
    "parse_sv_file",
    "slang_instantiation_targets",
    "_read_rtl",
    "_enrich_from_builtin",
]


# `shutil` 仅被 parse_sv_file 使用；显式导入以保持与原模块相同的 import 表面。
import shutil  # noqa: E402

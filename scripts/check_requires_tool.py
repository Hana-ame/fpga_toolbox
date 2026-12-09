#!/usr/bin/env python3
"""门禁清单完整性与「代码-门禁单向解耦」校验。

检查三件事：
1. **清单中的外部工具门控条目均有依据**（`scripts/gate_config.py:TOOL_GATED_FUNCTIONS`）：
   每个声明依赖外部 EDA 工具的函数必须真实存在，且其函数体（不含 docstring）包含
   真实的外部调用证据（`subprocess.` / `shutil.which(...)` / `os.system` 等，或调用
   另一个同样在清单中的函数）。防止纯函数被误填进清单而稀释 Layer 4 覆盖率分母。
2. **清单中的结构豁免条目均真实存在且附有理由**（`COVERAGE_EXEMPT_FUNCTIONS`）：
   防止函数重命名/删除后清单里残留死条目。
3. **生产包 `fpga_toolbox/` 对门禁零感知**（单向依赖守卫）：
   禁止在 `fpga_toolbox/` 中重新定义、导入或使用 `@_requires_tool` /
   `@_coverage_exempt` 等门禁专用符号。

用法：
    python3 scripts/check_requires_tool.py            # 报告
    python3 scripts/check_requires_tool.py --strict   # 有问题则退出码 1
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "fpga_toolbox"

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_config import (  # noqa: E402
    COVERAGE_EXEMPT_FUNCTIONS,
    FORBIDDEN_GATE_SYMBOLS,
    TOOL_GATED_FUNCTIONS,
)

#: 函数体里出现这些片段，说明它真的在跟外部工具打交道。
_EXTERNAL_MARKERS = (
    "subprocess.",
    "os.system",
    "os.popen",
    "os.exec",
    "os.spawn",
    "Popen(",
)


def _body_without_docstring(node: ast.AST) -> List[ast.stmt]:
    body = list(getattr(node, "body", []) or [])
    if body and isinstance(body[0], ast.Expr):
        v = body[0].value
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            body = body[1:]
    return body


def _segment(src_lines: List[str], node: ast.AST) -> str:
    """取节点的函数体源码（从第一个 body 语句到 end_lineno）。"""
    body = _body_without_docstring(node)
    if not body:
        return ""
    start = body[0].lineno - 1
    end = getattr(node, "end_lineno", None) or body[-1].lineno
    return "\n".join(src_lines[start:end])


def _called_names(node: ast.AST) -> Set[str]:
    """函数体内所有被调用的名字（用于识别「调用了另一个清单函数」）。"""
    names: Set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            f = sub.func
            if isinstance(f, ast.Name):
                names.add(f.id)
            elif isinstance(f, ast.Attribute):
                names.add(f.attr)
    return names


def _find_function(tree: ast.AST, func_name: str) -> Optional[ast.AST]:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            return node
    return None


def _check_function_evidence(
    node: ast.AST,
    src_lines: List[str],
    tools: Tuple[str, ...],
    all_marked_names: Set[str],
    func_name: str,
) -> Tuple[bool, Dict[str, Any], List[str]]:
    body_src = _segment(src_lines, node)
    direct = [m for m in _EXTERNAL_MARKERS if m in body_src]
    which_hits = [
        t for t in tools
        if f'shutil.which("{t}")' in body_src or f"shutil.which('{t}')" in body_src
    ]
    calls = _called_names(node)
    indirect = sorted(calls & (all_marked_names - {func_name}))
    justified = bool(direct or which_hits or indirect)
    evidence = {
        "direct_calls": direct,
        "shutil_which": which_hits,
        "calls_marked_functions": indirect,
    }
    return justified, evidence, body_src.strip().splitlines()[:4]


def _scan_forbidden_gate_symbols(pkg_root: Path = PKG) -> List[Dict[str, Any]]:
    """扫描生产包 AST，禁止定义/导入/引用任何门禁专用符号。"""
    violations: List[Dict[str, Any]] = []
    forbidden = set(FORBIDDEN_GATE_SYMBOLS)
    for path in sorted(pkg_root.rglob("*.py")):
        src = path.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        rel = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in forbidden:
                violations.append({"file": rel, "lineno": node.lineno, "symbol": node.name, "kind": "def"})
            elif isinstance(node, ast.Name) and node.id in forbidden:
                violations.append({"file": rel, "lineno": node.lineno, "symbol": node.id, "kind": "ref"})
            elif isinstance(node, ast.alias) and node.name in forbidden:
                violations.append({"file": rel, "lineno": node.lineno, "symbol": node.name, "kind": "import"})
    return violations


def analyze(
    tool_gated: Optional[Dict[str, Tuple[str, ...]]] = None,
    coverage_exempt: Optional[Dict[str, str]] = None,
    pkg_root: Path = PKG,
) -> Dict[str, Any]:
    gated_map = TOOL_GATED_FUNCTIONS if tool_gated is None else tool_gated
    exempt_map = COVERAGE_EXEMPT_FUNCTIONS if coverage_exempt is None else coverage_exempt

    findings: List[Dict[str, Any]] = []
    stale_entries: List[str] = []

    all_marked_names: Set[str] = {k.split(":", 1)[1] for k in gated_map if ":" in k}
    parsed_cache: Dict[Path, Tuple[ast.AST, List[str]]] = {}

    def _load(rel_file: str) -> Optional[Tuple[ast.AST, List[str]]]:
        p = ROOT / rel_file
        if not p.is_file():
            return None
        if p not in parsed_cache:
            src = p.read_text(encoding="utf-8", errors="ignore")
            parsed_cache[p] = (ast.parse(src), src.splitlines())
        return parsed_cache[p]

    for key, tools in sorted(gated_map.items()):
        if ":" not in key:
            stale_entries.append(f"{key} (invalid format; expected 'rel/path.py:func_name')")
            continue
        rel_file, func_name = key.split(":", 1)
        loaded = _load(rel_file)
        if loaded is None:
            stale_entries.append(f"{key} (file not found)")
            continue
        tree, src_lines = loaded
        node = _find_function(tree, func_name)
        if node is None:
            stale_entries.append(f"{key} (function not found)")
            continue
        justified, evidence, preview = _check_function_evidence(
            node, src_lines, tuple(tools), all_marked_names, func_name
        )
        findings.append({
            "file": rel_file,
            "function": func_name,
            "lineno": node.lineno,
            "tools": list(tools),
            "justified": justified,
            "evidence": evidence,
            "body_preview": preview,
        })

    for key, reason in sorted(exempt_map.items()):
        if ":" not in key:
            stale_entries.append(f"{key} (invalid exempt format)")
            continue
        rel_file, func_name = key.split(":", 1)
        loaded = _load(rel_file)
        if loaded is None or _find_function(loaded[0], func_name) is None:
            stale_entries.append(f"{key} (exempt target not found)")
        elif not str(reason).strip():
            stale_entries.append(f"{key} (exempt entry missing reason)")

    forbidden_hits = _scan_forbidden_gate_symbols(pkg_root)

    return {
        "findings": findings,
        "total": len(findings),
        "unjustified": [f for f in findings if not f["justified"]],
        "stale_entries": stale_entries,
        "forbidden_gate_symbols": forbidden_hits,
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Verify gate_config.py entries are backed by real external-tool "
                    "calls and enforce zero gate symbols in fpga_toolbox/.")
    ap.add_argument("--strict", action="store_true",
                    help="Exit non-zero on unjustified/stale entries or gate-code coupling.")
    ap.add_argument("--json", action="store_true", help="Machine-readable output.")
    args = ap.parse_args(argv)

    result = analyze()
    findings = result["findings"]
    bad = result["unjustified"]
    stale = result["stale_entries"]
    forbidden = result["forbidden_gate_symbols"]

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print("=" * 74)
        print("gate_config.py audit (Layer 4 denominator + code/gate decoupling)")
        print("=" * 74)
        hdr = f"{'file:line':<40} {'function':<34} {'tool':<10} verdict"
        print(hdr)
        print("-" * len(hdr))
        for f in sorted(findings, key=lambda x: (x["file"], x["lineno"])):
            loc = f"{f['file']}:{f['lineno']}"
            verdict = "ok" if f["justified"] else "SUSPECT"
            print(f"{loc:<40} {f['function']:<34} {','.join(f['tools']):<10} {verdict}")
        print()
        print(
            f"{result['total']} tool-gated entry(s), {len(bad)} unjustified, "
            f"{len(stale)} stale, {len(forbidden)} forbidden symbol(s) in fpga_toolbox/."
        )
        if bad:
            print("\nSUSPECT entries (no subprocess/shutil.which/gated-call evidence):")
            for f in bad:
                print(f"  - {f['file']}:{f['lineno']} {f['function']} declares={f['tools']}")
        if stale:
            print("\nSTALE entries in scripts/gate_config.py:")
            for s in stale:
                print(f"  - {s}")
        if forbidden:
            print("\nFORBIDDEN gate symbols found inside production package fpga_toolbox/:")
            for v in forbidden:
                print(f"  - {v['file']}:{v['lineno']} ({v['kind']}) {v['symbol']}")
        if not (bad or stale or forbidden):
            print("\nOK: gate_config.py is valid and fpga_toolbox/ is decoupled from gates.")

    if args.strict and (bad or stale or forbidden):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

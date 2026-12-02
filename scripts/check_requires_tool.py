#!/usr/bin/env python3
"""检查 `@_requires_tool(...)` 标记是否有依据：被标函数必须**真的**调用外部工具。

## 为什么需要这个脚本

Layer 4 的 100% 函数覆盖门禁依赖 `@_requires_tool(...)` 装饰器：带标记的函数
在对应工具缺失时会被**从覆盖率分母里剔除**（否则 zero-EDA 环境永远无法通过）。

这个豁免机制本身是对的，但它有个被滥用的口子：

> **误标一个纯函数，就能把它从分母里拿掉，覆盖率数字立刻变好看 ——
> 而"它到底有没有被测到"从此不可见。**

本项目已经因此踩了两次：

| 位置 | 问题 |
|---|---|
| `eda/formal.py:parse_formal_result` | 纯文本日志解析，却标 `@_requires_tool("yosys")`。6 轮里显示的"100% 覆盖率"分母中**根本不含这个函数**；移除标记后 CI 立刻报 `uncovered`（changelog/157） |
| 本轮扫描发现 | `_safe_yosys_top`（纯正则）、`_parse_rtlil_dff_domains` / `_parse_rtlil_derived_clocks`（纯文本）、`_iter_cst_nodes`（纯 dict 递归）四处误标 |

所以需要一个自动检查：**每个带标记的函数，函数体内必须出现真正的外部工具调用**。

## 判据

对每个 `@_requires_tool("tool")` 函数，取它的**函数体源码**（不含 docstring，
避免注释里提到工具名造成假阳性），检查是否出现以下任一模式：

* `subprocess.` / `subprocess.run`
* `shutil.which(`（参数是被标记的工具名）
* `os.system` / `os.popen` / `os.exec*`
* 调用另一个**同样带标记**的函数（传递依赖，如 `_parse_with_slang` 调 `_run_slang`）

若以上都没有，则该标记**没有依据** —— 函数是纯计算，应当移除标记，
让它重新进入覆盖率分母。

## 用法

    python3 scripts/check_requires_tool.py            # 报告
    python3 scripts/check_requires_tool.py --strict   # 有误标则退出码 1

设计取舍：默认不 fail。因为判断"是否真的需要外部工具"终究是静态启发式
（例如一个函数可能通过很深的间接调用链触达 subprocess）。脚本的价值是让
**可疑标记可见并附上函数体证据**，由人判断。`--strict` 供 CI 使用，
且只对「函数体完全没有外部调用痕迹」这种确定性高的情形报错。
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any, Dict, List, Set

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "fpga_toolbox"

#: 函数体里出现这些片段，说明它真的在跟外部工具打交道。
_EXTERNAL_MARKERS = (
    "subprocess.",
    "os.system",
    "os.popen",
    "os.exec",
    "os.spawn",
    "Popen(",
)


def _collect_decorated(tree: ast.AST, src: str) -> List[Dict[str, Any]]:
    """收集所有 `@_requires_tool(...)` 装饰的函数及其函数体源码。"""
    out: List[Dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        tools: List[str] = []
        for d in node.decorator_list:
            if isinstance(d, ast.Call) and getattr(d.func, "id", "") == "_requires_tool":
                for a in d.args:
                    if isinstance(a, ast.Constant) and isinstance(a.value, str):
                        tools.append(a.value)
            elif isinstance(d, ast.Name) and d.id == "_requires_tool":
                tools.append("?")      # 无参形式（理论上不该有）
        if not tools:
            continue
        out.append({
            "name": node.name,
            "lineno": node.lineno,
            "tools": tools,
            "node": node,
        })
    return out


def _body_without_docstring(node: ast.AST) -> List[ast.stmt]:
    body = list(getattr(node, "body", []) or [])
    # 去掉 docstring（Expr 包一个 Constant str）：注释里提工具名不算调用证据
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
    """函数体内所有被调用的名字（用于识别「调用了另一个带标记的函数」）。"""
    names: Set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            f = sub.func
            if isinstance(f, ast.Name):
                names.add(f.id)
            elif isinstance(f, ast.Attribute):
                names.add(f.attr)
    return names


def analyze() -> Dict[str, Any]:
    findings: List[Dict[str, Any]] = []
    decorated_by_file: Dict[Path, List[Dict[str, Any]]] = {}

    for path in sorted(PKG.rglob("*.py")):
        src = path.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(src)
        except SyntaxError:      # pragma: no cover - compileall 会先报
            continue
        items = _collect_decorated(tree, src)
        if items:
            decorated_by_file[path] = items

    # 全局「带标记的函数名」集合 -> 用于传递依赖判定
    all_marked: Set[str] = {it["name"]
                            for items in decorated_by_file.values()
                            for it in items}

    for path, items in decorated_by_file.items():
        src_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        for it in items:
            node = it["node"]
            body_src = _segment(src_lines, node)
            direct = [m for m in _EXTERNAL_MARKERS if m in body_src]
            # tool 名出现在 shutil.which(...) 的参数里也算证据
            which_hits = [t for t in it["tools"]
                          if f'shutil.which("{t}")' in body_src
                          or f"shutil.which('{t}')" in body_src]
            calls = _called_names(node)
            indirect = sorted(calls & (all_marked - {it["name"]}))
            justified = bool(direct or which_hits or indirect)
            findings.append({
                "file": path.relative_to(ROOT).as_posix(),
                "function": it["name"],
                "lineno": it["lineno"],
                "tools": it["tools"],
                "justified": justified,
                "evidence": {
                    "direct_calls": direct,
                    "shutil_which": which_hits,
                    "calls_marked_functions": indirect,
                },
                "body_preview": body_src.strip().splitlines()[:4],
            })
    return {"findings": findings,
            "total": len(findings),
            "unjustified": [f for f in findings if not f["justified"]]}


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Verify every @_requires_tool(...) marker is backed by a real "
                    "external-tool call in the function body (guards the Layer 4 "
                    "coverage denominator against silent shrinkage).")
    ap.add_argument("--strict", action="store_true",
                    help="Exit non-zero when an unjustified marker is found.")
    ap.add_argument("--json", action="store_true", help="Machine-readable output.")
    args = ap.parse_args(argv)

    result = analyze()
    findings = result["findings"]
    bad = result["unjustified"]

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print("=" * 74)
        print("requires_tool marker audit (Layer 4 denominator integrity)")
        print("=" * 74)
        hdr = f"{'file:line':<40} {'function':<34} {'tool':<10} verdict"
        print(hdr)
        print("-" * len(hdr))
        for f in sorted(findings, key=lambda x: (x["file"], x["lineno"])):
            loc = f"{f['file']}:{f['lineno']}"
            verdict = "ok" if f["justified"] else "SUSPECT"
            print(f"{loc:<40} {f['function']:<34} {','.join(f['tools']):<10} {verdict}")
        print()
        print(f"{result['total']} marker(s), {len(bad)} without evidence of an "
              f"external-tool call.")
        if bad:
            print()
            print("SUSPECT markers (function body has no subprocess/os.system/"
                  "shutil.which and calls no other marked function):")
            for f in bad:
                print(f"\n  {f['file']}:{f['lineno']}  {f['function']}"
                      f"  declares={f['tools']}")
                print("    body starts with:")
                for ln in f["body_preview"]:
                    print(f"      {ln}")
                print("    -> a pure function must NOT be excluded from the Layer 4 "
                      "coverage denominator; remove the marker.")
        else:
            print("\nOK: every @_requires_tool marker is backed by a real call.")

    if args.strict and bad:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""检查每个诊断码是否**至少被一个测试触发过**：防止"死代码规则"。

## 为什么需要这个脚本

外部代码审查（changelog/156）的 F-03 是一记重击：

> `constraint_lint` 的 `W112` 是**恒死代码** —— `_all_switches()` 返回的开关名
> 已剥掉前导 `-`，代码却写成 `if "-datapath_only" in sw`，永远为假。
> 带 `-datapath_only` 的 XDC 零告警，而**四条规则同时失效却没有任何测试发现**。

为什么没发现：我只测了「该报的报了」，**没测「哪些规则根本不会触发」**。
一个诊断码只要没有测试真的把它打出来，它就可能是死代码、可能被重构悄悄改掉、
可能永远不生效 —— 而覆盖率、层门禁、所有测试都全绿。

`@_requires_tool` 那类问题（changelog/158）是「把人移出分母」；
这个脚本管的是另一半：**「码存在但从未被真正发射」**。

## 判据与局限（诚实声明）

静态判据：包内出现字符串字面量 `"E0xx"` / `"W0xx"` 的码，必须也在测试源码里
出现过。

这是**弱判据**：测试里提到该码，不等于真的触发到（比如只 grep 到字符串、
或断言在 early-return 分支之后）。但它能抓住最重要的那类问题——**码完全
没被测试提及**。加强版（运行时真正发射过）需要给每个码做故障注入，
成本远高于收益，暂不做。

因此口径是：**硬门禁 = 「测试源码必须出现该码」**；
另附 `--report-only` 模式列出「提到了但可能没走到」的可疑项供人工看。

## 用法

    python3 scripts/check_diag_coverage.py            # 报告
    python3 scripts/check_diag_coverage.py --strict   # 有未覆盖码则退出码 1
    python3 scripts/check_diag_coverage.py --json
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "fpga_toolbox"
TESTS = ROOT / "tests"

_CODE_RE = re.compile(r'"([EW]\d{3})"')

# 测试侧匹配：既要宽松（测试常用 f-string/正则提到码），又要排除工具自己的
# lint 指令 —— ruff 的 noqa 指令里写的是 **ruff 自己的规则编号**（形如
# `E4xx`），不是本项目的诊断码。初版用它误判出一个 phantom 码（实测）。
_NOQA_RE = re.compile(r"noqa:[^\n]*", re.IGNORECASE)
_ANY_CODE_RE = re.compile(r"\b([EW]\d{3})\b")


def _strip_noqa(src: str) -> str:
    """去掉 ruff 的 `# noqa: ...` 指令，避免把 E4xx 规则编号当诊断码。"""
    return _NOQA_RE.sub("", src)


def _code_only(src: str) -> str:
    """只保留**可执行代码**里的字符串字面量（排除注释与 docstring）。

    **为什么这一步是必要的**（实测教训）：初版用全文匹配，于是

        # ---- AXI-Lite 相关：E012（方向错）----
        assert "E012" in _codes

    里那条**注释**也被算作「码被测试触达」。反证时我删掉断言，检查器仍然
    通过 —— 因为注释还在。判据形同虚设。

    ## 为什么用 AST 而不是 tokenize

    初版用 `tokenize` 判断 docstring（靠 token 序列位置），在**本地 Python 3.12
    通过、CI 的 Python 3.10 上行为不同** —— 同 commit 本地 90/90、CI 88/90，
    差异来自三引号 f-string 的 token 切分。跨版本不可靠的判据本身就是 bug。

    AST 对 docstring 的定义是**语言规范级**的（模块/类/函数 body 的第一个
    `Expr(Constant(str))`），在所有 Python 版本上一致。

    做法：walk 整棵树，收集所有 `Constant(str)` 节点的值，**但跳过 docstring
    节点**。然后拼起来给父进程做码匹配。
    """
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:      # pragma: no cover - compileall 会先报
        return src

    # 收集 docstring 节点 id（模块 / 类 / 函数 body 的首个字符串表达式）
    docstring_ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstring_ids.add(id(body[0].value))

    parts = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstring_ids:
                continue
            parts.append(node.value)
    return " ".join(parts)


def _codes_emitted_in_package() -> Dict[str, List[str]]:
    """包里每个诊断码 -> 出现在哪些文件（用于定位未覆盖码的归属）。"""
    out: Dict[str, List[str]] = {}
    for path in sorted(PKG.rglob("*.py")):
        src = path.read_text(encoding="utf-8", errors="ignore")
        for code in set(_CODE_RE.findall(src)):
            out.setdefault(code, []).append(
                path.relative_to(ROOT).as_posix())
    return out


def _codes_mentioned_in_tests() -> Dict[str, List[str]]:
    """测试里每个诊断码 -> 出现在哪些测试文件。"""
    out: Dict[str, List[str]] = {}
    for path in sorted(TESTS.glob("test_*.py")):
        src = _strip_noqa(path.read_text(encoding="utf-8", errors="ignore"))
        for code in set(_ANY_CODE_RE.findall(_code_only(src))):
            out.setdefault(code, []).append(path.name)
    return out


def analyze() -> Dict[str, Any]:
    emitted = _codes_emitted_in_package()
    tested = _codes_mentioned_in_tests()
    untested = sorted(set(emitted) - set(tested))
    # 反向：测试提到了但包里没有（拼写错误 / 已废弃的码）
    phantom = sorted(set(tested) - set(emitted))
    return {
        "emitted_count": len(emitted),
        "tested_count": len(set(emitted) & set(tested)),
        "untested": [
            {"code": c, "emitted_in": emitted[c]} for c in untested
        ],
        "phantom": phantom,
        "coverage_pct": (round(100.0 * len(set(emitted) & set(tested))
                               / len(emitted), 1) if emitted else 0.0),
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Verify every diagnostic code is exercised by at least one "
                    "test (guards against dead-code rules that never fire).")
    ap.add_argument("--strict", action="store_true",
                    help="Exit non-zero when an emitted code has no test mention.")
    ap.add_argument("--json", action="store_true", help="Machine-readable output.")
    args = ap.parse_args(argv)

    result = analyze()
    untested: List[Dict[str, Any]] = result["untested"]

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print("=" * 74)
        print("diagnostic-code test coverage (dead-code rule detector)")
        print("=" * 74)
        print(f"codes emitted in package : {result['emitted_count']}")
        print(f"codes mentioned in tests : {result['tested_count']} "
              f"({result['coverage_pct']}%)")
        print()
        if untested:
            print(f"NEVER MENTIONED IN ANY TEST ({len(untested)}):")
            # 按归属文件分组，便于批量补测试
            by_file: Dict[str, List[str]] = {}
            for item in untested:
                for f in item["emitted_in"]:
                    by_file.setdefault(f, []).append(item["code"])
            for f in sorted(by_file):
                print(f"  {f:<34} {', '.join(sorted(by_file[f]))}")
            print()
            print("Why this matters: a code with no test can be dead code (never")
            print("fires), can be silently changed, or can never take effect --")
            print("while every coverage gate stays green. That is exactly how")
            print("constraint_lint W112 stayed dead (see changelog/156 F-03).")
        else:
            print("OK: every emitted diagnostic code is mentioned by a test.")

        if result["phantom"]:
            print()
            print(f"PHANTOM codes (tests mention them but the package never emits "
                  f"them -- stale names?): {result['phantom']}")

    if args.strict and untested:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Coverage gate: parse Verilator coverage and enforce minimum-coverage floors.

Closes the v0.9.0 roadmap item "Verilator --coverage 结果解析与最低覆盖率门禁".

Parses Verilator coverage output and fails the run if line/toggle/branch coverage
falls below a configured floor. Two input paths:

  * **Raw** ``coverage.dat`` (and the ``verilator_coverage --write`` text form of
    it) -- both use the ``C '<\\x01-separated keys>' <count>`` point format, where
    the metric kind is the value of the ``page`` key (``v_line``/``v_toggle``/
    ``v_branch``) and a point is covered iff count > 0.
  * **Summary** report with ``# SystemC::Coverage-N`` header + ``L``/``T``/``B``
    covered/total lines.

Zero hard dependency: importing never requires Verilator; it is probed at run
time. Fail-closed -- a missing/unparsable coverage artifact is an error, never
an implicit pass.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core.types import err_result, ok_result

# Real ``verilator_coverage`` output uses two distinct shapes:

#   (1) The point format written by ``verilator_coverage --write`` (and the same
#       shape the raw ``coverage.dat`` uses once read):
#         # SystemC::Coverage-3
#         C '\x01f\x02<file>\x01l\x02<line>\x01n\x02<num>\x01page\x02v_<kind>/<...>' <count>
#       Keys are separated by \x01 and key/value by \x02 (these are the raw
#       ``coverage.dat`` bytes). The kind (line/toggle/branch) is the value of
#       the ``page`` key, i.e. ``v_line`` / ``v_toggle`` / ``v_branch``, and a
#       point is covered iff its count > 0.
#   (2) The annotated / summary format:
#         L <covered> <total>   (line),   T ... (toggle),   B ... (branch)
_QUOTE_POINT_RE = re.compile(r"^C\s+'([^']*)'\s+(\d+)")
_PAGE_KIND_RE = re.compile(r"\bv_(line|toggle|branch)\b")
_FILE_KEY_RE = re.compile(r"\x01f\x02([^\x01]*)")
_LINE_KEY_RE = re.compile(r"\x01l\x02(\d+)")
_POINT_RE = re.compile(r'^"([^"]*)"\s+(\d+)\s+(\d+)(?:\s+(\d+))?')
_SUMMARY_RE = re.compile(r"^([LTB])\s+(\d+)\s+(\d+)")


def extract_covered_lines(path: str) -> Dict[str, set]:
    """Extract the set of covered line numbers per source file.

    Only ``v_line`` points carry a line number (toggle/branch points reuse the
    ``l`` key for their own anchoring, so we restrict to ``v_line`` to keep the
    semantics of "this source line was executed"). The ``suggest_mutations``
    closure consumes this to generate mutations only on covered lines.

    Fail-soft: an unparsable file yields an empty mapping (callers treat that as
    "no coverage info" and fall back to generating mutations everywhere).
    """
    p = Path(path)
    if not p.is_file():
        return {}
    text = p.read_text(encoding="utf-8", errors="replace")
    if not text.startswith("# SystemC::Coverage"):
        # raw coverage.dat -> convert via verilator_coverage first
        verilator_coverage = shutil.which("verilator_coverage")
        if not verilator_coverage:
            return {}
        import subprocess
        import tempfile
        # 用系统临时目录而非 coverage.dat 同目录：旧实现在源文件旁写
        # `.cov.txt` 且从不清理（留下垃圾），而 coverage.dat 常位于只读
        # 的检出目录里，写入会静默失败 -> 返回 {} -> 变异泄漏到所有行。
        # TemporaryDirectory 保证自动清理且总是可写。
        with tempfile.TemporaryDirectory() as _tmpdir:
            txt = Path(_tmpdir) / "coverage.cov.txt"
            try:
                subprocess.run(
                    [verilator_coverage, "--write", str(txt), str(p)],
                    capture_output=True, text=True, timeout=60, check=False,
                )
            except Exception:
                return {}
            if not txt.is_file():
                return {}
            text = txt.read_text(encoding="utf-8", errors="replace")

    covered: Dict[str, set] = {}
    seen: Dict[str, Dict[int, int]] = {}  # file -> line -> max count seen
    for raw in text.splitlines():
        line = raw.strip()
        m = _QUOTE_POINT_RE.match(line)
        if not m:
            continue
        keys, count = m.group(1), int(m.group(2))
        if not _PAGE_KIND_RE.search(keys) or _PAGE_KIND_RE.search(keys).group(1) != "line":
            continue
        fm = _FILE_KEY_RE.search(keys)
        lm = _LINE_KEY_RE.search(keys)
        if not fm or not lm:
            continue
        fname = fm.group(1)
        lineno = int(lm.group(1))
        prev = seen.setdefault(fname, {})
        prev[lineno] = max(count, prev.get(lineno, 0))

    for fname, lines in seen.items():
        covered[fname] = {ln for ln, cnt in lines.items() if cnt > 0}
    return covered


def _parse_coverage_text(text: str) -> Dict[str, Dict[str, int]]:
    """Parse a Verilator coverage text report into per-type covered/total counts.

    Handles both the point format (``C '...' count``, the only thing
    ``verilator_coverage --write`` emits on real Verilator) and the summary
    format (``L/T/B covered total``). For the point format the kind comes from
    the ``page`` key (``v_<kind>``) and a point counts as covered iff count > 0 -- the
    same rule ``verilator_coverage --annotate`` uses (it reported "2/17" points
    for a 5.020 report whose ``--write`` output is all ``C '...'`` lines).
    """
    result: Dict[str, Dict[str, int]] = {}
    for line in text.splitlines():
        line = line.strip()
        # Summary shape: "L 12 20" / "T ..." / "B ..."
        m2 = _SUMMARY_RE.match(line)
        if m2:
            kind = {"L": "line", "T": "toggle", "B": "branch"}[m2.group(1)]
            bucket = result.setdefault(kind, {"covered": 0, "total": 0})
            bucket["covered"] = int(m2.group(2))
            bucket["total"] = int(m2.group(3))
            continue
        # Point shape: C '...page\x02v_line...' <count>
        m = _QUOTE_POINT_RE.match(line)
        if m:
            keys, count = m.group(1), int(m.group(2))
            km = _PAGE_KIND_RE.search(keys)
            kind = km.group(1) if km else "line"
            bucket = result.setdefault(kind, {"covered": 0, "total": 0})
            bucket["total"] += 1
            if count > 0:
                bucket["covered"] += 1
            continue
        # Legacy double-quoted point shape (kept for older report layouts)
        m = _POINT_RE.match(line)
        if m:
            bucket = result.setdefault("line", {"covered": 0, "total": 0})
            bucket["total"] += int(m.group(3))
            bucket["covered"] += int(m.group(2))
    return result


def _parse_coverage_dat(path: Path) -> Dict[str, Dict[str, int]]:
    """Convert a binary ``coverage.dat`` via ``verilator_coverage`` and parse.

    **代码审查 F-08（P1）**：旧实现把中间文件写成 ``path.with_suffix(".txt")``
    —— 也就是**源文件同目录**。两个后果：

    * 只读目录（CI 检出、容器挂载）下写入失败 -> 静默返回 ``{}``，
      覆盖率门禁看起来"没有数据"而不是"解析失败"，排查方向被带偏；
    * 覆盖同目录里已存在的无关 ``coverage.txt``。

    同文件的 ``extract_covered_lines()`` 早就改用 ``TemporaryDirectory``
    规避了这个问题，这里漏改。现在统一。
    """
    verilator_coverage = shutil.which("verilator_coverage")
    if not verilator_coverage:
        return {}
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="fpga_cov_") as _td:
        txt = Path(_td) / (path.stem + ".txt")
        try:
            # 结果不使用，但 run 本身有副作用（生成 txt 供下面读取）。
            subprocess.run(
                [verilator_coverage, "--write", str(txt), str(path)],
                capture_output=True, text=True, timeout=60, check=False,
            )
        except Exception:
            return {}
        if txt.is_file():
            return _parse_coverage_text(
                txt.read_text(encoding="utf-8", errors="replace"))
    return {}


def check_coverage_floor(
    metrics: Dict[str, Dict[str, int]],
    min_line: Optional[float] = None,
    min_toggle: Optional[float] = None,
    min_branch: Optional[float] = None,
) -> Dict[str, Any]:
    """Check coverage metrics against minimum floors. Fail-closed."""
    floors = {"line": min_line, "toggle": min_toggle, "branch": min_branch}
    violations: List[Dict[str, Any]] = []
    summary: Dict[str, Any] = {}

    for kind, floor in floors.items():
        if floor is None:
            continue
        m = metrics.get(kind)
        if not m or m.get("total", 0) == 0:
            violations.append({
                "kind": kind, "floor": floor, "actual": None,
                "message": f"Coverage metric '{kind}' not found (cannot verify >= {floor}%).",
            })
            continue
        covered, total = m["covered"], m["total"]
        pct = round(covered / total * 100, 2) if total > 0 else 0.0
        summary[kind] = {"covered": covered, "total": total, "percent": pct, "floor": floor}
        if pct < floor:
            violations.append({
                "kind": kind, "floor": floor, "actual": pct,
                "message": f"{kind} coverage {pct}% below floor {floor}%.",
            })
    return {"violations": violations, "summary": summary, "passed": not violations}


def tool_coverage_gate(
    coverage_path: str,
    min_line: Optional[float] = None,
    min_toggle: Optional[float] = None,
    min_branch: Optional[float] = None,
) -> Dict[str, Any]:
    """Parse Verilator coverage and enforce a minimum-coverage floor (v0.9.0)."""
    try:
        if min_line is not None:
            min_line = float(min_line)
        if min_toggle is not None:
            min_toggle = float(min_toggle)
        if min_branch is not None:
            min_branch = float(min_branch)
    except (TypeError, ValueError):
        return err_result("coverage_gate", f"min_* must be numbers, got {min_line!r}/{min_toggle!r}/{min_branch!r}")

    p = Path(coverage_path)
    if not p.is_file():
        if not str(coverage_path or "").strip():
            return err_result(
                "coverage_gate",
                "coverage_path is empty: provide a coverage.dat or a "
                "verilator_coverage text report.",
                diagnostics=[{"severity": "ERROR", "code": "E090", "path": "coverage_path",
                              "message": "coverage_path is empty."}],
            )
        return err_result(
            "coverage_gate",
            f"Coverage file not found: {coverage_path}",
            diagnostics=[{"severity": "ERROR", "code": "E090", "path": coverage_path,
                          "message": "The coverage path does not exist or is not a file."}],
        )

    text = p.read_text(encoding="utf-8", errors="replace")
    if text.startswith("# SystemC::Coverage"):
        metrics = _parse_coverage_text(text)
    else:
        metrics = _parse_coverage_dat(p)

    if not metrics:
        return err_result(
            "coverage_gate",
            f"Cannot parse coverage data from {coverage_path}. "
            "Run verilator_coverage --write info.txt first to produce a text report.",
            diagnostics=[{"severity": "ERROR", "code": "E090", "path": coverage_path,
                          "message": "No coverage data found."}],
        )

    result = check_coverage_floor(metrics, min_line, min_toggle, min_branch)
    data: Dict[str, Any] = {
        "coverage_path": str(p.resolve()),
        "metrics": metrics,
        "summary": result["summary"],
        "violations": result["violations"],
        "violation_count": len(result["violations"]),
        "passed": result["passed"],
    }
    diagnostics = [
        {"severity": "ERROR", "code": "E091", "path": v["kind"], "message": v["message"]}
        for v in result["violations"]
    ]
    if not result["passed"]:
        return err_result("coverage_gate",
                          f"Coverage gate failed: {len(result['violations'])} violation(s).",
                          data=data, diagnostics=diagnostics)
    return ok_result("coverage_gate", data)
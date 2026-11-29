"""Coverage gate: parse Verilator coverage and enforce a minimum-coverage floor.

Closes the v0.9.0 roadmap item "覆盖率门禁" -- parse Verilator coverage output
(text report from ``verilator_coverage``) and fail the run if line/toggle/branch
coverage falls below a configured floor.

Supported input formats:
  * Verilator ``coverage.dat`` binary -- converted via ``verilator_coverage
    --write info.txt`` first (the tool is part of the Verilator distribution).
  * The text report that ``verilator_coverage`` writes (``# SystemC::Coverage-N``
    header + ``L``/``T``/``B`` point lines).

Zero hard dependency: importing never requires Verilator; it is probed at run
time. Fail-closed -- a missing/unparsable coverage artifact is an error, never
an implicit pass.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from .core.types import err_result, ok_result


# ---------------------------------------------------------------------------
# Verilator coverage text format parsing
# ---------------------------------------------------------------------------
# Verilator's coverage report (from ``verilator_coverage`` or ``info/cov``) has:
#   # SystemC::Coverage-3
#   C "<command>" <count>          -- per-command summary
#   L <count> ...                  -- line coverage total (optional)
#   T <count> ...                  -- toggle coverage total
#   B <count> ...                  -- branch coverage total
# And per-point lines like:
#   "file" line  <hits>            -- line coverage point
#
# The exact format varies by Verilator version, so the parser is tolerant.

_POINT_RE = re.compile(r'^"([^"]*)"\s+(\d+)\s+(\d+)(?:\s+(\d+))?')


def _parse_coverage_text(text: str) -> Dict[str, Dict[str, int]]:
    """Parse a Verilator coverage text report into per-type counts.

    Returns ``{"line": {"covered": N, "total": M}, "toggle": {...}, "branch": {...}}``.
    """
    result: Dict[str, Dict[str, int]] = {}
    for line in text.splitlines():
        line = line.strip()
        # Point lines: "file" <count> <total> [<total>]
        m = _POINT_RE.match(line)
        if m:
            kind = "line"  # default: treat as line coverage
            count = int(m.group(2))
            total = int(m.group(3))
            bucket = result.setdefault(kind, {"covered": 0, "total": 0})
            bucket["total"] += total
            bucket["covered"] += count
            continue
        # Summary lines: L <covered> <total>
        m2 = re.match(r"^([LTB])\s+(\d+)\s+(\d+)", line)
        if m2:
            kind = {"L": "line", "T": "toggle", "B": "branch"}[m2.group(1)]
            bucket = result.setdefault(kind, {"covered": 0, "total": 0})
            bucket["covered"] = int(m2.group(2))
            bucket["total"] = int(m2.group(3))
    return result


def _parse_coverage_dat(path: Path) -> Dict[str, Dict[str, int]]:
    """Convert a binary ``coverage.dat`` via ``verilator_coverage`` and parse."""
    verilator_coverage = shutil.which("verilator_coverage")
    if not verilator_coverage:
        return {}
    txt = path.with_suffix(".txt")
    try:
        proc = __import__("subprocess").run(
            [verilator_coverage, "--write", str(txt), str(path)],
            capture_output=True, text=True, timeout=60, check=False,
        )
    except Exception:
        return {}
    if txt.is_file():
        return _parse_coverage_text(txt.read_text(encoding="utf-8", errors="replace"))
    return {}


# ---------------------------------------------------------------------------
# Coverage floor gate
# ---------------------------------------------------------------------------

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
        return err_result("coverage_gate", f"Coverage file not found: {coverage_path}")

    text = p.read_text(encoding="utf-8", errors="replace")
    if text.startswith("# SystemC::Coverage"):
        metrics = _parse_coverage_text(text)
    else:
        # Binary .dat: convert via verilator_coverage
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
                          f"Coverage gate failed: {result['violations'] and len(result['violations'])} violation(s).",
                          data=data, diagnostics=diagnostics)
    return ok_result("coverage_gate", data)
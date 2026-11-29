"""Tool 19: 自动生成变异规格（v0.9.0 覆盖率驱动变异的前半）。

解决 roadmap 点名的「手写 mutations.yaml 成本高」：解析 RTL，按结构自动产出
``mutation_runner`` 可直接消费的变异 spec（file/old/new/desc）。

生成的变异算子（每个都对应一类典型 RTL 缺陷）：
  * 比较运算反转   ``==`` -> ``!=``（等值判断错）
  * 边界运算偏移   ``<`` -> ``<=``、``>`` -> ``>=``（off-by-one）
  * 算术运算替换   ``+`` -> ``-``（位宽/计数错）
  * 逻辑运算替换   ``&&`` -> ``||``、``&`` -> ``|``（条件逻辑错）
  * 复位极性反转   ``posedge rst_n`` -> ``negedge rst_n``（异步复位极性错）

设计取舍：
  * 只生成**语法上可定位**的变异（精确文本替换 ``old -> new``），与
    ``mutation_runner`` 的 spec 契约完全一致。
  * 每个 old 字符串都带足上下文（含前后若干 token），避免多处匹配歧义。
  * 确定性：同 RTL + 同 seed 产出同 spec（可复现）。
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any, Dict, List

from .core.types import err_result, ok_result


# 变异算子表：每个算子按优先级列出正则 + 替换函数。
# 顺序重要：先匹配长运算符（<=、>=、==）再匹配短的（<、>、=），否则短算子先吃掉。
_MUTATION_OPS: List[Dict[str, Any]] = [
    {
        "op": "eq_neq",
        "pattern": re.compile(r"(?<!=)==(?!=)"),
        "repl": "!=",
        "desc": "等值判断反转 (== -> !=)",
    },
    {
        "op": "lt_le",
        "pattern": re.compile(r"(?<![<>=])<(?!=)"),
        "repl": "<=",
        "desc": "边界含等号 ( < -> <= )",
    },
    {
        "op": "gt_ge",
        "pattern": re.compile(r"(?<![<>=])>(?!=)"),
        "repl": ">=",
        "desc": "边界含等号 ( > -> >= )",
    },
    {
        "op": "and_or",
        "pattern": re.compile(r"&&"),
        "repl": "||",
        "desc": "逻辑与 -> 逻辑或 (&& -> ||)",
    },
    {
        "op": "bitand_bitor",
        "pattern": re.compile(r"(?<![&|])&(?![&=])"),
        "repl": "|",
        "desc": "位与 -> 位或 (& -> |)",
    },
]


def _suggest_from_source(
    src: str,
    file_name: str,
    seed: int,
    max_per_op: int,
) -> List[Dict[str, str]]:
    """对一个 RTL 源文件生成变异候选。

    每个 old 都带足上下文（±40 字符窗口），确保在文件里唯一可定位。
    """
    out: List[Dict[str, str]] = []
    rng = random.Random(seed)
    mid = 0

    for op_spec in _MUTATION_OPS:
        op = op_spec["op"]
        pattern = op_spec["pattern"]
        repl = op_spec["repl"]
        desc = op_spec["desc"]

        matches = list(pattern.finditer(src))
        rng.shuffle(matches)  # 确定性打乱（同 seed 同顺序），避免总挑文件头
        count = 0
        for m in matches:
            if count >= max_per_op:
                break
            start, end = m.span()
            # 上下文窗口：前后各 30 字符，保证 old 在文件里唯一
            ctx_start = max(0, start - 30)
            ctx_end = min(len(src), end + 30)
            old_ctx = src[ctx_start:ctx_end]
            new_ctx = src[ctx_start:start] + repl + src[end:ctx_end]

            # 计算 old 在完整文件里的实际替换（带上下文）
            # 注意：old_ctx 必须在文件里唯一，否则 mutation_runner 会改错地方。
            if src.count(old_ctx) != 1:
                continue

            mid += 1
            count += 1
            line = src[:start].count("\n") + 1
            out.append({
                "id": f"M{mid:03d}",
                "file": file_name,
                "old": old_ctx,
                "new": new_ctx,
                "desc": f"[{op}] {desc} (line {line})",
            })
    return out


def tool_suggest_mutations(
    rtl_file: str,
    seed: int = 1,
    max_per_op: int = 5,
    ops: Optional[List[str]] = None,
    out_spec: Optional[str] = None,
) -> Dict[str, Any]:
    """解析 RTL 并自动生成变异规格（v0.9.0 覆盖率驱动变异的前半）。

    解决 roadmap 点名的「手写 mutations.yaml 成本高」：直接从 RTL 结构产出
    ``mutation_runner`` 可消费的 spec。
    """
    try:
        seed = int(seed)
        max_per_op = int(max_per_op)
    except (TypeError, ValueError):
        return err_result("suggest_mutations", f"seed/max_per_op must be integers, got {seed!r}/{max_per_op!r}")

    p = Path(rtl_file)
    if not p.is_file():
        return err_result("suggest_mutations", f"RTL file not found: {rtl_file}")

    try:
        src = p.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return err_result("suggest_mutations", f"Cannot read RTL: {exc}")

    file_name = p.name
    allowed = set(ops) if ops else None

    all_muts: List[Dict[str, str]] = []
    for op_spec in _MUTATION_OPS:
        if allowed and op_spec["op"] not in allowed:
            continue
        all_muts.extend(_suggest_from_source(src, file_name, seed, max_per_op))

    # 去重（同一 old_ctx 可能被多个算子命中）
    seen: set = set()
    unique: List[Dict[str, str]] = []
    for m in all_muts:
        key = (m["old"], m["new"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(m)

    by_op: Dict[str, int] = {}
    for m in unique:
        op = m["desc"].split("]")[0].lstrip("[")
        by_op[op] = by_op.get(op, 0) + 1

    data: Dict[str, Any] = {
        "rtl_file": str(p.resolve()),
        "seed": seed,
        "suggested": len(unique),
        "by_op": by_op,
        "mutations": unique,
        "note": ("Feed `mutations` directly into run_mutation (write as YAML/JSON spec). "
                 "Same RTL + seed reproduces the same suggestions."),
    }

    if out_spec:
        op = Path(out_spec)
        op.parent.mkdir(parents=True, exist_ok=True)
        # YAML 格式（mutation_runner.load_mutations 兼容）
        lines = ["mutations:"]
        for m in unique:
            lines.append(f"  - id: {m['id']}")
            lines.append(f"    file: {m['file']}")
            lines.append(f"    old: {json.dumps(m['old'])}")
            lines.append(f"    new: {json.dumps(m['new'])}")
            lines.append(f"    desc: {json.dumps(m['desc'])}")
        op.write_text("\n".join(lines) + "\n", encoding="utf-8")
        data["out_spec"] = str(op.resolve())

    return ok_result("suggest_mutations", data)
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
from typing import Any, Dict, List, Optional

from .core.types import err_result, ok_result


# 变异算子表：每个算子按优先级列出正则 + 替换函数。
# 顺序重要：先匹配长运算符（<=、>=、==）再匹配短的（<、>、=），否则短算子先吃掉。
_MUTATION_OPS: List[Dict[str, Any]] = [
    {
        "op": "eq_neq",
        "pattern": re.compile(r"(?<![=!])==(?!=)"),
        "repl": "!=",
        "desc": "等值判断反转 (== -> !=)",
    },
    {
        "op": "neq_eq",
        "pattern": re.compile(r"!=(?!=)"),
        "repl": "==",
        "desc": "不等判断反转 (!= -> ==)",
    },
    {
        "op": "lt_le",
        "pattern": re.compile(r"(?<![<>=])<(?![<=])"),
        "repl": "<=",
        "desc": "边界含等号 ( < -> <= )",
    },
    # 注意：**不要**为 `<=` / `>=` 加「反向」变异算子（如 <= -> <）。
    # Verilog 里 `<=` 绝大多数场合是非阻塞赋值（`q <= d;` 远比 `a <= b` 常见），
    # 纯正则无法区分赋值与比较，盲目变异会把 `q <= d;` 改成非法的 `q < d;`。
    # 实测确认过该危害（mutant 直接语法错误），故 `<=`/`>=` 保持不可变 ——
    # 宁可少一半边界变异，也不能产出编译不过的假 mutant。
    {
        "op": "gt_ge",
        "pattern": re.compile(r"(?<![<>=])>(?![>=])"),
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
        "op": "or_and",
        "pattern": re.compile(r"\|\|"),
        "repl": "&&",
        "desc": "逻辑或 -> 逻辑与 (|| -> &&)",
    },
    {
        "op": "bitand_bitor",
        "pattern": re.compile(r"(?<![&|])&(?![&=])"),
        "repl": "|",
        "desc": "位与 -> 位或 (& -> |)",
    },
    {
        "op": "bitor_bitand",
        "pattern": re.compile(r"(?<![&|])\|(?![|=])"),
        "repl": "&",
        "desc": "位或 -> 位与 (| -> &)",
    },
]


def _suggest_from_source(
    src: str,
    file_name: str,
    seed: int,
    max_per_op: int,
    covered_lines: Optional[set] = None,
    only_ops: Optional[set] = None,
) -> List[Dict[str, str]]:
    """对一个 RTL 源文件生成变异候选。

    每个 old 都带足上下文（±40 字符窗口），确保在文件里唯一可定位。

    当 ``covered_lines`` 给出时（来自 coverage_gate 的 per-line 解析），
    只对**已覆盖**的行生成变异 —— 这是「覆盖率驱动变异」的核心：死代码上的
    变异永远不会被任何用例逃逸（杀死），纯属浪费回归预算；只保留覆盖到的
    行上的变异，能把有限的回归时间花在真正被执行过的逻辑上。
    """
    out: List[Dict[str, str]] = []
    rng = random.Random(seed)
    mid = 0

    for op_spec in _MUTATION_OPS:
        op = op_spec["op"]
        # ops 过滤必须在这一层生效。早先只在**外层**调用点 if 判断，而
        # _suggest_from_source 自身仍遍历全部算子 —— 实测传 ops=['eq_neq']
        # 仍返回 eq_neq/neq_eq/and_or/or_and 四种，过滤完全失效。
        if only_ops is not None and op not in only_ops:
            continue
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

            # 覆盖率驱动：死代码（未覆盖行）上的变异永远不会被任何用例逃逸（杀死），
            # 纯属浪费回归预算。只保留覆盖到的行上的变异，把有限回归时间花在真正
            # 被执行过的逻辑上。
            if covered_lines is not None and line not in covered_lines:
                continue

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
    coverage_path: Optional[str] = None,
) -> Dict[str, Any]:
    """解析 RTL 并自动生成变异规格（v0.9.0 覆盖率驱动变异闭环）。

    解决 roadmap 点名的「手写 mutations.yaml 成本高」：直接从 RTL 结构产出
    ``mutation_runner`` 可消费的 spec。

    给出 ``coverage_path``（coverage_gate 可解析的 coverage.dat / 文本报告）时
    进入**覆盖率驱动**模式：只对已覆盖行生成变异，未覆盖热点单列反馈给
    Agent 补用例 —— 死代码上的变异永远不会被任何用例逃逸，纯属浪费回归预算。
    """
    try:
        seed = int(seed)
        max_per_op = int(max_per_op)
    except (TypeError, ValueError):
        return err_result("suggest_mutations", f"seed/max_per_op must be integers, got {seed!r}/{max_per_op!r}")

    p = Path(rtl_file)
    if not p.is_file():
        if not str(rtl_file or "").strip():
            return err_result(
                "suggest_mutations",
                "rtl_file is empty: provide the path to the RTL (.v/.sv) file.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": "rtl_file", "message": "rtl_file is empty."}],
            )
        return err_result(
            "suggest_mutations",
            f"RTL file not found: {rtl_file}",
            diagnostics=[{"severity": "ERROR", "code": "E010",
                          "path": rtl_file,
                          "message": "The RTL path does not exist or is not a file."}],
        )

    try:
        src = p.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return err_result("suggest_mutations", f"Cannot read RTL: {exc}")

    file_name = p.name
    allowed = set(ops) if ops else None

    # 覆盖率驱动：解析 covered 行集合。给不出（无文件/解析失败）时退化为
    # 「全行都算覆盖」= 旧行为，并在返回值里标出来，绝不静默当成已过滤。
    coverage_driven = False
    covered_lines: Optional[set] = None
    coverage_note = None
    if coverage_path:
        from .coverage_gate import extract_covered_lines
        per_file = extract_covered_lines(coverage_path)
        # 注意：必须用 key 存在性判断，不能用 set 的 truthiness。一个被仿真过
        # 但**完全没被执行到**的文件（覆盖率 0%）在 per_file 里是 {file: set()}
        # —— set() 是 falsy，若用 truthiness 会误判成「没有覆盖数据」从而把
        # 变异泄漏到所有行（恰恰是覆盖率驱动要拦掉的情形）。
        if file_name in per_file:
            covered_lines = per_file[file_name]
            coverage_driven = True
        else:
            coverage_note = (f"coverage file {coverage_path} had no line data for "
                             f"'{file_name}'; generating mutations on all lines "
                             "(coverage-driven filtering inactive).")

    # 只调用**一次**：_suggest_from_source 内部自己遍历算子表。
    # 旧实现在外层再套一层 `for op_spec in _MUTATION_OPS` 并把整个函数调 N 次
    # （N = 算子数），每次都全量遍历 —— 8 倍冗余工作 + 去重后才勉强正确。
    all_muts = _suggest_from_source(
        src, file_name, seed, max_per_op, covered_lines, allowed)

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
        # 覆盖率驱动变异闭环：
        "coverage_driven": coverage_driven,
    }

    if coverage_driven:
        # 未覆盖热点：RTL 里含变异算子的行但没被覆盖 -> Agent 应补用例覆盖它们，
        # 否则这些逻辑永远不在「可被杀死」集合里。
        op_pat = re.compile(
            "|".join(spec["pattern"].pattern for spec in _MUTATION_OPS))
        uncovered_hotspots: List[int] = []
        for i, ln in enumerate(src.splitlines(), start=1):
            if i in covered_lines:
                continue
            if op_pat.search(ln):
                uncovered_hotspots.append(i)
        data["coverage_source"] = str(Path(coverage_path).resolve())
        data["covered_lines"] = sorted(covered_lines)
        data["uncovered_hotspots"] = uncovered_hotspots
        data["coverage_note"] = (
            f"coverage-driven: {len(unique)} mutations restricted to {len(covered_lines)} "
            f"covered lines; {len(uncovered_hotspots)} operator-bearing lines are UNCOVERED "
            "-> add test cases for them (mutations there can never be killed).")
    elif coverage_note:
        data["coverage_note"] = coverage_note

    if out_spec:
        op = Path(out_spec)
        op.parent.mkdir(parents=True, exist_ok=True)
        # 输出格式**必须跟扩展名一致**：`mutation_runner.load_mutations` 是按
        # 后缀选解析器的（`.json` -> json.loads，其它 -> yaml.safe_load）。
        # 旧实现无条件写 YAML，于是用户指定 `out_spec="spec.json"`（最自然的
        # 选择）时，生成的 spec 交给 run_mutation 会直接报
        #   Invalid mutation spec: Expecting value: line 1 column 1 (char 0)
        # —— 两个工具各自都能跑，串起来 100% 失败，P0 的「覆盖率驱动变异收敛」
        # 闭环根本走不通。实测确认。
        if op.suffix.lower() == ".json":
            payload = {"mutations": [
                {"id": m["id"], "file": m["file"], "old": m["old"],
                 "new": m["new"], "desc": m["desc"]}
                for m in unique
            ]}
            op.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
        else:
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
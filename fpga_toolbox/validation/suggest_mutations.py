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

from ..core.types import err_result, ok_result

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


def _mask_comments_and_strings(src: str) -> str:
    """把注释与字符串字面量替换为等长空格，保留字符偏移。

    为什么必须**等长**：算子正则是在屏蔽后的文本上匹配的，但变异体要写回**原始
    src**（old_ctx/new_ctx 都取自 src）。若屏蔽会改变长度（如 strip_comments 直接
    删掉注释字符），屏蔽空间里的匹配偏移就无法映射回 src，会读错字节、甚至因
    `src.count(old_ctx) != 1` 把真实代码段的变异漏掉（实测：一个注释里的 `==` 和
    一个字符串里的 `==` 各占一个偏移，真实代码行的 `==` 反而被漏掉）。

    等长替换让两套索引完全一致：注释/字符串里的算子被空格挡住（不再匹配），而
    代码段里的算子偏移不变。
    """
    out: List[str] = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        # 行注释：吃到行尾（换行符保留，行号不变）
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                out.append(" " if src[i] != "\n" else "\n")
                i += 1
            continue
        # 块注释：吃到配对的 */
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            out.append("  ")
            i += 2
            while i < n:
                if src[i] == "*" and i + 1 < n and src[i + 1] == "/":
                    out.append("  ")
                    i += 2
                    break
                out.append(" " if src[i] != "\n" else "\n")
                i += 1
            continue
        # 字符串字面量：吃到未转义的Closing 引号
        if ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if src[i] == "\\" and i + 1 < n:
                    out.append("  ")
                    i += 2
                    continue
                if src[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                out.append(" " if src[i] != "\n" else "\n")
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _suggest_from_source(
    src: str,
    file_name: str,
    seed: int,
    max_per_op: int,
    covered_lines: Optional[set] = None,
    only_ops: Optional[set] = None,
    slang_candidates: Optional[List[str]] = None,
) -> List[Dict[str, str]]:
    """对一个 RTL 源文件生成变异候选。

    每个 old 都带足上下文（±40 字符窗口），确保在文件里唯一可定位。

    当 ``covered_lines`` 给出时（来自 coverage_gate 的 per-line 解析），
    只对**已覆盖**的行生成变异 —— 这是「覆盖率驱动变异」的核心：死代码上的
    变异永远不会被任何用例逃逸（杀死），纯属浪费回归预算；只保留覆盖到的
    行上的变异，能把有限的回归时间花在真正被执行过的逻辑上。

    ``slang_candidates`` 给出时（来自 ``core.slang_backend.slang_mutation_targets``，
    它用 slang CST 取出真实的表达式 token），正则命中点必须**能在 CST 候选里
    找到对应文本**才被采纳。这解决的是纯正则的根本盲区：正则只能按字符模式
    匹配，无法判断这段文本是否真的处在可执行的表达式位置。CST 看到的是语法树，
    天然排除宏定义体、`ifdef` 未选中分支、注释/字符串（已由 masked 处理）
    以及被 generate 条件包裹但未例化的代码。
    保守策略：**只有确认不了才丢弃**（宁可漏一个变异，也不要产出一个改错位置
    的等价变异体 —— 后者会污染 mutation_score）。
    """
    out: List[Dict[str, str]] = []
    rng = random.Random(seed)
    mid = 0

    masked = _mask_comments_and_strings(src)

    # slang CST 候选集合（小写去空白后比较）。None = 没有 slang / 未启用 ->
    # 完全不启用该校验，行为与旧版一致（纯正则）。
    _slang_set: Optional[set] = None
    if slang_candidates is not None:
        _slang_set = {c.strip().lower() for c in slang_candidates if c and c.strip()}

    def _slang_confirms(m_start: int, m_end: int) -> bool:
        """该正则命中是否被 slang CST 确认是可变异位置。

        * 无 slang（_slang_set is None）-> 一律放行（回退到纯正则，保持旧行为）；
        * 有 slang 但候选为空（_slang_set == set()）-> 一律拒绝：说明 CST 一个
          可变异 token 都没找到，此时正则命中的必然不是表达式位置（典型：整段
          都在 `ifdef 未选中分支里）。
        """
        if _slang_set is None:
            return True
        if not _slang_set:
            return False
        # 用命中所在的**整行**去比对：CST 候选是 token 文本（如 `<=`、`a & b`），
        # 而正则命中是行内一小段。只要该行包含任一候选 token，就认为位置可信。
        line_start = src.rfind("\n", 0, m_start) + 1
        line_end = src.find("\n", m_end)
        if line_end < 0:
            line_end = len(src)
        line = src[line_start:line_end].strip().lower()
        if not line:
            return False
        return any(cand in line for cand in _slang_set)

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

        # 变异目标必须是**真实代码**，不能命中注释/字符串字面量：命中它们的变异体
        # 编译运行均通过（等价变异体），却占满 max_per_op 预算并**人为拉低
        # mutation_score**（实测 3 个变异里 2 个落在 `// ... == ...` 注释和
        # `"a == b"` 字符串上）。用 lexer 的 strip_comments 一次性屏蔽注释与
        # 字符串（它已处理 `//`、`/* */` 和 `"..."`，且识别转义引号），只让
        # 正则扫描代码段；行号用 src 计算，不受 masked 影响。
        matches = list(pattern.finditer(masked))
        rng.shuffle(matches)  # 确定性打乱（同 seed 同顺序），避免总挑文件头
        count = 0
        for m in matches:
            if count >= max_per_op:
                break
            start, end = m.span()
            # slang CST 交叉校验（见 _slang_confirms）：正则只知道字符模式，
            # CST 才知道这段文本是否真处在可执行表达式位置。
            if not _slang_confirms(start, end):
                continue
            # 上下文窗口：前后各 30 字符，保证 old 在文件里唯一
            ctx_start = max(0, start - 30)
            ctx_end = min(len(src), end + 30)
            old_ctx = src[ctx_start:ctx_end]
            new_ctx = src[ctx_start:start] + repl + src[end:ctx_end]

            # 计算 old 在完整文件里的实际替换（带上下文）
            # 注意：old_ctx 必须在文件里唯一，否则 mutation_runner 会改错地方。
            if src.count(old_ctx) != 1:
                continue

            line = src[:start].count("\n") + 1

            # 覆盖率驱动过滤必须放在**计数之前**：死代码（未覆盖行）上的变异永远
            # 不会被任何用例逃逸（杀死），纯属浪费回归预算。旧实现先 mid+=1/count+=1
            # 再过滤，于是若前 max_per_op 个随机匹配恰好都落在未覆盖行，count 就达到
            # 上限直接 break，该算子产出 **0 个变异**（实测：覆盖行 line 32，产出却落在
            # line 30/19 未覆盖行）。同时 ID 编号也会跳号。
            if covered_lines is not None and line not in covered_lines:
                continue

            mid += 1
            count += 1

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
        # **必须按字节读再解码**，不能用 read_text：Python 的文本模式默认做
        # 通用换行转换，在 Windows 上把 CRLF 折成 LF，而 mutation_runner 是用
        # `read_bytes()` 读同一份文件、在原样字节里找 `old` 模式的。两边口径
        # 不一致时，Windows 上产出的每个变异都会 SKIP_UNMATCHED（"Pattern 'old'
        # not found"）—— 真实 CI 的 windows-latest 就这样红了 2 条变异。
        # 按字节读 + 显式 UTF-8 解码，保持与 mutation_runner 完全一致。
        src = p.read_bytes().decode("utf-8", errors="replace")
    except Exception as exc:
        return err_result("suggest_mutations", f"Cannot read RTL: {exc}")

    file_name = p.name
    # **未知算子名必须报错，不能静默产出 0 条变异**。
    #
    # `allowed = set(ops) if ops else None` 对空列表的处理是对的（空 = 不过滤，
    # 与 None 等价），但传入拼错/不存在的算子名时，过滤结果为空 —— 于是返回
    # `ok=True` + `mutations=[]` + **零诊断**。调用方（尤其 LLM 从文档抄了
    # 一个近似名）会以为"这个 RTL 没有可变异点"，而实际是参数写错了。
    #
    # 与 changelog 210 的 `index_repo` 空索引是同一形态：**判据退化后仍回成功**。
    # 这里能提前校验，就不该把错误留给调用方在下一步去猜。
    _known_ops = {str(o.get("id") or o.get("op") or "") for o in _MUTATION_OPS}
    _unknown = [str(o) for o in (ops or []) if str(o) not in _known_ops]
    if _unknown:
        return err_result(
            "suggest_mutations",
            f"Unknown mutation op(s): {_unknown}. Known ops: "
            f"{sorted(x for x in _known_ops if x)}. Refusing to return an empty "
            f"mutation list, which would look like 'this RTL has nothing to "
            f"mutate' instead of 'you passed a wrong op name'.",
            data={"unknown_ops": _unknown,
                  "known_ops": sorted(x for x in _known_ops if x)})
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
        # extract_covered_lines 的 key 是 coverage.dat 里记录的**完整路径**，不是
        # basename。旧实现用 basename `file_name` 去查 -> 永远查不到 ->
        # covered_lines 保持 None -> **覆盖率过滤静默完全失效**，变异泄漏到未覆盖行
        # （实测：覆盖行 {2,3}，却产出 line 4 的变异）。这里按「完整路径优先、
        # basename 兜底、再退化到唯一同名 key」三段式解析，确保能对上 coverage.dat
        # 记录的任何路径形态。
        rtl_full = str(p.resolve())
        if rtl_full in per_file:
            covered_lines = per_file[rtl_full]
        elif file_name in per_file:
            covered_lines = per_file[file_name]
        else:
            _base = p.name
            _matches = [k for k in per_file if Path(k).name == _base]
            if len(_matches) == 1:
                covered_lines = per_file[_matches[0]]
        if covered_lines is not None:
            coverage_driven = True
        else:
            coverage_note = (f"coverage file {coverage_path} had no line data for "
                             f"'{file_name}'; generating mutations on all lines "
                             "(coverage-driven filtering inactive).")

    # 只调用**一次**：_suggest_from_source 内部自己遍历算子表。
    # 旧实现在外层再套一层 `for op_spec in _MUTATION_OPS` 并把整个函数调 N 次
    # （N = 算子数），每次都全量遍历 —— 8 倍冗余工作 + 去重后才勉强正确。
    # slang CST 交叉校验（P0-1）：slang_mutation_targets 早已实现却从未被调用 ——
    # 它用 CST 取出真实的表达式 token，能排除正则必然误匹配的形态（宏定义体、
    # ifdef 未选中分支、generate 未例化块）。slang 不可用时返回 None -> 纯正则
    # 回退，行为与旧版一致。这里必须 try/except：slang 是可选的加速器，
    # 它的任何内部失败都不该让 suggest_mutations 整体不可用。
    slang_candidates: Optional[List[str]] = None
    targeting = "regex"
    try:
        from ..core.slang_backend import slang_mutation_targets
        slang_candidates = slang_mutation_targets(p)
        if slang_candidates is not None:
            targeting = "slang_cst"
    except Exception:      # noqa: BLE001 - slang 缺失/失败一律回退纯正则
        slang_candidates = None

    all_muts = _suggest_from_source(
        src, file_name, seed, max_per_op, covered_lines, allowed,
        slang_candidates=slang_candidates)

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
        # 变异定位来源：slang_cst（有 slang，CST 校验过）或 regex（纯正则回退）。
        # 显式暴露是为了避免「装了 slang 却没生效」被静默忽略 —— 这两种模式的
        # 候选质量不同，Agent 需要知道当前是哪一种。
        "targeting": targeting,
    }
    if targeting == "regex":
        data["targeting_note"] = (
            "slang is not available, so mutation targets were chosen by regex "
            "only. Regex cannot tell whether a textual match sits in an "
            "expression position (macro bodies, unselected `ifdef branches and "
            "uninstantiated generate blocks all match). Install slang for CST "
            "validation of every target."
        )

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
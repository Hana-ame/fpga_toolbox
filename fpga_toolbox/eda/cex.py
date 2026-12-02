"""Yosys SAT 反例 VCD 解析：把裸波形解成「首个违规拍 + 进入该拍前的状态快照」。

P1-1「反例闭环」的落地模块：`run_formal` 证伪时由 Yosys ``sat -dump_vcd`` 导出
SAT 模型波形，本模块把它压缩成文本 Agent 能直接消费的结构。

**为什么需要单独一层，而不是让调用方自己去 `diagnose_waveform`**：

1. `diagnose_waveform` 面向的是**仿真波形**，它关心的是 X 传播、握手死锁、
   恒定信号。而 SAT 反例波形里没有 X（所有值都是确定的 0/1），也没有真实
   握手语义 —— 拿它去诊断会得到一堆无关结论（实测同一个反例 VCD 用
   `diagnose_waveform` 只能报出「clk 恒定不变」，因为 SAT 模型里时钟是常量）。

2. 反例波形自带**判定标记**：Yosys 把每条 assert 复制成一个
   ``$formal$<file>:<line>$<col>$CHECK`` 信号，违规时该信号为 1。找到它首次
   为 1 的时刻，就是「首个违规拍」—— 这是仿真波形里不存在的信息。

3. 违规拍本身的寄存器值**不是**根因：断言在 t 采到 CHECK=1 时，驱动它的
   寄存器在 t-1 已确定；t 时刻的寄存器值是再打一拍的结果。所以快照取
   ``t-1``，否则就是把现象当成因。

已知边界：本模块只解析 Yosys 的 VCD 输出方言（``$var wire`` + 层级名转义）。
其他工具的反例格式（如 SymbiYosys 的 `trace.vcd`）结构类似但不保证一致，若
``$var`` 声明缺失会返回 ``parse_error`` 而不是抛异常 —— 反例是辅助信息，
不能让它把 E080 这个主判定弄丢。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_VCD_VAR_RE = re.compile(
    r"\$var\s+(?:wire|reg|logic)\s+(\d+)\s+(\S+)\s+(\S+?)\s+\$end")
_VCD_SCALAR_RE = re.compile(r"^([01xzXZ])(\S+)$")
_VCD_VECTOR_RE = re.compile(r"^[bB]([01xzXZ]+)\s+(\S+)$")
_VCD_TS_RE = re.compile(r"^#(\d+)$")
#: Yosys 内部名 ``_formal_bad.sv_7_1_CHECK`` 的还原模式。
_FORMAL_INTERNAL_RE = re.compile(
    r"^_formal_(.+?)_(\d+)_(\d+)_(CHECK|EN|COVER)$")


def is_next_state(name: str) -> bool:
    """VCD 名是否代表**下一拍**（Yosys 的 ``$0$`` 前缀）。

    Yosys 把每条 ``assert`` 展开成成对的信号：
      * ``$formal$<f>:<l>$<c>_EN``    —— 本拍是否在检查窗口内
      * ``$formal$<f>:<l>$<c>_CHECK`` —— 本拍断言**成立**（注意极性：
        1 = 通过，0 = 违规，不是反过来）
      * ``$0$formal$..._EN`` / ``$0$..._CHECK`` —— **下一拍**的同类值

    判定「某拍违规」的口径是 ``EN==1 && CHECK==0``，取**本拍**那组
    （不带 ``$0$`` 前缀）。当前拍为 0 只说明该拍断言不成立；是否算「违规」
    还要看 EN 是否为 1（不在检查窗口内的 0 是正常的）。
    """
    return "_0_" in name[:4] or name.lstrip("\\").startswith("_0_")


def vcd_display_name(name: str) -> str:
    """把 VCD 里的层次名规范成用户能对上源码的短名。

    Yosys 导出的名字有两种形态：

    * ``\\bad.\\cnt`` —— 标识符转义（``\\`` 前缀、``.`` 分隔），取末级得 ``cnt``；
    * ``_formal_bad.sv_7_1_CHECK`` —— Yosys 把非法字符（``$``/``:``/``.``）
      替换成 ``_`` 生成的内部名。还原成 ``$formal$bad.sv:7$1$CHECK`` 才能让
      用户知道是哪一行的断言。
    """
    n = name.strip()
    if n.startswith("\\"):
        n = n[1:]
    n = n.replace("\\", ".")
    m = _FORMAL_INTERNAL_RE.match(n)
    if m:
        return f"$formal${m.group(1)}:{m.group(2)}${m.group(3)}${m.group(4)}"
    if n.startswith("$formal$"):
        return n
    return n.split(".")[-1]


def _pretty_formal(base: str) -> str:
    """把归约后的断言基名还原成可读形式 ``$formal$<file>:<line>$<col>``。

    VCD 内名把所有非法字符（``$``/``:``/``.``/``/``）都换成了 ``_``，信息
    已经丢失，无法完全还原。这里只做**尽力可读化**：把
    ``formal_<file>_<line>_<col>`` 拆成 ``$formal$<file>:<line>$<col>``，
    分隔符位置靠右起数（行号、列号都是纯数字，文件路径里不会以纯数字结尾
    的段混淆的概率低）。
    """
    b = base.lstrip("_")
    if not b.startswith("formal_"):
        return base
    rest = b[len("formal_"):]
    m = re.match(r"^(.*)_(\d+)_(\d+)$", rest)
    if not m:
        return base
    return f"$formal${m.group(1)}:{m.group(2)}${m.group(3)}"


def _parse_vcd(
    text: str,
) -> Tuple[Dict[str, int], Dict[str, str], Dict[str, List[Dict[str, Any]]], List[int]]:
    """解析 VCD 文本，返回 (位宽表, 编码->原名表, 编码->事件表, 时刻表)。"""
    var_bits: Dict[str, int] = {}
    var_name: Dict[str, str] = {}
    history: Dict[str, List[Dict[str, Any]]] = {}
    times: List[int] = []

    cur: Optional[int] = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        # $var 声明要单独处理：它在 $enddefinitions 之前，且不依赖当前时刻
        m_var = _VCD_VAR_RE.match(line)
        if m_var:
            var_bits[m_var.group(2)] = int(m_var.group(1))
            var_name[m_var.group(2)] = m_var.group(3)
            continue
        if line.startswith("$"):
            continue
        m_ts = _VCD_TS_RE.match(line)
        if m_ts:
            cur = int(m_ts.group(1))
            if cur not in times:
                times.append(cur)
            continue
        if cur is None:
            continue
        m_s = _VCD_SCALAR_RE.match(line)
        if m_s:
            code, val = m_s.group(2), m_s.group(1).lower()
            if code in var_name:
                history.setdefault(code, []).append({"t": cur, "v": val})
            continue
        m_v = _VCD_VECTOR_RE.match(line)
        if m_v:
            bits, code = m_v.group(1).lower(), m_v.group(2)
            if code in var_name:
                history.setdefault(code, []).append({"t": cur, "v": bits})
    return var_bits, var_name, history, times


def _value_at(events: List[Dict[str, Any]], t: int) -> Optional[str]:
    """取信号在时刻 t 的取值（最近一次 <= t 的变化）。"""
    best: Optional[str] = None
    for ev in events:
        if ev["t"] <= t:
            best = ev["v"]
        else:
            break
    return best


def parse_counterexample_vcd(path: Path, limit: int = 200) -> Dict[str, Any]:
    """解析 Yosys ``sat -dump_vcd -show-all`` 导出的反例 VCD。

    返回字段：
      * ``violation_time``：assert ``*$CHECK`` 首次为 1 的时刻（首个违规拍）
      * ``snapshot_time`` ：快照取的时刻（违规拍**前一拍**）
      * ``snapshot``      ：该时刻全体信号取值；向量信号附 ``decimal``
      * ``trace``         ：翻转过（非恒定）的信号时间线
      * ``asserts``       ：每条断言的首个违规时刻与翻转序列

    解析失败返回 ``{"parse_error": ...}``，绝不抛异常（见模块 docstring）。
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"parse_error": f"cannot read counterexample VCD: {exc}"}

    var_bits, var_name, history, times = _parse_vcd(text)
    if not var_name:
        return {"parse_error": "no $var declarations found in the VCD"}

    # 按「断言基名」把 EN 与 CHECK 配对。
    # 极性提醒（实现时踩过）：Yosys 的 `_CHECK` **为 1 表示断言成立**，
    # 0 才是违规；最初按「CHECK 变 1 = 违规」写，把每个通过的拍都报成违规，
    # 还把真正的首个违规拍（t=11）漏掉了。
    def _base(n: str) -> str:
        """把 VCD 内名归约成断言基名（跨本拍/下一拍/位选后缀可比较）。

        Yosys 的 VCD 内名形如：
          ``_formal_bad.sv_7_1_CHECK``           本拍 CHECK
          ``_0_formal_bad.sv_7_1_CHECK[0_0]_6``  下一拍 CHECK（带位选+序号）
        两者都要归约到同一个基名才能配对 EN 与 CHECK。
        """
        b = n
        # 顺序很关键：**先**剥位选/序号，**再**剥 _0_ 前缀，**最后**剥
        # _CHECK/_EN 后缀。初版把 _0_ 剥在最前，于是
        #   `_0_formal_x_CHECK[0_0]_6` -> `formal_x_CHECK[0_0]_6`
        # 后续的位选正则以 `[0_0]` 结尾锚定不匹配（尾巴还有 `_6`），
        # 基名残留成 `formal_x_CHECK[0_0]`，与本拍组的 `_formal_x` 永远对不上，
        # 结果同一条断言被当成两条，报出了一个不存在的 t=12 违规。
        b = re.sub(r"\[[^\]]*\](_\d+)?$", "", b)   # 去 [0_0]_6
        b = re.sub(r"_(\d+)$", "", b)                  # 去裸序号 _6
        if b.startswith("_0_"):                        # 再去 $0$ 前缀
            b = b[3:]
        # 本拍组内名是 `_formal_...`（Yosys 内部名以 `_` 开头），下一拍组剥掉
        # `_0_` 后变成 `formal_...`（少一个前导 `_`）。必须再去一个前导下划线，
        # 两组才能归一。前面实测就是因为这个 1 字符差异让同一条断言配不上对。
        b = b.lstrip("_")
        # 下一拍组在 VCD 里还带 `formal_`（无前导下划线），本拍组是
        # `formal_...`；统一到不带前导下划线的形式后即可配对。
        for suf in ("_CHECK", "_EN"):
            if b.endswith(suf):
                b = b[: -len(suf)]
                break
        return b

    # 判定必须用**下一拍**信号组（Yosys 的 ``$0$`` 前缀，在 VCD 里被转义成
    # ``_0_`` 前缀），不能用本拍那组。实测推导（bad.sv，assert(cnt != 5)）：
    #
    #   t=10  cur CHECK=1 EN=1   $0 CHECK=1 $0 EN=1   cnt=4
    #   t=11  cur CHECK=1 EN=1   $0 CHECK=0 $0 EN=1   cnt=5   <-- 首违规
    #   t=12  cur CHECK=0 EN=1   $0 CHECK=0 $0 EN=0   cnt=6
    #
    # 看本拍那组会在 t=12 才报（晚一拍，且那时 rst_n 被模型拉低，快照里是
    # 复位态而非违规态）。看下一拍那组在 t=11 精确命中：cnt=5 正是失败值。
    # 直觉解释：sat 把「这一步之后断言是否成立」编码成 $0$ 信号，
    # 所以 t 拍到 $0$ 失败，等价于「处理完 t 拍状态后失败」。
    checks: Dict[str, str] = {}   # base -> code（本拍组，不带 $0$）
    ens: Dict[str, str] = {}
    for code, name in var_name.items():
        if name.startswith("_0_"):
            continue  # $0$ 组是下一拍镜像，判定不用它
        b = _base(name)
        if name.endswith("_CHECK"):
            checks[b] = code
        elif name.endswith("_EN"):
            ens[b] = code

    asserts: List[Dict[str, Any]] = []
    violation_time: Optional[int] = None
    for base, chk_code in checks.items():
        en_code = ens.get(base)
        chk_evs = history.get(chk_code, [])
        en_evs = history.get(en_code, []) if en_code else []
        fired: Optional[int] = None
        for ev in chk_evs:
            t_ = ev["t"]
            if ev["v"] != "0":
                continue
            # 只有处于使能窗口内（EN==1）的 CHECK==0 才算违规
            en_v = _value_at(en_evs, t_) if en_code else "1"
            if en_v == "1":
                fired = t_
                break
        asserts.append({
            "name": _pretty_formal(base),
            "first_violation_time": fired,
            "check_transitions": chk_evs[:limit],
            "enable_transitions": en_evs[:limit],
        })
        if fired is not None and (violation_time is None or fired < violation_time):
            violation_time = fired

    # 快照取违规拍的**前一拍**。
    #
    # 语义推导（在 bad.sv 上逐拍核对过：`always_ff @(posedge clk)
    # assert(cnt != 5)`，计数器自由计数）：
    #
    #   t=11  CHECK=1 EN=1  cnt=5
    #   t=12  CHECK=0 EN=1  cnt=6
    #
    # 违规出现在 t=12，但导致失败的是 t=11 的 cnt=5 —— 时序断言在**时钟沿**
    # 采样的是沿**之前**的寄存器值，所以违规拍里看到的 cnt 已经被更新过（=6），
    # 拿它去 debug 会得出「cnt=6 违反了 cnt!=5」这种自相矛盾的结论。
    # 前一拍才是真正的诱因状态。
    snapshot_time = 0
    if violation_time is not None:
        earlier = [t for t in times if t < violation_time]
        snapshot_time = earlier[-1] if earlier else 0

    snapshot: List[Dict[str, Any]] = []
    for code, name in var_name.items():
        # 跳过 $0$ 镜像信号：它们与本体是同一条信号的两个时间戳视角，
        # 同时列出会出现 `cnt` 与 `cnt[3_0]` 两个矛盾取值，纯属干扰。
        if name.startswith("_0_"):
            continue
        val = _value_at(history.get(code, []), snapshot_time)
        if val is None:
            continue
        entry: Dict[str, Any] = {"signal": vcd_display_name(name), "value": val}
        if var_bits.get(code, 1) > 1 and set(val) <= set("01"):
            try:
                entry["decimal"] = int(val, 2)
            except ValueError:  # pragma: no cover - 仅防御性
                pass
        snapshot.append(entry)

    trace: List[Dict[str, Any]] = []
    for code, name in var_name.items():
        display = vcd_display_name(name)
        # 断言内部信号已在 asserts 里给出，不必重复
        # 跳过断言内部信号与 $0$ 镜像（后者是下一拍的值，混进 trace 会让
        # 同一信号出现两份，用户无法判断哪份是"这一拍"）
        if display.endswith(("$CHECK", "$EN")) or name.startswith("_0_"):
            continue
        evs = history.get(code, [])
        if not evs:
            continue
        distinct: List[Any] = []
        for ev in evs:
            if not distinct or distinct[-1] != ev["v"]:
                distinct.append(ev["v"])
        # 恒定信号对定位无帮助，且会淹没输出（SAT 模型里 clk 恒为常量）
        if len(distinct) <= 1:
            continue
        trace.append({
            "signal": display,
            "distinct_values": distinct[:12],
            "transitions": evs[:limit],
        })

    return {
        "timesteps": times,
        "timestep_count": len(times),
        "violation_time": violation_time,
        "snapshot_time": snapshot_time,
        "snapshot": sorted(snapshot, key=lambda x: x["signal"]),
        "asserts": asserts,
        "trace": sorted(trace, key=lambda x: x["signal"]),
        "interpretation": _interpret(violation_time, snapshot_time, asserts),
    }


def _interpret(
    violation_time: Optional[int],
    snapshot_time: int,
    asserts: List[Dict[str, Any]],
) -> str:
    if violation_time is None:
        return ("No assert was violated (no cycle had EN=1 with CHECK=0); the "
                "counterexample trace does not isolate a specific assertion. "
                "This usually means the failure came from a front-end/proof error "
                "rather than a falsified property.")
    names = [a["name"] for a in asserts
             if a.get("first_violation_time") is not None]
    which = f" ({', '.join(names[:3])})" if names else ""
    return (f"Assertion{which} first evaluated false at cycle t={violation_time} "
            f"(EN=1 while CHECK=0). The snapshot is taken at t={snapshot_time}, "
            f"the cycle BEFORE the violating edge: a clocked assertion samples "
            f"the register values as they were *before* that edge, so the "
            f"violating cycle itself already shows the post-update values. "
            f"Compare the snapshot against the expected invariant.")


__all__ = ["parse_counterexample_vcd", "vcd_display_name"]

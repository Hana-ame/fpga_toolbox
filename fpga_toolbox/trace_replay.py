"""切面录制回放（Cut-point Trace Capture & Replay）。

## 为什么需要它

分段测试最实用的夹具能力：从**顶层全系统仿真**（或参考模型）里，按模块
实例路径截取某子模块边界的输入/输出序列，然后在独立沙箱里**重放**这些输入，
比对输出是否一致。这样：

* 不需要为每段单独写激励（真实全系统仿真就是激励来源）
* 段级回归能捕获"改动子模块破坏了顶层行为"
* 变异测试可以直接在段级跑（比顶层快一个数量级）

此前只有 `diagnose_waveform`（找 X / 死锁 / 事务摘要），**没有录制与回放**。
评审把它列为 P2 的最后一块。

## 三个环节

1. **捕获（capture）**：从 VCD 按 scope 路径截取信号的完整时序
   ```
   diagnose 的 _scan 已有 value_history；这里按实例路径过滤出边界信号
   ```
2. **导出（export）**：写成可回放的激励文件
   * `.vcd` —— 周期级、精确，但体积大
   * `.json` —— 事务级（每次变化一条），可读、可 diff、便于变异
3. **回放（replay）**：生成一个 SV 驱动，在 `posedge clk` 上按时间推进把
   **输入**信号打到 DUT，并采样**输出**供比对

## 关键设计决策

### 输入 / 输出如何区分

捕获时不知道哪些是输入。两条判据（按可靠性）：

1. **显式指定**：调用方给 `inputs=[...]` / `outputs=[...]`（最可靠）
2. **从 RTL 推断**：解析模块端口方向（`parse_sv_file`）

都没有时**拒绝** —— 猜错方向会让回放注入 DUT 的**输出**，造成多驱动冲突。
这是"宁可显式失败"的又一应用。

### 时间对齐

VCD 的时间是绝对时间戳。回放驱动必须：
* 以**边沿序号**为准（第 N 个 posedge），而不是绝对时间
  —— 否则换仿真器/change timescale 就错位
* 捕获时的边沿序列与回放时的一致性由「同一时钟源」保证

### 为什么导出 .json 而不是只给 .vcd

事务级 JSON 的价值：
* 可读、可 diff（回归时看出"第 7 个周期的输入变了"）
* 体积小（只记变化点，不是每周期）
* 便于**变异**（改一条输入记录就能构造 mutant）

## 限制（写清楚）

* 只支持 VCD/.vcd.gz（FST 需先经 `fst2vcd`，与 `diagnose_waveform` 同口径）
* 回放是**周期级**的：不重放亚周期毛刺（VCD 里同周期多次变化只取末态）
* 不处理 X/Z 的语义传播 —— 重放 X 会把 X 打进 DUT（这是真实行为的还原，
  但会让比对变复杂；导出时标注哪些周期含 X）
"""

from __future__ import annotations

import gzip
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# ---------------------------------------------------------------------------
# VCD 最小解析（复用 waveform_scan 的整体思路，但这里需要**按 scope 过滤**
# 与完整的每信号历史，目标不同所以独立实现）
# ---------------------------------------------------------------------------

_VAR_RE = re.compile(r"^\$var\s+(\w+)\s+(\d+)\s+(\S+)\s+(\S+)(?:\s+\[[^\]]*\])?\s*\$end")
_SCOPE_RE = re.compile(r"^\$scope\s+(\w+)\s+(\S+)\s*\$end")
_UPSCOPE_RE = re.compile(r"^\$upscope\s*\$end")
_ENDDEFS_RE = re.compile(r"^\$enddefinitions\s*\$end")
_TIMESCALE_RE = re.compile(r"^\$timescale\s+(.+?)\s*\$end")
_CHANGE_RE = re.compile(r"^([01xXzZ])(\S+)$")
_BUS_RE = re.compile(r"^[bB]([01xXzZ]+)\s+(\S+)$")


@dataclass
class SignalTrace:
    """一个信号的完整时序。"""

    full_name: str          # `tb.u_dut.psel`
    width: int = 1
    var_type: str = "wire"
    #: [(time, value)]，只记**变化点**（首条是初值）
    changes: List[Tuple[int, str]] = field(default_factory=list)

    def value_at(self, t: int) -> Optional[str]:
        """取 t 时刻的值（最近一次 <= t 的变化）。"""
        val = None
        for ct, cv in self.changes:
            if ct > t:
                break
            val = cv
        return val


@dataclass
class TraceCapture:
    """一次捕获的结果。"""

    scope: str = ""
    timescale: str = ""
    clock: str = ""
    #: 捕获到的信号（按 full_name）
    signals: Dict[str, SignalTrace] = field(default_factory=dict)
    #: 时钟边沿时间点（posedge）
    clock_edges: List[int] = field(default_factory=list)
    max_time: int = 0
    warnings: List[str] = field(default_factory=list)



def parse_vcd_traces(
    path: str | Path,
    scope: str = "",
    signals: Optional[List[str]] = None,
    max_time: Optional[int] = None,
) -> Tuple[Optional[TraceCapture], Optional[str]]:
    """解析 VCD，按 ``scope`` 前缀过滤信号。

    ``scope`` 是**实例路径前缀**（如 ``tb.u_dut``）。空串表示不过滤。
    ``signals`` 是额外的**名字白名单**（basename 或全名，大小写不敏感）。

    返回 ``(capture, error)``；出错时 capture 为 None。
    """
    p = Path(path)
    if not p.is_file():
        return None, f"waveform file not found: {path}"
    cap = TraceCapture(scope=scope)
    want = {s.lower() for s in (signals or [])}

    id_meta: Dict[str, Tuple[str, int, str]] = {}     # id -> (full, width, type)
    scope_stack: List[str] = []
    in_defs = True
    cur_time = 0

    opener = gzip.open if p.name.lower().endswith(".gz") else open
    try:
        fh = opener(p, "rt", encoding="utf-8", errors="replace")
    except OSError as exc:
        return None, f"cannot open waveform: {exc}"

    with fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            if in_defs:
                mt = _TIMESCALE_RE.match(line)
                if mt:
                    cap.timescale = mt.group(1).strip()
                    continue
                ms = _SCOPE_RE.match(line)
                if ms:
                    scope_stack.append(ms.group(2))
                    continue
                if _UPSCOPE_RE.match(line):
                    if scope_stack:
                        scope_stack.pop()
                    continue
                if _ENDDEFS_RE.match(line):
                    in_defs = False
                    continue
                mv = _VAR_RE.match(line)
                if mv:
                    vtype, width_s, idc, name = (mv.group(1), mv.group(2),
                                                 mv.group(3), mv.group(4))
                    full = (".".join(scope_stack) + "." + name
                            if scope_stack else name)
                    id_meta[idc] = (full, int(width_s), vtype)
                continue

            # ---- 值变化 ----
            if line.startswith("#"):
                try:
                    cur_time = int(line[1:])
                except ValueError:
                    pass
                if max_time is not None and cur_time > max_time:
                    break
                cap.max_time = max(cap.max_time, cur_time)
                continue
            if line.startswith("$"):
                continue
            mbus = _BUS_RE.match(line)
            mscalar = _CHANGE_RE.match(line)
            if mbus:
                idc, val = mbus.group(2), mbus.group(1).lower()
            elif mscalar:
                idc, val = mscalar.group(2), mscalar.group(1).lower()
            else:
                continue
            meta = id_meta.get(idc)
            if meta is None:
                continue
            full, width, vtype = meta
            if not _in_scope(full, scope, want):
                continue
            tr = cap.signals.get(full)
            if tr is None:
                tr = SignalTrace(full_name=full, width=width, var_type=vtype)
                cap.signals[full] = tr
            tr.changes.append((cur_time, val))

    if not cap.signals:
        hint = (f"no signals matched scope={scope!r}"
                + (f" / signals={sorted(want)}" if want else ""))
        return None, (
            f"{hint}. The scope prefix must match the VCD hierarchy "
            f"(e.g. 'tb.u_dut'). Pass scope='' to capture everything.")
    return cap, None


def _in_scope(full: str, scope: str, want: Set[str]) -> bool:
    """信号是否属于捕获范围。"""
    if scope:
        s = scope.strip(".")
        if not (full == s or full.startswith(s + ".")):
            return False
    if want:
        return full.lower() in want or full.split(".")[-1].lower() in want
    return True


def find_clock_edges(cap: TraceCapture, clock: Optional[str] = None) -> List[int]:
    """找出时钟的 posedge 时间点。

    ``clock`` 给定时按名字找；否则用启发式（**不猜多时钟**）：
    取切换次数最多的那个 1-bit 信号 —— 真实设计里时钟切换最频繁。

    返回边沿时间列表（升序）。找不到时返回空列表（调用方须处理）。
    """
    target: Optional[SignalTrace] = None
    if clock:
        cand = [v for k, v in cap.signals.items()
                if k.lower() == clock.lower()
                or k.split(".")[-1].lower() == clock.split(".")[-1].lower()]
        if cand:
            target = cand[0]
    else:
        one_bit = [v for v in cap.signals.values() if v.width == 1]
        if one_bit:
            target = max(one_bit, key=lambda s: len(s.changes))
    if target is None or len(target.changes) < 2:
        return []
    edges: List[int] = []
    prev = target.changes[0][1]
    for t, v in target.changes[1:]:
        if prev in ("0", "x", "z") and v == "1":
            edges.append(t)
        prev = v
    return edges


def sample_at_edges(
    cap: TraceCapture,
    edges: List[int],
    sigs: Dict[str, SignalTrace],
) -> Dict[str, List[str]]:
    """在每个边沿处采样信号值。返回 ``{full_name: [值...]}``。

    采样点取边沿**之后**的稳定值（VCD 里 posedge 与 DUT 采样同刻，
    用 ``value_at(edge)`` 取该刻生效值）。
    """
    out: Dict[str, List[str]] = {}
    for name, tr in sigs.items():
        out[name] = [tr.value_at(t) or "x" for t in edges]
    return out


def infer_ports_and_module(
    rtl_file: str | Path,
    module_name: Optional[str] = None,
) -> Tuple[Dict[str, str], str, Optional[str]]:
    """返回 ``({端口: 方向}, 模块名, error)``。

    为什么需要单独一个函数：回放驱动必须例化**真实的 DUT 模块名**。旧实现
    `dut_module=module_name or ""` 在调用方没给 `module_name` 时得到空串，
    渲染出 `dut u_dut (...)` → `Unknown module type: dut`，生成的驱动根本
    编译不过（实测）。
    """
    from .core.sv_parser import parse_sv_file
    p = Path(rtl_file)
    if not p.is_file():
        return {}, "", f"RTL file not found: {rtl_file}"
    try:
        mods = parse_sv_file(p)
    except Exception as exc:      # noqa: BLE001
        return {}, "", f"failed to parse RTL: {exc}"
    if not mods:
        return {}, "", f"no modules found in {rtl_file}"
    mod = mods[0]
    if module_name:
        for m in mods:
            if m.name == module_name:
                mod = m
                break
        else:
            return {}, "", f"module {module_name!r} not found in {rtl_file}"
    dirs = {pt.name: pt.direction for pt in mod.ports
            if pt.direction in ("input", "output", "inout")}
    return dirs, mod.name, None


def classify_captured(
    cap: TraceCapture,
    directions: Dict[str, str],
) -> Tuple[Dict[str, SignalTrace], Dict[str, SignalTrace], List[str]]:
    """把捕获的信号按 RTL 端口方向分成 (输入, 输出, 警告)。

    匹配规则：捕获的全名 basename == 端口名（大小写不敏感）。多命中时
    取**最短路径**那个（最接近目标模块实例），并告警其余候选。
    """
    by_base: Dict[str, List[str]] = {}
    for full in cap.signals:
        by_base.setdefault(full.split(".")[-1].lower(), []).append(full)

    ins: Dict[str, SignalTrace] = {}
    outs: Dict[str, SignalTrace] = {}
    warns: List[str] = []
    for port, d in directions.items():
        cands = by_base.get(port.lower()) or []
        if not cands:
            continue
        if len(cands) > 1:
            warns.append(
                f"port {port!r} matches {len(cands)} captured signals "
                f"({sorted(cands)[:4]}); using the shortest path. Pass an "
                f"explicit signal list / narrower scope to disambiguate.")
        chosen = min(cands, key=lambda s: (s.count("."), s))
        tr = cap.signals[chosen]
        if d == "input":
            ins[chosen] = tr
        elif d == "output":
            outs[chosen] = tr
        else:
            warns.append(
                f"port {port!r} is inout; it is neither replayed as a stimulus "
                f"nor checked as an output.")
    return ins, outs, warns


def build_trace_record(
    cap: TraceCapture,
    edges: List[int],
    inputs: Dict[str, SignalTrace],
    outputs: Dict[str, SignalTrace],
) -> Dict[str, Any]:
    """构造事务级（边沿级）录制记录，可直接 JSON 序列化。

    结构：
        {
          "schema": "ftb.trace.v1",
          "scope": "tb.u_dut",
          "timescale": "1ns",
          "clock_edges": [10, 20, ...],      # **相对边沿序号**更重要
          "signals": {
             "psel": {"dir": "input", "width": 1, "values": ["0","1",...]},
             "pready": {"dir": "output", "width": 1, "values": [...]}
          }
        }

    ``values`` 与 ``clock_edges`` 等长：第 i 个元素是第 i 个 posedge 时刻的
    采样值。这是回放驱动直接消费的形式。
    """
    rec: Dict[str, Any] = {
        "schema": "ftb.trace.v1",
        "scope": cap.scope,
        "timescale": cap.timescale,
        "clock_edges": list(edges),
        "edge_count": len(edges),
        "signals": {},
    }
    in_vals = sample_at_edges(cap, edges, inputs)
    out_vals = sample_at_edges(cap, edges, outputs)
    for full, vals in in_vals.items():
        base = full.split(".")[-1]
        rec["signals"][base] = {
            "dir": "input",
            "width": inputs[full].width,
            "full_name": full,
            "values": vals,
        }
    for full, vals in out_vals.items():
        base = full.split(".")[-1]
        rec["signals"][base] = {
            "dir": "output",
            "width": outputs[full].width,
            "full_name": full,
            "values": vals,
        }
    return rec


def write_trace_json(rec: Dict[str, Any], path: str | Path) -> Path:
    """写出录制记录（UTF-8，缩进 2，键排序）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2, sort_keys=True),
                 encoding="utf-8")
    return p


def read_trace_json(path: str | Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """读回录制记录并做基本校验。"""
    p = Path(path)
    if not p.is_file():
        return None, f"trace file not found: {path}"
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"cannot parse trace JSON: {exc}"
    if not isinstance(rec, dict):
        return None, "trace JSON must be an object"
    if rec.get("schema") != "ftb.trace.v1":
        return None, (f"unsupported trace schema {rec.get('schema')!r}; "
                      f"expected 'ftb.trace.v1'")
    edges = rec.get("clock_edges")
    if not isinstance(edges, list) or not edges:
        return None, "trace has no clock_edges (cannot replay without them)"
    sigs = rec.get("signals")
    if not isinstance(sigs, dict) or not sigs:
        return None, "trace has no signals"
    n = len(edges)
    for name, info in sigs.items():
        vals = (info or {}).get("values")
        if not isinstance(vals, list) or len(vals) != n:
            return None, (f"signal {name!r} has {len(vals or [])} values but "
                          f"there are {n} clock edges")
    return rec, None


def render_replay_driver(
    rec: Dict[str, Any],
    tb_module: str = "trace_replay_tb",
    dut_module: Optional[str] = None,
    clk_port: str = "clk",
    backpressure: Optional[Dict[str, Any]] = None,
) -> str:
    """生成一个 SV 驱动：按记录在 posedge 上把输入打到 DUT，并采样输出。

    设计要点：

    * **按边沿序号推进**，不用绝对时间 —— 换仿真器 / 换 timescale 都不会错位
    * 输入用 `case (edge_idx)` 查表（合成友好、无动态内存）
    * 输出采样进 `observed_<name>` 数组，便于调用方比对
      （驱动只负责「还原激励」，比对逻辑在外部 Python 侧）
    * X/Z 原样还原（忠实重放，但会让比对出现 x 传播 —— 这是必然结果）

    ``backpressure`` —— **随机反压注入**（审计第三部分明确要求的能力：
    "在独立沙箱里重放并注入随机反压/变异"）。结构：

        {"signal": "out_ready",     # 该输入端口在记录里是 ready 类信号
         "probability": 0.3,        # 每拍拉低（反压）的概率
         "seed": 12345,             # 确定性种子（可复现）
         "hold_min": 1,             # 反压至少持续几拍
         "hold_max": 4}             # 至多持续几拍

    为什么必须支持：忠实重放只能验证"同样的输入产生同样的输出"，掩盖了
    **时序弹性**问题 —— 真实下游会随机反压，而 DUT 在反压下的行为（是否正确
    保持数据、是否丢失、是否死锁）恰恰是分段测试最该查的。用确定性种子是为了
    让失败可复现：随机测试不可复现等于没测。

    注入方式：用非线性同余生成器（SV 里没有 `$random` 的确定性等价物，
    且 `$random` 的实现在不同仿真器间不一致）在**每拍**决定是否拉低该信号，
    并保证连续拉低不超过 `hold_max`、满足 `hold_min`。

    **生成要点（第一版踩过的坑，逐条修）**：

    1. 时钟端口可能也在 `inputs` 里（VCD 允许把时钟当信号捕获）。它必须从
       输入列表里**剔除**，否则 `logic pclk` 会被声明两次、端口连接重复。
    2. 不能塞 `._unused(1'b0)` 这种假连接 —— DUT 没有这个端口，直接编译失败。
       端口连接必须只包含**记录里真实存在**的信号。
    3. `observed_*` 要在模块顶部声明，`<name>_cur` 也要在**使用前**声明。
    4. `always #5 <clk> = ...` 里的换行要正确拼接（第一版误用了字符串
       `+ "\n" +`，产生 `always #5 \n pclk = ...` 这种断行）。
    """
    edges: List[int] = list(rec.get("clock_edges") or [])
    n = len(edges)
    sigs: Dict[str, Any] = rec.get("signals") or {}
    # 时钟必须从输入里剔除（否则重复声明）
    _clk_base = clk_port.split(".")[-1]
    ins = {k: v for k, v in sigs.items()
           if (v or {}).get("dir") == "input" and k.lower() != _clk_base.lower()}
    outs = {k: v for k, v in sigs.items() if (v or {}).get("dir") == "output"}
    dut = dut_module or "dut"

    L: List[str] = []
    L.append("// ============================================================")
    L.append("// AUTO-GENERATED TRACE REPLAY DRIVER")
    L.append("// ============================================================")
    L.append(f"// Source scope : {rec.get('scope') or '(all)'}")
    L.append(f"// Clock edges  : {n} posedge(s)")
    L.append(f"// Inputs       : {', '.join(sorted(ins)) or '(none)'}")
    L.append(f"// Outputs      : {', '.join(sorted(outs)) or '(none)'}")
    L.append("//")
    L.append("// This driver REPLAYS captured stimulus. It contains NO reference")
    L.append("// model: compare `observed_*` against the captured output values")
    L.append("// to detect a behavioral change.")
    L.append("// ============================================================")
    L.append(f"module {tb_module};")
    L.append(f"  localparam int EDGE_COUNT = {n};")
    L.append(f"  logic {clk_port} = 1'b0;")

    # ---- 声明：输入 ----
    for name, info in sorted(ins.items()):
        w = int((info or {}).get("width") or 1)
        rng = f" [{w - 1}:0]" if w > 1 else ""
        L.append(f"  logic{rng} {name};")
    # ---- 声明：输出的当前值（在使用前）与采样数组 ----
    for name, info in sorted(outs.items()):
        w = int((info or {}).get("width") or 1)
        rng = f" [{w - 1}:0]" if w > 1 else ""
        L.append(f"  logic{rng} {name}_cur;")
    for name, info in sorted(outs.items()):
        w = int((info or {}).get("width") or 1)
        L.append(f"  logic [{w - 1}:0] observed_{name} [0:EDGE_COUNT-1];")
    L.append("  int edge_idx = 0;")
    L.append("")

    # ---- DUT 例化：只连记录里真实有的端口 ----
    L.append(f"  {dut} u_dut (")
    conns: List[str] = [f".{clk_port}({clk_port})"]
    for name in sorted(ins):
        conns.append(f".{name}({name})")
    for name in sorted(outs):
        conns.append(f".{name}({name}_cur)")
    # 最后一个去掉逗号
    for i, c in enumerate(conns):
        suffix = "," if i < len(conns) - 1 else ""
        L.append(f"    {c}{suffix}")
    L.append("  );")
    L.append("")

    L.append(f"  always #5 {clk_port} = ~{clk_port};")
    L.append("")

    # ---- 随机反压注入（确定性种子，可复现）----
    _bp_sig = None
    if isinstance(backpressure, dict) and backpressure.get("signal"):
        _bp_sig = str(backpressure["signal"])
        if _bp_sig not in ins:
            # 目标必须是**记录里的输入端口** —— 否则驱动它会导致多驱动冲突
            # 或驱动一个不存在的信号（编译失败）。宁可显式拒绝。
            return (
                f"// ERROR: backpressure signal '{_bp_sig}' is not one of the "
                f"recorded input ports {sorted(ins)}.\n"
                f"// Driving a non-input signal would either not exist or "
                f"conflict with the DUT's own driver.\n"
            )
        _prob = float(backpressure.get("probability", 0.3))
        _prob = min(max(_prob, 0.0), 1.0)
        _seed = int(backpressure.get("seed", 12345)) & 0x7FFFFFFF or 12345
        _hmin = max(1, int(backpressure.get("hold_min", 1)))
        _hmax = max(_hmin, int(backpressure.get("hold_max", 4)))
        _thresh = int(_prob * 1000)
        L.append("  // ---- random backpressure injection (deterministic) ----")
        L.append(f"  // signal={_bp_sig} probability={_prob} seed={_seed} "
                 f"hold={_hmin}..{_hmax}")
        L.append(f"  int bp_state = {_seed};")
        L.append("  int bp_hold = 0;")
        L.append(f"  logic bp_active = 1'b0;")
        L.append("  function automatic int bp_rand();")
        L.append("    // Numerical Recipes LCG: 确定性、不依赖 $random 的仿真器实现")
        L.append("    bp_state = (bp_state * 1103515245 + 12345) & 32'h7FFFFFFF;")
        L.append("    bp_rand = (bp_state >>> 16) % 1000;")
        L.append("  endfunction")
        L.append("")
        L.append(f"  always @(posedge {clk_port}) begin")
        L.append("    if (bp_hold > 0) begin")
        L.append("      bp_hold = bp_hold - 1;")
        L.append("      bp_active = 1'b1;")
        L.append("    end else begin")
        L.append(f"      if (bp_rand() < {_thresh}) begin")
        L.append(f"        bp_hold = {_hmin} + (bp_rand() % "
                 f"{(_hmax - _hmin + 1)});")
        L.append("        bp_active = 1'b1;")
        L.append("      end else begin")
        L.append("        bp_active = 1'b0;")
        L.append("      end")
        L.append("    end")
        L.append(f"    {_bp_sig} = bp_active ? 1'b0 : 1'b1;")
        L.append("  end")
        L.append("")

    L.append("  // Drive inputs at each posedge, then sample outputs.")
    L.append(f"  always @(posedge {clk_port}) begin")
    L.append("    if (edge_idx < EDGE_COUNT) begin")
    L.append("      case (edge_idx)")
    for i in range(n):
        assigns: List[str] = []
        for name, info in sorted(ins.items()):
            # 反压信号由上面的反压注入块独占驱动，否则会多驱动冲突
            # （同一个 always 里两处赋值，或两个 always 驱动同一变量）。
            if _bp_sig is not None and name == _bp_sig:
                continue
            vals = (info or {}).get("values") or []
            v = vals[i] if i < len(vals) else "x"
            w = int((info or {}).get("width") or 1)
            assigns.append(f"{name} = {_sv_literal(v, w)};")
        L.append(f"        {i}: begin {' '.join(assigns)} end")
    L.append("        default: ;")
    L.append("      endcase")
    for name in sorted(outs):
        L.append(f"      observed_{name}[edge_idx] = {name}_cur;")
    L.append("      edge_idx <= edge_idx + 1;")
    L.append("    end else begin")
    L.append('      $display("TRACE_REPLAY_DONE edges=%0d", edge_idx);')
    L.append("      $finish;")
    L.append("    end")
    L.append("  end")
    L.append("endmodule")
    return "\n".join(L) + "\n"


def _sv_literal(val: str, width: int) -> str:
    """把 VCD 值字符串转成 SV 字面量。"""
    v = (val or "x").strip().lower()
    if not v:
        v = "x"
    # 全 x / 全 z
    if set(v) == {"x"}:
        return f"{width}'bx"
    if set(v) == {"z"}:
        return f"{width}'bz"
    if all(c in "01" for c in v):
        if len(v) == 1 and width == 1:
            return f"1'b{v}"
        return f"{width}'b{v.zfill(width)}"
    # 混合含 x/z：逐位还原。**先把非法字符挡掉** ——
    # VCD 的标量值是 `0`/`1`/`x`/`z`，多位的值也是这几个字符的组合；
    # 若传进来的是十进制（如 `16`），`6` 不是合法的二进制位，拼出来就是
    # `8'b00000016` —— 真实踩过：
    #   Verilator: Illegal character in binary constant: 6
    #   Icarus   : syntax error / Malformed statement（位置指向后面无关的行，
    #              极具误导性）
    # 静默生成非法字面量比报错更糟（错误位置被移到很远的地方），所以这里
    # 显式降级为全 x 并保留原值在注释里，让比对出现 x 而不是编译失败。
    _illegal = [c for c in v if c not in "01xz"]
    if _illegal:
        return f"{width}'bx  /* unsupported VCD value '{val}' */"
    return f"{width}'b{v.zfill(width)}"

# ---------------------------------------------------------------------------
# 工具入口（MCP / CLI）
# ---------------------------------------------------------------------------

def tool_trace_replay(
    waveform_path: str = "",
    scope: str = "",
    rtl_file: Optional[str] = None,
    module_name: Optional[str] = None,
    inputs: Optional[List[str]] = None,
    outputs: Optional[List[str]] = None,
    clock: Optional[str] = None,
    out_trace: Optional[str] = None,
    out_driver: Optional[str] = None,
    tb_module: str = "trace_replay_tb",
    clk_port: Optional[str] = None,
    max_time: Optional[int] = None,
    backpressure_signal: Optional[str] = None,
    backpressure_probability: float = 0.3,
    backpressure_seed: int = 12345,
    backpressure_hold_min: int = 1,
    backpressure_hold_max: int = 4,
) -> Dict[str, Any]:
    """从 VCD 截取模块边界信号，导出可回放的激励 + SV 驱动。

    ``backpressure_*`` —— 注入随机反压（审计第三部分要求"重放并注入随机
    反压/变异"）。``backpressure_signal`` 指定记录里的某个输入端口（通常是
    ready 类信号），生成器会在每拍以 ``backpressure_probability`` 的概率
    把它拉低 ``backpressure_hold_min``..``backpressure_hold_max`` 拍。
    种子固定（``backpressure_seed``）保证失败可复现。

    **切面录制回放（Trace Replay）**：分段测试最实用的夹具能力 —— 从顶层
    全系统仿真里按实例路径截取子模块边界的输入/输出序列，然后在独立沙箱里
    重放输入、比对输出。这样段级回归能捕获"改子模块破坏了顶层行为"，变异
    测试也能在段级跑（比顶层快一个数量级）。

    方向判定的两条路径（按可靠性）：
      1. ``inputs`` / ``outputs`` 显式指定（最可靠）
      2. 从 ``rtl_file`` 的模块端口推断（``module_name`` 选模块）
    **两者都没有时拒绝** —— 猜错方向会把激励注入 DUT 的**输出**，造成多驱动
    冲突。宁可显式失败。
    """
    from .core.types import err_result, ok_result

    if not str(waveform_path or "").strip():
        return err_result("trace_replay", "waveform_path is required.")
    if not Path(waveform_path).is_file():
        return err_result("trace_replay",
                          f"Waveform file not found: {waveform_path}")

    diags: List[Dict[str, Any]] = []

    # ---- 1) 捕获 ----
    cap, cap_err = parse_vcd_traces(waveform_path, scope=scope,
                                    max_time=max_time)
    if cap_err is not None:
        return err_result("trace_replay", cap_err,
                          diagnostics=[{
                              "severity": "ERROR", "code": "E095",
                              "path": "trace.scope", "message": cap_err}])

    # ---- 2) 时钟边沿 ----
    edges = find_clock_edges(cap, clock)
    if not edges:
        return err_result(
            "trace_replay",
            f"No rising edges found for clock {clock or '(auto)'!r} in "
            f"{waveform_path}. Pass clock=<signal name> explicitly, or verify "
            f"the waveform actually contains clock toggles inside scope "
            f"{scope!r}.",
            diagnostics=[{
                "severity": "ERROR", "code": "E095", "path": "trace.clock",
                "message": "no posedge edges could be determined"}])

    # ---- 3) 方向：显式优先，其次 RTL 推断，都没有则拒绝 ----
    dirs: Dict[str, str] = {}
    _resolved_module = module_name or ""
    if inputs or outputs:
        for i in (inputs or []):
            dirs[i.split(".")[-1]] = "input"
        for o in (outputs or []):
            dirs[o.split(".")[-1]] = "output"
    elif rtl_file:
        dirs, _resolved_module, dir_err = infer_ports_and_module(
            rtl_file, module_name)
        if dir_err is not None:
            return err_result("trace_replay", dir_err,
                              diagnostics=[{
                                  "severity": "ERROR", "code": "E010",
                                  "path": "rtl_file", "message": dir_err}])
    else:
        return err_result(
            "trace_replay",
            "Cannot determine input/output directions: pass EITHER "
            "`inputs=[...]`/`outputs=[...]`, OR `rtl_file` (so ports can be "
            "parsed). Replaying without knowing directions could drive the "
            "DUT's OUTPUTS (multiple-driver conflict) — refusing rather than "
            "guessing.",
            diagnostics=[{
                "severity": "ERROR", "code": "E011", "path": "directions",
                "message": "no direction source provided"}])

    # 时钟名（用于从"激励"里剔除并单独报告）
    _clk_lower = (clk_port or clock or "clk").split(".")[-1].lower()
    ins, outs, cls_warns = classify_captured(cap, dirs)
    for w in cls_warns:
        diags.append({"severity": "WARNING", "code": "W117",
                      "path": "trace.directions", "message": w})
    if not ins and not outs:
        return err_result(
            "trace_replay",
            f"None of the module ports matched captured signals under scope "
            f"{scope!r}. Captured: {sorted(cap.signals)[:10]}. The scope prefix "
            f"must match the VCD hierarchy (e.g. 'tb.u_dut').",
            diagnostics=[{
                "severity": "ERROR", "code": "E095", "path": "trace.scope",
                "message": "no port/signal name overlap"}])
    if not ins:
        diags.append({
            "severity": "WARNING", "code": "W117", "path": "trace.inputs",
            "message": ("no INPUT signals matched; the replay driver will not "
                        "drive anything (stimulus is empty). Outputs alone cannot "
                        "reproduce a scenario.")})

    # ---- 4) 录制记录 ----
    rec = build_trace_record(cap, edges, ins, outs)
    rec["source"] = str(Path(waveform_path).resolve())
    rec["rtl_file"] = str(Path(rtl_file).resolve()) if rtl_file else ""
    rec["module"] = module_name or ""
    written: List[str] = []
    if out_trace:
        tp = write_trace_json(rec, out_trace)
        written.append(str(tp.resolve()))

    # ---- 5) 回放驱动 ----
    if out_driver:
        _clk = clk_port or next(
            (k.split(".")[-1] for k in cap.signals
             if k.split(".")[-1].lower() == (clock or "").split(".")[-1].lower()),
            "clk")
        _bp = None
        if backpressure_signal:
            _bp = {"signal": backpressure_signal,
                   "probability": backpressure_probability,
                   "seed": backpressure_seed,
                   "hold_min": backpressure_hold_min,
                   "hold_max": backpressure_hold_max}
        drv = render_replay_driver(rec, tb_module=tb_module,
                                   dut_module=_resolved_module,
                                   clk_port=_clk, backpressure=_bp)
        # 反压信号不在记录输入里时，render 返回一段 ERROR 注释而不是驱动代码。
        # 必须**显式失败**，不能把那段注释当成功产物写出去（用户会拿到一个
        # 只有注释、没有驱动的文件而以为生成成功）。
        if _bp is not None and drv.lstrip().startswith("// ERROR:"):
            return err_result("trace_replay", drv.strip().splitlines()[0][3:].strip())
        dp = Path(out_driver)
        dp.parent.mkdir(parents=True, exist_ok=True)
        dp.write_text(drv, encoding="utf-8")
        written.append(str(dp.resolve()))

    data: Dict[str, Any] = {
        "scope": cap.scope,
        "timescale": cap.timescale,
        "clock_edges": edges,
        "edge_count": len(edges),
        "input_signals": sorted(ins),
        "output_signals": sorted(outs),
        # 时钟虽被 captured 进 inputs（VCD 把它当信号），但它由回放驱动自己
        # 产生，**不**当激励 —— 单独列出来让调用方知道它被怎么处理了。
        "clock_signals": sorted(
            k for k in ins
            if k.split(".")[-1].lower() == _clk_lower),
        "module": _resolved_module,
        "captured_signal_count": len(cap.signals),
        "written_files": written,
        "trace": rec,
    }
    return ok_result("trace_replay", data, diagnostics=diags)

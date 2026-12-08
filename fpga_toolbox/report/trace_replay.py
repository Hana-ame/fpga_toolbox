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

    def value_before(self, t: int) -> Optional[str]:
        """取严格早于 t 的值（最近一次 < t 的变化）。"""
        val = None
        for ct, cv in self.changes:
            if ct >= t:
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
    _tmp_vcd: Optional[Path] = None
    if p.suffix.lower() == ".fst":
        import os as _os
        import shutil as _shutil
        import subprocess as _sp
        import tempfile as _tf
        _fst2vcd = _shutil.which("fst2vcd")
        if not _fst2vcd:
            return None, (
                f"FST waveform '{p.name}' requires `fst2vcd` (from GTKWave) on PATH "
                "to convert to VCD for trace_replay. Install gtkwave or pass a .vcd/.vcd.gz file."
            )
        _fd, _tname = _tf.mkstemp(prefix="ftb_fst_", suffix=".vcd")
        _os.close(_fd)
        _tmp_vcd = Path(_tname)
        _res = _sp.run([_fst2vcd, str(p), str(_tmp_vcd)], capture_output=True, text=True)
        if _res.returncode != 0 or not _tmp_vcd.is_file():
            _tmp_vcd.unlink(missing_ok=True)
            return None, f"fst2vcd failed on '{p.name}': {_res.stderr.strip() or _res.stdout.strip()}"
        p = _tmp_vcd
    cap = TraceCapture(scope=scope)
    want = {s.lower() for s in (signals or [])}
    # 定义段里出现的**全部**实例路径（`$scope` 栈的每一层组合）。
    # 用途见 `_resolve_scope()`：让 `scope='u_leaf'` 这类"只给实例名"的写法
    # 也能定位，同时对歧义显式报错而不是猜一个。
    all_paths: Set[str] = set()

    # **同一个 id 码可以被多个 scope 复用**（实测 Icarus：`clk`/`rst_n` 在
    # tb/u_top/u_leaf 三层都是同一个 id `"` / `#`）。旧实现用
    # `id_meta[idc] = (full, ...)` 只保留**最后一条**声明，于是捕获子 scope
    # 时（scope='u_leaf'）`clk`/`rst_n` 完全消失 —— 只剩 din/dout，随后
    # 报 "No rising edges found for clock '(auto)'"。
    #
    # 症状（找不到时钟）与根因（id 别名覆盖）几乎无法从错误信息联想。
    # 改成 id -> 全部声明列表，取值时按 scope 过滤挑属于当前捕获的那条。
    id_meta: Dict[str, List[Tuple[str, int, str]]] = {}   # id -> [(full, width, type)]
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
                    all_paths.add(".".join(scope_stack))
                    continue
                if _UPSCOPE_RE.match(line):
                    if scope_stack:
                        scope_stack.pop()
                    continue
                if _ENDDEFS_RE.match(line):
                    in_defs = False
                    # 定义段结束：所有实例路径已收集，此时才能做后缀解析。
                    _resolved, _sc_err = _resolve_scope(all_paths, scope)
                    if _sc_err:
                        # FST 输入时 p 是转换出来的临时 VCD：这里提前 return
                        # 必须自己清掉，否则每次歧义报错都在 /tmp 留一份完整
                        # 波形（大项目数十 MB~GB）。清理路径集中在这一处，
                        # 与末尾的 unlink 同源。
                        if _tmp_vcd is not None:
                            _tmp_vcd.unlink(missing_ok=True)
                        return None, _sc_err
                    scope = _resolved
                    cap.scope = _resolved
                    continue
                mv = _VAR_RE.match(line)
                if mv:
                    vtype, width_s, idc, name = (mv.group(1), mv.group(2),
                                                 mv.group(3), mv.group(4))
                    full = (".".join(scope_stack) + "." + name
                            if scope_stack else name)
                    id_meta.setdefault(idc, []).append((full, int(width_s), vtype))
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
            decls = id_meta.get(idc)
            if not decls:
                continue
            # **一次值变化要记到该 id 的每一条在范围内声明上**，不是只挑一条。
            #
            # 一个 id 被多处声明有两种情形，两种都要求"全部记录"：
            #   * 父子层都 dump：tb.pclk 与 tb.dut.pclk 是同一网络的两处声明；
            #   * 兄弟实例共享：u_a.clk 与 u_b.clk 因为**真的连在一起**而共用
            #     一个 id 码（Icarus 实测常见）。
            # 它们都是"同一个物理网络"，所以同一次值变化对每条声明都成立。
            #
            # 早先的实现只挑一条，踩过两个方向相反的坑：
            #   1. 取"第一条" -> 捕获 tb.dut 时拿到 TB 层连线，调用方按
            #      `.dut.pclk` 查找找不到（test_multi_clock_domains 打红）；
            #   2. 改成"取最深一条" -> 修好了父子场景，但 `scope=''` 全量捕获
            #      时兄弟实例的 `u_b.clk` 被丢掉（实测只剩 u_a.clk）。
            # 两个坑的对偶说明"挑一条"这个模型本身就是错的：不是选哪条，
            # 而是每条都属于当前捕获范围。
            for cand_full, cand_w, cand_v in decls:
                if not _in_scope(cand_full, scope, want):
                    continue
                # **跳过 `parameter` 类型**（审计 P2）。
                #
                # `$dumpvars(0, tb)` 会把模块**参数**也 dump 进 VCD：
                #     $var parameter 32 ) STEP $end
                #     $var parameter 32 * WIDTH $end
                # 参数是**编译期常量**，整次仿真值不变，把它们当信号捕获会：
                #   * 污染时钟识别：`find_clock_edges` 可能在参数里找一个
                #     从不翻转的"时钟"，导致 edges 数量不对（实测 8 -> 3）；
                #   * 污染采样：`sample_at_edges` 会给参数也采一份值，
                #     而 `rec["signals"]` 里就混进了 `STEP`/`WIDTH`。
                # 实测：一个带 `STEP`/`WIDTH` 参数的累加器，
                # `rec["signals"]` 为空、`compare_replay_observed` 返回
                # `checked=0, ok=True`（假通过）。
                if cand_v == "parameter":
                    continue
                tr = cap.signals.get(cand_full)
                if tr is None:
                    tr = SignalTrace(full_name=cand_full, width=cand_w,
                                     var_type=cand_v)
                    cap.signals[cand_full] = tr
                tr.changes.append((cur_time, val))

    if not cap.signals:
        hint = (f"no signals matched scope={scope!r}"
                + (f" / signals={sorted(want)}" if want else ""))
        # 把 VCD 里**真实存在**的实例路径列出来 —— 用户最常犯的错是拿
        # **模块类型名**（`leaf`）当实例路径，而 VCD 只记录**实例名**
        # （`u_leaf`）。不给候选的话用户只能自己翻波形树。
        avail = sorted(all_paths)
        avail_s = (f" Available instance paths in this waveform: {avail[:10]}"
                   + (" ..." if len(avail) > 10 else "")) if avail else ""
        return None, (
            f"{hint}. The scope must match the VCD **hierarchy** "
            f"(instance names, e.g. 'tb.u_dut' or just 'u_dut'). Note the VCD "
            f"records INSTANCE names, not module type names - if the instance is "
            f"`u_leaf`, pass 'u_leaf', not the module name 'leaf'."
            f"{avail_s}. Pass scope='' to capture everything.")
    if _tmp_vcd is not None:
        _tmp_vcd.unlink(missing_ok=True)
    return cap, None


def _resolve_scope(all_scope_paths: Set[str],
                   scope: str) -> Tuple[str, Optional[str]]:
    """把用户给的 scope 解析成 VCD 里真实存在的实例路径前缀。

    ## 为什么需要这一层

    真实 VCD 的层级很深：``tb.dut_gen[0].u_subsys.u_leaf``。调用方通常只知道
    **模块名或实例名**（`u_leaf`），而让用户去树里翻完整路径是把工具的活推给
    用户 —— 而审计对这条能力的要求原话是「按**模块实例路径**截取边界信号」，
    前提是路径能定位。

    旧行为：只做**严格前缀**匹配，于是 `scope='leaf'` / `'u_leaf'` 直接报
    "no signals matched"。实测确认（`tb.u_top.u_leaf` 存在时，传 `'leaf'` 报错、
    传 `'tb.u_top.u_leaf'` 才成功）。

    ## 解析顺序

    1. **精确/前缀命中**（原有语义，保持向后兼容）：`scope` 是某条路径的前缀；
    2. **后缀命中**：`scope` 等于某条路径的末尾若干段（`u_leaf` 匹配
       `tb.u_top.u_leaf`）。

    后缀命中**必须唯一**。多个候选时返回错误并列出候选，**绝不猜**：
    真实大项目里 `u_leaf` 遍地都是，猜一个会静默截到另一个实例的边界 ——
    生成的激励与期望输出都"看起来正常"，但对应的是别的模块。这比报错危险
    得多（同本项目一贯口径：宁可显式失败，不交付验证了别的东西的夹具）。

    返回 `(resolved_scope, error)`；`error` 非空表示有歧义。
    """
    s = (scope or "").strip(".")
    if not s:
        return "", None
    # 1) 严格前缀（含全等）
    for path in all_scope_paths:
        if path == s or path.startswith(s + "."):
            return s, None
    # 2) 后缀匹配
    cands = sorted(p for p in all_scope_paths
                   if p == s or p.endswith("." + s))
    if len(cands) == 1:
        return cands[0], None
    if len(cands) > 1:
        shown = cands[:8]
        return scope, (
            f"scope {scope!r} is AMBIGUOUS: it matches {len(cands)} instance "
            f"path(s) ending with it: {shown}"
            + (" ..." if len(cands) > len(shown) else "")
            + f". Pass the full path (one of: {shown[:3]}) - picking one would "
              f"silently cut a different instance's boundary, and the "
              f"replay would verify something else than intended.")
    return scope, None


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
    before: bool = False,
) -> Dict[str, List[str]]:
    """在每个边沿处采样信号值。返回 ``{full_name: [值...]}``。

    采样点取边沿**之后**的稳定值（VCD 里 posedge 与 DUT 采样同刻，
    用 ``value_at(edge)`` 取该刻生效值）。
    """
    out: Dict[str, List[str]] = {}
    for name, tr in sigs.items():
        fn = tr.value_before if before else tr.value_at
        out[name] = [fn(t) or "x" for t in edges]
    return out


def find_multi_clock_edges(
    cap: TraceCapture,
    clocks: List[str],
) -> Dict[str, List[int]]:
    """对多个时钟信号分别提取上升沿时刻表（支持多时钟域切面录制）。"""
    out: Dict[str, List[int]] = {}
    for c in clocks:
        if c:
            out[c] = find_clock_edges(cap, c)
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
    from ..core.sv_parser import parse_sv_file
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
        # **采样语义说明**（审计 P2）。
        #
        # 这是连续三轮误判的根因：`values[i]` 是第 i 个 posedge 时刻的
        # **变化后生效值**（VCD 里 `b1000` 的 posedge，`value_at(t)` 取
        # <=t 的最近变化）。但没有任何字段说明这一点，导致：
        #
        #   * 239：把 `110` 当成八进制（=72），而它是二进制（=6），于是
        #     得出「captured 与 observed 格式不一致」的错误结论；
        #   * 240：改口说「采样语义差异」，但也没说清差异在哪；
        #   * 241：彻底实测才搞清——回放 driver 用 NBA 采样（`<=`），
        #     序列比 captured 天然错开一拍。
        #
        # 显式写出来，让调用方（尤其 LLM）不用猜。
        "sampling": {
            # values[i] 对应 clock_edges[i]，取该边沿**之后**的稳定值
            "alignment": "values[i] is the value in effect at clock_edges[i]",
            # 值是二进制字符串（VCD 里 `b1000` 原样保留）
            "value_base": 2,
            # 回放 driver 用 NBA 采样（下一拍才可见），与这里的
            # posedge 生效值**天然错开一拍** —— 这是预期行为，不是 bug
            "replay_sampling": (
                "the replay driver samples with NBA (non-blocking "
                "assignment), so its observed sequence is offset by one "
                "clock versus `values` here. This is expected behavior."),
        },
    }
    in_vals = sample_at_edges(cap, edges, inputs, before=True)
    out_vals = sample_at_edges(cap, edges, outputs, before=False)
    for full, vals in in_vals.items():
        base = full.split(".")[-1]
        rec["signals"][base] = {
            "dir": "input",
            "width": inputs[full].width,
            "full_name": full,
            "values": vals,
            # **值是二进制字符串**（VCD 里 `b1000` 原样保留）。
            # 显式标出来，避免调用方误判成八进制/十进制 —— 实测踩过：
            # `110` 被当成八进制（=72），而它是二进制（=6），导致
            # captured 与 observed 的比对结论完全错误（changelog 240）。
            # 注：这个字段只在 trace.json 里，不在 driver 里。
            "value_base": 2,
        }
    for full, vals in out_vals.items():
        base = full.split(".")[-1]
        rec["signals"][base] = {
            "dir": "output",
            "width": outputs[full].width,
            "full_name": full,
            "values": vals,
            "value_base": 2,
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
    param_overrides: Optional[Dict[str, Any]] = None,
    pause_signal: Optional[str] = None,
    streaming: bool = False,
    vector_file: Optional[str] = None,
    extra_clocks: Optional[List[str]] = None,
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
    # **有反压时上面的比对说明是错的，必须显式警告**。
    #
    # 反压会改变被压信号（通常是 valid/ready）的时序 -> DUT 内部状态机走
    # 到与录制时不同的路径 -> **观测值不再等于录制值**（实测：`vout` 在
    # edge 4 从 `1` 变成 `0`）。若不改这句注释，使用者会照它去逐值比对，
    # 然后把"不一致"当成 DUT 有 bug —— 假差异。
    #
    # `_bp_sig` 在下面的反压块才赋值，但这里需要先知道是否有反压：用一个
    # 局部标志，两处共用。
    _bp_note = bool(isinstance(backpressure, dict)
                    and backpressure.get("signal")
                    and str(backpressure["signal"]) in ins)
    if _bp_note:
        L.append("//")
        L.append(f"// *** BACKPRESSURE ACTIVE on `{backpressure['signal']}` "
                 f"(prob={float(backpressure.get('probability', 0.3)):.2f}) ***")
        L.append("// The injected backpressure CHANGES the timing of that")
        L.append("// signal versus the recorded waveform, so the DUT may take a")
        L.append("// different path. Do NOT expect `observed_*` to equal the")
        L.append("// captured values - compare only the FINAL state / protocol")
        L.append("// invariants, or disable backpressure for value-exact replay.")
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

    # 次级时钟（多时钟域录制回放）
    _xclks = [c.split(".")[-1] for c in (extra_clocks or []) if c.split(".")[-1].lower() != _clk_base.lower()]
    for _xc in _xclks:
        if _xc not in ins:
            L.append(f"  logic {_xc} = 1'b0;")

    # ---- DUT 例化：只连记录里真实有的端口（支持 param_overrides） ----
    if param_overrides:
        L.append(f"  {dut} #(")
        _pitems = [f"    .{k}({v})" for k, v in param_overrides.items()]
        L.append(",\n".join(_pitems))
        L.append("  ) u_dut (")
    else:
        L.append(f"  {dut} u_dut (")
    conns: List[str] = [f".{clk_port}({clk_port})"]
    for _xc in _xclks:
        if _xc not in ins:
            conns.append(f".{_xc}({_xc})")
    for name in sorted(ins):
        conns.append(f".{name}({name})")
    for name in sorted(outs):
        conns.append(f".{name}({name}_cur)")
    for i, c in enumerate(conns):
        suffix = "," if i < len(conns) - 1 else ""
        L.append(f"    {c}{suffix}")
    L.append("  );")
    L.append("")

    L.append(f"  always #5 {clk_port} = ~{clk_port};")
    for _idx, _xc in enumerate(_xclks):
        _half = (7, 11, 13, 17)[_idx % 4]
        L.append(f"  always #{_half} {_xc} = ~{_xc};")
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
        L.append("  logic bp_active = 1'b0;")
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
        L.append(f"    {_bp_sig} <= bp_active ? 1'b0 : 1'b1;")
        L.append("  end")
        L.append("")

    _driven_ins = [nm for nm in sorted(ins) if not (_bp_sig is not None and nm == _bp_sig)]
    _pause_expr = None
    if pause_signal:
        _ps = pause_signal.split(".")[-1]
        if _ps in outs:
            _pause_expr = f"({_ps}_cur === 1'b1)"
        elif _ps in ins:
            _pause_expr = f"({_ps} === 1'b1)"

    if streaming:
        _vfile = vector_file or f"{tb_module}_vectors.vec"
        L.append("  // Streaming file-backed vector replay ($fscanf) for large traces.")
        L.append("  integer _vec_fd;")
        L.append("  integer _vec_rc;")
        for name in _driven_ins:
            w = int((ins[name] or {}).get("width") or 1)
            rng = f" [{w - 1}:0]" if w > 1 else ""
            L.append(f"  logic{rng} _v_{name};")
        L.append("  initial begin")
        L.append(f'    _vec_fd = $fopen("{_vfile}", "r");')
        L.append('    if (_vec_fd == 0) begin $display("TRACE_REPLAY_ERROR cannot open vector file"); $fatal(1); end')
        L.append("  end")
        L.append(f"  always @(posedge {clk_port}) begin")
        L.append("    if (edge_idx < EDGE_COUNT) begin")
        _ind = "      "
        if _pause_expr:
            L.append(f"      if ({_pause_expr}) begin  // handshake-aware advance")
            _ind = "        "
        if _driven_ins:
            _fmt = " ".join("%b" for _ in _driven_ins)
            _vars = ", ".join(f"_v_{nm}" for nm in _driven_ins)
            # **SV 格式串里的换行必须写成字面 `\n`（反斜杠 + n）**，不能是
            # Python 的真实换行符。f-string 里的 `\n` 会被解释成换行，直接把
            # SV 字符串字面量截断：
            #   $fscanf(_vec_fd, "%b %b
            #   ", ...)          <- 生成物里就是真实换行
            # 编译报 `Missing closing quote for string` / `syntax error`。
            # 这里用 `\\n`（Python 源码里是两个字符 `\` + `n`，生成 SV 里
            # 恰好是 `\n` 转义），实测可编译。
            L.append(
                f'{_ind}_vec_rc = $fscanf(_vec_fd, "{_fmt}\\n", {_vars});')
            for nm in _driven_ins:
                L.append(f"{_ind}{nm} <= _v_{nm};")
        for name in sorted(outs):
            L.append(f"{_ind}#1;")
            L.append(f"{_ind}observed_{name}[edge_idx] = {name}_cur;")
        L.append(f"{_ind}edge_idx <= edge_idx + 1;")
        if _pause_expr:
            L.append("      end")
        L.append("    end else begin")
        L.append("      if (_vec_fd != 0) $fclose(_vec_fd);")
    else:
        L.append("  // Drive inputs with non-blocking assignments (NBA <=) to avoid C1 clocking race.")
        L.append(f"  always @(posedge {clk_port}) begin")
        L.append("    if (edge_idx < EDGE_COUNT) begin")
        _ind = "      "
        if _pause_expr:
            L.append(f"      if ({_pause_expr}) begin  // handshake-aware advance")
            _ind = "        "
        L.append(f"{_ind}case (edge_idx)")
        for i in range(n):
            assigns: List[str] = []
            for name in _driven_ins:
                info = ins[name]
                vals = (info or {}).get("values") or []
                v = vals[i] if i < len(vals) else "x"
                w = int((info or {}).get("width") or 1)
                assigns.append(f"{name} <= {_sv_literal(v, w)};")
            L.append(f"{_ind}  {i}: begin {' '.join(assigns)} end")
        L.append(f"{_ind}  default: ;")
        L.append(f"{_ind}endcase")
        for name in sorted(outs):
            L.append(f"{_ind}#1;")
            L.append(f"{_ind}observed_{name}[edge_idx] = {name}_cur;")
        L.append(f"{_ind}edge_idx <= edge_idx + 1;")
        if _pause_expr:
            L.append("      end")
        L.append("    end else begin")

    if outs:
        L.append("      for (int _oi = 0; _oi < EDGE_COUNT; _oi++) begin")
        _esc = '\\"'
        for name in sorted(outs):
            L.append('        $display("TRACE_OBSERVED {'
                     + _esc + 'edge' + _esc + ':%0d,'
                     + _esc + 'sig' + _esc + ':' + _esc + f'{name}' + _esc + ','
                     + _esc + 'val' + _esc + ':' + _esc + '%0b' + _esc + '}", '
                     f'_oi, observed_{name}[_oi]);')
        L.append("      end")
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



def write_streaming_vectors(
    rec: Dict[str, Any],
    vec_path: str | Path,
    *,
    clk_port: str = "clk",
    skip_signal: Optional[str] = None,
) -> Path:
    """将录制激励导出为按拍排列的纯二进制向量文件（供 `$fscanf` 流式驱动读取）。"""
    edges = list(rec.get("clock_edges") or [])
    sigs = rec.get("signals") or {}
    _clk_base = clk_port.split(".")[-1].lower()
    driven = sorted(
        k for k, v in sigs.items()
        if (v or {}).get("dir") == "input"
        and k.lower() != _clk_base
        and k != skip_signal
    )
    lines: List[str] = []
    for i in range(len(edges)):
        row: List[str] = []
        for nm in driven:
            info = sigs[nm] or {}
            w = int(info.get("width") or 1)
            vals = info.get("values") or []
            raw = str(vals[i] if i < len(vals) else "x").strip().lower()
            if not raw or any(c not in "01xz" for c in raw):
                raw = "x" * w
            elif set(raw) == {"x"}:
                raw = "x" * w
            elif set(raw) == {"z"}:
                raw = "z" * w
            else:
                raw = raw.zfill(w)[-w:]
            row.append(raw)
        lines.append(" ".join(row))
    vp = Path(vec_path)
    vp.parent.mkdir(parents=True, exist_ok=True)
    vp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return vp


def parse_replay_observed(log_text: str) -> Dict[str, List[str]]:
    """从 trace_replay 仿真 stdout 中解析 `TRACE_OBSERVED {...}` 输出序列。"""
    by_sig: Dict[str, List[Tuple[int, str]]] = {}
    for line in (log_text or "").splitlines():
        idx = line.find("TRACE_OBSERVED")
        if idx < 0:
            continue
        payload = line[idx + len("TRACE_OBSERVED"):].strip()
        if not payload.startswith("{"):
            continue
        try:
            rec = json.loads(payload)
        except (ValueError, TypeError):
            continue
        if isinstance(rec, dict) and "sig" in rec and "val" in rec:
            sig = str(rec["sig"])
            edge = int(rec.get("edge", len(by_sig.get(sig, []))))
            by_sig.setdefault(sig, []).append((edge, str(rec["val"]).strip().lower()))
    return {
        sig: [v for _, v in sorted(items, key=lambda kv: kv[0])]
        for sig, items in by_sig.items()
    }


def _is_undef(s: str) -> bool:
    """判定值是否为**纯未定义**（全 x/z 或空）。

    只把"整个值都是 x/z"视为未定义（复位释放前的无效输出）；多 bit 值里
    个别 x（如 ``x1x0``）是真实数据，不掩盖——避免把真实数据分歧当噪声跳过。
    """
    v = (s or "").strip().lower()
    return (not v) or set(v) <= {"x", "z"}


def compare_replay_observed(
    rec: Dict[str, Any],
    observed: Dict[str, List[str]],
) -> Dict[str, Any]:
    """将回放实测输出 `observed` 与录制 JSON 中的期望输出逐拍比对。

    **容忍一拍偏移 + 跳过未定义值**：录制端（``value_at`` 采样输出）与回放
    driver（NBA 采样）对同刻变化可能差一拍；VCD 不记录 delta-cycle 顺序，
    无法从波形判断某次输入变化先于还是后于 posedge —— 这是录制机制固有局限
    （不是 bug）。因此按 ``offset ∈ {0, +1}`` 试对齐取 mismatch 最小者，复位
    释放前的 x/z 未定义值不参与比对。**判别力保留**：真变异改变数据序列
    （如 STEP=3 让 dout 累加更快），一拍对齐后仍大量 mismatch；采样噪声只造成
    均匀一拍错位，对齐后归零。
    """
    sigs = rec.get("signals") or {}
    mismatches: List[Dict[str, Any]] = []
    checked = 0
    skipped_x = 0
    per_sig_offsets: Dict[str, int] = {}
    # 汇总「期望输出存在但一个有效采样都没核对到」。必须在 for sig 循环**之前**
    # 初始化：旧实现写在循环体内，(a) 录制 JSON 无任何 output 信号时循环一次都不
    # 进入，循环外读取抛 UnboundLocalError；(b) 有多个 output 信号时前一个信号置的
    # True 会被后一个信号循环开头的 `= False` 重置覆盖，丢失汇总告警。
    zero_checked = False
    for sig, info in sorted(sigs.items()):
        if (info or {}).get("dir") != "output":
            continue
        exp_vals = [str(v).strip().lower() for v in ((info or {}).get("values") or [])]
        act_vals = [str(v).strip().lower() for v in (observed.get(sig) or [])]
        w = int((info or {}).get("width") or 1)
        # —— 容忍一拍偏移 + 跳过未定义值 ——
        # 录制端（value_at 采样）与回放 driver（NBA 采样）对同刻变化可能差
        # 一拍；VCD 不记 delta-cycle 顺序，无法从波形判断某次输入变化先于还是
        # 后于 posedge，这是录制机制固有局限。因此按 offset ∈ {0, +1} 试对齐，
        # 取 mismatch 最小者；未定义值（复位释放前 x/z）不参与比对。
        best_mm, best_off = None, 0
        best_mmlist: List[Dict[str, Any]] = []
        best_checked = 0
        # **P0 反静默通过（审查 331）**：记录「期望非空但一个有效采样都没核对到」
        # 的信号。off=1 会因越界跳过采样得到 0 mismatch，若据此择优会掩盖真实
        # 不匹配（实测 expected=['00000001']、actual=['11111111']：off=0 检出 1
        # mismatch，off=1 因越界得到 0 mismatch，旧逻辑选了 off=1 返回 ok=True）。
        exp_nonempty = bool([v for v in exp_vals if not _is_undef(v)])
        for off in (0, 1):
            mm_list: List[Dict[str, Any]] = []
            n_checked = 0
            for i, ev in enumerate(exp_vals):
                j = i + off
                if j >= len(act_vals):
                    continue
                av = act_vals[j]
                if _is_undef(ev) or _is_undef(av):
                    continue
                n_checked += 1
                if ev.zfill(w)[-w:] != av.zfill(w)[-w:]:
                    mm_list.append({"signal": sig, "edge": i, "expected": ev,
                                    "actual": av, "offset": off})
            # off=1 只在 n_checked > 0 时才允许参与择优；off=1 且没核对到任何
            # 有效采样（全越界）不得盖过 off=0 的真实 mismatch。
            candidate = (off == 0) or (n_checked > 0)
            if not candidate:
                continue
            if best_mm is None or len(mm_list) < best_mm:
                best_mm, best_off = len(mm_list), off
                best_mmlist, best_checked = mm_list, n_checked
        # **期望非空但最终 0 有效采样 → 静默通过**（零采样判通过 + off 掩盖）。
        # 必须判失败，否则仿真中途崩溃只产出极少拍数时会假绿。
        if exp_nonempty and best_checked == 0:
            zero_checked = True
            mismatches.append({"signal": sig, "edge": 0, "expected": exp_vals[0],
                               "actual": "<no-comparable-sample>",
                               "reason": "expected output present but no "
                                         "comparable sample was checked"})
        checked += best_checked
        skipped_x += max(len(exp_vals), len(act_vals)) - best_checked
        per_sig_offsets[sig] = best_off
        mismatches.extend(best_mmlist)
    mismatches.sort(key=lambda m: (m["signal"], m["edge"]))
    # 截断输出（act 比 exp 短）计入 mismatches：仿真中途崩溃只产出极少拍数时
    # 不得静默放行 —— 缺失的期望拍数是「数据被丢」，不是「无需比对」。
    if zero_checked:
        mismatches.append({"signal": "<zero-checked>", "edge": 0,
                           "reason": "expected output present but zero comparable "
                                     "samples checked (off-alignment skipped all); "
                                     "仿真可能中途崩溃或采样错位"})
    return {
        "ok": len(mismatches) == 0,
        "checked_samples": checked,
        "skipped_x": skipped_x,
        "mismatch_count": len(mismatches),
        "alignment_offset": per_sig_offsets,
        "mismatches": mismatches[:20],
    }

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
    backpressure_pause_signal: Optional[str] = None,
    streaming: bool = False,
    clocks: Optional[List[str]] = None,
    param_overrides: Optional[Dict[str, Any]] = None,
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
    from ..core.types import err_result, ok_result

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
    # **复位端口没被驱动 = 回放必然全程 X**（审计 P2 实测）。
    #
    # 调用方显式传 `inputs=['din','vin']` 时，若 RTL 还有 `rst_n` 这类复位
    # 输入，它不会出现在 `ins` 里 -> driver 不驱它 -> 悬空成 `x` -> DUT 的
    # 所有寄存器永远是 `x`，回放出的 `dout` **全是 `xxxxxxxx`**（实测：
    # 一个带复位的累加器，自动识别 inputs 时回放出 `0,3,8,8,8` 正确序列，
    # 显式传 inputs 漏掉 rst_n 时回放出 8 个 `xxxxxxxx`）。
    #
    # 这比"少驱一个输入"严重得多：复放结果看起来是合法波形，实际完全无效，
    # 使用者会以为是 DUT 行为变了（假差异）或 golden 模型错了。
    #
    # 判据用**端口名**（与 classify_captured 同源），不猜方向：只要 RTL 有
    # 一个 input 端口名字含 rst/reset 且它不在 ins 里，就告警。
    _rst_like = re.compile(r"(?:^|_)(?:rst|reset)(?:_|$)", re.IGNORECASE)
    # `ins` 的键是 **VCD 全路径**（`tb.d.rst_n`），而 `dirs` 的键是端口名
    # （`rst_n`）。用 basename 比较才能对上 —— 直接用 `pt not in ins` 会把
    # 已被驱动的 rst_n 误判成"未驱动"（实测自动识别路径触发）。
    _driven_basenames = {str(s).split(".")[-1].lower() for s in ins}
    _undriven_rsts = [str(pt) for pt in dirs
                      if dirs[pt] == "input" and _rst_like.search(str(pt))
                      and str(pt).lower() not in _driven_basenames]
    # **只在显式 `inputs` 分支才需要补查**：那条路径的 `dirs` 是从 `inputs`
    # 列表构造的（`rst_n` 不在里面）；自动识别路径的 `dirs` 已含全部 input
    # 端口（rst_n 在里面且会被驱动），补查会**误报**（实测）。
    if not _undriven_rsts and rtl_file and (inputs or outputs):
        # **显式 `inputs` 分支**构造的 `dirs` 只含列出的口（`rst_n` 不在），
        # 所以上面的检测会漏。这里从**完整模块端口**重新取一次复位名单。
        try:
            from ..core.sv_parser import parse_sv_file as _psf
            _mods = _psf(Path(rtl_file))
            _all_ports = {}
            for _mm in _mods:
                if _resolved_module and _mm.name != _resolved_module:
                    continue
                for _pt in _mm.ports:
                    _all_ports[_pt.name] = _pt.direction
            _undriven_rsts = [
                str(pt) for pt, _pd in _all_ports.items()
                if _pd == "input" and _rst_like.search(str(pt))
                and pt.lower() not in {s.lower() for s in ins}]
        except Exception:      # noqa: BLE001
            _undriven_rsts = []
    if _undriven_rsts:
        diags.append({
            "severity": "WARNING", "code": "W118", "path": "trace.inputs",
            "message": (
                "reset port(s) " + ", ".join(repr(x) for x in _undriven_rsts) +
                " exist in the RTL but are NOT in the replay driver's input "
                "list, so the driver will leave them floating at `x`. The DUT's "
                "registers will stay `x` and EVERY captured output will replay "
                "as `x` - the replay is useless but will still exit 0. Pass "
                "them in `inputs` (or omit `inputs` to auto-detect all inputs).")})
    # **"无输出"与"无输入"同样致命，但此前只告警前者**。
    #
    # 回放的价值 = 把录制到的激励灌进去 + 比对 DUT 的输出是否一致。没有输出
    # 就没有比对 —— 生成的 driver 只驱动、不检查，跑完 `errs=0` 也不能说明
    # 任何数据变换正确性。实测：`outputs=[]` 时驱动文件里连一个输出信号都不
    # 出现，而整次调用 `ok=True` 且**零诊断**。
    #
    # 这与审计反复强调的口径一致：工具必须让调用方分得清"验证了什么/没验证
    # 什么"。只驱动不比对是一种**看起来成功的回放**。
    if not outs:
        diags.append({
            "severity": "WARNING", "code": "W117", "path": "trace.outputs",
            "message": ("no OUTPUT signals matched; the replay driver will drive "
                        "stimulus but perform NO comparison. A passing run then "
                        "proves nothing about data transformation - pass outputs "
                        "explicitly or check the scope/rtl_file pairing.")})

    # ---- 4) 录制记录 ----
    rec = build_trace_record(cap, edges, ins, outs)
    rec["source"] = str(Path(waveform_path).resolve())
    rec["rtl_file"] = str(Path(rtl_file).resolve()) if rtl_file else ""
    # **用推断出的真实模块名，不要被 `module_name or ""` 覆盖成空串**。
    # `infer_ports_and_module()` 已经从 RTL 里拿到真实模块名（那是修
    # "Unknown module type: dut" 的关键），而这里若再赋 `module_name or ""`
    # 就会把调用方没显式传 module_name 的常见情形写回空串 —— trace.json 里
    # `module: ""`，下游 replay 驱动的 DUT 例化名无从确定（实测确认：
    # 不传 module_name 时 trace 里 module 恒为空，尽管驱动生成时用的是
    # 正确推断值）。
    rec["module"] = _resolved_module or module_name or ""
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
        dp = Path(out_driver)
        _use_streaming = bool(streaming or len(edges) > 2000)
        _vec_name = f"{dp.stem}_vectors.vec"
        drv = render_replay_driver(
            rec, tb_module=tb_module, dut_module=_resolved_module,
            clk_port=_clk, backpressure=_bp,
            param_overrides=param_overrides,
            pause_signal=backpressure_pause_signal,
            streaming=_use_streaming,
            vector_file=_vec_name,
            extra_clocks=clocks,
        )
        if _bp is not None and drv.lstrip().startswith("// ERROR:"):
            return err_result("trace_replay", drv.strip().splitlines()[0][3:].strip())
        dp.parent.mkdir(parents=True, exist_ok=True)
        dp.write_text(drv, encoding="utf-8")
        written.append(str(dp.resolve()))
        if _use_streaming:
            _vp = write_streaming_vectors(
                rec, dp.parent / _vec_name, clk_port=_clk,
                skip_signal=backpressure_signal,
            )
            written.append(str(_vp.resolve()))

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
        "multi_clock_edges": find_multi_clock_edges(cap, clocks) if clocks else {},
        "written_files": written,
        "trace": rec,
    }
    # **反压开启时必须在报告层说明：观测值会偏离录制值。**
    #
    # 237 已在 driver 源码注释里写了，但调用方读的是**这里的 JSON**（尤其
    # LLM 走 MCP），不一定会打开 driver 源码看注释。反压会改变被压信号的
    # 时序 -> DUT 状态机走不同路径 -> 观测值不再等于录制值。不说清这点，
    # 使用者会把预期内的差异当成 DUT 有 bug（假差异），排查方向全错。
    if backpressure_signal:
        data["backpressure"] = {
            "signal": str(backpressure_signal),
            "probability": float(backpressure_probability),
            "seed": int(backpressure_seed),
            "hold_min": int(backpressure_hold_min),
            "hold_max": int(backpressure_hold_max),
            # 这条是核心：让调用方分得清"验证了什么/没验证什么"。
            "value_exact": False,
            "caveat": (
                f"random backpressure is injected on "
                f"{backpressure_signal!r}, so the DUT may take a different "
                f"path than during recording. observed values will NOT match "
                f"the captured waveform - compare only final state or "
                f"protocol invariants (no deadlock, handshake preserved), "
                f"NOT per-value equality. Disable backpressure for a "
                f"value-exact replay."),
        }
    return ok_result("trace_replay", data, diagnostics=diags)

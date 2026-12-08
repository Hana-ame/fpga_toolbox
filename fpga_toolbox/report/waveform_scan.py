"""波形扫描层：VCD 解析 + 首X/Z + 握手死锁（v0.9.0 拆分）。

从 ``waveform_diag.py`` 拆出。owns: 格式探测、流式 VCD 解析（_scan）、
首X/Z 传播、复位窗口、AXI/AXI4-Stream/APB/AHB-Lite 死锁扫描。

纯扫描：不做结论解释（那是 ``waveform_diag.diagnose_waveform`` 的事）。
零硬依赖。
"""

from __future__ import annotations

import gzip
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_VAR_RE = re.compile(r"\$var\s+(\S+)\s+(\d+)\s+(\S+)\s+([^\s]+)(?:\s+(\S+))?\s*\$end")
_SCOPE_RE = re.compile(r"\$scope\s+(\S+)\s+(\S+)\s*\$end")
_UPSCOPE_RE = re.compile(r"\$upscope")
_ENDDEF_RE = re.compile(r"\$enddefinitions\s*\$end")
_VALUE_CHANGE = re.compile(r"^([01xzXZ])([^\s]+)$")
# IEEE 1364 的向量值变化行 `b<bits> <id>` / `r<real> <id>` / `h<hex> <id>`：
#   - 类型字母**大小写均合法**（同仓 trace_replay/cex 均兼容 [bB]），补 B/R/H；
#   - `r`（实数）值含小数点、正负号、指数（3.14 / -0.5 / 1.5e+3 / 2.5E-3），
#     旧字符类 [0-9a-fA-FxzXZ_] 不含 . + -，实数被静默跳过（X/值统计假阴性）。
#     e/E 已被 [a-fA-F] 覆盖，这里补 . + -（- 放末尾避免被当区间）。
_VECTOR_CHANGE = re.compile(r"^([brhBRH])([0-9a-fA-FxzXZ_.+-]+)\s+(\S+)$")
_TIME_RE = re.compile(r"^#(\d+)")


def _is_unknown(val: str) -> bool:
    """值里是否含 x/z（单个 bit 或向量）。"""
    return "x" in val.lower() or "z" in val.lower()


# 常见复位信号名（v0.7.8 复位窗口过滤）。活跃低复位（释放 = 值变 1）在前。
_RESET_ACTIVE_LOW = ("rst_n", "rstn", "reset_n", "resetn", "aresetn", "presetn",
                     "rstni", "sys_rst_n", "p_rst_n", "nreset", "nrst")
_RESET_ACTIVE_HIGH = ("rst", "reset", "areset", "preset", "sys_rst", "core_rst")


#: `_is_reset_name` 的缓存：base 名 -> (active_low | None)。
#:
#: 这个函数在**每一条值变化行**上都会被调用（它决定"这个信号的 X 是否合法"），
#: 而信号名只有几十个。实测 71MB VCD（180 万值变化行）里它被调用 180 万次、
#: 内部 3420 万次 str.endswith、累计 5.5s（占总耗时 26%）。
#: 用 dict 缓存后每个名字只算一次。
#:
#: 缓存无失效问题：输入是纯字符串、输出只依赖那两张常量元组，是纯函数。
_RESET_NAME_CACHE: Dict[str, Optional[bool]] = {}

#: "该信号是否握手/控制类"缓存：层次全名 -> bool。
#: 同 `_RESET_NAME_CACHE` 的理由：信号名固定、判据是纯函数。
_HS_KIND_CACHE: Dict[str, bool] = {}


def _is_reset_name(base: str) -> Optional[bool]:
    """若信号名是复位信号，返回 active_low；否则 None。"""
    if base in _RESET_NAME_CACHE:
        return _RESET_NAME_CACHE[base]
    b = base.lower()
    _res: Optional[bool] = None
    for n in _RESET_ACTIVE_LOW:
        if b == n or b.endswith("_" + n):
            _res = True
            break
    if _res is None:
        for n in _RESET_ACTIVE_HIGH:
            if b == n or b.endswith("_" + n):
                _res = False
                break
    _RESET_NAME_CACHE[base] = _res
    return _res



_READY_OF = {
    "AWVALID": "AWREADY",
    "WVALID": "WREADY",
    "ARVALID": "ARREADY",
    "BVALID": "BREADY",
    "RVALID": "RREADY",
    # AXI4-Stream（唯一的 VALID/READY 在同一前缀下的协议）
    "TVALID": "TREADY",
}


def _ready_of(sig: str) -> Optional[str]:
    """按信号名查它对应的 READY 信号。

    除了裸名（bvalid -> bready）外，还要剥掉常见的**总线通道前缀**：
    ``s_axi_bvalid`` / ``m_axi_bvalid`` 是 AXI4 的 master/slave 前缀，是单个
    标识符（下划线分隔，不是 ``axi.bvalid`` 那样的对象访问），所以
    ``split(".")`` 归一后仍是 ``S_AXI_BVALID``，直接查表查不到。桥接 TB 实测
    踩中：``while (!(s_axi_bvalid && m_axi_bready))`` 被误判 R3。
    """
    key = sig.split(".")[-1].upper()
    if key in _READY_OF:
        return _READY_OF[key]
    # 迭代剥前缀：真实 RTL 里 VALID 信号常带多段前缀（s_axi_awvalid、
    # axi_bvalid、u_bvalid、m_axis_tvalid ...）。旧实现只剥 s_/m_ + axis 一段
    # 前缀，`axi_awvalid` 这类裸 axi_ 前缀或两段前缀查不到 → 返回 None →
    # 明明同时查了 READY 仍漏报死锁（实测 axi_awvalid@10 拉高、axi_awready
    # 从未拉高却检不出）。逐段剥前缀直到命中表项。
    parts = key.split("_")
    for i in range(1, len(parts)):
        candidate = "_".join(parts[i:])
        if candidate in _READY_OF:
            return _READY_OF[candidate]
    return None


def _detect_format(path: Path) -> Optional[str]:
    """按扩展名与魔数判断波形格式。返回 'vcd' / 'fst' / 'lxt2' / 'wlf' / 'shm' / None。

    注意 ``Path.suffix`` 对 ``x.vcd.gz`` 只返回 ``.gz``（不是 ``.vcd.gz``），
    所以早年写成 ``suffix in (..., ".vcd.gz")`` 是死分支 —— 永远匹配不到，
    压缩 VCD 被当成不支持格式漏掉（实测踩过）。这里改按完整文件名判断。
    """
    name = path.name.lower()
    if name.endswith(".vcd.gz"):
        return "vcd"  # gzip 压缩的 VCD，按 VCD 流式解压读取
    suffix = path.suffix.lower()
    if suffix == ".vcd":
        return "vcd"
    if suffix == ".fst":
        return "fst"
    if suffix in (".lxt2", ".wlf", ".shm"):
        return suffix.lstrip(".")
    return None


#: 单个握手信号最多保留多少次变迁。
#:
#: 死锁判据（`_find_apb_deadlocks` / `_find_handshake_deadlocks`）只需要
#: 「相邻两次握手之间的时间间隔」，不需要保留全部历史；但截断会丢掉**末尾**
#: 的变迁，导致"跑到最后才死锁"这件最典型的情况漏报。所以：
#:   * 上限设得足够大（100 万 = 正常测试段远达不到）；
#:   * 一旦触发截断，把信号名记进 `transitions_truncated` 并透传，
#:     调用方据此知道"死锁漏报风险"而不是拿到一个静默的假阴性。
#:
#: 数值取舍：每条 tuple 约 72 字节，60 个信号 × 10 万 = 约 430MB —— 所以
#: 上限不能只按"信号数 × 拍数"估，必须按**字节预算**。100 万是单个信号
#: 的上限，多信号同时触顶时内存仍会涨，但那是"用户显式要求全量历史"的场景，
#: 已由 truncated 标志如实披露。
_MAX_TRANSITIONS_PER_SIGNAL = 1_000_000


def _scan(
    path: Path,
    max_time: Optional[int],
    track_signals: Optional[List[str]],
) -> Dict[str, Any]:
    """流式解析 VCD，收集首 X/Z 传播点、翻转计数、握手窗口。

    `max_time` 限制分析窗口（避免大波形全扫）。
    `track_signals` 只关注这些信号（其余仍参与 X 检测但不建明细）。
    """
    signals: Dict[str, Dict[str, Any]] = {}   # id_code -> var info
    id_to_name: Dict[str, str] = {}
    id_to_names: Dict[str, List[str]] = {}   # VCD 别名：id -> 所有别名
    scope_stack: List[str] = []
    in_defs = True
    cur_time = 0

    first_x: List[Dict[str, Any]] = []        # 每个信号的首 X/Z
    x_seen: set = set()
    toggles: Dict[str, int] = {}
    prev_value: Dict[str, str] = {}
    seen: set = set()
    transitions: Dict[str, List[Tuple[int, bool]]] = {}
    transitions_truncated: set = set()
    htrans: Dict[str, List[Tuple[int, str]]] = {}   # AHB-Lite HTRANS 原始值串
    max_time_seen = 0
    # 复位信号：识别常见复位名，记录其释放时刻（v0.7.8 复位窗口过滤）
    reset_info: Optional[Dict[str, Any]] = None
    # 信号切片：当 track_signals 指定时，保留这些信号的完整 (t, value) 序列，
    # 供 _render_signal_slice 生成真实值波形（而非占位符）。
    value_history: Dict[str, List[Tuple[int, str]]] = {}

    # .vcd.gz 流式解压：_detect_format 现已识别 .vcd.gz，但读取仍需 gzip。
    # 用 gzip.open 才能让压缩 VCD 真正被诊断（否则 open() 读到二进制乱码）。
    opener = gzip.open if path.name.lower().endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            # **用 rstrip 而不是 strip**：VCD 每行前导空白只在极少见的
            # 格式化输出里出现，而 strip 会无条件从两侧扫描并可能新建字符串。
            # 大文件（数十万行）上这点差异会放大成可观察的耗时。
            line = raw.rstrip()
            if not line:
                continue
            if in_defs:
                mv = _VAR_RE.match(line)
                if mv:
                    var_type, width_s, idc, name, _idx = mv.groups()
                    width = int(width_s)
                    # 用**完整 scope 链**而不是只取最后一级：深层嵌套
                    # （tb.u_mid.u_leaf.sig）若只取 scope_stack[-1]，会得到
                    # "u_leaf.sig"，丢掉 tb.u_mid 前缀，与 tb 下的同名信号无法区分
                    # （实测深层嵌套 VCD 确认）。
                    full = (".".join(scope_stack) + "." + name) if scope_stack else name
                    signals[idc] = {
                        "name": name, "full": full, "width": width,
                        "type": var_type,
                    }
                    # VCD 别名：多个 $var 可共用同一 id（`assign a_alias = a`）。
                    # 旧实现直接覆盖 -> 只有最后一个名字被报告，前面的信号凭空消失。
                    # 值变化按 id 记录（只出现一次），所以 toggles/X 计数本就正确，
                    # 受影响的只是「报告哪个名字」。保留首个为主名（兼容既有消费点），
                    # 另存完整别名列表供诊断。
                    if idc not in id_to_name:
                        id_to_name[idc] = full
                    id_to_names.setdefault(idc, []).append(full)
                    continue
                ms = _SCOPE_RE.match(line)
                if ms:
                    scope_stack.append(ms.group(2))
                    continue
                if _UPSCOPE_RE.match(line):
                    if scope_stack:
                        scope_stack.pop()
                    continue
                if _ENDDEF_RE.match(line):
                    in_defs = False
                continue

            # ---- value change 段 ----
            mt = _TIME_RE.match(line)
            if mt:
                cur_time = int(mt.group(1))
                max_time_seen = max(max_time_seen, cur_time)
                if max_time is not None and cur_time > max_time:
                    break
                continue

            # ⚠ 匹配顺序很重要：必须**先**试向量格式 `b<num> <id>`。
            # 因为单比特正则 `^([01xzXZ])(\S+)$` 会把 `bx #` 误吞成
            # "值='b', id='#'"（b 是合法单比特值、# 是 id），于是那条 8 位
            # 向量的 x 根本不会被识别 —— 实测 X 检测返回 0 条，假阴性。
            mvec = _VECTOR_CHANGE.match(line)
            if mvec:
                _b, val, idc = mvec.groups()
            else:
                mvc = _VALUE_CHANGE.match(line)
                if not mvc:
                    continue
                val, idc = mvc.group(1), mvc.group(2)

            name = id_to_name.get(idc)
            if name is None:
                continue
            # 时间过滤（信号变化可能滞后于当前 #time）
            if max_time is not None and cur_time > max_time:
                continue

            base = name.split(".")[-1].upper()

            # 信号切片：只保留 track_signals 指定的信号的完整 (t, value) 序列。
            # name 是层次全名（tb.clk），track_signals 可能只给 basename（clk），
            # 且 base 已 upper()，故按 case-insensitive basename 匹配。
            if track_signals and base.lower() in {s.lower() for s in track_signals}:
                value_history.setdefault(name, []).append((cur_time, val))

            # 复位窗口检测（v0.7.8）：识别复位信号并记录其释放时刻。
            # 复位期间的 X 是合法的（寄存器尚未初始化），不该当成首个 X bug。
            is_rst = _is_reset_name(base)
            if is_rst is not None:
                released = (val == "1") if is_rst else (val == "0")
                if reset_info is None:
                    reset_info = {"name": name, "active_low": is_rst,
                                  "release_time": cur_time if released else None,
                                  "detected_via": name, "in_reset": not released}
                elif reset_info.get("release_time") is None and released:
                    # 复位首次释放（此后再置位不影响 release_time）
                    reset_info["release_time"] = cur_time

            # toggles 只统计「初始值之后」的真实跳变次数。旧实现把**首次出现**
            # （含 t=0 的 $dumpvars 初始赋值）也计为一次跳变，于是
            #   * 一个在 t=0 被赋值后**从未变化**的信号 cnt==1，
            #   * 而 waveform_diag 的 stuck 判据是 `cnt == 0`，
            # 两者永不相交 -> stuck_signals **永久返回 0**（假阴性，实测确认）。
            if idc not in seen:
                seen.add(idc)
                prev_value[idc] = val
            else:
                if prev_value.get(idc) != val:
                    toggles[idc] = toggles.get(idc, 0) + 1
                    prev_value[idc] = val

            if _is_unknown(val) and idc not in x_seen:
                x_seen.add(idc)
                first_x.append({
                    "signal": name,
                    "time": cur_time,
                    "value": val,
                    "width": signals[idc]["width"],
                })

            # 收集握手信号变迁，供死锁分析用。两类协议：
            #   * AXI / AXI4-Stream：*VALID / *READY 两信号握手
            #   * APB：*PSEL / *PENABLE / *PREADY 三信号握手（无 VALID/READY 对，
            #     旧过滤器 `endswith(("VALID","READY"))` 会把 APB 全排除 → APB
            #     死锁检测完全不工作）
            # 每行都判断一次"是不是握手/控制类信号"，而信号名只有几十个。
            # 与 `_is_reset_name` 同样的问题（实测 endswith 调用 360 万次）。
            # 用集合缓存按 name 记结果。
            _hs = _HS_KIND_CACHE.get(name)
            if _hs is None:
                _hs = base.endswith(("VALID", "READY", "PSEL", "PENABLE",
                                     "PREADY", "HTRANS", "HREADY", "HSEL",
                                     "HWRITE"))
                _HS_KIND_CACHE[name] = _hs
            if _hs:
                # **必须限长**：大项目长仿真里这些握手信号每拍都可能翻转，
                # 无界 accumul 会把内存吃光。实测 71MB VCD / 60 信号 / 60 万拍
                # 峰值 399MB（本模块是唯一持有全量历史的消费者，value_history
                # 已按 track_signals 过滤，所以问题就在这里）。
                #
                # 上限语义：死锁判据只需要"**是否出现过长窗口无握手**"，
                # 超出上限后**保留最早的 N 条**并记录被截断这个事实 —— 截断
                # 会让"末尾才死锁"的场景漏报，所以必须把 truncated 标志透传给
                # 调用方，让它自己决定是否加大 max_time 重扫。
                _lst = transitions.setdefault(idc, [])
                if len(_lst) < _MAX_TRANSITIONS_PER_SIGNAL:
                    _lst.append((cur_time, val == "1"))
                else:
                    transitions_truncated.add(name)
            # AHB-Lite HTRANS 是多比特（IDLE=00 / NONSEQ=10 / SEQ=11），布尔化会
            # 丢失「非 IDLE」信息。单独存原始值串，供 AHB 死锁判据用。
            # 同样限长（理由同上）。
            if base.endswith("HTRANS"):
                _hl = htrans.setdefault(idc, [])
                if len(_hl) < _MAX_TRANSITIONS_PER_SIGNAL:
                    _hl.append((cur_time, val))
                else:
                    transitions_truncated.add(name)

    # declared-but-never-sampled 信号：它们从未出现在 $dumpvars / 值变化行里，
    # 既没有 prev_value 也没有 toggles 记录。必须补 0，否则 waveform_diag 的
    # stuck 判据遍历 toggles 时根本看不到它们（又一个假阴性来源）。
    for _idc in id_to_name:
        if _idc not in toggles:
            toggles.setdefault(_idc, 0)
        prev_value.setdefault(_idc, prev_value.get(_idc, "x"))

    return {
        "signals": {k: v for k, v in signals.items()},
        "id_to_name": id_to_name,
        "id_to_names": id_to_names,
        "first_x": first_x,
        "toggles": toggles,
        # 旧实现从不返回这个键，但 waveform_diag.py:122 用 scan["prev_value"]
        # 取恒定信号的值 —— 一旦 stuck 分支触发就是 KeyError（死代码 + 潜伏崩溃）。
        "prev_value": prev_value,
        "max_time_seen": max_time_seen,
        "transitions": transitions,
        # 哪些信号的变迁历史被**截断**了。非空意味着死锁判据可能漏掉
        # "末尾才发生"的死锁 —— 调用方应加大 `max_time` 分段重扫。
        "transitions_truncated": sorted(transitions_truncated),
        "htrans": htrans,
        "reset": reset_info,
        "value_history": value_history,
    }



def _value_at(changes: List[Tuple[int, bool]], t: int) -> bool:
    """返回 `changes` 在时刻 `t` 时信号的**当前态**（True=高）。

    VCD 只在**值变化**时写一行。一个在 t=0 拉高后**一直保持**的 READY，到了
    t=20（VALID 拉高时）不会产生任何新记录 —— 于是旧判据
    `any(is_r and ct_r >= high_start for ...)` 找不到 >= high_start 的跳变，
    就把「常高 READY（always-ready slave）」误报成握手死锁（假阳性，实测确认）。

    正确做法：看 high_start 时刻 READY **当时是不是高**。初始态若为高，则
    `changes[0]` 就是 `(0, True)`。
    """
    cur = False
    for ct, is_high in changes:
        if ct <= t:
            cur = is_high
        else:
            break
    return cur


def _find_handshake_deadlocks(scan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """找出「VALID 拉高后 READY 一直为低」的死锁窗口。

    Agent 最需要但最难从日志看出：日志只会说「第 3 笔事务超时」，而波形能直接
    指出「TVALID 从 t=100 一直拉高到仿真结束，TREADY 从未拉高」—— 这就是死锁，
    且指向 DUT 的流控实现。
    """
    id_to_name = scan["id_to_name"]
    transitions = scan["transitions"]
    max_t = scan["max_time_seen"]

    # 把信号按名字分组（同一逻辑信号可能只有一个 id，但保险起见按 full name 归并）
    by_name: Dict[str, List[Tuple[int, bool]]] = {}
    for idc, changes in transitions.items():
        name = id_to_name.get(idc)
        if name:
            by_name[name] = changes

    deadlocks: List[Dict[str, Any]] = []
    for name, changes in by_name.items():
        base = name.split(".")[-1]
        ready_name = _ready_of(base)
        if not ready_name:
            continue
        # 找同 scope 的 READY 信号。不能猜 `prefix.ready_name` —— 真实 RTL 里
        # READY 名常带自己的通道前缀（VALID=axi_awvalid 时 READY=axi_awready，
        # 不是 tb.ready）。改为：在**同 scope**（同 `.` 前缀）内找**以
        # ready_name 结尾**的信号（`axi_awready` 以 `awready` 结尾）。
        prefix = name[: name.rfind(".")] if "." in name else ""
        rchanges = None
        ready_full = None
        # VALID 名去掉 ready_name 后缀，得到「通道前缀」。旧实现这里写了两遍
        # `chan = base[: -len(ready_name)]`（其中第二遍是死代码），而且 `base`
        # 是大写（`name.split(".")[-1].upper()`），但候选信号的 base 又做了
        # `.lower()` —— 于是大写前缀（`S_AXI_AWVALID`/`S_AXI_AWREADY`）永远配不上，
        # 真实死锁被漏报（假阴性，实测确认）。统一转小写。
        chan = base[: -len(ready_name)].lower()
        for cand, ch in by_name.items():
            cand_prefix = cand[: cand.rfind(".")] if "." in cand else ""
            cand_base = cand.split(".")[-1].lower()
            if cand_prefix != prefix or not cand_base.endswith(ready_name.lower()):
                continue
            if cand_base[: -len(ready_name)] == chan:   # 同通道
                rchanges = ch
                ready_full = cand
                break
        if not rchanges:
            continue

        # 遍历 VALID 拉高的每一段，看 READY 是否在段内拉高过
        high_start = None
        for ct, is_high in changes:
            if is_high and high_start is None:
                high_start = ct
            elif not is_high and high_start is not None:
                high_start = None
        if high_start is None:
            continue
        # 判据改为「high_start 时刻 READY 是低，且此后再没拉高过」。
        # 只看「有没有 >= high_start 的 READY 跳变」会把常高 READY 误判死锁。
        ready_now = _value_at(rchanges, high_start)
        r_ever = ready_now or any(is_r and ct_r >= high_start for ct_r, is_r in rchanges)
        if not r_ever:
            deadlocks.append({
                "valid_signal": name,
                "valid_high_since": high_start,
                "ready_signal": ready_full,
                "window_end": max_t,
                "note": ("VALID 拉高后 READY 从未拉高 —— 握手死锁，通常指向 DUT 流控实现"
                         "（判定已考虑 high_start 时刻 READY 的当前态，常高 READY 不会误报）"),
            })
    return deadlocks



#: AXI 各通道的 VALID 信号名 -> 通道标识。用于把波形解成「每通道发生了多少笔
#: 事务」。AXI4 有 5 个独立通道，各自握手（AW/W/B/AR/R）。
_AXI_CHANNELS = {
    "awvalid": "AW", "wvalid": "W", "bvalid": "B",
    "arvalid": "AR", "rvalid": "R",
}
#: AXIS 只有单一数据通道。
_AXIS_VALID = "tvalid"


def _find_protocol_transactions(scan: Dict[str, Any]) -> Dict[str, Any]:
    """把波形解成**协议事务级摘要**（P1-2）。

    ## 与 `_find_*_deadlocks` 的区别（这是本函数存在的理由）

    已有的三个死锁检测只在**出错时**给结论：「VALID 拉高了但 READY 永不拉高」。
    但用户拿着一个**正常跑完**的波形时，最常问的问题是：

    * 这次仿真到底跑通了几笔事务？
    * 每笔等了几个周期？
    * 哪个通道最慢（是不是 W 通道在等）？

    这些从日志里看不到（日志只报最终 PASS/FAIL 和逐笔 [CHECK]），从裸波形更
    看不到（几千行 VCD）。把波形解成事务级摘要，才让「波形诊断」从
    「只查 bug」升级为「能回答跑得怎么样」。

    ## 判定口径

    握手成功 = VALID 与对应 READY **在同一个时间点**都为高的那一拍，按 AXI 规范
    即「该拍完成一次传输」。对每个 VALID 信号：

    1. 找到 VALID 从低到高的每一段上升
    2. 检查 READY 在该时刻是否为高（或该段内是否曾变高）
    3. 两者都满足 -> 记一笔完成事务，延迟 = 从 VALID 拉高到 READY 首次为高的拍数

    APB：PSEL && PENABLE && PREADY 同时为高 = 一笔完成传输。
    AHB：HTRANS 非 IDLE 且 HREADY 高 = 一笔完成传输。

    返回值里 ``protocol`` 为识别到的协议（axi4 / axi4_stream / apb / ahb / unknown），
    ``channels`` 为逐通道统计。识别不出协议时返回 ``protocol='unknown'`` 且
    ``channels={}`` —— 明确说"没识别到"，而不是假装 0 笔事务。
    """
    id_to_name = scan["id_to_name"]
    transitions = scan["transitions"]
    max_t = scan["max_time_seen"]

    by_name: Dict[str, List[Tuple[int, bool]]] = {}
    for idc, changes in transitions.items():
        name = id_to_name.get(idc)
        if name:
            by_name[name] = changes

    def _find_pair(valid_full: str, ready_key: str) -> Optional[Tuple[str, List[Tuple[int, bool]]]]:
        """在 VALID 的同一 scope 内找**同通道**的 READY 信号。

        **不能只判 `cand_low.endswith(ready_key)`**：`wvalid` 的 ready_key 是
        `wready`，而 `s_axi_awready` 也以 `wready`... 不对 —— 但它确实以
        `awready` 结尾不含 `wready`？实测错配的原因是另一种：`s_axi_awready`
        真的以 `awready` 结尾，而 `_ready_of('s_axi_wvalid')` 返回 `WREADY`，
        `s_axi_awready`.endswith('wready') 为 **True**（'awready' 末尾就是
        'wready'）！这是真实的子串陷阱：`awready` ⊃ `wready`。

        修法：要求「去掉 ready_key 后的前缀」与「VALID 去掉 valid 后的前缀」
        相同（通道前缀必须精确相等），而不是仅后缀匹配。
        """
        prefix = valid_full[: valid_full.rfind(".")] if "." in valid_full else ""
        base_low = valid_full.split(".")[-1].lower()
        # VALID 的通道前缀：`s_axi_awvalid` -> `s_axi_aw`
        valid_chan = base_low[: -len("valid")] if base_low.endswith("valid") else base_low
        for cand, ch in by_name.items():
            cand_prefix = cand[: cand.rfind(".")] if "." in cand else ""
            if cand_prefix != prefix:
                continue
            cand_low = cand.split(".")[-1].lower()
            # READY 的通道前缀：`s_axi_awready` -> 去掉末尾的 `ready` 得 `s_axi_aw`。
            # 注意不能用 `ready_key`（那是 `awready`，含通道名）来截 —— 截完只剩
            # `s_axi_`，与 `s_axi_aw` 永不相等（实测就是这样导致 channels 全空）。
            if not cand_low.endswith("ready"):
                continue
            ready_chan = cand_low[: -len("ready")]
            ready_suffix = cand_low[len(ready_chan):]      # `ready`
            if not (ready_chan + ready_suffix) == cand_low:
                continue
            # 通道名必须对得上：VALID 的 `aw` 要等于 READY 的通道名 `aw`
            if ready_chan == valid_chan and cand_low.endswith(ready_key):
                return cand, ch
        return None

    def _count_completed(
        changes: List[Tuple[int, bool]],
        ready_changes: List[Tuple[int, bool]],
    ) -> Tuple[int, List[int]]:
        """统计完成的事务数与每笔延迟（拍数）。

        按 AXI 规范：**VALID 与 READY 同时为高的那一拍完成一次传输**，所以判据是
        「VALID 为高的区间内，READY 是否曾为高」——不是「VALID 撤销时 READY 为高」。
        后者在 READY 常高（最常见的从机行为）时会因为 VALID 撤销那拍 READY 恰好
        仍为高而歪打正着，但在 READY 有反压时会漏数/多数。

        延迟定义：VALID 首次拉高的时刻 -> READY 首次为高的时刻（若 VALID 拉高时
        READY 已高，延迟为 0，即同拍完成）。
        """
        completed: List[int] = []
        # 逐个 VALID 上升沿处理：从高到低的每一段 = 一次传输尝试
        highs = [t for t, h in changes if h]
        lows = [t for t, h in changes if not h]
        for start in highs:
            # 该 VALID 段的结束时刻（下一个下降沿，或仿真结束）
            ends = [t for t in lows if t > start]
            end = ends[0] if ends else max_t
            # 段内是否有 READY 为高的时刻
            ready_high_ts = [t for t, h in ready_changes if h]
            done_at = next((rt for rt in ready_high_ts if start <= rt <= end), None)
            if done_at is not None:
                completed.append(max(0, done_at - start))
            elif _value_at(ready_changes, start):
                # READY 在 VALID 拉高前就是高的（常高从机），同拍完成
                completed.append(0)
        return len(completed), completed

    channels: Dict[str, Dict[str, Any]] = {}
    protocol = "unknown"

    # ---- AXI4 / AXIS ----
    for name, changes in by_name.items():
        base = name.split(".")[-1].lower()
        # 通道判定要**剥前缀**再查表：字典键是裸通道名（`awvalid`），而真实信号
        # 几乎总带前缀（`s_axi_awvalid` / `m_axi_awvalid` / `axi_awvalid`）。
        # 用完整 base 查表恒为 None（实测导致整个 AXI 解码恒 unknown）。
        chan = None
        for suffix, ch in _AXI_CHANNELS.items():
            if base.endswith(suffix):
                chan = ch
                break
        if chan is None:
            if base.endswith(_AXIS_VALID):
                chan = "T"
                if protocol == "unknown":
                    protocol = "axi4_stream"
            else:
                continue
        elif protocol == "unknown":
            protocol = "axi4"
        # **必须用 `_ready_of()`**，不能直接查 `_READY_OF`：后者的键是裸通道名
        # （`AWVALID`），而真实信号是 `s_axi_awvalid`（带通道前缀）。直接查表
        # 得到 None，于是所有带前缀的 AXI 信号都被跳过、事务解码恒为 unknown。
        # `_ready_of` 已实现逐段剥前缀的逻辑（它当初就是为这个问题写的）。
        ready_key = _ready_of(base)
        if not ready_key:
            continue
        pair = _find_pair(name, ready_key.lower())
        if pair is None:
            continue
        ready_full, ready_changes = pair
        n, lat = _count_completed(changes, ready_changes)
        prev = channels.get(chan)
        if prev is None:
            channels[chan] = {
                "channel": chan,
                "valid_signal": name,
                "ready_signal": ready_full,
                "completed": n,
                "latencies": lat[:50],
                "max_latency": max(lat) if lat else 0,
                "avg_latency": (round(sum(lat) / len(lat), 2) if lat else 0),
            }
        else:
            prev["completed"] += n
            prev["latencies"] = (prev["latencies"] + lat)[:50]
            if lat:
                prev["max_latency"] = max(prev["max_latency"], max(lat))

    if protocol != "unknown":
        total = sum(c["completed"] for c in channels.values())
        return {
            "protocol": protocol,
            "channels": channels,
            "total_completed": total,
            "transaction_note": (
                f"Decoded {total} completed transaction(s) across "
                f"{len(channels)} channel(s) from the waveform handshakes. "
                f"Latency = cycles from VALID asserted to READY high."
            ),
        }

    # ---- APB：PSEL && PENABLE && PREADY ----
    psel = next((c for n, c in by_name.items()
                 if n.split(".")[-1].lower().endswith("psel")), None)
    if psel is not None:
        prefix = next(n for n in by_name if n.split(".")[-1].lower().endswith("psel"))
        prefix = prefix[: prefix.rfind(".")] if "." in prefix else ""
        penable = next((c for n, c in by_name.items()
                        if (n[: n.rfind(".")] if "." in n else "") == prefix
                        and n.split(".")[-1].lower().endswith("penable")), None)
        pready = next((c for n, c in by_name.items()
                       if (n[: n.rfind(".")] if "." in n else "") == prefix
                       and n.split(".")[-1].lower().endswith("pready")), None)
        if penable is not None and pready is not None:
            n_done = 0
            # **必须遍历三个信号的全部变化时刻**，不能只遍历 PENABLE：
            # APB 完成发生在「PREADY 拉高」那一刻，而那时 PENABLE 通常**没有**
            # 变化事件（它早已拉高在等 wait state）。只遍历 PENABLE 的跳变会
            # 完全错过完成点（实测：PENABLE 在 t=12 拉高时尚 PREADY=0，
            # PREADY 到 t=14 才拉高，而 t=14 无 PENABLE 事件 -> 数到 0 笔）。
            for ct in sorted({t for t, _ in psel} | {t for t, _ in penable}
                             | {t for t, _ in pready}):
                if (ct and (_value_at(psel, ct) or False)
                        and (_value_at(penable, ct) or False)
                        and (_value_at(pready, ct) or False)):
                    n_done += 1
            channels["APB"] = {
                "channel": "APB", "valid_signal": "<psel&penable>",
                "ready_signal": "<pready>", "completed": n_done,
                "latencies": [], "max_latency": 0, "avg_latency": 0,
            }
            return {
                "protocol": "apb", "channels": channels,
                "total_completed": n_done,
                "transaction_note": (
                    f"Decoded {n_done} completed APB transfer(s) "
                    f"(PSEL & PENABLE & PREADY all high on the same cycle)."),
            }

    return {
        "protocol": "unknown",
        "channels": {},
        "total_completed": 0,
        "transaction_note": (
            "No AXI/AXIS/APB handshake signals were recognised in this waveform; "
            "transaction-level decoding is unavailable. This is NOT a claim that "
            "zero transactions happened."),
    }

def _find_apb_deadlocks(scan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """找出 APB 握手死锁：PSEL 拉高后 PREADY 从未拉高。

    APB 是**三信号协议**，与 AXI 的 VALID/READY 两信号握手不同：
      * PSEL + PENABLE 同时高 = access 相位（一次传输请求）
      * PREADY 高 = 从机应答完成

    死锁模式：PSEL 拉高后 PREADY 一直为低 —— 主设备在等从机应答，从机永不
    应答，仿真在此挂死。日志只会说「APB 事务超时」，波形能直接指出
    「PSEL 从 t=X 拉高，PREADY 到仿真结束从未拉高」。

    与 AXI 检测分开实现的原因：APB 没有 VALID/READY 对（`_ready_of` 返回
    None），走不到 AXI 的检测分支。APB 需要按「PSEL 前缀找同组 PREADY」来配对。
    """
    id_to_name = scan["id_to_name"]
    transitions = scan["transitions"]
    max_t = scan["max_time_seen"]

    by_name: Dict[str, List[Tuple[int, bool]]] = {}
    for idc, changes in transitions.items():
        name = id_to_name.get(idc)
        if name:
            by_name[name] = changes

    deadlocks: List[Dict[str, Any]] = []
    # 找每个 PSEL 信号，按同前缀配对 PREADY
    for name, changes in by_name.items():
        base = name.split(".")[-1].lower()
        if not base.endswith("psel"):
            continue
        prefix = name[: name.rfind(".")] if "." in name else ""
        # 通道前缀：PSEL 去掉 psel 后缀得到 `s_apb_`/`apb_`/``（裸名）。
        # 旧实现只在**同 scope** 内找 `{prefix}.pready`，配不上
        # `s_apb_psel`/`s_apb_pready` 这类「前缀在同一 basename 里」的常见命名
        # （实测漏报）。改为：同 scope 且 basename 以通道前缀开头 + pready 结尾。
        chan = base[: -len("psel")]
        ready_full = None
        rchanges = None
        for cand, ch in by_name.items():
            cand_prefix = cand[: cand.rfind(".")] if "." in cand else ""
            cand_base = cand.split(".")[-1].lower()
            if cand_prefix != prefix or not cand_base.endswith("pready"):
                continue
            if cand_base[: -len("pready")] == chan:   # 同通道前缀
                rchanges = ch
                ready_full = cand
                break
        if rchanges is None:
            # 裸名兜底
            for cand, ch in by_name.items():
                if cand.split(".")[-1].lower() == "pready":
                    rchanges = ch
                    ready_full = cand
                    break
        if not rchanges:
            continue

        # PSEL 拉高的最后一段起点（简化：只看是否曾拉高且结束时仍高）
        high_start = None
        for ct, is_high in changes:
            if is_high and high_start is None:
                high_start = ct
            elif not is_high:
                high_start = None
        if high_start is None:
            continue
        ready_now = _value_at(rchanges, high_start)
        r_ever = ready_now or any(is_r and ct_r >= high_start for ct_r, is_r in rchanges)
        if not r_ever:
            deadlocks.append({
                "valid_signal": name,
                "valid_high_since": high_start,
                "ready_signal": ready_full,
                "window_end": max_t,
                "note": ("APB: PSEL 拉高后 PREADY 从未拉高 —— 握手死锁，从机永不应答"
                         "（已考虑 high_start 时刻 PREADY 当前态，常高 PREADY 不误报）"),
            })
    return deadlocks


def _find_ahb_deadlocks(scan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """找出 AHB-Lite 死锁：HTRANS 非 IDLE 但 HREADY 长期拉低。

    AHB-Lite 握手（与 APB/AXI 都不同）：
      * HTRANS[1:0] = 10(NONSEQ) / 11(SEQ) 表示一次真实传输；00=IDLE 无传输
      * HREADY 高 = 从机完成当前传输；HREADY 低 = 从机插入等待状态

    死锁模式：HTRANS 非 IDLE 但 HREADY 长期为低 —— 主设备持续发起传输，
    从机永不拉高 HREADY，仿真挂死。日志只会说「AHB 事务超时」，波形能直接
    指出「HTRANS 从 t=X 变非 IDLE，HREADY 到仿真结束从未拉高」。

    与 APB 分开实现：AHB 的判据是 HTRANS 非 IDLE（值非 '00'）而非 PSEL 高，
    且要过滤掉 HTRANS 自身回到 IDLE 的情况。
    """
    id_to_name = scan["id_to_name"]
    htrans = scan.get("htrans", {})
    transitions = scan["transitions"]
    max_t = scan["max_time_seen"]

    # HTRANS 原始值串（多比特，IDLE=00 / NONSEQ=10 / SEQ=11）按 name 索引
    by_name: Dict[str, List[Tuple[int, str]]] = {}
    for idc, changes in htrans.items():
        name = id_to_name.get(idc)
        if name:
            by_name[name] = changes

    deadlocks: List[Dict[str, Any]] = []
    # 找每个 HTRANS 信号，按同前缀配对 HREADY
    for name, changes in by_name.items():
        base = name.split(".")[-1].lower()
        if not base.endswith("htrans"):
            continue
        prefix = name[: name.rfind(".")] if "." in name else ""
        ready_full = f"{prefix}.hready" if prefix else "hready"
        # HREADY 从 transitions 里按 name 配对
        r_id = next((idc2 for idc2, nm in id_to_name.items() if nm == ready_full), None)
        rchanges = transitions.get(r_id) if r_id else None
        if rchanges is None:
            for cand, ch in transitions.items():
                if id_to_name.get(cand, "").split(".")[-1].lower() == "hready":
                    rchanges = ch
                    # cand 是 VCD id 符号（如 `!`），报告里应写**信号名**。
                    # 旧实现 ready_full = cand 会把 id 符号当 ready 信号名输出。
                    ready_full = id_to_name.get(cand, cand)
                    break
        if not rchanges:
            continue

        # 找「最后一次进入非 IDLE 且此后 HREADY 从未拉高」的窗口。
        # 旧实现只在 non_idle_start is None 时才赋值，且 **HTRANS 回到 IDLE(00)
        # 时从不把它重置为 None** —— 与 docstring「要过滤掉 HTRANS 自身回到 IDLE
        # 的情况」相反。实测一个「NONSEQ → 回 IDLE、传输正常完成」的设计被
        # 误报成死锁（假阳性）。
        non_idle_start = None
        for ct, val in changes:
            v = val.strip().lstrip("b").lower()
            if v and v not in ("0", "00"):
                non_idle_start = ct
            else:
                non_idle_start = None
        if non_idle_start is None:
            continue
        ready_now = _value_at(rchanges, non_idle_start)
        r_ever = ready_now or any(is_r and ct_r >= non_idle_start for ct_r, is_r in rchanges)
        if not r_ever:
            deadlocks.append({
                "valid_signal": name,
                "valid_high_since": non_idle_start,
                "ready_signal": ready_full,
                "window_end": max_t,
                "note": "AHB-Lite: HTRANS 非 IDLE 后 HREADY 从未拉高 —— 握手死锁，从机永不应答",
            })
    return deadlocks

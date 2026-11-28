"""Agent 友好的 VCD/FST 波形诊断器（零外部依赖）。

背景：仿真失败时，Agent 通常只有一段日志和一份波形文件。日志会告诉它"第 3
笔事务 FAIL"，但不会告诉它**为什么**。传统做法是人打开 GTKWave，用鼠标拖时间轴、
点信号、看哪一拍变 X —— 这正是文本 Agent 做不到的事。

本模块把波形压缩成**面向文本的结论**：

  * **X/Z 传播点** —— 第一个未知值出现在哪个信号、哪个时刻。X 往往是根因：
    未复位的寄存器、未连接的端口、被 x 污染的组合逻辑。
  * **握手死锁窗口** —— 对 AXI4/APB 逐通道统计 VALID/READY 的高电平区间，
    找出「VALID 恒高但 READY 恒低」的时间窗（死锁）。
  * **信号翻转统计** —— 谁从未变化（可能是常量/未驱动）。

设计取舍（刻意不做的事）：

  * **不解析 FST**。FST 是压缩二进制格式，需要 zlib + 自定义位打包解码，
    且语义必须转回 VCD 才有意义。本工具只支持 VCD（文本格式）—— 这已覆盖
    默认输出（`run_sim` 的 `waveform_format` 默认 `vcd`）。遇到 FST 时给出
    可操作的错误，而不是抛出解码异常。
  * **不做图形/时序图渲染**。目标是"结论"，不是"图"。
  * **不加载整个波形到内存**。VCD 可能几百 MB，逐行流式解析。
"""

from __future__ import annotations

import gzip
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .core.types import err_result, ok_result

#: VCD 头部指令
_VAR_RE = re.compile(r"\$var\s+(\S+)\s+(\d+)\s+(\S+)\s+([^\s]+)(?:\s+(\S+))?\s*\$end")
_SCOPE_RE = re.compile(r"\$scope\s+(\S+)\s+(\S+)\s*\$end")
_UPSCOPE_RE = re.compile(r"\$upscope")
_ENDDEF_RE = re.compile(r"\$enddefinitions\s*\$end")
_VALUE_CHANGE = re.compile(r"^([01xzXZ])([^\s]+)$")
_VECTOR_CHANGE = re.compile(r"^([brh])([0-9a-fA-FxzXZ_]+)\s+(\S+)$")
_TIME_RE = re.compile(r"^#(\d+)")


def _is_unknown(val: str) -> bool:
    """值里是否含 x/z（单个 bit 或向量）。"""
    return "x" in val.lower() or "z" in val.lower()


# 常见复位信号名（v0.7.8 复位窗口过滤）。活跃低复位（释放 = 值变 1）在前。
_RESET_ACTIVE_LOW = ("rst_n", "rstn", "reset_n", "resetn", "aresetn", "presetn",
                     "rstni", "sys_rst_n", "p_rst_n", "nreset", "nrst")
_RESET_ACTIVE_HIGH = ("rst", "reset", "areset", "preset", "sys_rst", "core_rst")


def _is_reset_name(base: str) -> Optional[bool]:
    """若信号名是复位信号，返回 active_low；否则 None。"""
    b = base.lower()
    for n in _RESET_ACTIVE_LOW:
        if b == n or b.endswith("_" + n):
            return True
    for n in _RESET_ACTIVE_HIGH:
        if b == n or b.endswith("_" + n):
            return False
    return None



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
    scope_stack: List[str] = []
    in_defs = True
    cur_time = 0

    first_x: List[Dict[str, Any]] = []        # 每个信号的首 X/Z
    x_seen: set = set()
    toggles: Dict[str, int] = {}
    prev_value: Dict[str, str] = {}
    transitions: Dict[str, List[Tuple[int, bool]]] = {}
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
            line = raw.strip()
            if not line:
                continue
            if in_defs:
                mv = _VAR_RE.match(line)
                if mv:
                    var_type, width_s, idc, name, _idx = mv.groups()
                    width = int(width_s)
                    full = (scope_stack[-1] + "." + name) if scope_stack else name
                    signals[idc] = {
                        "name": name, "full": full, "width": width,
                        "type": var_type,
                    }
                    id_to_name[idc] = full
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

            prev = prev_value.get(idc)
            if prev != val:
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
            if base.endswith(("VALID", "READY", "PSEL", "PENABLE", "PREADY",
                              "HTRANS", "HREADY", "HSEL", "HWRITE")):
                transitions.setdefault(idc, []).append((cur_time, val == "1"))
            # AHB-Lite HTRANS 是多比特（IDLE=00 / NONSEQ=10 / SEQ=11），布尔化会
            # 丢失「非 IDLE」信息。单独存原始值串，供 AHB 死锁判据用。
            if base.endswith("HTRANS"):
                htrans.setdefault(idc, []).append((cur_time, val))

    return {
        "signals": {k: v for k, v in signals.items()},
        "id_to_name": id_to_name,
        "first_x": first_x,
        "toggles": toggles,
        "max_time_seen": max_time_seen,
        "transitions": transitions,
        "htrans": htrans,
        "reset": reset_info,
        "value_history": value_history,
    }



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
        chan = base[: -len(ready_name)]  # VALID 名去掉 ready_name 的通道前缀
        # 同 scope + READY 名以 ready_name 结尾 + **通道前缀一致**。
        # 只用后缀匹配会跨通道误配（wvalid 的后缀是 valid，会匹配到
        # awready —— 不同通道）。通道前缀一致才配对：awvalid/awready 的
        # 通道前缀都是 "aw"，wvalid/wready 都是 "w"。
        chan = base[: -len(ready_name)]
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
        r_ever = any(is_r and ct_r >= high_start for ct_r, is_r in rchanges)
        if not r_ever:
            deadlocks.append({
                "valid_signal": name,
                "valid_high_since": high_start,
                "ready_signal": ready_full,
                "window_end": max_t,
                "note": "VALID 拉高后 READY 从未拉高 —— 握手死锁，通常指向 DUT 流控实现",
            })
    return deadlocks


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
        ready_full = f"{prefix}.pready" if prefix else "pready"
        rchanges = by_name.get(ready_full)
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
        r_ever = any(is_r and ct_r >= high_start for ct_r, is_r in rchanges)
        if not r_ever:
            deadlocks.append({
                "valid_signal": name,
                "valid_high_since": high_start,
                "ready_signal": ready_full,
                "window_end": max_t,
                "note": "APB: PSEL 拉高后 PREADY 从未拉高 —— 握手死锁，从机永不应答",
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
                    ready_full = cand
                    break
        if not rchanges:
            continue

        # 找 HTRANS 变非 IDLE 且此后再无传输完成（HREADY 从未拉高）的窗口
        non_idle_start = None
        for ct, val in changes:
            v = val.strip().lstrip("b").lower()
            if v and v not in ("0", "00"):
                if non_idle_start is None:
                    non_idle_start = ct
        if non_idle_start is None:
            continue
        r_ever = any(is_r and ct_r >= non_idle_start for ct_r, is_r in rchanges)
        if not r_ever:
            deadlocks.append({
                "valid_signal": name,
                "valid_high_since": non_idle_start,
                "ready_signal": ready_full,
                "window_end": max_t,
                "note": "AHB-Lite: HTRANS 非 IDLE 后 HREADY 从未拉高 —— 握手死锁，从机永不应答",
            })
    return deadlocks


def _render_signal_slice(
    scan: Dict[str, Any],
    wanted: List[str],
    end_t: int,
    samples: int = 24,
) -> Optional[Dict[str, Any]]:
    """给定信号列表，输出紧凑 Markdown + ASCII 波形切片（真实值，非占位符）。

    用 ``_scan`` 采集的 ``value_history``（仅 track_signals 指定的信号）重建每个
    信号的值序列，按时间采样后生成 Markdown 表格 + ASCII 波形。
    返回 None 若这些信号在波形里一个都没找到。
    """
    vh = scan.get("value_history") or {}
    # 按名字（可能带层次前缀）匹配请求的信号
    matched: Dict[str, List[Tuple[int, str]]] = {}
    for w in wanted:
        base = w.split(".")[-1].lower()
        for name, hist in vh.items():
            if name == w or name.split(".")[-1].lower() == base:
                matched[w] = hist
                break
    if not matched:
        return None

    span = max(end_t, 1)
    step = max(1, span // max(1, samples - 1))
    stamps = list(range(0, end_t + 1, step)) or [0]

    def val_at(hist: List[Tuple[int, str]], t: int) -> str:
        last = "x"
        for ct, v in hist:
            if ct <= t:
                last = v
            else:
                break
        return last

    md = [f"### 波形切片（t=0..{end_t}，{len(stamps)} 采样，{len(matched)} 信号）", "",
          "| 信号 | " + " | ".join(str(t) for t in stamps) + " |",
          "|---" * (len(stamps) + 1) + "|"]
    ascii_rows: List[str] = []
    for name, hist in matched.items():
        cells = [val_at(hist, t) for t in stamps]
        md.append("| `" + name + "` | " + " | ".join(cells) + " |")
        ascii_rows.append(f"{name:<20} " + " ".join(f"{c:>10}" for c in cells))

    ascii_block = "\n".join(ascii_rows)
    return {
        "markdown": "\n".join(md) + "\n\n```\n" + ascii_block + "\n```",
        "signals_found": list(matched),
        "signals_missing": [w for w in wanted if w not in matched],
        "window": [0, end_t],
        "samples": len(stamps),
    }


def diagnose_waveform(
    waveform_path: str = "",
    signals: Optional[List[str]] = None,
    max_time: Optional[int] = None,
) -> Dict[str, Any]:
    """分析 VCD 波形，输出面向文本 Agent 的结论。

    ``signals``  只关注这些信号（其余仍参与 X 检测但不建明细）。
    ``max_time`` 限制分析窗口（时间单位与 VCD 内的 timescale 一致）。
    """
    if not waveform_path or not str(waveform_path).strip():
        return err_result("diagnose_waveform", "waveform_path is required.")
    p = Path(waveform_path)
    if not p.is_file():
        return err_result("diagnose_waveform", f"Waveform file not found: {waveform_path}")

    fmt = _detect_format(p)
    if fmt != "vcd":
        # FST/LXT2/WLF 是二进制压缩格式；本工具不做二进制解码，而是给出
        # 可操作的指引（改用 VCD 或用工具自带转换），而不是抛解码异常。
        return err_result(
            "diagnose_waveform",
            f"Unsupported waveform format '{fmt}' (only VCD is supported). "
            f"Re-run the simulation with waveform_format='vcd', or convert with "
            f"`vcd2fst`/`fst2vcd` from the Verilator distribution.",
            data={"format": fmt, "path": str(p.resolve())},
        )

    scan = _scan(p, max_time, signals)
    n_signals = len(scan["id_to_name"])

    # ---- 结论 1：X/Z 传播点（按时间升序）----
    first_x = sorted(scan["first_x"], key=lambda x: (x["time"], x["signal"]))
    # 只保留前 N 个（Agent 不需要全部；通常首几个就是根因）
    top_x = first_x[:20]

    # ---- 结论 2：从未翻转的信号（疑似常量/未驱动）----
    stuck = []
    for idc, cnt in scan["toggles"].items():
        name = scan["id_to_name"].get(idc)
        if cnt == 0 and (signals is None or name in (signals or [])):
            stuck.append({"signal": name, "value": scan["prev_value"].get(idc)})

    # ---- 结论 3：握手死锁（VALID 拉高后 READY 从未拉高 / AHB-Lite HTRANS 非_idle 而 HREADY 低）----
    deadlocks = (_find_handshake_deadlocks(scan) + _find_apb_deadlocks(scan)
                 + _find_ahb_deadlocks(scan))


    # ---- 可选：信号切片（Markdown + ASCII），让文本 Agent 真正「看」局部时序 ----
    signal_slice = _render_signal_slice(scan, signals or [], scan.get("max_time_seen", 0))

    summary = {
        "waveform": str(p.resolve()),
        "format": "vcd",
        "signal_count": n_signals,
        "time_range": {"start": 0, "end": scan["max_time_seen"]},
        "x_propagation": {
            "count": len(first_x),
            "first": top_x,
            "reset": scan.get("reset"),
            "interpretation": (
                "第一个未知值出现在上述信号/时刻。X 通常源于未复位的寄存器、"
                "未连接的端口或被 x 污染的组合逻辑 —— 从最早出现的那一条往"
                "驱动源追溯，通常就是根因。"
                if first_x else "未检测到未知值（X/Z）。"),
        },
        "handshake_deadlocks": {
            "count": len(deadlocks),
            "windows": deadlocks[:10],
            "interpretation": (
                "存在 VALID 拉高后 READY 从未拉高的窗口 —— 这是握手死锁，"
                "通常指向 DUT 的流控实现（如 ready 只在特定状态下拉高，但状态机"
                "卡在了别的状态）。从 valid_high_since 那一拍往后查 DUT 状态机。"
                if deadlocks else "未检测到握手死锁。"),
        },
        "stuck_signals": {
            "count": len(stuck),
            "signals": stuck[:20],
            "interpretation": (
                "这些信号在整个窗口内从未翻转，可能是常量、未驱动或被 optimize 掉了。"
                if stuck else "无恒定信号（所有被观测信号都至少翻转一次）。"),
        },
    }
    if signal_slice is not None:
        summary["signal_slice"] = signal_slice
    return ok_result("diagnose_waveform", summary)


def tool_diagnose_waveform(
    waveform_path: str = "",
    signals: Optional[List[str]] = None,
    max_time: Optional[int] = None,
) -> Dict[str, Any]:
    """Tool wrapper: diagnose a VCD waveform for X propagation and stuck signals."""
    return diagnose_waveform(waveform_path, signals=signals, max_time=max_time)

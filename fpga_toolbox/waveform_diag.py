"""Tool 13: Waveform diagnosis over VCD/.vcd.gz/FST dumps (v0.7.8/v0.9.0).

诊断层：把 ``waveform_scan._scan`` 的扫描结果压缩成面向文本 Agent 的结论，
并在请求时附一张信号切片（Markdown + ASCII）。

扫描/解析逻辑在 ``waveform_scan.py``；本模块只做结论解释与格式化。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .core.types import err_result, ok_result
from .waveform_scan import (
    _detect_format,
    _find_ahb_deadlocks,
    _find_apb_deadlocks,
    _find_handshake_deadlocks,
    # 刻意的再导出：tests/test_waveform_diag.py 按
    # `from fpga_toolbox.waveform_diag import _ready_of` 取它。
    # ruff F401 会删掉（已实测打断测试），故 noqa 保留。
    _ready_of,  # noqa: F401
    _scan,
)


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
    # 复位窗口内的 X 是**合法的**（寄存器尚未初始化），不该当成 bug 根因。
    # reset_info 已在 _scan 里提取（记录复位释放时刻 release_time），但旧实现
    # 从没用它过滤 first_x —— 结果复位期间正常的 X 会污染根因列表，把真正的
    # 传播起点挤到 top_x 之外。这里给每条 X 打上 in_reset_window 标注，并把
    # 复位释放**之后**的首个 X 排到前面（那才是真正的 bug 候选）。
    _reset = scan.get("reset") or {}
    _rel = _reset.get("release_time")
    if _rel is not None:
        for _x in first_x:
            _x["in_reset_window"] = _x["time"] <= _rel
        _post = [x for x in first_x if not x.get("in_reset_window")]
        _in = [x for x in first_x if x.get("in_reset_window")]
        first_x = _post + _in
    # 只保留前 N 个（Agent 不需要全部；通常首几个就是根因）
    top_x = first_x[:20]

    # ---- 结论 2：从未翻转的信号（疑似常量/未驱动）----
    stuck = []
    for idc, cnt in scan["toggles"].items():
        name = scan["id_to_name"].get(idc)
        if cnt != 0:
            continue
        if signals:
            # `signals` 参数是 basename（如 `never_toggles`），而 `name` 是层次
            # 全名（`tb.never_toggles`）。旧实现 `name in signals` 用全名比
            # basename，永远为 False —— 即使信号 cnt==0 也会被这条过滤吞掉，
            # stuck 依旧全空（假阴性）。改为 case-insensitive basename 匹配。
            if name.split(".")[-1].lower() not in {x.lower() for x in signals}:
                continue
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

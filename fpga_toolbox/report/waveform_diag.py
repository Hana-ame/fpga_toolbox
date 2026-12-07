"""Tool 13: Waveform diagnosis over VCD/.vcd.gz/FST dumps (v0.7.8/v0.9.0).

诊断层：把 ``waveform_scan._scan`` 的扫描结果压缩成面向文本 Agent 的结论，
并在请求时附一张信号切片（Markdown + ASCII）。

扫描/解析逻辑在 ``waveform_scan.py``；本模块只做结论解释与格式化。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..core.types import err_result, ok_result
from .waveform_scan import (
    _detect_format,
    _find_ahb_deadlocks,
    _find_apb_deadlocks,
    _find_handshake_deadlocks,
    _find_protocol_transactions,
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



#: 环境变量：允许用户指定 FST/LXT2 -> VCD 转换器（便于非 Verilator 发行版）。
_ENV_CONVERTER = "FPGA_TOOLBOX_FST2VCD"


def _find_converter() -> Optional[str]:
    """定位 ``fst2vcd``（FST -> VCD 转换器）。

    查找顺序：

    1. 环境变量 ``FPGA_TOOLBOX_FST2VCD``（用户显式指定，最高优先级）
    2. ``PATH`` 上的 ``fst2vcd``
    3. **Verilator 安装目录**下的 ``fst2vcd``

    第 3 条是必要的：实测本机两个 Verilator 安装（``/usr/share/verilator``
    与 ``~/.local/verilator``）**都没有**把 ``fst2vcd`` 装进 PATH ——
    它随发行版 tarball 提供但不一定被安装脚本复制。只查 PATH 会得出
    「没有转换器」的错误结论，而文件其实就在旁边。
    """
    env = os.environ.get(_ENV_CONVERTER, "").strip()
    if env and Path(env).is_file():
        return env
    found = shutil.which("fst2vcd")
    if found:
        return found
    # 从 verilator 可执行文件反推安装根目录，再找同级的 fst2vcd
    verilator = shutil.which("verilator")
    candidates: List[Path] = []
    if verilator:
        vp = Path(verilator).resolve()
        for base in (vp.parent, vp.parent.parent / "share" / "verilator" / "bin",
                     vp.parent.parent / "bin"):
            candidates.append(base / "fst2vcd")
    # 常见的发行版布局
    candidates += [
        Path("/usr/share/verilator/bin/fst2vcd"),
        Path("/usr/local/share/verilator/bin/fst2vcd"),
        Path.home() / ".local" / "verilator" / "bin" / "fst2vcd",
        Path.home() / ".local" / "verilator" / "share" / "verilator" / "bin" / "fst2vcd",
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def _convert_to_vcd(path: Path, converter: str) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    """把二进制波形转成临时 VCD 文件。

    返回 ``(vcd_path, error)``：成功时 ``error`` 为 None，临时文件由调用方负责
    清理（本工具用 ``try/finally`` 保证）。失败时给出结构化错误而不是抛异常。
    """
    tmpdir = tempfile.mkdtemp(prefix="fpga_wave_")
    out = Path(tmpdir) / (path.stem + ".converted.vcd")
    # **Windows 不能直接执行 .py 脚本**：`subprocess.run(["foo.py", ...])` 会抛
    #   OSError: [WinError 193] %1 is not a valid Win32 application
    # 因为 Windows 没有 shebang 机制，需要显式用解释器启动。真实 CI
    # （windows-latest）就是这么红的。
    # 判据：转换器是 `.py` 文件 -> 用当前解释器显式调用。这不是"只在 Windows
    # 生效"的特例：任何平台上用 Python 脚本作为转换器（如包一层自定义逻辑）
    # 都必须这样调用，否则依赖可执行位 + shebang 两个前提。
    cmd = [converter, "-o", str(out), str(path)]
    if converter.lower().endswith((".py", ".pyw")):
        cmd = [sys.executable] + cmd
    try:
        # fst2vcd 的用法是 `fst2vcd -o out.vcd in.fst`（也支持写 stdout，
        # 但显式 -o 更稳，避免与日志混流）。
        proc = subprocess.run(
            cmd,
            capture_output=True, text=True, timeout=300, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, err_result(
            "diagnose_waveform",
            f"Failed to run waveform converter {converter!r}: {exc}",
            data={"format": _detect_format(path), "path": str(path.resolve()),
                  "converter": converter},
        )
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()[-3:]
        return None, err_result(
            "diagnose_waveform",
            f"Waveform converter {converter!r} failed "
            f"(exit {proc.returncode}, output "
            f"{'missing' if not out.is_file() else 'empty'}).",
            diagnostics=[{
                "severity": "ERROR", "code": "E095", "path": "waveform.convert",
                "message": ("Converting the binary waveform to VCD failed: "
                            + (" / ".join(detail) if detail else "no diagnostic output")),
            }],
            data={"format": _detect_format(path), "path": str(path.resolve()),
                  "converter": converter},
        )
    return out, None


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

    original = p
    fmt = _detect_format(p)
    converted: Optional[Path] = None
    converted_from = fmt
    if fmt != "vcd":
        # **P1-2 FST 透明回退**：过去这里直接 err_result 拒绝，让用户自己去
        # 找 fst2vcd —— 但 FST 是 Verilator `--trace-fst` 的**默认推荐格式**
        # （比 VCD 小一个数量级），用户手里大量波形是 FST。要求他们先手工转换
        # 才能用诊断工具，等于把「波形诊断」这一核心能力挡在门外。
        #
        # 现在自动查找转换器并在临时目录转换。找不到时才给出**可操作**的
        # 指引（含具体路径与环境变量），而不是一句「Unsupported」。
        converter = _find_converter() if fmt == "fst" else None
        if converter:
            converted, conv_err = _convert_to_vcd(p, converter)
            if conv_err is not None:
                return conv_err
            p = converted  # 后续全部按 VCD 处理
        else:
            hint = (
                f"Unsupported waveform format '{fmt}' and no FST converter found. "
                f"Install Verilator's `fst2vcd` (it ships in the tarball's bin/ "
                f"directory) or point {_ENV_CONVERTER} at a converter "
                f"binary. Alternative: re-run the simulation with --trace-vcd / "
                f"waveform_format='vcd'."
            )
            return err_result(
                "diagnose_waveform", hint,
                diagnostics=[{
                    "severity": "ERROR", "code": "E095",
                    "path": "waveform.format",
                    "message": (f"{fmt!r} is a binary waveform format that cannot be "
                                f"parsed directly, and no fst2vcd converter was "
                                f"found on PATH, next to the verilator binary, or in "
                                f"the usual Verilator install locations. Set "
                                f"{_ENV_CONVERTER}=/path/to/fst2vcd to enable "
                                f"transparent conversion."),
                }],
                data={"format": fmt, "path": str(p.resolve()),
                      "converter_found": False},
            )

    try:
        scan = _scan(p, max_time, signals)
    finally:
        if converted is not None:
            # 临时目录用完即删（转换后的 VCD 可能很大）
            shutil.rmtree(converted.parent, ignore_errors=True)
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
        _sv = scan["prev_value"].get(idc)
        # **冻结在 X 与冻结在确定值是两种不同结论，必须分开说。**
        #
        # 旧的解释文案只写"可能是常量、未驱动或被 optimize 掉了" —— 而一个
        # 从头到尾都是 `x` 的信号**不是常量**：它压根没有值。读者看到
        # "常量"会以为 DUT 把它固定住了（设计意图），实际是没驱动。
        # 这与 218/219/220/221 同族：**未定义不是值**。
        _stuck_entry = {"signal": name, "value": _sv}
        if isinstance(_sv, str) and any(c in _sv.lower() for c in "xz"):
            _stuck_entry["unknown"] = True
        stuck.append(_stuck_entry)

    # ---- 结论 3：握手死锁（VALID 拉高后 READY 从未拉高 / AHB-Lite HTRANS 非_idle 而 HREADY 低）----
    deadlocks = (_find_handshake_deadlocks(scan) + _find_apb_deadlocks(scan)
                 + _find_ahb_deadlocks(scan))


    # ---- 结论 4：协议事务级摘要（P1-2）----
    # 死锁检测只在**出错**时给结论；正常跑完的波形最有价值的问题是
    # 「跑通了几笔、每笔多慢、哪个通道最慢」。这部分从日志和裸波形都看不出。
    transactions = _find_protocol_transactions(scan)

    # ---- 可选：信号切片（Markdown + ASCII），让文本 Agent 真正「看」局部时序 ----
    signal_slice = _render_signal_slice(scan, signals or [], scan.get("max_time_seen", 0))

    summary = {
        # `waveform` 指向**原始**文件（转换前），否则临时 VCD 被删后这个路径
        # 就是失效的，用户无从知道诊断的是哪个波形。
        "waveform": str(original.resolve()),
        "format": "vcd",
        "converted_from": (converted_from if converted_from != "vcd" else None),
        "conversion_note": (
            f"input was {converted_from!r}; it was transparently converted to VCD "
            f"for analysis, and the temporary file has been removed."
            if converted_from != "vcd" else None),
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
        "protocol_transactions": transactions,
        "stuck_signals": {
            "count": len(stuck),
            "signals": stuck[:20],
            "unknown_count": sum(1 for x in stuck if x.get("unknown")),
            # **三种成因分开表述**，因为它们对使用者的含义完全不同：
            #   * 确定值恒定 -> 常量 / 被 optimize 掉（可能正常）；
            #   * 恒定 X     -> 未驱动（几乎一定是 bug，且比"常量"严重）；
            #   * 有翻转      -> 正常。
            # 旧文案把前两者合称"可能是常量"，会把"没驱动"误导成"设计使然"。
            "interpretation": (
                ("这些信号在整个窗口内从未翻转。其中 "
                 f"{sum(1 for x in stuck if x.get('unknown'))} 个恒定为 X/Z "
                 "（未驱动，不是常量 —— 标了 unknown=true）；其余为确定值常量"
                 "或被 optimize 掉。")
                if any(x.get("unknown") for x in stuck) else
                ("这些信号在整个窗口内从未翻转，但都是确定值 —— 可能是常量或"
                 "被 optimize 掉了。")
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

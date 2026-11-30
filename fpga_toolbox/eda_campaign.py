"""Synopsys VCS/UVM, DC K-2015.06 & PrimeTime K-2015.06 Campaign Automation & Pitfall Guards.

Codifies production workflows and hard-won tool-boundary guards for ASIC/FPGA paper reproduction:
  * Remote csh-safe SSH/SCP runner generation with /dev/shm tmpfs staging & checkpoint/resume
  * VCS/UVM 1.2 golden log parser (delivered/fid_bad/NP_LAT/retry/UVM_ERROR/win_span/calibration)
  * DC K-2015.06 & PrimeTime K-2015.06 QoR/timing parser with fake-success & UID-423/119/530 guards
  * PrimeTime Verilog netlist blackbox cleaner (RDBUS/CLKCROSSBUS/CLKCROSSDFF -> scalar assign = 1'b0)
  * Paired-baseline bit-exact reproducibility verification
"""

from __future__ import annotations

import hashlib
import re
import shlex
import statistics
from shlex import quote as shlex_quote
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

if __package__ in (None, ""):
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    __package__ = "fpga_toolbox"

from .core.types import err_result, ok_result
from .core.slang_backend import _requires_tool

# ---- VCS / UVM Golden Regexes (Paper 1 DLR-MAC §1.2) ----
# 数字模式：允许千分位逗号（真实 VCS/DC 日志常写 `10,000`）。
# 若只写 (\d+)，`delivered=10,000` 会被截成 10——实测当 expected_frames=10
# 时会**误判通过**（实际交付 10000 帧却报 10 并 PASS），属静默错判。
_NUM = r"\d[\d,]*"


def _to_int(s: str) -> int:
    """把可能带千分位逗号的数字串转 int。"""
    return int(s.replace(",", ""))


def _to_float(s: str) -> float:
    return float(s.replace(",", ""))


# 字段顺序未定义（真实日志可能写成 `FID: fid_bad=0 delivered=10000`），
# 因此不能要求 `delivered=` 紧跟 `[C3900] FID:`。旧正则在前置 fid_bad 时
# 完全匹配不到 -> delivered=None -> 该场次被判 FAIL。改为只锚定
# `delivered=` 本身（仍限定在 FID 语义下的唯一字段名，不会误匹配其它行）。
_UVM_DELIVERED_RE = re.compile(r"\bdelivered=(" + _NUM + r")")
_UVM_FID_BAD_RE = re.compile(r"fid_bad=(" + _NUM + r")")
_UVM_LAT_RE = re.compile(
    r"\[C3900\]\s+NP_LAT:\s+frames=(" + _NUM + r")"
    r"(?:\s+min=(" + _NUM + r"))?\s+avg=(" + _NUM + r")"
    r"(?:\s+max=(" + _NUM + r"))?"
)
_UVM_RETRY_RE = re.compile(r"all_retry=(" + _NUM + r")")
_UVM_SENT_RE = re.compile(r"send_nums=(" + _NUM + r")")
_UVM_ERR_RE = re.compile(r"UVM_ERROR\s*:\s+(" + _NUM + r")")
# UVM_FATAL 与 UVM_ERROR 是**并列**的失败计数，且 FATAL 更严重（仿真会立即中止）。
# 旧实现只读 UVM_ERROR，实测 `UVM_FATAL : 3` 的日志仍判 passed=True —— 一份明确
# 报告了 3 个致命错误的仿真被当成通过。
_UVM_FATAL_RE = re.compile(r"UVM_FATAL\s*:\s+(" + _NUM + r")")
_UVM_WIN_SPAN_RE = re.compile(r"win_span=(" + _NUM + r")")
_UVM_CALIB_RE = re.compile(
    r"pcs_words=(" + _NUM + r").*?flips_exp=([0-9.,]+).*?flips_act=(" + _NUM + r")"
)

# ---- DC / PT QoR Regexes (§2.1, §3.2) ----
_QOR_SLACK_RE = re.compile(r"Critical Path Slack:\s*([-+]?[\d,]+(?:\.\d+)?)")
_QOR_TNS_RE = re.compile(r"Total Negative Slack:\s*([-+]?[\d,]+(?:\.\d+)?)")
_QOR_VIOL_RE = re.compile(r"No\. of Violating Paths:\s*(" + _NUM + r")")
_QOR_LEAF_RE = re.compile(r"Leaf Cell Count:\s*(" + _NUM + r")")
_QOR_COMB_RE = re.compile(r"Combinational Area:\s*([0-9.,]+)")
_QOR_NONCOMB_RE = re.compile(r"Noncombinat(?:ional|orial) Area:\s*([0-9.,]+)")

# ---- Vivado utilization/timing Regexes (P2: FPGA 资源与时序门禁) ----
# utilization 报告表格形如：
#   Slice LUTs | 1234 | 218400 | 0.56
#   Slice Registers | 567 | 436800 | 0.13
#   Block RAM Tile | 8 | 432 | 1.85
#   DSPs | 16 | 900 | 1.78
# 取每行「Used」列（第 2 个数字），不取 Available/Fixed/Unplaced。
_VIV_RES_ROW_RE = re.compile(
    r"^[|\s]*(CLB LUTs|Slice LUTs|LUT as Logic|LUT as Memory|Slice Registers|"
    r"Block RAM Tile|Block RAM|RAMB36|RAMB18|DSPs|DSP Blocks)\s*\|"
    r"\s*([0-9][0-9,]*)\s*\|",
    re.M)
# timing 报告（report_timing_summary）两种真实形状：
#   (a) 汇总表：WNS(ns) 是表头、值在下一行（同一列序）—— 难用单正则，改用
#       「表头出现 WNS(ns)」+「后续 -?[0-9.]+ 数字」的宽容匹配；
#   (b) check_timing / 纯文本：WNS(ns): -0.123 这种 key: value 形式。
# 先试 (b)，失败再退 (a) 的列序解析。
_VIV_WNS_RE = re.compile(r"WNS\((?:ns|ps)\)\s*[:=]?\s*(-?[0-9.]+)", re.I)
_VIV_WHS_RE = re.compile(r"WHS\((?:ns|ps)\)\s*[:=]?\s*(-?[0-9.]+)", re.I)
_VIV_TNS_RE = re.compile(r"TNS\((?:ns|ps)\)\s*[:=]?\s*(-?[0-9.]+)", re.I)
_VIV_FEP_RE = re.compile(r"Failing Endpoints\s*[:=]?\s*([0-9][0-9,]*)", re.I)
# Fmax：Vivado 不直接给，从 Clock Period 与 WNS 推 —— WNS<0 时实际可达周期 =
# period+|WNS|，Fmax=1000/该周期(ns) 得 GHz。
# Clock Summary 是**表格式**（表头 Period(ns)、值在时钟数据行同列），inline 正则
# 抓不到，实测 period=None -> fmax=None。用 _parse_clock_period 表格式解析。
_VIV_PERIOD_RE = re.compile(r"(?:Clock\s+Period|Period)\s*\((?:ns|ps)\)\s*[:=]?\s*([0-9.]+)", re.I)

# ---- Yosys stat Regexes (P2: 开源综合侧解析，与 Vivado 并列) ----
# `yosys -p stat` 报告形状：
#   === design ===
#      Number of cells:                  234
#        $_AND_                          100
#        $_DFF_P_                         80
#      Chip area for module '\design': 12345.678
_YOSYS_NCELLS_RE = re.compile(r"Number of cells:\s+([0-9,]+)")
_YOSYS_NWIRES_RE = re.compile(r"Number of wires:\s+([0-9,]+)")
_YOSYS_NBITS_RE = re.compile(r"Number of wire bits:\s+([0-9,]+)")
_YOSYS_AREA_RE = re.compile(r"Chip area for module.*?:\s+([0-9][0-9.]*)")
# nextpnr report 形状：
#   Device utilisation:
#   SLICE   1234/ 218400
#   LUT4    1000/ 218400
#   DSP     16/   900
# 取分子（used），分母（available）单独留作可用量。
_NEXTPNR_ROW_RE = re.compile(r"^\s*([A-Za-z0-9_]+)\s+([0-9]+)\s*/\s*([0-9,]+)", re.M)


def parse_uvm_log(log_text: str, expected_frames: Optional[int] = None) -> Dict[str, Any]:
    """Parse a VCS/UVM simulation log and apply strict pass/stale-simv gates."""
    lines = [ln for ln in log_text.splitlines() if ln.strip()]
    diags: List[Dict[str, Any]] = []

    def _last_int(pat: re.Pattern[str]) -> Optional[int]:
        matches = pat.findall(log_text)
        return _to_int(matches[-1]) if matches else None

    delivered = _last_int(_UVM_DELIVERED_RE)
    fid_bad = _last_int(_UVM_FID_BAD_RE)
    all_retry = _last_int(_UVM_RETRY_RE)
    send_nums = _last_int(_UVM_SENT_RE)
    uvm_error = _last_int(_UVM_ERR_RE)
    uvm_fatal = _last_int(_UVM_FATAL_RE)

    lat_matches = _UVM_LAT_RE.findall(log_text)
    frames_obs: Optional[int] = None
    lat_min: Optional[int] = None
    lat_avg: Optional[int] = None
    lat_max: Optional[int] = None
    if lat_matches:
        f_s, mn_s, av_s, mx_s = lat_matches[-1]
        frames_obs = _to_int(f_s)
        lat_min = _to_int(mn_s) if mn_s else None
        lat_avg = _to_int(av_s)
        lat_max = _to_int(mx_s) if mx_s else None

    win_spans = [_to_int(x) for x in _UVM_WIN_SPAN_RE.findall(log_text)]
    max_win_span = max(win_spans) if win_spans else None

    calib = _UVM_CALIB_RE.findall(log_text)
    pcs_words = _to_int(calib[-1][0]) if calib else None
    flips_exp = _to_float(calib[-1][1]) if calib else None
    flips_act = _to_int(calib[-1][2]) if calib else None

    # Stale simv / truncated log detection (§7)
    if len(lines) <= 2 or uvm_error is None:
        diags.append({
            "severity": "ERROR",
            "code": "E050",
            "path": "uvm.log",
            "message": "Log truncated or missing 'UVM_ERROR :' summary (possible stale simv binary or crash).",
        })

    target_frames = expected_frames if expected_frames is not None else frames_obs
    passed = (
        len(diags) == 0
        and delivered is not None
        and target_frames is not None
        and delivered == target_frames
        and fid_bad == 0
        and uvm_error == 0
        and not (uvm_fatal or 0)
        # 零帧不是"通过"：delivered=0 且 frames=0 时 0 == 0 成立，旧实现因此把
        # 一个**什么都没跑**的仿真判成通过（静默假通过）。要求至少交付 1 帧。
        and (target_frames or 0) > 0
        and (delivered or 0) > 0
    )

    data = {
        "passed": passed,
        "frames_expected": target_frames,
        "delivered": delivered,
        "fid_bad": fid_bad,
        "lat_min": lat_min,
        "lat_avg": lat_avg,
        "lat_max": lat_max,
        "all_retry": all_retry,
        "send_nums": send_nums,
        "retry_rate": round(all_retry / target_frames, 6) if (all_retry is not None and target_frames) else None,
        "uvm_error": uvm_error,
        "uvm_fatal": uvm_fatal,
        "max_win_span": max_win_span,
        "calibration": {
            "pcs_words": pcs_words,
            "flips_exp": flips_exp,
            "flips_act": flips_act,
            "act_over_exp": round(flips_act / flips_exp, 4) if (flips_act is not None and flips_exp) else None,
            "actual_rate": (flips_act / pcs_words) if (flips_act is not None and pcs_words) else None,
        } if pcs_words is not None else None,
    }
    if passed:
        return ok_result("parse_uvm_log", data, diagnostics=diags)
    return err_result(
        "parse_uvm_log",
        f"UVM run gate failed (delivered={delivered}/{target_frames}, fid_bad={fid_bad}, uvm_error={uvm_error}, uvm_fatal={uvm_fatal}).",
        diagnostics=diags,
        data=data,
    )


def aggregate_seed_medians(runs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute Table-3 style 5-seed medians and aggregate calibration rates.

    入参必须是 **``parse_uvm_log(...)["data"]``** 的内层数据，而不是它的返回值
    本身。若误传整条 ToolResult（``{ok, tool, data, diagnostics, error}``），
    旧实现会静默得出 ``n_passed=0 / lat_avg_median=None``——调用方看到的是
    「全部种子失败」或「没有数据」，而不是「参数层级传错了」。这里显式探测
    并抛 ``ValueError``，把静默错误变成立刻可见的错误。
    """
    for r in runs:
        if isinstance(r, dict) and "data" in r and "ok" in r and "tool" in r:
            raise ValueError(
                "aggregate_seed_medians() expects the inner data dict (take the "
                '\'data\' key of parse_uvm_log(...)), not the full ToolResult '
                "envelope. Pass [r['data'] for r in results]."
            )
    lats = [r["lat_avg"] for r in runs if r.get("lat_avg") is not None]
    retries = [r["retry_rate"] for r in runs if r.get("retry_rate") is not None]
    tot_words = sum((r.get("calibration") or {}).get("pcs_words") or 0 for r in runs)
    tot_exp = sum((r.get("calibration") or {}).get("flips_exp") or 0.0 for r in runs)
    tot_act = sum((r.get("calibration") or {}).get("flips_act") or 0 for r in runs)
    return {
        "n_runs": len(runs),
        "n_passed": sum(1 for r in runs if r.get("passed")),
        "lat_avg_median": statistics.median(lats) if lats else None,
        "retry_rate_median": round(statistics.median(retries), 6) if retries else None,
        "calib_act_over_exp": round(tot_act / tot_exp, 4) if tot_exp > 0 else None,
        "calib_actual_rate": (tot_act / tot_words) if tot_words > 0 else None,
    }


def parse_dc_pt_qor(report_text: str, raw_log_text: str = "") -> Dict[str, Any]:
    """Parse Synopsys DC/PT QoR report and flag K-2015.06 fake-success & UID pitfalls."""
    diags: List[Dict[str, Any]] = []
    # 空输入 fail-closed：本模块其他解析器（parse_uvm_log / parse_yosys_stat /
    # parse_vivado_qor / parse_formal_result）在**函数层**就拒绝空输入，只有
    # 这一个漏了 —— 空输入返回 ok=True + 全 None。虽然 call_tool 包装层有
    # "Provide either ... both were empty" 校验挡住正常调用，但直接调用
    # （scripts/ 与测试都这么用）会得到「解析成功、数据全空」的结论。
    # 同一模块内语义应一致，否则调用方无法用统一口径处理"没数据"。
    if not str(report_text or "").strip() and not str(raw_log_text or "").strip():
        return err_result(
            "parse_dc_pt_qor",
            "Provide at least one of report_text / raw_log_text.",
            diagnostics=[{"severity": "ERROR", "code": "E050", "path": "dc.qor",
                          "message": "Both report_text and raw_log_text are empty."}],
        )
    combined = report_text + "\n" + raw_log_text

    # Pitfall E046: DC fake-success ("No paths." / UID-423)
    if "UID-423" in combined or "Invalid path group name" in combined:
        diags.append({
            "severity": "ERROR",
            "code": "E046",
            "path": "dc.qor",
            "message": "DC K-2015.06 UID-423: 'async_default' group unsupported in DC; measure recovery in PrimeTime with {**async_default**}.",
        })
    if len(report_text.strip()) < 700 and "No paths." in report_text:
        diags.append({
            "severity": "ERROR",
            "code": "E046",
            "path": "dc.qor",
            "message": "Fake-success report detected (<700B with 'No paths.').",
        })

    # Pitfall E047: set_max_fanout on net (UID-119)
    if "UID-119" in combined:
        diags.append({
            "severity": "ERROR",
            "code": "E047",
            "path": "dc.tcl",
            "message": "DC UID-119: set_max_fanout does not accept net objects (use enable_recovery_removal_arcs + high_fanout_net_threshold).",
        })

    # Pitfall E048: write_db unsupported in K-2015 (UID-530)
    if "UID-530" in combined or "write_db" in raw_log_text:
        diags.append({
            "severity": "ERROR",
            "code": "E048",
            "path": "dc.tcl",
            "message": "DC K-2015.06 UID-530: write_db / -format db unsupported; export Verilog (.v), .sdc, .sdf for PrimeTime.",
        })

    # Pitfall E049: OOM/disk kill
    if "Received Signal 15" in combined or "No space left on device" in combined:
        diags.append({
            "severity": "ERROR",
            "code": "E049",
            "path": "dc.env",
            "message": "Run terminated (Signal 15 / disk full). Stage workdir on /dev/shm and limit concurrent DC jobs <= 2.",
        })

    def _first_float(pat: re.Pattern[str], txt: str) -> Optional[float]:
        m = pat.search(txt)
        return _to_float(m.group(1)) if m else None

    def _first_int(pat: re.Pattern[str], txt: str) -> Optional[int]:
        m = pat.search(txt)
        return _to_int(m.group(1)) if m else None

    # Parse async_default section specifically if present (PrimeTime)
    async_sec = None
    m_async = re.search(r"Timing Path Group '\*\*async_default\*\*'.*?(?=\n\s*Timing Path Group|\Z)", report_text, re.S)
    if m_async:
        blk = m_async.group(0)
        async_sec = {
            "wns": _first_float(_QOR_SLACK_RE, blk),
            "tns": _first_float(_QOR_TNS_RE, blk),
            "violating_paths": _first_int(_QOR_VIOL_RE, blk),
        }

    comb_area = _first_float(_QOR_COMB_RE, report_text)
    noncomb_area = _first_float(_QOR_NONCOMB_RE, report_text)
    total_area = round(comb_area + noncomb_area, 6) if (comb_area is not None and noncomb_area is not None) else None

    all_slacks = [v for v in (_to_float(x) for x in _QOR_SLACK_RE.findall(report_text)) if v is not None]
    all_tns = [v for v in (_to_float(x) for x in _QOR_TNS_RE.findall(report_text)) if v is not None]
    all_viols = [v for v in (_to_int(x) for x in _QOR_VIOL_RE.findall(report_text)) if v is not None]
    worst_wns = min(all_slacks) if all_slacks else None
    total_tns = round(sum(all_tns), 6) if all_tns else None
    total_viols = sum(all_viols) if all_viols else None

    data = {
        "wns": worst_wns,
        "tns": total_tns,
        "violating_paths": total_viols,
        "leaf_cell_count": _first_int(_QOR_LEAF_RE, report_text),
        "combinational_area": comb_area,
        "noncombinational_area": noncomb_area,
        "total_cell_area": total_area,
        "async_default": async_sec,
        # timing_clean 只在**真的读到 WNS**时才有语义。认证「干净」需要证据，
        # 读不到 WNS 时给 None（未知），不撒谎成 False「时序脏」——那会让
        # Agent 误以为设计有问题并去追一个不存在的违例。
        # 注意 `total_viols` 可能是 None（报告里没有 "No. of Violating Paths"
        # 这一行）。旧写法 `total_viols == 0` 对 None 得 False，于是**全正 slack
        # 的干净设计被判成 timing_clean=False** —— 实测 "Critical Path Slack:
        # 0.100 / 0.250" 得到 wns=0.1 却 timing_clean=False，让 Agent 去追一个
        # 不存在的违例。缺违例行时以 slack 为准；只有明确读到 >0 才算违例。
        "timing_clean": (None if worst_wns is None
                         else (worst_wns >= 0.0
                               and (total_viols is None or total_viols == 0))),
    }

    # fail-closed：报告非空却一个指标都没解析出来 = 格式不匹配，不能算成功。
    # 早先这里直接 ok=True + 全 None，把「什么都没读到」当成「解析成功」。
    _qor_parsed = any(
        data.get(k) is not None
        for k in ("wns", "tns", "violating_paths", "leaf_cell_count",
                  "combinational_area", "noncombinational_area", "total_cell_area")
    )
    if str(report_text or "").strip() and not _qor_parsed:
        diags.append({
            "severity": "WARNING", "code": "W063", "path": "dc.qor",
            "message": ("QoR 报告非空但未解析出任何时序/面积指标（格式可能不匹配）。"),
        })

    if diags:
        return err_result(
            "parse_dc_pt_qor",
            f"Detected {len(diags)} Synopsys DC/PT pitfall(s).",
            diagnostics=diags,
            data=data,
        )
    return ok_result("parse_dc_pt_qor", data, diagnostics=diags)


def parse_vivado_qor(
    utilization_text: str = "",
    timing_text: str = "",
    min_fmax_ghz: Optional[float] = None,
    require_timing_clean: bool = False,
) -> Dict[str, Any]:
    """Parse a Vivado utilization (.rpt) + timing summary into resource/timing gates.

    为什么要分开传：Vivado 的 utilization 和 timing 是**两个独立报告文件**
    （report_utilization / report_timing_summary），不像 DC 那样合成一个 qor。
    两个都可选 —— 只给 utilization 就只出资源，只给 timing 就只出时序，都空则
    报错（fail-closed，绝不隐式通过）。

    资源解析取每行的 **Used** 列（表格第 2 个数字），不取 Available/Fixed，否则
    会把「资源总量」当成「已用量」，资源门禁就形同虚设。

    Fmax：Vivado 不直接报，从 Clock Period 与 WNS 推导 —— WNS<0 时实际可达周期
    为 period+|WNS|，Fmax=1/该周期（GHz）。

    门禁（P2「资源与时序门禁」）：解析只产数据，**门禁才产生回归价值**。给
    ``min_fmax_ghz`` 时 Fmax 低于该值记一条 E060 违例；``require_timing_clean=True``
    时 WNS<0 / 有违例端点记 E061。都给则两项都查。门禁违例会令 ok=False（与
    coverage_gate 的 fail-closed 一致），绝不静默放行。
    """
    diags: List[Dict[str, Any]] = []
    if not str(utilization_text or "").strip() and not str(timing_text or "").strip():
        return err_result(
            "parse_vivado_qor",
            "Provide at least one of utilization_text / timing_text.",
            diagnostics=[{"severity": "ERROR", "code": "E050", "path": "vivado.qor",
                          "message": "Both utilization_text and timing_text are empty."}],
        )

    resources: Dict[str, int] = {}
    for m in _VIV_RES_ROW_RE.finditer(utilization_text or ""):
        name = m.group(1).strip()
        used = _to_int(m.group(2).replace(",", ""))
        if used is not None:
            resources[name] = used

    if utilization_text and str(utilization_text).strip() and not resources:
        diags.append({
            "severity": "WARNING", "code": "W060", "path": "vivado.utilization",
            "message": "utilization 报告非空但未解析出任何资源行（表格格式可能不匹配）。",
        })

    # 时序解析：先试 key:value 形式（check_timing），失败再解析汇总表（header 行
    # 含 WNS(ns)/TNS(ns)，值在紧随其后的一行同列序）。真实 report_timing_summary
    # 是后者 —— 纯 key:value 正则抓不到，实测 wns/tns 全 None。
    wns = _first_float_v(_VIV_WNS_RE, timing_text)
    whs = _first_float_v(_VIV_WHS_RE, timing_text)
    tns = _first_float_v(_VIV_TNS_RE, timing_text)
    fep = _first_int_v(_VIV_FEP_RE, timing_text)
    period = _first_float_v(_VIV_PERIOD_RE, timing_text)
    if period is None:
        # Vivado Clock Summary 是表格式（表头 Period(ns)、值在时钟数据行），inline
        # 正则抓不到，实测 period=None -> fmax=None。用表格式解析兜底。
        period = _parse_clock_period(timing_text or "")

    if wns is None:
        _tbl = _parse_timing_table(timing_text or "")
        wns, tns, fep = (_tbl.get(k) for k in ("wns", "tns", "failing_endpoints"))

    fmax_ghz: Optional[float] = None
    if period is not None and period > 0:
        # WNS<0 说明时序违例，实际可达周期 = period + |WNS|
        eff_period = period + abs(wns) if (wns is not None and wns < 0) else period
        if eff_period > 0:
            # ns -> GHz 是 **1.0 / period**（1 ns 周期 = 1 GHz），不是 1000/period。
            # 旧写法的 1000.0/eff_period 得到的是 MHz 却当成 GHz 返回，实测
            # 10 ns 时钟被报成 100.0 GHz（正确值 0.1 GHz），**差 1000 倍**。
            # 后果：任何现实的 min_fmax_ghz 门禁（如 0.5）都会被静默骗过。
            fmax_ghz = round(1.0 / eff_period, 6)

    # timing_clean 必须同时看：WNS>=0、TNS>=0、且**没有违例端点**。
    # 旧实现漏了 failing_endpoints —— Vivado 可以 WNS 为正但仍有违例端点。
    # 同时 hold slack（whs）为负也是不干净。缺数据时保持 None（未知），
    # 不撒谎成 True「干净」。
    if wns is None or tns is None:
        timing_clean: Optional[bool] = None
    else:
        timing_clean = (
            wns >= 0.0 and tns >= 0.0
            and (fep is None or fep == 0)
            and (whs is None or whs >= 0.0)
        )

    data: Dict[str, Any] = {
        "tool_family": "vivado",
        "resources": resources,
        "wns": wns,
        "whs": whs,
        "tns": tns,
        "failing_endpoints": fep,
        "fmax_ghz": fmax_ghz,
        "clock_period_ns": period,
        "timing_clean": timing_clean,
    }

    # 时序门禁（P2「资源与时序门禁」）：解析只产数据，**门禁才产生回归价值**。
    # 给 min_fmax_ghz 时 Fmax 低于该值记 E060；require_timing_clean=True 时
    # WNS<0 或有违例端点记 E061。任一违例即令 ok=False（与 coverage_gate 的
    # fail-closed 一致），绝不静默放行。
    if require_timing_clean and timing_clean is not True:
        diags.append({
            "severity": "ERROR", "code": "E061", "path": "vivado.timing",
            "message": (f"Timing not clean: WNS={wns}, TNS={tns}, "
                        f"failing_endpoints={fep}."),
        })
    if min_fmax_ghz is not None:
        if fmax_ghz is None:
            diags.append({
                "severity": "ERROR", "code": "E060", "path": "vivado.timing",
                "message": ("min_fmax_ghz given but Fmax could not be derived "
                            "(no clock period); cannot verify "
                            f">= {min_fmax_ghz} GHz."),
            })
        elif fmax_ghz < min_fmax_ghz:
            diags.append({
                "severity": "ERROR", "code": "E060", "path": "vivado.timing",
                "message": f"Fmax {fmax_ghz} GHz below floor {min_fmax_ghz} GHz.",
            })

    if diags:
        return err_result(
            "parse_vivado_qor",
            f"Detected {len(diags)} Vivado report issue(s).",
            diagnostics=diags,
            data=data,
        )
    return ok_result("parse_vivado_qor", data, diagnostics=diags)


def parse_yosys_stat(stat_text: str, nextpnr_text: str = "") -> Dict[str, Any]:
    """Parse a Yosys `stat` report (and optional nextpnr utilization) into FPGA metrics.

    P2「FPGA 综合侧门禁」开源侧解析，与 parse_vivado_qor（Vivado）并列。至少给一份
    （stat_text / nextpnr_text），都空则 fail-closed（绝不隐式通过）。

    Yosys stat：Number of cells/wires/wire bits + 每种 cell 类型的计数 + Chip area。
    nextpnr：Device utilisation 表 `TYPE used/available`，取分子（used）与分母
    （available）—— 资源门禁需要两者才能算占用率。
    """
    diags: List[Dict[str, Any]] = []
    if not str(stat_text or "").strip() and not str(nextpnr_text or "").strip():
        return err_result(
            "parse_yosys_stat",
            "Provide at least one of stat_text / nextpnr_text.",
            diagnostics=[{"severity": "ERROR", "code": "E050", "path": "yosys.stat",
                          "message": "Both stat_text and nextpnr_text are empty."}],
        )

    data: Dict[str, Any] = {"tool_family": "yosys"}
    if str(stat_text or "").strip():
        txt = stat_text
        def _int(pat: "re.Pattern[str]") -> Optional[int]:
            m_ = pat.search(txt)
            return _to_int(m_.group(1).replace(",", "")) if m_ else None

        data["number_of_cells"] = _int(_YOSYS_NCELLS_RE)
        data["number_of_wires"] = _int(_YOSYS_NWIRES_RE)
        data["number_of_wire_bits"] = _int(_YOSYS_NBITS_RE)
        area_m = _YOSYS_AREA_RE.search(txt)
        data["chip_area"] = _to_float(area_m.group(1)) if area_m else None

        # 逐 cell 类型计数：`$_AND_   100` 这类行（Yosys 逻辑单元/FF/MUX）
        cells: Dict[str, int] = {}
        in_cells = False
        for ln in txt.splitlines():
            s = ln.strip()
            if s.startswith("Number of cells:"):
                in_cells = True
                continue
            if in_cells:
                parts = s.split()
                if len(parts) == 2 and parts[1].isdigit():
                    cells[parts[0]] = int(parts[1])
                elif s and not s[0].isdigit():
                    # 遇到下一个非 cell 段（Chip area 等）就停止
                    if not s.startswith("$") and not s.startswith("\\"):
                        in_cells = False
        data["cell_types"] = cells
    else:
        data["number_of_cells"] = None
        data["number_of_wires"] = None
        data["number_of_wire_bits"] = None
        data["chip_area"] = None
        data["cell_types"] = {}

    if str(nextpnr_text or "").strip():
        utilization: Dict[str, Dict[str, int]] = {}
        for m in _NEXTPNR_ROW_RE.finditer(nextpnr_text):
            kind, used, avail = m.group(1), _to_int(m.group(2)), _to_int(m.group(3).replace(",", ""))
            utilization[kind] = {"used": used or 0, "available": avail or 0}
        data["nextpnr_utilization"] = utilization
    else:
        data["nextpnr_utilization"] = {}

    # fail-closed：给了非空文本却一个指标都没解析出来 = 报告格式不匹配。
    # 早先这里直接返回 ok=True + 全 None，调用方（Agent）会把「什么都没读到」
    # 当成「解析成功但设计是空的」，是最典型的静默通过。与 parse_vivado_qor
    # 的 W060 口径保持一致：有输入、无产出 -> 必须报诊断，不能隐式通过。
    _stat_parsed = any(
        data.get(k) is not None
        for k in ("number_of_cells", "number_of_wires",
                  "number_of_wire_bits", "chip_area")
    ) or bool(data.get("cell_types"))
    _nextpnr_parsed = bool(data.get("nextpnr_utilization"))
    if str(stat_text or "").strip() and not _stat_parsed:
        diags.append({
            "severity": "WARNING", "code": "W061", "path": "yosys.stat",
            "message": ("stat 报告非空但未解析出 Number of cells/wires/wire bits、"
                        "Chip area 或任何 cell 行（格式可能不匹配）。"),
        })
    if str(nextpnr_text or "").strip() and not _nextpnr_parsed:
        diags.append({
            "severity": "WARNING", "code": "W062", "path": "nextpnr.utilization",
            "message": "nextpnr 报告非空但未解析出任何 Device utilisation 行（格式可能不匹配）。",
        })

    if diags:
        return err_result(
            "parse_yosys_stat",
            f"Detected {len(diags)} Yosys/nextpnr report issue(s).",
            diagnostics=diags,
            data=data,
        )
    return ok_result("parse_yosys_stat", data, diagnostics=diags)


def parse_yosys_lint(log_text: str) -> Dict[str, Any]:
    """Parse a Yosys synthesis log and flag synthesizability hazards (P2 综合侧 Lint 门禁).

    拦截两类「仿真通过但综合不了/行为不对」的隐患：

    * **推断出 Latch** —— ``Latch inferred for signal`` 行（以及 stat 里的
      ``$_DLATCH_*`` / ``$dlatch`` cell）。组合逻辑缺 else/default 分支就会推断出
      锁存器，仿真可能碰巧通过，综合后行为不确定且不可时序收敛。
    * **组合环** —— ``Found a combinational loop`` / ``feedback path`` 行。
      **实测边界（Yosys 0.33）**：反馈环（如 `always @* q = d & fb; assign fb = q;`）
      Yosys **报成 "Latch inferred"**（走 E070），不是 comb-loop；纯反相器环会被
      opt 直接优化掉、不报错。所以 E071 是防御性兜底（覆盖会打印 comb-loop 的
      Yosys 版本/后端），**live 检测路径实际走 E070** —— 别指望 E071 在真日志里触发。

    fail-closed：发现任一隐患即 ok=False（与 coverage_gate 口径一致），绝不隐式通过。
    无 latch 也无 loop 时 ok=True（那是「综合干净」的正向结论，不是缺失数据）。
    """
    diags: List[Dict[str, Any]] = []
    text = log_text or ""

    # Latch 推断：逐信号捕获（`\mod.sig`），便于 Agent 定位到具体寄存器。
    latches: List[str] = []
    for m in re.finditer(r"Latch inferred for signal `([^']+)'", text):
        sig = m.group(1)
        if sig not in latches:
            latches.append(sig)

    # stat 里的 latch cell（opt 后的最终形态，如 `$dlatch` / `$_DLATCH_P_`）。
    dlatch_cells = 0
    for ln in text.splitlines():
        s = ln.strip()
        parts = s.split()
        if len(parts) == 2 and parts[1].isdigit() and "DLATCH" in parts[0].upper():
            dlatch_cells += int(parts[1])

    # 组合环。
    loops: List[str] = []
    for m in re.finditer(r"(Found (?:a |the )?combinational loop[^\n]*)", text, re.I):
        loops.append(m.group(1).strip())

    if latches or dlatch_cells:
        diags.append({
            "severity": "ERROR", "code": "E070", "path": "yosys.lint",
            "message": (f"Inferred latch(es) detected: signals={latches}, "
                        f"dlatch_cells={dlatch_cells}. "
                        "Incomplete comb branch -> non-deterministic post-synth behavior."),
        })
    if loops:
        diags.append({
            "severity": "ERROR", "code": "E071", "path": "yosys.lint",
            "message": f"Combinational loop detected: {loops[0]}.",
        })

    data: Dict[str, Any] = {
        "latch_signals": latches,
        "dlatch_cells": dlatch_cells,
        "comb_loops": loops,
        "synth_clean": not (latches or dlatch_cells or loops),
    }
    if diags:
        return err_result(
            "parse_yosys_lint",
            f"Synthesizability check failed: {len(diags)} hazard(s).",
            diagnostics=diags,
            data=data,
        )
    return ok_result("parse_yosys_lint", data, diagnostics=diags)


# Yosys 的时序单元 cell 家族。**不能只匹配 `$dff`** —— 真实 RTL 罕见裸
# `$dff`，绝大多数带复位/使能，Yosys proc 之后会变成 `$adff`（异步复位）、
# `$sdff`（同步复位）、`$dffe`（使能）、`$adffe`/`$sdffe`（复位+使能）、
# `$dffsr`（置位/复位）等。实测一个教科书式双时钟设计（两个 always_ff 带
# 异步复位）在 Yosys 0.33 下产出 2 个 `$adff`，旧正则一个都匹配不到，
# 于是 detect_cdc 报告 multi_clock=False / crossing_count=0 —— **完全盲**。
_DFF_CELL_RE = re.compile(
    r"cell\s+\$(?:adff|sdff|dffe|adffe|sdffe|dffsr|dff)\s+\S+")


# 严格的 SystemVerilog 标识符：只允许字母/数字/下划线/$，且不能以数字开头。
# 为什么必须这么严：`top` 会被**直接拼进** `yosys -p "<script>"`。Yosys 的 -p
# 脚本用 `;` 分隔命令，所以 `top="dut; write_verilog /tmp/x"` 会把后面的命令
# 当成独立 Yosys 命令执行 —— **实测可通过 run_yosys_lint 写出任意文件并返回
# ok=True**。这不是理论风险。（注：Yosys 0.33 没有 `!cmd` shell 转义，所以
# 这里是「任意 Yosys 命令 / 任意文件写」，不是 shell 执行；但危害同样严重。）
_SV_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


@_requires_tool("yosys")
def _safe_yosys_top(top: str) -> Optional[str]:
    """校验并返回可用于 Yosys 脚本的 top 名；非法返回 None。

    空字符串返回 ""（表示「未指定」，调用方按无 top 处理）。
    """
    t = (top or "").strip()
    if not t:
        return ""
    return t if _SV_IDENT_RE.match(t) else None


def _first_float_v(pat: "re.Pattern[str]", txt: str) -> Optional[float]:
    if not txt:
        return None
    m = pat.search(txt)
    return _to_float(m.group(1)) if m else None


def _parse_clock_period(txt: str) -> Optional[float]:
    """解析 Vivado Clock Summary，取第一个时钟的 Period(ns)。

    两种真实形状：
      (a) 表头含 Period(ns)，值在下一行同列：
            Clock     Period(ns)  Waveform(ns)
            sys_clk   10.000      {0.000 5.000}
      (b) Clock Summary 段（表头只是 Clock Summary，无 Period(ns) 字样），数据行
            Clock Summary
            sys_clk   10.000      {0.000 5.000}
            这里值行的第一个浮点就是周期。

    inline 正则抓不到（Period(ns) 若是表头、值在下一行；或 Clock Summary 段无
    Period(ns) 字样），实测 period=None -> fmax=None。两种都覆盖。
    """
    lines = [ln.strip() for ln in (txt or "").splitlines()]
    header_idx: Optional[int] = None
    for i, ln in enumerate(lines):
        if "Period(ns)" in ln:
            header_idx = i
            break
    if header_idx is None:
        # 形状 (b)：Clock Summary 段之后紧跟的第一个数据行
        for i, ln in enumerate(lines):
            if ln.lower().strip() == "clock summary":
                header_idx = i
                break
    if header_idx is None:
        return None
    j = header_idx + 1
    while j < len(lines):
        if any(ch.isdigit() for ch in lines[j]):
            for tok in lines[j].split():
                try:
                    return _to_float(tok)
                except (ValueError, TypeError):
                    continue
        j += 1
    return None


def _first_int_v(pat: "re.Pattern[str]", txt: str) -> Optional[int]:
    if not txt:
        return None
    m = pat.search(txt)
    return _to_int(m.group(1)) if m else None


def _parse_timing_table(txt: str) -> Dict[str, Optional[float]]:
    """解析 Vivado report_timing_summary 的**表格式**汇总（header + 下一行同列序）。

    真实形状（WNS/TNS/Failing Endpoints 是表头、值在紧随其后一行）：

        WNS(ns)  TNS(ns)  Failing Endpoints  Worst Hold Slack
        -0.123   -45.678        12               0.045

    做法简单稳健：找到含这些表头关键字的行，取它下面的第一个数据行，
    按列序对齐取值。返回 {wns, tns, failing_endpoints}，缺列给 None。
    """
    lines = [ln.strip() for ln in (txt or "").splitlines()]
    heads = ("wns", "tns", "failing endpoints")
    out: Dict[str, Optional[float]] = {"wns": None, "tns": None,
                                       "failing_endpoints": None}
    for i, ln in enumerate(lines):
        low = ln.lower()
        if "wns(" not in low and "wns " not in low and not low.startswith("wns"):
            continue
        # 找紧跟的**数据行**：Vivado 的表头和值行之间通常有一条 `----` 分隔线，
        # 而分隔线的每个 token 都是纯 `-`（含负号），会被 `_to_float` 当成 "负号"
        # 抛 ValueError（实测 ValueError: could not convert '-'). 数据行必然含
        # 至少一个数字字符，因此用它来区分数据行与分隔线。
        j = i + 1
        while j < len(lines):
            cand = lines[j]
            if cand and any(ch.isdigit() for ch in cand):
                break  # 找到数据行
            j += 1
        if j >= len(lines):
            break
        cols = lines[j].split()
        if not cols:
            continue
        # 不能按 header 列序对齐 —— header 里 "Failing Endpoints"/"Total Required
        # Time(ns)" 是多词，列数与数据行对不上。改为按语义取值：数据行前两个可解析
        # 浮点依次是 WNS、TNS（Vivado 的 Design Timing Summary 固定此顺序），其后
        # 第一个纯非负整数是 Failing Endpoints。
        def _safe_float(tok: str) -> Optional[float]:
            # 数据行里可能有纯 "-"（空 TNS(%) 列）或 ".."，_to_float 会抛 ValueError
            # —— 这里容错成 None，绝不让它冒泡成堆栈。
            try:
                return _to_float(tok)
            except (ValueError, TypeError):
                return None

        floats: List[float] = [v for v in (_safe_float(t) for t in cols) if v is not None]
        if len(floats) >= 1:
            out["wns"] = floats[0]
        if len(floats) >= 2:
            out["tns"] = floats[1]
        # Failing Endpoints 必须取**前两个浮点之后的**第一个整数列。
        # 旧实现从 `cols` 头部扫第一个非负整数 —— 当 WNS/TNS 恰好是**整数**
        # （Vivado 会输出 `0`、`1` 这种不带小数点的值）时，WNS 自己就被当成
        # fep 取走了。实测：
        #   "WNS 1, TNS 0.000, fep 7" -> fep 报成 1
        #   "WNS 0, TNS 0.000, fep 5" -> fep 报成 0
        # 后者尤其危险：真实有 5 个违例端点，却报 0 个 -> timing_clean 假通过。
        # 正解：跳过已经归给 WNS/TNS 的前两个数值列，从其后再找整数。
        _consumed = 0
        for idx, tok in enumerate(cols):
            if _consumed >= 2:
                break
            if _safe_float(tok) is not None:
                _consumed += 1
        for tok in cols[_consumed:]:
            iv = _to_int(tok) if tok.lstrip("-").isdigit() else None
            if iv is not None and iv >= 0:
                out["failing_endpoints"] = iv
                break
        break
    return out


def verify_paired_baseline_reproducibility(run_a: Dict[str, Any], run_b: Dict[str, Any]) -> Dict[str, Any]:
    """Verify bit-exact reproducibility between two baseline DC runs (§2.4 & §8.1)."""
    # 两个指标都必须**有值且相等**才算 bit-exact。旧实现只要求
    # leaf_cell_count 非 None，于是 total_cell_area 双方缺失时 `None == None`
    # 会判为「逐位一致」，bit_exact=True——用小样本证明核心结论，属假通过
    # （文档 §2.4 / §8.1 要求用 Leaf Cell Count **与**总面积共同证明）。
    ca, cb = run_a.get("leaf_cell_count"), run_b.get("leaf_cell_count")
    aa, ab = run_a.get("total_cell_area"), run_b.get("total_cell_area")
    exact_cells = ca is not None and cb is not None and ca == cb
    exact_area = aa is not None and ab is not None and aa == ab
    ok = exact_cells and exact_area
    data = {
        "bit_exact": ok,
        "leaf_cell_count_a": run_a.get("leaf_cell_count"),
        "leaf_cell_count_b": run_b.get("leaf_cell_count"),
        "total_cell_area_a": run_a.get("total_cell_area"),
        "total_cell_area_b": run_b.get("total_cell_area"),
    }
    return ok_result("verify_paired_baseline", data) if ok else err_result(
        "verify_paired_baseline", "Paired baseline runs are not bit-exact identical."
    ) | {"data": data}


def _flatten_nets(expr: str) -> List[str]:
    """Flatten a Verilog port connection (including concatenations `{a, b}`) into scalar net names.

    注意：**保留位选择**（`.o_data({q_a[1], q_a[0]})` -> `['q_a[1]', 'q_a[0]']`，
    而不是合并成 `q_a`）。因为下游要求「逐根插入标量 assign」，对 `{q_a[1], q_a[0]}`
    这种拼接，展开成两条标量 assign 才能精确覆盖被 blackbox 驱动的位；若合并成
    `assign q_a = 1'b0;` 会用 1 位去驱动多位向量，反而引入位宽不匹配。
    """
    cleaned = expr.strip()
    if cleaned.startswith("{") and cleaned.endswith("}"):
        cleaned = cleaned[1:-1]
    nets: List[str] = []
    for part in cleaned.split(","):
        tok = part.strip()
        if not tok or tok.startswith("1'b") or tok.startswith("0") or tok.isdigit():
            continue
        if tok not in nets:
            nets.append(tok)
    return nets


def clean_netlist_for_pt(
    verilog_text: str,
    blackbox_modules: Sequence[str] = ("RDBUS", "CLKCROSSBUS", "CLKCROSSDFF"),
    # 输出端口识别：只认 `o_` 前缀会漏掉大量真实命名（`dout` / `vout` /
    # `q` / `out` / `data_out` / `valid_o` ...）。漏判的后果是：黑盒实例被删掉
    # 后，它驱动的网络**没有任何 assign**，成为悬空 wire —— 实测
    # `RDBUS #(.WIDTH(4)) u1 (.dout(d), .vout(valid))` 清理后
    # `verilator -Wall` 报 4 条 UNDRIVEN，而 PrimeTime link_design 恰恰拒绝
    # 未驱动网络，等于把工具想解决的问题换了个形式留下。
    # 这里扩充到常见的输出命名族；仍只做前缀/后缀匹配（保守），不猜数据流向。
    output_port_prefixes: Sequence[str] = (
        "o_", "out_", "out", "dout", "q_", "q", "data_out", "rd_", "rdata",
    ),
    output_port_suffixes: Sequence[str] = ("_o", "_out", "_dout", "_q", "out", "dout", "valid"),
) -> Tuple[str, Dict[str, Any]]:
    """Clean unresolved parameterized blackbox instances before PrimeTime link_design (§3.1).

    Removes instances of ``blackbox_modules`` inside each ``module ... endmodule`` block
    and emits scalar ``assign <net> = 1'b0;`` statements right before ``endmodule``
    (PrimeTime rejects concatenated ``assign {a,b} = 0;``).
    """
    bb_alt = "|".join(re.escape(m) for m in blackbox_modules)
    # 实例匹配必须容忍嵌套括号：
    #   1) 参数化覆盖 `RDBUS #(.WIDTH(8)) u_x (...)` —— 旧实现用 `\((.*?)\)`
    #      非贪婪，遇到 `#(` 里的第一个 `)` 就截断，导致这类实例完全匹配不到
    #      （removed_instances 恒为 0）。而这恰恰是本文档要解决的
    #      「参数化 RDBUS 位宽不一致」主场景。
    #   2) 端口值可含嵌套（`{a, b}` / `o[3:0]` / 嵌套调用）。
    # 用显式结构：可选 `#(...)` + 实例名 + 配平端口括号，两层都允许嵌套。
    _nested = r"(?:[^()]|\((?:[^()]|\([^()]*\))*\))*"
    inst_re = re.compile(
        # 不能锚定行首 `^[ \t]*`：DC 导出的网表常把整个模块压成一行
        # （`module t(o); output o; RDBUS #(.W) u (...); endmodule`），此时实例
        # 前面是 `; ` 而不是行首，锚定行首会完全匹配不到（实测 removed=0）。
        # 用 `(?<![\w.$])` 保证只在标识符边界起匹配，不误伤 `my_RDBUS_x` 之类。
        rf"(?<![\w.$])(?:{bb_alt})\b"
        rf"(?:\s*#\s*\(\s*{_nested}\s*\))?"
        rf"\s+(?:\\\S+|[A-Za-z0-9_\$]+)\s*\(\s*({_nested}\s*)\)\s*;",
        re.M | re.S,
    )
    port_re = re.compile(r"\.([A-Za-z0-9_]+)\s*\((" + _nested + r")\)")
    # `endmodule` 可能出现在注释或字符串里。旧的 `.*?endmodule` 会在注释中的
    # endmodule 上提前截断，导致该块之后的实例（如紧随注释的 RDBUS）落在块外
    # 而永不被清理（实测 removed_instances=0，网表原样输出）。
    # 用「模块体原子」逐 token 前进：注释/字符串整体跳过，只有真正的
    # endmodule 才结束匹配。
    # `endmodule` 可能出现在注释或字符串里。旧的 `.*?endmodule` 会在注释中的
    # endmodule 上提前截断，使该块之后的实例（如紧随注释的 RDBUS）落在块外而
    # 永不被清理（实测 removed_instances=0，网表原样输出）。
    # 逐个 token 前进：注释/字符串整体跳过，只有真正的 endmodule 才结束匹配。
    _SKIP = r'''/\*.*?\*/|//[^\n]*|"(?:[^"\\]|\\.)*"'''
    mod_re = re.compile(
        r"module\s+[A-Za-z0-9_\$](?:" + _SKIP + r"|(?!\bendmodule\b)[\s\S])*?\bendmodule\b",
        re.S,
    )
    # 注意：_clean_module 用 m.group(1) 取整块，因此上面整段必须是一个捕获组。
    # 但 `_SKIP` 里已含非捕获组，这里用外层括号包住整个模式。
    mod_re = re.compile(
        "(" + mod_re.pattern + ")",
        re.S,
    )

    removed_instances = 0
    tied_nets_total: List[str] = []

    def _clean_module(m: re.Match[str]) -> str:
        nonlocal removed_instances
        block = m.group(1)
        mod_ties: List[str] = []

        # 先解析本模块**真正的 output 端口名**，作为 tie-off 的权威判据。
        # 只靠端口前缀/后缀猜方向会把输入端口误判成输出：实测黑盒端口名
        # `.valid(in_valid)` 命中后缀 "valid"，于是产出
        # `assign in_valid = 1'b0;` —— 把**上游驱动的输入**短接到 0，
        # 是严重的功能性破坏（PrimeTime link_design 虽能过，但网表已错）。
        # 声明形式覆盖 ANSI / 非 ANSI / `output reg` / `output wire` 及带位宽。
        _out_ports: set = set()

        def _collect_dir_ports(kw: str) -> set:
            """收集 `output ...;` / `input ...;` 声明里的端口名。

            要同时支持两种写法：
              * ANSI：`module t(input logic clk, output logic y);` —— 声明在
                模块头的括号里，以逗号分隔、方向词重复出现。
              * 非 ANSI：`module t(clk, y); input clk; output y;` —— 声明是
                模块体内独立的 `;` 结尾语句。

            做法：**先提取模块头**（`module ... (...)` 括号内），按逗号切段并
            记录每段的方向词；再从模块体（头之后）用语句级正则找声明。
            不能对整块用 `\b{kw}\b[^;)]*[;)]` —— 模块头本身含 `)`，会在
            第一个 `)` 处截断而完全匹配不到（实测）。
            """
            names: set = set()
            mods = r"(?:reg|wire|logic|bit|signed|unsigned|var|tri|integer|int)"

            def _take(seg: str, want: str) -> None:
                if not re.search(rf"\b{want}\b", seg):
                    return
                b = re.sub(r"\[[^\[\]]*\]", " ", seg)
                b = re.sub(rf"\b{mods}\b", " ", b)
                b = re.sub(rf"\b{want}\b", " ", b)
                # 去掉语句结尾的 `;` 与包裹的括号：非 ANSI 的
                # `input clk;` 处理完是 " clk;"，尾分号会让标识符正则失配。
                b = b.replace(";", " ")
                for tok in b.split(","):
                    nm = tok.strip().strip("()").split("=")[0].strip()
                    if re.match(r"^[A-Za-z_][A-Za-z0-9_\$]*\Z", nm):
                        names.add(nm)

            # ANSI：模块头括号内按逗号切段
            _hm = re.search(r"\bmodule\b\s*[A-Za-z0-9_\$]*\s*\(([^;]*?)\)\s*;", block, re.S)
            if _hm:
                for _seg in _hm.group(1).split(","):
                    _take(_seg, kw)
            # 非 ANSI：模块体里独立的声明语句（去掉模块头后再找，避免混淆）
            _body = block[_hm.end():] if _hm else block
            for _pm in re.finditer(rf"\b{kw}\b[^;]*;", _body):
                _take(_pm.group(0), kw)
            return names

        _out_ports = _collect_dir_ports("output")
        # **输入端口**集合：黑盒连接到的输入端口由外部驱动，绝不能 tie 到 0
        # （会与上游驱动形成冲突）。但内部 wire（既非 input 也非 output 端口）
        # 一旦黑盒被删就成悬空网络，**必须** tie —— 这正是 PrimeTime
        # link_design 拒绝未驱动网络的场景。
        _in_ports = _collect_dir_ports("input")

        def _strip_inst(im: re.Match[str]) -> str:
            nonlocal removed_instances
            removed_instances += 1
            body = im.group(1)
            for pm in port_re.finditer(body):
                pname, conn = pm.group(1), pm.group(2)
                nets = _flatten_nets(conn)
                # **必须按「连接到的网线名」判方向，不是黑盒端口名**。
                # 黑盒端口（.valid / .q / .dout）与模块端口（in_valid / out_q）
                # 是两套命名，拿 pname 去比对模块 output 名单永远不命中。
                # 权威判据：网线名属于模块的 output 声明 -> 这个连接需要 tie。
                if _out_ports or _in_ports:
                    for net in nets:
                        # 位选（o[3:0]）只保留基名
                        base = net.split("[")[0].strip()
                        if not re.match(r"^[A-Za-z_][A-Za-z0-9_\$]*\Z", base):
                            continue  # 常量/表达式，不是可 tie 的网络名
                        # 输入端口由外部驱动 -> 绝不 tie；其余（output 端口 +
                        # 内部 wire）在黑盒删除后都需要 tie。
                        if base in _in_ports:
                            continue
                        if net not in mod_ties:
                            mod_ties.append(net)
                else:
                    # 无方向声明可依据时退回端口名启发式（保守）
                    _is_out = (
                        any(pname.startswith(pref) for pref in output_port_prefixes)
                        or any(pname.endswith(suf) for suf in output_port_suffixes)
                    )
                    if _is_out:
                        for net in nets:
                            if net not in mod_ties:
                                mod_ties.append(net)
            # 显式补一个换行再返回。实例行尾常带 `// comment`，它不在被掩掉的
            # 范围内（_SKIP 掩的是注释内容，但实例正则只吃掉 `...;`，注释仍留在
            # 原位）。若这里不补换行，产出的标记行会与那条注释拼在一起：
            #   // [fpga_toolbox:pt_clean] ... // trailing comment
            # 虽然仍是合法注释，但语义混乱、且掩盖了「实例已删除」这一信息。
            return ("// [fpga_toolbox:pt_clean] removed unresolved "
                    "parameterized blackbox instance\n")

        # **必须先掩掉注释与字符串再匹配实例**：旧实现直接在原文上跑
        # inst_re，于是注释里的 `// BUFX2 u_comment (...)` 也会被当成真实实例
        # 删除 —— 实测用户的注释行被替换成 pt_clean 注释（内容丢失），
        # 且一条注释行 + 两个实例产生 3 条替换注释（第一个 `// //` 还叠加了）。
        # 用等长占位把注释/字符串替换成哨兵字符，匹配完后原样还原，既不影响
        # 偏移也不误伤。
        _mask_store: List[str] = []
        def _mask(mm: re.Match[str]) -> str:
            _mask_store.append(mm.group(0))
            # 用不可能出现在实例正则里的同长度占位（\x00 填充）
            return "\x00" * len(mm.group(0))
        _masked = re.sub(_SKIP, _mask, block, flags=re.S)
        _stripped = inst_re.sub(_strip_inst, _masked)
        # 还原被掩掉的注释/字符串（长度一致，按顺序回填）
        def _unmask(mm: re.Match[str]) -> str:
            if not _mask_store:
                return mm.group(0)
            return _mask_store.pop(0)
        new_block = re.sub(r"\x00+", _unmask, _stripped)
        if mod_ties:
            # 只保留**尚未被驱动**的网络。原网表里可能已经存在
            # `assign o = 1'b0;`（用户手写的 tie-off，或上一个黑盒的兜底），
            # 再插一条就会形成**多驱动** —— PrimeTime `link_design` 对同一网络
            # 多个连续赋值会报错，而清理黑盒本就是为了让 link_design 通过。
            # 实测：源文件已有 `assign o = 1'b0;` 时，清理后输出两条
            # `assign o = 1'b0;`（重复驱动）。
            _existing_drivers = set()
            for _dm in re.finditer(
                    r"\bassign\s+([A-Za-z_][A-Za-z0-9_\$]*)\s*=", new_block):
                _existing_drivers.add(_dm.group(1))
            mod_ties = [n for n in mod_ties if n not in _existing_drivers]
        if mod_ties:
            tied_nets_total.extend(mod_ties)
            assigns = "\n".join(f"  assign {net} = 1'b0;" for net in mod_ties)
            # 只能在**真正的** endmodule 前插入 assign。旧实现用
            # re.sub(r"\bendmodule\b", ...) 会命中注释里的 endmodule，把
            # assign 语句插进注释中间，产出语法错误的网表（实测
            # `// mentions   assign o = 1'b0;\nendmodule but ...`）。
            # 这里定位块内最后一个被注释/字符串包住的 endmodule 之后的位置。
            real_end = None
            scan_re = re.compile(
                _SKIP + r"|\bendmodule\b",
                re.S,
            )
            for mm in scan_re.finditer(new_block):
                if mm.group(0) == "endmodule":
                    real_end = mm.start()
            if real_end is not None:
                new_block = new_block[:real_end] + assigns + "\n" + new_block[real_end:]
        return new_block

    cleaned = mod_re.sub(_clean_module, verilog_text)
    return cleaned, {
        "removed_instances": removed_instances,
        "tied_off_nets_count": len(tied_nets_total),
        "tied_off_nets": tied_nets_total,
        "blackbox_modules": list(blackbox_modules),
    }


# host / tag / 文件名允许的字符。生成的脚本会被 scp 到远端执行，参数若含
# shell 元字符就能注入任意命令（实测 host='x"; touch /tmp/PWNED; "' 会真的
# 执行 touch）。这里做白名单校验，从源头挡住注入。
# 注意必须用 `\Z` 而不是 `$`：Python 的 `$` 也匹配「末尾换行符之前」的位置，
# 于是 `tag='t\n'` 能通过校验，插入脚本后变成
#   TAG="t
#   "
# —— 换行把字符串字面量截断，后续内容成为独立 shell 命令（实测 host='h\n'
# 生成 HOST="host1 后接换行）。这是可用的命令注入绕道，四个白名单全部改成 \Z。
_HOST_RE = re.compile(r"^[A-Za-z0-9_.@:\[\]-]+\Z")
_TAG_RE = re.compile(r"^[A-Za-z0-9_.-]+\Z")
# remote_work_dir 允许目录分隔符（~/work、/tmp/foo），但绝不允许 shell 元字符：
# 它会被原文插进**远端执行**的脚本里（use_dev_shm=False 路径的
# `mkdir -p {remote_work_dir}/{tag}`）。漏校验它会让 host/tag/script 三道白名单
# 形同虚设 —— 攻击面从另一条参数绕进来。
_REMOTE_WORK_DIR_RE = re.compile(r"^[A-Za-z0-9_./~\-]+\Z")


def generate_remote_run_script(
    host: str,
    tag: str,
    local_script_name: str,
    remote_work_dir: str = "~/work",
    use_dev_shm: bool = True,
) -> str:
    """Generate a csh-safe remote SSH/SCP launcher with /dev/shm staging & progress tracking (§0.1, §9).

    参数会被写入待执行的 shell 脚本，因此做严格白名单校验：``host`` 只允许
    主机名/用户@主机/IPv6 括号形式，``tag`` 只允许 ``[A-Za-z0-9_.-]``，
    ``local_script_name`` 必须是纯文件名（不含路径与 shell 元字符），
    ``remote_work_dir`` 允许目录分隔符但同样拒绝 shell 元字符（它会被原文插进
    远端执行的脚本）。
    非法输入抛 ``ValueError`` 而不是生成一个带注入的脚本。
    """
    if not _HOST_RE.match(host):
        raise ValueError(
            f"Invalid host {host!r}: allowed characters are [A-Za-z0-9_.@:[]-] "
            "(user@host / IPv4 / [IPv6]). Shell metacharacters are rejected "
            "because the generated script is executed on the remote side."
        )
    if not _TAG_RE.match(tag):
        raise ValueError(
            f"Invalid tag {tag!r}: allowed characters are [A-Za-z0-9_.-]. "
            "The tag is used as a /dev/shm directory name in the generated script."
        )
    # 字符白名单挡不住**语义**危险：`.` 和 `..` 都只含允许字符，但它们作为
    # 路径段会让「清理临时目录」越界。旧实现只查字符，实测：
    #   tag='..'  -> WORK="/dev/shm/.."      -> 脚本执行 rm -rf /dev/shm/..  (= /dev)
    #   tag='.'   -> WORK="/dev/shm/."       -> rm -rf /dev/shm/.  (= /dev/shm 整目录)
    # 生成脚本末尾有 `rm -rf $WORK`，所以纯点的 tag 会删掉远超预期的东西
    # （与已修的 remote_work_dir='/' 属同一类问题，只是从 tag 侧绕进来）。
    if tag in (".", "..") or ".." in tag.split("."):
        raise ValueError(
            f"Invalid tag {tag!r}: '.' and '..' (and any component containing "
            "'..') are not valid directory names. The tag names a /dev/shm "
            "directory that the generated script later removes with rm -rf."
        )
    if not _REMOTE_WORK_DIR_RE.match(remote_work_dir):
        raise ValueError(
            f"Invalid remote_work_dir {remote_work_dir!r}: allowed characters are "
            "[A-Za-z0-9_./~-] (e.g. ~/work, /tmp/foo). Shell metacharacters are "
            "rejected because remote_work_dir is interpolated verbatim into the "
            "script executed on the remote side (use_dev_shm=False path)."
        )
    # 字符白名单挡不住**语义**危险：`..` 和根路径都能构造出远超预期范围的
    # 删除命令。旧实现只查字符，实测：
    #   remote_work_dir='/'                -> WORK="//t"        -> rm -rf //t  (= /t)
    #   remote_work_dir='~/work/..'        -> WORK="~/work/../t" -> rm -rf ~/t
    #   remote_work_dir='/dev/shm/..'      -> WORK="/dev/shm/../t" -> rm -rf /t
    # 生成脚本末尾是 `$SSH_CMD "bash -c 'rm -rf $WORK'"`，于是「清理临时目录」
    # 会变成删除主目录下的任意同名目录。这里显式拒绝 `..` 段与根路径。
    _wd_norm = remote_work_dir.rstrip("/")
    if ".." in remote_work_dir.split("/") or _wd_norm in ("", "~", "/"):
        raise ValueError(
            f"Invalid remote_work_dir {remote_work_dir!r}: must be a concrete "
            "sub-directory, not a root/'~' or a path containing '..'. The generated "
            "script ends with `rm -rf $WORK`, so a path that escapes the intended "
            "staging directory would delete unrelated files on the remote host."
        )
    base = Path(local_script_name).name
    if base != local_script_name or not re.match(r"^[A-Za-z0-9_.-]+\Z", base):
        raise ValueError(
            f"Invalid local_script_name {local_script_name!r}: must be a bare file "
            "name with only [A-Za-z0-9_.-] (no directories, no shell metacharacters)."
        )
    # 远端工作目录必须与 use_dev_shm 一致：脚本头把它算成 $WORK，下面的
    # mkdir/cd 以及**打印给用户的 scp/rm -rf 提示**都用 $WORK。
    # 旧实现只改了 mkdir/cd，末尾两条提示仍硬编码 /dev/shm/$TAG ——
    # use_dev_shm=False 时用户照着提示 scp 会去 /dev/shm 找一个不存在的目录
    # （报告其实在 remote_work_dir 下），rm -rf 也删不到真正的工作目录。
    work_dir = f"/dev/shm/{tag}" if use_dev_shm else f"{remote_work_dir}/{tag}"
    shm_line = f'  mkdir -p {work_dir} && cd {work_dir}\n'
    return f"""#!/usr/bin/env bash
# Auto-generated by fpga_toolbox.eda_campaign (csh-safe + /dev/shm tmpfs discipline)
set -euo pipefail
HOST="{host}"
TAG="{tag}"
WORK="{work_dir}"
SCRIPT="{local_script_name}"
SSH_CMD="ssh -oHostKeyAlgorithms=+ssh-rsa -oPubkeyAcceptedKeyTypes=+ssh-rsa $HOST"

scp "$SCRIPT" "$HOST:/tmp/$(basename "$SCRIPT")"
$SSH_CMD "bash -c '
{shm_line}  nohup bash /tmp/$(basename "$SCRIPT") > /tmp/${{TAG}}.nohup 2>&1 &
  echo PID=\\$!
'"
echo "Launched $TAG on $HOST. Collect reports after completion:"
echo "  scp -r $HOST:$WORK/report ./${{TAG}}_report"
echo "  $SSH_CMD \\"bash -c 'rm -rf $WORK'\\""
"""


def tool_clean_pt_netlist(
    in_verilog: str,
    out_verilog: str,
    blackbox_modules: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Tool wrapper: clean unresolved blackboxes from a DC Verilog netlist for PrimeTime."""
    inp = Path(in_verilog)
    if not inp.is_file():
        # 空字符串是"没给"，不是"路径不存在"。旧实现报 `Netlist not found: `
        # （冒号后跟空串），调用方看不出是自己漏传了参数还是路径写错。
        # registry 只校验"参数存在"，不校验空值 —— 空值语义由工具自己负责。
        if not str(in_verilog or "").strip():
            return err_result(
                "clean_pt_netlist",
                "in_verilog is empty: provide the gate-level netlist text or a "
                "path to it (in_verilog / in_verilog_path).",
                diagnostics=[{"severity": "ERROR", "code": "E008", "path": "in_verilog",
                              "message": "in_verilog is empty."}],
            )
        return err_result(
            "clean_pt_netlist",
            f"Netlist file not found: {in_verilog}",
            diagnostics=[{"severity": "ERROR", "code": "E008", "path": in_verilog,
                          "message": "The netlist path does not exist or is not a file."}],
        )
    # 与 sv_parser.py / validator.py 一致：DC 导出的网表注释里可能有
    # GBK/Shift-JIS/latin-1 字节，裸 read_text(utf-8) 会抛 UnicodeDecodeError
    # 带堆栈冒泡（"which byte" 之类信息全无）。errors="replace" 只影响注释文本，
    # 模块/实例结构照常解析。
    cleaned, stats = clean_netlist_for_pt(
        inp.read_text(encoding="utf-8", errors="replace"),
        blackbox_modules=tuple(blackbox_modules) if blackbox_modules else ("RDBUS", "CLKCROSSBUS", "CLKCROSSDFF"),
    )
    outp = Path(out_verilog)
    outp.parent.mkdir(parents=True, exist_ok=True)
    outp.write_text(cleaned, encoding="utf-8")
    stats["out_verilog"] = str(outp.resolve())

    # 产物自检：清理后输出里不应再出现黑盒模块的**实例**。若仍有残留，
    # 说明输入里那些实例的写法没被正则覆盖（如缺少分号、语法不完整、黑盒名
    # 出现在无法识别的构造里）。旧实现此时仍返回 ok=True + removed_instances=0，
    # 用户以为清理完了，实际 PrimeTime 仍会 link 失败——不仅要清理，还要
    # 证明清理生效。
    bb_names = blackbox_modules or ["RDBUS", "CLKCROSSBUS", "CLKCROSSDFF"]
    # 检测残留前先剥掉注释与字符串：黑盒名可能只出现在注释里（如
    # `// RDBUS is used elsewhere`），那不是实例，不能误报成未清理。
    _no_comment = re.sub(r"/\*.*?\*/|//[^\n]*|\"(?:[^\"\\]|\\.)*\"", " ", cleaned, flags=re.S)
    residual = []
    for name in bb_names:
        # 只认「实例化」形态：模块名后跟参数块 `#(` 或实例标识符
        # 实例名可能是 Verilog 转义标识符（`\u_bb/0 (...)`），也可能以 $
        # 开头；`\b` 在 `\` 之后不成立，旧正则漏掉转义实例名导致的残留。
        if re.search(rf"(?<![A-Za-z0-9_$]){re.escape(name)}\s*(?:#\s*\(|[A-Za-z_$\\])",
                     _no_comment):
            residual.append(name)
    if residual:
        return err_result(
            "clean_pt_netlist",
            f"Blackbox instance(s) still present in the cleaned netlist: {residual}. "
            "Their instantiation syntax was not matched (missing semicolon / truncated "
            "statement / unsupported construct). PrimeTime would still fail link_design.",
            diagnostics=[{
                "severity": "ERROR",
                "code": "E051",
                "path": "pt.netlist",
                "message": f"Unremoved blackbox instance(s) {residual}; netlist is not PT-clean.",
            }],
            data=stats,
        )
    return ok_result("clean_pt_netlist", stats)


# ---------------------------------------------------------------------------
# Agent 控制面：把 VCS/UVM 与 DC/PT 的分析能力注册成原子工具
#
# 背景：`parse_uvm_log` / `parse_dc_pt_qor` / `aggregate_seed_medians` /
# `generate_remote_run_script` 早已实现，但只有 `clean_pt_netlist` 注册进了
# registry —— 外部 Agent 通过 MCP 只能看到网表清理，拿不到 VCS/DC/PT 的日志
# 解析能力。没有商业 EDA 许可证的机器同样需要这些解析工具（日志是别人跑出来
# 的），所以它们必须能在**零 EDA** 环境下工作：输入是文本/文件路径，不是
# 真去调 vcs/dc_shell/pt_shell。
# ---------------------------------------------------------------------------


def _read_text_arg(text: str, path: str, what: str,
                   tool: str = "eda_campaign") -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """取文本内容：`text` 优先，其次读 `path`。

    两个参数都空、或 path 不存在时返回结构化错误（而不是让调用方看到
    KeyError / FileNotFoundError 堆栈）。
    """
    if text and str(text).strip():
        return str(text), None
    if path and str(path).strip():
        p = Path(path)
        if not p.is_file():
            return None, err_result(tool, f"{what} file not found: {path}")
        try:
            return p.read_text(encoding="utf-8", errors="replace"), None
        except OSError as exc:
            return None, err_result(tool, f"Cannot read {what} file {path}: {exc}")
    return None, err_result(
        tool,
        f"Provide either '{what.lower().replace(' ', '_')}_text' or "
        f"'{what.lower().replace(' ', '_')}_path' — both were empty.",
    )


def tool_parse_uvm_log(
    log_text: str = "",
    log_path: str = "",
    expected_frames: Optional[int] = None,
) -> Dict[str, Any]:
    """Parse a VCS/UVM simulation log into a structured pass/fail report."""
    txt, err = _read_text_arg(log_text, log_path, "UVM log", tool="parse_uvm_log")
    if err is not None:
        return err
    res = parse_uvm_log(txt or "", expected_frames=expected_frames)
    # parse_uvm_log 返回 {'ok':..., 'data':..., 'diagnostics':...} 形态，
    # 但 tool 名与信封的 tool 字段必须是本工具名，否则调用方无法区分。
    return {
        "ok": bool(res.get("ok")),
        "tool": "parse_uvm_log",
        "data": res.get("data") or {},
        "diagnostics": res.get("diagnostics") or [],
        "error": res.get("error"),
    }


def tool_parse_dc_pt_qor(
    report_text: str = "",
    report_path: str = "",
    raw_log_text: str = "",
    raw_log_path: str = "",
) -> Dict[str, Any]:
    """Parse a Synopsys DC/PT QoR report, flagging K-2015.06 fake-success pitfalls."""
    rep, err = _read_text_arg(report_text, report_path, "DC/PT report", tool="parse_dc_pt_qor")
    if err is not None:
        return err
    raw = ""
    if raw_log_text and str(raw_log_text).strip():
        raw = str(raw_log_text)
    elif raw_log_path and str(raw_log_path).strip():
        rp = Path(raw_log_path)
        if not rp.is_file():
            return err_result("parse_dc_pt_qor", f"Raw log file not found: {raw_log_path}")
        try:
            raw = rp.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return err_result("parse_dc_pt_qor", f"Cannot read raw log {raw_log_path}: {exc}")
    res = parse_dc_pt_qor(rep or "", raw_log_text=raw)
    return {
        "ok": bool(res.get("ok")),
        "tool": "parse_dc_pt_qor",
        "data": res.get("data") or {},
        "diagnostics": res.get("diagnostics") or [],
        "error": res.get("error"),
    }


def tool_parse_vivado_qor(
    utilization_text: str = "",
    utilization_path: str = "",
    timing_text: str = "",
    timing_path: str = "",
    min_fmax_ghz: Optional[float] = None,
    require_timing_clean: bool = False,
) -> Dict[str, Any]:
    """解析 Vivado utilization (.rpt) + timing summary 为资源/时序门禁指标。

    P2「资源与时序报告解析 + 门禁」：补齐 Vivado 侧的 LUT/BRAM/DSP/WNS/Fmax 解析，
    与已有的 parse_dc_pt_qor（Synopsys）并列。两份报告都可选，但**至少给一份**
    （都空则 fail-closed，绝不隐式通过）。utilization 取每行 Used 列（不取
    Available，否则把资源总量当已用量、门禁形同虚设）；timing 表格式汇总
    （WNS/TNS 在表头、值在下一行）由 _parse_timing_table 按语义取值。

    门禁：给 ``min_fmax_ghz`` 时 Fmax 低于该值 -> E060；``require_timing_clean=True``
    时 WNS<0 或有违例端点 -> E061。任一违例即 ok=False（fail-closed）。
    """
    res_util, err_u = _read_text_arg(
        utilization_text, utilization_path, "Vivado utilization report",
        tool="parse_vivado_qor")
    # 只给了 timing（没给 utilization）时允许：utilization 为空不是错误
    if err_u is not None and (utilization_path or utilization_text):
        return err_u
    res_tim, err_t = _read_text_arg(
        timing_text, timing_path, "Vivado timing report",
        tool="parse_vivado_qor")
    if err_t is not None and (timing_path or timing_text):
        return err_t
    res = parse_vivado_qor(
        utilization_text=res_util or "",
        timing_text=res_tim or "",
        min_fmax_ghz=min_fmax_ghz,
        require_timing_clean=require_timing_clean,
    )
    return {
        "ok": bool(res.get("ok")),
        "tool": "parse_vivado_qor",
        "data": res.get("data") or {},
        "diagnostics": res.get("diagnostics") or [],
        "error": res.get("error"),
    }


def tool_parse_yosys_stat(
    stat_text: str = "",
    stat_path: str = "",
    nextpnr_text: str = "",
    nextpnr_path: str = "",
) -> Dict[str, Any]:
    """解析 Yosys stat 报告（+ 可选 nextpnr utilization）为 FPGA 综合侧指标。

    P2「FPGA 综合侧门禁」开源侧落地项：把开源综合器 Yosys 的统计输出解析成
    cells/wires/area 计数，nextpnr 报告解析成 Device utilisation（used/available），
    与 parse_vivado_qor（Vivado）并列。至少给一份（都空则 fail-closed 拒绝）。
    """
    res_stat, err_s = _read_text_arg(
        stat_text, stat_path, "Yosys stat report", tool="parse_yosys_stat")
    if err_s is not None and (stat_path or stat_text):
        return err_s
    res_nxt, err_n = _read_text_arg(
        nextpnr_text, nextpnr_path, "nextpnr report", tool="parse_yosys_stat")
    if err_n is not None and (nextpnr_path or nextpnr_text):
        return err_n
    res = parse_yosys_stat(stat_text=res_stat or "", nextpnr_text=res_nxt or "")
    return {
        "ok": bool(res.get("ok")),
        "tool": "parse_yosys_stat",
        "data": res.get("data") or {},
        "diagnostics": res.get("diagnostics") or [],
        "error": res.get("error"),
    }


def tool_parse_yosys_lint(
    log_text: str = "",
    log_path: str = "",
) -> Dict[str, Any]:
    """解析 Yosys 综合日志，拦截推断出的 Latch 与组合环（P2 综合侧 Lint 门禁）。

    fail-closed：发现推断 latch（E070）或组合环（E071）即 ok=False，绝不隐式通过。
    至少给一份日志（log_text / log_path），都空则 fail-closed 拒绝。
    """
    res_log, err = _read_text_arg(log_text, log_path, "Yosys synthesis log",
                                  tool="parse_yosys_lint")
    if err is not None:
        return err
    res = parse_yosys_lint(res_log or "")
    return {
        "ok": bool(res.get("ok")),
        "tool": "parse_yosys_lint",
        "data": res.get("data") or {},
        "diagnostics": res.get("diagnostics") or [],
        "error": res.get("error"),
    }


def tool_run_yosys_lint(
    rtl_file: str,
    timeout: int = 120,
    top: str = "",
) -> Dict[str, Any]:
    """对 RTL 跑 Yosys 综合（含 latch/组合环检测）并过 lint 门禁。

    P2「可综合性与 Lint 门禁」的**可执行**侧：不止解析日志，直接对 RTL 跑
    ``yosys -p 'read_verilog -sv ...; hierarchy -check; proc; opt; stat; check'``，
    再用 parse_yosys_lint 判定。推断出 Latch（E070）或组合环（E071）即 fail-closed。

    ``top`` 可选 —— 给了就 ``hierarchy -top``；不给则由 Yosys 自动推断顶层。
    需要本机装 Yosys（``shutil.which('yosys')``），缺失给 E020 指明。
    """
    import shutil as _sh
    if _sh.which("yosys") is None:
        return err_result(
            "run_yosys_lint",
            "Yosys is not installed (or not on PATH); it is required to run the "
            "synthesis lint gate.",
            diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.yosys",
                          "message": "yosys not found on PATH"}],
        )
    p = Path(rtl_file)
    if not p.is_file():
        if not str(rtl_file or "").strip():
            return err_result(
                "run_yosys_lint",
                "rtl_file is empty: provide the path to the RTL (.v/.sv) file.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": "rtl_file", "message": "rtl_file is empty."}],
            )
        return err_result(
            "run_yosys_lint",
            f"RTL file not found: {rtl_file}",
            diagnostics=[{"severity": "ERROR", "code": "E010", "path": rtl_file,
                          "message": "The RTL path does not exist or is not a file."}],
        )

    import subprocess
    safe_top = _safe_yosys_top(top)
    if safe_top is None:
        return err_result(
            "run_yosys_lint",
            f"Invalid 'top' module name {top!r}: it is injected into a Yosys "
            "`-p` script, so only a strict SV identifier is allowed "
            "(letters/digits/_/$, not starting with a digit). ';' and other "
            "script metacharacters would let it run additional Yosys commands.",
            diagnostics=[{"severity": "ERROR", "code": "E026",
                          "path": "yosys.top",
                          "message": "top is not a strict SV identifier"}],
        )
    top_cmd = f"hierarchy -check -top {safe_top};" if safe_top else "hierarchy -check;"
    script = (f"read_verilog -sv {shlex_quote(str(p))}; "
              f"{top_cmd} proc; opt; stat; check")
    try:
        proc = subprocess.run(
            ["yosys", "-p", script],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        return err_result(
            "run_yosys_lint",
            f"Yosys synthesis lint timed out after {timeout}s.",
            diagnostics=[{"severity": "ERROR", "code": "E052",
                          "path": "yosys.lint", "message": "yosys run timed out"}],
        )
    log = (proc.stdout or "") + "\n" + (proc.stderr or "")
    res = parse_yosys_lint(log)
    data = res.get("data") or {}
    data["yosys_returncode"] = proc.returncode
    # 合成前端报错（语法错等）也要 fail-closed —— 那是「没综合成」，不能算通过。
    if proc.returncode != 0 and res.get("ok"):
        return err_result(
            "run_yosys_lint",
            f"Yosys exited {proc.returncode} (synthesis front-end error); see log.",
            diagnostics=list(res.get("diagnostics") or []) + [{
                "severity": "ERROR", "code": "E072", "path": "yosys.lint",
                "message": f"Yosys exited non-zero ({proc.returncode}).",
            }],
            data=data,
        )
    out = dict(res)
    out["data"] = data
    return out


@_requires_tool("yosys")
def _parse_rtlil_dff_domains(rtlil_text: str) -> Dict[str, str]:
    """从 Yosys write_rtlil 输出提取每个寄存器 -> 驱动它的时钟。

    每个 ``$dff`` cell 的形状：

        cell $dff $procdff$N
          parameter \\CLK_POLARITY 1'1
          connect \\CLK \\clkB
          connect \\D \\q1
          connect \\Q \\q2
        end

    返回 {Q 信号名: CLK 信号名}，用于判断跨时钟域采样。
    """
    domain: Dict[str, str] = {}
    cur: Optional[Dict[str, str]] = None
    for line in rtlil_text.splitlines():
        s = line.strip()
        if _DFF_CELL_RE.match(s):
            cur = {}
            continue
        if cur is None:
            continue
        mc = re.match(r"connect\s+\\CLK\s+\\(\S+)", s)
        if mc:
            cur["clk"] = mc.group(1)
        mq = re.match(r"connect\s+\\Q\s+\\(\S+)", s)
        if mq:
            cur["q"] = mq.group(1)
        if s == "end":
            if "q" in cur and "clk" in cur:
                domain[cur["q"]] = cur["clk"]
            cur = None
    return domain


@_requires_tool("yosys")
def _parse_rtlil_derived_clocks(rtlil_text: str) -> Dict[str, set]:
    """从 RTLIL 提取「派生时钟」-> 其源时钟集合。

    动机：门控时钟 `assign gclk = clk & enable` 在 RTLIL 里是一个 `$and` cell，
    `gclk` 是它的输出、`clk` 是一个输入。这种 gclk 与 clk **同源**（只是被
    门控），不是独立的时钟域。若不识别，detect_cdc 会把所有带时钟门控的设计
    全报成 CDC 高危假阳性。

    做法：收集所有 `cell $and/$or/$mux/$not` 等信号的 A/B/Y 连接，建立
    「输出 -> {输入...}」的图，然后从每个可能的时钟名出发做深度受限的
    上溯，找到它所派生自的真实时钟根。

    返回 {派生信号名: {源时钟名,...}}；只收录能追到至少一个源时钟的项。
    """
    # cell 类型 -> (output port, [input ports])
    comb: Dict[str, Tuple[str, Tuple[str, ...]]] = {
        "$and": ("Y", ("A", "B")), "$or": ("Y", ("A", "B")),
        "$xor": ("Y", ("A", "B")), "$not": ("Y", ("A",)),
        "$mux": ("Y", ("A", "B", "S")), "$logic_and": ("Y", ("A", "B")),
        "$logic_or": ("Y", ("A", "B")), "$reduce_and": ("Y", ("A",)),
        "$reduce_or": ("Y", ("A",)),
    }
    # wire -> set of driver wires (for comb cells)
    drv: Dict[str, set] = {}
    cur: Optional[Dict[str, Any]] = None
    cur_kind = ""
    for line in (rtlil_text or "").splitlines():
        st = line.strip()
        mcell = re.match(r"cell\s+(\$[A-Za-z_0-9]+)\s+\S+", st)
        if mcell:
            cur_kind = mcell.group(1)
            cur = {} if cur_kind in comb else None
            continue
        if cur is None:
            continue
        mc = re.match(r"connect\s+\\(\S+)\s+\\(\S+)", st)
        if mc:
            cur[mc.group(1)] = mc.group(2)
        if st == "end":
            if cur_kind in comb:
                out_port, in_ports = comb[cur_kind]
                y = cur.get(out_port)
                if y:
                    ins = {cur[p] for p in in_ports if p in cur}
                    if ins:
                        drv.setdefault(y, set()).update(ins)
            cur = None
    return drv


def _rtlil_bare(sig: str) -> str:
    """RTLIL 信号名去前导反斜杠：`\\src_q` -> `src_q`。

    各解析器（dff 域、组合驱动、FF 的 D/Q/CLK）必须用同一套命名，否则
    q_domain / comb 之间互相查不到，跨域会被静默漏掉。自动生成的线名
    （`$0\\s1[0:0]`）不以反斜杠开头，保持原样。
    """
    return sig[1:] if sig.startswith("\\") else sig


def _parse_rtlil_comb_drivers(rtlil_text: str) -> Dict[str, Tuple[str, List[str]]]:
    r"""解析组合逻辑单元的「输出信号 -> (单元类型, 输入信号列表)」。

    为什么 CDC 分析需要它：`detect_cdc` 原实现只在 ``\D`` 信号**恰好等于**某个
    寄存器的 ``\Q`` 时才认为存在跨域（``domain.get(d_signal)``）。可真实 RTL 里
    跨域信号极少裸接 —— 中间常有一层组合逻辑：

        wire muxed = sel ? src_q : 1'b0;      // $mux
        s1 <= src_q & en;                      // $and
        s1 <= src_q | x;                       // $or

    此时 ``\D`` 接的是 ``\muxed``/自动生成的有线名，``domain.get()`` 返回空，
    整条跨域**凭空消失**。实测这三种写法全部得到 ``crossing_count=0``：
    工具宣称「没有 CDC 风险」，而实际上这是 CDC 最危险的形态之一
    （组合毛刺直接被另一时钟域采样）。假阴性比假阳性危险得多，必须回溯。
    """
    drivers: Dict[str, Tuple[str, List[str]]] = {}
    cur_type: Optional[str] = None
    cur_outputs: List[str] = []
    cur_inputs: List[str] = []
    for line in rtlil_text.splitlines():
        s = line.strip()
        mcell = re.match(r"cell\s+(\$[A-Za-z0-9_$]+)\s", s)
        if mcell:
            cur_type = mcell.group(1)
            cur_outputs, cur_inputs = [], []
            continue
        if cur_type is None:
            continue
        if s == "end":
            for out in cur_outputs:
                drivers[_rtlil_bare(out)] = (cur_type, [_rtlil_bare(i) for i in cur_inputs])
            cur_type = None
            cur_outputs, cur_inputs = [], []
            continue
        mc = re.match(r"connect\s+\\([A-Za-z_][A-Za-z0-9_$]*)\s+(\S+)", s)
        if not mc:
            continue
        port, sig = mc.group(1), mc.group(2)
        if port == "Y":
            cur_outputs.append(sig)
        elif port in ("A", "B", "S"):
            cur_inputs.append(sig)
    return drivers


def _resolve_cross_domain_source(
    d_signal: str,
    comb: Dict[str, Tuple[str, List[str]]],
    q_domain: Dict[str, str],
    dest_clk: str,
    _seen: Optional[set] = None,
    _depth: int = 0,
) -> Optional[str]:
    """回溯 ``d_signal`` 的驱动源，返回**另一时钟域**的寄存器 Q；否则 None。

    只穿透纯组合单元（mux/and/or/...）。遇到寄存器 Q 即停止 —— 那是真正的域
    边界。深度上限 8，避免畸形网表导致无限循环。
    """
    if _depth > 8 or not d_signal:
        return None
    if _seen is None:
        _seen = set()
    if d_signal in _seen:
        return None
    _seen.add(d_signal)
    if d_signal in q_domain:
        return d_signal if q_domain[d_signal] != dest_clk else None
    drv = comb.get(d_signal)
    if not drv:
        return None
    for inp in drv[1]:
        found = _resolve_cross_domain_source(
            inp, comb, q_domain, dest_clk, _seen, _depth + 1)
        if found is not None:
            return found
    return None


@_requires_tool("yosys")
def tool_detect_cdc(rtl_file: str, top: str = "") -> Dict[str, Any]:
    """检测跨时钟域（CDC）采样隐患：一个时钟域的寄存器被另一个域的寄存器采样。

    P2「基础 CDC 隐患」：用 Yosys ``write_rtlil`` 提取每个寄存器的驱动时钟，
    找出「D 来自时钟域 X、但本寄存器在时钟域 Y (X != Y)」的交叉 —— 这类采样
    没有同步器就可能产生亚稳态。

    需要本机 Yosys（缺则 E020）。``top`` 可选，给了走 ``hierarchy -top``。
    无多时钟域时返回 ok=True + 空 crossings（那是「无 CDC 交叉」，不是缺失数据）。
    """
    import shutil as _sh
    if _sh.which("yosys") is None:
        return err_result(
            "detect_cdc",
            "Yosys is not installed (or not on PATH); it is required for CDC analysis.",
            diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.yosys",
                          "message": "yosys not found on PATH"}],
        )
    p = Path(rtl_file)
    if not p.is_file():
        if not str(rtl_file or "").strip():
            return err_result(
                "detect_cdc",
                "rtl_file is empty: provide the path to the RTL (.v/.sv) file.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": "rtl_file", "message": "rtl_file is empty."}],
            )
        return err_result(
            "detect_cdc",
            f"RTL file not found: {rtl_file}",
            diagnostics=[{"severity": "ERROR", "code": "E010", "path": rtl_file,
                          "message": "The RTL path does not exist or is not a file."}],
        )

    import subprocess
    top_cmd = f"hierarchy -check -top {shlex_quote(top)};" if top else "hierarchy -check;"
    script = f"read_verilog -sv {shlex_quote(str(p))}; {top_cmd} proc; opt; write_rtlil"
    try:
        proc = subprocess.run(["yosys", "-p", script], capture_output=True, text=True,
                              timeout=120, check=False)
    except subprocess.TimeoutExpired:
        return err_result("detect_cdc",
                          "Yosys CDC analysis timed out after 120s.",
                          diagnostics=[{"severity": "ERROR", "code": "E052",
                                        "path": "cdc", "message": "yosys run timed out"}])
    if proc.returncode != 0 and "Number of cells" not in (proc.stdout or ""):
        return err_result("detect_cdc",
                          f"Yosys exited {proc.returncode} (front-end error).",
                          diagnostics=[{"severity": "ERROR", "code": "E072",
                                        "path": "cdc",
                                        "message": f"Yosys exited non-zero ({proc.returncode})."}])
    rtlil = (proc.stdout or "")
    domain = _parse_rtlil_dff_domains(rtlil)
    # 组合单元驱动关系：D 信号不是寄存器 Q 时用它回溯真正的跨域来源
    # （见 _parse_rtlil_comb_drivers 的 docstring —— 原实现只认裸接，
    #  组合逻辑一插入整条跨域就消失，实测 crossing_count=0 的假阴性）。
    comb = _parse_rtlil_comb_drivers(rtlil)

    # 收集**所有** FF 的 (Q -> D, CLK) 关系，用于后续的同步器链路深度分析。
    # 只看单个 crossing 无法区分「危险的单级跨域采样」与「安全的两级同步器
    # 第一级」—— 两者同样表现为「D 来自另一时钟域」。CDC 工具的核心价值恰恰
    # 在于区分这两者，否则告警会被安全设计稀释到没有意义。
    ffs: List[Dict[str, str]] = []
    cur: Optional[Dict[str, str]] = None
    for line in rtlil.splitlines():
        s = line.strip()
        if _DFF_CELL_RE.match(s):
            cur = {}
            continue
        if cur is None:
            continue
        # 信号名统一去前导反斜杠（RTLIL 的 `\name` -> `name`），与
        # _parse_rtlil_comb_drivers / _parse_rtlil_dff_domains 的 key 对齐。
        # 且必须用 (\S+) 而不是 \\(\S+)：自动生成的线名可能形如 `$0\s1[0:0]`，
        # 其中的 `\s` 在正则里是空白类，`\\(\S+)` 会匹配失败 -> D 记录为空
        # -> 整条跨域消失（实测 comb_on_crossing 因此 crossing_count=0）。
        md = re.match(r"connect\s+\\D\s+(\S+)", s)
        if md:
            src = _rtlil_bare(md.group(1))
            cur["d"] = src
            cur["d_domain"] = domain.get(src) or ""
        mq = re.match(r"connect\s+\\Q\s+(\S+)", s)
        if mq:
            cur["q"] = _rtlil_bare(mq.group(1))
        mc = re.match(r"connect\s+\\CLK\s+(\S+)", s)
        if mc:
            cur["clk"] = _rtlil_bare(mc.group(1))
        if s == "end":
            if cur.get("q"):
                ffs.append(cur)
            cur = None

    # Q -> 该寄存器所在的时钟域（用于沿 D 链回溯）
    q_domain = {f["q"]: f.get("clk", "") for f in ffs if f.get("q")}
    # Q -> 以它为 D 的下游 FF 列表（同步器链的方向）
    consumers: Dict[str, List[Dict[str, str]]] = {}
    for f in ffs:
        d = f.get("d")
        if d:
            consumers.setdefault(d, []).append(f)

    def _sync_chain_depth(dff: str, dest_clk: str, max_depth: int = 4) -> int:
        """从该第一级采样寄存器出发，沿**同一时钟域**的下游 FF 数链深度。

        两级同步器的形态：q1(clkA) -> meta(clkB) -> q2(clkB)，其中 meta 是被
        打拍的第一级，q2 是第二级。从 meta 往下数，同域（clkB）的下游寄存器
        有多少级，就代表同步链有多深。

        返回 1 表示「只有第一级」（无同步）；
        返回 >=2 表示「第一级 + 至少一级同域打拍」= 经典两级同步器（安全）。
        """
        depth = 1
        frontier = [dff]
        for _ in range(max_depth):
            nxt: List[str] = []
            for reg in frontier:
                for c in consumers.get(reg, []):
                    if c.get("clk") == dest_clk and c.get("q") not in (
                            dff, *frontier):
                        nxt.append(c["q"])
            if not nxt:
                break
            depth += 1
            frontier = nxt
        return depth

    crossings: List[Dict[str, Any]] = []
    for f in ffs:
        d, d_domain, clk = f.get("d"), f.get("d_domain"), f.get("clk")
        if not clk:
            continue
        if not d_domain:
            # 组合逻辑穿透：D 不是任何寄存器的 Q（中间隔了 mux/and/or/...），
            # 原实现在此直接 continue -> 跨域完全消失。回溯到真正的跨域源。
            src_q = _resolve_cross_domain_source(d or "", comb, q_domain, clk)
            if src_q is None:
                continue
            d, d_domain = src_q, q_domain.get(src_q, "")
            if not (d_domain and d_domain != clk):
                continue
        elif d_domain == clk:
            continue
        depth = _sync_chain_depth(f.get("q", ""), clk)
        # depth >= 2 => 存在同域打拍级，形态上像 2 级同步器。**但**若跨域信号是经
        # 组合逻辑中转后才进同步器第一级（本 FF 的 D 不是源寄存器 Q，而是 mux/and/
        # or 的输出），组合毛刺会被直接采进第一级 —— 这类「组合逻辑在同步器之前」
        # 依然是高危 CDC 缺陷，不能因 depth>=2 就降级为 LOW。
        # 用「D 是否本 FF 原生的 d（== d_domain 非空分支）」区分：走组合回溯得到的
        # crossing 记 comb_passthrough=True。
        comb_passthrough = (f.get("d_domain") or "") == ""
        synchronized = depth >= 2 and not comb_passthrough
        crossings.append({
            "dff": f.get("q", ""),
            "dest_clk": clk,
            "source_reg": d,
            "source_clk": d_domain,
            "sync_chain_depth": depth,
            "synchronized": synchronized,
            "risk": "LOW" if synchronized else "HIGH",
        })
        if comb_passthrough and depth >= 2:
            # 明确告知「为什么 depth>=2 仍判 HIGH」，否则调用方会以为这是误报。
            crossings[-1]["note"] = (
                "combinational logic precedes the first synchronizer stage "
                "(glitch hazard): the crossing reaches the first flop through a "
                "mux/and/or output, so the 2-stage chain depth does NOT make it safe.")

    clocks = sorted(set(domain.values()))

    # 门控/派生时钟识别：`assign gclk = clk & enable` 这类信号在 RTLIL 里是
    # 组合门输出，与源时钟**同源**，不是独立时钟域。若不识别，所有带时钟门控
    # 的设计都会被报成 CDC 高危假阳性（实测确认）。
    # 做法：从派生信号上溯它的源，若两个「时钟」有共同的源时钟根，则视为同源。
    derived = _parse_rtlil_derived_clocks(rtlil)

    def _clock_roots(sig: str, depth: int = 6) -> set:
        """上溯一个「时钟」信号实际派生自哪些根时钟。

        门控信号（`gclk = clk & enable` 里的 enable）**不是**时钟源，必须排除，
        否则 gclk 的「根源集合」会是 {clk, enable}，与 clk 的 {clk} 不相等，
        同源判定失效（实测踩到）。判据：一个信号若同时驱动了派生时钟、且它
        本身**不是**任何 FF 的 CLK，就当它是门控/数据输入而非时钟根。
        """
        clock_drivers = set(domain.values())
        seen: set = set()
        frontier = [sig]
        roots: set = set()
        for _ in range(depth):
            nxt: List[str] = []
            for x in frontier:
                if x in seen:
                    continue
                seen.add(x)
                deps = derived.get(x)
                if deps:
                    nxt.extend(deps)
                else:
                    roots.add(x)
            if not nxt:
                break
            frontier = nxt
        if not roots:
            return {sig}
        # 只保留真正的时钟根：优先取「本身驱动过 FF CLK」的那些；若一个都
        # 没有（纯组合设计），退回原集合。
        clock_roots = {r for r in roots if r in clock_drivers}
        return clock_roots or roots

    def _primary_clock(sig: str) -> Optional[str]:
        """取派生时钟的**主时钟源**：根源里优先选驱动过 FF CLK 的那个。

        门控时钟 gclk 的根源是 {clk, enable}，其中只有 clk 驱动过 CLK，
        所以主时钟是 clk —— 与 clk 自身的主时钟相同 -> 判定同源。
        """
        rs = _clock_roots(sig)
        drivers = rs & set(domain.values())
        if len(drivers) == 1:
            return next(iter(drivers))
        if sig in domain.values():
            return sig
        return None

    # 同源派生时钟（如 clk 与 clk&enable 的 gclk）之间的「跨域」不是真 CDC
    filtered: List[Dict[str, Any]] = []
    same_source: List[Dict[str, Any]] = []
    for c in crossings:
        p_src = _primary_clock(c["source_clk"])
        p_dst = _primary_clock(c["dest_clk"])
        if p_src is not None and p_src == p_dst:
            # 完全同根：门控/分频派生，不是独立时钟域
            c = dict(c)
            c["derived_from_same_clock"] = True
            c["risk"] = "INFO"
            c["synchronized"] = True
            same_source.append(c)
        else:
            filtered.append(c)
    crossings = filtered

    # 只有未同步的跨域才是真正需要人工确认的风险点。
    unsynced = [c for c in crossings if not c["synchronized"]]
    data: Dict[str, Any] = {
        "clock_domains": clocks,
        "multi_clock": len(clocks) > 1,
        "crossings": crossings,
        "crossing_count": len(crossings),
        "unsynchronized_count": len(unsynced),
        "unsynchronized": unsynced,
        "same_source_clock_crossings": same_source,
        "note": ("CDC 检测为**启发式**：标记「D 来自另一时钟域寄存器」的采样。"
                 "本工具会沿同一时钟域的下游寄存器回溯**同步链深度**："
                 "depth>=2 视为两级同步器形态（synchronized=True, risk=LOW），"
                 "depth==1 表示单级跨域采样（risk=HIGH，需人工确认是否要加同步器）。"
                 "仍不代表必然亚稳态 —— 可能该路径本身无害。"),
    }
    # fail-closed：存在**未同步**跨域时给出 E092，让调用方无法只看到 ok=True
    # 就当作「没有 CDC 风险」。已同步的跨域不告警（那是正确设计）。
    if unsynced:
        data["diagnostics_hint"] = (
            f"{len(unsynced)} unsynchronized crossing(s) need manual review.")
        return ok_result("detect_cdc", data, diagnostics=[{
            "severity": "WARNING", "code": "E092", "path": "cdc.crossings",
            "message": (f"{len(unsynced)} crossing(s) sample another clock domain "
                        f"with a single register stage (sync_chain_depth=1): "
                        + ", ".join(f"{c['source_reg']}({c['source_clk']})->"
                                    f"{c['dff']}({c['dest_clk']})" for c in unsynced[:3])
                        + ". No synchronizer chain detected; confirm this is safe."),
        }])
    return ok_result("detect_cdc", data)


def tool_aggregate_seed_medians(runs: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Aggregate multi-seed QoR runs into medians (seeds must be >= 3 to be meaningful)."""
    if runs is None:
        return err_result("aggregate_seed_medians", "'runs' is required (list of run objects).")
    if not isinstance(runs, list):
        return err_result("aggregate_seed_medians", f"'runs' must be a list, got {type(runs).__name__}.")
    # 空列表 fail-closed：聚合 0 个种子得到 n_runs=0 + 全 None，却返回 ok=True，
    # 调用方会把「没有任何运行数据」当成「聚合成功、结论就是 null」。
    # 种子中位数这个工具的语义就是「对多个 run 求中位数」，0 个 run 不构成结论。
    if not runs:
        return err_result(
            "aggregate_seed_medians",
            "'runs' is empty: nothing to aggregate. A multi-seed median over zero "
            "runs is not a result - pass at least one run's inner data dict.",
            diagnostics=[{"severity": "ERROR", "code": "E082",
                          "path": "aggregate.runs",
                          "message": "runs list is empty; no median can be computed."}],
        )
    for i, r in enumerate(runs):
        if not isinstance(r, dict):
            return err_result(
                "aggregate_seed_medians",
                f"runs[{i}] must be an object, got {type(r).__name__}.",
            )
    try:
        res = aggregate_seed_medians(runs)
    except ValueError as exc:
        # 「误传整条 ToolResult 信封」是调用方最常见的参数层级错误。底层用
        # ValueError 明确指出该怎么传；这里必须把它转成结构化错误，否则会
        # 冒泡成 MCP 传输层异常（客户端只看到 server 崩了）。
        return err_result("aggregate_seed_medians", str(exc))
    # 注意：aggregate_seed_medians 返回的是**裸 dict**（没有 ok/tool 信封），
    # 与 parse_uvm_log / parse_dc_pt_qor 不同。旧包装直接把 res 当信封解，
    # 于是 ok 恒为 False、data 恒为空 —— 一次成功的聚合看起来像失败。
    return ok_result("aggregate_seed_medians", res)


def tool_generate_remote_run_script(
    host: str,
    tag: str,
    local_script_name: str,
    remote_work_dir: str = "~/work",
    use_dev_shm: bool = True,
) -> Dict[str, Any]:
    """Generate a csh-safe remote SSH/SCP launcher script (returns the script text)."""
    try:
        script = generate_remote_run_script(
            host=host,
            tag=tag,
            local_script_name=local_script_name,
            remote_work_dir=remote_work_dir,
            use_dev_shm=use_dev_shm,
        )
    except ValueError as exc:
        # 非法输入是**用户错误**，要给结构化错误而不是让 ValueError 冒泡成
        # MCP 传输层错误（客户端会当成 server 崩了）。
        return err_result(
            "generate_remote_run_script",
            str(exc),
            diagnostics=[{
                "severity": "ERROR",
                "code": "E024",
                "path": "remote_run_script",
                "message": "Invalid launcher parameter; refused to generate a script that could inject or delete data.",
            }],
        )
    return ok_result("generate_remote_run_script", {
        "script": script,
        "sha256_prefix": hashlib.sha256(script.encode("utf-8")).hexdigest()[:16],
        "bytes": len(script.encode("utf-8")),
        "host": host,
        "tag": tag,
        "remote_work_dir": remote_work_dir,
        "use_dev_shm": bool(use_dev_shm),
    })


@_requires_tool("yosys")
def parse_formal_result(log_text: str) -> Dict[str, Any]:
    """解析 Yosys ``sat -prove-asserts`` 的输出，判定断言是否被证明。

    **为什么必须解析文本而不是看 returncode**：实测 Yosys 0.33 在断言被证伪时
    依然 ``returncode == 0``（打印 ``SAT proof finished - model found: FAIL!``
    后正常退出）。任何以退出码为准的门禁都会把「断言被推翻」静默判成通过 ——
    这正是本项目要拦的 anti-false-pass 场景。

    判定口径：
      * 日志出现 ``no model found: SUCCESS`` -> 该 assert 被证明；
      * 日志出现 ``model found: FAIL``      -> 找到反例，断言被推翻（E080）；
      * 两者都没有                        -> 无法判定，fail-closed（E081）。
    """
    text = log_text or ""
    data: Dict[str, Any] = {
        "proved": [],
        "falsified": [],
        "undetermined": False,
        "asserts_total": 0,
    }
    diags: List[Dict[str, Any]] = []

    # `-seq <depth>` 会把每个 assert 复制成 depth 份（每步一份），所以直接数
    # "Import proof for assert" 行会得到 depth × 真实条数。实测 2 条 assert 在
    # depth=4 下出现 8 行。用**去重后的 assert 名**还原源码里的真实条数
    # （`$formal$file:line$N_CHECK` 在每一步都相同），否则用户会看到
    # "asserts_total: 20" 而以为自己的 RTL 里有 20 条断言。
    _imported = re.findall(r"Import proof for assert: (.+?)(?:\s+when\b|$)", text)
    _unique = []
    for _name in _imported:
        _n = _name.strip()
        if _n and _n not in _unique:
            _unique.append(_n)
    data["asserts_total"] = len(_unique)
    data["assert_proof_instances"] = len(_imported)

    proved = re.findall(r"no model found: SUCCESS", text)
    falsified = re.findall(r"model found: FAIL", text)

    if falsified:
        data["falsified"] = [f"SAT counterexample #{i+1}"
                             for i in range(len(falsified))]
        diags.append({
            "severity": "ERROR", "code": "E080", "path": "formal.assert",
            "message": (f"{len(falsified)} assertion(s) could not be proven - "
                        "a counterexample model was found. Yosys still exits 0 "
                        "here, so this MUST be reported from the log, not the "
                        "return code."),
        })
        return err_result("run_formal", "Formal proof failed: assertion(s) falsified.",
                          diagnostics=diags, data=data)

    if proved:
        # 关键：Yosys 在**电路里根本没有 assert** 时也会打印
        # `no model found: SUCCESS!`（无可证伪之物 = 空洞真）。
        # 若不校验 asserts_total，一个没有任何断言的 RTL 会「通过形式验证」——
        # 这正是「验证了 0 条性质」被当成「设计正确」的反例，必须拦掉。
        if data["asserts_total"] == 0:
            data["undetermined"] = True
            data["vacuous_success"] = True
            diags.append({
                "severity": "ERROR", "code": "E081", "path": "formal.assert",
                "message": ("Yosys reported SUCCESS but the design contains no "
                            "assert statements - this is a vacuous proof "
                            "(nothing was verified). Add SVA asserts; verifying "
                            "zero properties is not a pass."),
            })
            return err_result(
                "run_formal",
                "Vacuous formal success: no assert statement was found in the RTL.",
                diagnostics=diags, data=data)
        data["proved"] = [f"assert #{i+1}" for i in range(len(proved))]
        return ok_result("run_formal", data, diagnostics=diags)

    # 既没有 SUCCESS 也没有 FAIL：没跑到断言 / Yosys 前端就挂了 -> fail-closed
    data["undetermined"] = True
    diags.append({
        "severity": "ERROR", "code": "E081", "path": "formal.assert",
        "message": ("Could not determine the proof outcome (no SUCCESS/FAIL "
                    "marker in the Yosys log). Treat as failure - a formal "
                    "gate must never pass by absence of evidence."),
    })
    return err_result("run_formal", "Formal proof outcome undetermined.",
                      diagnostics=diags, data=data)


def tool_run_formal(
    rtl_file: str,
    top: str = "",
    timeout: int = 180,
    depth: int = 20,
) -> Dict[str, Any]:
    """对含 SVA ``assert`` 的 RTL 跑 Yosys **有界**形式验证（bounded model check）。

    P1「形式化验证」的落地：**不依赖 SymbiYosys/sby**（本机未安装），直接用
    Yosys 内建的 ``sat`` pass。流程：

        read_verilog -formal -sv <file>
        prep -top <top>     # 处理完 always/process
        async2sync          # 异步复位等转为同步
        sat -seq <depth> -set-init-zero -prove-asserts

    这里有两个曾经踩过的坑，都会让时序断言**静默失效**：

    1) 缺 ``-seq``：``sat -prove-asserts`` 默认只检查**单个时间步**。纯组合
       断言能用，但任何依赖寄存器的性质（计数器不溢出、握手互斥等）都会因为
       ``ERROR: Failed to import cell $dff/$sdff to SAT database`` 而无法判定 ——
       工具对时序设计事实上完全无效，却只报「undetermined」，看不出是能力缺失。
       实测：一个自增计数器，``cnt <= 3``（假）与 ``cnt <= 15``（真）都返回 E081。

    2) 缺 ``-set-init-zero``：``sat -seq`` 默认把寄存器初值当作**任意值**，等价于
       从不可达状态开始检查。实测一个真不变量「计数器 0→1→2→3→0 循环，永不超过 3」
       在 ``-seq 10`` 下报 FAIL（假失败），因为模型可以把 cnt 初始化为 12 之类
       的不可达值。加 ``-set-init-zero`` 后正确返回 SUCCESS。

    **这是有界验证，不是完备证明**：结论只在最初 ``depth`` 个周期内成立。实测
    8 位自增计数器上的 ``assert cnt != 200``（要到第 201 周期才翻转）在
    ``depth=10`` 和 ``depth=50`` 下都报 SUCCESS —— 那是**漏报**，靠加深 ``depth``
    到 210 才抓到。所以结果里显式带 ``bounded: True`` 与 ``depth``，并在通过时
    给出 W064 提示用户这不是全时序证明。

    关键：Yosys 在断言被证伪时**退出码仍为 0**，所以这里用 parse_formal_result
    解析日志判定，绝不看 returncode（否则等于把 E080 静默放过）。

    不含任何 ``assert`` 的 RTL 会得到 E081（无法判定），这是刻意 fail-closed：
    「没有断言可证」不等于「设计正确」。
    """
    import shutil as _sh
    from pathlib import Path as _P

    if _sh.which("yosys") is None:
        return err_result(
            "run_formal",
            "Yosys is not installed (or not on PATH); it is required for the "
            "built-in formal (sat) backend.",
            diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.yosys",
                          "message": "yosys not found on PATH"}],
        )
    p = _P(rtl_file)
    if not p.is_file():
        if not str(rtl_file or "").strip():
            return err_result(
                "run_formal",
                "rtl_file is empty: provide the path to the RTL (.v/.sv) file.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": "rtl_file", "message": "rtl_file is empty."}],
            )
        return err_result(
            "run_formal",
            f"RTL file not found: {rtl_file}",
            diagnostics=[{"severity": "ERROR", "code": "E010", "path": rtl_file,
                          "message": "The RTL path does not exist or is not a file."}],
        )

    # depth 必须先做边界校验，否则会走进两条**错误的**静默路径：
    #   depth == 0  -> `sat -seq 0` 退化成组合模式，时序设计导入 $sdff 失败；
    #   depth < 0   -> Yosys 直接跳过 SAT pass，却仍打印
    #                  "no model found: SUCCESS!" —— 于是 E081 把它当「RTL 里没有
    #                  assert」报出来，把一个非法的**参数**说成是用户 RTL 的问题。
    try:
        depth = int(depth)
    except (TypeError, ValueError):
        return err_result(
            "run_formal",
            f"depth must be a positive integer, got {depth!r}.",
            diagnostics=[{"severity": "ERROR", "code": "E010",
                          "path": "formal.depth",
                          "message": f"depth is not an integer ({depth!r})."}],
        )
    if depth < 1:
        return err_result(
            "run_formal",
            f"depth must be >= 1 (got {depth}): the bounded model check unrolls "
            "the design that many cycles. depth=0 degenerates to a single-step "
            "combinational check (sequential assertions then fail to import DFFs), "
            "and a negative depth makes Yosys skip the SAT pass entirely while "
            "still printing a vacuous SUCCESS marker.",
            diagnostics=[{"severity": "ERROR", "code": "E010", "path": "formal.depth",
                          "message": f"depth must be >= 1, got {depth}."}],
        )
    safe_top = _safe_yosys_top(top)
    if safe_top is None:
        return err_result(
            "run_formal",
            f"Invalid 'top' module name {top!r}: it is injected into a Yosys "
            "`-p` script, so only a strict SV identifier is allowed "
            "(letters/digits/_/$, not starting with a digit).",
            diagnostics=[{"severity": "ERROR", "code": "E026",
                          "path": "formal.top",
                          "message": "top is not a strict SV identifier"}],
        )
    # 层次化设计必须 flatten，否则 SAT 直接报错退出。实测一个 child+top 的两模块
    # 文件（断言在 child 里）：裸 `prep` 会选中**两个**模块，
    #   ERROR: Only one module must be selected for the SAT pass! (selected: child and top)
    # 日志里既无 SUCCESS 也无 FAIL，于是被归成 E081「无法判定」——而默认 top=""
    # （让 Yosys 自动推断）恰恰是最常见的调用方式，等于多模块文件默认无法验证。
    #
    # `prep` 不能省：它才是把 always/assert 展开成 $assert 单元的 pass。实测
    # 只用 `hierarchy -top fv; flatten; async2sync; sat ...`（漏掉 prep）会把一个
    # **恒真**的组合断言 `y == (a & b)` 判成 FAIL（假反例），因为断言进程还是
    # always 块形态，sat 看不到 $assert。加上 prep 后正确返回 SUCCESS。
    # （prep 与 flatten 的先后顺序本身在单模块下无影响，两者都验证过。）
    if safe_top:
        top_arg = f"hierarchy -top {safe_top}; prep; flatten;"
    else:
        top_arg = "hierarchy -auto-top; prep; flatten;"
    script = (f"read_verilog -formal -sv {shlex_quote(str(p))}; "
              f"{top_arg} async2sync; "
              f"sat -seq {depth} -set-init-zero -prove-asserts")

    import subprocess
    try:
        proc = subprocess.run(
            ["yosys", "-p", script],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        return err_result(
            "run_formal",
            f"Formal proof timed out after {timeout}s.",
            diagnostics=[{"severity": "ERROR", "code": "E052",
                          "path": "formal.assert", "message": "yosys sat timed out"}],
        )

    log = (proc.stdout or "") + "\n" + (proc.stderr or "")
    res = parse_formal_result(log)
    data = res.get("data") or {}
    data["yosys_returncode"] = proc.returncode
    data["rtl_file"] = str(p.resolve())
    if top:
        data["top"] = top
    # 明确标注「有界」：结论只在最初 depth 个周期内成立，不是全时序证明。
    # 不带这个字段就是在暗示用户「已完备证明」，而实测 assert cnt != 200 在
    # depth=10/50 下都报 SUCCESS（漏报），depth=210 才抓到。
    data["bounded"] = True
    data["depth"] = depth
    out = dict(res)
    out["data"] = data
    # 前端错误（语法/找不到 assert 模块）即便解析出 SUCCESS 也要 fail-closed
    if proc.returncode != 0 and res.get("ok"):
        return err_result(
            "run_formal",
            f"Yosys exited {proc.returncode} (front-end error); see log.",
            diagnostics=[{"severity": "ERROR", "code": "E072", "path": "formal.assert",
                          "message": f"Yosys exited non-zero ({proc.returncode})."}],
            data=data,
        )
    # 通过时补一条 W064：避免「跑通了形式验证」被读成「设计已被完整证明」。
    if out.get("ok"):
        diags = list(out.get("diagnostics") or [])
        diags.append({
            "severity": "WARNING", "code": "W064", "path": "formal.depth",
            "message": (f"Bounded model check passed for the first {depth} cycle(s) only; "
                        "this is NOT a complete temporal proof. A property whose FIRST "
                        f"violation happens after cycle {depth} is silently reported as "
                        "passing. Measured: with depth=20 an 8-bit free-running counter's "
                        "`assert cnt != 19` (first violated at cycle 20) already passes "
                        "undetected, while depth=160 costs well under a second on the "
                        "same design. Raise depth to at least one full rollover of every "
                        "counter in the design (e.g. 2**W cycles for a W-bit counter) if "
                        "such properties are in scope."),
        })
        out["diagnostics"] = diags
    return out

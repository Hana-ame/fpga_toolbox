"""各厂商 EDA 日志/QoR 解析器（UVM / DC-PT / Vivado / Yosys / nextpnr）。

从 2,360 行的 `eda_campaign.py` 拆出（P0-2）。纯文本解析：输入日志文本，
输出结构化指标，不依赖任何 EDA 二进制。门禁（阈值检查）也在这里 ——
解析只产数据，门禁才产生回归价值。
"""

from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..core.types import err_result, ok_result

# 带千分位逗号的数字模式（真实 VCS/DC 日志常写 `10,000`）。若只写 (\d+)，
# `delivered=10,000` 会被截成 10，导致**静默错判通过**。
_NUM = r"\d[\d,]*"


def yosys_frontend_error_hint(stderr: str) -> str:
    """从 Yosys 的 stderr 里提取**可操作**的前端错误说明。

    动机（实测缺陷）：三个工具（``detect_cdc`` / ``run_formal`` /
    ``run_yosys_lint``）在前端失败时都只回一句
    ``"Yosys exited 1 (front-end error)."`` —— 而 Yosys 的 stderr 里其实有
    精确的行号与原因：

        v15_func_struct.sv:3: ERROR: syntax error, unexpected '{'

    丢弃它等于让调用方自己去猜（重跑 yosys？看哪一行？）。实测
    ``struct packed`` 不被 Yosys 前端支持时，用户只能看到一句无信息量的
    "front-end error"，完全不知道是 RTL 写法问题还是文件损坏。

    返回可直接拼在 error 后面的一段文字（以空格开头）；无可用信息时返回 ""。

    设计取舍：
      * 只取**第一行**错误 —— 语法错误会连锁产生一串，第一行才是根因。
      * 路径只保留 basename：绝对路径回显既噪音大，也不利于日志聚合。
      * 只有确认为 ``syntax error`` 时才附「该写法可能不被支持」的提示 ——
        其它错误（如找不到模块）附这个提示反而是误导。
    """
    lines = [ln.strip() for ln in (stderr or "").splitlines()
             if "ERROR" in ln or "error:" in ln]
    if not lines:
        return ""
    first = lines[0]
    if ": " in first:
        head, rest = first.split(": ", 1)
        first = f"{head.rsplit('/', 1)[-1]}: {rest}"
    detail = f" Yosys said: {first}"
    if "syntax error" in first.lower():
        detail += (" This usually means the RTL uses a construct Yosys' Verilog "
                   "front-end does not support (e.g. `struct packed`, some "
                   "`interface` usages, `package` imports in older Yosys). "
                   "Try simplifying the module or use a different tool for "
                   "that file.")
    return detail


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
    # **多时钟域下不推导 fmax**：`1/(period+|WNS|)` 只在单时钟成立。多时钟时
    # period（取第一个时钟）与 WNS（取最差，可能来自另一个时钟）不是同一对象，
    # 算出来的数字既不代表 A 也不代表 B（实测差 20%+），而调用方可能拿它去过
    # `min_fmax_ghz` 门禁。宁可给 None 让它显式处理，也不给一个错的数。
    _n_clocks = _count_summary_clocks(timing_text or "")
    if _n_clocks > 1:
        period_for_fmax = None      # 标记：多时钟，不推导
    else:
        period_for_fmax = period
    if period_for_fmax is not None and period_for_fmax > 0:
        # WNS<0 说明时序违例，实际可达周期 = period + |WNS|
        eff_period = (period_for_fmax + abs(wns)
                      if (wns is not None and wns < 0) else period_for_fmax)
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

def _first_float_v(pat: "re.Pattern[str]", txt: str) -> Optional[float]:
    if not txt:
        return None
    m = pat.search(txt)
    return _to_float(m.group(1)) if m else None

def _first_int_v(pat: "re.Pattern[str]", txt: str) -> Optional[int]:
    if not txt:
        return None
    m = pat.search(txt)
    return _to_int(m.group(1)) if m else None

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

def _count_summary_clocks(txt: str) -> int:
    """数出 Clock Summary 段里有多少个时钟（用于判断 fmax 能否推导）。

    为什么需要：`fmax = 1 / (period + |WNS|)` 这个公式**只在单个时钟域**下成立。
    多时钟设计里 period 与 WNS 可能来自不同时钟 —— 实测：

        Clock Summary:  sys_clk 10.000ns, pcie_clk 8.000ns
        Timing:         sys_clk WNS +0.123, pcie_clk WNS -0.456

    工具取 period=10.0（sys_clk）配 WNS=-0.456（pcie_clk）算出 fmax=0.0956GHz，
    而两个时钟的真实可达频率分别是 0.1000 和 0.1182 GHz —— **两个数字都对不上**。
    这比"没有 fmax"危险得多：调用方会拿它去比 `min_fmax_ghz` 门禁。

    返回时钟行数；没有 Clock Summary 段时返回 0（无法判断）。
    """
    lines = [ln.strip() for ln in (txt or "").splitlines()]
    start = None
    for i, ln in enumerate(lines):
        if ln.lower().strip() == "clock summary" or "Period(ns)" in ln:
            start = i
            break
    if start is None:
        return 0
    count = 0
    for ln in lines[start + 1:]:
        low = ln.lower()
        # 下一个 section 开始 -> 停
        if low.startswith(("design timing", "timing summary", "check timing")):
            break
        # 表格边框/分隔线/空行不算
        if not ln or set(ln) <= set("+-=| "):
            continue
        # 数据行：至少一个可解析的浮点（周期）
        toks = ln.split()
        has_float = False
        for tok in toks:
            try:
                _to_float(tok)
                has_float = True
                break
            except (ValueError, TypeError):
                continue
        if has_float:
            count += 1
        elif count:          # 已经数过数据行，遇到非数据行就是表结束
            break
    return count


def _parse_timing_table(txt: str) -> Dict[str, Optional[float]]:
    """解析 Vivado report_timing_summary 的**表格式**汇总。

    真实形状（WNS/TNS/Failing Endpoints 是表头，值在紧随其后的数据行）：

        WNS(ns)  TNS(ns)  Failing Endpoints  Worst Hold Slack
        -------  -------  -----------------  -----------------
        -0.123   -45.678        12               0.045

    **多时钟域报告（实测缺陷）**：Vivado 有多条 clock domain 时，Design Timing
    Summary 是**每个时钟一行**，且前面常有一张 Clock Domain 汇总表：

        | Clock Domain | WNS(ns) | TNS(ns) | WHS(ns) | THS(ns) |
        | sys_clk      |  0.123  |  0.000  |  0.045  |  0.000  |
        | pcie_clk     | -0.456  | -12.345 |  0.012  |  0.000  |

    旧实现遇到第一个表头就 break（只解析第一行），于是 `wns=0.123`、
    `timing_clean=True` —— 而 pcie_clk 有 **-0.456 WNS 和 7 个违例端点**。
    **时序违例被报告成通过**，这是本项目最核心要防的假通过形态。

    修法：收集**所有**数据行，WNS/TNS 取**最小值**（越负越差），
    failing_endpoints 取**最大值**。保守方向与「多 corner 取最差」的既定口径
    一致（见 `vendor_qor._ol_lookup`）。

    返回 {wns, tns, failing_endpoints}，缺列给 None。
    """
    lines = [ln.strip() for ln in (txt or "").splitlines()]

    def _safe_float(tok: str) -> Optional[float]:
        # 数据行里可能有纯 "-"（空列）或 ".."，_to_float 会抛 ValueError。
        # 这里容错成 None，绝不让它冒泡成堆栈。
        try:
            return _to_float(tok)
        except (ValueError, TypeError):
            return None

    def _row_values(cols: List[str]) -> Tuple[Optional[float], Optional[float],
                                              Optional[int]]:
        """从一条数据行里按**语义**取 (wns, tns, failing_endpoints)。

        不能按 header 列序对齐 —— header 里 "Failing Endpoints"/"Total Required
        Time(ns)" 是多词，token 数与数据行对不上。Vivado 的 Design Timing
        Summary 固定以 WNS、TNS 开头，因此取前两个可解析浮点；failing
        endpoints 取**其后**第一个非负整数。

        为什么 fep 必须跳过前两个数值列：Vivado 会把 `0`、`1` 这种整数 WNS
        原样输出，从行首扫第一个整数会把 WNS 自己当成 fep。实测
        「WNS 0, TNS 0.000, fep 5」曾报 fep=0 —— 真实有 5 个违例端点却报 0，
        直接导致 timing_clean 假通过。
        """
        floats = [v for v in (_safe_float(t) for t in cols) if v is not None]
        wns = floats[0] if len(floats) >= 1 else None
        tns = floats[1] if len(floats) >= 2 else None
        consumed = 0
        for tok in cols:
            if consumed >= 2:
                break
            if _safe_float(tok) is not None:
                consumed += 1
        fep: Optional[int] = None
        for tok in cols[consumed:]:
            iv = _to_int(tok) if tok.lstrip("-").isdigit() else None
            if iv is not None and iv >= 0:
                fep = iv
                break
        return wns, tns, fep

    _wns_vals: List[float] = []
    _tns_vals: List[float] = []
    _fep_vals: List[int] = []
    for i, ln in enumerate(lines):
        low = ln.lower()
        if "wns(" not in low and "wns " not in low and not low.startswith("wns"):
            continue
        # 找到表头之后的第一条数据行（跳过 `----` 分隔线与边框）。
        # 分隔线每个 token 都是纯 `-`，`_to_float` 会把它当成"负号"抛错；
        # 数据行必然含至少一个数字字符，用它来区分。
        j = i + 1
        while j < len(lines):
            cand = lines[j]
            if cand and any(ch.isdigit() for ch in cand):
                break
            j += 1
        # 从这条数据行起收集**连续的**数据行（多时钟域每个时钟一行）。
        # 终止条件：遇到下一个表头、或连续两行都不含数字（表格结束）。
        rows: List[List[str]] = []
        blank_run = 0
        while j < len(lines):
            cand = lines[j]
            if "wns(" in cand.lower() or "tns(" in cand.lower():
                break
            if not cand or not any(ch.isdigit() for ch in cand):
                blank_run += 1
                if blank_run >= 2:
                    break
                j += 1
                continue
            blank_run = 0
            rows.append(cand.split())
            j += 1
        for cols in rows:
            w, t, f = _row_values(cols)
            if w is not None:
                _wns_vals.append(w)
            if t is not None:
                _tns_vals.append(t)
            if f is not None:
                _fep_vals.append(f)

    out: Dict[str, Optional[float]] = {"wns": None, "tns": None,
                                       "failing_endpoints": None}
    # 保守取值：slack 越小越差（min），违例端点越多越差（max）。
    if _wns_vals:
        out["wns"] = min(_wns_vals)
    if _tns_vals:
        out["tns"] = min(_tns_vals)
    if _fep_vals:
        out["failing_endpoints"] = max(_fep_vals)
    return out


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

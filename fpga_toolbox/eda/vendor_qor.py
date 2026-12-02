"""开源 / 厂商综合链的 QoR 解析补充：Intel Quartus 与 OpenLane (OpenROAD)。

P2-2 的落地模块。已有的两条 QoR 解析路线是：

* ``parse_vivado_qor``  —— Xilinx 商用链（utilization + timing summary）
* ``parse_yosys_stat``  —— 开源综合（Yosys stat + nextpnr utilization）

缺口是**另外两个真实存在的常用流程**：

* **Intel Quartus**（``fit_summary`` / ``quartus_sh --flow`` 报告）—— 大量
  FPGA 项目用 Altera/Cyclone/Stratix；其 ``Fitter Summary`` 里有 ALM/寄存器/
  RAM 块/M9K 资源与 ``Slow 1100mV 100C Model`` 的 Fmax，格式与 Vivado 完全不同。
* **OpenLane / OpenROAD**（``metrics.json`` / ``summary.rpt``）—— 开源 ASIC
  流片的实际标准出口。它的 ``metrics.json`` 是**结构化 JSON**，但字段命名随
  版本变化（``design__instance__count`` vs ``instance_count``），而且失败时
  依然会写出一份「字段齐全」的 metrics（数值是 0 或占位），这正是
  「静默通过」的典型形态。

为什么必须 fail-closed：这两个工具都**不会**因为「没收敛 / 没布线成功」而
让报告文件缺失。Quartus 在时序不收敛时照样写出 Fitter Summary；OpenLane 在
DRC 失败时照样写出 metrics.json。所以解析器绝不能只回答「文件能读、数字能取」，
必须能回答「这份报告到底代表成功还是失败」。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from ..core.types import err_result, ok_result
from .parsers import _read_text_arg

# ---------------------------------------------------------------------------
# Quartus
# ---------------------------------------------------------------------------

# Fitter Summary 的资源行。Quartus 的排版是
#   ; ALMs needed ; 1,234 ; ...
#   ; Total registers ; 5,678 ;
#   ; Total pins ; 42 ;
#   ; Total block memory bits ; 16,384 ;
# 也支持 `ALMs needed 1234` 这种无分号变体（--report 文本里两种都出现过）。
# **代码审查 F-02（P0）**：旧模式以 `\s*(?:;|$)` 结尾，只能匹配
# `; ALMs needed ; 1,234 ;` 这种纯分隔符格式。真实 Quartus `.fit.summary`
# 的主流行是「已用 / 总量（百分比）」：
#   Logic utilization (in ALMs) : 1,234 / 41,910 ( 3 % )
#   Total registers              : 5,678
#   Total pins                   : 42 / 484 ( 9 % )
# 旧模式对这种行**完全匹配不上** -> resources={} -> parsed=False（实测复现）。
# 现在同时接受三种形态：
#   ... ; NAME ; 1,234 ;
#   ... NAME : 1,234
#   ... NAME : 1,234 / 41,910 ( 3 % )
# 只取**已用量**（第二个捕获组），不取总量/百分比 —— 取错会把资源总量当已用，
# 门禁形同虚设。
# **P2-2 补充（实测）**：上一条修的是「单行 used/total」变体，但 Quartus
# `.fit.summary` 的**默认**排版是多列表格，每行以分号分隔多个单元格：
#   ; Logic utilization (in ALMs) ; 1,234 ; 41,910 ; 3 % ;
#   ; Total registers ; 5,678 ; ; ;
#   ; Total virtual pins ; 0 ; ; ;
# 旧模式的尾部 `\s*;?\s*$` 要求「已用量」之后**紧接行尾**，而表格行在它之后
# 还有 `; 总量 ; 百分比 ;` 甚至空单元格，于是**一行都匹配不上**（实测
# resources={} + 仅 W060），真实 Quartus 报告直接失去资源数据。
# 现在把尾部放宽为「任意剩余单元格（含空）」，仍然只捕获**第二个单元格**
# (= 已用量) —— 这一点不能含糊：取成总量会让资源门禁形同虚设。
_QR_RES_RE = re.compile(
    r"^[\s;]*([A-Za-z][A-Za-z0-9 ()/_.,'-]*?)\s*[;:]\s*([\d,]+)"
    r"(?:\s*/\s*[\d,]+)?(?:\s*\(\s*[\d.]+\s*%\s*\))?"
    # 表格剩余单元格：`; <cell> ; <cell> ; ... ;`，单元格可为空。
    # **字符类里不能用 \s**：它包含 \n，MULTILINE 下 $ 匹配行尾，
    # 但 `[\s...]` 会跨行吞掉后续所有资源行（实测：9 行资源只解析出第 1 行）。
    # 用 `[ \t]` 显式表示「行内空白」。
    r"(?:[ \t]*;[ \t\d,.%()/A-Za-z-]*)*[ \t]*;?[ \t]*$",
    re.MULTILINE)
# Fmax 行：`; Slow 1100mV 100C Model Fmax ; 123.45 MHz ;`
_QR_FMAX_RE = re.compile(
    r"([\w\- ]+?Model)\s*Fmax\s*[;:]\s*([\d.]+)\s*MHz", re.IGNORECASE)
# Quartus 时序判定关键字
_QR_TIMING_FAIL_RE = re.compile(
    r"(?:Timing requirements not met|tns\s*[:=]\s*-\d|"
    r"Slack\s*:\s*-\d|Worst-case slack\s*[:=]\s*-\d)", re.IGNORECASE)
_QR_TIMING_OK_RE = re.compile(
    r"(?:Timing requirements met|All timing requirements are met)", re.IGNORECASE)
# fit 是否成功
_QR_FIT_FAIL_RE = re.compile(
    r"(?:Error \(\d+\)|Fitter failed|@@\s*ERROR|fit failed)", re.IGNORECASE)
# Quartus 的 M9K/M10K/M20K/ALM 资源名归一
# **实测补齐**：真实 Quartus 报告用的是带 `Total` 前缀的**复数**写法
# （`Total DSP Blocks` / `Total PLLs` / `M9K blocks`），而旧映射表里写的是
# `dsp blocks` / `total pll` / `m9k` —— 这些键**永远匹配不上**，等于死映射：
# 资源行解析出来了，键名却散落成 total_dsp_blocks / total_plls / m9k_blocks，
# 调用方按 `dsp` / `pll` / `m9k` 取会全部 KeyError。
# 这里把「真实写法的所有变体」都列进去（单复数、有无 Total 前缀）。
_QR_RES_KEY_MAP = {
    "alms needed": "alm",
    # 注意：**不要**把 "Total ALMs" 映射到 alm —— 那是器件总量（可用量），
    # 与 `ALMs needed`（已用量）语义相反。二者都映射到 alm 时，报告里同时
    # 出现两行会让后出现的总量覆盖已用量（实测 12345 -> 41910），资源门禁
    # 读到的数字变成"整个器件有多少"，完全失去意义。
    # Quartus 15+ 的主流行写法就是这句（括号里的单位）
    "logic utilization (in alms)": "alm",
    "logic utilization in alms": "alm",
    "aluts": "alut",
    "total aluts": "alut",
    "total registers": "registers",
    "registers": "registers",
    "total pins": "pins",
    "total block memory bits": "block_memory_bits",
    "total block memory implementation bits": "block_memory_bits",
    "m9k": "m9k",
    "m9k blocks": "m9k",
    "m10k": "m10k",
    "m10k blocks": "m10k",
    "m20k": "m20k",
    "m20k blocks": "m20k",
    "dsp blocks": "dsp",
    "total dsp blocks": "dsp",
    "dsp": "dsp",
    "total pll": "pll",
    "total plls": "pll",
    "pll": "pll",
    "total dll": "dll",
    "total dlls": "dll",
}


#: 白名单：_QR_RES_KEY_MAP 的**值**集合（归一后的合法资源键）。
_QR_RES_KEYS = frozenset(_QR_RES_KEY_MAP.values())


def _qr_key(name: str) -> str:
    n = re.sub(r"\s+", " ", name.strip().lower())
    if n in _QR_RES_KEY_MAP:
        return _QR_RES_KEY_MAP[n]
    # 兜底：把空白/括号压成下划线，保留可读性
    return re.sub(r"[^a-z0-9]+", "_", n).strip("_")


def parse_quartus_qor(
    fit_summary_text: str = "",
    timing_text: str = "",
    min_fmax_mhz: Optional[float] = None,
    require_timing_clean: bool = False,
) -> Dict[str, Any]:
    """解析 Intel Quartus Fitter Summary（+ 可选时序报告）为资源与时序门禁。

    与 ``parse_vivado_qor`` 同构：资源是**已用量**（不是可用量），Fmax 取
    ``Slow <V> <T> Model Fmax`` 那一行；Quartus 不直接给 WNS，从
    "Timing requirements met / not met" 与负 slack 文本判定。

    失败面（这是本工具的重点）：

    * 报告里出现 ``Error (N)`` / ``Fitter failed`` -> E106，且 fail-closed。
      Quartus 即便 fit 失败也照样写出一份 summary，只看资源数字会以为成功。
    * ``require_timing_clean=True`` 且找不到 "Timing requirements met"，
      或发现负 slack -> E061（与 Vivado 用同一码，语义都是"时序不干净"）。
    * 两个文本都空 -> 拒绝（fail-closed）。
    * 报告非空但**一个资源行都没解析出来** -> W060 警告（格式可能不匹配），
      并把 ``parsed=False`` 显式给出，避免「解析 0 行 = 干净」的误读。

    区间说明：`min_fmax_mhz` 按 MHz 比较（Quartus 原生单位），与 Vivado 的
    GHz 门禁刻意区分 —— 要求调用方自己确认单位，不做隐式换算是为了避免
    「把 MHz 当 GHz 传」这类 1000 倍错误（Vivado 解析器历史上踩过）。
    """
    diags: List[Dict[str, Any]] = []
    if not str(fit_summary_text or "").strip() and not str(timing_text or "").strip():
        return err_result(
            "parse_quartus_qor",
            "Provide at least one of fit_summary_text / timing_text.",
            diagnostics=[{"severity": "ERROR", "code": "E050",
                          "path": "quartus.qor",
                          "message": "Both fit_summary_text and timing_text are empty."}],
        )

    combined = "\n".join(x for x in (fit_summary_text, timing_text) if x)

    resources: Dict[str, int] = {}
    for m in _QR_RES_RE.finditer(fit_summary_text or ""):
        key = _qr_key(m.group(1))
        # **黑名单改成白名单**：旧实现只排除 ("", "flow", "quartus") 三个词，
        # 于是报告头部的元数据行全被当成资源（实测）：
        #   Quartus Prime Version : 21          -> quartus_prime_version: 21
        #   Revision Name : 5                   -> revision_name: 5
        # 后者尤其危险：`resources` 非空会让 parsed=True，**掩盖「一行资源都没
        # 解析到」这件事** —— 而 parsed=True + 空资源正是我们想报警的形态。
        # 白名单只认 _QR_RES_KEY_MAP 里登记过的真实资源名。宁可漏收未知资源，
        # 也不能让元数据冒充资源（与「缺失证据≠通过」同一口径）。
        if key not in _QR_RES_KEYS:
            continue
        try:
            resources[key] = int(m.group(2).replace(",", ""))
        except ValueError:  # pragma: no cover - 正则已限定数字
            continue

    if fit_summary_text and str(fit_summary_text).strip() and not resources:
        diags.append({
            "severity": "WARNING", "code": "W060", "path": "quartus.fit_summary",
            "message": ("fit_summary 非空但未解析出任何资源行（格式可能不匹配）。"
                        "parsed=False，不要把「解析 0 行」当成「资源为 0」或「检查通过」。"),
        })

    fmax_mhz: Optional[float] = None
    fmax_models: Dict[str, float] = {}
    for m in _QR_FMAX_RE.finditer(combined):
        model = re.sub(r"\s+", " ", m.group(1).strip())
        try:
            val = float(m.group(2))
        except ValueError:  # pragma: no cover
            continue
        fmax_models[model] = val
        # 默认取**最慢**模型（保守）：Slow 1100mV 100C 通常是 Fmax 最低的角
        if fmax_mhz is None or val < fmax_mhz:
            fmax_mhz = val

    fit_failed = bool(_QR_FIT_FAIL_RE.search(combined))
    timing_ok = bool(_QR_TIMING_OK_RE.search(combined))
    timing_fail = bool(_QR_TIMING_FAIL_RE.search(combined))
    if timing_ok and timing_fail:
        # 两者都出现：以失败为准（fail-closed）。真实报告里这常见于
        # 「Summary 说 met，但 detail 里有负 slack」的矛盾输出。
        timing_ok = False

    # 时序判定：None 表示无法判定（没给 timing 文本且 summary 无结论）
    if timing_fail:
        timing_clean: Optional[bool] = False
    elif timing_ok:
        timing_clean = True
    else:
        timing_clean = None

    data: Dict[str, Any] = {
        "tool_family": "quartus",
        "resources": resources,
        "parsed": bool(resources),
        "fmax_mhz": fmax_mhz,
        "fmax_models_mhz": fmax_models,
        "fit_failed": fit_failed,
        "timing_clean": timing_clean,
    }

    if fit_failed:
        diags.append({
            "severity": "ERROR", "code": "E106", "path": "quartus.fit",
            "message": ("Quartus Fitter reported an error/failure. Quartus still emits "
                        "a complete-looking fit_summary in this case, so resource "
                        "numbers alone must not be read as a successful build."),
        })

    if require_timing_clean and timing_clean is not True:
        diags.append({
            "severity": "ERROR", "code": "E061", "path": "quartus.timing",
            "message": (f"Timing not clean: timing_clean={timing_clean}, "
                        f"fmax_mhz={fmax_mhz}. "
                        + ("No 'Timing requirements met' statement was found in the "
                           "report, so a missing statement is treated as a failure."
                           if timing_clean is None else "")),
        })

    # **代码审查 F-02（P0）**：旧条件要求 `fmax_mhz is not None` 才比较，
    # 于是「调用方明确要求 min_fmax_mhz 但报告里没有 Fmax」时**整段静默跳过**
    # 并返回 ok=True —— 与同文件 parse_openlane_qor 的行为完全相反
    # （那里 wns 缺失会报 E060）。缺失证据不是通过。
    if min_fmax_mhz is not None and fmax_mhz is None:
        diags.append({
            "severity": "ERROR", "code": "E060", "path": "quartus.fmax",
            "message": (f"min_fmax_mhz={min_fmax_mhz} was requested but no Fmax was "
                        f"found in the Quartus report. Missing evidence is not a "
                        f"pass: the report must contain a "
                        f"'<corner> Model Fmax' line."),
        })
    if min_fmax_mhz is not None and fmax_mhz is not None and fmax_mhz < min_fmax_mhz:
        diags.append({
            "severity": "ERROR", "code": "E060", "path": "quartus.fmax",
            "message": (f"Fmax {fmax_mhz} MHz is below the required minimum "
                        f"{min_fmax_mhz} MHz."),
        })

    errors = [d for d in diags if d["severity"] == "ERROR"]
    if errors:
        return err_result(
            "parse_quartus_qor",
            f"Quartus QoR gate failed with {len(errors)} error(s).",
            diagnostics=diags, data=data)
    return ok_result("parse_quartus_qor", data, diagnostics=diags)


# ---------------------------------------------------------------------------
# OpenLane / OpenROAD
# ---------------------------------------------------------------------------

# OpenLane 的 metrics 字段在不同版本里命名不一，按语义归一到统一键。
# 顺序敏感：先匹配更具体的变体。
_OL_METRIC_ALIASES: Dict[str, tuple] = {
    "instance_count": ("design__instance__count", "instance_count",
                       "design__instance_count"),
    "cell_count": ("design__cell_count", "cell_count"),
    "die_area": ("design__die__area", "die_area"),
    "core_area": ("design__core__area", "core_area"),
    "utilization": ("design__instance__utilization", "instance_utilization",
                    "design__instance_utilization"),
    "total_power_mw": ("design__power__total", "power__total", "total_power"),
    "wns_ns": ("timing__setup__ws", "timing__setup__wns", "setup_wns"),
    "tns_ns": ("timing__setup__tns", "setup_tns"),
    "hold_ws_ns": ("timing__hold__ws", "timing__hold__wns", "hold_wns"),
    "hold_tns_ns": ("timing__hold__tns", "hold_tns"),
    "drc_violations": ("design__drc__violations", "drc__violations",
                       "route__drc_errors"),
    "antenna_violations": ("design__antenna__violations", "antenna_violations"),
    "lvs_errors": ("design__lvs__errors", "lvs__errors"),
    "flow_errors": ("flow__errors", "flow_errors"),
    "flow_warnings": ("flow__warnings", "flow_warnings"),
    "synthesis_area": ("synthesis__cell_area", "synthesis_area"),
    # **实测补齐（OpenLane 2.x）**：下面这些是真实 metrics.json 里的字段，
    # 旧别名表完全没有，导致 raw 里有 8 项却只归一出 1 项。
    # 面积是 ASIC 流片的核心 QoR 指标之一（决定成本），漏掉它是实质缺口。
    "instance_area": ("design__instance__area", "instance_area"),
    "stdcell_area": ("design__instance__area__stdcell", "stdcell_area"),
    "stdcell_count": ("design__instance__count__stdcell", "stdcell_count"),
    "macro_count": ("design__instance__count__macros", "macro_count"),
    "die_width_um": ("design__die__width", "die_width"),
    "die_height_um": ("design__die__height", "die_height"),
}

# OpenLane 2.x 会给时序指标加 **corner 后缀**：
#   timing__setup__ws__corner:sig_corner / timing__hold__ws__corner:nom_tt_025C_1v80
# 带后缀的字段名是**版本相关的可变部分**，不能进别名表（写不完）。
# 用前缀匹配兜底：先精确匹配别名，失败再按前缀找。
_OL_CORNER_SUFFIX_RE = re.compile(r"__corner:", re.IGNORECASE)


def _ol_lookup(raw: Dict[str, Any], aliases: tuple) -> Any:
    """按别名取指标，兼容 `<name>__corner:<corner>` 这类版本相关后缀。

    精确匹配优先（多个 corner 同时存在时行为确定：用别名表里的裸名）；
    都没有才退回后缀形态，且在多个 corner 中取**最差**值（保守）——
    把最好的角当结论会让流片门禁漏掉真实违例。
    """
    for a in aliases:
        if a in raw:
            return raw[a]
    for a in aliases:
        cand = [v for k, v in raw.items()
                if k.startswith(a + "__corner:") and isinstance(v, (int, float))
                and not isinstance(v, bool)]
        if cand:
            # 负值更差（时序裕量），取最小；正值场景同样取最小即为保守
            return min(cand)
    return None

# **代码审查 F-10（P2）**：旧模式 `(-?[0-9.]+)` 没有指数段，`1.5e-3` 会被
# 截断成 `1.5`（放大 1000 倍，实测确认）。补上科学计数法指数部分。
_OL_JSON_METRIC_RE = re.compile(
    r'"?([A-Za-z_][A-Za-z0-9_]*)"?\s*[:=]\s*'
    r'(-?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)')


def _ol_extract_metrics(text: str) -> Dict[str, Any]:
    """从 OpenLane 的 metrics.json 或 summary.rpt 里提取指标。

    ``metrics.json`` 是 ``{"design__die__area": 123.4, ...}`` 或
    ``{"metrics": {"design__...": ...}}``。summary 则是
    ``design__die__area = 123.4`` 的 key=value 行。两种都吃。
    """
    raw: Dict[str, Any] = {}
    stripped = (text or "").strip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            obj = None
        if isinstance(obj, dict):
            # 可能是 {..., "metrics": {...}} 的嵌套形态
            inner = obj.get("metrics") if isinstance(obj.get("metrics"), dict) else None
            for src in (obj, inner or {}):
                for k, v in src.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        raw[k] = v
            # 有些版本会把指标塞在 "run" / "stages" 下，深度扫描一层
            for key in ("run", "stages", "flow"):
                sub = obj.get(key)
                if isinstance(sub, dict):
                    for k, v in sub.items():
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            raw.setdefault(k, v)
    if not raw:
        for m in _OL_JSON_METRIC_RE.finditer(text or ""):
            try:
                raw[m.group(1)] = float(m.group(2))
            except ValueError:  # pragma: no cover
                continue
    return raw


def parse_openlane_qor(
    metrics_text: str = "",
    min_wns_ns: Optional[float] = None,
    require_drc_clean: bool = False,
    require_timing_clean: bool = False,
) -> Dict[str, Any]:
    """解析 OpenLane/OpenROAD ``metrics.json`` 或 ``summary.rpt`` 为流片门禁。

    重点同样是**失败面**：OpenLane 在 DRC 失败、LVS 不匹配、或流程中途报错时
    依然写出字段齐全的 metrics.json（数值可能是 0 或占位）。只看「文件能读、
    有 die_area」会得出"流片成功"的错误结论。

    门禁：

    * ``flow_errors > 0`` 或 ``lvs_errors > 0`` -> E107（流程/一致性失败）
    * ``require_drc_clean=True`` 且 ``drc_violations != 0`` -> E108
    * ``require_timing_clean=True`` 且 setup/hold 的 WNS 为负 -> E061
    * ``min_wns_ns`` 门禁 -> E060（复用「频率/裕量不足」的语义码）

    ``drc_violations`` 缺失时 ``require_drc_clean`` **不会**当作通过 —— 缺失即
    无法判定，记 E108 并说明。这是本仓库一以贯之的口径：没有证据 ≠ 通过。
    """
    diags: List[Dict[str, Any]] = []
    if not str(metrics_text or "").strip():
        return err_result(
            "parse_openlane_qor",
            "metrics_text is empty: provide the contents of metrics.json or summary.rpt.",
            diagnostics=[{"severity": "ERROR", "code": "E050",
                          "path": "openlane.metrics",
                          "message": "metrics_text is empty."}],
        )

    raw = _ol_extract_metrics(metrics_text)
    metrics: Dict[str, Any] = {}
    for canon, aliases in _OL_METRIC_ALIASES.items():
        val = _ol_lookup(raw, aliases)
        if val is not None:
            metrics[canon] = val

    data: Dict[str, Any] = {
        "tool_family": "openlane",
        "metrics": metrics,
        "raw_metric_count": len(raw),
        "parsed": bool(metrics),
    }

    if not metrics:
        diags.append({
            "severity": "WARNING", "code": "W060", "path": "openlane.metrics",
            "message": ("metrics 文本非空但未匹配到任何已知字段（OpenLane 版本可能"
                        "改了命名）。parsed=False，不要把「解析 0 项」当成「全部检查通过」。"),
        })

    flow_errors = metrics.get("flow_errors")
    lvs_errors = metrics.get("lvs_errors")
    drc = metrics.get("drc_violations")
    wns = metrics.get("wns_ns")
    hold_ws = metrics.get("hold_ws_ns")

    data["drc_clean"] = None if drc is None else (drc == 0)
    setup_ok = None if wns is None else (wns >= 0.0)
    hold_ok = None if hold_ws is None else (hold_ws >= 0.0)
    if setup_ok is None and hold_ok is None:
        data["timing_clean"] = None
    else:
        data["timing_clean"] = bool((setup_ok is not False) and (hold_ok is not False))

    if isinstance(flow_errors, (int, float)) and flow_errors > 0:
        diags.append({
            "severity": "ERROR", "code": "E107", "path": "openlane.flow",
            "message": (f"OpenLane reported {int(flow_errors)} flow error(s). The flow "
                        f"still writes a complete-looking metrics.json on failure, so "
                        f"the presence of area/utilization numbers is not evidence of "
                        f"success."),
        })
    if isinstance(lvs_errors, (int, float)) and lvs_errors > 0:
        diags.append({
            "severity": "ERROR", "code": "E107", "path": "openlane.lvs",
            "message": f"LVS reported {int(lvs_errors)} error(s); layout does not match the netlist.",
        })

    if require_drc_clean:
        if drc is None:
            diags.append({
                "severity": "ERROR", "code": "E108", "path": "openlane.drc",
                "message": ("require_drc_clean=True but no DRC violation count was found "
                            "in the metrics. Missing evidence is not a pass."),
            })
        elif drc != 0:
            diags.append({
                "severity": "ERROR", "code": "E108", "path": "openlane.drc",
                "message": f"DRC is not clean: {int(drc)} violation(s).",
            })

    if require_timing_clean and data["timing_clean"] is not True:
        diags.append({
            "severity": "ERROR", "code": "E061", "path": "openlane.timing",
            "message": (f"Timing not clean: setup WNS={wns}, hold WS={hold_ws}. "
                        + ("(missing timing metrics are treated as failure)"
                           if data["timing_clean"] is None else "")),
        })

    if min_wns_ns is not None:
        if wns is None:
            diags.append({
                "severity": "ERROR", "code": "E060", "path": "openlane.timing",
                "message": "min_wns_ns was requested but no setup WNS metric was found.",
            })
        elif wns < min_wns_ns:
            diags.append({
                "severity": "ERROR", "code": "E060", "path": "openlane.timing",
                "message": f"Setup WNS {wns} ns is below the required minimum {min_wns_ns} ns.",
            })

    errors = [d for d in diags if d["severity"] == "ERROR"]
    if errors:
        return err_result(
            "parse_openlane_qor",
            f"OpenLane QoR gate failed with {len(errors)} error(s).",
            diagnostics=diags, data=data)
    return ok_result("parse_openlane_qor", data, diagnostics=diags)


# ---------------------------------------------------------------------------
# 工具包装（registry / CLI / MCP 入口）
# ---------------------------------------------------------------------------

def tool_parse_quartus_qor(
    fit_summary_text: str = "",
    fit_summary_path: str = "",
    timing_text: str = "",
    timing_path: str = "",
    min_fmax_mhz: Optional[float] = None,
    require_timing_clean: bool = False,
) -> Dict[str, Any]:
    """解析 Intel Quartus Fitter Summary（+ 可选时序报告）为资源/时序门禁。

    P2-2「多综合器 QoR」：补齐 Quartus 侧，与 parse_vivado_qor（Xilinx）、
    parse_yosys_stat（开源）并列。两份输入都可选但至少给一份。

    **为什么必须有 fail-closed 面**：Quartus 在 fit 失败时照样写出一份字段齐全的
    fit_summary（资源数字都有值）。只看「能解析出资源」会把失败的构建当成成功，
    所以本工具显式检查 ``Error (N)`` / ``Fitter failed``（E106），并在
    ``require_timing_clean=True`` 且报告里没有 "Timing requirements met" 时判失败
    —— 缺失的成功声明不能当成成功。

    单位提醒：``min_fmax_mhz`` 是 **MHz**（Quartus 原生单位），与 Vivado 侧的
    ``min_fmax_ghz``（GHz）刻意不同名，避免「把 MHz 当 GHz 传」的 1000 倍错误。
    """
    res_fit, err_f = _read_text_arg(
        fit_summary_text, fit_summary_path, "Quartus fit summary",
        tool="parse_quartus_qor")
    if err_f is not None and (fit_summary_path or fit_summary_text):
        return err_f
    res_tim, err_t = _read_text_arg(
        timing_text, timing_path, "Quartus timing report",
        tool="parse_quartus_qor")
    if err_t is not None and (timing_path or timing_text):
        return err_t
    return parse_quartus_qor(
        fit_summary_text=res_fit or "",
        timing_text=res_tim or "",
        min_fmax_mhz=min_fmax_mhz,
        require_timing_clean=require_timing_clean,
    )


def tool_parse_openlane_qor(
    metrics_text: str = "",
    metrics_path: str = "",
    min_wns_ns: Optional[float] = None,
    require_drc_clean: bool = False,
    require_timing_clean: bool = False,
) -> Dict[str, Any]:
    """解析 OpenLane/OpenROAD ``metrics.json`` 或 ``summary.rpt`` 为流片门禁。

    P2-2「开源 ASIC 流片出口」：OpenLane 是开源数字流片的实际标准，其
    metrics.json 是结构化 JSON —— 但**失败时也照样写出**（DRC 未清、LVS 不匹配、
    流程中途报错，字段都在，数值可能为 0 或占位）。因此本工具的检查面是
    ``flow_errors``/``lvs_errors``/``drc_violations``/WNS，而不是「文件能否解析」。

    ``require_drc_clean=True`` 而 metrics 里**没有** DRC 字段时判失败（E108）：
    缺失证据不等于通过。
    """
    res_m, err_m = _read_text_arg(
        metrics_text, metrics_path, "OpenLane metrics", tool="parse_openlane_qor")
    if err_m is not None:
        return err_m
    return parse_openlane_qor(
        metrics_text=res_m or "",
        min_wns_ns=min_wns_ns,
        require_drc_clean=require_drc_clean,
        require_timing_clean=require_timing_clean,
    )


__all__ = ["parse_quartus_qor", "parse_openlane_qor",
           "tool_parse_quartus_qor", "tool_parse_openlane_qor"]

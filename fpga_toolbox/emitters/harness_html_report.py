"""harness 配套的 HTML 报告渲染（从 multi_port.py 拆出）。

`render_domain_map_html`：生成「端口 → 时钟/复位域」映射表 HTML。
`render_cfg_table_html`：生成 cfg 配置端口表 HTML（有哪些 cfg 口、各多宽、
这次取了什么值）。

拆自 `multi_port.py`（曾 2700+ 行）。沿用本部门既有的拆分模式
（见 harness_compare / harness_verify）：只依赖 `html` / typing、两个 HTML 模板
常量与 `_dir_of`（均来自叶子模块 `harness_templates`，零循环依赖）、
`HarnessPlan`（仅类型注解，TYPE_CHECKING 导入）。HTML 模板 `.format()` 挖空
规则见 harness_templates 文档。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List

from .harness_templates import _CFG_HTML_TMPL, _DOMAIN_HTML_TMPL, _dir_of

if TYPE_CHECKING:
    from .multi_port import HarnessPlan


def render_domain_map_html(plan: "HarnessPlan") -> str:
    """生成「端口 → 时钟/复位域」映射表的 HTML。

    ## 为什么需要（审计 P1）

    LLM 做接口分解时必须知道**每个端口归属哪个时钟域、哪些控制输入影响
    数据通路** —— 仅靠扁平端口列表容易漏掉使能条件或搞错时钟域。

    `extract_interfaces` 已经算出 `clock_domains`（每个端口 -> 域 +
    confidence + evidence + gated_by），但**只在 JSON 里**，人/LLM 要翻
    嵌套结构才能读。做成一张表（沿用 cfg 端口表的风格）让"哪个端口在哪个
    域、可信度多高"一眼扫完。

    ## low confidence 为什么也要显示

    `pclk` 自己的 domain 判据是 `low`（时钟端口不写在 always 块里，是从
    敏感列表反推的）。把 low 标出来比隐藏它更诚实 —— 使用者知道"这几个
    是推断的，其余是确证的"，而不是拿到一张看起来全部确证的表。
    """
    import html as _html

    cd = plan.clock_domains or {}
    doms: Dict[str, List[Dict[str, Any]]] = {}
    for b in plan.bindings:
        info = cd.get(b.port) or {}
        domain = str(info.get("domain") or "(unknown)")
        conf = str(info.get("confidence") or "none")
        doms.setdefault(domain, []).append({
            "port": b.port,
            "direction": b.direction,
            "confidence": conf,
            "evidence": str(info.get("evidence") or ""),
            "gated_by": [str(x) for x in (info.get("gated_by") or [])],
            "how": b.how,
        })

    _conf_color = {"high": "#3fb950", "low": "#d29922", "none": "#8b949e"}
    rows: List[str] = []
    for domain in sorted(doms):
        for e in doms[domain]:
            color = _conf_color.get(e["confidence"], "#8b949e")
            gated = ("、".join(f"<code>{_html.escape(g)}</code>"
                               for g in e["gated_by"]) or "—")
            rows.append(f"""<tr>
<td class="mono">{_html.escape(e['port'])}</td>
<td>{_html.escape(e['direction'])}</td>
<td><span class="dom">{_html.escape(domain)}</span></td>
<td><span class="badge" style="color:{color};border-color:{color}44">{e['confidence']}</span></td>
<td>{gated}</td>
<td class="ev">{_html.escape(e['evidence'])}</td>
</tr>""")

    n_ports = sum(len(v) for v in doms.values())
    return _DOMAIN_HTML_TMPL.format(
        mod=_html.escape(str(plan.module_name)),
        n_ports=n_ports,
        n_domains=len(doms),
        rows="\n".join(rows),
    )


def render_cfg_table_html(plan: "HarnessPlan") -> str:
    """生成 cfg 端口表的 HTML（调用方可以直接打开/归档/转发）。

    ## 为什么需要这个文件

    `cfg_values` 是**按端口名**传的 dict。真实 DUT 有十几个 cfg 口时，调用方
    （尤其是 LLM）只能靠翻 `extract_interfaces` 的 JSON 去猜有哪些口、各多宽。
    猜错的代价很高：端口名拼错会静默退回 `1'b1` 保活（changelog 225 里
    `E109` 就是为了拦这个），而位宽猜错会被 SystemVerilog 静默截断。

    一张表把三件事一起说清：**有哪些 cfg 口、各多宽、这次取了什么值**。
    表格而不是 JSON，是因为"人核对配置"是视觉任务 —— 一眼扫过去就能发现
    "cfg_mode 我写的是 3，表里怎么是 1"。
    """
    import html as _html

    # 收集所有 cfg 接口里的 DUT input
    rows_html: List[str] = []
    cfg_ports: List[Dict[str, Any]] = []
    for iface in plan.interfaces:
        if str(iface.get("kind") or "") != "generic":
            continue
        if str(iface.get("protocol") or "") != "cfg":
            continue
        group = str(iface.get("group") or "(no prefix)")
        rm = iface.get("role_map") or {}
        # **同组全部 cfg 口**：`role_map` 只装得下一个（dict 单值），
        # 其余在 `cfg_ports` 里。只用 `rm.values()` 会让表格漏掉端口，
        # 而表格漏报比不生成更危险 —— 用户照着表核对，看不见的端口
        # 会一直保持保活值而他以为已经配好了。
        _port_names: List[str] = []
        for _cand in list(rm.values()) + list(iface.get("cfg_ports") or []):
            _cand = str(_cand or "")
            if _cand and _cand not in _port_names:
                _port_names.append(_cand)
        for port in _port_names:
            port = str(port or "")
            if not port or _dir_of(plan, port) != "input":
                continue
            width = 1
            for b in plan.bindings:
                if b.port == port:
                    width = max(1, int(b.width or 1))
                    break
            given = (plan.cfg_values or {}).get(port)
            cfg_ports.append({"port": port, "width": width, "group": group,
                              "value": given})

    for _cp in cfg_ports:
        _port = _cp["port"]
        _w = _cp["width"]
        if _cp["value"] is None:
            _val_cell = "<span class=\"default\">1'b1（保活，未指定）</span>"
            _src = "<span class=\"default\">默认</span>"
            _row_cls = ""
        else:
            _iv = _cp["value"]
            try:
                _hex = f"0x{int(_iv):X}"
            except (TypeError, ValueError):
                _hex = str(_iv)
            _val_cell = (f"<b>{_html.escape(str(_iv))}</b> "
                         f"<span class=\"mono\">({_html.escape(_hex)})</span>")
            _src = "<span class=\"badge\" style=\"color:#3fb950\">cfg_values</span>"
            _row_cls = " class=\"set\""
        _max = (1 << _w) - 1 if _w > 1 else 1
        rows_html.append(
            f"<tr{_row_cls}>"
            f"<td class=\"mono\"><b>{_html.escape(_port)}</b></td>"
            f"<td class=\"mono\">{_w} bit</td>"
            f"<td class=\"mono\">{_html.escape(_cp['group'])}</td>"
            f"<td class=\"mono\">{_val_cell}</td>"
            f"<td>{_src}</td>"
            f"<td>最大值 <code>{_max}</code></td>"
            f"</tr>")

    if not rows_html:
        rows_html.append(
            "<tr><td colspan=\"6\" class=\"default\">"
            "本模块没有识别到 cfg 类输入端口。</td></tr>")

    # 警告面板：只列"值得人注意"的部分，不把所有情况都堆上去
    warns: List[str] = []
    _n_set = sum(1 for c in cfg_ports if c["value"] is not None)
    if cfg_ports and not _n_set:
        warns.append(
            "本次<b>没有</b>指定任何 <code>cfg_values</code>：所有配置口都在用 "
            "保活常量 <code>1'b1</code>。这只能证明「端口不悬空」，"
            "<b>不代表</b> DUT 运行在你期望的配置模式下。"
            "多模式设计请显式传值。")
    _unk_present = [c for c in cfg_ports if c["value"] is None]
    if _n_set and _unk_present:
        warns.append(
            f"有 {len(_unk_present)} 个配置口未指定，保持保活值："
            + "、".join(f"<code>{_html.escape(c['port'])}</code>"
                        for c in _unk_present)
            + "。如果这些口影响数据通路，报告里的 checks 不能证明对应分支正确。")
    warn_html = ""
    if warns:
        warn_html = ("<div class=\"warn\">" + "<br><br>".join(warns) + "</div>")

    _example_vals = ", ".join(
        f"'{c['port']}': {c['value'] if c['value'] is not None else 1}"
        for c in cfg_ports[:4]) or "'cfg_mode': 3"
    example = (f"emit_harness(rtl_file=..., out_dir=...,\n"
               f"              cfg_values={{{_example_vals}}})")

    return _CFG_HTML_TMPL.format(
        mod=_html.escape(str(plan.module_name)),
        warn=warn_html,
        rows="\n".join(rows_html),
        example=_html.escape(example),
    )
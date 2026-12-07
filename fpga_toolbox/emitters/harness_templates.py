"""harness 的 HTML 报告模板（从 multi_port.py 拆出的纯字面量）。

两个 **纯字符串字面量** —— cfg 端口表与端口→时钟域映射表的 HTML 模板，被
`multi_port.render_cfg_table_html` / `render_domain_map_html` 用 `.format()`
填充后写成文件。

## 为什么单独一个模块

它们是各 70+ 行的完整 HTML+CSS（内联样式、不引外部 CSS：这些报告会被单独
打开/转发/归档，依赖外部资源会让它在离线环境失去排版）。放在 multi_port.py
里占掉 118 行，让那个本就 2800+ 行的文件更难读 —— 抽出来是**纯字面量搬运**，
零逻辑依赖、零行为变化。

## 注意：占位符是 str.format 语法

模板里的 `{...}` 是 `.format()` 占位符（不是 CSS），所以 CSS 里真正的花括号
都写成 `{{` / `}}` 转义。改动模板时务必保持这个转义，否则 `.format()` 会把
CSS 花括号当成占位符报 KeyError。

## 本模块还存放 `_dir_of`

`_dir_of`（查端口方向）原本在 `multi_port.py`，但 `multi_port` / `cocotb_harness`
/ `harness_html_report` **三处各自复制了一份**。这里成为单一权威来源：本模块
零 import（纯字面量 + 这个纯函数），是叶子模块，任何一方 import 它都不会造成
循环依赖。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .multi_port import HarnessPlan


def _dir_of(plan: "HarnessPlan", port: Optional[str]) -> str:
    """查某个端口在 DUT 上的方向（`input`/`output`/`inout`/空）。"""
    if not port:
        return ""
    for b in plan.bindings:
        if b.port == port:
            return b.direction
    return ""


#: cfg 端口表的 HTML 模板。内联样式（不引外部 CSS）：这个文件会被单独打开/
#: 转发/归档，依赖外部资源会让它在离线环境或复制到别处后失去排版。
_CFG_HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{mod} 可配置寄存器表</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font: 14px/1.6 -apple-system, "Segoe UI", "Noto Sans SC", sans-serif;
          margin: 2rem auto; max-width: 1100px; padding: 0 1rem;
          color: #1f2328; background: #fff; }}
  @media (prefers-color-scheme: dark) {{
    body {{ color: #e6edf3; background: #0d1117; }}
    table {{ border-color: #30363d !important; }}
    th {{ background: #161b22 !important; }}
    tr:nth-child(even) td {{ background: #161b22 !important; }}
    .set {{ background: #1a3a24 !important; }}
    .default {{ color: #8b949e !important; }}
  }}
  h1 {{ font-size: 1.5rem; margin-bottom: .2rem; }}
  .sub {{ color: #656d76; margin-bottom: 1.5rem; }}
  table {{ border-collapse: collapse; width: 100%; margin: 1rem 0;
           border: 1px solid #d0d7de; }}
  th, td {{ border: 1px solid #d0d7de; padding: .45rem .7rem; text-align: left; }}
  th {{ background: #f6f8fa; font-weight: 600; }}
  tr:nth-child(even) td {{ background: #fafbfc; }}
  td.mono, th.mono {{ font-family: ui-monospace, "SFMono-Regular", Menlo, monospace; }}
  .set {{ background: #dafbe1 !important; font-weight: 600; }}
  .default {{ color: #656d76; font-style: italic; }}
  .badge {{ display: inline-block; padding: .05rem .45rem; border-radius: .6rem;
            font-size: .78rem; border: 1px solid currentColor; }}
  .warn {{ border-left: 3px solid #d29922; padding: .6rem .9rem; margin: 1rem 0;
           background: #fff8e6; }}
  @media (prefers-color-scheme: dark) {{ .warn {{ background: #2b2108; }} }}
  code {{ background: #eff1f3; padding: .1rem .3rem; border-radius: 3px; }}
  @media (prefers-color-scheme: dark) {{ code {{ background: #21262d; }} }}
</style>
</head>
<body>
<h1>{mod} · 可配置寄存器表</h1>
<div class="sub">
  由 <code>emit_harness</code> 生成。这些是 DUT 上的 <b>cfg 类输入端口</b>
  （按命名前缀 <code>cfg_*</code> / <code>conf_*</code> / <code>config_*</code>
  / <code>reg_*</code> 识别），不是带地址的总线寄存器。
  用 <code>cfg_values</code> 下发业务值；未指定的端口保持 <code>1'b1</code> 保活。
</div>
{warn}
<table>
<thead>
<tr>
  <th class="mono">端口</th>
  <th class="mono">位宽</th>
  <th class="mono">接口组</th>
  <th class="mono">本次取值</th>
  <th class="mono">取值来源</th>
  <th>说明</th>
</tr>
</thead>
<tbody>
{rows}
</tbody>
</table>
<h2 style="font-size:1.05rem;margin-top:2rem">怎么下发这些值</h2>
<p>用工具参数 <code>cfg_values</code>，键是<b>端口名</b>：</p>
<pre style="background:#f6f8fa;padding:.8rem;border-radius:6px;overflow-x:auto"><code>{example}</code></pre>
<p class="default" style="font-size:.88rem">
  未列出的端口会保持 <code>1'b1</code>：那是保活值（防止端口悬空读成
  <code>x</code> 污染下游），<b>不是</b>业务配置。值写错（端口名拼错、超出位宽）
  会让 <code>emit_harness</code> 以 <code>E109</code> 失败，而不是静默生成一份
  配置错误的 harness。
</p>
</body>
</html>
"""


_DOMAIN_HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{mod} 端口-时钟域映射表</title>
<style>
  body {{ font: 14px/1.6 -apple-system, "Segoe UI", "Noto Sans SC", sans-serif;
          margin: 2rem auto; max-width: 1100px; padding: 0 1rem; color: #1f2328; }}
  @media (prefers-color-scheme: dark) {{ body {{ color: #e6edf3; background: #0d1117; }} }}
  h1 {{ font-size: 1.5rem; margin-bottom: .2rem; }}
  .sub {{ color: #656d76; margin-bottom: 1.5rem; }}
  table {{ border-collapse: collapse; width: 100%; margin: 1rem 0;
           border: 1px solid #d0d7de; }}
  th, td {{ border: 1px solid #d0d7de; padding: .45rem .7rem; text-align: left; }}
  th {{ background: #f6f8fa; font-weight: 600; }}
  @media (prefers-color-scheme: dark) {{ th {{ background: #161b22; }} }}
  td.mono, th.mono {{ font-family: ui-monospace, Menlo, monospace; }}
  .dom {{ font-weight: 600; }}
  .badge {{ padding: .05rem .45rem; border-radius: .6rem; font-size: .78rem;
            border: 1px solid currentColor; }}
  .ev {{ font-size: .85rem; color: #656d76; }}
  code {{ background: #eff1f3; padding: .1rem .3rem; border-radius: 3px; }}
  @media (prefers-color-scheme: dark) {{ code {{ background: #21262d; }} }}
</style>
</head>
<body>
<h1>{mod} · 端口-时钟域映射表</h1>
<div class="sub">共 {n_ports} 个端口，归属 {n_domains} 个时钟域。由
<code>emit_harness</code> 从 <code>always</code> 块的敏感列表与复位条件反推。</div>
<table>
<thead><tr>
<th class="mono">端口</th><th>方向</th><th class="mono">时钟域</th>
<th>可信度</th><th>被谁门控</th><th>证据</th>
</tr></thead>
<tbody>
{rows}
</tbody>
</table>
</body>
</html>
"""

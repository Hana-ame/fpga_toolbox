# 234 · 端口-时钟域映射表 HTML（审计 P1）

## 来源：审计 P1「端口 → 时钟/复位域映射表」

审计原文：

> 深化 slang 语义抽取服务 LLM 分解（P1）：……输出"端口 → 时钟/复位域"
> 映射表。
>
> LLM 做接口分解时，还需要知道每个端口归属哪个时钟域、哪些控制寄存器/
> 输入口影响数据通路行为，**仅靠扁平端口列表容易让 LLM 在生成激励时漏掉
> 使能条件或搞错时钟域**。

## 现状核对：数据早已算出，缺的是视图

实测 `extract_interfaces` 的 `clock_domains` **已经覆盖全部端口**（9 端口），
每项含 `domain` / `confidence` / `evidence` / `gated_by`：

```json
"s0_tready": {"domain": "aclk", "confidence": "high",
              "evidence": "referenced inside always @(... aclk ...) block",
              "gated_by": []}
"s0_tdata":  {"domain": "pclk", "confidence": "high", "gated_by": ["s0_tvalid"]}
"cfg_mode":  {"domain": "unknown", "confidence": "none"}
```

但这**只在 `extract_interfaces` 的 JSON 里**。`emit_harness` 的报告里只有
`clocks` 列表（哪些时钟存在），**没有任何端口到域的映射**。LLM 拿到 harness
产物时看不到这张表。

## 实现

新增 `render_domain_map_html(plan)` → `<mod>_domains.html`，进
`artifacts.domain_map`。表格六列：

| 列 | 内容 | 为什么 |
|---|---|---|
| 端口 | `s0_tready` | 拼写对照 |
| 方向 | output | 输入/输出决定能否驱动 |
| **时钟域** | `aclk` | 核心信息 |
| 可信度 | `high` / `low` / `none`（分色徽章） | 见下 |
| 被谁门控 | `s0_tvalid` | 使能条件——漏掉就会在错误时刻采样 |
| 证据 | `referenced inside always @(... aclk ...)` | 让使用者能核对推断依据 |

### low confidence 也显示

`pclk` 自身的 domain 判据是 `low`（时钟端口不写在 always 块里，是从敏感列表
反推的）。**把 low 标出来比隐藏更诚实** —— 使用者知道"这几个是推断的，其余
是确证的"，而不是拿到一张看起来全部确证的表。这与 218/220/221/222 的"未定义
不是值"同族：**不确定的信息要标出不确定，而不是伪装成确定。**

### `cfg_mode` = unknown

`cfg_mode` 不在任何 `always` 块里，`emit_harness` 判为 `unknown` 并写明
"no always-block reference and no clock-name token match; **refusing to
guess a clock domain**"。

**拒绝猜测是对的**：纯组合逻辑的 cfg 输入本来就不属于任何时钟域，硬猜一个
会让 LLM 误以为它必须按时钟同步驱动。

## 渲染验证

浏览器打开截图确认：9 个端口、3 个时钟域、可信度徽章分色（high 绿 / low 黄 /
none 灰）、门控与证据列可读。HTML 结构合法（无未闭合标签）。

## 测试

新增 `test_domain_map_html_covers_every_port`，四条断言：

1. `artifacts.domain_map` 是已写出的 `.html`；
2. **每个**端口都出现（漏一个 = LLM 会把它当成无域端口）；
3. 多时钟 DUT 必须显示 `pclk` 与 `aclk` 两个域（防退回单时钟假设）；
4. `unknown` 必须诚实标出（`cfg_mode` 不在任何 always 块里）。

**注入验证**：把 `_dom_html_path` 置 None（不写文件）→ 测试立刻红；复原 → 绿。

## 沉淀

1. **"数据算出来了"≠"数据可被消费"。** `clock_domains` 早已存在且完整，
   但只在 JSON 里 —— 人/LLM 要翻嵌套结构才能读。这与 229 的 struct 字段
   （`width_expr` 字符串里藏着结构）同族：**信息形态与消费方式不匹配**。
2. **不确定的信息要标出不确定。** low confidence 显示出来比隐藏更诚实。
   这条与 218（X 不是值）、221（x==x 不是匹配）、222（未驱动不是常量）
   贯穿同一条主线：**别让不确定伪装成确定**。
3. **HTML 表是给"视觉核对"任务用的正确形态。** 继 226 的 cfg 表、233 的
   cfg_seq 之后，这是第三张表。LLM 工作流里"让 LLM/人一眼核对"的产物，
   表格远胜于嵌套 JSON。

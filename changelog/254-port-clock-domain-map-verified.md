# 254 · 核实审计 P1/二.3「端口 → 时钟/复位域」映射表已修

## 来源：审计 P1/二.3 的最后一环

审计 P1/二.3：

> LLM 做接口分解时，还需要知道每个端口归属哪个时钟域、哪些控制寄存器/
> 输入口影响数据通路行为，仅靠扁平端口列表容易让 LLM 在生成激励时漏掉
> 使能条件或搞错时钟域。

234 已把它做成 HTML 表（`<mod>_domains.html`）。本轮实测核实
`extract_interfaces` 的 `clock_domains` 数据是否完整。

## 本轮实测：已修

实测多时钟 DUT（`pclk` + `aclk` 两个域），`extract_interfaces` 的
`clock_domains` **覆盖全部 9 个端口**：

| 端口 | 方向 | 时钟域 | 可信度 |
|---|---|---|---|
| pclk | input | pclk | low |
| presetn | input | pclk | high |
| aclk | input | aclk | low |
| aresetn | input | aclk | high |
| s0_tvalid | input | pclk | high |
| s0_tdata | input | pclk | high |
| s0_tready | output | aclk | high |
| cfg_mode | input | **unknown** | none |
| done | output | aclk | high |

**每个端口都有域** —— 审计 P1/二.3 的「端口 → 时钟/复位域」映射表已修。

### 两个亮点

| 亮点 | 说明 |
|---|---|
| `cfg_mode` = **unknown** | 纯组合逻辑的 cfg 输入不属于任何时钟域，明确标 unknown 而非硬猜（234 的 `refusing to guess`） |
| `s0_tdata` 被 `s0_tvalid` **门控** | `gated_by: ["s0_tvalid"]` —— LLM 据此知道采样时要看使能条件 |

**234 已把这张表做成 HTML**（`<mod>_domains.html`），实测渲染正确
（9 端口/3 域/可信度分色/门控与证据列可读）。

## 当前状态

审计 P1/二.3 的「端口 → 时钟/复位域」映射表已修：

- `extract_interfaces` 输出 `clock_domains`（每端口 → 域 + confidence +
  evidence + gated_by）；
- `emit_harness` 把它做成 HTML 表（`<mod>_domains.html`）。

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计 P1/二.3 的「端口 → 时钟/复位域」映射表已修。**
   `extract_interfaces` 的 `clock_domains` 覆盖全部端口（含
   confidence/evidence/gated_by），234 已把它做成 HTML 表。
2. **`cfg_mode` = unknown 是正确的。** 纯组合逻辑的 cfg 输入不属于任何
   时钟域，明确标 unknown 而非硬猜（234 的 `refusing to guess`）。
3. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进 —— 审计时的判断可能已过时（本例：审计说"缺少结构化视图"，
   实测已有 `clock_domains` + HTML 表）。

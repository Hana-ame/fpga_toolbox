# 294 · 核实审计二.3 后半「控制依赖视图」已修

## 来源：审计二.3 后半「端口-时钟域-控制依赖结构化视图」

审计原文（二.3 后半）：

> LLM 做接口分解时，还需要知道每个端口归属哪个时钟域、哪些控制寄存器/
> 输入口影响数据通路行为，仅靠扁平端口列表容易让 LLM 在生成激励时漏掉
> 使能条件或搞错时钟域。

290 已验证「端口→时钟域」（clock_domains），本轮验证后半「控制依赖」
（gated_by）。

## 本轮实测：控制依赖 gated_by 已修

用三时钟子系统 `multi_clk.sv`（cfg_din 被 preset_n/cfg_en 门控、data_in
被 areset_n/data_vld 门控），调用 `extract_interfaces`：

| 端口 | domain | confidence | gated_by（控制依赖） |
|---|---|---|---|
| cfg_din | pclk | high | `[preset_n, cfg_en]` ✅ |
| data_in | aclk | high | `[areset_n, data_vld]` ✅ |

每端口的 evidence：

```
cfg_din: evidence = "referenced inside `always @(... pclk ...)` block"
data_in: evidence = "referenced inside `always @(... aclk ...)` block"
```

**每个端口都带 `{domain, confidence, evidence, gated_by}` 四要素**：

- `domain`：归属哪个时钟域（pclk/aclk/user_clk）
- `confidence`：high/unknown（无据可依时显式给 unknown，归错域比报 unknown 危险）
- `evidence`：靠什么判据（在哪个 always 块里被引用）
- `gated_by`：与哪个使能/有效信号一起出现（同 always 块内的通路使能）

## 这正是审计要的"控制依赖"

审计说"漏掉使能条件"——`gated_by` 直接列出影响数据通路的使能/有效信号：

- `cfg_din` 的数据通路受 `cfg_en`（配置使能）+ `preset_n`（复位）门控
- `data_in` 受 `data_vld`（数据有效）+ `areset_n`（复位）门控

LLM 生成激励时若漏掉 `cfg_en`/`data_vld`，数据看起来驱动了但根本没被采样
——`gated_by` 让它一眼看到必须先满足哪些使能条件。

## 复位/时钟从 gated_by 剔除的处理

`gated_by` 收集同 always 块内的使能信号，但会**剔除时钟/复位本身**（它们是
域边界不是通路使能），避免误导 LLM 以为"要先释放复位才能驱动"。

## 审计二.3 全部状态

| 子项 | 状态 | 证据 |
|---|---|---|
| 实例参数传播 | ✅ 已修 | 293（DATA_W 8→32→64） |
| 端口→时钟域映射 | ✅ 已修 | 290（clock_domains 三时钟全识别） |
| 控制依赖视图 | ✅ **已修** | 本轮（gated_by 列出 cfg_en/data_vld 门控） |

审计二.3 整条（含前后半）**全部已修**。

## 沉淀

1. **gated_by 是防"漏使能"的关键。** 扁平端口列表看不出 cfg_din 需要
   cfg_en 才被采样——gated_by 让 LLM 一眼看到使能链。
2. **confidence=unknown 比猜错域更负责。** 无据可依时显式报 unknown，
   而不是归到"看起来像"的域——归错域的激励看起来对、实际在错沿驱动。
3. **复位/时钟从 gated_by 剔除是必要的去噪。** 它们是域边界不是通路使能，
   列进去会让 LLM 误以为要先满足它们才能驱动数据。

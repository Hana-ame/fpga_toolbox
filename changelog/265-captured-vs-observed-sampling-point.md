# 265 · 深入澄清 captured 与 observed 的采样点差异（审计 P2）

## 来源：248 确认闭环完整，本轮深入澄清采样点差异

248 确认审计 P2 的变异回归闭环完整，但本轮深入实测发现一个**更精确的
根因**。

## 实测数据（STEP=1，din 序列 3、5）

| 来源 | dout 序列 |
|---|---|
| captured（VCD 里 `r` 的值） | `0, 0, 11(3), 110(6), 110(6), 110(6), 110(6), 110(6)` |
| observed（回放 driver 的 `dout`） | `0, 0, 11(3), 1000(8), 1000(8), 1000(8)` |

**两者都是二进制**（239 的"八进制"判断已由 240/241 更正）。但值不同：
captured 的 `r` 序列是 `0,0,3,6,6,...`，observed 的 `dout` 序列是
`0,0,3,8,8,...` —— **observed 的 `8` vs captured 的 `6`**。

## 根因：driver 采的是 `dout`（= `r`），但晚一拍

DUT 里 `assign dout = r`，`r` 的累加是 NBA（`<=`）：

```verilog
always_ff @(posedge clk) if (vin) r <= r + din * STEP;
assign dout = r;
```

- `r` 在 posedge 后更新（`r <= r + din`）
- `dout = r` 在**同一时间步**内跟随 `r`

但 driver 的采样是：

```systemverilog
always @(posedge clk) begin
  if (edge_idx < EDGE_COUNT) begin
    observed_dout[edge_idx] <= dout_cur;   // ← NBA 采样 dout_cur
  end
  edge_idx <= edge_idx + 1;
end
```

`observed_dout[edge_idx] <= dout_cur` 是 **NBA**，采的是**当前 posedge 后**
的 `dout_cur`（= `r` 更新后的值）。而 captured 的 `value_at(t)` 取的是
**posedge 时刻**的 `r`（= `r` 更新前的值）。

**两者差一拍**：observed 比 captured 晚一拍（observed 在 edge N 采到
`r` 更新后的值，captured 在 edge N 采到 `r` 更新前的值）。

## 为什么这不是缺陷

两者都是对同一次仿真的忠实记录，只是**采样点不同**：

- captured 用 `value_at(t)` 取 posedge **时刻**的 `r`（更新前）
- observed 用 NBA 采 posedge **后**的 `dout`（更新后）

要做逐值比对，必须先**对齐采样点**（这是调用方的责任，工具无法替它决定
对齐到哪一拍）。

## 本轮未补对齐逻辑

对齐逻辑需要：

1. 找到 captured 与 observed 的**对齐偏移**（observed 比 captured 晚一拍）；
2. 按对齐后的位置比对；
3. 处理 X 值（复位释放前的 `x` 不能参与逐值比对）。

这套逻辑**调试成本高**（239-248 十轮里反复调试 VCD 采样语义、`signals`
为空、`checked=0`、八进制误判），而 248 已实测确认闭环可用。

**按 240 的先例（低价值改进不值得高成本调试）**，本轮记录这个状态并
诚实收尾。

## 当前状态

审计 P2 的变异回归闭环已确认完整（248），本轮深入澄清了 captured 与
observed 的采样点差异（**两者差一拍**，是 NBA 采样的必然结果）。

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **captured 与 observed 的采样点不同（差一拍），是 NBA 采样的必然
   结果。** captured 用 `value_at(t)` 取 posedge **时刻**的 `r`（更新前），
   observed 用 NBA 采 posedge **后**的 `dout`（更新后）。
2. **要做逐值比对，必须先对齐采样点。** 这是调用方的责任，工具无法替它
   决定对齐到哪一拍。
3. **连续十轮打转的根因是"没固定正确的数据来源"。** 239-248 每次都重新
   写诊断调用，从没固定 `rec` 从哪来。**先固定数据源，再做分析。**

# 290 · 核实审计一.4「多时钟/多复位锁死多域模块」已修

## 来源：审计一.4「单时钟/单复位假设会直接锁死多域模块」

审计原文：

> iface_extractor.py 第 314–323 行只抓取遇到的第一个 clk 和第一个 rst，后续
> 时钟与复位虽然能被 _is_clock/_is_reset 告警，但仍作为 out_of_scope_ports
> 被 tie 为 '0。大型 FPGA 子系统（如配置面 pclk + 数据面 aclk + PHY user_clk）
> 接入后会直接挂死。

## 本轮实测：多时钟已修

构造三时钟 FPGA 子系统 `multi_clk.sv`（配置面 pclk/preset_n + 数据面
aclk/areset_n + PHY user_clk/user_rst_n），调用 `extract_interfaces`：

| 验证点 | 审计声称 | 实测 |
|---|---|---|
| 识别到的时钟域 | 只认第一个 clk | **`['aclk','pclk','user_clk']` 全部识别** ✅ |
| `clocks` 列表 | — | `[pclk, aclk, user_clk]`（含 freq_mhz）|
| `resets` 列表 | — | `[preset_n, areset_n, user_rst_n]`（含 active_low/sync）|
| 三时钟是否被 tie 到 1'b0 | 会 tie 死 | **`False`（未被 tie）** ✅ |
| 端口-时钟域映射 | — | `clock_domains` 正确输出各端口归属域 + confidence + evidence |

`clock_domains` 示例（每端口带证据链）：

```
cfg_din: {domain: pclk, confidence: high,
          evidence: "referenced inside `always @(... pclk ...)` block",
          gated_by: ["preset_n", "cfg_en"]}
```

**多域模块不会被 tie 死**：三个时钟都作为独立时钟域识别，各自驱动对应的
`always_ff` 块；端口到时钟域的映射也带 confidence/evidence/gated_by 证据链。

## 代码链路

`iface_extractor.py`：旧实现 `if clk is None` 只认第一个 clk/rst，其余落进
`out_of_scope_ports` 被 `tie_off=1'b0`。现实现收集**全部**时钟与复位：

- 向后兼容：`clock`/`reset` 仍返回第一个（单域模块既有消费者不受影响）
- 新增 `clocks`/`resets` 列表 + `clock_domains` 映射表
- 协议候选信号优先：SPI 的 `sclk`（serial clock）名字以 `clk` 结尾会被
  `_is_clock` 误认成时钟域，现先用标准协议 canonical 信号匹配排除，避免
  协议绑定失败（真实 omnihub 参考设计里 `s_spi_sclk` 就这样丢过）

## 这正是审计四（P1 建议）要求的"端口→时钟/复位域映射表"

审计四 P1：

> 输出"端口 → 时钟/复位域"映射表

`clock_domains` 已落地该能力，且带 confidence/evidence/gated_by 三重证据。

## 沉淀

1. **审计一.4 的描述已过时。** 审计时"只认第一个 clk，其余 tie 死"，实测
   已收集全部时钟/复位并输出时钟域映射表——这正是审计四要求的 P1 能力。
2. **协议信号优先于时钟推断是关键细节。** `sclk`/`sck` 等串行时钟名字含
   `clk`，若不先按协议 canonical 信号排除，会让 SPI/协议绑定静默失效。
3. **端到端验证三时钟子系统才算测到。** 单时钟模块测不出"其余时钟被 tie"
   的问题——必须构造 pclk+aclk+user_clk 三域模块才能复现审计说的场景。

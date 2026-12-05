# 303 · 核实审计三.1 后半「多接口 DUT 其余端口悬空」对 emit_testbench 成立

## 来源：审计三.1 后半

审计原文：

> 多接口 DUT 只驱动一个接口，其余端口用 lint_off PINMISSING 悬空（W056）

302 验证了前半（Master 被拒）。本轮验证后半（多接口悬空）——确认对
`emit_testbench` **成立**。

## 本轮实测：APB 端口完全未连接

构造双接口 DUT `multi_if_dut`（APB 配置面 psel/penable/pwrite/paddr/pwdata/
pready/prdata + AXI-Stream 输入 s_axis_*），调用
`emit_testbench(protocol=axi4_stream)`：

生成的 `dut` 例化：

```verilog
  // 显式连接覆盖不到会触发 PINMISSING，故显式关闭。
  /* verilator lint_off PINMISSING */
  multi_if_dut dut (
    .pclk(pclk), .preset_n(preset_n),
    .s_axis_tdata(s_axis_tdata),
    .s_axis_tvalid(s_axis_tvalid),
    .s_axis_tready(s_axis_tready), .aclk(aclk), .areset_n(areset_n)
  );
```

**APB 的 7 个端口（psel/penable/pwrite/paddr/pwdata/pready/prdata）完全未
连接**，且用 `verilator lint_off PINMISSING` 显式关闭悬空告警。

## 实测确认

| 验证点 | 结果 |
|---|---|
| 流接口（s_axis_*）驱动 | ✅ |
| APB 端口连接 | ❌ **完全未连**（psel/pwdata 等零引用）|
| 悬空告警 | `lint_off PINMISSING` 显式关闭 |

**审计三.1 后半对 emit_testbench 成立**——只驱动声明的协议（axi4_stream），
其余接口（APB）悬空。

## 这是单协议模板的结构性边界

`emit_testbench` 为**单一协议**生成自检 TB——它只认 `protocol=axi4_stream`
对应的接口，其余接口不在它的模板范围里，于是悬空 + 关 PINMISSING 让编译过。

这与 `emit_harness` 形成对比（295：多接口零悬空 unmodeled=0）。审计三.1
说的"结构性限制"对 emit_testbench 成立，但对 emit_harness 不成立。

## 两个工具分工（与 302 一致）

| 工具 | 多接口处理 | 悬空 |
|---|---|---|
| `emit_testbench` | 只驱动声明的单协议，其余悬空 | ⚠️ 成立（本轮）|
| `emit_harness` | 机械绑定每个接口 | ✅ 零悬空（295）|

需多接口并存测试用 emit_harness；emit_testbench 适合单一协议的合规自检。

## 审计三.1 完整状态

| 限制 | 工具 | 状态 |
|---|---|---|
| 固定 Slave，Master 被拒 | emit_testbench | ⚠️ 确认成立（302）|
| **多接口其余端口悬空** | emit_testbench | ⚠️ **确认成立（本轮）**|
| 固定 Slave，Master 被拒 | emit_harness | ✅ 已修（298）|
| 多接口其余端口悬空 | emit_harness | ✅ 已修（295）|

**审计三.1 对 emit_testbench 两条都成立（结构性边界）；对 emit_harness
两条都已修。**

## 沉淀

1. **单协议模板必然只驱动一个接口。** emit_testbench 按单一 protocol 生成
   TB，其余接口不在模板范围——悬空是结构性边界，不是漏实现。
2. **lint_off PINMISSING 是让编译过的手段，但掩盖了悬空。** 编译过了不等于
   端口被驱动——APB 悬空时 DUT 的配置逻辑根本不会工作。
3. **多接口需求由 emit_harness 承担。** emit_testbench 适合单协议合规自检，
   多接口并存用 emit_harness（零悬空）——审计把两者混为一谈，实测要分开。
4. **连续三轮验证 emit_testbench vs emit_harness 的边界。** 302（Master）、
   本轮（多接口悬空）、295/298（emit_harness 已修）——把审计的"结构性限制"
   逐条对应到具体工具，才能确认哪些是真缺陷、哪些是设计边界。

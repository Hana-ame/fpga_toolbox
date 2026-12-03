# 190 · `multi_port` 夹具接入 `clock_domains` 按接口分域驱动与监测

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 2.2 项**。

## 问题与根因

`fpga_toolbox/emitters/multi_port.py` 在生成标准总线驱动（`_drive_block`）、AXI-Stream 驱动（`_axis_drive_block`）、通用接口驱动（`_generic_drive_block`）以及 `HARNESS_TXN` 监视器时，全部硬编码使用 `plan.clocks[0]`。在多时钟域切面（如配置面 `clk_cfg` + 数据面 `clk_data`）中，会导致跨时钟域错误同步和异步采样毛刺。

## 修改内容

1. **`fpga_toolbox/emitters/multi_port.py`**：
   - `HarnessPlan` 新增 `clock_domains` 字段（从 `module["clock_domains"]` 读取）。
   - 新增 `_iface_clock(iface, plan)`，基于接口内所有绑定端口在 `clock_domains` 中的所属域投票确定该接口的时钟端口，仅在无有效证据时回退到 `plan.clocks[0]`。
   - 在 `plan_harness` 中为每个接口记录 `clock_domain`，并将 `_iface_clock(iface, plan)` 接入 `_drive_block`、`_axis_drive_block`、`_generic_drive_block` 以及事务监视器的 `always @(posedge <clk>)`。

## 验证

- `tests/test_review_183_fixes.py::test_2_2_2_3_2_4_3_1_3_3_multi_port_harness_fixes`：验证双时钟模块中 `m_axis` 绑定到 `clk_data`、`m_apb` 绑定到 `clk_cfg`，各自监视器与驱动均在对应时钟沿触发。

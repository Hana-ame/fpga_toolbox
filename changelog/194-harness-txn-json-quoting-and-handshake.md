# 194 · 修复 `HARNESS_TXN` JSON 引号与完整握手触发条件

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 3.1 项**。

## 问题与根因

`fpga_toolbox/emitters/multi_port.py` 的事务监视器存在两处实际 Bug：
1. `$display` 输出未加引号的 `"data":%0h`，当数据包含十六进制字母 `a-f`（如 `deadbeef`）或 `x`/`z` 时产出非法 JSON，被 `parse_harness_transactions` 静默丢弃。
2. 监视器仅检查单个信号（如 `tvalid === 1'b1` 或 `pready === 1'b1`），在反压等待（`tvalid && !tready`）或空闲周期（`!psel && pready`）会重复误记大量假事务。

## 修改内容

1. **`fpga_toolbox/emitters/multi_port.py`**：
   - 新增 `_handshake_cond(iface, plan)`，按协议生成完整的 4-state 安全握手条件：`axi4_stream` 检查 `tvalid && tready`、`apb` 检查 `psel && penable && pready`、`axi4_lite`/`axi4` 检查 `wvalid && wready` / `rvalid && rready`、`wishbone` 检查 `wb_cyc && wb_stb && wb_ack`、`ahb_lite` 检查 `hsel && hready(out)`、`handshake` 检查 `valid && ready`。
   - `$display` 改为输出带双引号的 `"data":"%0h"`。
   - `parse_harness_transactions` 自动兼容字符串十六进制与旧版整数格式：纯十六进制字符串转为 `int` 并保留 `data_hex`，含 `x`/`z` 时保留原串并标记 `has_unknown: True`，不再静默丢弃事务；`compare_transactions` 同步支持整数与十六进制字符串等价比对。

## 验证

- `tests/test_review_183_fixes.py::test_2_2_2_3_2_4_3_1_3_3_multi_port_harness_fixes`：验证 `deadbeef`、`00xx` 解析不丢包，且监视器生成完整握手条件。
- `tests/test_multi_port_harness.py` 全量通过。

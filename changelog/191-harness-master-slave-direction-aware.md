# 191 · `multi_port` 标准总线驱动器方向感知（支持 DUT=Master）

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 2.3 项**。

## 问题与根因

`fpga_toolbox/emitters/multi_port.py` 中 `_drive_block` 与 `_axis_drive_block` 此前未检查端口方向 `_dir_of`，直接向 `tvalid`/`tdata`/`psel`/`awvalid` 赋值。当分段测试的 DUT 作为总线 Master（如 DMA 引擎的 `m_axi_*` 或流处理输出 `m_axis_*`）时，harness 会驱动 DUT 的 `output` 端口，引发仿真编译报错或多驱动冲突。

## 修改内容

1. **`fpga_toolbox/emitters/multi_port.py`**：
   - `_axis_drive_block` 检查 `tvalid` 方向：当 `_dir_of(plan, tv) == "output"`（DUT=Master）时，自动切换为 AXI-Stream Sink Responder，仅驱动 `tready`（且仅在其为 DUT input 时），绝不驱动 `tvalid`/`tdata`。
   - `_drive_block` 检查总线请求信号（`psel`/`awvalid`/`arvalid`/`wb_cyc`/`hsel`）方向或 SV interface 的 `master` modport：当 DUT=Master 时，自动生成 Bus Slave Responder，仅在 DUT input 侧响应 `pready`/`awready`/`wready`/`bvalid`/`rvalid`/`prdata`/`rdata`，绝不驱动 DUT output 端口。

## 验证

- `tests/test_review_183_fixes.py::test_2_2_2_3_2_4_3_1_3_3_multi_port_harness_fixes`：验证同时含 `m_axis_*` 和 `m_apb_*`（均为 Master 输出）的 DUT 生成的 harness 中不含 `h_m_axis_tvalid <=` 和 `h_m_psel <=`，并正确驱动 `h_m_axis_tready` 与 `h_m_pready`。

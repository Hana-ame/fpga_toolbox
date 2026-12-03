# 195 · `trace_replay` 全面升级（NBA / 输出比对 / 握手反压 / 流式向量 / 多时钟 / FST）

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 3.2 项**。

## 问题与根因

`fpga_toolbox/trace_replay.py` 此前存在五项工程短板：
1. 在 `always @(posedge clk)` 中使用阻塞赋值 `=` 驱动 DUT 输入，违反 `tb_linter` C1 规则并可能产生零延迟竞争；
2. `observed_<name>[edge_idx]` 采样数组在 `$finish` 前从未打印或导出，无法自动化比对回放结果；
3. 随机反压注入时 `case (edge_idx)` 仍无条件推进，缺少基于上游 `ready` 的握手感知暂停；
4. 全部拍数硬编码展开进 `case (edge_idx)`，大波形（数万拍）会导致生成文件与编译内存爆炸；
5. 仅支持单时钟与 `.vcd`/`.vcd.gz`，不支持 `.fst` 与多时钟捕获。

## 修改内容

1. **`fpga_toolbox/trace_replay.py`**：
   - 将激励驱动、反压驱动与输出采样全部改为非阻塞赋值 `<=`（消除 C1 竞争）。
   - `$finish` 前循环打印 `TRACE_OBSERVED {"edge":...,"sig":...,"val":...}`，并新增 `parse_replay_observed` 与 `compare_replay_observed` 提供 Python 侧逐拍比对。
   - 新增 `backpressure_pause_signal`（`pause_signal`）：仅在指定握手就绪信号为高时推进 `edge_idx`，反压期间保持当前输入拍。
   - 新增 `streaming` 模式与 `write_streaming_vectors`（`edge_count > 2000` 自动启用或显式开启），生成 `.vec` 向量文件并用 `$fopen`/`$fscanf` 流式读取。
   - 新增 `find_multi_clock_edges` 与 `clocks` 参数支持多时钟捕获与次级时钟翻转；`parse_vcd_traces` 支持 `.fst` 经 `fst2vcd` 透明转换（缺 `fst2vcd` 时返回清晰错误提示）。
2. **`fpga_toolbox/registry.py`** 与 **`tests/test_trace_replay.py`**：同步 schema 并更新反压测试断言以匹配 NBA `<=`。

## 验证

- `tests/test_review_183_fixes.py::test_3_2_trace_replay_nba_export_pause_streaming_multiclock_fst` 与 `tests/test_trace_replay.py` 全量通过。

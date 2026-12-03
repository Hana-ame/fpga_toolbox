# 196 · `emit_harness` 支持声明式多阶段编排 `phases`

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 3.3 项**。

## 问题与根因

`fpga_toolbox/emitters/multi_port.py` 此前将所有接口驱动放入同一个 `fork ... join` 并发块中，无法表达真实分段测试中常见的分阶段协同场景（例如先通过 APB/AXI-Lite 完成寄存器配置，再并发启动数据流与 Master Responder，最后读取状态寄存器）。

## 修改内容

1. **`fpga_toolbox/emitters/multi_port.py`**：
   - `HarnessPlan`、`plan_harness`、`tool_emit_harness` 新增可选参数 `phases: Optional[List[Dict[str, Any]]] = None`。
   - 每个阶段支持 `name`、`interfaces`（按 `iface_id`/`group`/`protocol` 匹配）、`parallel`（默认 `True` 使用 `fork/join`，`False` 顺序执行）与 `wait_cycles`（阶段结束后等待主时钟拍数）。
   - 未显式分配到任何阶段的剩余接口自动归入末尾兜底阶段，确保无接口被静默遗漏；未传 `phases` 时保持原有单 `fork/join` 默认行为完全兼容。
2. **`fpga_toolbox/registry.py`**：在 `emit_harness` schema 中暴露 `phases` 参数。

## 验证

- `tests/test_review_183_fixes.py::test_2_2_2_3_2_4_3_1_3_3_multi_port_harness_fixes`：验证 `config` 阶段（顺序 + `wait_cycles=2`）在 `stream` 阶段之前按序生成。

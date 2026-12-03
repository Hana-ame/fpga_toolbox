# 193 · 注册 `compare_harness_transactions` MCP 工具（第 32 个原子工具）

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 2.5 项**。

## 问题与根因

`parse_harness_transactions` 与 `compare_transactions` 此前仅作为 `fpga_toolbox/emitters/multi_port.py` 中的 Python 函数存在，未在 `registry.py` 中注册为 MCP 工具，导致 LLM Agent 在调用 `emit_harness` + `run_sim` 后无法通过工具调用直接解析并比对 `HARNESS_TXN` 事务日志。

## 修改内容

1. **`fpga_toolbox/emitters/multi_port.py`**：新增 `tool_compare_harness_transactions(actual_log, actual_txns, expected_txns, keys)`，支持从原始仿真日志自动解析事务，并可选与 golden model 期望事务列表执行逐条比对。
2. **`fpga_toolbox/registry.py`**：注册 `compare_harness_transactions` 为第 32 个 MCP 原子工具，满足 Layer 1 schema↔signature 精确双射。
3. **文档同步**：同步更新 `README.md`、`docs/FEATURES.md`、`fpga_toolbox/_data/FEATURES.md`、`docs/USER_MANUAL.md` 中的工具计数（31 → 32）与工具说明，并重新生成 HTML 文档。

## 验证

- `tests/test_review_183_fixes.py::test_2_5_mcp_tool_compare_harness_transactions`：通过 `registry.call_tool("compare_harness_transactions", ...)` 验证纯解析模式、比对通过模式与缺参报错分支。
- `scripts/verify_invariants.py --fast` Layer 1（32/32 双射）与 Layer 5（文档同步）全部通过。

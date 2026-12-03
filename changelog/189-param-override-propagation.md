# 189 · 实例参数覆盖 `param_overrides` 全链路传播

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 2.1 项**。

## 问题与根因

`repo_indexer.py` 虽已采集 `instantiation_params`，但 `extract_interfaces`、`emit_harness` 与 `trace_replay` 均不接收参数覆盖。同一参数化子模块（如默认 `DATA_W=8`、父模块例化为 `DATA_W=64`）在接口提取与夹具生成时始终退回默认值，导致端口位宽与真实场景不符。

## 修改内容

1. **`fpga_toolbox/iface_extractor.py`**：
   - 新增 `_apply_param_overrides(mod, param_overrides)`（通过 `dataclasses.replace` 兼容冻结 dataclass），合并覆盖参数并使用 `eval_int_expr` 重新求值所有带 `width_expr` 端口的实际位宽。
   - `tool_extract_interfaces` 新增 `param_overrides: Optional[Dict[str, Any]] = None`，并在模块结果中记录 `applied_param_overrides`。
2. **`fpga_toolbox/emitters/multi_port.py`**：
   - `HarnessPlan`、`plan_harness`、`tool_emit_harness` 新增 `param_overrides`；透传给 `tool_extract_interfaces`，并在 `render_harness` 中输出 `{mod} #(.P(V)) dut (` 参数化例化。
3. **`fpga_toolbox/trace_replay.py`**：
   - `render_replay_driver` 与 `tool_trace_replay` 新增 `param_overrides`，输出 `{dut} #(.P(V)) u_dut (`。
4. **`fpga_toolbox/registry.py`**：在 `extract_interfaces`、`emit_harness`、`trace_replay` schema 中同步添加 `param_overrides`。

## 验证

- `tests/test_review_183_fixes.py::test_2_1_param_override_propagation` 与 `test_3_2_trace_replay_nba_export_pause_streaming_multiclock_fst`：验证默认 8-bit 端口在 `param_overrides={"DATA_W": 64}` 下正确重算为 64-bit，且 harness 与 replay TB 均生成 `#(.DATA_W(64))` 例化。

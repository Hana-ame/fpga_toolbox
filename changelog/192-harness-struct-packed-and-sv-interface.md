# 192 · 修复 `struct packed` 端口位宽退化与 SV `interface` 任务名错配

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 2.4 项**。

## 问题与根因

1. `extract_interfaces` 虽已通过 `struct_ports` 展开 `struct packed` 端口总位宽，但 `plan_harness` 未读取 `struct_ports`，导致 `width == 0` 的结构体端口在 `_decl()` 中退化为 1-bit `logic`。
2. 对 SV `interface` 端口，`plan_harness` 同时生成 `kind="standard"` 与 `kind="sv_interface"` 两条记录；`render_harness` 在生成 task 时跳过了 `standard` 条目，但 `harness_run()` 仍遍历 `kind in ("standard", "generic")` 拼任务名，存在任务名错配或遗漏风险。

## 修改内容

1. **`fpga_toolbox/emitters/multi_port.py`**：
   - `PortBinding` 新增 `struct_type` 字段；`plan_harness` 读取 `module["struct_ports"]`，在 `width <= 0` 时回填 `total_width` 并保留 `struct_type`，`_decl()` 输出精确位宽声明与结构体类型注释。
   - `render_harness` 在发出每个驱动 task 时实时收集实际生成的 `_emitted_tasks`，`harness_run()` 直接调用 `_emitted_tasks`，彻底消除 `standard` 与 `sv_interface` 双条目导致的任务名不一致；同时事务监视器 `_txn_ifaces` 纳入 `sv_interface` 并跳过被其遮蔽的 `standard` 条目，并移除了不再使用的死代码 `_run_call`。

## 验证

- `tests/test_review_183_fixes.py::test_2_2_2_3_2_4_3_1_3_3_multi_port_harness_fixes`：验证 `req_pkt`（`types_pkg::req_t`，48-bit）生成 `logic [47:0] h_req_pkt;  // packed struct types_pkg::req_t (48b)`。
- `tests/test_multi_port_harness.py::test_sv_interface_port_is_instantiated_and_driven` 全量通过。

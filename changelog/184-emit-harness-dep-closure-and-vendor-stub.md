# 184 · `emit_harness` 补全依赖闭包、`-I` 包含目录与 `vendor_stub`

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 1.1 项**。

## 问题与根因

`fpga_toolbox/emitters/multi_port.py` 中的 `tool_emit_harness` 此前仅收集 `rtl_file`、可选 `filelist` 与同目录 `<interface_type>.sv`，既不调用 `tool_resolve_deps` 做多文件传递依赖闭包，也不自动传递 `-I` include 目录、`-D` 宏定义，也未剔除 `.vh`/`.svh` 头文件，且不支持 `stub_unresolved=True` 触发 `vendor_stub`。真实大项目中，任何包含子模块、`package` 或厂商原语的切面模块都会在 `run_<mod>_harness.sh` 编译阶段直接失败。

## 修改内容

1. **`fpga_toolbox/emitters/multi_port.py`**：
   - 新增 `_guess_project_root(rtl_path)` 向上推断工程根（优先 `.git`，上限 4 层）。
   - `tool_emit_harness` 新增参数 `include_deps: bool = True`、`stub_unresolved: bool = False`、`project_root: Optional[str] = None`。
   - 启用 `include_deps` 时自动调用 `tool_resolve_deps(target_module=mname, project_root=..., stub_unresolved=stub_unresolved, stub_dir=str(od / "stubs"))`，将非头文件 RTL 与生成的 stub 文件按依赖顺序写入 `run_<mod>_harness.sh`，并排除 `.vh`/`.svh` 避免将其当作独立编译单元。
   - 自动汇总 `filelist` 与依赖闭包中 `header_files` 的父目录生成 `-I "<dir>"`，并将 `ProjectContext.defines` 转为 `-D<macro>` 注入 `verilator` 与 `iverilog` 脚本。
   - 返回体新增 `resolved_deps`、`include_dirs`、`stubbed_modules` 字段。
2. **`fpga_toolbox/registry.py`**：同步更新 `emit_harness` 的 MCP `inputSchema`。

## 验证

- `tests/test_review_183_fixes.py::test_1_1_emit_harness_dep_closure_incdir_and_vhdl`（零 EDA 环境静态验证）：确认生成的脚本包含 `-I .../inc`、`-DSIM_MODE=1`、`leaf.sv`，且未将 `defs.svh` 作为编译单元传入。
- `tests/test_multi_port_harness.py` 全量通过。

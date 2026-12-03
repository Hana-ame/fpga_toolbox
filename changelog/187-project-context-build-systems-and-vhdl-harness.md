# 187 · `ProjectContext` 支持 `.xpr`/`.bd`/`.qsf`/`.core` 与 `emit_harness` VHDL 混合语言感知

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 1.4 项**。

## 问题与根因

1. `fpga_toolbox/project_context.py` 此前仅支持 `.f`/`.lst` filelist，无法直接读取真实大项目中常见的 Vivado `.xpr`/`.bd`、Intel Quartus `.qsf` 与 FuseSoC `.core`。
2. `emit_harness` 在解析依赖闭包时未区分 `.vhd`/`.vhdl` 文件，将其混入 Verilog 编译列表会导致 `verilator`/`iverilog` 报错且缺乏针对性提示。

## 修改内容

1. **`fpga_toolbox/project_context.py`**：
   - 新增 `ProjectContext.from_vivado_xpr`（解析 XML `<File Path="$PPRDIR/...">`、`IncludeDirs`、`VerilogDefines`）。
   - 新增 `ProjectContext.from_vivado_bd`（解析 JSON Block Design 组件 VLNV 并记录封装/打桩提示）。
   - 新增 `ProjectContext.from_quartus_qsf`（解析 `VERILOG_FILE`/`SYSTEMVERILOG_FILE`/`VHDL_FILE`/`SEARCH_PATH`/`VERILOG_MACRO`）。
   - 新增 `ProjectContext.from_fusesoc_core`（解析 CAPI2 YAML `filesets` 中的 RTL 与 `is_include_file`）。
   - `ProjectContext.from_filelist` 按扩展名自动分发到上述解析器，使所有接收 `filelist` 的工具透明支持主流工程格式。
2. **`fpga_toolbox/emitters/multi_port.py`**：
   - `tool_emit_harness` 将依赖闭包和 filelist 中的 `.vhd`/`.vhdl` 分流到 `vhdl_deps`（避免误传给纯 Verilog 编译命令），并追加明确的混合语言 `W120` 告警提示使用 `stub_unresolved=True` 或混合语言仿真器。

## 验证

- `tests/test_review_183_fixes.py::test_1_4_project_context_build_systems` 与 `test_1_1_emit_harness_dep_closure_incdir_and_vhdl` 通过。
- `tests/test_project_context.py` 全量通过。

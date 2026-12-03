# 185 · `index_repo` 支持 `filelist` / `defines` / `inc_dirs` 编译上下文

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 1.2 项**。

## 问题与根因

`fpga_toolbox/repo_indexer.py` 的 `tool_index_repo` 以及 `registry.py` 的 `index_repo` schema 此前仅接受单个 `project_root` 参数，无法传递工程的 `.f` filelist、`-D` 宏定义或 `-I` include 目录。真实大项目中大量使用 `` `ifdef SIMULATION `` / `` `ifdef FPGA `` 控制模块例化与端口，缺乏编译上下文会导致索引结果与真实编译分支脱节。

## 修改内容

1. **`fpga_toolbox/repo_indexer.py`**：
   - 新增 `_build_index_context(filelist, defines, inc_dirs)`，将 `ProjectContext.try_from_filelist(filelist)` 与显式传入的 `defines`、`inc_dirs` 合并为统一 `ProjectContext`。
   - `tool_index_repo` 新增可选参数 `filelist`、`defines`、`inc_dirs`，解析每个 `.v`/`.sv` 时透传 `project_ctx=_ctx` 给 `parse_sv_file`。
   - 返回体回显 `project_context` 摘要，并将 filelist 解析告警以 `W101` 诊断透传。
2. **`fpga_toolbox/registry.py`**：在 `index_repo` 的 `inputSchema` 中补充 `filelist`、`defines`、`inc_dirs` 属性。

## 验证

- `tests/test_review_183_fixes.py::test_1_2_and_1_5_index_repo_context_and_persistent_cache`：验证 `filelist` 中的 `+define+FPGA_BUILD=1` 与显式 `defines=["EXTRA_DEF"]` 均生效并回显在 `data.project_context.defines` 中。

# 188 · `repo_indexer` 持久化磁盘增量索引缓存

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 1.5 项**。

## 问题与根因

`fpga_toolbox/repo_indexer.py` 在每次 `tool_index_repo` 结束时都会调用 `clear_slang_ast_cache()`，没有任何跨进程/跨调用的持久化索引缓存。在包含上千个 RTL 文件的大型仓库中，LLM 多轮交互时重复索引会造成显著延迟。

## 修改内容

1. **`fpga_toolbox/repo_indexer.py`**：
   - 新增 `_compute_repo_fingerprint(root, rtl_files, vhdl_files, ctx_sig)`，记录每个 RTL/VHDL 文件的 `(mtime_ns, size, sha256[:16])` 以及编译上下文签名（`filelist`/`defines`/`inc_dirs`）。
   - `tool_index_repo` 新增可选参数 `use_cache: bool = False` 与 `cache_path: Optional[str] = None`（默认 `<project_root>/.fpga_toolbox_index_cache.json`）。
   - 开启 `use_cache=True` 且指纹完全一致时直接命中磁盘缓存返回（`data.cache_hit = True`）；任意文件新增、删除、修改或编译上下文变化时自动失效并重建缓存（`data.cache_hit = False`）。
2. **`fpga_toolbox/registry.py`**：在 `index_repo` schema 中暴露 `use_cache` 与 `cache_path`。

## 验证

- `tests/test_review_183_fixes.py::test_1_2_and_1_5_index_repo_context_and_persistent_cache`：验证首次未命中写盘、二次命中 `cache_hit=True`、修改 RTL 后自动失效重建 `cache_hit=False`。

# 328 · 代码审查 P0/P1 集中修复：shell 反斜杠注入、slang 循环崩溃、MCP stdout 竞态与边界校验

## 来源：独立代码审查（3 P0 + 4 P1）

对全仓（78 模块 / 31 测试套件）做静态审计与 PoC 复现，集中修复以下 7 项高优先级缺陷，
不改公共工具签名与现有契约。

## 修复清单

### P0（安全、崩溃、并发竞态）

1. **生成 Bash 脚本反斜杠闭合双引号注入**（`fpga_toolbox/emitters/multi_port.py`）
   - **根因**：`+define+` 与路径拼接进 `-D"..."` / `-I "..."` 时手写 `.replace('"', '\"')`
     未先转义反斜杠 `\`。实测 `+define+EVIL=\"; echo INJECTED_OK; #` 生成
     `-D"EVIL=\\"; echo INJECTED_OK; #"`，在 bash 中提前闭合双引号并执行任意命令。
   - **修法**：所有双引号内插值（`defines`、`deps`、`inc_dirs` 及兜底分支）统一按 POSIX
     双引号规则先转义 `\`，再转义 `"`、`$`、`` ` `` 并压平换行；同时将 filelist 与依赖解析
     失败的两处 `except Exception: pass` 升级为写入 `notes` 可见告警，消除静默降级。

2. **`slang_instantiation_targets` 全失败时 `UnboundLocalError` 与重复子进程**（`fpga_toolbox/core/slang_backend.py`）
   - **根因**：`for cmd in attempts:` 内定义 `tree`/`targets`/`_walk` 但缺少 `break`，且
     `_walk(tree)` 被缩进放在循环外。两次尝试均失败时直接抛出 `UnboundLocalError` 而非按
     契约返回 `None`；attempt 1 成功时也会白跑一次 attempt 2。
   - **修法**：循环前初始化 `targets: Optional[List[str]] = None`；解析成功后复用同文件
     `_iter_cst_nodes(tree, "HierarchyInstantiation")` 提取结果并立即 `break`，同时消除循环内
     闭包（`B023`）。

3. **MCP HTTP 并发 `_call_tool` 竞态破坏 `sys.stdout`**（`fpga_toolbox/mcp_server.py`）
   - **根因**：`real_stdout = sys.stdout` 在 `with self._stdout_lock:` 之外捕获。并发时线程 B
     会在线程 A 持锁替换 `sys.stdout = trap_A` 期间把 `trap_A` 存成自己的 `real_stdout`，
     结束时把废弃的 `StringIO` 写回进程全局 `sys.stdout`。
   - **修法**：将 `real_stdout = sys.stdout` 移入 `with self._stdout_lock:` 内部；同时在
     `serve_http()` 的 `self.rfile.read(length)` 外捕获 `TimeoutError`，返回干净 HTTP 408。

### P1（边界校验、转义与非 Git 归档可测性）

4. **`_doc_safe` 双重转义三引号**（`fpga_toolbox/emitters/cocotb_harness.py`）
   - 先替换 `"""` 再替换 `"` 会把 `a"""b` 编成 `a\\"\\"\\"b`。删去冗余三引号替换，保留
     单次反斜杠 + 引号转义。
5. **远端脚本生成器边界遗漏**（`fpga_toolbox/eda/remote.py`）
   - 拒绝前导 `-` 的 `tag` 与 `remote_work_dir`，并拒绝 `local_script_name` 为 `.` / `..`。
6. **数值边界字符串分支补全 `math.isfinite` 校验**（`fpga_toolbox/registry.py`）
   - 统一在 `float` 与 `str` 解析分支之后检查 `math.isfinite(num)`，防止 `"nan"`/`"inf"` 绕过门禁。
7. **非 Git 源码包跑测试失败**（`tests/test_sim_log_variants.py`）
   - `check_fixtures_tracked.py` 在无 `.git` 时正确输出 `SKIP:` 并退出 0，断言放宽为接受 `OK:` 或 `SKIP:`。

## 验证

- 新增回归测试：
  - `tests/test_security_coverage.py::test_review_328_backslash_define_escape_and_remote_and_docsafe`
  - `tests/test_mcp_server.py::test_review_328_concurrent_call_tool_preserves_real_stdout`
- 运行全部相关测试、`scripts/sync_changelog_index.py --check`、`scripts/check_diag_coverage.py`、
  `scripts/check_test_discovery.py`、`scripts/check_requires_tool.py` 与 `scripts/verify_invariants.py`。

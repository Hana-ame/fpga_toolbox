# 337 · run_formal 反例临时目录异常路径泄漏（P1-6）

## 来源：架构评估后排查（外部审查 P1-6）

外部审查 P1-6：`run_formal` 的反例临时目录（`tempfile.mkdtemp(prefix="fpga_cex_")`）
缺 `try/finally` 清理。

## 根因

`eda/formal.py` 的 `tool_run_formal` 在证伪导出时用 `mkdtemp` 建临时目录写反例 VCD，
靠**两处手写 `_sh.rmtree`** 清理：

1. 正常返回路径末尾；
2. `subprocess.TimeoutExpired` 分支。

但这两条覆盖不到**第三条出口**：`parse_formal_result` / `parse_counterexample_vcd`
/ 返回构造若抛异常，`with`/`finally` 都没有，`mkdtemp` 建的目录就永久泄漏。
反例 VCD 可能很大（`-show-all` 全量导出），长跑进程会慢慢堆积临时文件。

## 修法

用 `contextlib.ExitStack` 把临时目录清理绑定到作用域，替代两处手写 `rmtree`：

```python
with contextlib.ExitStack() as _cleanup:
    _cex_dir = _tempfile.mkdtemp(prefix="fpga_cex_")
    _cleanup.callback(_sh.rmtree, _cex_dir, True)
    ...
```

任何出口（正常返回 / 超时 / 中途异常）离开 `with` 块时都会 `rmtree`，漏不掉。

## 旁证：其余 mkdtemp 站点无同类问题

- `waveform_diag.py`：`mkdtemp` + `try/finally` → 已正确清理。
- `repo_indexer.py`：stub 目录是**刻意持久化**的产物（默认写进项目根
  `.fpga_toolbox_stubs/`），不是泄漏。
- 其余临时目录（`coverage_gate` / `self_auditor` / `sim_runner`）均已用
  `TemporaryDirectory` 上下文管理器。

## 验证（不依赖 yosys）

新增 `tests/test_eda_tools.py::test_run_formal_temp_dir_cleaned_up_on_exception`：
mock `shutil.which`（假装有 yosys）+ `subprocess.run`（返回假成功日志）+
`parse_formal_result`（注入抛异常），断言 `mkdtemp` 建的目录在异常冒出后**已被
删除**。已登记 `main()`，`check_zero_eda` 通过。`test_eda_tools` 全 PASS，
`verify_invariants --fast` 5/5 层全绿。

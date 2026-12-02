# 把「隐藏 EDA 工具跑测试」做成门禁：`scripts/check_zero_eda.py`

## 为什么做这个

同一个错误**在 CI 上失败了两次**：

| 轮次 | 未覆盖的函数 | 函数真实性质 | 测试怎么写的 |
|---|---|---|---|
| changelog/147 | `cex.py` VCD 解析（8 个） | 纯文本解析 | 整条测试挂在 `shutil.which("yosys")` |
| changelog/150 | `cdc.py` 多 bit 总线辅助（2 个） | 纯文本 RTLIL 解析 | 同上 |

两次结论完全一样：6 个 test job 全红，Layer 4 报
`uncovered: <这些函数>`，而**根因是测试被跳过，不是代码没写**。

更麻烦的是**本地发现不了**：
* `--fast` 本来就跳过 Layer 4
* 即使跑本地 `--full` 的 Layer 4，因为**开发机装了 yosys**，测试真跑了，显示 PASS

所以这个错误有「只能在 CI 的 zero-EDA job 暴露」的性质 —— 而 CI 一轮要
十几分钟。这正是一个该被自动化的检查。

## 脚本做什么

1. 打桩 `shutil.which`，让所有 EDA 工具「不存在」
2. 在子进程里跑每个测试文件（避免打桩污染自身）
3. **把每一行输出归因到「哪个测试函数打印的」**，据此判断哪些测试只打印了
   skip 标记就结束
4. 与三条判据对账

## 三条判据（都来自真实故障）

**判据 A：定义数 vs 登记数。** CI 跑 `python tests/x.py` 而不是 pytest，
所以 `def test_xxx()` 如果没登记进 `main()` 就**从未执行**。

这一条当场抓到了 **9 个从未跑过的测试**：

```
test_mcp_server.py:      MISSING test_mcp_cli_flag_boundary
test_waveform_diag.py:   MISSING test_ahb_non_idle_then_idle_not_deadlock
                         MISSING test_ahb_real_deadlock_reports_signal_name_not_vcd_id
                         MISSING test_apb_deadlock_channel_prefix_pairing
                         MISSING test_handshake_deadlock_always_ready_not_false_positive
                         MISSING test_handshake_deadlock_real_case_still_detected
                         MISSING test_handshake_deadlock_uppercase_prefix_not_missed
                         MISSING test_scope_full_chain_not_truncated
                         MISSING test_stuck_signals_detects_never_toggling_signal
```

它们覆盖的都是**真实修过的 bug**（握手死锁 channel 前缀配对、stuck 信号检测
永久返回 0、scope 截断、`serve-mcp --host` 缺值抛 IndexError）。写了测试但
从没执行，等于把回归防护丢掉。已全部登记进 `main()` 并验证通过。

**判据 B：声明零依赖的测试必须真的执行。** 测试名里明确写了
`without_yosys` / `zero_eda` / `pure_text` 的，在 zero-EDA 下必须跑到；
只打印 skip 就算缺陷。

**判据 C：整个文件一个测试都没跑起来。** 文件级兜底。

## 实现过程中踩的 4 个坑

### 1. `sys.settrace` 的 call 事件在函数**进入时**触发

第一版用「追踪哪些 `test_` 函数被调用」判断是否执行 —— **完全无效**：一个测试
只要被 `main()` 调用就算 executed，哪怕它第一行就
`if not shutil.which(...): return`。而这恰恰是要检测的故障形态。

改成「维护当前执行中的测试名栈 + 给每行输出打标签」，才能区分
「函数进去了」和「函数真的跑完了」。

### 2. `SystemExit` 会跳过结果输出

测试文件末尾都是 `raise SystemExit(main())`。不捕获它，异常会跳过 shim 末尾
的输出语句，父进程看到「0 个测试执行」，于是每个文件都被报成 full-skip。
必须 `except SystemExit` 记下退出码再继续输出。

### 3. `_SHIM` 必须是 raw string

shim 里有 `while "\n" in self._buf:`。写成普通三引号字符串时，Python 在
**外层**求值就把它变成了真正的换行，写进临时文件后语法错误：

```
SyntaxError: unterminated string literal (detected at line 41)
```

改成 `_SHIM = r"""..."""` 才对。

### 4. 启发式**过宽**会把正确跳过误报成缺陷

第一版判据用 `pars|multibit|counterexample` 匹配测试名，结果报了 4 个：

```
test_detect_cdc_multibit_bus_bit_by_bit_sync
test_run_formal_counterexample_pinpoints_violating_cycle
test_run_formal_counterexample_multi_signal_design
test_detect_cdc_sees_crossings_through_combinational_logic
```

但这 4 个**确实需要 yosys** —— 它们要跑真实综合/SAT 才能验证端到端行为，
跳过是正确的。宽泛的启发式会让脚本充满误报，最后没人信它。

收紧成只认「测试名**自己声明**零依赖」：`without_yosys` / `zero_eda` /
`pure_text` / `helpers_without`。

## 验证（反伪通过）

**决定性验证**：把 `test_cdc_multibit_helpers_without_yosys` 改回 147/150 的
错误写法（加 `if not shutil.which("yosys"): return`），脚本输出：

```
strict exit = 1
PROBLEMS (1):
  - test_eda_tools.py: 1 test(s) look like pure-parsing/zero-dep but did NOT
    execute without EDA tools: ['test_cdc_multibit_helpers_without_yosys'].
    ...
```

**精确命中，无噪音**。恢复后 `--strict` 退出码 0。

也验证了判据 A 的反伪：删掉 `test_waveform_diag.py` 里一行登记调用 ->
`26 defined but 25 registered` -> exit 1。

## 接入 CI

加到 `test-no-eda` job（唯一没有 EDA 工具的环境，也是历史上唯一能暴露这个
问题的地方），紧跟在 `--full` 门禁之后：

```yaml
- name: Zero-EDA test-scoping pre-flight
  run: python scripts/check_zero_eda.py --strict
```

放在 `--full` 之后是有意的：`--full` 会报「哪个函数未覆盖」，本步紧接着报
「是因为哪个测试被跳过了」，省掉一轮定位。

## 默认不 fail 的取舍

脚本默认（不加 `--strict`）只报告、退出码 0。理由：「某测试依赖 EDA 工具」
本身不是错误，`run_yosys_lint` 的真实综合测试就该跳过。脚本的价值是让
「因跳过导致的覆盖率缺口」**可见**，而不是禁止跳过。CI 里用 `--strict`，
因为那是要求最严的环境。

## 当前结果

```
14 test files, 22 skip line(s) without EDA tools.
OK: no suspicious whole-file skip, and every `def test_*` is registered in its main().
```

22 个 skip 全是真正需要外部工具的（已逐个核实），零误报。

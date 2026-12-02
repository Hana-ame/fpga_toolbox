# 166 — 模拟器日志变体矩阵：10 个日志的失败被静默丢弃

## 方法

继续用「真实变体探测」（`changelog/162` 报告格式、`163` Verilog 变体、
`164` 固化、`165` 约束文件）。这轮的对象是 `normalize_sim_result`，
造了 **15 个模拟器日志变体**。

覆盖：Verilator 5.x / 4.x、VCS 原生、Questa/ModelSim、Xcelium、iverilog、
cocotb 文本、UVM 1.2 标准报告、ANSI 颜色码、截断日志、SVA 断言失败、
混合失败、矛盾日志、空日志。

## 缺陷 1（系统性漏报）：只认 Verilator

12 个含**真实失败证据**的日志里，只有 2 个能识别（都是 Verilator 格式）。
其余 10 个全部返回 `NO_RESULTS`、零诊断：

```
l05_vcs_native.log     (Error-[NOA] 空指针崩溃)  -> NO_RESULTS
l06_questa_native.log  (** Error: (vsim-3033))   -> NO_RESULTS
l07_xcelium.log        (xmsim: *E,TRNULLID:)     -> NO_RESULTS
l09_mixed_failure.log  (UVM_ERROR + $fatal)      -> NO_RESULTS
```

**仿真崩了却报告"无结果"**，既不失败也不提示。

`NO_RESULTS` 本身是诚实的语义（"我没解析出结果"），但调用方在 CI 里看到它
往往当成"跳过"。README 明确面向 VCS/DC/PT，所以商业模拟器日志解析不该是空白。

修法：加 `_scan_native_sim_errors()`，覆盖各家**稳定**的行格式：

| 模拟器 | 模式 |
|---|---|
| VCS | `Error-[XXX]` / `Error: ...`（旧版）/ `Fatal:` |
| Questa/ModelSim | `# ** Error: (vsim-3033)` |
| Xcelium | `xmsim: *E,` / `xmelab: *E,` |
| iverilog | `ERROR: ...` |
| UVM（任意） | `UVM_ERROR @ <time>:` 逐条 + 汇总非零 |

参数名虽然叫 `verilator_log_path`，但它接受的是"仿真器日志文本"，不该因为
名字就把商业模拟器的日志排除在外。

## 缺陷 2：ANSI 颜色码破坏行首锚定

CI 里模拟器默认带颜色输出：

```
\x1b[31mUVM_ERROR @ 300: uvm_test_top [CMP] mismatch\x1b[0m
```

`^\s*UVM_ERROR` 匹配不到。修法：扫描前先剥 ANSI 转义。

## 缺陷 3：`UVM_ERROR : 0` 被判成 fatal（最坏的假阳性）

第一版把逐条报告和末尾汇总都算进去了：

```
UVM_ERROR @ 300: ... [CMP] mismatch      <- 逐条，真的失败了
UVM_ERROR :    0                         <- 汇总计数，零错误
```

于是 `l10_all_pass.log`（`UVM_ERROR : 0` + `TEST PASSED`）被判成 **2 个 fatal**。

**这是最坏的一类缺陷**：它让用户在**一次全绿回归**里看到失败，从而彻底不
信任这个工具。漏报会漏掉问题，误报会让所有报告都失去意义。

修法：

- 逐条模式只认 `@ <time>` 形式；`:` 后是纯数字的归汇总计数
- 汇总计数**只有非零才算失败**（`UVM_ERROR : 3` 判失败，`: 0` 不判）

截断日志那个 case 说明了为什么汇总计数必须管：日志被截断后只剩
`UVM_ERROR : 3` 一行，那是**唯一**残留的失败证据。旧逻辑判 `NO_RESULTS`。

## 刻意不做的两件事

**① 不识别 `Mismatch at time ...` / `FAIL: ...` 这类用户自定义文本**

`l03_iverilog_vvp.log` 是个矛盾日志：

```
TEST PASSED: all 100 transactions matched
Mismatch at time 250: expected 8'hA5, got 8'h5A
```

判 `NO_RESULTS` 是**正确**的保守行为——`Mismatch` 是用户 `$display` 的任意
文本，没有任何通用标准能可靠识别它。硬加这个词会在无关日志里误报。

**② 不解析 UVM 的 `delivered=` / `fid_bad=` 项目专有字段**

那是 `parse_uvm_log` 那个专用工具的职责，两者的适用面不同：

| 工具 | 适用面 | 依赖 |
|---|---|---|
| `parse_uvm_log` | 特定验证平台的 UVM 日志 | 项目专有字段 `delivered=`/`fid_bad=` |
| `normalize_sim_result` | 任意模拟器日志 | 各家稳定的错误行格式 |

探测时我先误用 `parse_uvm_log` 跑这 15 个日志，全部返回
`UVM run gate failed (delivered=None/None...)`——那不是缺陷，是我用错了工具。

## 反假绿（3 项注入，全部确认会红）

```
1. 移除原生错误扫描（恢复只认 Verilator）
   -> "l04_uvm_standard.log: 判成 NO_RESULTS，应为 FAIL"
2. 逐条正则放宽（UVM_ERROR : 0 变 fatal）
   -> "l10_all_pass.log（全通过）: 误判为 FAIL，rules=['SIM_FATAL']"
3. 移除 ANSI 剥离
   -> "l11_ansi_color.log: 判成 NO_RESULTS，应为 FAIL"
```

注入 2 正是那个最坏的假阳性，确认测试能守住它。

## 测试

`tests/test_sim_log_variants.py`（5 个测试）：

1. `test_sim_log_fixture_inventory` —— 磁盘文件与期望表双向一致，README 收录齐全
2. `test_failing_logs_are_detected` —— 10 个含失败证据的日志必须判 FAIL，
   且 `checks` 非空（要能定位原因，不能只说"失败了"）
3. `test_passing_logs_are_not_misjudged` —— 5 个无失败证据的不能判 FAIL
4. `test_uvm_summary_zero_is_not_a_failure` —— `: 0` 不判失败、`: 3` 必须判失败
   （专门锁修 #3 的核心判据，以后谁放宽逐条正则这条会立刻红）
5. `test_native_error_scanner_boundaries` —— 直接测纯函数：各家格式命中、
   ANSI 剥掉后命中、全通过/空日志零命中


## CI 失败（6 个 job 全红）：夹具被 .gitignore 整体忽略

本地 5 个测试全过，push 后 CI **6 个 test job 全红**：

```
AssertionError: 变体与期望表不一致: 只在磁盘 []; 只在期望
  ['l01_verilator_plain.log', 'l02_verilator_v4.log', ... 共 15 个]
```

**「只在磁盘 []」是关键线索** —— 那些文件在 CI 上根本不存在。

根因：`.gitignore` 第 13 行有 `*.log`（用于忽略本地跑仿真产生的日志），
我放在 `tests/fixtures/sim_logs/` 的 15 个手写夹具**全部被这条规则吞掉**，
一个都没提交。

```bash
$ git check-ignore -v tests/fixtures/sim_logs/l01_verilator_plain.log
.gitignore:13:*.log    tests/fixtures/sim_logs/l01_verilator_plain.log
```

`git status --porcelain` 当时被我 `head -3` 截断了，没看到这些文件缺席 ——
这是操作失误，但**不该靠人眼看**。

### 为什么本地完全看不出来

测试读的是**磁盘**，CI 读的是 **git 跟踪的文件**。本地文件在磁盘上就能跑，
CI 上没有就是空的。两者视角不同，本地无论怎么跑都发现不了。

### 修法（两层）

**第一层：根因**

```gitignore
*.log
# 例外：模拟器日志**测试夹具**必须入库
!tests/fixtures/sim_logs/*.log
```

**第二层：门禁（更重要）**

新脚本 `scripts/check_fixtures_tracked.py`：遍历 `tests/fixtures/` 下所有
文件，与 `git ls-files` 对比，报出「存在但未跟踪」的；并用
`git check-ignore` 指出是**哪条规则**在忽略它们（直接给根因，不用自己查）。

接入 CI 两个 job，并在 `test_sim_log_variants.py` 里加两条测试：
`test_fixtures_are_tracked_by_git`（跑那个脚本）和
`test_sim_log_gitignore_exception_exists`（直接断言例外规则存在，防止根因回退）。

### 反假绿

```
1. 移除 .gitignore 例外 + git rm --cached（根因回退）
   -> "夹具未被 git 跟踪（CI 上会缺失）"
2. 在 rtl_variants/ 放一个未跟踪的 .sv
   -> "夹具未被 git 跟踪（CI 上会缺失）"
恢复后 -> ALL PASSED
```

### 教训

「本地全绿」与「CI 全绿」之间有一个**文件是否被版本控制跟踪**的断层。
这个仓库之前的所有门禁（`check_zero_eda` / `check_requires_tool` /
`check_diag_coverage`）都在防"逻辑上的假通过"，但从没防过"文件根本没到 CI"。

现在有了。60 个夹具文件（15 日志 + 20 RTL + 21 约束 + README 等）全部受这条
门禁保护。

## 变更清单

- +`tests/fixtures/sim_logs/`（15 个 `.log` + `README.md`）
- +`tests/test_sim_log_variants.py`（5 个测试）
- `fpga_toolbox/result_normalizer.py`
  - +`_SIM_ERROR_PATTERNS` / `_SIM_FATAL_PATTERNS`（VCS/Questa/Xcelium/iverilog）
  - +`_ANSI_ESCAPE_RE`（剥颜色码）
  - +`_UVM_ERROR_LINE_RE`（逐条，排除汇总计数）
  - +`_UVM_SUMMARY_COUNT_RE`（汇总，非零才失败）
  - +`_scan_native_sim_errors()` 并在 `normalize_sim_result` 里接线
  - 新增 rule_id：`SIM_ERROR` / `SIM_FATAL`（category `sim_log`）
- `.github/workflows/ci.yml`：主矩阵 + 零 EDA 两个 job 都加日志变体 step + 夹具跟踪门禁
- +`scripts/check_fixtures_tracked.py`：夹具必须被 git 跟踪（CI 与本地视角的断层）
- `.gitignore`：+`!tests/fixtures/sim_logs/*.log` 例外

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_sim_log_variants.py` → ALL PASSED（零 EDA 模拟同样）
- `test_regression` / `test_eda_tools` / `test_rtl_variants` /
  `test_constraint_variants` / `test_sim_and_normalizer_coverage` → 全 PASS
- `check_diag_coverage.py --strict` → 90/90 (100%)
- `verify_invariants.py --fast` → 5 层全 PASS

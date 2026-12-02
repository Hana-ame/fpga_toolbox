# 补上「诊断码可达性」门禁：13 个码从未被任何测试触达

## 继续补盲区

上一轮（changelog/158）补了「Layer 4 分母完整性」，这轮补另一半：

> **每个诊断码必须被至少一个测试真正触发过** —— 否则它可能是死代码。

## 为什么必须检查这个

外部审查（changelog/156）F-03 的根因就是这类问题：

> `constraint_lint` 的 `W112` 是**恒死代码** —— `_all_switches()` 已剥前导 `-`，
> 代码却写 `if "-datapath_only" in sw`，永远为假。带 `-datapath_only` 的 XDC
> 零告警，而**四条规则同时失效却没有任何测试发现**。

为什么没发现：我只测了「该报的报了」，**没测「哪些规则根本不会触发」**。
一个码只要没有测试打出来，它就可能是死代码、可能被重构改掉、可能永远不生效 ——
而覆盖率、六层门禁、全部测试都绿。

## 新脚本 `scripts/check_diag_coverage.py`

静态判据：包里出现字符串字面量 `"E0xx"` / `"W0xx"` 的码，必须也在测试的
**可执行代码**里出现过。

### 关键实现细节：必须剥离注释与 docstring

初版用全文匹配，于是这条**注释**被算作"码被测试触达"：

```python
# ---- AXI-Lite 相关：E012（方向错）----
assert "E012" in _codes
```

反证时我删掉断言，检查器仍然通过 —— 因为注释还在。**判据形同虚设。**

改用 `tokenize` 只保留可执行 token（丢 COMMENT、丢 docstring 位置的 STRING、
保留普通字符串字面量），
`_code_only()` 现在把上例还原成 `def f ( ) : assert "E012" in x`。

判据收紧后，未覆盖数从 0（假象）变成 **9**（真实）。

### 顺带抓到一个误报

初版把 `# noqa: E402` 里的 `E402` 当成"phantom 码"（测试提到但包里没有）。
那是 **ruff 自己的规则编号**，不是本项目诊断码。加 `_strip_noqa()` 剥离。

## 首次运行：13 个码从未被触达

```
fpga_toolbox/constraint_lint.py    W115
fpga_toolbox/core/validator.py     E002, E004, E009, E012, W001, W010
fpga_toolbox/coverage_gate.py      E090, E091
fpga_toolbox/eda/cdc.py / formal.py / yosys.py   E052
fpga_toolbox/iface_extractor.py    W010
fpga_toolbox/self_auditor.py       E040
fpga_toolbox/sim_runner.py         E009, E021
fpga_toolbox/tb_emitter.py         E007
```

（收紧判据后又多出 E003/E006/E022/E025/E031/W011/W050/W051/W060。）

## 逐个补齐：这 22 个码全部被真实触发

新增 `test_diag_codes_validator_and_gates_are_exercised`，逐个构造触发条件。
过程中发现几处**我原以为的路径是错的**：

| 码 | 我最初的错误假设 | 实际 |
|---|---|---|
| E007 | 由 `emit_testbench` 报 | 由 **`validate_contract`** 报（空 `spec_path`） |
| E009 | 省略 `sim_script` 参数即可 | 省略会被 registry 的 required 校验提前拦下（**无诊断码**）；必须显式传空串 |
| E003/E006 | 在顶层 `registers` 里 | 在 **`test_plan.register_rules`** 里 |
| E012 | spec 缺 `test_plan` 也能测 | 会先被 E000 拦住 |
| W001/W010 | 只能靠真实报告 | 构造一份方向故意写错的 AXI-Lite spec + RTL 即可 |

E021/E025/E040/E052 需要故障注入，用 `shutil.which` 打桩 / monkeypatch
（`_fst_available`、`tool_lint_tb`、`timeout=0`）——这些都是**纯本地、无外部依赖**
的注入，不需要真的卸载工具。

## 结果

```
emitted=90  tested=90  (100.0%)  untested=[]
```

90 个诊断码全部在可执行代码里被触达。

## 反伪验证（这次真的有效）

初版反证失败：删掉断言后检查器仍通过 —— 因为注释和 f-string 里还有该码。
这暴露了判据太弱（已修）。

修好后，把 `test_diag_codes_validator_and_gates_are_exercised` 里的 `E012`
**全部替换掉**：

```
strict exit = 1
NEVER MENTIONED IN ANY TEST (1):
  fpga_toolbox/core/validator.py     E012
```

精确命中。恢复后 exit 0。

## 接入 CI

加到 `test-no-eda` job，与另两个门禁组成一组：

```yaml
- name: requires_tool marker integrity (Layer 4 denominator)
  run: python scripts/check_requires_tool.py --strict
- name: diagnostic-code test reachability
  run: python scripts/check_diag_coverage.py --strict
```

### 三个门禁现在覆盖三类「看起来通过」

| 门禁 | 堵住的漏洞 |
|---|---|
| `check_zero_eda.py` | 测试被**跳过**（声明零依赖却 early-return） |
| `check_requires_tool.py` | 函数被**移出覆盖率分母**（误标装饰器） |
| `check_diag_coverage.py` | 诊断码**从未被触发**（死代码规则） |

三者的共同主题：**让「没被检查」无法伪装成「检查通过」**。

## 局限（诚实声明）

静态判据是「码在测试的可执行代码里出现」。这**不等于**运行时真的发出了该码 ——
断言可能写在 early-return 之后、可能被条件跳过。

加强版（运行时追踪每个码是否真被 emit）需要给 90 个码逐个做故障注入，
成本远高于收益，暂不做。当前判据能抓住最重要的那类问题：**码完全没被测试提及**，
这正是 W112 死代码的成因。


---

## 补记：CI 首次红 —— 打桩层级太低

`88a858a` push 后 **6 个 test job 全红**：

```
test_regression.py:1906 in test_diag_codes_validator_and_gates_are_exercised
  assert "E021" in {d["code"] for d in r["diagnostics"]}
AssertionError: E021 (required EDA binary missing) must fire when slang is absent
```

### 根因

我为 E021 打桩的是 `shutil.which`（隐藏 slang）。但 `run_sim` 里 E021 检查
**不在最前面**：

```python
if backend == "verilator" and not env_info["verilator"]["meets_min_version"]:
    return err_result(..., E020)          # <- 先命中这里
...
if require_slang and not env_info["slang"]["available"]:
    return err_result(..., E021)          # <- 走不到
```

`backend` 由脚本形态自动推断。本地有 verilator → 推断成功 → 走到 E021；
CI 的 zero-EDA job 没有 verilator → 先报 **E020**。**打桩 hides slang 但没
hide verilator，所以本地能过、CI 不能。**

### 修法：打桩提升到 `probe_eda_env`

`probe_eda_env()` 是 `run_sim` 唯一的环境探测入口。直接打桩它、只把
`slang.available` 置为 False，其余保持真实 —— 这样无论 backend 推断成什么，
verilator 检查都按真实环境走，一定能命中 E021。

### 又是同一个模式（第三次）

| 轮次 | 打桩的问题 |
|---|---|
| changelog/147 | 整个测试挂 `shutil.which("yosys")`，纯解析函数零覆盖 |
| changelog/150 | 同上（cdc 辅助函数） |
| 本轮 | 打桩 `shutil.which` 但**目标分支前面还有别的工具检查** |

这次的形态是新的：**打桩了正确的函数，但打桩层级太低** —— 目标代码在
另一个更早的检查之后，而那个检查也依赖工具存在性。

### 验证方法

修完后我在本地**模拟 CI 的 zero-EDA 环境**（打桩 `shutil.which` 隐藏所有
EDA 工具）跑这条测试：

```
PASS in simulated CI (all EDA tools absent)
  (skipped E052: yosys not installed)
```

这次先模拟再 push。这已经是 changelog/150 的教训，第三次强调：
**本地环境比 CI 更全，任何依赖环境存在的测试都必须模拟 CI 条件验证。**

（顺带发现 E052 在 zero-EDA 下会跳过 —— 但诊断码覆盖门禁是**静态**判据，
看的是源码里有没有该码，不受运行时跳过影响。这个局限已在本文档开头声明。）

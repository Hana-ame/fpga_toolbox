# 305 · 修复 CI zero-EDA 矩阵两处真实失败

## 来源：CI 从未通过（用户指出）

`gh run list --limit 60` 显示 **60 次运行 0 次 success**（43 failure + 17
cancelled）。之前多轮只跑本地全量 pytest（本机有 slang + iverilog，520
passed），**从未在 CI 的 zero-EDA / no-slang 降级矩阵验证**——这是我的疏漏。

用户原话：「CI 从来没过过你不看的？」成立。

## 两处真实失败（都在降级矩阵暴露）

### 失败 1：`test_project_context.py` no-slang 下断言失败

CI 步骤 `Project compile context (filelist, defines, include order)`（跑
`python tests/test_project_context.py`）在 zero-EDA / no-slang 矩阵失败：

```
assert d1["closure_is_complete"] is False, d1["closure_is_complete"]
AssertionError: True
```

**根因**：`test_incomplete_closure_explains_which_reason` 的情形 1（只缺
模块）断言缺模块时 `closure_is_complete=False` + reasons==
`["unresolved_instantiation"]`。但**识别未知例化依赖 slang CST**——无 slang
时 token 启发式按设计不报未知模块。

这跟仓库里既有的设计决策一致，`test_compile_context.py` 的
`test_heuristic_fallback_still_works_without_slang` 明确断言无 slang 时
`unresolved_instantiations` 为空，注释写：

> 无 CST 就无从判断未知模块 —— 按设计**不报**（宁可漏报也不误报 106 条噪声）

即同一仓库里两个期望原本相互矛盾：`test_project_context` 假设启发式能识别
未知例化（只在有 slang 时成立），`test_compile_context` 断言启发式不报。

**修法**：给 `test_project_context.py` 的情形 1 与情形 3 加 no-slang 护栏
（按文件内既有模式 L137-144 `import shutil as _shutil`）：

- 情形 1：无 slang 时改验证「不误报」（`closure_is_complete=True`、reasons
  为空）；有 slang 时保留原断言
- 情形 3：无 slang 时 reasons 只剩 `missing_include`；有 slang 时两条都在

情形 2（缺 header → `missing_include`）不依赖 slang，无需改。

**曾尝试并回退的方案**：给 `repo_indexer.py` 加 `_find_unknown_instantiations`
token 启发式。它能让 no-slang 下也报未知例化，但**违反既有设计决策**——
token 启发式无法区分「例化」与「函数调用/信号声明」，会误报（正是当年要避免
的 106 条噪声）。回退，改用测试护栏。

### 失败 2：`test_trace_replay.py` 直接执行时 TypeError

CI 的 `Cut-point trace capture and replay` 步骤（`python
tests/test_trace_replay.py`）失败：

```
TypeError: test_w118_fires_when_explicit_inputs_omit_reset() missing 1
required positional argument: 'tmp_path'
```

**根因**：`main()` 里直接调用该测试，但它的签名要求 `tmp_path` 参数（pytest
fixture）。同文件里另两个需要 tmp_path 的测试
（`test_backpressure_report_marks_value_exact_false`、
`test_parameters_are_not_captured_as_signals`）都有注释说明「用 pytest 的
tmp_path fixture，不在此处注册」——唯独 W118 那个在 `main()` 里被直接调用，
漏了处理。

**修法**：给该函数 `tmp_path` 默认值 `None`，函数开头无 fixture 时自建临时
目录（`tempfile.mkdtemp`），并补 `from typing import Optional` 导入。这样
pytest 传 fixture 仍可用，直接 `python tests/test_trace_replay.py` 也能跑。

## 验证

| 环境 | 测试 | 结果 |
|---|---|---|
| zero-EDA（屏蔽 slang/iverilog）| 5 个受影响套件 | 全 PASS |
| 有 slang（本机）| 3 个受影响文件 pytest | 38 passed |
| 两种环境 | test_project_context | 双环境 PASS |

## 沉淀

1. **本地全绿≠CI 绿。** 本机装了 slang+iverilog，跑的是「完整模式」；CI 的
   zero-EDA/no-slang 矩阵是**降级模式**，走不同代码分支。之前每轮只报
   「520 passed」却没看 CI，是掩盖了降级路径的真实失败。
2. **CI 从未绿过说明缺基线。** 60 次 0 success——不是某一次改动弄坏的，而是
   降级路径长期没人验证。要先建立「CI 必须绿」的基线，再谈其它。
3. **改启发式前先看既有设计决策。** 我第一反应是给 `repo_indexer` 补 token
   启发式识别未知例化，但它违反了仓库里「宁可漏报也不误报 106 条噪声」的
   明确决策——`git log -S` 查历史 + 读注释才发现，及时回退改用测试护栏。
4. **同一仓库的期望可能相互矛盾。** `test_project_context` 假设启发式识别
   未知例化、`test_compile_context` 断言它不报——两个断言只在「有 slang」时
   同时成立。加护栏让两者在各自环境都表达正确意图。

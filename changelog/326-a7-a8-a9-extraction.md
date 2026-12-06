# 326 · self_auditor A7/A8/A9 拆为独立函数（含两个 monkeypatch 检查）

## 来源：续 313-321 的 self_auditor 拆分

按 A1-A6 验证过的模式搬 A7/A8/A9。这批比 A2-A4 复杂——**A7 和 A9 都是
monkeypatch 检查**（替换模块属性并在 finally 恢复）。

## 改动

抽出三个独立函数：

| 函数 | 验证的护栏 | 特殊点 |
|---|---|---|
| `_check_a7(root)` | `run_sim` 在 Verilator 版本不达标时显式拒绝（E020），不能静默跑 | monkeypatch `probe_eda_env` |
| `_check_a8(root)` | `emit_testbench` 在 spec 缺 AXI4-Lite boundary 时 fail-fast（历史缺陷：带空 port_map emit 到 KeyError('awaddr')）| 纯 root 依赖 |
| `_check_a9(root)` | slang 不可用（或解析失败）时必须对调用方可见（W013），不能静默退回 builtin | monkeypatch `shutil.which` |

**两个 monkeypatch 的 try/finally 完整搬进各函数内**——`_sr.probe_eda_env` /
`_sp.shutil.which` 的替换与恢复逻辑跟着走，确保不污染其它检查。

## 验证

| 检查 | 结果 |
|---|---|
| 语法 compileall | OK |
| ruff self_auditor.py | All checks passed! |
| audit_harness | 仍 **24/24**（failed=0）|
| test_security_coverage | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47675897745`）| **`conclusion=success`**，8/8 job 全过 |

## 进度

已拆 **9/24**（A1-A9）。余 15 个按同模式增量搬。

## 沉淀

1. **monkeypatch 检查的 try/finally 要完整搬进新函数。** A7/A9 的关键不是
   断言逻辑，而是「替换属性 → 跑 → finally 恢复」这个完整动作。搬函数时
   finally 恢复必须跟着走，否则会污染后续检查（把 fake 环境泄漏给别的检查）。
2. **monkeypatch 检查是「最难搬」的一类，但也是「最能独立」的一类。** 它们的
   依赖（被替换的模块属性）是显式的、局部的，搬进独立函数后反而比内联时更
   清晰——内联时 recovery 靠缩进层次，独立后靠 try/finally 块。
3. **A8 是这批里唯一纯 root 依赖的。** 它没有 monkeypatch，只造一个缺
   boundary 的 spec 文件、断言 fail-fast——这类检查搬起来最简单。

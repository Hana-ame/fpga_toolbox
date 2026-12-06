# 324 · self_auditor A2/A3/A4 拆为独立函数（接 A1 模式）

## 来源：321/322 验证过的 A1 拆分模式

321/322 只拆了最独立的 A1 验证模式可行。本轮按同模式把 A2/A3/A4 三个检查
也抽成独立函数——**一次搬 3 个**（比每轮一个高效），且这三个特别简单
（A3/A4 各 6 行）。

## 改动

抽出三个只接 `root` 参数的独立函数：

| 函数 | 验证的护栏 |
|---|---|
| `_check_a2(root)` | `run_mutation` 必须拒绝残留未还原变异（E030）|
| `_check_a3(root)` | `normalize_sim_result` 必须拒绝无法识别的 JSON |
| `_check_a4(root)` | `copy_sandbox` 必须拒绝以工程根为目标 |

原调用处改为 `checks.append(_check_a2(root))` 等。三个检查各自用 `root` 下
独立子目录（`mut_proj` / `junk.json` / `proj`），无跨检查共享（A1 已确认的
模式）。

## 验证

| 检查 | 结果 |
|---|---|
| 语法 compileall | OK |
| ruff self_auditor.py | All checks passed! |
| audit_harness | 仍 **24/24**（failed=0）|
| test_security_coverage | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47663260777`）| **`conclusion=success`**，8/8 job 全过 |

## 进度

已拆 **4/24**（A1-A4）。余 20 个按同模式增量搬——每次 2-3 个，避免单次 PR
过大。

## 沉淀

1. **批量搬运比逐个更高效，但要控制在 2-3 个。** 本轮一次搬 3 个（A3/A4
   特别简单，各 6 行），一个 edit + 一次验证就完成。但搬太多（如 10 个）
   会让单次 diff 过大、难 review。2-3 个是平衡点。
2. **A2 的局部 import（`from .mutation_runner import _JOURNAL_NAME`）跟着
   一起搬进新函数。** 拆函数时函数内的局部 import 要留在该函数里（不是提到
   模块级），否则会改变 import 的执行时机。
3. **每批拆完都跑一遍 audit_harness 确认 24/24。** 拆分最容易引入的问题
   是"检查被漏掉"（append 次数变少）——audit_harness 的 `total: 24` 就是
   防这个的护栏。

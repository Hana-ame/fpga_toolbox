# 325 · self_auditor A5/A6 拆为独立函数（提 _REAL_LOG 模块级常量）

## 来源：续 313-320 的 self_auditor 拆分

按 A1-A4 验证过的模式搬 A5/A6。这两个检查**共用**合成 sim.sh 日志，本轮把它
提为模块级常量 `_REAL_LOG`。

## 改动

- 新增 `_REAL_LOG` 模块级常量：合成 sim.sh 日志（真实格式
  `== sim: <name> (top=<top>) ==`）。历史缺陷：旧正则要求套件名后紧跟 `==`，
  而真实日志带 `(top=...)`，导致所有套件被误判 missing，反静默通过护栏形同
  虚设。提为常量锁死真实格式。
- 新增 `_check_a5()`：`verify_suite_identities` 解析真实格式日志，预期含一个
  不会被跑到的 `gaps`，验证 missing 精确识别 + `all_verified=False`（不能假
  报警说全部核对完）。
- 新增 `_check_a6()`：全部预期套件齐且都 PASS 时 `all_verified=True`（不能假
  报警）。

## 验证

| 检查 | 结果 |
|---|---|
| 语法 compileall | OK |
| ruff self_auditor.py | All checks passed! |
| audit_harness | 仍 **24/24**（failed=0，A5/A6 没漏）|
| test_security_coverage | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47669039326`）| **`conclusion=success`**，8/8 job 全过 |

## 进度

已拆 **6/24**（A1-A6）。余 18 个按同模式增量搬。

## 沉淀

1. **多个检查共用同一个测试夹具时，提为模块级常量。** A5/A6 共用 `real_log`，
   提为模块级常量后两个函数都引用，避免复制。这与"函数内局部 import 跟着
   搬"是同类处理——共享的东西提到共享层级。
2. **commit message 里含反引号包裹的 shell 片段要小心。** 本次 message 写了
   `` `== sim: <name> (top=<top>) ==` ``，bash 把反引号内容当命令替换执行、
   报 `syntax error near unexpected token '('`。虽然 commit 仍完整创建并
   推送成功，但更稳妥的做法是避免在 commit message 里用反引号包裹含括号的
   片段（改用引号或去掉反引号）。
3. **每批拆完跑 audit_harness 确认 total 不变。** A5/A6 拆分最容易引入
   "某个检查被漏掉"（append 次数变少）——`total: 24` 就是防这个的护栏。

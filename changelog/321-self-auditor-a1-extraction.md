# 321 · self_auditor A1 拆为独立函数，验证拆分模式

## 来源：外部审查 Medium-term「上帝模块」

外部审查点名 `self_auditor.py:tool_audit_harness` 是 842 行的单函数，24 个
检查内联其中。建议拆成检查函数注册表。

## 本轮：增量验证拆分模式

拆 24 个检查是大范围改动（842 行）。本轮不一次性搬完，而是**只拆最独立的
A1**，验证模式可行再决定是否继续。

### 关键确认：24 个检查不跨块共享文件

`grep root` 显示每个检查用 `root` 下**各自的子目录/文件**（`tb_bad.sv` /
`mut_proj` / `junk.json` / `proj` / `simproj` ...），**无跨检查的文件共享**。
所以每个检查可安全抽成只接 `root` 参数的独立函数，不会改变行为。

### 拆出的 A1

```python
def _check_a1(root: Path) -> Dict[str, Any]:
    """A1: lint_tb 必须抓到 C1 时钟竞争与 R2 握手丢失。..."""
    bad_tb = root / "tb_bad.sv"
    ...
    return {"id": "A1_LINT_FAULT_CATCH", "passed": a1_ok, "detail": ...}
```

原调用处改为 `checks.append(_check_a1(root))`。

### 验证

| 检查 | 结果 |
|---|---|
| 语法 compileall | OK |
| ruff self_auditor.py | All checks passed! |
| audit_harness | 仍 **24/24**（failed=0）|
| test_security_coverage | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47652901565`）| **`conclusion=success`**，8/8 job 全过 |

## 诚实的权衡：行数反增

**842 → 854 行**。每个抽出的检查要加 `def` 行 + docstring + return 语句，
比内联版本多约 12 行；拆全 24 个会**净增约 290 行**（→ ~1130 行）。

这与 multi_port 拆分（313/319/320，累计 **-440 行**）性质完全不同：

| | multi_port 拆分 | self_auditor 拆分 |
|---|---|---|
| 行数 | **-440**（减）| **+290**（增，若拆完）|
| 收益 | 去掉 4 块异质职责 | 每个检查可独立理解/测试 |
| 风险 | 低（纯字面量/零耦合块）| 中（共享 root + 3 嵌套辅助）|

## 沉淀

1. **拆分前先确认检查间是否共享状态。** 24 个检查各用 `root` 下独立子目录、
   无跨检查文件共享 —— 这是可拆的前提。若它们共享中间产物，拆成独立函数会
   改变行为。
2. **拆分不一定减行数。** 给每个函数加 def + docstring + return 会净增行数。
   self_auditor 拆分的收益是**可读性/可测试性**，不是行数 —— 这个权衡要诚实
   评估，不该默认"拆了就好"。
3. **增量验证优于一次性大改。** 先拆 1 个验证模式（函数签名、返回、注册表
   调用、测试仍过），确认可行再决定是否搬其余 23 个 —— 比"一次搬 24 个"风险
   低得多。

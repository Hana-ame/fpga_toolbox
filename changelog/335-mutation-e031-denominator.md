# 335 · mutation_runner E031 报数分母与 mutation_score 对齐（P1）

## 来源：外部代码审查 P1-5

外部审查 P1-5：`run_mutation` 的 mutation score 用 `killed / evaluated` 作分母，
但 E031（分数低于门槛）诊断消息打印的是 `{killed}/{total}` —— 分子分母口径
不一致，报告的自洽性被破坏。

## 根因

分数计算（`mutation_runner.py`）：

```python
evaluated = total - errors - skipped          # ERROR/SKIP 不算「存活」，也不进分母
score = round((killed / evaluated) * 100.0, 2) if evaluated else 0.0
```

而低于门槛时的诊断消息写死成 `f"{killed}/{total} killed ..."`。当存在
ERROR / SKIP_UNMATCHED 时 `total != evaluated`，于是消息里的分数
`X/Y` 与同一条里的 `score%` **对不上**：用户看到「0/2 killed (0.0% < 50%)」，
但 0.0% 实际是 `0/1`——多出的一格来自根本没被评估到的变异，误导排查方向。

## 修法

E031 消息分母改用与 score 一致的 `evaluated`：

```python
message=f"{killed}/{evaluated} killed ({score}% < {min_score}%)."
```

`data` 里的 `total` / `evaluated` / `errors` / `skipped` 全字段仍完整返回，
需要看「有几个没评估到」时数据仍在，只是报数分母不再自相矛盾。

## 验证（负对照）

构造 1 个 `killed=0 / evaluated=1`、1 个 `SKIP_UNMATCHED`、`total=2` 的场景：

- 修复后 E031：`0/1 killed (0.0% < 50.0%)` —— 与 score 分母一致。
- 负对照（回退成 `total`）：E031 变成 `0/2 killed`，新增断言当场失败：
  `E031 fraction denominator must equal evaluated (1), got '0/2 ...'`。

回归断言加在 `tests/test_regression.py` 的 E031 用例后。

# 315 · harness_compare 的 zip 加显式 strict，消除 B905

## 来源：审查 Medium-term「放宽 ruff 规则（加 B/S）」的评估

外部审查建议给 ruff 加 B（bugbear）/ S（bandit）规则。实测评估：

- **全开 B+S**：48 个发现（S603 ×16、S110 ×7、S607 ×4、S108 ×4、S103 ×4…）——
  大多是「subprocess 调用」的提示，而本仓库的 subprocess 输入都已校验。全开
  会制造大量噪音，让真正的发现被淹没。
- **只开 B**：9 个发现，集中在 4 类。

## B 违规逐个评估（不是全修，是逐个判断）

| 码 | 位置 | 判断 | 处理 |
|---|---|---|---|
| B905 ×3 | `harness_compare.py`（我新拆的模块）| **真隐患提示**：zip 无显式 strict | ✅ 修 |
| B023 ×2 | `slang_backend.py` 闭包 | **误报**：`_walk` 只读 `targets`（append）不重绑，无晚绑定 | 不改 |
| B904 ×1 | `mcp_server.py` | **设计意图**：`raise SystemExit` 给用户友好错误，故意不保留原异常链 | 不改 |
| B007 ×3 | `constraint_lint` / `cocotb_harness` / `vendor_stub` | **风格**：循环变量未用，改 `_` 前缀即可 | 不改 |

## 修的 B905

`harness_compare.py` 的 3 处 zip 加 `strict=False`：

- 外层 `zip(exp, act, strict=False)` —— 长度不等已在前面单独 return（
  "transaction count differs"），走到这里的 exp/act 必然等长
- 内层 `dict(zip(keys, e, strict=False))` —— keys 与记录字段数也可能不严格
  对应（记录可含额外字段）

显式写出意图，消除「zip 静默截断」的隐患提示。

## 验证

| 检查 | 结果 |
|---|---|
| `ruff check emitters/harness_compare.py` | All checks passed! |
| `test_multi_port_harness.py`（比对功能回归）| 全 PASS |
| **GitHub Actions**（run `47616280887`）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **「加 lint 规则」不是开关，是逐条评估。** 审查说"加 B/S 规则"，但全开会
   制造 48 个发现（多数是已校验的 subprocess 提示）。正确做法是逐个判断每个
   发现是「真隐患 / 误报 / 设计意图 / 风格」，修真的、忽略其余——而不是
   为了"开了规则"就吞下 48 条噪音。
2. **误报会毁掉门禁的可信度。** B023 那 2 个是纯误报（闭包只读不重绑），
   如果全开 B，开发者很快会学会"忽略 B023"，连带真的 B023 也被忽略——
   门禁就废了。
3. **只修自己新写的模块最安全。** 我先修 `harness_compare.py`（313 我刚拆出来
   的），那 3 处 B905 是我引入的，修它零回归风险。存量代码的 6 个 B 违规
   留作独立决策，避免一次性改动波及不熟悉的模块。

# 213 · `checks=0` 的两义 + 报告自相矛盾

## 来源：上轮留下的一个疑问

changelog 212 结尾记了一句：

> 208 的修复引入了新的阅读负担：`checks=0` 现在有两义 —— "漏计"与"确实没
> 驱动任何接口"。值得下轮评估。

这轮把它查清楚，发现不只是"阅读负担"，而是**报告本身自相矛盾**。

## 缺陷：`verifies` 无条件声称"每个接口都收到激励"

`emit_harness` 的返回体里 `verifies` 是固定列表，其中一条：

> each bus/generic interface receives structural stimulus

但一个只暴露**单向** `valid`（或只有 `ready`）的 DUT 会被分类成
`partial_handshake`，`_drive_block()` 对它返回空 —— 握不了手不能装作能驱动。
实测这样的 DUT：

```
HARNESS_DONE module=half checks=0 errs=0
verifies: [..., "each bus/generic interface receives structural stimulus", ...]
```

**`checks=0` 与 `verifies` 里的这句话直接矛盾。**

报告自相矛盾比少写一句更糟：调用方会挑其中一句相信，而挑中哪句全看运气。
这也违反本工具的基本口径（`verifies` / `does_not_verify` 存在的意义就是让人
分得清"验证了什么"）。

## 修法：三处配合

1. **`HarnessPlan.driven_iface_count`**：记录实际生成了几个 `drive_*` task。
   0 是有意义的信息，不是"没有值"。
2. **`verifies` 条件化**：`driven_iface_count == 0` 时改为
   > NOTHING was driven: no interface had a usable driver (all
   > partial/unsupported), so checks=0 and no stimulus reached the DUT
3. **显式告警**：零驱动时追加一条 W120 说明"这是预期行为，不是工具 bug，
   要么补上握手的另一侧，要么改用 cocotb 层驱动"。

结果体里也回传 `driven_iface_count`，调用方可以只看这一个字段就分清两义。

## 修的过程中踩的坑：`notes.extend` 写在 append 之前

第一版把 `notes.extend(plan.warnings)` 写在"追加零驱动告警"**之前**，于是
新告警静默丢失 —— 而那条告警恰恰是用来解释 `checks=0` 的。

```
driven: 0
（没有任何 NO interface driver 告警）
```

**"我加了告警"≠"告警被发出去了"。** 修法是把 `extend` 移到所有 append 之后。

这也说明为什么"写完要实跑一遍看输出"不能省：静态看代码，append 到
`plan.warnings` 是正确的；只有真跑才看得出它没被带出去。

## 对比表

| 场景 | `driven_iface_count` | `checks` | verifies 措辞 |
|---|---|---|---|
| 只有 partial_handshake | 0 | 0 | "NOTHING was driven…" + 告警 |
| APB + AXI-Stream | 2 | 2 | "each … receives structural stimulus" |
| 6 接口混合 | 6 | 20 | 同上 |

## 新增测试（`tests/test_multi_port_harness.py`）

`test_undrivable_dut_reports_zero_drivers_explicitly` 四条断言：

1. `driven_iface_count == 0`；
2. `verifies` **不得**含 "receives structural stimulus"，**必须**含
   "NOTHING was driven"（正反两条都断言，否则把措辞改空也能过）；
3. 有 "NO interface driver" 告警；
4. 反向：有可驱动接口的 DUT 不得出现上面任一条（防误报）。

反假通过：把 `verifies` 改回无条件 → 立即红
`verifies contradicts checks=0 (nothing was driven): [...]`；复原后绿。

## 沉淀：字段的两义比字段缺失更危险

`checks=0` 原本只有一义（漏计）。208 修好漏计后，它多了一义（确实没驱动）。
**修复引入的新语义**往往被当成"修好了"，而实际是给下游加了一个歧义。

判断标准：一个字段的某个值如果**可能来自两种完全不同的原因**，就应该
* 让原因本身成为独立字段（本条 `driven_iface_count`），或
* 在措辞层显式区分（本条 `verifies` 条件化）。

两者这里都做了 —— 因为 `checks` 会被自动化脚本读，而 `verifies` 会被人和
LLM 读，两条受众不同。

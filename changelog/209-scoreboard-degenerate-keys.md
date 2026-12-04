# 209 · Scoreboard 的退化 keys：一个字段都不比，却回 `ok=True`

## 来源：审事务比对本身的"参数退化"

前几轮审的是"生成物会不会把输入当代码"（206/207）和"计数是否可核对"（208）。
这轮换个角度：**一个比对工具，什么情况下会不做比对却回成功？**

`compare_transactions()` 是这条链的终点 —— harness 记录事务，Scoreboard 拿
调用方给的参考模型逐条比。它返回 `ok=True` 就意味着"参考模型与实录一致"。

## 缺陷：`keys` 退化成空 / 全不存在时，任意两份列表都"相等"

实现里 `_sig()` 用 `rec.get(k)` 抽字段，取不到就是 `None`：

```python
def _sig(rec):
    return tuple(... rec.get(k) ... for k in keys)
```

于是 keys 里全是记录中**没有**的名字时，每条事务都变成同一个 `(None, ...)`
元组。实测：

```python
compare_transactions(
    [{"iface": "a", "data": 1}, {"iface": "b", "data": 2}],
    [{"iface": "z", "data": 99}, {"iface": "y", "data": 98}],
    keys=())                 -> ok=True, matched=2
compare_transactions(..., keys=("nosuchfield",))          -> ok=True
compare_transactions(..., keys=("iface", "nosuchfield"))  -> ok=False（对，iface 还在比）
```

**参考模型全错也会通过。** 这是最危险的一类假通过：调用方看到 `ok=True` 就
认为 Scoreboard 验过了，实际上一个字段都没比。

## 为什么不是"静默回退到默认 keys"

回退看起来更"友好"，但它会制造一个更难发现的问题：调用方**显式**传了 keys，
说明它想比特定字段（例如只看 `data` 不比 `iface`）；那个字段不存在是**调用方
的错误**，静默改判据会让它永远不知道自己的参考模型其实没被检查过。

所以选择**显式拒绝**并列出可用字段：

```
key(s) ['nosuchfield'] appear in NO transaction on either side, so those fields
cannot be compared. Available fields: ['data', 'iface']. Refusing to report a
pass on fields that do not exist.
```

与本项目一贯口径一致（零悬空自检、phases 校验、方向权威、AMBIGUOUS scope）：
**宁可显式失败，也不交付验证了别的东西的结果。**

## 修的时候我自己引入了一个回归

加"字段必须存在"的检查后，`compare_transactions([], [])` 从 `True` 变成
`False` —— 因为空列表里当然一个字段都没有，被判成"字段不存在"。

但**空序列 == 空序列是合法结论**（两边都记录到 0 条事务，确实相等）。
修法：两边都为空时直接判等，跳过字段存在性检查。

这条正好对应本轮的教训：**修"假通过"时要小心别修出"假失败"**。假通过危险，
假失败也会让人开始不信任工具。判断标准是"这个输入有没有确定答案"：
空 vs 空有确定答案（相等）；空 vs 非空也有（数量不符）；只有"字段不存在但
事务非空"是没有可比依据的，那才该拒绝。

## 验证

| 用例 | 期望 | 结果 |
|---|---|---|
| 两边完全一致 | True | ✅ |
| 两边都空 | True | ✅ |
| 一边空 | False | ✅ |
| 载荷不符 | False | ✅ |
| `keys=()` | False + 说明 | ✅ |
| `keys=("nosuch",)` | False + 列出可用字段 | ✅ |
| `keys=("iface","nosuch")` | False | ✅ |

MCP 入口 `compare_harness_transactions` 也验证过：外层 `ok=True`（调用成功）
而内层 `ok=False`（比对失败），语义没有被混淆。

## 新增测试（`tests/test_multi_port_harness.py`）

`test_compare_transactions_refuses_degenerate_keys` —— 7 条断言，含上面
表格里的全部退化与合法边界。

反假通过：删掉两处守卫（退化为原实现），测试立刻红：

```
AssertionError: empty keys must NOT compare as equal:
{'ok': True, 'matched': 1, ..., 'first_mismatch': None, 'keys': []}
```

复原后变绿。

## 顺带确认：`coverage_gate` 没有同类问题

同类"空集合 => 通过"的退化在覆盖率门禁上也值得查。实测：

```python
check_coverage_floor({}, min_line=95.0)                    -> passed=False
check_coverage_floor({'line': {'covered': 0, 'total': 0}}, ...) -> passed=False
check_coverage_floor({'line': {'covered': 100, 'total': 100}}) -> passed=True
```

它已经正确处理（缺失/零分母都判 `passed=False` 并给出 "cannot verify"）。
本轮不动它，只把它纳入这条审查视角的记录。

## 沉淀：比对类工具的退化参数清单

一个"比对/校验"函数，要主动问：

1. **空判据**（keys 为空、规则列表为空）会不会退化成恒真？
2. **判据引用的字段不存在**时，是"不比"还是"报错"？
3. **两侧都空**是不是有确定答案（通常"相等"），别把它误判成失败；
4. 退化时的返回必须让调用方**看得出来**（本项目做法：`ok=False` + 原因 +
   可用字段列表）。

这四条与 208 的"计数是否被用作断言依据"是同一条思路：**任何"看起来成功"
的返回值，都要能被反证。**

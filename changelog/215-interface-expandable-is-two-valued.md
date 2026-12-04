# 215 · `interfaces_expandable` 一词两义：无接口时也回 `True`

## 来源：把"字段两义"审查用到 `extract_interfaces`

213 抓到 `checks=0` 的两义（漏计 vs 确实没驱动），修法是"让原因成为独立
字段"。这轮把同样的问法用到 `extract_interfaces` 的返回体：**有没有哪个布尔
字段，在两种完全不同的情况下都取同一个值？**

## 缺陷

`interfaces_expandable` 的定义是：

```python
"interfaces_expandable": any(bool(i.get("port_map")) for i in ifaces)
                         if ifaces else True,
```

`ifaces` 为空时返回 `True`（没有接口 => 谈不上"没展开"，不算问题）。于是：

| 文件内容 | `interfaces_expandable` |
|---|---|
| a.sv **无接口** | `True` |
| b.sv 有 `apb_if` 但定义在别处 | `False` |
| c.sv 有 `apb_if` 且已展开 | `True`　← **与 a 同值** |

调用方据此判断"接口能不能用"就会把 **"完全没有接口"** 与 **"接口已就绪"**
混为一谈。实测确认三者取值如上。

这与 213 的 `checks=0` 同构：同一个值承载两种原因，而下游只能看到值。

## 修法：保留旧字段，新增三态

```
old: interfaces_expandable=True  ->  可能是 none，也可能是 expanded
new: interface_state = none | unexpanded | expanded
```

旧字段**不动**（既有消费者与测试依赖它的具体值），只新增字段：

| `interface_state` | 含义 | 下游该怎么办 |
|---|---|---|
| `none` | 没有识别到任何接口 | 该 DUT 可能纯自定义信号，考虑 generic 分类或手写 TB |
| `unexpanded` | 有 interface 端口，成员没展开 | 多半是接口定义文件没随 `staged_rtl_files`/filelist 给出 |
| `expanded` | 成员已就绪 | 可直接按成员生成驱动 |

## 验证

| 输入 | `interfaces_expandable` | `interface_state` |
|---|---|---|
| 空模块 | True | **none** |
| `apb_if.slave` 未展开 | False | **unexpanded** |
| `apb_if` 已展开 | True | **expanded** |

核心断言写成**对照式**：先证明 `a.interfaces_expandable is
c.interfaces_expandable is True`（旧字段确实同值），再断言
`a.interface_state != c.interface_state`（新字段必须区分）。只断言后者的话，
将来旧字段若被"顺手改对"，测试也不会察觉。

## 新增测试（`tests/test_sv_iface_expand.py`）

`test_interface_state_distinguishes_none_from_expanded` —— 三个用例各自独立
临时目录（**必须**：同目录的 sibling `*_if.sv` 会被自动发现，第一版放在同一
目录里导致 `unexpanded` 用例意外变成 `expanded`，实测踩到）。

反假通过：删掉 `interface_state` 字段 → 立即红
`assert a["interface_state"] == "none"`。

## 文档

`docs/FEATURES.md` 新增「`interface_state`：区分"没有接口"与"接口已就绪"」
小节，用表格列出两字段的语义和三个示例取值，并解释为什么旧字段保留不动。

## 沉淀：布尔字段的两义清单

到目前为止，本项目已抓到 4 个"同一取值承载两种原因"的字段：

| 字段 | 两义 | 修法 |
|---|---|---|
| `checks=0` | 漏计 / 确实没驱动 | 加 `driven_iface_count`（213） |
| 零驱动时的 `verifies` 措辞 | 说"每个接口都收到激励" | 措辞条件化（213/214） |
| `driven_iface_count` 缺失 | 无从区分上面两者 | 同上 |
| **`interfaces_expandable`** | **没有接口 / 已展开** | **加 `interface_state` 三态（本条）** |

共性判断：**一个布尔值如果可能由"功能正常"和"功能不存在"两种原因产生，
它就不该是布尔**。要么改三态/枚举，要么把原因本身升格成独立字段。

这条与 213 的结论完全一致，只是这次是主动扫出来的，而不是被缺陷撞出来 ——
说明把一次修复的**判据**抽象成检查动作之后，可以复用到其他工具上。

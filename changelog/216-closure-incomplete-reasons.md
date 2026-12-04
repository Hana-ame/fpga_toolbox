# 216 · `closure_is_complete=False` 分不出两种原因

## 来源：把"布尔两义"检查扫到 `resolve_deps`

213 的 `checks=0`、215 的 `interfaces_expandable` 是同一类缺陷。这轮继续扫
其余工具，`closure_is_complete` 命中。

## 缺陷

`closure_is_complete` 的判据**已经**修过一轮（changelog 176：旧实现只看未解析
实例化，缺 header 时仍报 True —— 那是"假完整"，比 false 更危险）。修好后它
正确地为 `False`，但**两种成因共用一个值**：

| 成因 | 现有信号 |
|---|---|
| 缺模块（vendor IP / 加密 IP / 未克隆子模块） | W102 + `unresolved_instantiations` |
| 缺口文件（`` `include `` 找不到 / 同名歧义） | W101 / W118 |

两者对调用方的**行动完全不同**：

* 缺模块 → 生成黑盒 stub、或挂载厂商仿真库；
* 缺口文件 → 修 include 路径、补 `-I` 顺序、或写完整相对路径消歧义。

旧实现只能靠**解析诊断码**反推。诊断码是给人读的散文，"下一步该做什么"是
结构化决策 —— 让调用方去拼这两件事，猜错方向的代价是折腾一轮才发现
"原来不是这个问题"。

实测确认返回体里**没有任何** reason/why 字段：

```
keys: [... 'closure_is_complete', 'closure_incomplete_reasons'(新增) ...]
has reason field? False
```

## 修法：新增 `closure_incomplete_reasons` 列表

```
missing_include            # 缺口文件
unresolved_instantiation   # 缺模块
```

两者可**同时出现**，顺序对应"先修哪个"：header 缺失会让模块解析本身失真，
所以排在前面。完整闭包时为空列表。

## 验证

| 输入 | `closure_is_complete` | `closure_incomplete_reasons` |
|---|---|---|
| 例化 `vendor_mystery` | False | `["unresolved_instantiation"]` |
| `` `include "nope.svh" `` | False | `["missing_include"]` |
| 两者都有 | False | `["missing_include", "unresolved_instantiation"]` |
| 干净 module | True | `[]`（防误报） |

## 新增测试（`tests/test_project_context.py`）

`test_incomplete_closure_explains_which_reason` —— 四种情形全覆盖，含"两者都
有时两条原因都在"与"完整闭包时为空"。

反假通过：删掉该字段 → 立即红
`缺模块必须明确标成 unresolved_instantiation: None`。

## 顺带记一个注册失误

补测试时我先用带 `print("== … ==")` 的锚点去插入 `main()` 里的注册，但该文件
的注册是**裸调用**（没有 print 前缀），于是只写进了函数定义、没有注册。

`grep -c` 只数到 1（定义那一处），说明注册没进去。这类错误
`scripts/check_zero_eda.py` 会抓（"N defined but M registered"），但本地
跑单个测试文件时**不会**报 —— 它照常输出 `ALL ... TESTS PASSED`，只是漏跑
了新加的那条。

**所以新增测试后必须核对"定义数 == 注册数"，不能只看测试文件退出码。**

## 沉淀：布尔两义清单（已 5 例）

| 字段 | 两义 | 修法 |
|---|---|---|
| `checks=0` | 漏计 / 确实没驱动 | `driven_iface_count` |
| 零驱动时的 `verifies` 措辞 | 声称每接口都收到激励 | 措辞条件化 |
| `driven_iface_count` 缺失 | 无从区分上面两者 | 同上 |
| `interfaces_expandable` | 没有接口 / 已展开 | `interface_state` 三态 |
| **`closure_is_complete`** | **缺模块 / 缺口文件** | **`closure_incomplete_reasons` 列表** |

观察：修法只有两种形态 —— **枚举/多值**（`interface_state`）或**并列原因
列表**（`closure_incomplete_reasons`、`driven_iface_count` 属于后者的单元素
特例）。选哪个取决于原因是**互斥**（三态）还是**可叠加**（列表）。这里是
可叠加：缺 header 的同时通常也缺模块，所以用列表。

# 208 · `checks` 计数漏计：报告的"存活证据"本身不可靠

## 来源：两个后端事务数对得上，但 `checks=0`

上一轮（changelog 207）修完 verilator `-I` 后，我跑两个后端的事务比对：

```
iverilog   exit=0 txn=12 ifaces=['apb:default', 'axi4_stream:s']
verilator  exit=0 txn=12 ifaces=['apb:default', 'axi4_stream:s']
           HARNESS_DONE module=combo checks=0 errs=0
```

事务数完全一致（好），但 **`checks=0`** 而夹具明明有 2 个接口被驱动。查下去
发现两条驱动路径都漏了计数。

## 缺陷 1：标准总线 DUT=Slave 路径没有 `checks++`

`_drive_block()` 里各路径的计数情况：

| 路径 | `checks++` |
|---|---|
| 标准总线 **DUT=Master**（Slave Responder） | ✅ 有 |
| 标准总线 **DUT=Slave**（APB/AXI-Lite/Wishbone 从机） | ❌ **没有** |
| AXI-Stream **sink**（DUT 发流） | ✅ 有 |
| AXI-Stream **source**（DUT 收流） | ❌ **没有** |
| generic `handshake` / `mem_port` / `ctrl_status` | ✅ 有 |
| generic `cfg` | 不驱（正确） |

于是「APB + AXI-Stream」的 DUT 报 `checks=0`。

## 为什么这比"少一个数字"严重

`checks` 是"驱动真的执行了"的**唯一存活证据**。它恒为 0 时，**分不清两种情况**：

1. 驱动跑了，但忘了计数；
2. 驱动压根没跑（被跳过 / 接口没识别 / fork 分支没生成）。

两者在报告上完全一样。而本工具的定位是"让调用方判断这段夹具到底验证了什么"，
一份说"checks=0"的报告会让人以为什么都没验证 —— 或者更糟，让人以为工具坏了
而去看别的地方。

这与 changelog 194 的假通过是同一类问题：**当时是"记录了我驱动了什么"冒充
"什么完成了"，这里是"我跑了"没有留下可核对的痕迹**。

## 缺陷 2：AXI-Stream source 分支同样漏计

修完缺陷 1 后 checks 从 0 变 1（只有 APB 计上），而 AXIS 收流那条仍没计数。
补齐后同一 DUT 报 `checks=2` —— 与两个被驱动接口精确对应。

## 全接口矩阵验证

用一个 6 接口 DUT（APB + AXIS 收 + AXIS 发 + handshake + ctrl_status + cfg）
端到端跑：

```
interfaces: axi4_stream:s, axi4_stream:m, apb:default,
            ctrl_status:default, cfg:cfg, handshake:hs
HARNESS_DONE module=big checks=20 errs=0
```

20 = APB 1 + AXIS source 1 + AXIS sink 4 + handshake 1 + mem 1 + ctrl 1 + ...，
每条被驱动路径都有贡献。

## 静态检查第一版是假的（重要教训）

新增测试的静态断言原本写：

```python
assert ("checks++" in body) or ("nothing was driven" in body)
```

给"明确没驱"的注释开了个豁免口子。注入 `if False: checks++` 之后，else 分支
**正好生成了那句注释** —— 注入 bug 后测试仍然绿。

```
A EXIT=0 (expect 1)     <- 第一次注入，没抓到
```

教训：**静态检查里任何"可以用注释满足"的豁免都会被恰好满足**，等于把检查
变成摆设。去掉豁免、只认 `checks++` 之后，注入立即变红：

```
AssertionError: drive_apb_default 驱动了接口却没有 checks++，报告会显示 checks 偏少
```

（顺带说明：判断"这条路径该不该驱"是另一个问题，由动态断言
`checks >= 1` + 接口计数覆盖，不该塞进同一个静态断言里用注释表达。）

## 新增测试（`tests/test_multi_port_harness.py` 第 18 条）

`test_every_driven_interface_leaves_a_check_count`：

* 静态：每条 `drive_*` 任务体里都必须有 `checks++`；
* 动态：真跑一遍，`errs=0` 且 `checks >= 1`。

注入验证：去掉标准总线从机路径的 `checks++` → 变红；复原 → 变绿。

## 沉淀

"计数/统计类字段"容易被当成装饰而漏维护。判断一个计数是否有意义，看它是否
被用作**断言依据**：

* 如果只是打印给人看 → 漏计影响有限；
* 如果调用方会据此判断"验证了什么" → 漏计等价于**假报告**。

`checks` 属于后者（工具的 `verifies` / `does_not_verify` 就是围绕它组织的），
所以每条驱动路径都必须有且仅有一次计数。

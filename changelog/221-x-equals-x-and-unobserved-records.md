# 221 · 解析层的第三次"分母"：`x == x` 判相等、无数据记录混进事务流

## 来源：上轮结尾点名的下一步

220 修完两边计数器后，我留了下一步：

> `drives` 计数器是新引入的语义，需要检查 `parse_harness_transactions` 和
> `compare_transactions` 是否能正确区分带 `data` 的记录与 `configured`/
> `completed` 记录 —— 这是同一个"分母"问题在**解析层**的潜在第三次出现。

查下来，**第三次出现了，而且是两个独立缺陷**。

## 缺陷 1：`x == x` 被判为相等（最严重）

```python
compare_transactions([{"iface": "o", "data": "xxxxxxxx"}],
                     [{"iface": "o", "data": "xxxxxxxx"}])
# -> ok=True, matched=1
```

实测确认。参考模型写 `xxxxxxxx`（比如从同一份波形里抄来的），实际也读到
`xxxxxxxx`，工具回"完全匹配"。

**未定义不是值。** `x` 与 `x` 相等不说明 DUT 做了任何正确的事 —— 它只说明
两边都没驱动。这与 218（全 X 观测计成 checks）、220（分母把配置记录算成验证）
是同一族，但更隐蔽：前两个还能从报告数字看出异常，而这个**直接回 `ok=True`**，
调用方没有任何线索。

修法：比对前先扫描 actual 侧的载荷，含 `x`/`z` 直接判失败：

```python
_x_idx = [i for i, r in enumerate(actual)
          if any(str((r or {}).get(k, "")).strip().lower().find("x") >= 0
                 or str((r or {}).get(k, "")).strip().lower().find("z") >= 0
                 for k in _keys if k == "data")]
if _x_idx:
    return {"ok": False, ..., "reason": ("the actual transaction carries `x`/`z` "
            "in its payload, so it has no defined value to compare. `x == x` is "
            "NOT a match - it means the DUT drove nothing readable.")}
```

为什么只查 actual 侧：expected 是调用方**手写的参考模型**，写进 `x` 是它自己
的意图（虽然罕见）；actual 侧出现 `x` 则是 DUT 没驱动，必然是问题。

验证四种情形：

| actual | expected | 结果 |
|---|---|---|
| `xxxxxxxx` | `xxxxxxxx` | **False**（修前 True） |
| `xxxxxxxx` | `0` | False（旧实现已正确，防回退） |
| `0` | `0` | True |
| `[]` | `[]` | True（空序列 == 空序列是有效结论） |

## 缺陷 2：无数据记录混进事务流

生成物对**没有 data 角色**的接口也会打 `HARNESS_TXN` —— 它证明"握手发生了"，
但不含任何可核对的值。实测 `gen_dut` 的 12 条记录里 **6 条没有 `data`**：

```
HARNESS_TXN {"iface":"handshake:out","data":"xxxxxxxx","edge":1}
HARNESS_TXN {"iface":"ctrl_status:default","edge":2}          ← 无 data
HARNESS_TXN {"iface":"ctrl_status:default","edge":3}          ← 无 data
...
```

调用方拿这 12 条去比参考模型的 6 条，`compare_transactions` 报：

> transaction count differs: the DUT produced a different number of transfers
> than the reference model

**这个报错是误导性的。** 它说"DUT 产生的传输数量不对"，而实际 DUT 的传输数
完全正确 —— 是调用方把不含数据的握手记录当成了传输。排查方向会被引向 DUT 的
握手逻辑，而真正要改的是调用方的过滤。

这类"错误指向别处"本仓库已经记过多次（140/171/204/212），但这次的特殊之处是：
**报告里完全没有提到记录有两种**。

## 修法：显式字段 + 默认过滤

第一步，生成物给每类记录打显式标记：

```json
{"iface": "...", "observed": true,  "data": "<hex>", "edge": N}   // 观测事务
{"iface": "...", "observed": false,                  "edge": N}   // 仅握手事件
```

**用显式字段而不是"缺少 data 字段"让调用方自己推断**：字段缺失是隐式契约，
生成物改一次就可能变；显式字段是契约本身。

第二步，`parse_harness_transactions` 新增 `observed_only: bool = True`：

- 默认只返回带数据的观测事务（与 `checks` 的口径一致 —— "核对到的确定值"）；
- `observed_only=False` 返回全部握手事件；
- 对**旧生成物**（没有 `observed` 字段）回退用"有没有 data"推断，不让老日志
  突然全部消失。

第三步，工具入口加 `include_unobserved: bool = False`，schema 同步（L1 双射
要求），默认过滤。

验证：

| 输入 | `observed_only=True` | `observed_only=False` |
|---|---|---|
| `gen_dut` 日志（12 行） | **6** | 12 |
| 手工混合日志（5 行：2 观测 + 1 仅握手 + 2 旧格式） | **3** | 5 |

工具入口（`call_tool`）端到端：

```
default            : ok=True  parsed_count=2  matched=2/2
include_unobserved : ok=False parsed_count=3   ← 数量不符，符合预期
```

## 测试与反假通过

新增 `test_unknown_payload_is_never_a_match_and_never_a_transaction`，覆盖：

1. 两边都是 X → 必须 False（并检查 reason 含 `no defined value`）；
2. X 与 0 → False（防回退）；
3. 0 与 0 → True（**防修成"一律失败"**）；
4. 空 vs 空 → True；
5. 解析层默认过滤条数（3 vs 5）；
6. 每条记录都带 `observed` 字段（不靠字段缺失推断）；
7. 过滤后的列表能正常与参考模型比对成功。

第 3、7 条是**反向断言** —— 本仓库已多次证明（214/220）：只断言"应当失败"的
测试，用一个"永远失败"的实现也能通过。

两轮注入精确命中：

- 去掉 X 拒绝逻辑 → 测试红；
- 让 `observed_only` 忽略标志 → 测试红；
- 复原 → 绿。

## 沉淀

1. **"分母"缺陷的完整清单至今四例**：`checks`（218）、`len(transactions())`
   （220 cocotb）、`checks` 双语义（220 SV）、`parse_harness_transactions`
   （221）。四处表面完全不同，本质都是**把不同语义压进同一个集合**。这已经
   不是巧合，是这类工具的**结构性风险**：记录器是通用的，下游任何"从记录
   推断覆盖面/成功"的代码都必须显式区分语义。
2. **显式字段优于隐式约定。** `observed: true/false` 比"有没有 data 字段"可靠。
   隐式约定在生成物演进时静默失效。
3. **误导性报错本身就是缺陷。** "传输数量不符"让排查者去查 DUT 握手，而真正
   的修法是调用方过滤。错误信息应当指向**根因所在的层**，而不是症状所在的层。
4. **未定义跨层反复出现**：218 的仿真日志层、219 的 cocotb 层、221 的比对层。
   每一层都要独立问一遍"`x` 在这里算不算值"。**下层修了不代表上层修了。**

# 239 · captured 与 observed 的值格式/对齐不一致（审计 P2，已确认未修）

## 来源：审计 P2「改参数 → 回放 → 比对」的变异回归闭环走查

上一轮（238）结尾点明要核实「改参数 → 回放 → 比对」能否形成变异回归闭环。
本轮**实测跑通了整条链**，并发现比对层的真实缺口。

## 实测：变异回归闭环的前三段已通

fixture：带参数的累加器 `acc_p #(STEP)`，`out_data = r`，`r` 累加 `din * STEP`。

| 段 | 结果 |
|---|---|
| 录制基线（STEP=1） | ✅ VCD 生成 |
| 变异（STEP=3，改参数） | ✅ `param_overrides` 生效 |
| 回放两份 driver | ✅ 都能编译、跑出 `TRACE_REPLAY_DONE edges=8` |
| **比对** | **✗ captured 与 observed 对不齐** |

基线 STEP=1 的回放 observed `dout` 序列：

```
xxxxxxxx, xxxxxxxx, 0, 0, 11, 1000, 1000, 1000
```

变异 STEP=3 的：

```
xxxxxxxx, xxxxxxxx, 0, 0, 1001, 11000, 11000, 11000
```

**两者确实不同（变异被检出）** —— 这证明「改参数 → 回放」能产生可区分的
行为差异，前三段闭环。

## 缺陷：captured 与 observed 的值格式/对齐不一致

captured（`trace.json` 里）的 `dout` 序列：

```
['0', '0', '11', '110', '110', '110', '110', '110']
```

observed（回放 driver 输出）的：

```
['xxxxxxxx', 'xxxxxxxx', '0', '0', '11', '1000', '1000', '1000']
```

两处问题：

1. **格式不同**：captured 是八进制样（`11` = 9、`110` = 72），observed 是
   二进制（`11` = 3、`1000` = 8）。
2. **对齐不同**：captured 在 edge 2 就已经是 `11`，observed 在 edge 4 才
   是 `11`。

若照"逐值比对 captured vs observed"，**每一个值都会失败** —— 产生大量假
差异，完全无法判断变异是否真的改变了 DUT 行为。

实测确认 `parse_vcd_traces` 把 dout 的值变化存成：

```python
[(0, 'x'), (5000, '0'), (25000, '11'), (35000, '110')]
```

而真实 DUT 行为是 `r` 从 0 → 3 → 8（二进制 `11` → `1000`）。captured 序列
的格式与真实值不符。

## 为什么本轮不修

比对层要修好需要：

- 统一 captured 与 observed 的**数值表示**（都用二进制或都转成整数）；
- 对齐**采样时刻**（captured 与 observed 的 edge 语义不同）；
- 处理 **X 值**（复位释放前的 `xxxxxxxx` 不能参与逐值比对）。

这三点都要改 VCD 解析的核心采样表示，会**破坏 `trace.json` 的既有格式**
（既有消费者如外部 golden model 依赖当前的 `values` 数组形状）。这不是
本轮能在保证质量下完成的。

**记录为已确认的缺口**，而不是硬做一个"能跑但比对全是假差异"的闭环。

## 当前可用的替代路径

变异回归仍可做，但要**在 Python 侧做格式归一化**后再比对：

```python
# 把 observed 的二进制串转 int，把 captured 的八进制串转 int，再比
def _to_int(s):
    return int(s, 2) if set(s) <= set("01") else None
```

这样能正确检出变异（实测基线 `0x11/0x1000` vs 变异 `0x1001/0x11000` 不同）。
但这属于**调用方的责任**，工具本身未提供。

## 沉淀

1. **"能跑通"不等于"能比对"。** 回放 driver 能编译、能跑、能输出
   `TRACE_REPLAY_DONE`，但 captured 与 observed 的格式/对齐不一致，逐值
   比对全是假差异。这与 238（反压的观测语义）同族：**比对层的隐含假设
   没被显式化**。
2. **捕获格式与回放格式由不同代码路径产生，天然会漂移。** captured 走
   `parse_vcd_traces → sample_at_edges`，observed 走 driver 里的
   `%0b` `$display`。两者都"忠实重放"，但格式不同。**同一份数据的两条
   产出路径必须约定同一表示。**
3. **知道何时不修是能力的一部分。** 改 VCD 核心采样表示会破坏既有
   `trace.json` 消费者。记录缺口、给出调用方侧的替代路径，比硬改更负责。

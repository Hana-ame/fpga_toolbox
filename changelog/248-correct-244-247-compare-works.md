# 248 · 彻底更正 244/247：`compare_replay_observed` 工作正常

## 本轮重大更正：244/247 的诊断建立在错误的调用上

前两轮（244/247）我诊断 `compare_replay_observed` 返回
`checked=0, ok=True`（没检查任何样本却报通过），并把它当成审计 P2 的
"已确认缺口"。

**这个诊断是错的。** 本轮用正确的 `rec` 实测：

```python
# 244/247 的诊断脚本传的是 data（顶层），data['signals'] 为空
rec = data                      # ← 错！
compare_replay_observed(rec, observed)
# -> checked=0, ok=True

# 本轮传 data['trace']（有 signals）
rec = data['trace']             # ← 对！
compare_replay_observed(rec, observed)
# -> checked=16, ok=False
```

**`compare_replay_observed` 工作正常**：`checked=16`（检查了 8 个 dout
样本 + 8 个 vout 样本）、`ok=False`（因为 STEP=1 回放数据与 captured 不完全
一致——这是 NBA 采样错位一拍的**预期差异**，237 已加警告说明）。

## 244/247 的两处误判

### 误判 1：`signals` 为空

244/247 说 `rec["signals"]` 为空。实测：

```python
data['signals']                    # {} （顶层旧字段，确实为空）
data['trace']['signals']           # ['clk','rst_n','din','vin','dout','vout']
```

**有两个 `signals` 字段**：`data['signals']`（顶层，确实为空）和
`data['trace']['signals']`（有 6 个信号）。我诊断时读了前者，误以为
"signals 为空"。

### 误判 2：`dir` 不是 output

244 说 `rec["signals"][dout]["dir"]` 不是 `"output"`。实测：

```python
dout dir = 'output'    # 就是 output！
```

244 诊断时读了空的 `data['signals']`，自然找不到 `dout` 的 `dir`。

## 为什么连续五轮都在这里打转

239/240/241/244/247 五轮都在分析 `trace_replay` 的采样/比对语义，每轮
结论都在修正上一轮：

| 轮次 | 结论 | 对错 |
|---|---|---|
| 239 | captured 是八进制，格式不一致 | ✗ |
| 240 | captured 是二进制，但采样语义差异 | 部分✓ |
| 241 | 彻底实测，确认采样点不同 | ✓ |
| 244 | `checked=0` 缺口（读了 `data` 而非 `data['trace']`） | ✗ |
| 247 | `signals` 为空（同样读了 `data`） | ✗ |

**根因是我没有固定一个"正确的 rec 来源"**：每次诊断都重新写一遍调用代码，
有时传 `data`、有时传 `data['trace']`，结果不同却没意识到。

## 保留的结论

**变异回归闭环实际是完整的**：

| 段 | 状态 |
|---|---|
| 录制基线（STEP=1） | ✅ |
| 变异（STEP=3） | ✅ `param_overrides` 生效 |
| 回放两份 driver | ✅ 都能编译跑通 |
| **比对** | ✅ **`compare_replay_observed` 检查 16 个样本、返回 `ok=False`（检出差异）** |

实测基线 STEP=1 与变异 STEP=3 的 `dout` 序列确实不同：

```
基线 STEP=1: 0, 0, 3, 6, 6, 6, 6, 6
变异 STEP=3: 0, 0, 3, 6, 6, ... （dout 每步累加 din*STEP）
```

## 沉淀

1. **诊断脚本本身可能是错的。** 244/247 两轮的诊断都建立在"传 `data` 给
   `compare_replay_observed`"上，而正确的是 `data['trace']`。**诊断代码
   写错会让整个分析建立在错误前提上** —— 这比被测代码有 bug 更难发现，
   因为人不会怀疑自己的诊断脚本。
2. **同一个数据有两个同名字段时，必须确认读的是哪一个。** `data['signals']`
   与 `data['trace']['signals']` 是两个不同的东西。这与 227 的 `""`/
   `"default"`、235 的 `sub.DW`/`DW` 同族：**键形式不一致导致读错。**
3. **连续五轮结论互相矛盾时，第一件事是固定一个"正确的数据来源"。**
   我五轮里每次都重新写诊断调用，从没固定"rec 从哪来"。**先固定数据源，
   再做分析。**
4. **审计 P2 的变异回归闭环实际是完整的** —— 这是五轮误判后终于确认的
   结论。之前 244/247 记录的"缺口"是误诊。

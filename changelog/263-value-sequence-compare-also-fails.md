# 263 · 值序列比对也失败：采样语义不匹配（审计 P2，已确认未修）

## 来源：262 回退后的第二轮尝试

262 尝试"跳过 X + 容忍一拍错位"失败（仍有 5 个多拍错位）。本轮尝试
另一个方案：**按值序列比对（忽略采样时刻）**——比较两者的稳定值序列
（过滤 X 后的确定值序列）。

## 本轮尝试

```python
# 过滤 X 后的确定值序列
_exp_seq = [v for v in exp_vals if not _is_xz(v)]
_act_seq = [v for v in act_vals if not _is_xz(v)]
# 按位置比对过滤后的序列
for i in range(max(len(_exp_seq), len(_act_seq))):
    ...
```

实测结果：

```
基线 STEP=1 自比对: checked=16, skipped_x=0, ok=False, mismatch=6
  edge 3: expected=00000110(6), actual=00001000(8)
  edge 4: expected=00000110(6), actual=00001000(8)
  edge 5: expected=00000110(6), actual=00001000(8)
  edge 6: expected=00000110(6), actual=<missing>
  edge 7: expected=00000110(6), actual=<missing>
  vout edge 7: expected=0, actual=<missing>
```

**基线自比对应 `ok=True`，却 `ok=False, mismatch=6`** —— 值序列比对也
失败。

## 根因：captured 与 observed 的采样语义不同

- `expected`（captured）用 `value_at(t)` 取 posedge **生效值**（`110`=6）
- `actual`（observed）用 **NBA 采样**（`1000`=8）

两者**采样语义不同**，序列不同：
- captured: `0, 0, 11(3), 110(6), 110(6), ...`
- observed: `x, x, 0, 0, 11(3), 1000(8), 1000(8), 1000(8)`

**captured 比 observed 早一拍**（captured 在 edge 2 就是 3，observed 在
edge 4 才是 3）。这是 NBA 采样的必然结果（`r` 在 posedge 后才更新，
`dout` 在下一拍才稳定）。

## 为什么回退而不是继续改

值序列比对也失败，说明**问题不在比对算法，而在采样语义**。要让两者
一致，必须：

1. 让 driver 与 captured 用**同一采样语义**（driver 用 NBA，captured 用
   posedge 生效值——两者语言不同，改起来牵动面大）；
2. 或让 `compare_replay_observed` **容忍多拍错位**（262 试过，会让比对
   失去判别力）；
3. 或在 X 值上跳过（262 试过，不够）。

这三点都要改比对层的核心逻辑，且第 1 点是 232 反复回退的难点。**本轮
无法在保证质量下完成**，回退未验证的改动（值序列比对），保留 262 的
结论。

## 保留的结论

- `trace_replay` 的**录制→回放**链路完整可用（236/237/238/242）；
- **变异回归的比对段有一个已确认缺口**：基线（无变异无反压）比对也
  `ok=False`，**无法区分"真变异"与"采样错位噪声"**；
- 变异回归仍可做，但要在 **Python 侧做格式归一化 + 对齐**后比对
  （248 确认：基线 STEP=1 与变异 STEP=3 的 `dout` 序列确实不同）。

## 沉淀

1. **值序列比对也失败，说明问题不在比对算法，而在采样语义。** 262 试过
   "跳过 X + 容忍一拍错位"，本轮试过"值序列比对"，都失败 —— 根因是
   captured 与 observed 的采样语义不同（captured 早一拍、observed 晚一拍）。
2. **captured 比 observed 早一拍，是 NBA 采样的必然结果。** `r` 在
   posedge 后才更新，`dout` 在下一拍才稳定。这不是缺陷，而是 NBA 采样的
   固有特性。
3. **知道何时回退是能力的一部分。** 262/263 两轮尝试都失败，继续改会让
   比对失去判别力。回退、记录、留给下一轮用更清晰的设计（让 driver 与
   captured 用同一采样语义）是更负责的选择。

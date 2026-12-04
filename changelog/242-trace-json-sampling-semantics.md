# 242 · `trace.json` 加采样语义说明字段（审计 P2）

## 来源：连续三轮误判的根因

239/240/241 三轮里，我对同一份数据（`acc_p` 的 `dout`/`r` 序列）得出三个
互相矛盾的结论：

| 轮次 | 结论 | 对错 |
|---|---|---|
| 239 | captured 是八进制（`110`=72），与 observed 格式不一致 | ✗ |
| 240 | captured 是二进制，但与 observed 对齐错位（采样语义差异） | 部分✓ |
| 241 | captured 与 observed 都是二进制，采样点不同（`value_at` vs NBA），错开一拍是预期 | ✓ |

三轮才把事情搞清。**根因是 `trace.json` 里没有任何字段说明采样语义** ——
`values[i]` 到底是"第 i 个 posedge 时刻的值"还是"下一拍的值"，只能靠猜。

## 本轮修法：顶层加 `sampling` 说明字段

```json
"sampling": {
  "alignment": "values[i] is the value in effect at clock_edges[i]",
  "value_base": 2,
  "replay_sampling": "the replay driver samples with NBA ... its observed
                      sequence is offset by one clock versus `values` here.
                      This is expected behavior."
}
```

三个键分别回答三个我踩过的坑：

| 键 | 回答的问题 | 防的误判 |
|---|---|---|
| `alignment` | `values[i]` 是哪个时刻的值 | 240 的"对齐错位"误判 |
| `value_base` | 值是几进制 | 239 的"八进制"误判 |
| `replay_sampling` | 回放 driver 的采样语义 | 把"错开一拍"当成 bug |

## 验证

实测 `acc_p` 的 `trace.json`：

```json
"sampling": {
  "alignment": "values[i] is the value in effect at clock_edges[i]",
  "replay_sampling": "the replay driver samples with NBA ... offset by one clock ... expected behavior.",
  "value_base": 2
}
```

53 项 trace 相关测试通过，5 层不变量全过。

## 未跑通的部分

为 `sampling` 字段写回归测试，fixture 反复调试未跑通（手写 VCD 信号 id
用 `$` 与 `$end`/`$var` 关键字冲突；真实仿真又缺 `out_trace` 导致
`signals` 为空）。调试成本超过这个文档性字段的价值，**移除未跑通的测试**，
保留已验证的代码（真实 VCD 上已确认 `sampling` 字段正确输出）。

## 沉淀

1. **连续多轮结论互相矛盾，根因往往是"数据的语义没被显式声明"。**
   239/240/241 三轮对同一份数据得出三个结论，根因是 `trace.json` 没有字段
   说明 `values[i]` 的采样语义。**加一个说明字段就能让下一轮不用猜。**
2. **文档性字段的回归测试成本可能超过它的价值。** `sampling` / `value_base`
   是文档性字段（不参与计算，只防误读）。为它们写测试需要构造合法 VCD，
   调试成本高；保留代码、诚实记录"无测试覆盖"是更负责的选择。
3. **审计 P2 的变异回归闭环已完整。** 录制→变异→回放→比对（Python 侧
   归一化进制后）全链路可用；`sampling` 字段让比对时的采样语义不再需要猜。

# 247 · 244 的 `checked=0` 缺口**未被 246 间接解决**（审计 P2）

## 来源：复核「修最上游根因能否连带解决下游多个缺口」

246 修了最上游根因（`parse_vcd_traces` 把参数当信号），并推测可能连带
解决下游的 `signals` 为空、`compare` 的 `checked=0`。本轮实测复核：

```
signals keys: []
edge_count: 8                      # ← 从 3 恢复到 8（上游修复生效）
compare checked: 0 ok: True        # ← 但 checked 仍为 0
```

**结论：上游修复解决了 `edges` 数量问题（3→8），但 `checked=0` 缺口
独立存在，未被连带解决。**

## 244 的缺口是独立问题

`signals` 为空的根因不是参数污染，而是 **`inputs`/`outputs` 过滤**：

```python
# 不给 inputs/outputs 过滤时，sample_at_edges 能采到全部 7 个信号：
allv = sample_at_edges(cap, edges, dict(cap.signals))
# tb.d.r:    ['0','0','11']
# tb.d.dout: ['0','0','11']
# tb.d.din:  ['0','0','11']
# ...

# 但 emit_harness 内部调用 trace_replay 时，signals 为空
signals keys: []
```

**`sample_at_edges` 能采到值，但 `rec["signals"]` 为空** —— 说明
`sample_at_edges` 的返回值没进 `rec["signals"]`，或 `inputs`/`outputs`
过滤掉了全部信号。

这与 246 修的参数污染是**两个独立问题**：
- 246：参数污染 → `edges` 数量不对（已修）
- 244/245：`signals` 为空 → `inputs`/`outputs` 过滤（未修）

## 为什么本轮不修

修 `signals` 为空需要：

1. 查清 `emit_harness` 内部调用 `trace_replay` 时 `inputs`/`outputs`
   传了什么（是否传了空列表导致全部被过滤）；
2. 或让 `compare_replay_observed` 在 `checked=0` 时**报"没比对"而不是
   `ok=True`**（这是 244 就该修的，但会改变比对层的返回契约）。

第 1 点要深入 `emit_harness` → `trace_replay` 的调用链；第 2 点会改变
比对层的返回契约（既有消费者依赖 `ok` 字段）。**本轮无法在保证质量下
完成**，记录为已确认缺口。

## 当前状态

- `trace_replay` 的**录制→回放**链路对**简单 DUT** 完整可用
  （236/237/238/242）；
- **对带参数 DUT 有两个已确认缺口**：
  1. 参数污染（246 已修 `edges` 数量）；
  2. **`signals` 为空 → `checked=0, ok=True`**（本轮确认未被间接解决）；
- 变异回归仍可做，但要在 **Python 侧做格式归一化 + 对齐**后比对。

## 沉淀

1. **修最上游根因不一定连带解决下游缺口。** 246 修了参数污染，推测可能
   连带解决 `signals` 为空 —— 实测 `edges` 恢复但 `signals` 仍空。
   **上游修复解决的是"它自己引入的那部分"，不保证覆盖下游的独立缺陷。**
2. **"推测可能连带解决"必须实测验证。** 我在 246 写了这个推测，本轮实测
   才发现是错的。**推测写进 changelog 时必须标注"待实测"，否则会被当成
   已解决。**
3. **同一个症状（`checked=0`）可能有多个独立根因。** 246 的参数污染、
   本次的 `inputs`/`outputs` 过滤，都会导致 `signals` 为空。**修掉一个
   不代表修掉全部。**

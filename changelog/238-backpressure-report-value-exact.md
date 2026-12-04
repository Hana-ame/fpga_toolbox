# 238 · 反压开启时报告层没说明"观测值会偏离录制值"

## 来源：审计 P2「注入随机反压/变异」的收尾

237 在生成的 driver 源码注释里加了警告。但这轮发现**报告层（JSON 返回值）
没有同等说明**。

实测：开反压时 `vout` 在 edge 4 从 `1` 变成 `0` —— 反压本就要改变时序，
这是预期行为。但 `trace_replay` 的 JSON 返回值里**没有任何提示**说观测值
会偏离录制值。

## 为什么报告层也要说（237 只在 driver 注释里说了）

调用方（尤其 LLM 走 MCP）读的是 **JSON 返回值**，不一定会打开 driver 源码
看注释。反压会改变被压信号的时序 → DUT 状态机走不同路径 → 观测值不再等于
录制值。不说清这点，使用者会把预期内的差异当成 DUT 有 bug（假差异），
排查方向全错。

这比 218/220/221/222 的数值层假通过更隐蔽：**它发生在"解读结果"这一步**，
而不是计算步骤里。

## 修法

开反压时在 `data` 里加 `backpressure` 对象：

```json
"backpressure": {
  "signal": "vin",
  "probability": 0.5,
  "seed": 12345,
  "hold_min": 1,
  "hold_max": 4,
  "value_exact": false,
  "caveat": "random backpressure is injected on 'vin', so the DUT may
             take a different path than during recording. observed values
             will NOT match the captured waveform - compare only final
             state or protocol invariants (no deadlock, handshake
             preserved), NOT per-value equality. Disable backpressure for
             a value-exact replay."
}
```

`value_exact: false` 是机器可读的判据（调用方能程序化区分），`caveat`
是给人/LLM 读的解释。

## 验证

| 场景 | `backpressure` 键 |
|---|---|
| 开反压 | 存在，`value_exact=False`，`caveat` 含 "NOT match" |
| 不开反压 | **不存在**（不制造噪音） |

新增 `test_backpressure_report_marks_value_exact_false`，两条独立断言。

**注入验证**：删掉 `value_exact` / `caveat` → 测试立刻红；复原 → 绿。

## 沉淀

1. **driver 注释与报告层是两条独立的消费路径。** 237 修了 driver 源码
   注释，但这轮发现报告层（JSON）没有同等说明。调用方走 MCP 时读的是
   JSON——**修一层不修另一层就是层间不一致**（同 219/237 的教训）。
2. **"解读结果"这一步的假通过更隐蔽。** 数值层的假通过（X 当值、分母错）
   至少还在计算里；解读层的假通过发生在使用者脑子里，连工具自己都"没错"。
   所以报告层的每一句话都要在当前配置下成立。
3. **机器可读判据 + 人读解释要成对出现。** `value_exact: false` 让调用方
   能程序化区分，`caveat` 给人/LLM 读——缺一个都会让另一类消费者吃亏。

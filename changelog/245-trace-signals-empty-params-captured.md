# 245 · `trace_replay` 的 `signals` 为空（`compare_replay_observed` 的 `checked=0` 根因，审计 P2）

## 来源：244 结尾点明的「`rec["signals"][dout]["dir"]` 为什么不是 output」

244 确认 `compare_replay_observed` 返回 `checked=0, ok=True`（没检查任何样本
却报通过）。本轮实测定位根因，**发现比 244 的判断更深一层**。

## 实测：`rec["signals"]` 为空（不是 dir 不对）

244 的判断是"`rec["signals"][dout]["dir"]` 不是 `output`"。本轮实测：

```python
r = trace_replay(..., out_trace=..., out_driver=...)
rec["signals"]        # -> {}   （空的！）
rec["input_signals"]  # -> ['tb.d.clk', 'tb.d.din', 'tb.d.rst_n', 'tb.d.vin']
rec["output_signals"] # -> ['tb.d.dout', 'tb.d.vout']
```

**`signals` 整个是空的**，不是 `dir` 不对。`input_signals`/`output_signals`
正确识别了 6 个信号，但它们没进 `rec["signals"]`。

## 为什么 `signals` 为空

`rec["signals"]` 由 `sample_at_edges(cap, edges, inputs)` 填充。而实测
`edges` 只有 **3 个**（正常应是 8 个）：

```python
cap.signals.keys()  # 含 tb.d.STEP, tb.d.WIDTH, tb.d.clk, tb.d.din, ...
edges               # [5000, 15000, 25000]   ← 只有 3 个
```

`STEP`/`WIDTH`（**模块参数**）被 `parse_vcd_traces` 当成信号捕获了 —— 它们
出现在 VCD 里是因为 `$dumpvars(0, tb)` 把整个层次都 dump 了，包括参数。

这导致 `find_clock_edges` 匹配时钟时可能选中错误的信号，`edges` 数量不对，
进而 `sample_at_edges` 返回的 `in_vals`/`out_vals` 也异常。

## 为什么本轮不修

修这个缺口需要：

1. 让 `parse_vcd_traces` **排除参数**（`STEP`/`WIDTH` 不是信号，是编译期
   常量）—— 但怎么区分"参数"与"信号"需要看 VCD 里它们的 `$var` 类型；
2. 修 `find_clock_edges` 的时钟匹配（参数被当信号后可能干扰时钟识别）；
3. 处理 captured 与 observed 的采样错位（239/240/241 反复确认）。

第 1 点会改 `parse_vcd_traces` 的核心捕获逻辑，**影响所有依赖它的工具**
（`diagnose_waveform`、`trace_replay`）。本轮无法在保证质量下完成，
记录为已确认缺口。

## 当前状态

- `trace_replay` 的**录制→回放**链路对**简单 DUT**（无参数、信号少）完整
  可用（236/237/238/242）；
- **对带参数的 DUT 有一个已确认缺口**：模块参数被当信号捕获，`edges` 数量
  不对，`rec["signals"]` 为空，`compare_replay_observed` 返回
  `checked=0, ok=True`（假通过）；
- 变异回归仍可做，但要在 **Python 侧做格式归一化 + 对齐**后比对（本轮
  实测：基线 STEP=1 与变异 STEP=3 的 `dout` 序列确实不同，变异可检出）。

## 沉淀

1. **244 的判断浅了一层。** 244 说"`dir` 不是 output"，本轮实测发现
   `signals` 整个为空 —— **症状比诊断的更早出现**。这印证了 241 的沉淀：
   连续多轮结论互相矛盾时，应停下来做一次彻底实测（列出 `cap.signals` 的
   全部键 + `edges`），而不是在错误的假设上继续推。
2. **`$dumpvars(0, tb)` 会把参数也 dump 进 VCD。** 真实工程里模块参数
   （`STEP`/`WIDTH`）会出现在 VCD 的信号列表里，`parse_vcd_traces` 若不
   区分参数与信号，就会把编译期常量当运行期信号 —— 这会让时钟识别、采样、
   比对全线受影响。
3. **`edges` 数量异常是最早的信号。** 正常 8 个时钟沿只剩 3 个，这是
   最容易发现的异常（不需要理解内部逻辑）。**早期发现数量异常就要停下
   查根因**，而不是继续在错误的 edges 上做后续分析。

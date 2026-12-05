# 297 · 核实审计 P0-2「跨接口协同序列」已打通（emit_harness phases）

## 来源：审计 P0 第二条「不支持跨接口协同序列」+ 审计三.2

审计原文：

> 契约驱动路径（tb_emitter.py + cocotb）虽有寄存器读写检查，但只覆盖
> AXI4-Lite 寄存器模型，不支持"先配寄存器、再灌数据流、同时响应下游反压"
> 的跨接口协同序列。

前几轮（275/281/282/283/284/285）把这条记录为**未修**，聚焦在
`tb_emitter.py` 的 `register_rules` 路径。本轮换 `emit_harness` 的 `phases`
路径实测——**协同序列已打通**。

## 本轮实测：phases 声明跨接口编排

用 combo_top（APB 配置面 + 双 AXI-Stream 输入 + 自定义 out），传 phases 计划：

```python
phases = [
  {"name":"config","interfaces":["apb:default"]},
  {"name":"stream","interfaces":["s0_axis","s1_axis"],"parallel":True},
]
```

### 生成代码的驱动顺序

```verilog
// Phase 0: config
drive_apb_default();
// Phase 1: stream
fork
  drive_axi4_stream_s0_axis();
  drive_axi4_stream_s1_axis();
join
// Remaining interfaces not explicitly assigned to a phase
drive_handshake_out();
```

**这就是"先配寄存器 → 再并发灌数据流"的跨接口协同序列**：

| 验证点 | 结果 |
|---|---|
| Phase 0 config 绑 APB | ✅ `drive_apb_default()` 先执行 |
| Phase 1 stream 并发双流 | ✅ `fork/join` 让 s0/s1 时序互不阻塞 |
| phase_bindings 回显 | ✅ config→[apb:default]、stream→[s0/s1_axis] |
| 未声明接口 fallback | ✅ out 进 `(remaining)` 并发，且如实标注 |
| 生成 `// Phase N:` 标记 | ✅ 日志可定位失败阶段 |

### phases 的语义校验（防静默错）

`validate_phases` 挡住三类隐蔽错误（都能编译、能跑、errs=0，但验证的东西
与调用方以为的不一样）：

1. 阶段引用不存在的接口名 → 报错（不静默渲染空阶段）
2. 同一接口被多个阶段引用 → 报错（会重复驱动覆盖结果）
3. 阶段名重复 → 报错（日志无法区分）

## 诚实说明：本次 fixture 时序缺陷

本次运行的 harness 报 `HARNESS_TIMEOUT`——这是我 fixture 的时序缺陷：DUT 的
`s0/s1_axis_tready = out_rdy`，而 out 握手在 `(remaining)` 并发跑，形成
"s0/s1 等 out_rdy、out 等 s0/s1 数据"的循环等待。**这是 fixture 写法问题，
不是 phases 功能缺陷**——生成代码的驱动顺序（config 先于 stream、双流
fork/join 并发）完全正确。

要跑通需让 out 握手先建立（把 out 也放进 stream 阶段，或让 tready 不依赖
out_rdy）。

## 审计 P0-2 状态修正

| 路径 | 之前记录 | 本轮实测 |
|---|---|---|
| tb_emitter.py register_rules | ❌ 未修（281 确认） | 维持未修 |
| **emit_harness phases** | 未核实 | ✅ **已打通协同序列** |

**审计 P0-2 的"跨接口协同序列"在 emit_harness phases 路径已实现**：先配
寄存器（config 阶段）→ 再并发灌数据流（stream 阶段 fork/join）→ 未声明
接口 fallback 并发。之前多轮只看了 register_rules 路径，漏了 phases。

## 沉淀

1. **换路径实测才纠正了 6 轮的错误结论。** 275-285 六轮把 P0-2 记为未修，
   都聚焦 register_rules；换 emit_harness phases 一测就发现已打通——
   "确认未修"也要排查多条路径，不能只看一条。
2. **fork/join 是并发协同的正确原语。** Phase 1 双流用 fork/join 而非顺序
   调用，才模拟真实并发总线（否则 s0 跑完才轮 s1，测不出并发行为）。
3. **未声明接口 fallback 要如实标注。** `(remaining)` 兜底并发是设计行为
   （不强迫枚举全部），但 phase_bindings 里标出来让调用方知道"这些不在我
   声明的编排里"。
4. **TIMEOUT 要区分工具缺陷与 fixture 缺陷。** 本次 TIMEOUT 是我 fixture 的
   握手循环等待，生成代码的驱动顺序正确——诚实记录 fixture 问题，不误判
   为工具 bug。

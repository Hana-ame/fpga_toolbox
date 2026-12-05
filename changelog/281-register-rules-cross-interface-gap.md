# 281 · 审计二.2 最后一环：register_rules 路径不支持跨接口协同序列（审计 P0-2，已确认未修）

## 来源：审计二.2 的最后一环

审计 P0 第二条：

> 契约驱动路径（tb_emitter.py + cocotb）虽有寄存器读写检查，但只覆盖
> AXI4-Lite 寄存器模型，不支持「先配寄存器、再灌数据流、同时响应下游
> 反压」的跨接口协同序列。

本轮实测核实 `tb_emitter.py` 的 `_emit_cocotb` 寄存器路径，确认**这个
缺口仍然存在**。

## 实测：register_rules 路径是 AXI4-Lite 专用

`_emit_cocotb` 生成的 cocotb 测试只覆盖：

```python
m = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), ...)

# Phase 2: reset value + write/readback
for r in REGS:
    # reset_value / rw_write_readback / ro_immutable
    ...

# Phase 3: illegal address checks
```

**只有 AXI4-Lite 寄存器读写**，不支持「先配寄存器、再灌数据流、同时响应
下游反压」的跨接口协同序列。

## 三个子项

| 子项 | 状态 |
|---|---|
| 先配寄存器（配置面） | ⚠️ register_rules 路径只覆盖 AXI4-Lite 寄存器读写，不支持跨接口协同 |
| 再灌数据流（数据面） | ⚠️ register_rules 路径不灌数据流（只做寄存器读写） |
| 同时响应下游反压（下游） | ⚠️ register_rules 路径不响应下游反压 |

**三个子项都未实现**。这是审计 P0 第二条说的「不支持跨接口协同序列」。

## 为什么本轮不修

修这个缺口需要：

1. 让 `tb_emitter.py` 的 `register_rules` 路径支持**跨接口协同序列**
   （先配寄存器、再灌数据流、同时响应下游反压）—— 这需要重构
   `_emit_cocotb` 的生成逻辑，从"只做寄存器读写"扩展到"跨接口协同"；
2. 需要支持多种数据面接口（AXI4-Stream、AXI4-Full 等）；
3. 需要支持下游反压响应。

**这是审计 P0 第二条的最后一环，是一个结构性重新设计**。本轮无法在
保证质量下完成，记录为已确认缺口。

## 当前状态

- `tb_emitter.py` 的 `register_rules` 路径是 AXI4-Lite 专用，只覆盖
  寄存器读写（reset_value / rw_write_readback / ro_immutable），不支持
  跨接口协同序列；
- 工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计 P0 第二条的最后一环未修。** `tb_emitter.py` 的 `register_rules`
   路径是 AXI4-Lite 专用，不支持「先配寄存器、再灌数据流、同时响应下游
   反压」的跨接口协同序列。
2. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进——审计时的判断可能已过时（本例：审计说"不支持跨接口协同
   序列"，实测确认仍不支持）。
3. **`_emit_cocotb` 只做寄存器读写，不灌数据流、不响应下游反压。**
   这三个子项都未实现，是审计 P0 第二条说的「不支持跨接口协同序列」。

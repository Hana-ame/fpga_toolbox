# 252 · 核实审计一.3「厂商原语/加密 IP 无法自动桩化」已修

## 来源：审计一.3「应用于真实大项目的工程困难」

审计原文：

> 厂商原语 / 加密 IP / 混合语言（VHDL）无法自动桩化。对 Xilinx/Intel
> 原语（如 MMCM、XPM_FIFO、IBUFDS、GTY）或加密 IP，resolve_deps 目前
> 只报 W102 并标记 closure_is_complete: false。在真实项目里做分段测试，
> 必须支持挂载原语仿真库路径，或为不可见子模块自动生成端口级黑盒
> Stub/Mock。

## 本轮核实：前半段已修

实测 `emit_harness` 带 `stub_unresolved=True` 时，为不可见子模块自动生成
端口级黑盒 Stub：

```python
r = emit_harness(rtl_file=..., stub_unresolved=True)
# stubbed_modules: ['IBUFDS', 'unknown_sub']
# 生成：
#   stubs/IBUFDS_stub.sv
#   stubs/unknown_sub_stub.sv
```

**Stub 能编译通过**（`iverilog -g2012` 编译 exit 0）—— 这是审计一.3 的
核心（"生成的脚本就会编译失败"已不成立）。

## 审计一.3 的三个子项

| 子项 | 状态 |
|---|---|
| 为不可见子模块自动生成端口级黑盒 Stub | ✅ **已修**（`stub_unresolved=True`） |
| 挂载原语仿真库路径 | 未核实（需真实厂商库） |
| VHDL 混合工程 | 未核实（需 VHDL 工具链） |

**核心子项（自动 Stub）已修**。后两个子项需要真实厂商库/VHDL 工具链，
本地无法实测。

## 顺带发现：`emit_testbench` 不接受 `stub_unresolved`

实测 `emit_testbench` 不接受 `stub_unresolved`（只有 `resolve_deps` 和
`emit_harness` 接受）。这不是缺陷：`emit_testbench` 走协议模板路径，
`emit_harness` 走通用多端口路径 —— **两者是互补的**（同 251 的
`canonical_iface.py` 与 `generic_iface.py`）。

## 当前状态

审计一.3 前半段已修：`emit_harness` 带 `stub_unresolved=True` 时为不可见
子模块（厂商原语/加密 IP/未知子模块）自动生成端口级黑盒 Stub，且 Stub
能编译通过。后两个子项（原语仿真库路径、VHDL）需真实厂商库/VHDL 工具链，
本地无法实测。

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计一.3 的核心子项（自动 Stub）已修。** `emit_harness` 带
   `stub_unresolved=True` 时为不可见子模块自动生成端口级黑盒 Stub，且
   Stub 能编译通过 —— 审计说"生成的脚本就会编译失败"已不成立。
2. **两个工具的参数集不同是设计而非缺陷。** `emit_testbench`（协议模板）
   不接受 `stub_unresolved`，`emit_harness`（通用多端口）接受 —— 两者
   互补，同 251 的 `canonical_iface.py` 与 `generic_iface.py`。
3. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进 —— 审计时的判断可能已过时（本例：审计说"无法自动桩化"，
   实测已能自动生成 Stub 并编译通过）。

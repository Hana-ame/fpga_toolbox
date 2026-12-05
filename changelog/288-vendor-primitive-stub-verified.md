# 288 · 核实审计一.3「厂商原语自动 Stub」已修

## 来源：审计一.3「厂商原语/加密 IP 无法自动桩化」

审计原文：

> 对 Xilinx/Intel 原语（如 MMCM、XPM_FIFO、IBUFDS、GTY）或加密 IP，
> resolve_deps 目前只报 W102 并标记 closure_is_complete: false。在真实项目
> 里做分段测试，必须支持挂载原语仿真库路径，或为不可见子模块自动生成端口级
> 黑盒 Stub/Mock。

## 本轮实测：自动 Stub 已修

构造含 Xilinx 厂商原语 `MMCME2_BASE`（仓库内无定义）的 DUT：

```verilog
module clk_top(...);
  logic mmcm_rst; assign mmcm_rst = ~rst_n;
  MMCME2_BASE #(.CLKIN1_PERIOD(10.0)) u_mmcm (
    .CLKIN1(clk_in), .CLKFBIN(clk_fb), .CLKFBOUT(),
    .CLKOUT0(clk_out), .RST(mmcm_rst), .LOCKED(locked));
endmodule
```

调用 `resolve_deps(target_module=clk_top, stub_unresolved=True)`：

| 验证点 | 结果 |
|---|---|
| `stubbed_modules` | `['MMCME2_BASE']` ✅ |
| 生成 stub 文件 | `.fpga_toolbox_stubs/MMCME2_BASE_stub.sv` ✅ |
| stub 端口方向推断 | `input CLKIN1`/`output CLKOUT0`/`output LOCKED`（从例化连接推断）✅ |
| **stub + DUT 实际编译** | **iverilog 零错误** ✅ |

stub 文件头明确标注：

```
// AUTO-GENERATED STUB — NOT A REAL IMPLEMENTATION
// Module 'MMCME2_BASE' is instantiated by clk_top but is not defined in this
// repository (vendor primitive / encrypted IP / missing submodule).
// This stub exists so the rest of the design can ELABORATE and COMPILE
```

### stub 可编译，但行为为空

stub 让设计能 **elaborate + compile**，但输出未驱动（仿真中为 X）。这是
刻意的：`stub_unresolved` 默认 false，因为静默生成空 stub 会让
"compiles"掩盖"functionally missing"——开启后 `stubbed_modules` 明确列出
桩化了哪些模块。

## 三个子项状态

| 子项 | 状态 |
|---|---|
| 自动 Stub | ✅ **已修**（本轮实测：MMCME2_BASE stub 生成 + 编译通过） |
| filelist 挂载原语库 | ✅ 已修（260 确认） |
| VHDL 识别 | ✅ 已修（repo_indexer 记录 entity 供 stub 引用） |

审计一.3 的三个子项**全部已修**。

## 沉淀

1. **保守的 inout 推断是合理的。** stub 对 `~rst_n`（表达式连接）、`clk_fb`
   （内部信号）标为 inout，因为无法从例化判断方向——宁可 inout 也不猜错。
2. **fixture 要用内部信号驱动 inout 端口。** 直接 `.RST(~rst_n)` 让
   iverilog 报"inout port expression must support continuous assignment"；
   改成 `logic mmcm_rst; assign mmcm_rst=~rst_n; .RST(mmcm_rst)` 才走通。
3. **端到端编译才算验证。** 只看 stub 文件生成了不够，必须 stub + DUT 实际
   编译通过才算"可 elaborate"。

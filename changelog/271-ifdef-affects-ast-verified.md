# 271 · 核实审计一.1 核心子项「-D 宏定义影响 AST」已修

## 来源：审计一.1「缺少编译上下文」的核心子项

审计原文：

> 真实 RTL 严重依赖 `ifdef SIMULATION / `ifdef FPGA 切换端口和例化，
> 缺宏会导致 AST 与实际综合/仿真形态不一致

## 本轮实测：已修

实测 `ifdef` 影响**端口**（审计说的"端口数都可能不同"）：

```verilog
module ifdef_dut (input logic clk, input logic [7:0] a, output logic [7:0] y
`ifdef SIMULATION
  , input logic sim_en
`endif
  );
`ifdef SIMULATION
  assign y = sim_en ? a : 8'd0;
`else
  assign y = a;
`endif
endmodule
```

| 调用 | 端口 | 结论 |
|---|---|---|
| 不传 -D（无 SIMULATION） | `clk, a, y`（3 个） | ✅ |
| 传 -D SIMULATION | `clk, a, y, sim_en`（4 个） | ✅ |

**宏定义确实影响 AST** —— 不传 -D 时端口少，传 -D 时端口多。这是审计一.1
说的"端口数都可能不同"。

## 审计一.1 的三个子项

| 子项 | 状态 |
|---|---|
| -D 宏定义影响 AST | ✅ **已修**（本轮实测：不传 -D 时 3 个端口，传 -D 时 4 个） |
| .f filelist | ✅ 已修（260 确认 filelist 可指定原语库） |
| -I 顺序控制 | ✅ 已修（268 确认 `inc_dirs`） |
| 同名 header 按 basename 覆盖 | ✅ 已修（250 确认 `headers` 按相对路径索引） |

**审计一.1 的三个子项全部已修**。

## 当前状态

审计一.1 的三个子项全部已修：

- -D 宏定义影响 AST（本轮实测：不传 -D 时 3 个端口，传 -D 时 4 个）✅
- .f filelist（260 确认 filelist 可指定原语库）✅
- -I 顺序控制（268 确认 `inc_dirs`）✅
- 同名 header 按 basename 覆盖（250 确认 `headers` 按相对路径索引）✅

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计一.1 的三个子项全部已修。** -D 宏定义影响 AST（本轮实测）、
   .f filelist（260）、-I 顺序控制（268）、同名 header 覆盖（250）。
2. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进——审计时的判断可能已过时（本例：审计说"缺宏会导致 AST 与
   实际形态不一致"，实测已能通过 -D 切换端口数）。
3. **fixture 要让 `ifdef` 影响端口，而不是内部信号。** 我第一版 fixture
   在 `ifdef` 里加了内部信号 `tmp`，但端口没变——这不满足审计说的"端口数
   都可能不同"。第二版改成 `ifdef` 影响**端口**（多了 `sim_en`），才真正
   验证了审计说的"端口数都可能不同"。

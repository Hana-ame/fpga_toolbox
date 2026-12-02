# 163 — 用 20 个 Verilog 变体探测：CDC 两个静默漏检

## 为什么换方法

前几轮我用**真实报告格式**去探测解析器（`changelog/162`），效果好。这轮把同样的
思路用到 RTL 输入侧：造 **20 个风格差异很大的 Verilog/SystemVerilog 变体**，
逐个跑所有工具，再对照手写期望。

变体覆盖：纯组合、同步复位、异步复位 + 复位同步器、正确 2FF 同步器、危险 8bit
跨域、AXI4-Lite 从机、APB 从机、SV interface + modport、参数化 + generate、
FSM + enum、存储器推断、三态、宏 + ifdef、层次化、函数/结构体/package、
Verilog-2001 旧式语法、generate if、门控时钟、格雷码跨域、多驱动 lint 目标。

## 大部分"不一致"是我的期望写错了

这一点先说清楚，因为它是这类探测的主要产出形式：

| 变体 | 我的期望 | 实际 | 结论 |
|---|---|---|---|
| v06 AXI-Lite | 21 端口 | 18（16 信号 + aclk + aresetn） | **我数错** |
| v07 APB | 9 端口 | 10 | **我数错** |
| v14 层次化顶层 | 无时钟 | `clk` | **我数错**（顶层确实有 clk） |
| v20 多驱动 | 4 端口 | 3 | **我数错** |
| v05 8bit 跨域 | 应报危险 | 不报 | **期望错**（见下） |

只有 2 个站得住。**先怀疑自己的假设**——这个习惯已经在 `dut$` 那次、
QoR「最差角是否该让 ok=false」那次反复救过我。

### v05 为什么不是 bug

```verilog
module v05(input logic clk_a, clk_b, input logic [7:0] cnt_a, output logic [7:0] cnt_b);
  always_ff @(posedge clk_b) cnt_b <= cnt_a;
endmodule
```

`clk_a` **声明了但从未被任何寄存器使用**，`cnt_a` 只是普通输入端口。工具无从知道
`cnt_a` 属于 `clk_a` 域——它可能是同域普通输入。判成单域是**正确的边界**。

我最初把"没报危险"当成缺陷，是把「设计者的意图」当成了「工具能推断的信息」。

## 缺陷 1：死寄存器让整个时钟域消失

有了上面 v05 的教训，我把 `clk_a` 改成**真的被使用**，但只是死寄存器：

```verilog
module d_real(input logic clk_a, clk_b, input logic [7:0] cnt_a, output logic [7:0] cnt_b);
  logic [7:0] perf_cnt;
  always_ff @(posedge clk_a) perf_cnt <= perf_cnt + 8'd1;  // 死寄存器（未接出）
  always_ff @(posedge clk_b) cnt_b <= cnt_a;               // 8bit 跨域
endmodule
```

结果：

```
clock_domains: ['clk_b']
multi_clock:   false
crossings:     0
codes:         []
```

**8bit 跨域完全漏检，而且不报错。** `ok: true`、`multi_clock: false` —— 调用方会
以为这是个单时钟的干净设计。

根因在 Yosys 脚本：

```python
script = f"read_verilog -sv ...; {top_cmd} proc; opt; write_rtlil"
                                                     ^^^ 含 opt_clean
```

`opt` 包含 `opt_clean`，会删掉**输出未被使用的寄存器**。clk_a 域唯一的寄存器是死的
-> 整个域从 RTLIL 里消失 -> `clk_domains` 自然没有它 -> 该域信号的跨域无处可查。

实测各脚本对同一文件：

```
proc; opt; write_rtlil        -> CLK signals: ['clk_b']          # clk_a 被删
proc; write_rtlil             -> CLK signals: ['clk_a', 'clk_b']
proc; opt_expr; write_rtlil   -> CLK signals: ['clk_a', 'clk_b']
```

修法：`opt` -> `opt_expr`（只做常量折叠/简单化简，**不删 cell**）。

### 副作用：门控时钟同源识别坏了

换成 `opt_expr` 后，`test_detect_cdc_ignores_gated_clock_derived_from_same_source`
立刻红：

```
门控时钟不该报跨域: [{'dff': 'q2', 'dest_clk': 'gclk', 'source_reg': 'q1',
                      'source_clk': 'clk', 'risk': 'HIGH'}]
```

根因：`opt_expr` 把 `assign gclk = clk & enable` 的 `$and` 输出落到**自动生成的
中间线名**上：

```
# proc; opt
cell $and ...  connect \Y \gclk

# proc; opt_expr
cell $and ...  connect \Y $and$/path:4$1_Y
connect \gclk $and$/path:4$1_Y          <- 间接连接
```

`_parse_rtlil_derived_clocks` 的正则是 `connect\s+\\(\S+)\s+\\(\S+)`，要求右侧也以
`\` 开头。自动线名是 `$...`，匹配不上 -> A/B 输入丢失 -> 同源判定失效 -> `gclk`
被当成独立时钟域。

修法：正则右侧放宽为 `(\S+)`，并补一遍「间接连接转发」——把
`$auto_line -> {ins}` 的驱动关系转给真实信号名。

**两个性质必须同时成立**，这是这类修改最容易顾此失彼的地方：

```
门控时钟(同源)     clocks=['clk','gclk']  xings=0  same_src=1  codes=[]      ✓
纯寄存器总线跨域   clocks=['clk_a','clk_b'] xings=1            codes=[E092,E093] ✓
```

## 缺陷 2：总线型输入端口全部不被识别

顺着"端口输入直接跨域"这条线查下去，发现更基础的问题。

RTLIL 里端口声明**只给多位端口加 `width N`**：

```
wire input 1 \clk                 <- 单 bit
wire width 8 input 3 \ext_bus     <- 多位
```

而解析用的是：

```python
re.match(r"\s*wire\s+input\s+\d+\s+(\S+)", line)
```

只匹配单 bit 形式。**所有总线型输入端口都识别不到。**

复位检测此前没暴露它——复位几乎总是 1 bit，所以 `input_ports` 集合一直"看起来够用"。
但用在数据通路上就完全失效：

```
多域 + 8bit 输入端口直接采样 -> port_input_crossing_count = 0（漏检）
```

两处用法（复位分析、端口跨域）都有同一个 bug，统一到 `_RTLIL_INPUT_RE`：

```python
_RTLIL_INPUT_RE = re.compile(r"\s*wire(?:\s+width\s+\d+)?\s+input\s+\d+\s+(\S+)")
```

## 补盲区：多域设计里的端口输入采样

修好端口识别后，一个新的判断要做：**端口输入直接跨域采样该不该报错？**

不该直接报 E092/E093。端口的时钟域**无法从本模块 RTL 推断**（由顶层例化方决定）。
而单时钟域设计里「输入端口直接进寄存器」是绝大多数设计的常态——一律报错会制造
海量噪音，把工具变成没人看的东西。

折中且诚实的做法：**只在设计已被确认是多时钟域时**，把这类路径放进
`port_input_crossings`，以 **INFO** 呈现：

```
port_input_crossings: [
  {dff: 'dout', port: 'ext_bus', dest_clk: 'clk_b', risk: 'INFO',
   note: "An input port is sampled directly into the destination clock domain
          with no synchronizer. The port's own clock domain cannot be inferred
          from this module, so this is reported as INFO rather than an error..."}
]
```

信息给到，判断权交给调用方 —— 与「解析器如实报告、门禁由调用方声明」同一分层
（这个分层原则上一轮刚从「最差角是否该让 ok=false」那次确立）。

单域设计验证为零噪音：`port_input_crossing_count == 0`。

## 反假绿（3 项注入，全部确认会红）

```
1. 脚本改回 proc; opt
   -> "死寄存器所在时钟域不能消失（opt 会删死 DFF）; got clock_domains=['clk_b']"
2. 端口正则改回不支持 width
   -> "多域设计中 8bit 输入端口的直接采样必须被记录; got 0"
3. 移除别名转发（门控时钟回归）
   -> "门控时钟不该报跨域: [{'dff': 'q2', 'dest_clk': 'gclk', ...}]"
```

注入后必须清 `__pycache__`——上一轮踩过陈旧字节码造成假失败。

## 测试

新增 `test_detect_cdc_dead_register_and_bus_ports`（注册到 `main()`），断言：

1. 死寄存器所在时钟域不消失，且识别为多域
2. 多域设计中 8bit 输入端口的直接采样必须被记录，且为 INFO 级
3. 寄存器→寄存器的 8bit 跨域**仍报 E093**（新逻辑不能吞掉原有告警）
4. 单域设计不产生端口跨域噪音
5. `_RTLIL_INPUT_RE` 对单 bit / 多位 / 捕获组的直接断言

## 变更清单

- `fpga_toolbox/eda/cdc.py`
  - Yosys 脚本 `proc; opt` -> `proc; opt_expr`（保留死寄存器所在时钟域）
  - +`_RTLIL_INPUT_RE`：容忍可选 `width N`，两处用法统一
  - `_parse_rtlil_derived_clocks`：连接右侧放宽为 `(\S+)` + 间接连接别名转发
  - +`port_input_crossings` / `port_input_crossing_count`（多域时的 INFO 级提示）
- `tests/test_eda_tools.py`：+`test_detect_cdc_dead_register_and_bus_ports`（5 组断言 + 注册）

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_eda_tools.py` → ALL EDA TOOL TESTS PASSED
- `python tests/test_regression.py` → ALL CHECKS PASSED
- zero-EDA 模拟（stub 全部 EDA 工具）→ 同样 PASS
- `verify_invariants.py --fast` → 5 层全 PASS
- `python -W error::SyntaxWarning` → 无警告

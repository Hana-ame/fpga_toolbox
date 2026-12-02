# XDC/SDC 约束文件变体（用于探测 `lint_constraints` 的语义盲区）

约束文件是「静默通过」的重灾区：一个拼错的 `create_clock`、一个被覆盖的周期、
一个不挂时钟的 `set_input_delay`，工具链都**不会失败**——它照样出一份
「clean」的时序报告，而设计实际上完全没被约束。

这批变体与 `../rtl_variants/` 同一思路：每个文件是一种真实的约束写法或
一种真实的失效形态，用它们探测工具是否漏报/误报。

## 变体清单

正确写法（**不允许**报任何诊断）：

| 文件 | 说明 |
|---|---|
| `x01_vivado_ok.xdc` | Vivado 风格：create_clock + input/output delay |
| `x02_sdc_ok.xdc` | SDC/DC 风格：create_clock + uncertainty + false_path |
| `x12_continuation.xdc` | 多行续行 `\` + 行尾 `#` 注释（注释里的 `//` 不能切断命令） |
| `x13_real_project.xdc` | 真实工程：多时钟、generated clock、clock_groups、multicycle |
| `x14_pins_target.xdc` | `create_clock` 目标用 `get_pins`（合法，与 get_ports 不同） |
| `x15_waveform.xdc` | 带 `-waveform {0 5}` |
| `x17_custom_name.xdc` | `-name` 与端口名不同（真实工程常态） |
| `x18_semicolon.xdc` | 分号分隔的多条命令在同一行 |
| `x19_clock_groups_partial.xdc` | clock_groups 只列部分时钟（**合法**，不是缺陷） |
| `x20_tcl_variable_period.xdc` | `-period $PERIOD`（Tcl 变量，**不能**报 E101） |
| `x21_braced_clock_name.xdc` | `-name {my clk}` 花括号包裹 |

失效形态（**必须**报对应诊断码）：

| 文件 | 期望 | 说明 |
|---|---|---|
| `x03_typo_port.xdc` | E100 (+W114) | 端口拼错（需 `rtl_file: top_for_e100.sv`） |
| `x04_no_period.xdc` | E101 | 缺 `-period`，时钟被忽略 |
| `x05_neg_period.xdc` | E101 | 负周期 |
| `x06_no_clock.xdc` | E102+E105+W110 | 完全没有 `create_clock` |
| `x07_dup_clock.xdc` | E103 | **同一端口被两个不同名时钟约束**（静默覆盖） |
| `x08_unknown_clock.xdc` | E102 | 引用从未创建的时钟 |
| `x09_gen_no_source.xdc` | E104 | `create_generated_clock` 缺 `-source` |
| `x10_all_clocks_fp.xdc` | W111 | `set_false_path` 两端全通配 |
| `x11_datapath_only.xdc` | W112 | `-datapath_only` 无配套 clock_groups/false_path |
| `x16_delay_no_clock.xdc` | W115 | `set_input_delay` 缺 `-clock` |

## 两个在探测中发现的真实缺陷

1. **E103 只查时钟名、不查目标端口**（`x07_dup_clock.xdc`）
   ```
   create_clock -period 10 -name sys_clk  [get_ports clk]
   create_clock -period 20 -name sys_clk2 [get_ports clk]   # 静默覆盖
   ```
   旧实现得到 `codes=[]`（完全静默）。Vivado/DC 对同端口重复约束只警告，
   后一条覆盖前一条 —— 设计实际跑在 20ns 而不是以为的 10ns，报告却"干净"。

2. **E101 对 Tcl 变量误报**（`x20_tcl_variable_period.xdc`）
   真实工程的 `-period` 极少是字面量，几乎都是 `$PERIOD` 或
   `[expr 1e9/$FREQ]`。旧实现直接 `float(period)` 抛 ValueError 就报
   「不是正数」—— 把一份完全正确的约束判成错误。**误报比漏报更伤**：
   它会让用户学会忽略这个工具的 E101。

   修法：只对**字面量**做数值判定。`$x` / `[expr ...]` 明显是 Tcl 求值，
   静态不可判定，只记统计；裸标识符（`-period PERIOD`）则要求本文件确有
   `set PERIOD ...` 声明才放过 —— 否则 `-period abc` 会借这条规则蒙混过关
   （实测确认过这个过度放宽）。

## 已知的「不报」判断（刻意）

`x19_clock_groups_partial.xdc` 里 3 个时钟只有 2 个进了 clock_groups。
**这不是缺陷**：没有进任何 group 的时钟之间走默认的同步分析，是合法的约束
写法。硬报会制造噪音。

同理，`lint_constraints` 不做「时钟频率是否满足设计需求」这类判断——那需要
综合/时序信息，超出静态文本分析的范围。

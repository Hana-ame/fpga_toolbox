# 202 · 内置解析器补预处理器：`-D` / `` `ifdef `` 在零 EDA 路径上生效

## 这条是 CI 抓出来的，本地（有 slang）永远看不到

push `232e87c` 后 CI 结果：**8 个 job 里 6 个绿，`test-no-eda` 与 `no slang`
两个 job 红**。

```
AssertionError: the +define+WIDE from the .f filelist did not reach parsing;
width stayed 16-bit
```

开发机装了 slang，`slang` 后端通过 `-D` 正确支持宏，所以本地全绿。但
README 承诺的是「**零 EDA 强依赖，仅 PyYAML**」—— 那两个 job 走的是
**内置解析器**，而它此前完全没有预处理器。

## 缺陷：`strip_comments()` 把所有 ` 开头的行整行丢弃

`fpga_toolbox/core/lexer.py::strip_comments()` 里有这段：

```python
# 编译器指令行（`timescale 等）：整行剥掉
if c == "`" and (not out or out[-1].endswith("\n")):
    ...
```

对 `` `timescale `` / `` `default_nettype `` 这是**正确**的（解析器不需要时间
精度）。但条件编译指令也被一并丢弃，于是：

```verilog
`ifdef WIDE
`define DW 31:0
`else
`define DW 15:0
`endif
module m (input logic clk, input logic [`DW] d);
```

`d` 的位宽被解析成 **1**（既不是 16 也不是 32）。实测确认。

更糟的是**两个分支的内容都被保留**（第一版实现按"活跃性"过滤之前），于是
token 流里同时出现两份声明 —— 比"宏没生效"更难察觉。

## 下游后果（为什么这是 P0 级而非小瑕疵）

审计一.1 原文：「缺宏会导致 AST 与实际综合/仿真形态不一致」。具体到本仓库：

* `emit_harness` 声明出 `logic h_d;` 而 DUT 端口是 32 位 → 位宽截断；
* cocotb 按 1 位驱动，读到的是 `x` 或截断值 → 测试通过或莫名失败，
  **错误信息完全指不到"宏没生效"**；
* `resolve_deps` 的例化关系也可能整体走错分支（changelog 176 记过：
  `ifdef` 分支不同 → 例化 `fast_unit` 还是 `slow_unit` 不同）。

而这一切在装了 slang 的机器上不可见 —— 是本仓库反复出现的「只在降级路径
暴露」类缺陷（与 changelog 147/150 的 zero-EDA 覆盖缺口同构）。

## 实现：`lexer.py::preprocess()`

刻意**有限**，且不假装更多：

| 支持 | 说明 |
|---|---|
| `` `define NAME VALUE `` | 对象式宏，做文本替换 |
| `` `define NAME(args) VALUE `` | 只登记"已定义"，**不展开**带参宏 |
| `ifdef` / `ifndef` / `elsif` / `else` / `endif` | 求值，支持嵌套（文档省略反引号前缀） |
| `` `undef `` | 移除 |
| `` `include `` | **不展开**（头文件宏由 filelist 的 `+define+` 提供即可） |

不展开带参宏是刻意的：还要处理递归展开、`` `` `` 拼接、`` `" `` 转义，风险
远大于收益，而真实工程里 `` `ifdef `` 的判据几乎总是对象式宏。

两个实现细节（都是踩出来的）：

1. **分支过滤必须在"非指令行"上也生效**。第一版只对指令行做了活跃性判断，
   普通代码行无条件 `append`，于是两个分支都被保留。
2. **宏用法是带反引号的**：`` `DW ``，不是裸 `DW`。第一版把反引号放进
   负向后视里 `(?<![\w$.`])`，导致标准写法一个都替换不到 —— 预处理看起来
   做了，位宽仍是 1。现在先替换 `` `NAME `` 再替换裸 `NAME`。

## 接线

`parse_sv_file()` 新增 `defines` 参数；未显式传入时从
`project_ctx.defines`（filelist 的 `+define+` / `-D`）取。`sv_tokenize()`
**无条件**调用 `preprocess()` —— "没传宏"意味着"所有 `ifdef 都不成立"，
那是有效结论，不能因为 `defines` 为空就跳过（第一版写成 `if defines:` 就
是这个 bug）。

`extract_interfaces` 早已把 `project_ctx` 传给 `parse_sv_file`，所以
filelist → 宏 → AST 这条链在改动后自动打通，无需调用方改代码。

## 验证

| 场景 | 修前 | 修后 |
|---|---|---|
| builtin，无宏 | `d` = 1 位 | `d` = 16 位（else 分支） |
| builtin，`-DWIDE` | `d` = 1 位 | `d` = 32 位（then 分支） |
| `emit_harness` + `.f` | `logic [15:0] h_mem_wdata` | `logic [31:0] h_mem_wdata` |

本地已用 `shutil.which` 打桩模拟 no-slang + no-EDA 环境跑
`tests/test_cocotb_harness.py`，16/16 通过。

## 新增测试（`tests/test_compile_context.py` 第 7 条）

`test_builtin_backend_honours_ifdef_defines`：

* 无宏 → else 分支 16 位；`-DWIDE` → then 分支 32 位；
* 嵌套 `ifdef`、`ifndef`、`undef` 的行为；
* **每个条件只能有一个分支存活**（`count("logic") == 1`）—— 这条专门守
  第一版"两个分支都保留"的 bug。

反假通过：把 `sv_tokenize` 里的预处理注掉（还原原始行为），该测试立刻
变红，报的正是 CI 那句 `width stayed 16-bit`；复原后变绿。

## 顺带

`changelog/201` 修的三类通用 BFM 缺陷与本条都在 `232e87c` 之后的同一次
push 里验证 —— 说明"只测标准总线"和"只测有 slang 的机器"是同一类盲区：
**默认开发环境能跑通，不代表承诺的最低保真度能跑通**。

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

## CI 第二轮：`re.sub` 替换串把反斜杠当转义，整仓索引归零

补完预处理器后 push，CI 结果 7/8 —— `test-no-eda` 仍红，但**换了一个错**：

```
FAIL index_ok: bad escape (end of pattern) at position 2
FAIL index_finds_modules: 0 module(s), expected >= 10
FAIL index_finds_target: top module 'ibex_core' MISSING in index
... 共 9 项连带失败
```

根因：宏**值**里的反斜杠。`re.sub(pattern, replacement, text)` 会把
`replacement` 里的 `\` 当转义序列解释，而 Ibex 有：

```verilog
`define IS_ANY_ITYPE(x) ((x) == (`IS_ITYPE_0) | (`IS_ITYPE_1))
```

值里含反斜杠，于是 `re.sub` 抛 `bad escape (end of pattern)`。这个异常发生在
`parse_sv_file` 内部，**被 `index_repo` 的逐文件 try 吞掉**，表现为"扫了但
0 个模块"—— 症状（索引为空）与根因（一个宏的值里有反斜杠）之间隔了四层。

修法：替换串改用函数形式 `lambda _m, _v=value: _v`，函数返回值不做任何转义
解释。这是 `re.sub` 的标准用法，但只有真的遇到含反斜杠的替换串才会暴露。

修后 ibex 从 `5/13` 回到 `14/14`（342 个模块）。

## CI 第二轮的连带发现：picorv32 的阈值是按 bug 校准的

修完 backslash 后 `stress_real_ip` 报：

```
FAIL extract_ports: 27 port(s) on picorv32, expected >= 50
```

查证：picorv32 的模块头里只有 **26 条端口声明**（逗号分组展开后 27 个端口），
多出来的 100+ 个 `rvfi_*` 端口**全部在 `` `ifdef RISCV_FORMAL `` 里**，默认
配置下不存在。

也就是说 `expected_min_ports: 50` 是**按旧 bug 校准的** —— 旧实现不处理条件
编译，把所有分支的端口都收进来，于是"端口越多越对"。补了预处理器后端口数
回落到真实默认配置，旧阈值反而变红。

决定性证据（同一条命令，只改宏）：

| 宏 | picorv32 端口数 |
|---|---|
| 无 | **27** |
| `-DRISCV_FORMAL` | **56** |

所以阈值改为 27，并在 spec 里写清"多出来的端口需要 `-DRISCV_FORMAL`"。修后
`stress_real_ip` 31/31 全绿（ibex 14/14、picorv32 17/17）。

**这条值得单独记**：一个测试阈值可以在缺陷存在时长期为绿，并在缺陷修好后
变红。阈值不是"标准答案"，它是"当时观测到的值" —— 修 bug 时必须回头检查
那些"一直在绿"的断言是否只是在描述 bug。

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

反假通过（三次注入，每次都确认变红后复原变绿）：

1. 注掉 `sv_tokenize` 里的预处理 → 报的正是 CI 那句 `width stayed 16-bit`；
2. 把替换串改回字符串形式 → 报的正是 CI 那句 `bad escape (end of pattern)`；
3. 删除 `strip_comments` 前的无条件预处理（还原 `if defines:`）→ 无宏场景的
   16 位断言变红。

第 2 条的夹具试了三版才做对：值**中间**的反斜杠不会抛（`a\b` 被静默解释成
退格符），只有**结尾**反斜杠才抛 `bad escape (end of pattern)`，且宏必须
真的被使用（否则压根不调 `re.sub`）。第一版夹具三条都不满足，注入 bug 后
测试仍然绿 —— 假夹具比没有夹具更危险。

## 顺带

`changelog/201` 修的三类通用 BFM 缺陷与本条都在 `232e87c` 之后的同一次
push 里验证 —— 说明"只测标准总线"和"只测有 slang 的机器"是同一类盲区：
**默认开发环境能跑通，不代表承诺的最低保真度能跑通**。

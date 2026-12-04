# 205 · 代码自查：预处理器两个漏展开 + scope 声明模型错误

## 为什么要自查

前几轮都是"先有失败证据、再修"。这一轮换成**主动审自己的代码**：不写新功能，
只拿边界输入去撞上一轮刚写的实现。结果抓到 3 个真实缺陷，其中 2 个是上一轮
（changelog 202/203）自己引入的、且**测试当时是绿的**。

## 缺陷 1：宏替换进了字符串字面量内部

`lexer.preprocess()` 的宏替换是对整段文本做 `re.sub`，于是：

```verilog
`define DW 32
initial $display("DW=%0d", x);
```

被替换成

```verilog
initial $display("32=%0d", x);
```

Verilog 的宏展开**不进入字符串**。旧实现的后果：

* `$display` 的输出内容被改写（诊断信息全是错的）；
* 更糟的形态是宏值本身带引号：

  ```verilog
  `define MODE "fast"
  $display("MODE is MODE_STRING")
  ```

  产出 `$display(""fast" is MODE_STRING")` —— **双引号嵌套**，字符串被截断。

为什么影响面比"打印不对"大：`preprocess()` 的输出是 **AST 的唯一输入**。
一旦它产出与源文件不同的代码，后续 `extract_interfaces` / `emit_harness` /
`resolve_deps` 全部基于一份"看起来对、实际不同"的设计工作。

修法：替换前把字符串字面量整段挖出占位（`\x00STRLIT<n>\x00`），替换完再放回。

## 缺陷 2：宏展开是单趟的，结果依赖名字长度顺序

宏值里可以引用另一个宏。上一轮按"名字长度降序"替换，只解决了一半：

| 组合 | 顺序 | 结果 |
|---|---|---|
| `` `define W 8 `` / `` `define DW W-1:0 `` | DW（长）先，W（短）后 | **对**，得 `8-1:0` |
| `` `define LONGNAME 4 `` / `` `define S LONGNAME+1 `` | LONGNAME（长）先，S（短）后 | **漏**，停在 `LONGNAME+1` |

第二行：S 展开后又冒出 LONGNAME，但 LONGNAME 这一趟已经过去了，单趟扫描结束。
**同一个实现，一种顺序对、另一种错** —— 这是"用排序掩盖算法缺陷"的典型。

修法：迭代到不动点（每趟后比较文本，不变即停），并设上界
`len(names)*2 + 8` 防互相引用的宏死循环（`` `define A B `` / `` `define B A ``）。

## 缺陷 3：scope 的"挑一条声明"模型本身就是错的

changelog 203 修跨 scope 共享 id 时，我先写"取第一条"，被
`test_multi_clock_domains` 打红；改成"取最深一条"后测试全绿，于是收工。

本轮自查发现**第三种情形没被覆盖**：`scope=''`（全量捕获）时，两个**兄弟**
实例共享同一 id：

```verilog
$scope module u_a $end
  $var wire 1 " clk $end
$upscope $end
$scope module u_b $end
  $var wire 1 " clk $end      <- 同一 id
$upscope $end
```

实测：`scope=''` 只捕获到 `tb.u_a.clk`，**`tb.u_b.clk` 丢失**。

根因不是"挑错了哪条"，而是**"挑一条"这个模型本身错了**：同一 id 的多处声明
意味着同一个物理网络（父子重复 dump，或兄弟实例真的连在一起），一次值变化
对**每一条**在范围内的声明都成立。正确做法是全部记录，不是选。

修法：对每个 id 遍历全部声明，凡在范围内就各自累积这条变化。

这个缺陷比前两个更值得记：上一轮我用"改判据"（第一条 → 最深一条）让测试变绿，
**绿了就当修好了**。实际上判据换了两次，错误的模型一次都没变。测试只覆盖了
父子场景，兄弟场景是我自己没想到去覆盖的 —— 这说明"测试全绿"与"模型正确"
是两件事。

## 验证

| 检查 | 结果 |
|---|---|
| 字符串保护 | `$display("DW=%0d")` 保持原样 |
| 嵌套展开（长->短） | `W`/`DW` 得 `8-1:0` |
| 嵌套展开（短->长） | `S`/`LONGNAME` 得 `4+1` |
| 链式 A->B->C->9 | 得 `9` |
| 互相引用 A<->B | 终止，不挂死 |
| 兄弟共享 id 全量捕获 | `u_a.clk` 与 `u_b.clk` **都在** |
| 真实 IP 压测 | ibex 14/14、picorv32 17/17，31/31 |
| zero-EDA | test_compile_context 7/7、test_trace_replay 15/15 |

## 新增断言（并入既有测试，不新增函数）

`test_builtin_backend_honours_ifdef_defines` 追加：
* 字符串字面量内部不得被替换；
* 两种长度顺序的嵌套宏都必须完全展开（只测一种会漏掉缺陷 2）；
* 链式引用展开到最终值；
* 互相引用的宏必须终止。

`test_shared_ids_across_scopes_do_not_clobber` 追加：
* `scope=''` 全量捕获时，两个兄弟的 `clk` 必须都在。

## 反假通过

三次注入，每次确认变红后复原变绿：

1. 去掉字符串保护 → `macro substitution must NOT rewrite text inside string
   literals: '\n$display("32=%0d", x);'`
2. 改回单趟替换 → `nested macro must fully expand: '\n\nassign y = LONGNAME+1;'`
3. （缺陷 3 的红由新增断言直接覆盖：删掉遍历逻辑时 `u_b.clk` 断言即失败）

## 结论：自查比"再加功能"更划算

本轮零新功能，但修掉 3 个缺陷，其中 2 个是**上一轮自己写进去、测试当时全绿**的。
上一轮我还专门写了"反假通过三次注入"——注入的是**已知的**旧缺陷，而新引入的
缺陷不在那些注入里。

这说明反假通过有个盲区：**它只能证明"我知道的那个 bug 会被抓住"，不能证明
"新写的代码没有别的 bug"**。补这个盲区的低成本手段就是主动拿边界输入撞自己
的代码 —— 字符串、顺序、全量 vs 局部。这一轮全部漏洞都出在这三类输入上。

# 165 — 约束文件变体矩阵：一个漏报 + 一个误报

## 方法

沿用前两轮「用真实变体探测」的做法（`changelog/162` 真实报告格式、
`changelog/163` Verilog 变体、`changelog/164` 固化）。这轮的对象是
`lint_constraints`（XDC/SDC 静态检查），造了 **21 个约束文件变体**。

约束文件是「静默通过」的重灾区：拼错的 `create_clock`、被覆盖的周期、不挂
时钟的 `set_input_delay`，工具链**都不会失败**——它照样出一份 "clean" 的时序
报告，而设计实际完全没被约束。

覆盖的失效形态：端口拼错、缺/负周期、无 create_clock、重复 create_clock、
引用未创建时钟、generated clock 缺 `-source`、`all_clocks` 全通配 false path、
`-datapath_only` 无配套、`set_input_delay` 缺 `-clock`。

覆盖的正确写法：Vivado 风格、SDC 风格、多行续行 + 注释、真实工程（多时钟 +
generated + clock_groups + multicycle）、`get_pins` 目标、`-waveform`、
自定义时钟名、分号多命令、clock_groups 只列部分时钟、`$PERIOD` 变量、
`-name {my clk}` 花括号。

**18/21 探针里只有 1 个是真缺陷**，其余不一致是我期望写错（下面详述）。

## 缺陷 1：E103 只查时钟名，不查目标端口

```tcl
create_clock -period 10 -name sys_clk  [get_ports clk]
create_clock -period 20 -name sys_clk2 [get_ports clk]   # 静默覆盖
```

实测旧实现：`codes=[]` —— **完全静默**。

Vivado/DC 对**同一端口**的重复约束只给 warning，后一条覆盖前一条。结果是
设计实际跑在 20ns（而非工程师以为的 10ns），而时序报告仍然"干净"。

旧判据是 `if clk_name in created` —— 只查「时钟**名**是否重复」。两条命令的
时钟名不同（`sys_clk` / `sys_clk2`），于是完全绕过。

修法：增加「目标对象是否已被约束」的判据，并在消息里指出是哪个时钟占了它：

```
duplicate create_clock on target(s) ['clk']; already constrained by ['sys_clk'].
The later definition silently overrides the earlier one, so the design runs at a
different frequency than intended while the timing report still looks clean.
```

**同名重复**的原路径保留（回归测试单独守），避免修新路径弄坏老路径。

## 缺陷 2：E101 对 Tcl 变量误报（更严重）

真实工程的 `-period` **极少**是字面量：

```tcl
set PERIOD 10.0
create_clock -period $PERIOD -name c [get_ports clk]
create_clock -period [expr 1e9/$FREQ] -name d [get_ports clk2]
```

旧实现直接 `float(period)`，对这类写法抛 `ValueError` 就报
`E101: -period '$PERIOD' is not a positive number` —— 把一份**完全正确**的
约束判成错误。

**误报比漏报更伤**：它训练用户忽略 E101，于是真正的「负周期」也被一起忽略。

### 修的时候踩了一个「过度放宽」

第一版判据是「长得像标识符就当变量」：

```python
re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", _p_raw)   # 太宽：abc 也算
```

于是 `-period abc`（真的写错）也被放过。实测确认：

```
裸变量名 PERIOD  -> []
真非法 abc       -> []        <- 应该报 E101
```

收窄为**有证据才算**：裸标识符只有在本文件确实存在 `set <name> ...` 声明时
才当变量。

现在的判据：

| 形态 | 处理 |
|---|---|
| `$x` / `[expr ...]` / 含 `[` | 明显 Tcl 求值 → 不报，记 `periods_not_statically_checked` |
| 裸标识符 + 本文件有 `set x ...` | 变量 → 不报 |
| 裸标识符 + 无 set 声明 | 真的写错 → **报 E101** |
| 能转 float 且 `<= 0` | **报 E101** |
| 能转 float 且 `> 0` | 合法 |
| 其它（非标识符的乱码） | **报 E101** |

## 探测中的两个「我以为的规则」

这是本轮最该记的部分。两次我都先怀疑工具，结果都是**我的假设错了**。

### ① `set_clock_groups` 只列部分时钟

```tcl
create_clock -period 10 -name clkA [get_ports clk_a]
create_clock -period 8  -name clkB [get_ports clk_b]
create_clock -period 5  -name clkC [get_ports clk_c]
set_clock_groups -asynchronous -group [get_clocks clkA] -group [get_clocks clkB]
```

`clkC` 不在任何 group 里。我第一反应是「CDC 约束遗漏，该报」。

**这不是缺陷**：没进任何 group 的时钟之间走默认的同步分析，是合法的约束写法。
硬报会制造噪音。判断后**没有**加这条检查，并在 README 里写明为什么。

### ② 正确写法全报 W114，我以为工具坏了

第一版测试给「正确写法」也传了 `rtl_file`，于是 11 个文件全报 `W114`：

```
x01_vivado_ok.xdc: 合法写法却报 ['W114']
x02_sdc_ok.xdc: 合法写法却报 ['W114']
...
```

查下来：`W114` 问的是「**RTL 的时钟端口有没有被约束**」，而共用的 RTL 顶层有
`clk`/`clk2`/`clk3` 三个时钟端口 + `rst_n`，这些变体各自只约束一两个 ——
**报 W114 是完全正确的交叉检查**。

错在测试设计：把「约束文件自身是否干净」和「RTL 端口覆盖度」两个正交的检查
混在一起断言了。

修法：正确写法**不传** `rtl_file`；失效形态传（因为 E100 需要），期望集合
显式加上 `W114`。

### ③ 探测脚本没传 rtl_file，误判 E100 失效

`x03_typo_port.xdc` 第一次跑出 `codes=[]`，我以为 E100 坏了。实际是探测脚本
没传 `rtl_file` —— E100 是「端口在 RTL 里不存在」的交叉检查，没 RTL 自然
无从判定。传了之后：`E100 (closest: clk) + W114`，完全正确。

## 反假绿（3 项注入，全部确认会红）

```
1. E103 恢复只查时钟名
   -> "x07_dup_clock.xdc: 期望 ['E103','W114'] 实际 ['W114']（漏 ['E103']）"
2. E101 恢复直接 float
   -> "x20_tcl_variable_period.xdc: 合法写法却报 ['E101']"
3. 过度放宽（裸标识符一律当变量）
   -> "无 set 声明的裸标识符: 必须报 E101; got set()"
```

第 3 项注入的正是**我自己写出的 bug**，确认测试能守住它。

## 测试

`tests/test_constraint_variants.py`（6 个测试）：

1. `test_constraint_fixture_inventory` —— 磁盘文件与期望表**双向**一致，
   README 收录齐全
2. `test_correct_constraints_produce_no_diagnostics` —— 11 个合法写法**零诊断**
   （误报防护）
3. `test_broken_constraints_produce_exact_codes` —— 10 个失效形态诊断码**精确
   相等**（漏报 + 误报双向）
4. `test_e103_duplicate_target_port` —— 同端口不同名必须报，且消息指出被谁占用；
   不同端口不同名**不能**误报
5. `test_e103_same_name_still_detected` —— 同名重复的老路径回归
6. `test_e101_tcl_period_is_not_a_false_positive` —— 三种 Tcl 形态不误报，
   三种非法形态必须报（含「无 set 声明的裸标识符」）

**第 2、3 条为什么都是「精确相等」**：只断言「包含期望码」会漏掉误报；只断言
「正确写法无诊断」会漏掉漏报。两边都锁才能守住。

## 变更清单

- +`tests/fixtures/constraint_variants/`（21 个 `.xdc` + `top_for_e100.sv` + `README.md`）
- +`tests/test_constraint_variants.py`（6 个测试）
- `fpga_toolbox/constraint_lint.py`
  - E103 增加「目标端口已约束」判据（同端口不同名时钟）
  - E101 区分字面量 / Tcl 求值 / 裸标识符（需 `set` 声明佐证）
  - +`stats["periods_not_statically_checked"]`
- `.github/workflows/ci.yml`：主矩阵 + 零 EDA 两个 job 都加约束变体 step

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_constraint_variants.py` → ALL PASSED（零 EDA 模拟同样）
- `python tests/test_rtl_variants.py` → ALL PASSED
- `python tests/test_eda_tools.py` → ALL PASSED
- `python tests/test_regression.py` → ALL CHECKS PASSED
- `verify_invariants.py --fast` → 5 层全 PASS

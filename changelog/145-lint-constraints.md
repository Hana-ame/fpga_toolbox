# 新增第 27 个工具 `lint_constraints`：XDC/SDC 约束防静默通过 lint（P1-3）

## 为什么做这个（问题本身）

约束文件是整个 FPGA 流程里**最容易「静默通过」**的一环。一个时钟端口名拼错
一个字母：

```tcl
create_clock -period 10.000 -name aclk [get_ports aclk_x]   # RTL 里是 aclk
```

Vivado / DC 的典型反应是：

```
WARNING: [Vivado 12-584] No ports matched 'aclk_x'. (top.xdc:3)
```

然后**继续跑完**。时序报告里没有时钟、所有路径 unconstrained、
`WNS = 0.000 / TNS = 0.000 / Failing Endpoints = 0` —— 报告看起来完美，
实际上**一个时钟都没约束**。人看到全绿会直接认为「时序收敛了」。

同理还有一批「语法合法但语义空转」的写法：`-period` 缺失或为 0、`-clock`
引用从未创建的时钟名、重复 `create_clock`（后者静默覆盖前者）、
`create_generated_clock` 缺 `-source`、整个文件忘了写 `create_clock`、
`set_false_path -from [all_clocks] -to [all_clocks]`（几乎放过整个设计）。

这些都不是语法错误，所以没有人会报；但每一条都让约束集失效。本工具专门查
这一类。

## 实现

`fpga_toolbox/constraint_lint.py`，纯文本 + 端口列表两层，**不调综合工具**
（约束问题在综合前就确定，等综合才发现已经把「无约束」当成「时序收敛」）。

| 码 | 含义 |
|---|---|
| `E100` | `create_clock` 指向 RTL 顶层不存在的端口（给 `--rtl-file` 时启用，附最接近候选名） |
| `E101` | `create_clock` 缺 `-period` 或 `-period` 非正数 |
| `E102` | `-clock`/`-source`/`[get_clocks]` 引用从未创建的时钟 |
| `E103` | 同一对象重复 `create_clock`（后者静默覆盖前者） |
| `E104` | `create_generated_clock` 缺 `-source` |
| `E105` | **整个被扫描集合**无任何 `create_clock`，全部路径 unconstrained |
| `W110` | 单个文件内无 `create_clock`（拆分布局下合法，故仅 warning） |
| `W111` | `set_false_path` 两端 `all_clocks`/`all_registers` |
| `W112` | `set_max_delay -datapath_only` 掩码 CDC 却无时钟组声明 |
| `W113` | 目录下没找到任何约束文件（「没检查」≠「检查通过」） |
| `W114` | RTL 时钟端口未被任何 `create_clock` 覆盖 |
| `W115` | `set_input_delay`/`set_output_delay` 缺 `-clock`（延迟不挂时钟域，无效） |

### E105 为什么必须是 ERROR 而不是 W110 的复制品

初版只有 `W110`（单文件无 `create_clock` -> warning），测试立刻抓到一个真实
漏洞：一个只含 `set_false_path -from [all_clocks]` 的约束文件返回
`ok=True, warning_count=2` —— 调用方看到 `ok` 就当约束没问题，而这恰恰是
「全部路径 unconstrained + 全放过」的最糟情形。

但也不能把 `W110` 直接升成 ERROR：把一个设计的约束拆到多个 `.xdc` 是合法且
常见的写法（`clocks.xdc` + `io.xdc` + `exceptions.xdc`），单个时钟文件之外
的文件本来就没有 `create_clock`。

所以拆成两层：**单文件**是 warning，**整个被扫描集合加起来都没有时钟**是
`E105` fail-closed。这样两种布局都正确。

## 修掉的 3 个自测发现的 bug

1. **`-clock` 判定永远为假**：`_all_switches()` 返回的是**去掉 `-`** 的开关名，
   比较时却又写成 `"-clock" not in sw`。结果每个 `set_input_delay` 都被误报
   「缺 -clock」，一份完全正确的约束文件返回 `ok=False`。这类「恒真/恒假」
   分支只有跑真实输入才看得出来。
2. **E102 重复报**：同一命令里的 `-clock nosuchclk` 与 `[get_clocks nosuchclk]`
   各登记一次，同一个不存在的时钟报两条完全相同的错误。按 `(code, message)`
   去重。
3. **E105 缺失**（见上）。

## 验证

- 5 个新测试，全部注册进 `test_eda_tools.main()`（CI 跑 `python tests/x.py`，
  不注册就等于没写）
- **反伪通过验证**：注入两个 bug（`if False and rtl_ports...` 让 E100 失效、
  `if False and ..._total_clocks == 0` 让 E105 失效），确认对应测试
  `CORRECTLY-FAILED`，恢复后通过
- Tcl 续行（`\` 拆行）与注释里的 `create_clock` 都有专项测试：注释掉的时钟
  不能算已创建，断行命令必须能解析
- 版本 `0.17.0` -> `0.18.0`（新增工具 = 次版本号）

## 一个仍然存在的边界

`E100` 的端口解析用 builtin parser（不依赖 slang），取「端口最多的模块」当
顶层。如果文件里有多模块且真顶层不是端口最多的那个，会拿错端口表。
调用方可用 `--rtl-file` 直接指定单模块文件规避。当前不做层次推导 —— 那需要
`index_repo` 的实例化图，代价远大于此工具收益。

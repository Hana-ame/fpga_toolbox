# 175 — 真实工程目录布局下的依赖闭包（审计第 2 条）

**用户审计第 2 条：多文件依赖闭包在生成的脚本里是断的。**

闭包实现本身早在 changelog 169 就有了，但它是按「所有文件平铺在一个目录」
的模型验证的。真实 FPGA 工程**几乎从不这样组织**：

```
proj/                     <- 真正的工程根
  rtl/apb_wrap.sv         <- 用户传进来的 rtl_file（DUT）
  rtl/mid_ctrl.sv         <- DUT 例化的子模块
  rtl/leaf_mem.sv         <- 子模块的子模块（三层链）
  inc/defs.svh            <- 被 `include "defs.svh"`（**裸 basename**）
  inc/base.svh
  pkg/cfg_pkg.sv
  top.f                   <- filelist：宏 / incdir / 文件顺序
```

按平铺模型写出的实现在这个布局上暴露了**三个互不相同的真实缺陷**。

## 缺陷 1：`project_root` 取成 DUT 的 parent

orchestrator 把 `rp.parent`（=`rtl/`）当工程根，于是索引看不到兄弟目录
`inc/` 和 `pkg/`。实测同一个仓库：

| project_root | `closure_is_complete` | `all_files` |
|---|---|---|
| `proj/` | `True` | 含 `inc/*.svh` + 3 个 `.sv` |
| `rtl/` | **`False`** | 只剩 3 个 `.sv`，`header_files: []` |

并且报两条假 `W101 Header 'defs.svh' not found`。这是**误报**——文件就在
`proj/inc/` 里，用户会去查"缺了哪个文件"，而实际什么都不缺。

**修法**：新增 `_guess_project_root()`，从 RTL 文件逐级向上找工程标志
（`.git`、`rtl/`+`inc/` 并存、`*.f`/`*.qsf`/`*.xpr`、`Makefile`、
`CMakeLists.txt`），取**最近的**标志目录；什么都没找到才回退 `rp.parent`
（与旧行为一致，不会更糟）。上限 6 级——爬到文件系统根会让索引去扫整个
磁盘，且把无关目录的同名模块混进来，比用 `rp.parent` 更糟。

## 缺陷 2：相对路径被三重拼接

`resolve_deps` 返回的是**相对 project_root** 的路径（`rtl/apb_wrap.sv`）。
orchestrator 绝对化时若仍用 `rp.parent`（=`rtl/`）做基准，会得到：

```
/tmp/deep_dep/rtl/rtl/apb_wrap.sv
```

实测生成脚本里出现三重路径，编译报 `Cannot find file`。修法是让绝对化
基准与传给 `resolve_deps` 的 `project_root` **保持一致**（用回显值）。

## 缺陷 3：缺 `+incdir+` / `-I`

DUT 里写的是 `` `include "defs.svh" ``（裸 basename）——这是真实工程的
标准写法。没有 include 搜索路径时实测：

```
/proj/rtl/leaf_mem.sv:2: Include file defs.svh not found
No top level modules, and no -s option.
```

而头文件**也不能**当编译单元传：`.svh` 里没有 module，iverilog 会报
`No top level modules`。修法是从闭包的 `all_files` 里挑出 header 文件，
取它们所在目录加成搜索路径（`+incdir+`，iverilog 侧转换成 `-I`），并把
header 从编译文件列表里剔除。

## 实证

修复后生成脚本（`backend=iverilog`）：

```bash
apb) run_one apb tb_apb_wrap_apb -I /tmp/deep_dep/inc \
       /tmp/deep_dep/rtl/leaf_mem.sv /tmp/deep_dep/rtl/mid_ctrl.sv \
       /tmp/deep_dep/rtl/apb_wrap.sv /tmp/deep_dep/out6/tb_apb_wrap_apb.sv ;;
```

真跑：`Include file not found` 消失，编译通过并执行到 8 条 APB 检查
（toy DUT 不满足 APB 寄存器语义，检查结果 FAIL 属 fixture 问题，与工具
无关——本任务要证明的是「生成的脚本能编译、能跑到检查阶段」）。

## 新增 `tests/test_real_project_layout.py`（8 个用例）

| # | 守住的不变量 |
|---|---|
| 1 | 工程根必须被探测为 `proj/` 而非 `rtl/`，**且 emit_testbench 真的用了它** |
| 2 | 三层依赖链全部进闭包 |
| 3 | 脚本必须带 `-I`，且 header 不能被当编译单元 |
| 4 | 路径不能被三重拼接（`rtl/rtl/`、`inc/inc/`） |
| 5 | 真实布局下不得报假 `INCOMPLETE` |
| 6 | filelist 的 `+define+`/`+incdir+` 必须进脚本 |
| 7 | 端到端：生成的脚本真的能编译（抽编译行跑 iverilog） |
| 8 | 无工程标志时回退到 DUT parent，不能爬到 `/` |

## 一个重要的测试设计教训：**测函数 ≠ 测接线**

第 1 条测试最初只断言 `_guess_project_root(dut) == proj/`。做抗假阳性
注入时发现：把 orchestration 里的调用改回 `rp.parent`，**这条测试依然
全绿**——它只证明了函数本身对，没证明函数被用上。那次注入之所以让测试
变红，纯粹是后面的 incdir 断言碰巧连带失败（incdir 依赖同一个根）。

这是"测试通过了，但通过的理由不是你以为的那个"的典型形态。修法是在同一
条测试里加**接线断言**：直接调 `emit_testbench` 并断言 `warnings` 里没有
`INCOMPLETE`。加上之后重跑同样的注入，测试立刻在正确的位置变红。

## 抗假阳性验证

| 注入的缺陷 | 测试反应 |
|---|---|
| `_proj_root` 改回 `rp.parent` | `AssertionError: emit_testbench 内部必须用探测出的工程根...`（接线断言） |
| 不生成 `+incdir+` | `AssertionError: iverilog 脚本必须带 include 搜索路径...` |

两处注入都让测试变红，恢复后变绿（每轮清 `__pycache__`）。

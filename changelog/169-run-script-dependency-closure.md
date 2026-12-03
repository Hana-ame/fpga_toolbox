# 169 — 生成的 run.sh 编译依赖闭包（多文件 + 宏 + package 顺序）

## 缺陷：脚本只传单个 DUT 文件

`emitters/postprocess.py` 的 `run_one` 只接收 `rtl_abs` + `tb_abs`：

```bash
run_one apb tb_apb_top_apb /tmp/x/apb_top.sv /tmp/x/out/tb_apb_top_apb.sv
```

真实项目里几乎没有单文件子模块。实测一个例化了 `apb_sub` 的 APB 从机，
生成脚本后直接跑：

```
%Error: /tmp/deps_e2e/apb_top.sv:10:3: Cannot find file containing module: 'apb_sub'
%Error: This may be because there's no search path specified with -I<dir>.
```

**emit 报 `ok=True`，脚本生成成功，但一编译就失败。** 这正是评审指出的
「`resolve_deps` 算出的多文件闭包没有接进 `emit_testbench`」。

## 修法：三级来源组装编译文件集

```python
# 1) filelist（.f）：宏 / include 顺序 / 权威文件列表
if filelist:
    ctx, warns = ProjectContext.try_from_filelist(filelist)
    _extra_files.extend(ctx.rtl_file_strs())
    _compile_args = ctx.verilator_args()

# 2) 调用方显式给的额外文件
for st in staged_rtl_files or []:
    _extra_files.append(...)

# 3) 自动求依赖闭包（默认开）
if include_deps:
    dm = call_tool("resolve_deps", {"target_module": mod_name,
                                    "project_root": str(rp.parent)})
    _extra_files.extend(dm["data"]["all_files"])
```

`include_deps=True` 是默认值 —— 这是「单文件入参也能生成可编译脚本」的关键，
否则每个调用方都得自己先算闭包。

## 修的过程中撞出的三个真实缺陷

### ① 相对路径在脚本里解析错

`resolve_deps` 返回的是**相对 project_root** 的路径（`apb_sub.sv`）。生成的
脚本用 `HERE="$(dirname $0)"` 定位自己，而脚本在 `out_dir/` 下 —— 相对路径
会相对**脚本目录**解析，`apb_sub.sv` 找不到。

实测生成的命令里出现裸 `apb_sub.sv`。

修法：按 `project_root` 绝对化。

### ② package 必须排在 importer 之前

加绝对化后又撞到顺序问题。脚本生成的是：

```
apb_top.sv  apb_pkg.sv  apb_sub.sv  tb.sv      <- pkg 在 top 之后
```

编译报：

```
%Error-PKGNODECL: apb_top.sv:10:10: Package/class 'apb_pkg' not found,
and needs to be predeclared (IEEE 1800-2017 26.3)
```

SystemVerilog 要求 package 在 importer **之前**编译。而 DUT 自己是 importer，
所以 `_extra`（含 package）必须排在 `rtl_abs` **之前**。

这正好呼应 `ProjectContext` 文档里强调的「顺序重要」——解析侧修好了顺序，
出口侧（脚本）又错了一次。

### ③ 拼接少了一个空格

修顺序时把 `{rtl_abs}{_extra_s}` 改成 `{_extra_s}{rtl_abs}`，但 `_extra_s`
以空格**开头**不以空格结尾，于是拼出：

```
/tmp/deps_e2e/apb_sub.sv/tmp/deps_e2e/apb_top.sv
```

两个路径粘成一个。`%Error: Cannot find file containing module: /tmp/.../apb_sub.sv/tmp/...`

## 两个后端的宏语法不同

| 后端 | 宏 | include |
|---|---|---|
| Verilator | `+define+X` | `+incdir+/path` |
| iverilog | `-D X` | `-I /path` |

把 `+define+` 直接传给 iverilog 会被当成**文件名**，宏**静默不生效**。所以
`_emit_icarus_script` 里做显式转换。

这是「`ifdef 缺宏导致 AST 与真实形态不符」（changelog/167）在**生成物**侧的
对应缺陷：解析侧修好了，出口侧不传宏等于白修。

## 端到端验证（真的跑起来了）

不只断言脚本内容，还实际执行了生成的脚本。

**修复前**：

```
%Error: Cannot find file containing module: 'apb_sub'
```

**修复后**（同一份 DUT）：

```
run_one apb tb_apb_top_apb  /tmp/deps_e2e/apb_pkg.sv /tmp/deps_e2e/apb_sub.sv \
                            /tmp/deps_e2e/apb_top.sv /tmp/deps_e2e/out/tb_apb_top_apb.sv

== sim: apb (top=tb_apb_top_apb) ==
[CHECK] id=APB_001 | proto=APB | cat=reset_read | tx=RD ... | status=FAIL
[CHECK] id=APB_002 | proto=APB | cat=pstrb_write | tx=WR ... | status=PASS
[CHECK] id=APB_003 | ...
```

**编译通过、仿真跑起来了、检查项在逐个执行。** 功能层面的 FAIL 是预期的 ——
我的 DUT 是简化桩，不实现模板要求的寄存器语义（W1C、PSLVERR 等），那属于
功能验证范围，不是本次修复的目标。

## 反假绿（3 项注入，全部确认会红）

```
1. 关闭依赖闭包（恢复单文件）
   -> "子模块必须被编进脚本（否则 Cannot find file containing module）"
2. rtl_abs 排到 extra 之前（package 顺序错）
   -> "package 必须排在 importer 之前（SystemVerilog 要求）；pkg@2721 top@2693"
3. iverilog 不转换宏语法
   -> "iverilog 必须转成 -D；直接传 +define+ 会被当文件名"
```

## 测试

`tests/test_protocol_emitter_coverage.py` 新增 2 个：

1. `test_emitted_run_script_compiles_multi_file_dependency_closure` ——
   子模块与 package 都进脚本、路径是绝对路径、**package 在 importer 之前**、
   `include_deps=False` 时确实跳过
2. `test_run_script_renders_compile_args_for_both_backends` ——
   Verilator 用 `+define+`、iverilog 转成 `-D`，且 iverilog 脚本不残留
   `+define+` 语法

只断言脚本内容不跑仿真：跑仿真需要 verilator，且桩 DUT 会 FAIL（功能层面）。
编译能否通过已在手工验证里确认。

## 变更清单

- `fpga_toolbox/emitters/postprocess.py`
  - `_emit_run_script` / `_emit_icarus_script` +`extra_rtl_files` / `compile_args`
  - extra 排在 `rtl_abs` 之前（package 必须在前）
  - iverilog 侧把 `+define+`/`+incdir+` 转成 `-D`/`-I`
- `fpga_toolbox/emitters/orchestrator.py`
  - `emit_protocol_testbench` +`filelist` / `staged_rtl_files` / `include_deps`
  - 三级来源组装 + 路径绝对化 + 闭包不完整时告警
- `fpga_toolbox/tb_emitter.py`：`tool_emit_testbench` 转发新参数
- `fpga_toolbox/registry.py`：手写 schema 补 3 个参数（Layer 1 双射仍 29/29）
- `tests/test_protocol_emitter_coverage.py`：+3 个测试
- `fpga_toolbox/emitters/postprocess.py`：+`_bash_path()`（Windows 路径转 posix）


## CI 失败（windows-latest）：两个跨平台问题

### ① 测试断言用了宿主平台的路径表示

```python
assert str(root / "apb_sub.sv") in sh
```

Windows 上 `Path` 产出反斜杠（`D:\a\...\apb_sub.sv`），而生成的 bash 脚本里
是 posix 路径 —— 精确字符串匹配在 Windows 必然失败。

修法：改为「文件名出现 且前面是绝对路径起点」，跨平台成立。

### ② 产品在 Windows 上会生成**含反斜杠的 bash 脚本**

这是测试失败暴露出的**真实缺陷**（不是测试问题）：

```
run_one apb tb  'D:\a\proj\sub.sv' /r/top.sv /r/tb.sv
```

`shlex.quote` 包成单引号不会破坏 shell 语法，但 **verilator/iverilog 不认
Windows 反斜杠路径**（它们按 POSIX 解析），报 `Cannot find file`。

修法：加 `_bash_path()`，把所有写入脚本的路径转成正斜杠（含 UNC）。

这与仓库既有跨平台教训同源（changelog/154 的 `.py` 转换器 WinError 193、
noexec /tmp）：**生成物是给目标平台用的，不能用宿主平台的路径表示**。

### ③ 顺手抓到一个 py3.10 语法问题

写测试时用了 `f"... {func(r'D:\a')!r}"` —— **f-string 表达式里含反斜杠在
Python 3.10 上不合法**（3.12 才允许）。CI 有 py3.10 节点会红。改为先算到变量。

这类问题只有跨版本才暴露，本地 py3.12 完全看不出。修完用
`ast.parse(..., feature_version=(3,10))` 主动验证了三个文件。

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `test_protocol_emitter_coverage` / `test_iface_binding_coverage` /
  `test_project_context` / `test_regression` / `test_tooling_coverage` /
  `test_rtl_variants` → 全 PASS
- zero-EDA 模拟 `test_protocol_emitter_coverage` → PASS
- `verify_invariants.py --fast` → 5 层全 PASS（Layer 1 29/29 双射）
- 端到端：生成的脚本实际编译通过并跑到检查项输出

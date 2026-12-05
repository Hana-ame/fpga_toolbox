# 287 · 核实审计一.2「依赖闭包断链」已修

## 来源：审计一.2「多文件依赖闭包与测试台生成断链」

审计原文：

> resolve_deps 和 copy_sandbox 已经能构建多文件闭包，但
> emitters/postprocess.py（_emit_run_script / _emit_icarus_script）只传入了
> 单个 rtl_abs 文件。真实项目里几乎没有单文件子模块，只要被测模块例化了
> 子模块或依赖 package，生成的脚本就会编译失败。

## 本轮实测：已修

构造含 package + 子模块的三文件依赖链 DUT：

- `pkg.sv`：`axis_pkg`（package，被 top import）
- `sub.sv`：`axis_sub`（子模块，被 top 例化）
- `top.sv`：`axis_top`（axi4_stream 接口，import pkg + 例化 sub）

调用 `emit_testbench(rtl_file=top.sv, protocol=axi4_stream, include_deps=True)`：

| 文件 | 是否进 run 脚本 |
|---|---|
| pkg.sv | ✅ |
| sub.sv | ✅ |
| top.sv | ✅ |

**实际编译 + 仿真**（运行生成的 run 脚本）：

```
== sim: axi4_stream (top=tb_axis_top_axi4_stream) ==
PASS: axi4_stream 5 beats accepted, TREADY handshake / payload stability /
      TKEEP+TLAST boundaries verified
```

多文件闭包完整透传，编译零错误、仿真 PASS。

## 代码链路

- `emitters/orchestrator.py`：`include_deps=True`（默认）→ 调 `resolve_deps`
  求闭包 → 绝对化路径 → 传 `extra_rtl_files` 给 `_emit_*_script`
- `emitters/postprocess.py`：`_emit_run_script`/`_emit_icarus_script` 均有
  `extra_rtl_files` 参数，docstring 明确"多文件依赖闭包（真实工程）"，且
  去重排除 rtl_abs 自身（避免 verilator 报 duplicate module）

审计说的"只传入单个 rtl_abs"已不成立。

## 审计一.2 状态

| 子项 | 状态 |
|---|---|
| resolve_deps 闭包 → emit_testbench | ✅ 已修（本轮实测：三文件全进 run 脚本） |
| run 脚本多文件编译 | ✅ 已修（本轮实测：Verilator 编译零错误 + 仿真 PASS） |

## 沉淀

1. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进——审计时"只传单个文件"，实测已完整透传闭包。
2. **端到端编译才算验证。** 只看 run 脚本文本含文件名不够（可能路径错/
   顺序错），必须实际跑通编译 + 仿真才算闭环。
3. **DUT 端口要匹配协议才能测到。** 第一版 acc_top 是自定义端口，axi4_stream
   分类器直接拒绝生成——改成 s_axis_tdata/tvalid、m_axis_tdata/tvalid 标准流
   接口后才走通。

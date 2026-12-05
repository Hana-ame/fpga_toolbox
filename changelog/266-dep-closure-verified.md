# 264 · 核实审计一.2「依赖闭包断链」已修

## 来源：审计一.2「依赖闭包断链」

审计原文：

> 多文件依赖闭包与测试台生成断链。resolve_deps 和 copy_sandbox 已经能
> 构建多文件闭包，但 emitters/postprocess.py（_emit_run_script /
> _emit_icarus_script）只传入了单个 rtl_abs 文件。真实项目里几乎没有单文件
> 子模块，只要被测模块例化了子模块或依赖 package，生成的脚本就会编译失败。

## 本轮实测：已修

构造 DUT 例化子模块（`apb_top.sv` 例化 `apb_sub.sv`），实测 `emit_testbench`：

```
emit ok: True
script 传给仿真器的 .sv 文件数: 3
  /tmp/p1test/rtl/apb_sub.sv     ← 子模块
  /tmp/p1test/rtl/apb_top.sv     ← 顶层
  /tmp/p1test/out/tb_apb_top_apb.sv  ← 生成的 TB
sim exit: 134   ← 编译通过，跑到 TB 断言（fixture 无真实寄存器行为，属预期）
```

**多文件闭包已接入**：run 脚本传了子模块 + 顶层，verilator 成功 elaborate
两文件（无 "Cannot find file containing module"）。

## 审计一.2 已修

`emit_testbench` 的 `run_apb_top_apb.sh` 传了 3 个 .sv 文件（含子模块），
verilator 成功 elaborate 两文件（无 "Cannot find file containing module"）。

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计一.2 的「依赖闭包断链」已修**：`emit_testbench` 传了 3 个 .sv
   文件（含子模块），verilator 成功 elaborate 两文件。
2. **实测是确认"已修/未修"的唯一可靠方法**：审计写在某个时间点，工具
   一直在演进——审计时的判断可能已过时。
3. **emit_testbench 对端口有严格要求**（APB 模板要求 pstrb/pslverr，
   pslverr 必须是 output）—— 这不是缺陷，而是协议模板的端口要求。

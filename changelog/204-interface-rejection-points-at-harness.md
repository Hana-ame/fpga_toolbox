# 204 · `emit_testbench` 拒绝 SV interface 端口时，必须指出真能跑通的那条路

## 这不是新功能，是"指路牌"问题

审计二.2 原文说：

> `emitters/orchestrator.py`（第 294–308 行）遇到 SV interface 端口会**直接
> 拒绝生成**。

这条**拒绝本身是对的** —— 扁平 SV 模板确实驱动不了 interface 端口（成员信号
在 interface 内部，不是 DUT 顶层端口）。changelog 171 也把它从"误导性的
「DUT 漏了端口」"改成了"如实说成 interface 端口"。

但旧文案只给出两条出路：

> Either flatten the bus into plain ports in the RTL, or instantiate the
> interface in your own testbench and bind it to the DUT.

**两条都是让用户去干活**，而本仓库的 `emit_harness` 早在 changelog 180 就
完整支持了 SV interface 端口：实例化 interface、按 modport 方向驱动成员、
必要时自动切 verilator 后端（Icarus 不认 modport 端口声明）。

## 实测：同一个 DUT，一条路拒绝、一条路跑通

夹具 `dut_svif.sv`（APB 走 `apb_if.slave apb` interface 端口）：

```
emit_testbench -> 拒绝（"cannot be driven as flat DUT ports"）
emit_harness   -> 生成成功，自动切 verilator
                  bash run_dut_svif_harness.sh
                  -> HARNESS_TXN ... x3
                  -> HARNESS_DONE module=dut_svif checks=0 errs=0
```

所以拒绝文案说"要么改 RTL、要么自己写 TB"是**把已有能力藏起来** —— 用户会
去改 RTL 或手写一个本来可以自动生成的 harness。

## 修法

错误文案追加一段：

> USE `emit_harness` INSTEAD: it instantiates the interface, drives the
> members according to the modport direction, and switches to the verilator
> backend automatically (Icarus cannot parse modport port declarations).
> Verified end-to-end on this exact shape.

三个要点都写进去，因为每一个都会让用户多踩一次坑：

1. **用哪个工具**（`emit_harness`，不是再试 `emit_testbench` 的参数）；
2. **为什么自动切 verilator**（否则用户以为可以继续用 iverilog）；
3. **这是实测过的**（不是"理论上也行"）。

## 新增测试（`tests/test_sv_iface_expand.py` 第 6 条）

`test_interface_rejection_points_at_the_working_alternative`：

* 断言错误文案里出现 `emit_harness`；
* **并且真的调用它、断言成功** —— 否则文案就是在推荐一个不存在的方案
  （这正是本条目的核心：指路牌必须指向真实存在的地方）；
* 断言产物里有 `sv_interface` 类接口，且知道要用 verilator 后端。

第 2 条是关键设计：**"文案提到 X" 和 "X 真的能用" 是两件事**。只断言字符串
包含 `emit_harness` 的话，将来 `emit_harness` 的 interface 支持退化了，测试
依然绿 —— 那文案就变成谎言。所以测试同时验证**被推荐的那条路能跑通**。

反假通过：把 `emit_harness` 字样改掉（还原旧文案），测试立刻红：
`rejection must point at emit_harness (the path that DOES work)`。复原后绿。

## 同类问题的判断标准

本项目已积累几条"错误信息质量"的教训（changelog 140/171/176/199）。可以归纳成
一条可执行的标准：

> **拒绝时如果存在可行的替代路径，错误信息必须点名它，并且该路径要有测试
> 证明可用。**

否则错误信息的质量判断就退化成主观感受。按这条标准，"直接拒绝"本身从不是
缺陷 —— 缺陷是**拒绝之后把用户留在原地**。

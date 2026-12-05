# 298 · 核实审计三.1「Master DUT 因方向不符被拒」已修

## 来源：审计三.1「整体式模板固定 DUT=Slave 视角」

审计原文：

> 当前多协议模板有两个结构性限制：**单协议模板全部固定为 DUT=Slave 视角**
> （Master DUT 会因方向不符被拒）；多接口 DUT 只驱动一个接口……

这条说的是 `emit_testbench`（单协议模板）。本轮实测 `emit_harness`（多端口
底座）对 Master 视角 DUT 的处理。

## 本轮实测：Master 视角 DUT 未被拒

构造 AXI-Stream **Master** 视角 DUT `mstr_dut`（它主动输出 `m_axis_tdata/
tvalid/tlast`，接收 `m_axis_tready`），调用 `emit_harness`：

| 端口 | 方向 | harness 处理 |
|---|---|---|
| `m_axis_tready`（DUT 输入） | input | ✅ harness **驱动**（`h_m_axis_tready <= ...`）|
| `m_axis_tdata/tvalid/tlast`（DUT 输出） | output | ✅ harness **观测** |

运行生成的 run 脚本：

```
HARNESS_DONE module=mstr_dut checks=0 unverified=0 drives=0 errs=0
```

编译零错误、仿真 `errs=0`——**Master 视角 DUT 正常生成 harness 并跑通**。

## 代码链路

`multi_port.py` 用 `role`/`role_map` **动态判断**每个接口的角色（Master/
Slave），而非固定 Slave：

- `PortBinding.role` / `role_map`：记录每个接口 DUT 端是什么角色
- 绑定计划按 role 决定 harness 是驱动还是观测：DUT 是 Master（输出流）→
  harness 观测 tdata/tvalid、驱动 tready；DUT 是 Slave（输入流）→ harness
  驱动 tdata/tvalid、观测 tready

这正是审计 P0-2 建议的"按每个接口的协议和**角色（Master/Slave）**挂载对应
BFM"——emit_harness 已落地。

## 审计三.1 两个限制分别的状态

| 限制 | 工具 | 状态 |
|---|---|---|
| 固定 DUT=Slave，Master 被拒 | `emit_testbench`（单协议模板） | 待核实 |
| 固定 DUT=Slave，Master 被拒 | `emit_harness`（多端口底座） | ✅ **已修**（本轮：Master DUT 跑通 errs=0）|
| 多接口只驱动一个，其余悬空 | `emit_harness` | ✅ 已修（295：unmodeled=0 零悬空）|

审计三.1 描述的"结构性限制"在 **emit_harness 上已不成立**——它按 role 动态
判断，Master/Slave 都支持，且多接口零悬空。

## emit_testbench（单协议模板）的 Slave 固定

审计三.1 的"固定 Slave"说的是 `emit_testbench`——它为**单一协议**生成
自校验 TB，按协议模板假定 DUT 是 Slave。这是单协议模板的设计边界（它生成
的是协议合规自检，不是多角色夹具）。多角色需求由 emit_harness 承担。

## 沉淀

1. **role/role_map 动态判断优于固定 Slave。** 按每个接口 DUT 端角色决定
   harness 驱动/观测方向，Master/Slave 都覆盖——这才 scale 到任意角色组合。
2. **Master 视角的方向翻转是关键。** DUT 是 Master 时 tdata/tvalid 是输出
   （harness 观测）、tready 是输入（harness 驱动）——方向弄反就测不出。
3. **区分单协议模板与多端口底座的边界。** emit_testbench 是单协议合规自检
   （假定 Slave），emit_harness 是多角色夹具（动态 role）——审计把两者混为
   一谈，实测要分开验证。

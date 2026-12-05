# 302 · 核实审计三.1「emit_testbench 固定 Slave，Master 被拒」确认成立

## 来源：审计三.1「单协议模板全部固定为 DUT=Slave 视角」

审计原文：

> 单协议模板全部固定为 DUT=Slave 视角（Master DUT 会因方向不符被拒）

298 验证了 `emit_harness`（多端口底座）**支持** Master 视角（动态 role）。
本轮验证 `emit_testbench`（单协议模板）——确认审计说的"Master 被拒"**成立**。

## 本轮实测：Master DUT 被明确拒绝

用 AXI-Stream **Master** 视角 DUT `mstr_dut`（输出 `m_axis_tdata/tvalid/tlast`、
输入 `m_axis_tready`），调用 `emit_testbench(protocol=axi4_stream)`：

```
Cannot emit a 'axi4_stream' testbench for mstr_dut: the DUT was classified as
a axi4_stream **master**, but the generated testbench acts as the **bus slave**
(it drives the response side and waits for the DUT's requests). Port directions
therefore disagree:
  tdata->m_axis_tdata   (expected DUT input, got output)
  tvalid->m_axis_tvalid (expected DUT input, got output)
  tlast->m_axis_tlast   (expected DUT input, got output)
  tready->m_axis_tready (expected DUT output, got input).
Write a master-side testbench manually, or run emit_testbench on the peer
device this master talks to.
```

**确认**：emit_testbench 固定生成 Slave 视角 TB，遇 Master DUT 拒绝生成（不
产出错误方向的 TB）。

## 拒绝是合理的（不是缺陷）

emit_testbench 生成的是**协议合规自检 TB**——它假定自己是 bus slave（驱动
响应侧、等 DUT 发起请求）。若 DUT 是 Master，方向必然全反，生成的 TB 会
驱动 DUT 的输出、观测 DUT 的输入——逻辑错乱。

**拒绝 + 明确报错优于静默生成错误 TB**。

## 错误信息的质量（值得肯定）

拒绝信息不是干巴巴一句"方向不符"，而是：

1. **指明 DUT 被分类成 master**（角色判定）
2. **解释 TB 是 bus slave**（为何冲突）
3. **逐端口列出方向 disagreement**（tdata/tvalid/tlast 期望 input 实际
   output、tready 反之）——LLM 能精确定位
4. **给两条出路**：手写 master 侧 TB，或对 master 通信的对端设备跑
   emit_testbench

这是"失败可归因"的范本——用户知道为什么被拒、怎么绕。

## 两个工具的分工（审计把两者混为一谈）

| 工具 | 角色 | Master 支持 |
|---|---|---|
| `emit_testbench` | 单协议合规自检 TB（假定 DUT=Slave） | ❌ 拒绝（明确报错）|
| `emit_harness` | 多端口多角色夹具（动态 role） | ✅ 支持（298）|

审计三.1 说"Master 被拒"对 emit_testbench **成立**；但对 emit_harness
**不成立**（298 已修）。两者是互补的：单协议自检用前者，多角色夹具用后者。

## 审计三.1 最终状态

| 限制 | 工具 | 状态 |
|---|---|---|
| 固定 Slave，Master 被拒 | emit_testbench | ⚠️ **确认成立**（本轮），但拒绝合理 + 报错高质量 |
| 固定 Slave，Master 被拒 | emit_harness | ✅ 已修（298）|
| 多接口只驱动一个，其余悬空 | emit_harness | ✅ 已修（295）|

## 沉淀

1. **拒绝 + 高质量报错优于静默生成错误 TB。** emit_testbench 遇 Master
   不硬生成方向全反的 TB，而是明确拒绝并逐端口解释——这是负责任的行为。
2. **错误信息要给出路。** "Write a master-side TB manually, or run on the
   peer device"——两条明确出路让用户知道怎么绕，比只报"失败"有用得多。
3. **审计把两个工具混为一谈。** 三.1 的"固定 Slave"对 emit_testbench 成立、
   对 emit_harness 不成立——实测要分开验证，不能一概而论。
4. **设计边界要如实承认。** emit_testbench 是单协议合规自检（假定 Slave），
   这不是 bug 而是边界；多角色需求由 emit_harness 承担——如实标注比假装
   全覆盖更负责。

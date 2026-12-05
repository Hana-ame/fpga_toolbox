# 291 · 核实审计二.2「SV interface/struct 未展开」已修

## 来源：审计二.2「SystemVerilog interface/modport 与 typedef struct 未真正展开」

审计原文：

> core/slang_backend.py 虽然识别了 InterfacePort，但没有从 slang AST 中把
> interface 内部成员信号、modport 方向以及 typedef struct packed 的字段层级
> 展开出来；emitters/orchestrator.py（第 294–308 行）遇到 SV interface 端口
> 会直接拒绝生成。

## 本轮实测：SV interface 与 struct packed 均已展开

构造含 SV interface（`axis_if` 带 modport master/slave）+ struct packed
（`dsp_pkg::cfg_t`）的 DUT `dsp_seg`，调用 `extract_interfaces`：

### SV interface 展开

| 验证点 | 结果 |
|---|---|
| `interface_state` | `"expanded"` ✅ |
| `unexpanded_sv_interfaces` | `[]`（无未展开端口）✅ |
| s_axis 展开的 port_map | `{tdata: s_axis.tdata, tvalid: s_axis.tvalid, tready: s_axis.tready, tlast: s_axis.tlast}` ✅ |
| m_axis 展开的 port_map | `{tdata: m_axis.tdata, ...}` ✅ |

interface 内部成员信号被展开成扁平 `port_map`（`tdata→s_axis.tdata`）——
LLM 能看到 interface 里的每个成员，下游 TB 生成/契约校验**不需要改**就能
按成员名接线。

### struct packed 展开

```
struct_ports.cfg = {
  struct_type: dsp_pkg::cfg_t, direction: input,
  fields: [
    {name: coeff_a, width: 4, width_expr: [3:0]},
    {name: coeff_b, width: 4, width_expr: [3:0]},
    {name: bypass,  width: 1, width_expr: ""}
  ],
  total_width: 9
}
```

typedef struct packed 的字段层级（字段名 + 位宽 + 位宽表达式）完整展开，
`total_width` 给出打包总宽度——LLM 能看到打包总线内部结构。

## 代码链路

`core/sv_iface_expand.py`：

- `parse_interface` / `_parse_iface_body`：解析 interface 内部成员信号 +
  modport 方向
- `IfaceDef.member_map(modport)`：按 modport 过滤成员方向
- `resolve_width` / `parse_struct_fields`：解析 `typedef struct packed` 字段表
  并解析位宽表达式
- `iface_defs`/`struct_defs` 提供时，把 interface 端口内部成员展开成
  `port_map`、struct 端口展开成 `struct_fields`

审计说的"orchestrator.py 遇到 SV interface 端口直接拒绝生成"已不成立——
interface_state=expanded，接口被展开成 port_map 参与下游处理。

## 审计二.2 状态

| 子项 | 状态 |
|---|---|
| SV interface 内部成员展开 | ✅ 已修（本轮：axis_if → 4 成员 port_map） |
| modport 方向 | ✅ 已修（master/slave modport 解析） |
| typedef struct packed 字段层级 | ✅ 已修（本轮：cfg_t → 3 字段 + total_width） |

## 沉淀

1. **interface 展开成扁平 port_map 是关键设计。** `{tdata: s_axis.tdata}`
   与既有扁平端口同构，下游 TB 生成/契约校验不需改就能按成员名接线——
   这是"展开"能落地的前提。
2. **struct 展开要给 total_width。** 字段表让 LLM 看到内部结构，
   total_width 让它知道打包总宽度，两者都要。
3. **端到端测 SV interface + struct 才算测到。** 只测扁平端口测不出"未展开"
   问题——必须构造带 interface 端口 + struct 端口的 DUT。

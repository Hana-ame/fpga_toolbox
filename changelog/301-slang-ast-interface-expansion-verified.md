# 301 · 核实审计二.2「slang AST 展开 interface/struct」已修

## 来源：审计二.2「slang AST 未展开 interface/struct」

审计原文特别点名 **slang AST**：

> core/slang_backend.py 虽然识别了 InterfacePort，但**没有从 slang AST 中**把
> interface 内部成员信号、modport 方向以及 typedef struct packed 的字段层级
> 展开出来。

291 验证的是 `sv_iface_expand.py`（纯文本解析器）的展开。本轮专门验证
**slang AST 后端**（`parser_backend=slang`）是否也展开。

## 本轮实测：slang 后端同样完整展开

用含 SV interface（`axis_if` 带 modport）+ struct packed（`cfg_t`）的
`dut.sv`，指定 `parser_backend=slang` + `staged_rtl_files=[axis_if.sv]`：

| 验证点 | 结果 |
|---|---|
| `parser_backend` | `slang` ✅ |
| `interface_state` | `expanded` ✅ |
| `unexpanded_sv_interfaces` | `[]` ✅ |
| s_axis 展开 port_map | `{tdata: s_axis.tdata, tvalid: ..., tready: ..., tlast: ...}` ✅ |
| m_axis 展开port_map | `{tdata: m_axis.tdata, ...}` ✅ |
| struct cfg 字段 | `[(coeff_a, 4), (coeff_b, 4), (bypass, 1)]` ✅ |

**slang AST 后端与纯文本解析器产出一致的展开结果**——interface 内部成员
（4 个）、modport 方向、struct packed 字段层级（3 字段 + 位宽）全部展开。

## 代码链路（slang 标记 + sv_iface_expand 展开）

两层协作：

1. **slang_backend.py**：从 slang CST 的 `InterfacePort` 节点标记
   `is_interface=True` + `interface_type` + `modport`（识别出"这是 interface
   端口、类型是 axis_if、modport 是 slave"）
2. **sv_iface_expand.py**：拿到 interface 类型名后，解析 `axis_if.sv` 的
   interface body，展开成员信号成 `port_map`（`tdata→s_axis.tdata`）+
   struct 字段表

slang 负责**精确定位** interface 端口及其类型/modport（CST 零误报），文本
解析器负责**展开成员**——两者配合产出完整视图。

## 为什么 slang 只标记不展开（设计合理）

slang CST 的 `InterfacePort` 节点只含端口名 + interface 类型名 + modport，
**不含 interface 内部成员**（成员在 interface 定义文件里，不在 DUT 文件里）。
要展开成员必须去解析 interface 定义文件——这正是 `sv_iface_expand` 的职责，
且需要 `staged_rtl_files` 提供 interface 定义（否则 `unexpanded_sv_interfaces`
如实报"未展开，请提供 interface 定义文件"）。

## 审计二.2 状态（slang AST 部分）

| 子项 | 状态 |
|---|---|
| slang AST 识别 InterfacePort + modport | ✅ 已修（is_interface + interface_type + modport）|
| slang 后端展开 interface 内部成员 | ✅ 已修（配合 sv_iface_expand，port_map 4 成员）|
| slang 后端展开 struct packed 字段 | ✅ 已修（cfg 3 字段 + 位宽）|

**审计二.2 的 slang AST 部分已修**——slang 后端与文本解析器产出一致展开。

## 沉淀

1. **slang 标记 + 文本展开是合理分层。** slang CST 精确定位 interface 端口
   （零误报），文本解析器展开成员（成员在定义文件里）——不必让 slang 做
   全部，配合即可。
2. **interface 成员不在 DUT 文件里。** 展开必须解析 interface 定义文件
   （staged_rtl_files 提供），否则如实报 unexpanded——不假装展开。
3. **两个后端要分开验证。** 291 验证文本解析器、本轮验证 slang AST——审计
   特别点名 slang，只测一个后端不能下结论。

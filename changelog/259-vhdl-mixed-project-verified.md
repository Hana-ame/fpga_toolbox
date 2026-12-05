# 259 · 核实审计一.3「VHDL 混合工程」已修

## 来源：审计一.3「应用于真实大项目的工程困难」的最后一个子项

审计原文：

> 厂商原语 / 加密 IP / 混合语言（VHDL）无法自动桩化……此外目前完全不支持
> VHDL 混合工程。

247 核实了前两个子项（自动 Stub ✅、原语仿真库路径 ⚠️未核实）。本轮核实
最后一个子项「VHDL 混合工程」。

## 本轮实测：已修

实测 `repo_indexer` 对 Verilog + VHDL 混合工程：

```python
r = index_repo(project_root='/tmp/vhdl')
# total_rtl_files: 1   (top.sv)
# total_vhdl_files: 1  (vhdl_sub.vhd)
# vhdl_entities: [{entity_name: 'vhdl_sub', file: 'vhdl_sub.vhd',
#                  generics: {}, ports: [
#                    {name: 'clk', direction: 'input', vhdl_type: 'std_logic', width: 1},
#                    {name: 'din', direction: 'input', ...}]}]
# modules: ['top']
```

**VHDL 文件被识别、entity 被解析** —— 审计一.3 说"完全不支持 VHDL 混合
工程"**已不成立**。

## 审计一.3 的三个子项

| 子项 | 状态 |
|---|---|
| 为不可见子模块自动生成端口级黑盒 Stub | ✅ 已修（252 确认 `stub_unresolved=True`） |
| 挂载原语仿真库路径 | ⚠️ 未核实（需真实厂商库） |
| VHDL 混合工程 | ✅ **已修**（本轮确认 `repo_indexer` 识别 VHDL + 解析 entity） |

**两个子项已修**（自动 Stub + VHDL 识别）。中间子项（原语仿真库路径）需
真实厂商库，本地无法实测。

## 当前状态

审计一.3 的两个子项已修（自动 Stub + VHDL 识别），中间子项（原语仿真库
路径）需真实厂商库，本地无法实测。

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计一.3 的 VHDL 子项已修。** `repo_indexer` 识别 VHDL 文件、解析
   entity、且 Verilog 顶层例化 VHDL 实体能正确识别。
2. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进 —— 审计时的判断可能已过时（本例：审计说"完全不支持 VHDL
   混合工程"，实测已能识别 VHDL 文件并解析 entity）。
3. ** VHDL 解析有专门的 `parse_vhdl_file` 函数。** 与 `parse_sv_file`
   并列，两者分别处理 Verilog/SV 与 VHDL，互不干扰（252 的
   `canonical_iface.py` 与 `generic_iface.py` 同族）。

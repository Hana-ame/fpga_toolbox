# 289 · 核实审计一.3「VHDL 混合工程识别」已修

## 来源：审计一.3「混合语言（VHDL）完全不支持」

审计原文：

> 此外目前完全不支持 VHDL 混合工程。

## 本轮实测：VHDL 识别已修

### 场景 1：纯 VHDL entity 识别

构造 `fifo_ctrl.vhd`（entity + architecture，6 个端口），调用 `index_repo`：

| 验证点 | 结果 |
|---|---|
| `total_vhdl_files` | 1 ✅ |
| `vhdl_entities` | `[{entity_name: fifo_ctrl, file: fifo_ctrl.vhd, ...}]` ✅ |
| 端口方向/类型/宽度 | `clk:input std_logic`、`empty:output std_logic` 等全部正确 ✅ |
| `vhdl_warnings` | 0 ✅ |

### 场景 2：Verilog 例化 VHDL entity（跨语言）

构造 `top.sv` 例化 `fifo_ctrl`（VHDL entity），调用 `resolve_deps`：

| 验证点 | 结果 |
|---|---|
| `all_files` | `["fifo_ctrl.vhd", "top.sv"]` ✅ |
| `closure_is_complete` | `True` ✅ |
| `unresolved_instantiations` | `{}`（fifo_ctrl 已在仓库内定义，无需 stub）✅ |
| `stubbed_modules` | `[]` ✅ |

**跨语言依赖闭包正确追踪**：Verilog 顶层例化 VHDL entity，工具能识别到
`fifo_ctrl.vhd` 并纳入闭包，`closure_is_complete=True`（不是误报缺文件）。

## 审计一.3 的三个子项全部已修

| 子项 | 状态 | 证据 |
|---|---|---|
| 自动 Stub | ✅ 已修 | 288（MMCME2_BASE stub 生成 + 编译通过） |
| filelist 挂载原语库 | ✅ 已修 | 260 |
| VHDL 识别 | ✅ **已修** | 本轮（vhdl_entities 识别 + 跨语言闭包） |

## 代码链路

- `repo_indexer.py`：一次遍历同时扫 Verilog 与 VHDL 后缀，VHDL 单独一份
  （`rtl_files` 保持纯 Verilog 语义，VHDL 不混入以免 `parse_sv_file` 解析
  `.vhd` 得到垃圾 AST）；`parse_vhdl_file` 提取 entity/architecture/端口
- `vhdl_parser.py`：`VHDL_EXTS` 唯一定义处，两处不重复定义避免漂移

## 沉淀

1. **跨语言闭包是真实需求。** 真实 FPGA 工程 IP 常以 VHDL 交付，Verilog
   顶层例化 VHDL entity 是常态——工具能追踪到并纳入闭包，才不会误报
   "缺文件"把用户引向去补一个不存在的 Verilog 文件的错路。
2. **Verilog 与 VHDL 解析器不能混用。** `parse_sv_file` 会把 `.vhd` 当
   Verilog 解析得到垃圾 AST，所以 repo_indexer 严格分开两份文件列表。
3. **纯验证轮也有价值。** 本轮无代码改动，但把"VHDL 已修"从推断变成
   端到端实测证据，changelog 才有据可查。

# 260 · 核实审计二.3「实例参数传播」已修

## 来源：审计二.3「实例参数传播」的端到端走查

审计原文：

> 缺少"实例参数传播"与"端口-时钟域-控制依赖"结构化视图。同一子模块在
> 不同父模块里可能以不同参数（DATA_W、CH_NUM）例化；目前
> extract_interfaces 只看模块声明的默认参数，**不结合父级例化覆盖值**。

## 本轮实测：已修

实测 `index_repo` 从父模块例化**自动发现**参数覆盖：

```python
r = index_repo(project_root='/tmp/instparam')
# parent.instantiation_params:
#   {"child": [{"instance": "u_child", "params": {"DW": 32}}]}
```

摊平成 `param_overrides={'child.DW': 32}` 传给 `extract_interfaces`：

```python
r2 = extract_interfaces(rtl_file='child.sv', param_overrides={'child.DW': 32})
# child ports width: [('clk', 1), ('din', 32), ('dout', 32)]
```

**端口宽从 8（默认）传播到 32（父模块覆盖值）** —— 审计二.3 的「实例参数
传播」**已修**。

## 完整链路

| 段 | 工具 | 结果 |
|---|---|---|
| 父模块例化自动发现参数覆盖 | `index_repo` | ✅ `parent.instantiation_params` |
| 摊平成点号键 | 调用方 | ✅ `{'child.DW': 32}` |
| 子模块端口宽按覆盖值重算 | `extract_interfaces` | ✅ `din/dout = 32`（默认 8） |

**这是审计二.3 的「实例参数传播」完整链路** —— 235 修了点号键（`sub.DW`）
的接受，本轮确认整条链路（父模块例化 → 摊平 → 子模块端口宽重算）可用。

## 当前状态

审计二.3 的「实例参数传播」已修：

- `index_repo` 从父模块例化**自动发现**参数覆盖；
- 摊平成点号键传给 `extract_interfaces`；
- 子模块端口宽按覆盖值重算（默认 8 → 覆盖 32）。

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计二.3 的「实例参数传播」已修。** `index_repo` 从父模块例化自动
   发现参数覆盖，摊平成点号键传给 `extract_interfaces`，子模块端口宽按
   覆盖值重算（默认 8 → 覆盖 32）。
2. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进 —— 审计时的判断可能已过时（本例：审计说"不结合父级例化
   覆盖值"，实测已能自动发现并传播）。
3. **这条链路跨三个工具。** `index_repo`（发现参数覆盖）→ 调用方（摊平）
   → `extract_interfaces`（重算端口宽）。**跨工具的链路要端到端实测**，
   只测单个工具会漏掉中间的接线问题（如 235 的点号键）。

# 210 · 空索引静默成功：路径指错要两步之后才暴露

## 来源：把 209 的审查视角推广到所有工具

209 抓到的是"比对工具在参数退化时回 `ok=True`"。这轮把这个视角**系统化**：
列出所有接受列表/字典输入、且返回 `ok` 判定的工具（16 个），逐个问

> 什么样的输入会让它"看起来成功"但实际什么都没做？

逐个实测后，`lint_tb`、`run_sim`、`resolve_deps`、`coverage_gate` 都已正确
处理（要么空规则集等价于全部规则，要么显式判负）。只有 `index_repo` 有漏。

## 缺陷：`index_repo` 扫出空索引时，`ok=True` 且零诊断

```python
call_tool("index_repo", {"project_root": "/path/to/empty_dir"})
->  ok=True,  modules={},  diagnostics=[]
```

目录存在但不是 RTL 工程时（把 `src/` 写成 `src/hdl/`、指到只有脚本的目录、
克隆下来的仓库还在子目录里），调用方看到 `ok=True` 会继续往下走，把
**"路径指错"** 当成 **"这个仓库确实没有模块"**。

错误在**两步之后**才暴露，而且形式是：

```
resolve_deps('top') -> Module 'top' not found. Available: []
```

—— 指向**模块名**，完全不指向**路径**。排查方向被引偏。

这与前几轮同类问题结构一致（changelog 208 的 `checks=0`、209 的退化 keys）：
**一个"成功"的返回值，如果无法反证，就是假报告。**

## 修法：分两种情形给不同提示

两种空索引的成因和排查方向完全不同，所以不能合并成一条：

| 情形 | 诊断 | 为什么这样分 |
|---|---|---|
| 一个 RTL 文件都没找到 | "No RTL/SystemVerilog files found under \<root\>… Check that project_root points at the actual HDL root." | 极可能路径指错 |
| 扫到 RTL 但解析出 0 个模块 | "N RTL file(s) were scanned but 0 modules were parsed. Typical causes: only macros/comments, modules inside `ifdef needing -D, or encrypted/vendor IP." | 文件在，但内容/宏不对 |

复用既有 `W101`（"被 include 的文件未进沙箱"那种"找不到东西"的语义），
不新开诊断码 —— 新码要配套文档行、触发测试、以及 MCP 客户端的码表，而语义
上它确实是同一类"引用不存在"。

## 验证

| 输入 | 修前 | 修后 |
|---|---|---|
| 空目录 | ok + 0 诊断 | ok + "No RTL files found…project_root" |
| 只有宏的 .sv | ok + 0 诊断 | ok + "0 modules were parsed…ifdef/-D" |
| 不存在路径 | 已经报错 | 不变 |
| 正常工程（hier_param / ibex 342 模块） | ok | **无告警**（防误报） |

真实 IP 压测仍 31/31（ibex 14/14、picorv32 17/17），说明没有在真实仓库上误报。

## 新增测试（`tests/test_regression.py`）

`test_empty_index_is_reported_not_silent` —— 三个情形 × 多条断言：

* 空目录：`ok=True`（不改变成功语义）**且**告警含 "No RTL/SystemVerilog files
  found" 与 "project_root"；
* 只有宏：告警含 "0 modules were parsed" 且提到 `ifdef`/`-D`；
* 正常工程：**不得**出现这两条告警（防误报，与另两条同等重要）。

反假通过：删掉诊断注入块 → 4 条断言同时红，复原后全绿。

## 顺带确认（本轮系统化扫描的结果）

| 工具 | 退化输入 | 行为 | 结论 |
|---|---|---|---|
| `lint_tb` | `rules=[]` | 等价全部规则（C1/C2 照样报） | ✅ 正确 |
| `lint_tb` | `rules=['handshake']` | 只跑该组，clocking 问题不报 → `ok=True` | ✅ 语义正确 |
| `run_sim` | `expected_suites=[]` | 仍核对实际启动过的套件 | ✅ 已处理 |
| `resolve_deps` | 空索引 | `ok=False` + `Available: []` | ✅ 正确 |
| `coverage_gate` | 指标缺失/零分母 | `passed=False` + "cannot verify" | ✅ 正确 |
| `compare_harness_transactions` | 退化 keys | 209 已修 | ✅ |
| **`index_repo`** | **空索引** | **ok + 0 诊断** | ❌ **本条修掉** |

## 沉淀：把"退化输入清单"变成例行检查

前几轮的教训（208 计数、209 退化 keys、本条空索引）可以合并成一个可复用的
审查动作：

> **对每个"返回成功/失败"的工具，构造使它的判据退化的输入，看它是否还回成功。**

具体退化形态（目前实际遇到的）：

1. 空集合作为判据（`keys=[]`、零 RTL 文件、零模块）；
2. 判据引用的字段/文件不存在；
3. 数量为零导致"全部满足"（零分母、零检查项）；
4. 参数组合使某一路径根本没执行（`checks` 漏计）。

这四类都不需要了解业务逻辑，只需看函数签名就能构造 —— 所以它应该成为新增
工具时的标准 checklist，而不是每次靠偶然发现。

# 338 · 按职责域 + 流程阶段重组 fpga_toolbox（架构工程化）

## 背景：架构评估报告的落地（用户要求）

用户要求把项目按**职责域**和**流程阶段**分类：「和 eda 交互的 tools、和 uvm
交互的、和 verilog 交互的、和 report 交互的，各个流程（前/后/RTL/仿真/综合）
都要分开」。

架构评估（`docs/ARCHITECTURE_REVIEW.md`）原把「顶层散文件归类」列为高风险
（171 处 import 引用顶层模块路径），本项用**迁移 + 别名 shim** 策略把风险降到零。

## 分好的 6 个域

按「职责域 × 流程阶段」：

| 域（包） | 流程阶段 | 模块 |
|---|---|---|
| `rtl/` | **前处理 / RTL 解析** | iface_extractor, canonical_iface, generic_iface, project_context, repo_indexer, vendor_stub, vhdl_parser, constraint_lint |
| `validation/` | **验证执行（UVM/测试台/变异）** | tb_emitter, tb_linter, self_auditor, mutation_runner, suggest_mutations, coverage_gate |
| `eda/` | **EDA 交互（仿真/综合/形式化/后处理）** | sim_runner, eda_env, eda_campaign, cdc, formal, netlist, parsers, remote, vendor_qor, yosys, cex |
| `report/` | **报告呈现（后处理）** | trace_replay, waveform_scan, waveform_diag, result_normalizer, visual_renderer |
| `emitters/` | **代码生成** | 22 个协议发射器（原已拆好） |
| `core/` | **基础（解析/类型/校验）** | lexer, sv_parser, builtin_parser, slang_backend, validator, types, common |

顶层只留**横切基础设施**（不属于任何单一域、被所有域调用）：`cli`、`registry`、
`mcp_server`/`mcp_resources`、`sandbox_copier`、`protocol_tb_emitter`（已是
emitters 的兼容门面）、`__main__`、`_compat_shim`。

## 关键技术：迁移 + sys.modules 别名 shim

171 处 import 引用顶层模块路径，不能一次性全改。做法：

1. 实现用 `git mv` 移入域子包（保留历史）；
2. 旧路径 `fpga_toolbox/<模块>.py` 改成**别名 shim**：末尾调
   `install_alias()` 把 `sys.modules["fpga_toolbox.<模块>"]` 替换成**实现模块
   对象本身**。于是 `import fpga_toolbox.<模块> as m` 拿到的就是实现模块，
   monkeypatch / isinstance / 模块级缓存与移动前**逐字节等价**，171 处引用
   **零改动**。

新代码直接 import `fpga_toolbox.<域>.<模块>`。

## 三个被测试当场抓住的坑（都已修）

1. **转发 shim 破坏 monkeypatch**：首版用 `import *` + re-export 转发，但测试
   `_sa.tool_lint_tb = stub` 打桩旧路径，若 shim 与实现是两个对象，patch 只改
   shim 属性、影响不到实现 → `test_regression` 的 E040 用例红。改别名方案解决。
2. **相对 import 上提漏两种形式**：①子包内函数体内的延迟 `from .core.X`（只改
   行首会漏）；②`from . import X` 形式（正则只匹配 `from .X` 会漏）。都被测试抓到。
3. **shim 入口 + 双导入警告**：`python fpga_toolbox/iface_extractor.py` 直接跑
   shim 会丢失 `__main__`。用 runpy 会触发 `RuntimeWarning: found in
   sys.modules`（CI 有守卫查）。改用 AST 取出实现的 `__main__` 块源码、把相对
   import 重写成绝对后 exec —— 忠实复刻入口逻辑（含 repo_indexer 的条件分支）
   且不重复加载模块。

## 验证

- 全套件 sweep：**31 个测试文件全 PASS**（含真实跑 verilator 的
  test_protocol_emitter_coverage）。
- `verify_invariants --fast` 5/5 层全绿；registry 32 工具不变；schema 双射不变。
- 别名 monkeypatch 生效可还原（`_sa is impl` 同一对象）。
- 两个直接运行入口（单文件 + `-m`）输出真实 JSON、无 RuntimeWarning。

# 336 · 拆出 harness_html_report：multi_port 减重 187 行 + 消除 _dir_of 三重复制

## 背景：架构评估后的第一刀（低风险、有先例）

架构评估（`docs/ARCHITECTURE_REVIEW.md`）指出 `emitters/multi_port.py` 是全项目
最大单文件（拆前 2715 行），且 `emitters/` 已有成功拆分先例
（`harness_compare` / `harness_verify` / `harness_templates`）。本次照该先例做
**纯代码搬运 + 去重**，不改任何行为。

## 做了什么

### 1. 抽出 `harness_html_report.py`（+187 行职责移出）
`render_domain_map_html`（端口→时钟域映射表）与 `render_cfg_table_html`
（cfg 配置端口表）两个自包含的 HTML 渲染器，从 `multi_port.py` 移到独立模块。
沿用本部门既有模式：模板常量与 `_dir_of` 均从叶子模块 `harness_templates`
导入，`HarnessPlan` 用 `TYPE_CHECKING` 导入，**零循环依赖**。

`multi_port.py`：2715 → 2528 行。

### 2. `_dir_of` 收敛为单一权威来源
`_dir_of`（查端口方向）原本**重复定义了两份**：`multi_port.py` 与
`cocotb_harness.py` 各一份。统一搬到零 import 的叶子模块 `harness_templates.py`
（纯字面量 + 这个纯函数，任何一方 import 都不会成环），两处改为从它导入。

> 修正：本轮早先口头说「三处复制」不准确 —— `cocotb_harness` 是**自己定义**的
> 一份，`multi_port` 一份，共 **2 份**定义；收敛后为 **1 份**。

### 3. 函数数守恒（Layer 4 覆盖率门禁相关）
拆分前 `emitters/` 相关函数：multi_port 18 + cocotb `_dir_of` 1 = **19**；
拆分后：multi_port 15 + harness_html_report 2 + templates 1 = **18**。
净 **−1** 恰好等于删掉的 `cocotb_harness` 重复 `_dir_of`。**纯去重，零逻辑丢失**。

## 验证

- `python3 -m compileall` 全绿；`from fpga_toolbox.registry import TOOL_REGISTRY`
  导入链完整（32 工具不变）。
- 渲染器仍被 `multi_port.tool_emit_harness` 调用（2401/2413 行），且被
  `test_multi_port_harness.test_domain_map_html_covers_every_port` 等覆盖 ——
  Layer 4 的函数覆盖率不因搬运而掉。
- 直接相关 6 个套件全 PASS：test_multi_port_harness / test_cocotb_harness /
  test_generic_iface / test_param_and_domain / test_sv_iface_expand /
  test_review_183_fixes。
- `verify_invariants --fast` 5/5 层全绿。

> 说明：完整 Layer 4（trace 全覆盖）依赖 simulator，本 zero-EDA 环境无法运行；
> 已用「函数数守恒 + 渲染器仍被测试调用」旁证覆盖率不掉。

# 313 · 拆出 multi_port.py 事务比对到 harness_compare.py

## 来源：外部审查 Medium-term「上帝模块」

外部审查点名 `emitters/multi_port.py` 长到 **3136 行**，混杂四块职责：规划
（`plan_harness` / `validate_phases`）、SV 渲染（`render_harness` /
`_drive_block`）、HTML 报告（`render_domain_map_html`）、事务比对（parse /
compare）。改任何一处都要通读数千行。

## 第一刀：切最干净的边界

事务解析与比对块（**280 行**）抽到独立模块 `emitters/harness_compare.py`。
选它做第一刀的理由：它**只依赖 `json` / `re` 与 typing**，与渲染、规划完全
无耦合，是最干净的切分边界（不像 `render_harness` 强耦合 `HarnessPlan` 与
一堆 `_drive_block` 辅助）。

抽出三个符号：

- `parse_harness_transactions` — 从 harness stdout 解析 `HARNESS_TXN` 记录
- `compare_transactions` — 实录事务与**调用方提供的**参考事务逐条比对
- `tool_compare_harness_transactions` — MCP 工具入口

## 兼容性：multi_port 保留 re-export

4 个测试文件与 registry 都写的是 `from .emitters.multi_port import ...`。拆出
后 `multi_port.py` 末尾保留这三个符号的 re-export（`# noqa: E402,F401`），
既有调用方**一行不改**。新代码建议直接从 `emitters.harness_compare` 导入。

`multi_port.py`：3136 → 2866 行。后续可继续切 SV 渲染与 HTML 报告两块。

## 引出的 lint 修复

拆分引入 7 处 ruff 违规（CI lint 失败）：

- `harness_compare.py`：I001 import 未排序、F401 顶部误加未用的
  `err_result`/`ok_result`（`tool_*` 里有局部 import）、F811 与之重名
- `multi_port.py`：F401 删掉不再使用的 `import json`（比对块搬走后不再用）；
  E402 + F401 给 re-export 门面加 noqa（置于文件末尾是有意的兼容门面）

## 验证

| 检查 | 结果 |
|---|---|
| 双向 import（multi_port 兼容 / harness_compare 直连）| ✅ |
| 功能冒烟：解析 2 事务、比对一致 ok=True、错值 ok=False 带 first_mismatch | ✅ |
| 5 个相关套件（multi_port_harness / cocotb_harness / review_183 / param / real_project_layout）| 全 PASS |
| ruff（两文件）| All checks passed! |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47609047815`，含 lint 修复）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **拆上帝模块先切最干净的边界。** 不碰强耦合核心（`render_harness` 强依赖
   `HarnessPlan` + 一堆 `_drive_block`），先抽零耦合的事务比对——一刀就减
   280 行且零功能风险。
2. **拆分必须保持兼容门面。** 4 个测试文件 + registry 都从 `multi_port`
   import，不保留 re-export 就要改十几处调用方。门面让拆分对外零感知。
3. **拆分会连带引入 lint 违规，要当场清。** 搬走的代码带走它的依赖
   （`json` 在 multi_port 变未使用）、新模块的 import 要排序、re-export 要
   标 noqa——拆完不跑 ruff 就推，CI lint 会红。
4. **`_parse_txn_log` 里 `json.loads` 用的是模块级 `json`**，搬到新模块后要
   确认新模块 import 了 `json`（否则运行时 NameError）——编译通过不代表
   import 齐全，要跑一次功能冒烟。

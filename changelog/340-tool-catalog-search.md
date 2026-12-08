# 340 · 按职责搜索工具（工具目录 + MCP resource template）

## 背景：用户需求

用户要求「能够按职责搜索到用什么 tools」。此前 32 个工具平铺在 `TOOL_REGISTRY`，
Agent 只能靠 `tools/list` 的英文 description 逐个猜「这个任务该用哪个」。

## 做了什么

### 1. 工具目录 + 搜索（`fpga_toolbox/tool_catalog.py`，新模块）
给每个工具打**职责域 × 流程阶段**双标签：

- **domain（职责域，和什么打交道）**：`rtl`（Verilog/SV 设计）/ `verification`
  （UVM/测试台/变异/形式化）/ `eda`（仿真器/综合器/厂商 QoR）/ `report`
  （波形/报告呈现）/ `infra`（索引/沙箱/远程）
- **stage（流程阶段，流程哪一段）**：`pre`（前处理）/ `generate`（生成）/
  `run`（执行）/ `post`（后处理）/ `analyze`（分析）

`search_tools(query, domain, stage)` 按关键词（中英文职责词 + 工具名 + when +
description）检索。例：`波形` → `diagnose_waveform`/`trace_replay`；`qor` →
6 个厂商 QoR 解析器。

`validate_catalog()` 与 registry 对账：两边名字必须完全一致（防「加工具忘分类」
或「改名后目录失效」）。

### 2. 暴露为 MCP resource（`mcp_resources.py`）
- `fpga-toolbox://tools/catalog` —— 按职责域 × 流程阶段分组的全目录（静态）；
- `fpga-toolbox://tools/search?q={query}&domain={domain}&stage={stage}` ——
  **resource template**，Agent 传职责关键词即返回该用哪些工具 + 无匹配时给
  「怎么改关键词」引导（不是空表让调用方猜）。

刻意**不新增 registered tool**：加 tool 会触发 Layer 1 schema↔signature 双射 +
Layer 5 文档计数门禁，而目录/搜索是「元信息」不是「跑任务的工具」，作为
resource 暴露更贴合语义且不碰那两道门禁。

## 被测试抓到的真实 bug（都修了）

1. **server 构造 available 列表崩**：`[r["uri"] for r in list_resources()]` 假设
   每项都有 `uri`，但 search template 用 `uriTemplate` → `KeyError: 'uri'`。
   改成同时列出静态 uri 与 template（后者标 `[template: 填 {query} 等参数]`）。
2. **测试遍历 resources 假设有 uri**（两处）：改成区分静态 resource 与 template，
   template 单独验证 `{query}` 占位符存在。

## 验证

- 全套件 **32 个测试文件全 PASS**（含新增 `tests/test_compat_shim.py`）；
- `verify_invariants --fast` 5/5 层；ruff 全过；registry 仍 32 工具（未加 tool）；
- MCP 端到端：`resources/read fpga-toolbox://tools/search?q=波形` 命中
  `diagnose_waveform`/`trace_replay`；`?domain=eda` 含 `run_sim`；无匹配给引导；
  catalog 含 rtl/verification/eda/report 四个职责域分组。

> 教训：MCP resource 有「静态 uri」和「uriTemplate」两种，遍历时不能假设都有
> `uri`。加 template 会牵动 server 的 available 列表构造和遍历测试 —— 三处要一起改。

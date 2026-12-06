# 318 · ruff 正式启用 B (bugbear) 规则

## 来源：审查 Medium-term「放宽 ruff 规则（加 B/S）」的最终落地

315 评估了加 B/S 规则的代价（全开 B+S 报 48 个，多数是已校验的 subprocess
提示），本轮把评估结论正式落进 `pyproject.toml`。

## 改动

### 1. ruff 配置加 B 规则

```toml
select = ["E4", "E7", "E9", "F", "I", "B"]
ignore = ["B023", "B904"]
```

- **加 B**：抓 zip 无 strict（B905）、闭包晚绑定（B023）等真实陷阱
- **S 不开**：实测报 48 个发现，多数是已校验的 subprocess 提示，会淹没真正的
  发现（见 315）
- **B023 / B904 全局 ignore**（已逐个核实为误报/设计意图，理由写在配置注释里）

### 2. 修 B007 ×3（循环变量未用，改 `_` 前缀，零行为变化）

| 文件 | 改动 |
|---|---|
| `constraint_lint.py:416` | `for ref, _ln, cmd` → `_cmd`（cmd 在循环体未用）|
| `emitters/cocotb_harness.py:761` | `for idx, c` → `_idx`（idx 在循环体未用）|
| `vendor_stub.py:460` | `for rel, txt` → `_rel`（rel 在循环体未用）|

### 3. B023 / B904 定向忽略（已逐个核实）

- **B023**（闭包绑定循环变量）：`slang_backend._walk` 与
  `test_bridge_coverage` 里的闭包**只读**循环变量（append / 读字段），不存在
  晚绑定 bug —— 真晚绑定会**写**它。全局忽略会连带放过"写"的晚绑定，但 ruff
  无法区分读写，而本仓库现无写用例。
- **B904**（`raise ... from`）：`mcp_server` 的 `raise SystemExit(...)` 是给
  用户的**友好错误消息**，故意不保留原异常链（保留会暴露 Python 堆栈给 CLI
  用户），属设计意图。

## 验证

| 检查 | 结果 |
|---|---|
| `ruff check fpga_toolbox tests` | All checks passed! |
| **GitHub Actions**（run `47632450303`）| **`conclusion=success`**，lint=success + 8 job 全过 |

## 沉淀

1. **"加 lint 规则"的正确做法是：先跑一遍看报什么，逐个判断，再决定哪些修、
   哪些定向忽略。** 不是改一行 select 就完事。
2. **定向 ignore 要配理由注释写进配置。** 光写 `ignore = ["B023"]` 没人知道
   为什么忽略 —— 写清"已核实只读循环变量、无晚绑定"，后来者审计才有据。
3. **修 lint 违规优先修"真隐患"类（B905/B023 写绑定），风格类（B007）顺手修。
   不要为了"开了规则"就吞下几十条噪音** —— 那会让门禁失去可信度。

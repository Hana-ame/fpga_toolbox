# 目标对照报告 · P0–P3 路线图

> 生成于本轮工作结束时。**本报告的首要目的是如实说明「哪些做了、哪些没做」**，
> 而不是罗列成果。

## 一句话结论

**P0 三项全部完成；P1–P3 共 9 项基本未实现。** 期间额外完成了一轮 CI 从零到
全绿的修复（本仓库此前从未 push，CI 一次都没跑过）。

## 完成度总览

| 阶段 | 项 | 状态 |
|---|---|---|
| **P0-1** | `slang_mutation_targets` 接通 `suggest_mutations` | ✅ 完成 |
| **P0-2** | 拆分 `eda_campaign.py`（2,360 行 → `eda/` 子包） | ✅ 完成 |
| **P0-3** | 文档漂移 + 工具数门禁 | ✅ 完成 |
| P1-1 | `run_formal` → `diagnose_waveform` 反例闭环 | ❌ 未做 |
| P1-2 | 协议事务级摘要 + FST 透明回退 | ❌ 未做 |
| P1-3 | XDC/SDC 时序约束防静默护栏（`lint_constraints`） | ❌ 未做 |
| P1-4 | 扩展契约驱动 `emit_testbench`（纯 APB / AXI4-Full） | ⚠️ 部分（AXI4-Full 护栏思路已明确，未落地） |
| P2-1 | MCP 取消 / 进度帧 / Bearer 鉴权 / SSE | ❌ 未做 |
| P2-2 | Quartus / OpenLane QoR 解析 | ❌ 未做 |
| P2-3 | CDC 深化（多 bit 总线 / 复位同步器） | ✅ 多 bit 总线（E093）+ 异步复位跨域（E094/W116） |
| P3-1 | 真实开源 IP 压测集 | ✅ `scripts/stress_real_ip.py`（PicoRV32 + Ibex，28 项断言） |
| P3-2 | PyPI 发布 + `uvx` 开箱配置 | ❌ 未做 |

**额外完成**（不在路线图内，但是让 CI 能用的前提）：14 个 CI 问题修复 +
`changelog/143` 留档。

## P0 详情

### P0-1 · slang CST 接通

`core/slang_backend.slang_mutation_targets` 早已实现，但 `suggest_mutations`
**从未调用过它** —— 装不装 slang 对变异定位毫无影响，属于半成品能力。

修复后：`slang_candidates` 传入 `_suggest_from_source`，每个正则命中要经
`_slang_confirms` 校验（命中所在整行须含 CST 候选 token）。无 slang 时正确
回退纯正则，`data.targeting` 显式区分 `slang_cst` / `regex`。

**实测**：注释里 `// a == b` 不被变异，真实代码 `if (a == b)` 被选中。

### P0-2 · 拆分巨型单文件

`eda_campaign.py` 2,360 → **112 行门面**，实现拆入 `eda/` 六模块：

```
eda/parsers.py  1029  UVM/DC-PT/Vivado/Yosys/nextpnr 解析 + 门禁
eda/cdc.py       465  RTLIL 结构分析（跨时钟域/同步链/复位同步器）
eda/netlist.py   369  PrimeTime 网表清理 + 成对基线复现性
eda/formal.py    287  Yosys sat 形式验证 + 反例导出
eda/remote.py    155  远端 EDA SSH/SCP 脚本（csh 安全）
eda/yosys.py     119  Yosys 综合 lint
```

门面重导出**同一对象**（新增测试用 `is` 断言），既有 import 零改动。

**踩到的 3 个坑**：模块级常量未跟随（改为按行范围切）、跨模块引用缺失
（AST 系统检查才找全）、`verify_paired_baseline_reproducibility` 重复定义
（被覆盖率门禁抓到）。

### P0-3 · 文档漂移门禁

Layer 5 新增「N 个原子工具」对账。**它自己抓到了我漏改的两处**（README 第 9 行
「19 个」、USER_MANUAL 第 59 行「18 个」）。

## P1–P3 为什么没做

**直接原因**：本轮绝大部分时间花在了 CI 从零修通上（14 个问题，其中
`os.kill(pid,0)` 在 Windows 等于给自身发 Ctrl+C 这一条就误判了 5 轮）。

**更根本的原因**（我该反思的）：

1. **把本地慢速门禁当 CI 用**。每轮跑 `--full` 约 15 分钟，而 CI 并行 7 分钟
   且是权威判定。正确做法是本地只跑受影响测试（秒级）→ push → 从 CI 日志取
   真实失败点。
2. **平台问题靠 CI 试错而非查标准库**。`CTRL_C_EVENT == 0` 就写在 CPython
   源码里，读一遍 10 分钟能定位，我花了近 1 小时盲改，还加了两个基于错误结论
   的平台跳过。
3. **拆文件时没先做依赖分析**，导致常量丢失 / 重复定义反复返工。

## 若继续，建议的下一步顺序

按**投入产出比**，建议：

1. **P1-3 XDC/SDC lint**（`lint_constraints`）—— 纯静态文本分析，零外部依赖，
   与工具箱「反静默通过」定位最契合，最容易做出可验证价值；
2. **P1-1 反例闭环** —— `run_formal` 失败时导出反例 VCD 并解出首个违规拍，
   喂给 `diagnose_waveform`；本机 yosys 可用，可完整验证；
3. ~~**P2-3 CDC 深化**~~ —— 已完成（多 bit 总线 E093 + 异步复位跨域 E094/W116）；
4. **P2-1 MCP 能力** —— 需要先补 `cancellable.py`（Popen + 轮询），取消才能真正
   杀掉子进程；鉴权/SSE 相对独立。

**P3-2（PyPI/uvx）建议最后做** —— 它依赖前面功能稳定，且发布是不可逆动作。

## 当前仓库状态

- 版本 `0.17.0`，26 个工具
- 279 tests 全绿
- 六层不变量门禁全绿：286/286 函数（64 模块）、71 诊断码
- **CI 8 个 job 全绿**（含 windows-latest）
  https://github.com/Hana-ame/fpga_toolbox/actions/runs/46799017363
- changelog 145 个文件、编号唯一、INDEX/摘要同步

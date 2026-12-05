# 308 · README 32 工具表补全 emit_harness / trace_replay 等 5 个

## 来源：README 工具表与注册表不一致

README 的「32 个原子工具一览」表只列到编号 **27**，缺 5 个已在注册表里、且是
本次迭代新增或完善的工具。用户翻 README 找不到这几个核心能力，会误以为工具箱
只有 27 个工具、或不知道该用哪个做分段测试。

## 缺的 5 个工具

| 工具 | README 之前 | 现在 |
|---|---|---|
| `emit_harness` | 表里没有 | 28–32 行，标为分段测试夹具底座 |
| `trace_replay` | 表里没有 | 同上 |
| `compare_harness_transactions` | 表里没有 | 同上 |
| `diagnose_waveform` | 只在「协议能力」表出现 | 工具表也指向协议能力表 |
| `parse_openlane_qor` | 只在 `E106–E108` 段出现 | 工具表也指向该段 |

## 关键：每个条目标了与 `emit_testbench` 的区别

`emit_harness` 与 `emit_testbench` 最容易混。README 条目里明确写了区别：

> `emit_harness` 机械绑定**每一个** DUT 端口（零悬空，区别于 `emit_testbench`
> 只驱动单一协议、其余端口悬空），按每个接口的协议与角色（Master/Slave）挂
> BFM，支持 `phases` 多阶段编排（先配寄存器 → 再并发灌数据流）、多时钟各自
> 翻转

这条区分来自实测（295/302/303）：

- `emit_testbench`：单协议合规自检 TB，只驱动声明的 `protocol=`，其余接口悬空
  （`lint_off PINMISSING`），遇 Master DUT 直接拒绝
- `emit_harness`：机械绑定每个接口，`unmodeled=0` 零悬空，动态 role 支持
  Master/Slave

不标这条，用户会拿 `emit_testbench` 去测多接口并存的中段模块，碰一鼻子灰
（Master 被拒 / APB 端口悬空），排查半天才发现是选错工具。

## 验证

| 检查 | 结果 |
|---|---|
| 本地 `verify_invariants.py --fast` | 5/5 层通过（32 工具数量一致、0 broken links）|
| **GitHub Actions**（run `47537532137`）| **`conclusion=success`**，8/8 job 全过 |

README 在 Layer 5「Intent-Drift & Docs Sync」有工具数量一致性校验（
`verify_invariants.py` L327-334 校验 README/FEATURES/USER_MANUAL 里的
「N 个原子工具」字样与注册表一致）。本次只**加表行、没改数量字样**（仍是
32），所以一致性校验不受影响。

## 沉淀

1. **新增工具必须同步 README 工具表。** 注册表加了 `trace_replay` /
   `emit_harness`，但 README 表只到 27 —— 文档漂移会让新能力对用户不可见。
   Layer 5 只校验「数量字样」不校验「每个工具是否列全」，所以这种漂移门禁
   抓不到，要靠人工对照注册表。
2. **易混工具要标区分。** `emit_testbench` vs `emit_harness` 名字像、能力
   互补（单协议自检 vs 多端口夹具），不写清区别用户必然选错——实测证据
   （295/302/303）就是区分依据。
3. **README 改动也要过 CI。** Layer 5 的 docs 同步校验 + broken links 检查
   会对 README 生效，改完跑一遍 `verify_invariants --fast` 再推，避免
   「改文档改坏门禁」。

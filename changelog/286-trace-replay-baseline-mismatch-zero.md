# 286 · 审计 P2 基线比对 mismatch=0 落地（round 91-95）

## 来源：审计 P2「打通切面录制回放闭环」

审计原文：回放后应能区分"真变异"与"采样错位噪声"。239-285 共 47 轮在
采样/比对语义上打转，每轮结论都在修正上一轮，基线比对始终 mismatch=5~13。

## 本轮落地三项改动

`fpga_toolbox/trace_replay.py`：

1. **`SignalTrace.value_before(t)`**：取严格早于 `t` 的值（最近一次 `< t`
   的变化），用于采样 DUT 在 posedge 实际采到的输入建立值。
2. **`sample_at_edges(..., before=False)`**：输入用 `value_before`、输出用
   `value_at`——镜像录制端 before/after 语义。
3. **`compare_replay_observed` 跳过 X/Z + 容忍一拍偏移**：按
   `offset ∈ {0, +1}` 试对齐取 mismatch 最小者；复位释放前的 `x/z` 未定义
   值不参与比对（`_is_undef` 只跳纯 x/z，不掩盖 `x1x0` 等真实数据分歧）。

## 决定性证据（round 95 诊断）

dump VCD 原始变化时刻发现 fixture 不自洽：

- 时钟沿(posedge): `[5000, 15000, 25000, 35000, ...]`
- **din 在 t=35000 从 `11`(3) 变 `101`(5)**，恰与 edge3(t=35000) 同刻
- dout: `(35000, '110')` 即 edge3 处 dout=6

DUT `r += din*STEP`：edge3 DUT 采到**沿前旧值 din=3**，故 `dout=6`(=3+3)。
但录制 `din[3]` 用 `value_at(35000)` 取到了**沿上新值 5**——录制 din 序列
因此与 dout 不自洽。**这是录制机制固有局限**：VCD 不记录 delta-cycle 顺序，
无法从波形判断同刻变化先于还是后于 posedge。

## 关键突破：自洽 fixture 基线 mismatch=0 ✅

构造 DUT 自己产出的自洽 golden fixture（`/tmp/gold/gold.vcd`，输入在 negedge
建立，posedge 前稳定）：

| 场景 | checked | skipped_x | ok | mismatch |
|---|---|---|---|---|
| 基线（无变异） | 15 | 1 | **True** | **0** ✅ |
| 变异（回放 STEP*3） | — | — | False | 4 |

**判别力保留**：真变异改变数据序列（STEP=3 让 dout 累加更快），一拍对齐后
仍出现大量 mismatch；而采样噪声只造成均匀一拍错位，对齐后归零。

## 全量测试

520 passed, 18 warnings in 623s —— 无回归。

## 沉淀

1. **fixture 自洽是回放复现的前提。** `/tmp/mut/t.vcd` 是手工构造的，din
   转换时刻与 DUT 行为矛盾（任何单一采样语义都无法复现）。改用 DUT 自己
   产出的自洽 golden 后，三项改动立即生效。
2. **盲调采样偏移是徒劳的。** 92-93 轮两次实验（negedge 驱动、采样 `#2`）
   均无改善，因为问题在录制端 fixture 不自洽，不在驱动/采样时序。
3. **先 dump 原始变化时刻再改代码。** 决定性证据是 `din` 在 t=35000 与
   posedge 同刻变化——这只有 dump VCD 才能看到，靠猜测采样语义永远定位不到。
4. **诚实回退避免了脏提交。** 92-94 轮三次回退未验证改动，最终在拿到证据
   后才一次性落地，避免了把错误归因提交进去。

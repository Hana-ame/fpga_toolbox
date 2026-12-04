# 237 · 反压注入时 driver 头部注释是误导的（审计 P2）

## 来源：审计 P2「注入随机反压」实测验证

236 修完漏驱复位后，这轮实测审计 P2 的另一半：「在独立沙箱里重放并**注入
随机反压/变异**」。

实测确认反压注入**真的生效**：

| 场景 | edge 4 的 `vout` |
|---|---|
| 无反压 | `1` |
| `backpressure_probability=1.0`（强制每拍反压） | **`0`** |

反压把 `vin` 压成 0，DUT 内部状态机走到与录制时不同的路径 —— 这正是反压
注入的目的（验证 DUT 在反压下不死锁、协议不变）。

## 缺陷：头部注释是误导的

生成的 driver 头部无条件写着：

```systemverilog
// This driver REPLAYS captured stimulus. It contains NO reference
// model: compare `observed_*` against the captured output values
// to detect a behavioral change.
```

**有反压时这句话是错的。** 反压会改变被压信号（`vin`）的时序 → DUT 内部
状态机走到与录制时不同的路径 → **观测值不再等于录制值**（实测 `vout`
edge 4 从 `1` 变 `0`）。

使用者照这句注释去逐值比对，会把"不一致"当成 DUT 有 bug —— **假差异**，
排查方向全错。这与 218/220/221/222/236 的"别让不确定伪装成确定"同族，
但形态是**一句看起来无害的通用注释**。

## 修法

有反压时在头部插入显式警告：

```systemverilog
// *** BACKPRESSURE ACTIVE on `vin` (prob=1.00) ***
// The injected backpressure CHANGES the timing of that signal versus
// the recorded waveform, so the DUT may take a different path. Do NOT
// expect `observed_*` to equal the captured values - compare only the
// FINAL state / protocol invariants, or disable backpressure for
// value-exact replay.
```

无反压时不插入（不制造噪音）。`_bp_note` 标志在头部与下方反压块共用
同一个判定（`backpressure["signal"] in ins`），两处不会不一致。

## 验证

| 场景 | 头部警告 |
|---|---|
| 有反压 | **出现**（点名 `vin`、概率、并说明不要逐值比对） |
| 无反压 | **不出现** |

17 项 trace_replay 测试通过，5 层不变量全过。

## 沉淀

1. **通用注释在有特殊模式时可能变成误导。** "compare observed against
   captured" 在无反压时是对的，有反压时是错的。**生成代码里的每一句说明
   都要在它的所有配置下成立**，否则就是潜在误导。
2. **反压注入的观测语义必须写清。** 反压本就要改变时序，若不说明"观测值
   不等于录制值"，使用者会把预期内的差异当成 bug。这与 218（X 不是值）
   同族，但发生在**注释层**而非数值层。
3. **两处共用的判定要提取成标志。** `_bp_note` 让头部警告与下方反压块
   用同一份判定，避免两处各自判断导致不一致。

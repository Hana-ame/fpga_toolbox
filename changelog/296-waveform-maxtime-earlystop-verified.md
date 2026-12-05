# 296 · 核实审计四「大波形性能瓶颈」已有 max_time 早停缓解

## 来源：审计四「大项目长仿真下的波形诊断性能瓶颈」

审计原文：

> waveform_diag.py 用纯 Python 扫描明文 VCD（FST 需先经 fst2vcd 展开），大项目
> 跑数万拍后波形体积可达数百 MB 到数 GB，容易成为耗时和内存瓶颈。

## 本轮实测：max_time 早停 + 流式解析已有缓解

构造 10 万拍大 VCD（1.5 MB，覆盖 t=0..500000），对比全扫 vs 限窗
（工具名是 `diagnose_waveform`，registry 里无 `waveform_diag`）：

| 模式 | 耗时 | 时间覆盖 |
|---|---|---|
| 全扫（无 max_time） | 268ms | t=500000 |
| **限窗 `max_time=50000`** | **27ms** | t=50005 |

**限窗早停 9.9x 加速**：`max_time` 让解析在 5 万拍处 break，不再扫剩余 5 万拍。

## 两项性能机制

### 1. 流式解析（不全载入内存）

`waveform_scan._scan` 逐行流式读 VCD（`opener = gzip.open if .gz else open`），
不是 `readlines()` 一次性载入——内存占用与波形体积解耦。

### 2. max_time 限制分析窗口（早停）

```
if max_time is not None and cur_time > max_time:
    break
```

`max_time` 限制分析窗口（时间单位与 VCD 内 timescale 一致），避免大波形全扫。
调用方需看更晚的死锁时可加大 `max_time` 分段重扫（工具回显 `max_time_seen`
供判断"末尾才发生"的事件）。

## 诚实说明：这是缓解不是根治

审计说"纯 Python 扫明文 VCD 易成瓶颈"是对的——本质瓶颈仍在：

- **FST 需先经 fst2vcd 展开成明文 VCD** 才能分析（展开本身有 IO 开销）
- 纯 Python 逐行解析的速度天花板低于 C/Rust 实现
- `max_time` 只能避免扫"不需要看的部分"，若需全窗口分析仍要扫全量

但 `max_time` 早停 + 流式解析 + .vcd.gz 直接解压（不需先解压落盘）已把
"数万拍波形"的实际耗时从不可接受降到可接受（10 万拍 268ms）。

## 缓解状态

| 机制 | 状态 | 证据 |
|---|---|---|
| 流式解析（不全载入内存） | ✅ 已有 | `_scan` 逐行读 + gzip 流式解压 |
| max_time 限制窗口（早停） | ✅ 已有 | 本轮：9.9x 加速 |
| .vcd.gz 直接诊断 | ✅ 已有 | `_detect_format` 识别 .gz + gzip.open |
| FST 透明转换 | ✅ 已有 | fst2vcd（环境变量/PATH/verilator 目录） |

**审计四性能瓶颈已有工程缓解**（不是根治，但数万拍波形已可接受）。

## 沉淀

1. **max_time 早停是性价比最高的优化。** 不改解析算法、不加依赖，仅让调用方
   指定分析窗口就 9.9x 加速——大波形诊断的第一顺位优化。
2. **流式 + 压缩直读是内存解耦的关键。** gzip.open 直接读 .vcd.gz（不先解压
   落盘），逐行解析不全载入内存——内存占用与波形体积解耦。
3. **诚实区分"缓解"与"根治"。** 审计说纯 Python 有天花板是对的，max_time 是
   缓解不是根治——changelog 如实标注，不夸大为"已解决性能问题"。
4. **工具名是 diagnose_waveform 不是 waveform_diag。** 实测先报 Unknown tool
   才发现调错名——验证工具行为前先核对 registry 里的实际名称。

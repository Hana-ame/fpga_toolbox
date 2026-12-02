# Vivado QoR 报告变体（探测 `parse_vivado_qor` 的多时钟/多 corner 盲区）

`parse_vivado_qor` 是三家 QoR 解析器里唯一没做过真实格式探测的（Quartus 与
OpenLane 在 changelog/162 已经探测过）。这批变体补上这一块。

## 为什么必须探测

Vivado 的 `report_timing_summary` 在**多时钟域**设计里是「每个时钟一行」的
表格，而单元测试里的 fixture 通常只有一个时钟。用一个时钟的 fixture 开发出来
的解析器，遇到真实多时钟报告会**只看第一行**。

实测后果：

```
| Clock Domain | WNS(ns) | TNS(ns) | ... |
| sys_clk      |  0.123  |  0.000  |     |
| pcie_clk     | -0.456  | -12.345 |     |

旧实现 -> wns=0.123, timing_clean=True, ok=True
        而 pcie_clk 有 -0.456 WNS 和 7 个违例端点
```

**时序违例被报告成通过。** 这是本项目最核心要防的假通过形态。

## 变体清单

| 文件 | 内容 | 期望 |
|---|---|---|
| `v01_util_std.txt` | 标准 `report_utilization`（LUT/Reg/BRAM/DSP 四段表格） | 解析出 6+ 资源，取 Used 列 |
| `v02_timing_std_multi_clock.txt` | **多时钟域** Timing Summary（sys_clk +0.123 / pcie_clk −0.456, 7 违例端点） | `wns=-0.456`、`tns=-12.345`、`fep=7`、`timing_clean=False` |
| `v03_timing_old_format.txt` | Vivado 2019.x 旧格式（无 Clock Domain 列） | 单域，`wns=0.123`、`clean=True` |
| `v04_timing_multi_corner.txt` | Slow/Fast 双 corner 两段报告 | 取最差：`wns=-0.789`、`tns=-45.678`、`fep=23` |
| `v05_timing_clean.txt` | 全 clean + "All user specified timing constraints are met." | `clean=True`、`ok=True` |
| `v06_timing_contradict.txt` | WNS 为正但 TNS 为负、3 个违例端点（Vivado 可能这么输出） | `clean=False`（WNS 为正不等于干净） |
| `v07_multi_clock_with_summary.txt` | 多时钟 + Clock Summary 段（两个不同周期 10ns / 8ns） | `wns=-0.456`、**`fmax=None`**（见下） |
| `v08_single_clock_summary.txt` | 单时钟 + Clock Summary（10ns） | `period=10.0`、`fmax=0.1`、`min_fmax_ghz` 门禁生效 |

## 三个在探测中发现的真实缺陷

### ① 多时钟域只解析第一行（假通过）

`_parse_timing_table` 遇到第一个含 `wns(` 的表头就 `break`，只处理第一个数据行。
多时钟报告里 `sys_clk` 排前面，于是漏掉了违例的 `pcie_clk`。

修法：收集**所有**数据行，WNS/TNS 取**最小**（越负越差），
failing_endpoints 取**最大**。保守方向与 changelog/162 给 OpenLane 多 corner
定的口径一致（`_ol_lookup` 也是取最差）。

### ② 多时钟下 `fmax` 是两个时钟串味算出来的

`fmax = 1 / (period + |WNS|)` 这个公式**只在单时钟成立**。多时钟时：

```
period = 10.0   (sys_clk 的周期)
WNS    = -0.456 (pcie_clk 的最差 slack)
fmax   = 1/(10+0.456) = 0.0956 GHz
```

而两个时钟的真实可达频率分别是 0.1000 / 0.1182 GHz —— **这个数字跟谁都不对**。

危险之处：调用方可能拿它去过 `min_fmax_ghz` 门禁。

修法：`_count_summary_clocks()` 数 Clock Summary 里的时钟数，>1 时 **`fmax=None`**。
宁可让调用方显式处理"多时钟无法推导单一 fmax"，也不给一个错的数。

### ③ 顺带验证：`failing_endpoints` 必须在 WNS/TNS 之后找

这个坑在旧代码的注释里已经记着（WNS 是整数 `0`/`1` 时会被当成 fep 取走，
导致「真实 5 个违例端点报成 0」-> `timing_clean` 假通过）。重写时保留了这条
判据，并在 `v06` 上验证（WNS=0.1 为正，fep 仍正确取到 3）。

## 刻意保留的行为

- `v03` 旧格式单域：不带 Clock Domain 列也能解析（向下兼容 Vivado 2019.x）
- `v05` 全 clean：有 "All user specified timing constraints are met." 字样，
  但不依赖它——判据是 WNS/TNS/fep 全非负/为零
- 没有 Clock Summary 段时 `period=None` -> `fmax=None`：诚实，不编造

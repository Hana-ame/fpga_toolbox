# P2-2：新增 `parse_quartus_qor` + `parse_openlane_qor`（第 28、29 个工具）

## 缺口

已有的 QoR 解析覆盖两条链：

* `parse_vivado_qor` —— Xilinx 商用链
* `parse_yosys_stat` —— 开源综合（Yosys + nextpnr）

缺失的是另外两个**真实在用的流程**：

* **Intel Quartus**（Altera/Cyclone/Stratix）—— 大量 FPGA 项目用它，
  `Fitter Summary` 给 ALM/寄存器/RAM 块/M9K/DSP 与慢速角 Fmax，格式与 Vivado
  完全不同
* **OpenLane / OpenROAD** —— 开源 ASIC 流片的实际标准出口，`metrics.json`
  是结构化 JSON

## 核心不是「解析数字」，是「识别失败的构建」

这是本条目最值得记的一点。两个工具的共同特征是：

> **构建失败时，报告依然完整。**

* Quartus 在 fit 失败后照样写出字段齐全的 fit_summary，资源数字都有值
* OpenLane 在 DRC 未清、LVS 不匹配、流程中途报错时照样写出 metrics.json

所以如果解析器只回答「文件能读、数字能取」，它会把失败的构建静默判成成功 ——
和本项目一直在拦的 XDC 拼错端口、断言证伪但退出码 0、覆盖率解析不出当通过，
是同一类问题。

新增的门禁：

| 码 | 含义 |
|---|---|
| `E106` | Quartus Fitter 报错/失败（`Error (N)`、`Fitter failed`） |
| `E107` | OpenLane 流程失败：`flow_errors > 0` 或 `lvs_errors > 0` |
| `E108` | OpenLane DRC 不干净，或 `--require-drc-clean` 下**找不到 DRC 字段** |
| `E060`/`E061` | 与 Vivado 侧共用（Fmax/WNS 低于门限、时序不干净） |

其中 `E108` 的「缺失证据 ≠ 通过」是本仓库一以贯之的口径：`require_drc_clean=True`
但 metrics 里根本没有 DRC 字段时判失败，而不是因为「没找到问题」就放行。

### 两个刻意的设计取舍

**1. 单位不提速记**：Quartus 侧参数叫 `min_fmax_mhz`，Vivado 侧叫 `min_fmax_ghz`。
不同名是故意的 —— Vivado 解析器历史上踩过 `1000/period` 当成 GHz 的 bug
（10 ns 时钟报成 100 GHz，差 1000 倍），任何「自动换算」都在鼓励调用方忽略单位。
测试里专门锁了「把 GHz 门限误写成 MHz 时不该碰巧通过」。

**2. Fmax 取最慢角**：Quartus 报告里同时有 `Slow 1100mV 100C` 和
`Fast 1100mV 0C` 两个 Fmax。取两者的**较小值**（保守估计）—— 若取第一个出现的
或取最大值，一个只在快角通过的时序会被误判为收敛。

## 字段命名漂移的处理

OpenLane 的 metrics 键在不同版本里不一致（`design__instance__count` vs
`instance_count`），甚至嵌套在 `metrics` / `run` / `stages` 下。实现里维护一张
别名表按语义归一，并同时支持：

* `metrics.json`（JSON 对象，含一层嵌套扫描）
* `summary.rpt`（`key = value` 行）

解析不出任何已知字段时给 `W060` + `parsed=False`，而不是静默返回空 metrics ——
「解析 0 项」不能读成「全部检查通过」。

## 顺带修掉一处真实的文档漂移

`fpga_toolbox/eda/cdc.py` 的模块 docstring 写着：

> 含 RTLIL 解析、同步链深度、**多 bit 总线判定、复位同步器识别**。

实际后两项**根本没实现**（全文只有 `_parse_rtlil_dff_domains` /
`_parse_rtlil_derived_clocks` / `_parse_rtlil_comb_drivers` /
`_resolve_cross_domain_source`，没有任何多 bit 或复位同步器逻辑）。

这属于我本轮审计时发现的真漂移，已改为明确列出「未实现」并说明后果：

> 多 bit 总线 CDC 判定 —— 逐 bit 同步的宽总线在结构上与安全的两级同步器
> **完全一样**，但语义上并不安全（各位在不同拍到达）。当前实现不做这件事，
> 因此本工具**不会**告警这类问题。

不写清楚这句，用户会把 `crossing_count` 正常读成「CDC 全部安全」。

## 验证

- 3 个新测试注册进 `test_eda_tools.main()`：
  * Quartus：资源解析 + 失败面（E106）+ 缺失判定声明时 require 判失败 +
    Fmax MHz 门禁 + 单位陷阱 + 全空 fail-closed
  * OpenLane：DRC/LVS/flow 三路失败 + 缺失 DRC 证据不算通过 + 两种输入格式 +
    min_wns_ns 门禁 + WNS 缺失时失败
  * **零外部依赖断言**：直接断言模块源码不含 `import subprocess` /
    `shutil.which` / `os.system` —— cex.py 上一轮就是在 zero-EDA job 打红
    Layer 4，这次把它变成测试而不是靠自觉
- **反伪通过验证**（注入 2 个 bug）：
  1. `fit_failed = False` -> `CORRECTLY-FAILED: a failed fit must never pass`
  2. DRC 缺失时 `pass` -> `CORRECTLY-FAILED: missing DRC evidence must not count as a pass`
- Layer 4 本地预检：`100.0% (313/313 functions across 67 modules)` —— 这次
  在 push 前先跑一次，不再等 CI 抓
- 工具 27 -> 29，诊断码 83 -> 86，版本 0.18.0 -> 0.19.0

## 仍未实现

* **P2-3 多 bit 总线 CDC / 复位同步器**（就是上面修正的那处 docstring）
* P1-2 协议事务级摘要 + FST 透明回退（经核实确属未做，早前报告误标为已完成）

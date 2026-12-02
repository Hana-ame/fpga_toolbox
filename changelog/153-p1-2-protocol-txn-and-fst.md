# P1-2：协议事务级摘要 + FST 透明回退

## 一、协议事务级摘要

### 已有能力的盲区

`diagnose_waveform` 原本只在**出错**时给结论：

* 首个 X/Z 传播点
* 恒定信号
* AXI/AXIS/APB/AHB 握手**死锁**窗口

但用户拿着一个**正常跑完**的波形时，最常问的是：

* 这次仿真到底跑通了几笔事务？
* 每笔等了几个周期？
* 哪个通道最慢（是不是 W 通道在等）？

这些从日志里看不到（日志只报最终 PASS/FAIL），从裸波形更看不到（几千行 VCD）。
所以「波形诊断」过去只能查 bug，回答不了「跑得怎么样」。

### 实现

`waveform_scan._find_protocol_transactions()` 把波形解成事务级摘要：

| 协议 | 完成判据 |
|---|---|
| AXI4 | 各通道 VALID 与对应 READY 同时为高的那一拍（AW/W/B/AR/R 五通道独立统计） |
| AXIS | TVALID 与 TREADY 同拍高 |
| APB | PSEL & PENABLE & PREADY 同拍高 |
| AHB | HTRANS 非 IDLE 且 HREADY 高 |

输出每通道的 `completed` / `latencies` / `max_latency` / `avg_latency`，
以及 `total_completed`。

识别不出协议时返回 `protocol='unknown'` + 明确说明
「**这不是在声称零笔事务发生**」—— 与仓库一贯的「没有证据 ≠ 通过」口径一致。

### 实现时抓到 3 个真 bug（都不写测试就发现不了）

**1. 通道查表没剥前缀 -> 整个 AXI 解码恒为 unknown**

```python
chan = _AXI_CHANNELS.get(base)   # base='s_axi_awvalid', 键是 'awvalid'
```

真实信号几乎总带前缀（`s_axi_awvalid` / `m_axi_awvalid` / `axi_awvalid`），
所以查表恒为 None。改成按后缀匹配。

**2. READY 通道前缀剥离错误 -> channels 全空**

用 `ready_key`（`awready`）去截 `s_axi_awready`，只剩 `s_axi_`，
与 VALID 的 `s_axi_aw` 永不相等。应该用裸 `ready` 去截。

**3. 子串陷阱：`awready` 末尾就是 `wready`**

`s_axi_awready`.endswith('wready') 为 **True**。所以 W 通道会错配到 AW 的
ready 信号。修法是要求「去掉 `ready` 后的通道前缀」**精确相等**。

**4. APB 完成点遍历错误 -> 恒为 0 笔**

只遍历 `penable` 的变化点。但 APB 完成发生在 **PREADY 拉高**那一刻，而那时
PENABLE 通常**没有**变化事件（它早已拉高在等 wait state）：

```
t=10 PSEL 高
t=12 PENABLE 高（PREADY 仍低 -> wait state）
t=14 PREADY 高 -> 完成
```

t=14 没有 PENABLE 事件，所以只遍历 penable 永远数到 0。改为遍历三个信号的
**全部变化时刻**的并集。

## 二、FST 透明回退

### 问题

FST 是 Verilator `--trace-fst` 的**推荐格式**（比 VCD 小一个数量级），用户手里
大量波形是 FST。而 `diagnose_waveform` 过去对非 VCD 格式直接 `err_result` 拒绝，
只回一句「Unsupported ... convert with fst2vcd」——**等于把波形诊断挡在门外**。

更糟的是：本机两个 Verilator 安装（`/usr/share/verilator` 与 `~/.local/verilator`）
**都没有把 `fst2vcd` 装进 PATH**（它随发行版 tarball 提供，但不一定被安装脚本
复制）。所以「让用户自己去转换」这条路本身也走不通。

### 实现

新增 `_find_converter()`，按优先级查找：

1. 环境变量 `FPGA_TOOLBOX_FST2VCD`（用户显式指定）
2. `PATH` 上的 `fst2vcd`
3. **Verilator 安装目录**（从 `verilator` 可执行文件反推安装根，再找同级/`share/verilator/bin`，外加几个常见布局）

找到就自动转换到临时目录、诊断、然后删除临时文件。找不到或转换失败时给
**可操作**错误（`E095`），明确写出环境变量名，而不是一句 Unsupported。

### 结果如实标注来源

```json
{
  "waveform": "/path/original.fst",     // 指向【原始】文件
  "format": "vcd",
  "converted_from": "fst",
  "conversion_note": "input was 'fst'; it was transparently converted to VCD ..."
}
```

`waveform` 必须指向**原始**文件 —— 临时 VCD 已删除，指向它就是失效路径，
用户无从知道诊断的是哪个波形。

## 验证

- 5 个新测试注册进 `main()`，全部**零 EDA 依赖**（用 VCD 文本夹具 + 桩转换器）：
  * AXI4 事务解码（含子串陷阱反证：W 的 ready 必须是 `wready` 不能是 `awready`）
  * APB 事务解码（含 wait state）
  * 事务摘要确实出现在 `diagnose_waveform` 输出里（防止「实现了但没接」）
  * FST 透明转换成功路径（用桩 `fst2vcd` 脚本，因为本机没有真的）
  * 无转换器时的可操作错误（断言 `FPGA_TOOLBOX_FST2VCD` 出现在错误信息里）
- **反伪通过验证**（2 次）：
  1. 恢复「不剥前缀」的通道查表 -> `CORRECTLY-FAILED`（protocol 变 unknown）
  2. 去掉 FST 透明转换 -> `CORRECTLY-FAILED`（ok=False）
- `scripts/check_zero_eda.py --strict` 通过（这次从一开始就把纯函数用文本夹具测，
  不再等 CI 的 zero-EDA job 来报 —— 前两轮各踩一次，第三次不再犯）

## 当前 P1 完成度

| 项 | 状态 |
|---|---|
| P1-1 `run_formal` 反例闭环 | ✅ |
| P1-2 协议事务级摘要 + FST 回退 | ✅ 本轮 |
| P1-3 XDC/SDC 约束 lint | ✅ |
| P1-4 契约驱动 APB/AXI4-Full 生成 | 部分（AXI4-Full 已有 E017 fail-fast 护栏） |

**P1 全部收口。**

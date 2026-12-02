# P2-3 收尾：`detect_cdc` 识别异步复位跨时钟域（E094 / W116）

## 前两个 CDC 检查都看不见它

已有的两个检查都只看 **D 数据通路**：

* `E092` —— 单级跨域采样（D 来自另一时钟域，同步链深度 1）
* `E093` —— 多 bit 总线逐 bit 同步（结构像两级同步器但语义不安全）

但**异步复位是独立于数据的第二条路径**。下面这个设计 D 通路完全正常，
`E092`/`E093` 都不会报：

```systemverilog
logic rst_from_a;
always_ff @(posedge clk_a) rst_from_a <= ~din;      // A 域的复位状态
always_ff @(posedge clk_b or negedge rst_from_a)    // B 域：异步复位
  if (!rst_from_a) q <= 1'b0; else q <= din;
```

危险在于：`rst_from_a` 的**撤销时刻相对 `clk_b` 是随机的**。后果有两个：

1. 复位撤销落在 `clk_b` 的建立/保持窗口内 -> 触发器进入亚稳态
2. 各触发器可能在不同拍退出复位（reset removal 不同步）-> 状态机进入
   非法中间态

这是真实流片事故的常见来源，而它是**静态可见**的。

## RTLIL 形态

```
# 危险：A 域寄存器直接当 B 域异步复位
cell $adff $procdff$5
  connect \ARST \rst_from_a     <- 复位来自别域
  connect \CLK \clk_b           <- 目标域
cell $dff $procdff$6
  connect \CLK \clk_a
  connect \Q \rst_from_a        <- 这个寄存器在 clk_a 域
```

## 实现时最大的坑：第一版判据把标准设计误报了

我最初的思路是「计算复位信号在目标域的同步链深度」，深度 < 2 就报缺陷。
结果**把标准复位同步器误报成缺陷**（实测 `rs_good.sv` 报了 2 条）：

```systemverilog
// 标准写法：异步置位、同步撤销
always_ff @(posedge clk_b or negedge rst_async_n)
  if (!rst_async_n) {rst_s2, rst_s1} <= 2'b00;
  else              {rst_s2, rst_s1} <= {rst_s1, 1'b1};
always_ff @(posedge clk_b)
  if (!rst_s2) q <= 0; else q <= d;
```

这里 `rst_async_n` **直接**作为异步复位端 —— 那正是**正确**做法！它只驱动
同步器的前两级；真正被使用的是同步后的 `rst_s2`。按「复位信号的域归属」判定
必然误报。

**修正后的判据**：不看复位信号自己打了几拍，而看**驱动它的是谁**：

| 复位信号来源 | 判定 | 理由 |
|---|---|---|
| **另一时钟域**的寄存器输出 | `E094` ERROR | 确定缺陷：撤销异步且非设计意图 |
| **裸输入端口** | `W116` WARNING | 标准电源/按键复位写法本身正常；若该端口实际由别域驱动才需要同步 |
| **本时钟域**的寄存器 | 不报 | 由构造保证已在本域同步 |

这个分档是刻意的：**静态分析无法知道一个输入端口属于哪个时钟域**。把裸端口
报成 ERROR 会产生大量误报（每个正常的异步复位设计都会中招），而误报会让
工具失去价值 —— 这正是上一轮 `check_zero_eda.py` 学到的教训。

### 第二版仍然有噪音，又降了一次

W116 上线后立刻暴露两个问题（都是既有测试抓到的）：

1. **一个完全正常的单时钟设计也收到 W116** —— 异步置位/同步撤销是标准的
   电源复位写法，单域里报它就是纯噪音。
2. **门控时钟设计被误判成多域** —— `gclk = clk & enable` 在 RTLIL 里是独立
   信号，被算进 `clock_domains` 后就成了"两个域"。

修正：
* 输入端口复位告警**只在多时钟域设计里发**（单域直接跳过）
* 「有几个时钟域」用 **primary clock 归并后**再数（门控/派生时钟归到主时钟）

实测对比：

```
单时钟 + 输入端口异步复位      -> 无诊断（正确，标准写法）
门控时钟 gclk = clk & enable  -> 无诊断（正确，同源单域）
A 域寄存器驱动 B 域异步复位    -> E094 ERROR, ok=False（正确，真缺陷）
```

这次降噪也让两个既有测试的断言从「允许 W116」恢复回「零诊断」——
**测试变严了，不是变松了**。

## 端到端验证

```python
>>> call_tool("detect_cdc", {"rtl_file": "rs_cross.sv"})
{"ok": false, ...}   # E094 ERROR，fail-closed
  rst_from_a risk=HIGH src=clk_a dest=clk_b n=1
```

输入端口复位只得到 `W116` WARNING，`ok=True` —— 不误判正常设计。

## 验证

- 2 个新测试，均注册进 `main()`：
  * `test_cdc_reset_crossing_helpers_without_yosys` —— **零 EDA 依赖**，用真实
    Yosys 输出片段测纯函数，含 5 个子用例（解析器 / 跨域 HIGH / 输入端口
    MEDIUM / 同域不报 / 空输入安全）
  * `test_detect_cdc_reset_crossing_end_to_end` —— 端到端 E094 fail-closed +
    输入端口复位不 fail 的反证
- **反伪通过验证**（2 次）：
  1. 把跨域复位降级成 `LOW/WARNING` -> `CORRECTLY-FAILED`
  2. 去掉同域判断（让本域复位也报）-> `CORRECTLY-FAILED`
- `scripts/check_zero_eda.py --strict` 通过

## 顺带被新门禁抓到的一件事

`check_zero_eda.py`（上一轮新增）在本地跑时发现 `test_eda_tools.py` 在
zero-EDA 下**整体崩溃**（`rc=1, full-skip=1`），原因是新诊断码 `E094`/`W116`
还没登记进文档，触发了 `test_doc_tool_count_gate_catches_drift` 里的
诊断码覆盖检查。

**这是新门禁的第一次实战价值**：没有它会表现为「zero-EDA job 的 Layer 4 又红
了」——而真实原因是文档漏登记，排查方向会被完全带偏。补完文档后恢复正常
（`45 tests, 15 skips, rc=0`）。

## 当前 cdc.py 能力边界

| 检查 | 状态 |
|---|---|
| 跨域采样 + 同步链深度（E092） | ✅ |
| 穿透组合逻辑回溯真正跨域源 | ✅ |
| 门控/派生时钟同源识别 | ✅ |
| 多 bit 总线逐 bit 同步（E093） | ✅ |
| 异步复位跨域（E094 / W116） | ✅ 本轮 |
| 复位同步器的**正确性**验证（如是否存在复位毛刺） | ❌ 未做 |

最后一项刻意没做：那需要验证复位路径上无组合逻辑插在同步器前后，属于更深层
的形式性质，用 Yosys sat 更合适（`run_formal` 已能覆盖这类断言）。

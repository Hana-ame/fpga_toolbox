# P2-3：`detect_cdc` 识别逐 bit 同步的多 bit 总线（E093）

## 这是 CDC 检查里最隐蔽的一类漏报

同一源向量的多个 bit 各自由独立触发器同步到目标时钟域：

```systemverilog
always_ff @(posedge clk_a) src <= data_a;      // 8 位源寄存器
always_ff @(posedge clk_b) begin
  s1_0 <= src[0];  s1_1 <= src[1];  ...        // 每 bit 各打一拍
  s2_0 <= s1_0;    s2_1 <= s1_1;    ...        // 再各打一拍
end
```

**结构上与安全的两级同步器完全一样。** 所以任何基于「同步链深度」的 CDC 检查
——包括本工具自己的 E092 逻辑——都会算出 `sync_chain_depth=2`、
`synchronized=True`、`unsynchronized_count=0`，然后报告
`ok=True, crossing_count=4`，看起来一切正常。

但它语义上不安全：各位在**同一个目标时钟沿**由各自触发器采样，源向量在传输
过程中变化时，接收端可能锁存一个**从未存在过**的中间值。典型例子是二进制
计数器从 `0xFF` 回绕到 `0x00` —— 逐位同步后可能采到 `0x7F`、`0x3F` 等任意
中间态，对下游状态机是致命输入。

## 静态判定依据

唯一可靠的静态区别就在 RTLIL 里：

| 形态 | RTLIL | 安全性 |
|---|---|---|
| 向量整体同步 | 单个 cell，`parameter WIDTH 8`，`connect D \src` | ✅ 安全 |
| 逐 bit 同步 | 多个 cell，`parameter WIDTH 1`，`connect D \src [0]` / `[1]` ... | ❌ 不安全 |

实测确认（Yosys 0.33）：

```
# 向量整体同步
cell $dff $procdff$5
  parameter \WIDTH 4
  connect \D \src

# 逐 bit 同步
cell $dff $procdff$3
  parameter \WIDTH 1
  connect \D \src [0]
```

## 实现

新增两个函数：

* `_parse_rtlil_ff_widths()` —— 提取每个 FF 的 Q 名、`WIDTH`、D 源、**位选**。
  关键是必须同时取位宽和 `[N]` 位选；仅靠 D/Q 名字无法区分两种形态。
* `_analyze_multibit_bus()` —— 按 `(源向量, 目标时钟)` 分组所有 `WIDTH==1`
  且 D 带位选的跨域采样；同一源向量有 **>=2 个不同 bit** 进入同一目标时钟域
  即判定为总线。

`>=2` 而不是 `>=1`：单个 bit 的跨域采样就是正常的单 bit 同步器，不是总线问题。

结果挂在 `data.multibit_bus_crossings`，并发出 **E093**。

### 为什么必须发诊断码而不是只写 data

这类漏报的危险恰恰在于**它不会出现在 `unsynchronized` 列表里**（结构上是
两级同步器，`synchronized=True`）。如果只把结果写进 `data`，调用方看到
`ok=True` 就走了 —— 等于把最隐蔽的一类缺陷静默放过。这与本项目一直拦的
「XDC 拼错端口但工具只 warning」「断言证伪但 Yosys 退出码 0」是同一类问题。

E093 与既有 E092 保持一致的严重级别（WARNING + `ok=True`），因为 CDC 结论
终究是启发式的：可能该路径本身无害（例如源向量只在复位时变化）。

## 验证

- 1 个新测试注册进 `main()`，含 **4 个反证**：
  1. 逐 bit 同步 -> 必须检出（`multibit_bus_count==1`、4 bit、`safe=False`、有 E093）
  2. 向量整体同步（`WIDTH 4`）-> 必须**不**报（这是正确设计）
  3. 单 bit 跨域 -> 必须**不**报（不是总线问题）
  4. 同一源向量的不同 bit 同步到**不同**目标时钟 -> 必须**不**报（不是一条总线）
- 测试里显式断言 `unsynchronized_count == 0` 并说明原因：**这正是 E093 必须
  独立存在**的理由，而不是靠 E092 兜底
- **反伪通过验证**（2 次注入）：
  1. `if len(uniq) < 2` -> `< 99`（永不识别）->
     `CORRECTLY-FAILED: bit-by-bit bus sync must be detected; got 0`
  2. 分组 key 去掉 `dest_clk` -> `CORRECTLY-FAILED: bits going to DIFFERENT
     destination clocks are not one bus`
- 真实设计交叉验证：`bus_bad`（向量同步）、`perbit`（向量两级）、
  `indivbit`（逐 bit）、`bus_good_scalar`（标量）四种形态，只有 `indivbit`
  被检出

## 修正的文档漂移

这项功能在上一轮（`changelog/148`）被我明确记为「未实现」，因为当时发现
`cdc.py` 的 docstring 声称有「多 bit 总线判定」而实际没有。**本轮把它真正
实现了**，docstring 也从「未实现清单」改为实现说明 + RTLIL 判定依据。

`复位同步器识别` 仍然未实现，docstring 里保留在未实现项中。

## 已知边界

- 只识别**同源向量**的逐 bit 同步。若 RTL 把向量拆成多个命名不同的中间信号
  再同步，静态分析无法回溯到同一源，会漏报。
- 不区分「逐 bit 同步但源是格雷码」——那种情况实际是安全的，但静态分析无法
  判断编码性质，仍会告警。这是刻意的保守取舍：漏报比误报危险。

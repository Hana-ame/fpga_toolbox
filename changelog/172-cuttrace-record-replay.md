# 172 — 切面录制回放（Trace Replay）

## 背景：评审的 P2 最后一块

分段测试最实用的夹具能力，此前完全缺失：

> 从顶层全系统仿真（或参考模型）里，按模块实例路径截取某子模块边界的
> 输入/输出序列，然后在独立沙箱里**重放**这些输入，比对输出是否一致。

价值：

* 不需要为每段单独写激励（真实全系统仿真就是激励来源）
* 段级回归能捕获"改动子模块破坏了顶层行为"
* 变异测试可以在段级跑（比顶层快一个数量级）

此前只有 `diagnose_waveform`（找 X / 死锁 / 事务摘要），没有录制与回放。

## 三个环节

### 1. 捕获

从 VCD 按 `scope`（实例路径前缀）截取信号完整时序：

```python
cap, err = parse_vcd_traces("tb.vcd", scope="tb.u_dut")
edges = find_clock_edges(cap, "pclk")     # [5, 15, 25, 35, ...]
```

### 2. 导出

事务级 JSON（`schema: ftb.trace.v1`）：

```json
{
  "schema": "ftb.trace.v1",
  "scope": "tb.u_dut",
  "clock_edges": [5, 15, 25, ...],
  "signals": {
    "psel":    {"dir": "input",  "width": 1,  "values": ["0","0","1",...]},
    "prdata":  {"dir": "output", "width": 32, "values": ["0","0","10100101...",...]}
  }
}
```

`values[i]` 是第 i 个 posedge 的采样值。实测 APB 写 `0xA5A50001` 后，
`prdata` 的二进制串正是 `10100101101001010000000000000001` —— **值是对的**。

为什么用 JSON 而不只给 VCD：可读、可 diff（回归时看出"第 7 个周期的输入变了"）、
体积小（只记变化点）、便于**变异**（改一条输入记录就能构造 mutant）。

### 3. 回放

生成 SV 驱动：按边沿序号查表驱动输入，并把输出采样进 `observed_*` 数组。

**按边沿序号推进，不用绝对时间** —— 换仿真器 / 换 timescale 都不会错位。

实测端到端：

```
$ iverilog -g2012 -o replay.vvp replay_driver.sv apb_slave.sv   # 无错误
$ vvp replay.vvp
TRACE_REPLAY_DONE edges=10
```

## 五个在实现中撞到的真实缺陷

**这些都只有真的去编译生成的驱动才会暴露** —— 只断言字符串内容会全部漏过
（前 4 条生成物"看起来完全合理"，第 5 条要连到真实模块才崩）。

### ① 时钟被重复声明

VCD 把 `pclk` 也当信号捕获，于是它同时出现在 `clock` 与 `inputs` 里：

```verilog
logic pclk = 1'b0;      // 时钟声明
logic pclk;             // 又从 inputs 声明一次  <- 重复
...
apb_slave u_dut (.pclk(pclk), ..., .pclk(pclk));   // 端口连接也重复
```

修法：渲染时把时钟从输入列表剔除，并在输出里单独列 `clock_signals`
（让调用方知道它被怎么处理了）。

### ② 塞了 DUT 不存在的假端口

第一版为了"占位"生成了 `._unused(1'b0)` —— DUT 根本没这个端口，直接编译失败。

修法：端口连接**只包含记录里真实存在的信号**。

### ③ 声明顺序错

`prdata_cur` 在 `u_dut` 例化**之后**才声明 —— Verilog 要求先声明后使用。

### ④ 换行拼错

用 `+ "\n" +` 产生 `always #5 \n pclk = ...` 这种断行，语法错误。

### ⑤ DUT 模块名回退成 `"dut"`

调用方没给 `module_name` 时，第一版 `dut_module=module_name or ""` 得到空串，
渲染出 `dut u_dut (...)`：

```
replay_driver.sv:28: error: Unknown module type: dut
```

修法：新增 `infer_ports_and_module()`，从 RTL 解析出**真实模块名**一并返回。

## 方向判定的安全约束

不知道输入/输出方向时**拒绝**，而不是猜：

```python
return err_result(
    "trace_replay",
    "Cannot determine input/output directions: pass EITHER `inputs=[...]`/"
    "`outputs=[...]`, OR `rtl_file` (so ports can be parsed). Replaying "
    "without knowing directions could drive the DUT's OUTPUTS "
    "(multiple-driver conflict) — refusing rather than guessing.")
```

猜错方向会把激励注入 DUT 的**输出**，造成多驱动冲突。两条可靠来源：
显式 `inputs`/`outputs`，或 `rtl_file` 的端口表。

## 新增诊断码 W117

* 同一端口名在捕获范围内**多命中**（取了最短路径，其余候选被丢弃要可见）
* 没有任何 **INPUT** 信号匹配（激励为空，输出单独无法重现场景）

**这个码是被 `check_diag_coverage.py` 抓出来的** —— 我写完只加了产生逻辑、
没写触发测试，门禁立刻报 `W117` 未被任何测试提及。那正是「诊断码可能永远
不生效」的形态（changelog/156 F-03 的 W112 死代码就是这么来的）。补测试后
92/92 覆盖。

## 工具数 29 → 30

新增 `trace_replay` 工具入口。**Layer 5 门禁精确抓出 6 处文档漂移**：

```
README.md:5 claims 29 atomic tools, TOOL_REGISTRY has 30
README.md:41, :155, :211, :270
docs/FEATURES.md:3, :38
docs/USER_MANUAL.md:59, :95
```

逐一修好，并在 USER_MANUAL 的工具表加第 30 行。这个"文档漂移"检查一直在
起作用 —— 加工具忘了更新文档会立刻红。

## 反假绿（3 项注入，全部确认会红）

```
1. 时钟不从输入里剔除（重复声明）
   -> "生成的回放驱动编译失败（这是最关键的一层验证）"
2. DUT 模块名回退成 'dut'
   -> "replay_driver.sv:28: error: Unknown module type: dut"
3. 方向缺失时猜成 input（不拒绝）
   -> "没有方向来源必须拒绝"
```

前两项通过**真实编译失败**暴露 —— 这正是端到端测试的价值。

## 测试

`tests/test_trace_replay.py`（7 个测试）：

1. `test_sv_literal_conversion` —— VCD 值转 SV 字面量（单/多位、x/z、补齐、空值）
2. `test_infer_ports_and_module_returns_module_name` —— 方向 + 真实模块名
3. `test_capture_export_and_replay_end_to_end` —— **核心**：真实仿真产 VCD →
   捕获 → 导出 → 生成驱动 → **编译运行**；含 prdata 值正确性断言
4. `test_direction_source_is_required` —— 缺方向时拒绝
5. `test_bad_scope_gives_actionable_error` —— scope 不匹配的可用提示
6. `test_trace_json_schema_validation` —— 4 种坏文件都拒绝
7. `test_w117_fires_when_no_input_signals_match` —— W117 两种触发场景

无 `iverilog`/`vvp` 时用例 3 不静默跳过，而是退回纯函数层验证（手写最小
VCD 验证捕获/导出/驱动的字符串正确性，只是无法验证"真能编译"）。

## 变更清单

- +`fpga_toolbox/trace_replay.py`
  - `parse_vcd_traces` / `find_clock_edges` / `sample_at_edges`
  - `infer_ports_and_module` / `classify_captured`
  - `build_trace_record` / `write_trace_json` / `read_trace_json`
  - `render_replay_driver` / `_sv_literal`
  - `tool_trace_replay`（工具入口）
- `fpga_toolbox/registry.py`：注册 `trace_replay`（29 → 30 工具）
- `README.md` / `docs/FEATURES.md` / `docs/USER_MANUAL.md`：工具数 + 新工具条目
  + `W117`
- `fpga_toolbox/_data/FEATURES.md`：快照同步
- `.github/workflows/ci.yml`：主矩阵 + 零 EDA 两个 job 都加 trace replay step
- +`tests/test_trace_replay.py`（7 个测试）

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_trace_replay.py` → ALL PASSED（零 EDA 模拟同样 PASS）
- `test_regression` / `test_waveform_diag` / `test_tooling_coverage` → 全 PASS
- `check_diag_coverage.py --strict` → **92/92 (100%)**
- `verify_invariants.py --fast` → 5 层全 PASS
- 端到端：生成的回放驱动用 iverilog 编译通过、vvp 跑到 `TRACE_REPLAY_DONE edges=10`

## 限制（写清楚）

- 只支持 VCD / `.vcd.gz`（FST 需先 `fst2vcd`，与 `diagnose_waveform` 同口径）
- 回放是**周期级**的：同周期多次变化只取末态，不重放亚周期毛刺
- 不处理 X/Z 的语义传播：重放 X 会把 X 打进 DUT（忠实还原，但比对时会有 x 传播）
- 驱动只负责"还原激励"，**不含参考模型** —— 比对逻辑留给调用方（输出的
  期望值已在 trace JSON 的 `outputs` 里）

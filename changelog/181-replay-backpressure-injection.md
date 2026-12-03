# 181 — 切面回放的随机反压注入

**审计第三部分明确要求："在独立沙箱里重放并注入随机反压/变异"。**

## 172 做了一半

changelog 172 打通了切面录制回放（`trace_replay`）：从 VCD 按实例路径截取
子模块边界信号，导出 `ftb.trace.v1` 事务级 trace JSON + 可编译的 SV 回放
驱动。但它是**忠实重放** —— 同样的输入产生同样的输出。

忠实重放能验证「改动后行为没变」，却掩盖了**时序弹性**问题：真实下游会随机
反压，而 DUT 在反压下是否正确保持数据、是否丢失、是否死锁，恰恰是分段测试
最该查的那一类缺陷。一个只在 `ready` 恒为 1 时测过的模块，上线后遇到真实
反压可能直接丢数据。

## 实现

`render_replay_driver()` 新增 `backpressure=` 参数，工具入口暴露 5 个扁平参数：

| 参数 | 含义 |
|---|---|
| `backpressure_signal` | 记录里的某个**输入**端口（通常是 ready 类） |
| `backpressure_probability` | 每拍开始新反压段的概率（0.0–1.0） |
| `backpressure_seed` | 固定种子（失败可复现） |
| `backpressure_hold_min` / `hold_max` | 连续拉低的拍数范围 |

生成物：

```systemverilog
  // ---- random backpressure injection (deterministic) ----
  // signal=out_ready probability=0.4 seed=7 hold=1..3
  int bp_state = 7;
  int bp_hold = 0;
  logic bp_active = 1'b0;
  function automatic int bp_rand();
    // Numerical Recipes LCG: 确定性、不依赖 $random 的仿真器实现
    bp_state = (bp_state * 1103515245 + 12345) & 32'h7FFFFFFF;
    bp_rand = (bp_state >>> 16) % 1000;
  endfunction

  always @(posedge clk) begin
    if (bp_hold > 0) begin
      bp_hold = bp_hold - 1;  bp_active = 1'b1;
    end else begin
      if (bp_rand() < 400) begin
        bp_hold = 1 + (bp_rand() % 3);  bp_active = 1'b1;
      end else begin
        bp_active = 1'b0;
      end
    end
    out_ready = bp_active ? 1'b0 : 1'b1;
  end
```

四设计决策：

1. **不用 `$random`**。各仿真器对 `$random` 的实现不一致（同一个种子在不同
   工具里给出不同序列），而失败必须可复现 —— 不可复现的随机测试等于没测。
   用 Numerical Recipes LCG，种子固化成字面量写进生成物。
2. **hold 区间而非独立概率**。若每拍独立按概率翻转，会出现「低一拍高一拍」
   的无意义抖动，既不真实也测不出「持续反压下的数据保持」。`hold_min..hold_max`
   让每段反压持续若干拍，更像真实下游。
3. **反压信号从 `case` 重放表里剔除**。否则同一变量被两处驱动（重放表和反压
   块）形成多驱动冲突。实测生成后 `out_ready =` 只出现 1 次。
4. **目标必须是输入端口**。驱动 DUT 的输出会与 DUT 自身多驱动冲突；驱动不存在
   的信号直接编译失败。工具侧检查到 ERROR 注释时返回 `err_result`，**不把那段
   注释当成功产物写出去**（否则用户拿到一个只有注释、没有驱动的文件而以为
   生成成功）。

## 修掉一个真实的字面量缺陷

测试时把十进制 `16` 当 VCD 值传进 `_sv_literal`，生成：

```systemverilog
8'b00000016
```

`6` 不是合法二进制位。两个工具的反应差别很大：

| 工具 | 报错 |
|---|---|
| Verilator | `%Error: replay.sv:67:28: Illegal character in binary constant: 6`（准确） |
| Icarus | `syntax error / Malformed statement`，**位置指向后面完全无关的 `case` 分支** |

Icarus 那个误导性位置让我花了不少时间才定位到「问题在字面量，不在 case 语句」。

**修法**：`_sv_literal` 校验字符集，非法值显式降级为全 `x` 并把原值留在注释里：

```systemverilog
8'bx  /* unsupported VCD value '16' */
```

让比对出现 x（显式失败）而不是编译失败（错误位置被移走）。VCD 的合法值只有
`0`/`1`/`x`/`z` 及其组合，所以这个降级不影响任何真实回放。

## 实证

```
$ python3 -m fpga_toolbox trace_replay --waveform-path wave.vcd \
    --scope tb_wave.dut --rtl-file dut.sv \
    --out-driver drv.sv --backpressure-signal out_ready \
    --backpressure-probability 0.4 --backpressure-seed 7
$ iverilog -g2012 -o d.vvp drv.sv dut.sv && vvp d.vvp
TRACE_REPLAY_DONE edges=10
```

反压真实性探针（10 拍、概率 0.4、hold 1..3）：`bp_low_count=3` ——
`out_ready` 确实被拉低 3 个周期，不是空转。

## 新增测试（3 条）

| # | 守住的不变量 |
|---|---|
| 1 | 反压块生成、种子固化、反压信号**独占驱动**、非反压输入仍重放 |
| 2 | 对非输入信号注入反压必须拒绝 |
| 3 | 非法 VCD 值不生成非法二进制字面量（降级为 x 并保留原值） |

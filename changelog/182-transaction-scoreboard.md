# 182 — 事务级 Scoreboard：把"协议烟雾测试"升级为可验证数据变换

**补完审计第三部分第二条（最后一个未做的能力项）。**

## 审计原文

> 目前偏向"协议烟雾测试"，缺少功能级 Scoreboard 与切面回放。从
> `emitters/axi4_stream.py` 等模板可以看出，生成的 TB 主要验证"不死锁、
> 握手合规、拍数守恒"，并不验证数据变换的正确性。契约驱动路径
> （`tb_emitter.py` + cocotb）虽有寄存器读写检查，但只覆盖 AXI4-Lite 寄存器
> 模型，不支持"先配寄存器、再灌数据流、同时响应下游反压"的跨接口协同序列。

changelog 179 的 `emit_harness` 解决了"多口并存 + 零悬空"，181 加了反压注入，
但两者都只到 **liveness** 层次 —— 数据对不对仍然没人管。

## 实现

### harness 侧：每次传输打一行机器可读记录

```systemverilog
int txn_seq = 0;

// monitor axi4_stream:s0_axis
always @(posedge pclk) begin
  if ((h_s0_axis_tvalid === 1'b1)) begin
    txn_seq++;
    $display("HARNESS_TXN {\"iface\":\"axi4_stream:s0_axis\",\"kind\":\"axi4_stream\",\"group\":\"s0_axis\",\"sig\":\"s0_axis_tdata\",\"data\":%0h,\"edge\":%0d}", h_s0_axis_tdata, txn_seq);
  end
end
```

每个已建模接口（标准总线 + 通用接口）各有一个 monitor，挑选该接口的
"数据承载"信号与"传输完成"信号。

### Python 侧：解析 + 跨接口比对

```python
from fpga_toolbox.emitters.multi_port import (
    parse_harness_transactions, compare_transactions)

txns = parse_harness_transactions(sim_stdout)   # 容忍日志噪声
result = compare_transactions(txns, expected)   # 顺序敏感、逐条比对
# result = {"ok": bool, "matched": n, "total_expected": n,
#           "total_actual": n, "first_mismatch": {...} | None}
```

## 关键设计决策：工具**不**提供参考模型

工具不知道 `out_data` 该是 `s0_data + s1_data` 还是 CRC —— 那是**设计意图**，
只有写测试的人（或 LLM 从规格推导）知道。两种偷懒做法都有害：

| 做法 | 后果 |
|---|---|
| 硬编码猜测的参考模型 | 猜错 → 大量假失败，工具不可用；猜对 → **假通过，比没有更危险** |
| 不记录任何事务 | 永远停在"不死锁、握手合规"，等于审计说的"协议烟雾测试" |

所以分工是：**harness 负责忠实记录，比对交给调用方**。返回体里
`does_not_verify` 明确写「harness RECORDS transactions but has no reference
model」，并附 `scoreboard_hint` 给出调用示例 —— 不让人误以为 `errs=0`
代表功能正确。

### 比对区分两种失败

两种失败的含义完全不同，混为一谈会误导排查方向：

| 失败类型 | 含义 |
|---|---|
| **载荷不符**（`payload differs at this position`） | 数据变换错了 → DUT 逻辑 bug |
| **数量不符**（`count differs`） | 丢传输 / 多传输 → 握手 bug |

两者都给出首个不匹配的位置、期望值、实际值，而不是一句 `mismatch`。

### 解析器必须容忍噪声

仿真日志里混有 DUT 自己的 `$display` 输出是常态。解析器遇到非事务行
**跳过而不是抛异常**，否则真实项目里几乎无法使用。

## 两个只有真编译才暴露的缺陷

### 缺陷一：监视器代码被追加到 `endmodule` 之后

第一版在 `render_harness` 末尾直接追加监视器代码，而那时 `L` 里已经有
`endmodule` 了 —— 生成物里模块**已关闭**，监视器代码落在模块外面：

```systemverilog
endmodule          ← 模块在这里结束

  // ---- transaction monitor ----
  int txn_seq = 0;
  always @(posedge pclk) ...
```

iverilog 报 `syntax error`，**位置指向模块内某一行**（因为它从模块内部开始
解析直到某个点才发现不匹配）—— 极具误导性，我一开始去查 `$display` 的引号
转义。

修法：先把尾部 `endmodule` 弹出，插完监视器再补回。

### 缺陷二：监视器用了裸 DUT 端口名

```systemverilog
if ((s0_axis_tvalid === 1'b1))   // ← harness 里没有这个标识符
```

harness 里的信号是 `h_s0_axis_tvalid`。同一类错误在驱动代码里也踩过一次
（`h_psel` vs `h_apb_if.psel`）—— 所以这次集中到一个
`_harness_signal(plan, port)` 函数里，统一处理"普通端口 → `h_<port>`"与
"SV interface 成员 → `h_<ifport>_if.<member>`"两种形态，避免第三次。

## 实证

```
$ iverilog -g2012 -o s.vvp tb_combo_top_harness.sv combo_top.sv && vvp s.vvp
HARNESS_TXN {"iface":"handshake:out","kind":"handshake","group":"out","sig":"out_data","data":2000,"edge":1}
HARNESS_TXN {"iface":"apb:default","kind":"apb","group":"default","sig":"pwdata","data":xxxxxxxx,"edge":2}
HARNESS_TXN {"iface":"axi4_stream:s1_axis",...,"data":1000,"edge":3}
HARNESS_TXN {"iface":"axi4_stream:s0_axis",...,"data":1000,"edge":4}
HARNESS_STREAM_VALID out_valid=1 data=2000
...
```

Python 闭环：解析到 **24 条事务**，全等比对 `ok=True matched=24`；把第 0 条
的 `data` 改成 `0xDEAD` 后立刻报 `ok=False, first_mismatch.index=0`。

## 新增测试（3 条）

| # | 守住的不变量 |
|---|---|
| 1 | 监视器在 `endmodule` **之前**、用 `h_*` 实际路径、输出机器可读 JSON |
| 2 | 解析器容忍日志噪声、空输入不崩 |
| 3 | 比对接出载荷不符**与**数量不符，且给出定位信息 |

## 当前能力边界（诚实说明）

| 层次 | 状态 |
|---|---|
| 不悬空 / 不死锁 / 握手合规 | ✅ 179 |
| 多口并发协同 | ✅ 179 |
| 随机反压下的时序弹性 | ✅ 181 |
| **事务可观测 + 跨接口比对** | ✅ **182（本次）** |
| 自动判定"数据变换正确" | ❌ 需要调用方的 golden model（刻意不做） |

最后一行不是缺陷而是**边界**：工具无法知道设计意图。它把"能比对的素材"
准备好，把"判断"留给知道规格的那一方。

# 179 — 可组合多端口 harness：零悬空的中间段夹具底座

**用户审计第三部分第一条（P0，最大缺口）。**

## 审计原文

> 整体式模板导致组合爆炸，无法充当"中间段"夹具。当前多协议模板有两个结构性
> 限制：单协议模板全部固定为 DUT=Slave 视角（Master DUT 会因方向不符被拒）；
> 多接口 DUT 只驱动一个接口，其余端口用 `lint_off PINMISSING` 悬空（W056）。
> 虽然 `emitters/bridges/` 做了 8 种双边桥接联合 TB，但真实分段模块往往是
> 多口并存（例如"APB 配寄存器 + 2 路 AXI-Stream 输入 + 1 路 AXI4 读内存 +
> 1 路自定义输出"），靠穷举两两组合的静态模板永远覆盖不完。
>
> 建议（P0）：放弃按协议组合写死 SV 整体模板，改为自动生成一个**多时钟、
> 多接口、零悬空**的顶层 Wrapper + Harness。

## 实测确认的缺陷

构造审计原文举的那个 DUT（`combo_top` = APB + 2×AXI-Stream + 自定义输出），
走 `emit_testbench(protocol="auto")`：

| 信号 | 是否出现在生成的 TB 里 |
|---|---|
| `s0_axis_tvalid` | ✅ |
| `s1_axis_tvalid` | ❌ **MISSING** |
| `out_valid` | ❌ **MISSING** |
| `out_data` | ❌ **MISSING** |

`uncovered_interfaces` 报 2 个接口未覆盖。这就是"整体式模板"的实际后果：
采一个协议、其余悬空。

## 实现：不看协议组合，机械地为每个接口挂驱动

新增 `fpga_toolbox/emitters/multi_port.py` + 新工具 `emit_harness`（第 31 个
工具）。分两步：`plan_harness`（规划）→ `render_harness`（渲染）。

### 硬保证：零悬空

这是本工具的核心契约，也是审计指出的缺陷本身。`verify_no_dangling` 在生成后
自己扫一遍例化体，**有悬空就拒绝输出**（`err_result`）——宁可显式失败也不交付
半成品。

实测 `combo_top`：18 个端口全部绑定，`dangling: []`。

### 四类接口各有驱动

| 接口类型 | 驱动方式 |
|---|---|
| 标准总线（APB/AXI4/AXIS/AHB/Wishbone） | 握手合规的最小序列 |
| `handshake`（valid/ready） | 按方向分角色：DUT 收流→harness 当 source；DUT 发流→harness 当 sink |
| `mem_port` | 写几个地址再读回（不假设同拍返回） |
| `ctrl_status` | 脉冲 `start`，有界等待 `done`（超时保护） |
| 未建模端口 | tie 非活跃值 + 观察输出 + 如实报告 |

### 所有时钟域都翻转，且频率不同

沿用 changelog 173 的策略：同频会让跨域握手退化成同拍完成，掩盖真实 CDC。

## 实现中踩到并修掉的 5 个真实缺陷

这五个都是**只有真编译真跑才暴露**的，静态读代码全都看不出来。

1. **位宽全变成 1 位**。`plan_harness` 从 `clock_domains` + `out_of_scope_ports`
   推端口表，但前者没有位宽、后者只含未绑定协议的端口 —— 于是 `paddr`（8 位）
   被声明成 `logic h_paddr;`，Verilator 必报 `WIDTHTRUNC`。
   **根因是数据来源拼接**：三个都不完整。修法是给 `extract_interfaces` 新增
   **完整端口表** `ports`（名字+方向+位宽+位宽表达式），单一事实来源。

2. **DUT 输出被驱动 → multi-driver 冲突**。实测编译错误：
   ```
   error: reg h_out_valid; cannot be driven by primitives or continuous assignment.
   Port 16 (out_valid) of combo_top is connected to h_out_valid
   ```
   根因：handshake 驱动无条件写 `h_<valid> <= 1`，而 `out_valid` 是 DUT 的
   **输出**。修法是按方向分角色（source / sink），并加 `_dir_of` 查询。

3. **`$display` 缺分号**。三元表达式写成了
   `f'... data=%0h", h_{v}, h_{d})\n" if d else f'...;'` —— 运算符优先级让
   else 分支拿到的是缺分号的串，生成 `syntax error / Malformed statement`。
   修法：先构造完整字符串再选分支。

4. **顺序驱动导致"数据对但 valid=0"**。第一版各接口驱动顺序 `await`：
   AXIS 驱动收工后才读自定义输出，此时 `s0_tvalid & s1_tvalid` 已拉低，
   `out_valid` 恒为 0，而 `out_data` 却是对的（`2008`）—— 极易误读成
   "DUT 没实现这个接口"。修法：`fork/join` 并发驱动，这才是真实总线行为。

5. **fork 后消费者先于生产者采样到 X**。改成并发后变 `out_valid=x`：
   `for (... && !h_valid ...)` 在生产者赋值前就执行，`!X` 为真。修法是给
   消费者加**一拍预热**（先 `@(posedge clk)` 再采样）。

修完实测：

```
HARNESS_STREAM_VALID out_valid=1 data=2000
HARNESS_DONE module=combo_top checks=1 errs=0
```

`out_valid=1` 是决定性的：它证明**多接口并发协同**真的成立（顺序驱动时恒为 0）。

## 刻意不做的事：不假装做了功能验证

本工具产出的是"能让 DUT 动起来的夹具骨架"，定位是让 LLM/人在这上面补高层
协同激励与 golden 比对。所以返回体**显式**区分：

```json
"verifies": ["every DUT port is connected (zero dangling)",
             "all clock domains toggle (never tied off)",
             "each bus/generic interface receives structural stimulus",
             "no multi-driver conflict (DUT outputs are read, not driven)"],
"does_not_verify": ["data transformation correctness (needs a golden model)",
                    "protocol compliance beyond handshake liveness",
                    "coverage closure"]
```

生成物头部也写明 `NOT a functional testbench`。**这一节必须看**，否则
`errs=0` 会被误读成功能正确 —— 那是最坏的一种假通过。

## 为什么先不做 cocotb

审计建议里提到"Cocotb Harness"。但本仓库的既有约束是"生成物要能被
iverilog/verilator 直接跑、零额外依赖"。纯 SV harness 在 CI 与用户机器上都
不需要额外 Python 包，是更稳的第一步；cocotb 层可以作为它上面的可选扩展
（`h_*` 信号已经全部暴露，DPI/VPI 挂接点天然存在）。

## 新增 `tests/test_multi_port_harness.py`（7 个用例）

| # | 守住的不变量 |
|---|---|
| 1 | **零悬空**：18 个端口全部连接（生成后自检） |
| 2 | 4 个接口全部有驱动 task（不是只挑一个） |
| 3 | 多时钟全部翻转且频率不同 |
| 4 | DUT 输出只读不驱动（防 multi-driver 冲突） |
| 5 | 报告显式写 `does_not_verify`（防 PASS 误读） |
| 6 | 未建模端口如实报告，且不因此拒绝生成 |
| 7 | 端到端真编译真跑：`HARNESS_DONE errs=0` 且 `out_valid=1` |

第 7 条断言 `out_valid=1` 是刻意的：它同时守住缺陷 4（顺序驱动）与 5（X 采样），
比"跑完没崩"强得多。

工具数 30 → 31。

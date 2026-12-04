# 218 · 全 X 的观测被计成"通过的检查" + 配置口/边带口根本没驱动

## 来源：把 217 结尾"诚实记录的边界"追下去

217 结束时我留了一句边界说明：

> `resp_vld=0` 是 fork 并发下 sink 采样预热不足的**既有**时序问题（与本次
> 分类无关，且报 0 而非假意通过），本次不修但记录。

这轮把它追完。追的过程里连续挖出 **4 个** 独立缺陷，全部属于同一族：
**输出看起来"跑完了、errs=0"，但实际什么都没核对过**。

## 缺陷 1：预热不足 —— 只等一拍时 DUT 寄存器输出还是 `x`

复现 fixture（`/tmp/uni/mid.sv`，带寄存器输出的中间段）：

```verilog
always_ff @(posedge pclk or negedge presetn)
  if (!presetn) begin resp_vld <= 1'b0; q <= '0; end
  else          begin resp_vld <= req_vld; q <= req_data + 8'd1; end
```

sink 侧生成的原代码：

```systemverilog
@(posedge pclk);                                  // 只等一拍
for (int i = 0; i < 64 && !h_resp_vld; i++) @(posedge pclk);
```

**只等一拍不够**：第一拍时 `fork` 出来的各路驱动才刚完成首轮赋值，DUT 的时序
逻辑还没离开 `x`；而 `!h_resp_vld` 对 `x` 求值为**真**，循环**立刻退出**，于是
打印 `resp_vld=x`、什么都没观测到。

修法：预热改为 `repeat (2) @(posedge clk);`（第一拍让并发驱动完成首轮赋值，
第二拍让 DUT 的时序逻辑离开 `x`）。同一 DUT：`0 transactions` →
`7 HARNESS_TXN` 行，且 `resp_data` 递增 `0 → 1 → 2`，证明 DUT 的数据变换真的
执行了。

**但"能跑出事务"不等于"核对过"** —— 顺着这一点往下查，发现了下面三个更严重的。

## 缺陷 2：`!h_valid` 把 `x` 当"没有事务"

```systemverilog
for (int i = 0; i < 64 && !h_valid; i++) @(posedge clk);
```

`!x` 在 SystemVerilog 里**为真**（X 在条件判断中被当作"非真"）。于是
`sink` 的等待循环遇到 `x` 直接**提前退出**，而不是继续等 —— 一个 DUT 输出
还没被驱动时，harness 会认为"等到了"。

修法：循环条件改成四态比较 `(h_valid !== 1'b1)`。这不是风格问题：`!` 与
`!== 1'b1` 在 X 上给出**相反**的结论。

## 缺陷 3：全 X 的观测被计成 `checks++`（本次最严重）

修完前两个，`gen_dut`（多接口 DUT）跑出来：

```
HARNESS_STREAM_VALID out_valid=1 data=xxxxxxxx
HARNESS_DONE module=gen_dut checks=4 errs=0
```

**一个 `data=xxxxxxxx` 的观测被算成了一次成功的检查。** 报告说
`checks=4 errs=0`，"全绿"的样子，而实际核对到的确定值数量是 0。

这比不检查更糟：不检查时使用者知道没有核对；而这里他会**误以为输出已被核对
过**。这与 194/213/214 的假通过同一族，但形态更隐蔽 —— 它藏在
`sink` 分支的无条件 `checks++` 里。

修法：把"观测结果"从二态升成**三态**，因为三种情况的下游含义完全不同：

| 观测 | 含义 | 计数 |
|---|---|---|
| `valid !== 1'b1`（含 0 和 X） | 没有事务发生，data 无意义 | 不计（`HARNESS_STREAM_IDLE`） |
| `valid == 1` 且 data 全 X | 事务发生了但数据没被驱动 | `unverified++`（`HARNESS_STREAM_UNINIT`） |
| `valid == 1` 且 data 确定 | 真验证了一次 | `checks++`（`HARNESS_STREAM_VALID`） |

新增 `int unverified = 0;` 计数器，并在收尾时：

```systemverilog
if (checks == 0 && unverified > 0) begin
  $display("HARNESS_UNVERIFIED module=... checks=%0d unverified=%0d errs=%0d", ...);
  $fatal(1);          // ← 必须非 0 退出，否则 CI 不会红
end
```

**关键决策：全 X 时必须 `$fatal`，不能只 `$display`。** 只打印告警的话，上面
那句 `checks=4 errs=0` 依然是退出码 0 —— 一个"什么都没验证到"的运行会通过 CI。
这与 208 的教训同源："我加了告警" ≠ "告警被发出去了"，也 ≠ "运行失败了"。

配套：`mem_port` 读数据同样处理（`HARNESS_MEM_READ_UNINIT` + `unverified++`），
`ctrl_status` 的 `done`/`busy` 同样（`HARNESS_CTRL_UNRESOLVED` + `unverified++`）。

## 缺陷 4：`cfg` 口与"非动作 DUT input"根本没驱动

`gen_dut` 的接口分类是：

```
ctrl_status:default -> {start, done, cfg_mode}
cfg:cfg             -> {cfg_en}
```

而旧生成的驱动：

```systemverilog
task automatic drive_cfg_cfg();
  // configuration: nothing to drive structurally
  // (values parameterize the datapath; supply them from
  //  your golden model's assumptions).
endtask
```

**一个 comment 冒充驱动。** `cfg_en` 悬空成 `x`，顺着组合逻辑污染：
`assign done = cfg_en` → `done=x`，`assign out_valid = cfg_en && ...` →
`out_valid=x`。症状出现在**别的接口**上（`handshake:out` 打印 `out_valid=x`），
根因在这条被"注释处理"掉的口上 —— 这正是 changelog 140/171/204/212 反复出现的
"错误指向别处"。

同类问题第二处：`ctrl_status` 里的 `cfg_mode` 既不是 `start`（动作）也不是
`done`/`busy`（状态），旧代码只驱 `start`，于是 `cfg_mode` 也悬空。

修法（两处，同一句原则）：

> **被建模接口的每一个 DUT input 都必须被驱动。** 协议角色表只决定"按哪种
> 节拍驱动"，不决定"要不要驱动"。

- `cfg` 分支：所有 cfg 输入拉常量 `1` 并**保持**（配置在数据面运行期间必须
  持续有效，清掉会让下游看到"未使能"）；不去猜具体配置值 —— 那是 golden
  model 的职责，工具只保证"不是 x"。
- `ctrl_status` 分支：收集 `rm.values()` 里既非 `start`/`done`/`busy`、
  方向又是 input 的成员，逐个驱动并保持。

修后：`done=1`、`out_valid=1`，且 `checks=3 unverified=1`（剩下的 `data=xxxx`
来自 DUT 自己的未初始化 `mem`，是**真问题**，如实报 UNINIT 而不是掩盖成 0）。

**注意这里没有把 X 改写成 0。** 那个 `x` 是 DUT 读了未初始化存储体的真实结果，
是使用者需要知道的信息。把 `x` 掩盖成 0 会让一个真实的检查变得永远通过 ——
那才是假通过。工具该做的是**如实报告 + 不计入 checks**，不是伪造数据。

## 判据为什么用异或归约

```systemverilog
if ((^h_data) === 1'bx)
```

`^` 是 XOR 归约：任一比特为 X/Z 时结果为 X。不用 `!==` 逐位比较，因为 data
位宽不固定（不能写 `h_data !== 'x` 这种对不上位宽的比较）。

## 验证矩阵

| 场景 | 修前 | 修后 |
|---|---|---|
| `mid.sv`（带寄存器输出单向流） | `resp_vld=x`，0 事务 | `7 TXN`，`data` 递增 |
| `combo_top`（APB + 2×AXIS + 自定义） | `checks=4` | `checks=4 unverified=0` |
| `picorv32`（真实 IP，trace 口空闲） | `trace_valid=0 data=xxx` | `STREAM_IDLE`，`unverified=0` |
| `gen_dut`（cfg 污染） | `done=x` / `out_valid=x` | `done=1` / `out_valid=1` / `unverified=1` |
| `xonly.sv`（只有 X 的流） | `checks=1 errs=0`（假通过） | `HARNESS_UNVERIFIED` + 非 0 退出 |

## 测试与反假通过

新增 `test_x_observation_is_not_counted_as_a_passing_check`。

**第一版 fixture 是错的，且错得很值得记。** 我第一版用的是"能产出确定值的
DUT"（`q` 复位成 `'0`），然后断言 `HARNESS_DONE` 里必须有 `unverified=` 字段。
注入"X 也算 check"之后 —— **测试全绿**。原因：这个 DUT 的输出是确定值，
`unverified` 本来就是 0，把 X 计成 check 只会让 `checks` 偏大，任何
`checks >= 1` 的断言都照样通过。

**一个注入后仍然绿的测试，比没有测试更糟**（changelog 205/207 已记过三次）。

改成 `xonly.sv` —— **只有一个接口，且它的输出必然是 X**（复位就 `q <= mem[0]`，
`mem` 从未初始化）：

- 正确实现：`checks=0 unverified=1` → 触发 `HARNESS_UNVERIFIED` + `$fatal(1)`
  → 退出码非 0；
- 缺陷实现（X 也算 check）：`checks=1 unverified=0` → `errs=0` → 正常
  `$finish` → 退出码 0。

测试断言"必须出现 `HARNESS_UNVERIFIED`、不得出现 `HARNESS_DONE`、退出码必须
非 0、`checks` 必须为 0"。注入后立刻变红，复原后变绿 —— 两轮都验过。

## 顺带修：`HARNESS_DONE` 行的格式变更把旧断言全打红

新增 `unverified=` 字段后，`tests/test_multi_port_harness.py` 里的正则
`checks=(\d+) errs=(\d+)` 立刻匹配失败。

**这类失败的处理方向很关键**：看到断言红，第一反应容易是"把断言改回去"。但
这里正确的动作是**放宽正则以容忍新字段**（`checks=(\d+)(?: unverified=(\d+))?
errs=(\d+)`），并在文件里写清原因 —— 否则"新增一个字段"这种正常演进每次都会
把旧断言打红，久了就会有人为了让测试绿而删掉字段。

## 沉淀

1. **"能跑" ≠ "跑对了" ≠ "核对过"**。这轮四个缺陷正好是这条链的三段：预热不足
   （跑都跑不起来）、`!x` 提前退出（跑了但没等到）、X 计入 checks（等到了但没
   核对）。修完一段要接着问下一段。
2. **观测结果不是二态**。`valid + data` 的组合有四种（无事务 / 有事务但数据未
   驱动 / 有事务且数据确定 / X），压成"通过/不通过"必然丢失信息。这与 213/215
   的"布尔两义"同源，但发生在**仿真日志**层而不是 Python 返回字典层。
3. **告警不等于失败**。全 X 场景只 `$display` 不够，必须让进程以非 0 退出，否则
   CI 看到的是绿的。
4. **测试 fixture 必须能让缺陷显形**。这是第 4 次栽在"注入后仍绿"上
   （205/207/218×2）。判定方法：**写完测试先注入缺陷，确认变红，再复原** ——
   顺序不能反，否则绿的测试只是"没被执行到"的证据。
5. **注释不能冒充实现**。"nothing to drive structurally（由 golden model 负责）"
   这句话在步骤上是对的，但在**接口完整性**上是错的：不驱动的输入会污染输出。
   工具的最低责任是"不留悬空输入"，猜值才是 golden model 的责任。

# 220 · 判据的分母错了：`len(transactions())` 把配置记录也算成"验证"

## 来源：把 219 的"逐条对齐"继续用到 `ctrl_status` 与 `mem_port`

219 对齐了 stream 的 X 语义后，按同一张清单往下看还有两条路径在用 `_get()`：

- `mem_port` 的 `sample` —— 已经改成 `_get_opt`；
- `ctrl_status` 的 `done`/`busy` —— **还是 `_get(dut, status, 0)`**。

于是同一个问题在这里仍然存在：

```python
completed = False
for _ in range(64):
    await _tick(dut, clk)
    if _get(dut, status, 0):       # done=x 被读成 0
        completed = True
        break
...
dut._log.warning('%s: done did not assert within 64 cycles', iface_id)
```

`done=x` 与 `done=0` 被合并，报出的是**"did not assert"**（没完成）。而事实
是它从未被定义过 —— 排查方向完全不同（去查"使能没配好" vs "状态位没驱动"）。

SV 层已经分开（`HARNESS_CTRL_UNRESOLVED` + `unverified++`），cocotb 层没跟上。
修法与 219 同形：用 `_get_opt` 读状态位，`None` 时登记
`UNVERIFIED.append(iface_id + ' (status)')`，日志改写成：

> `done read back as x/z - whether it completed is UNKNOWN, not "no"`

## 但测试立刻抓出一条更深的问题

我为这条改动写测试，fixture 是一个只有 `ctrl_status` 接口、`done` 直接来自
未初始化存储体的 DUT：

```verilog
module cdut (input logic clk, rst_n, start,
             output logic done, input logic cfg_mode);
  logic [7:0] mem [0:3];
  assign done = mem[0];   // 永远 X
endmodule
```

预期：整轮没有任何确定观测 → 应与 SV 层口径一致地**失败**。

实测：**PASS**，退出码 0。

原因在判据的分母：

```python
_verified_n = len(transactions())
if UNVERIFIED and not _verified_n:
    raise AssertionError(...)
```

`transactions()` 里除了数据观测，还有两类**不含任何被核对数据**的记录：

| 记录 | 来源 | 内容 | 能证明什么 |
|---|---|---|---|
| `record(iface, data=...)` | stream / mem_port | 被驱动的确定载荷 | **真的核对了一个值** |
| `record(iface, configured=[...])` | cfg 口 | 配置了哪些端口 | 只证明"动作执行了" |
| `record(iface, completed=False)` | ctrl_status | 状态位是否兑现 | 只证明"等过了" |

`cdut` 产生一条 `record(completed=False)`，于是 `_verified_n = 1`，
`UNVERIFIED` 非空但被判"有确定值" → 稀释 → PASS。

**"记录数" ≠ "核对过的值数"。** 分母用错，等于给假通过开了一条侧门：只要
DUT 有一个 cfg 口或 ctrl_status 口，无论数据面是不是全 X，都能拿到
`_verified_n >= 1`。

修法：

```python
def _verified_count():
    return sum(1 for r in transactions()
               if "data" in r and r.get("data") is not None)
_verified_n = _verified_count()
```

只数带 `data` 字段的记录。

## 验证

| DUT | 修前 | 修后 |
|---|---|---|
| `cdut`（只有 `done=x`） | PASS（假通过） | 失败，且报 UNKNOWN |
| `gen_dut`（部分 X + 有确定数据） | PASS | PASS + 告警（不变，正确） |
| `xonly`（全 X 的 stream） | 失败 | 失败（不变） |
| `coco1`（全确定） | PASS | PASS（不变） |

**`gen_dut` 必须仍然 PASS** —— 这个场景里 `handshake:out` 有确定载荷，属于
"部分覆盖"，SV 层同样判 `DONE unverified=1`。如果改分母后它变失败，说明又走
到 219 那个"任何 X 都失败"的错误方向去了。

## 顺带修措辞

原告警写的是：

> payload read back as x/z on ... - those transfer(s) are NOT counted as verification

`UNVERIFIED` 现在有两种成因（stream 载荷、ctrl_status 状态位），写成 "payload"
会把 `done=x` 的情形描述错，读者会去找数据信号。改成：

> read back as x/z on ... - those observations are NOT counted as verification
> (the handshake/status did respond, so this is not a stall)

## 测试与反假通过

新增 `test_x_status_bit_is_unknown_not_negative`，三条断言：

1. 输出必须含 `UNKNOWN`；
2. **不得**含 `did not assert within`（防归因错误 —— 这条是反向断言，
   只断言第 1 条的话，把两种情形都打印一遍也能过）；
3. 整轮退出码必须非 0（防分母稀释）。

两轮注入都精确命中：

- 注入 `_get_opt` 返回 `0`（还原旧行为）→ `x_payload` 与 `x_status` **同时红**；
- 注入分母回到 `len(transactions())` → 只有 `x_status` 红（`x_payload` 仍绿，
  因为它那个 fixture 没有 cfg/ctrl 记录未被稀释）。**这条差异本身证明了
  两个测试各守一件事**，不是一个测试的重复。

## 沉淀

1. **判据不只是一个布尔，它还包含"分母"。** 219 修好了"什么时候该失败"
   （`UNVERIFIED and not 有确定值`），但没检查"有确定值"是怎么数出来的。
   分母口径错了，判据整体失效，而症状是**假通过**（最坏的一类）。
2. **"发生了动作"与"核对了值"必须分字段表达。** `record()` 是通用记录器，
   三类记录混在一个列表里，任何"从记录推断覆盖面"的代码都必须显式区分。
   这与 218 的"三态观测"同源：**把不同语义压进一个集合，下游必然误用。**
3. **反向断言不可省。** 只断言"必须出现 UNKNOWN"时，一个把两种情形都打印
   的实现也能过；必须同时断言"不得出现 did not assert"。这类"排除错误答案"
   的断言在本轮和 214 都被证明是防退化的关键。
4. **改完判据要回头看"部分覆盖"场景。** `gen_dut` 是唯一能同时验证"不准
   过度严格"和"不准放水"的 fixture，两次修（219 的 `assert not UNVERIFIED`
   与 220 的分母）都是它先报出问题。

---

## 追加（同一轮的下半段）：SV 层有**完全一样**的分母缺陷

写完 cocotb 的修复，我按同一张清单回头看 SV harness 的 `checks++` —— 发现
`len(transactions())` 的问题在 SV 层以**同名不同形**的方式存在。

### 缺陷：`checks` 同时承载两种语义

在 SV harness 里，`checks++` 出现在两类地方：

**语义 1 —— 动作发生了**（存活证据）：

| 位置 | 代码 | 实际含义 |
|---|---|---|
| 总线从机 | `if (v or en) checks++;` | 推了地址/使能 |
| AXI-Stream source | `checks++;` | 把数据推出去了 |
| `cfg` 口 | `checks++;` | 配置写下去了 |
| `ctrl_status`（无状态输出） | `checks++;` | 脉冲了 `start` |

**语义 2 —— 核对到确定值**（验证证据）：

| 位置 | 代码 | 实际含义 |
|---|---|---|
| stream sink | `if ((^h_data) === 1'bx) ... else checks++;` | 读到 valid + 确定数据 |
| `mem_port` | `if ((^h_rd) !== 1'bx) checks++;` | 读回确定数据 |
| `ctrl_status`（有状态输出） | `if (h_obs === 1'b1) checks++;` | 读到确定的 done/busy |

而 218 引入的收尾判据用的是语义 2：

```systemverilog
if (checks == 0 && unverified > 0) $fatal(1);
```

**语义 1 的自增会绕过它。** 一个只有配置口、数据面全 X 的 DUT：

- `cfg` 分支打 `checks++` → `checks = 1`；
- `stream` 分支打 `unverified++` → `unverified = 1`；
- 判据 `checks == 0` 不成立 → **不触发失败** → `HARNESS_DONE checks=1 unverified=1 errs=0`。

**这正是 cocotb 层那个"分母被稀释"的 SV 版本**：两层各自的记录集合里都混着
"动作"与"核对"两类，而判据只该看后者。

### 修法：拆成两个计数器

```systemverilog
int checks = 0;   // 真正核对到的确定值数量（只有观测路径可以自增）
int drives = 0;   // 实际执行过的驱动动作数量（存活证据，不是验证证据）
```

逐个分支分类后：

- 动作路径 → `drives++`（总线从机、AXI-Stream source、cfg、无状态输出的 ctrl_status、无时钟的组合 DUT 兜底）；
- 观测路径 → 保留条件式 `checks++`（全部带 `if (... === 1'b1)` / `if ((^x) !== 1'bx)`）。

报告里两个数都给出：

```
HARNESS_DONE module=gen_dut checks=2 unverified=1 drives=1 errs=0
```

这样读者能区分三种情形：

| 报告 | 含义 |
|---|---|
| `checks>0` | 真的核对到了确定值 |
| `checks=0 drives>0` | 驱动跑过了，但没有可核对的确定输出 |
| `checks=0 drives=0` | 一条驱动都没跑（接口未建模/未驱动） |

### 验证

| DUT | 修前 | 修后 |
|---|---|---|
| `cfg_only`（cfg 驱动 + `done=x`） | `checks=1` → **PASS（假通过）** | `HARNESS_UNVERIFIED checks=0 drives=1` → **失败** |
| `gen_dut` | `checks=3` | `checks=2 unverified=1 drives=1`（`cfg` 的那 1 次归入 drives） |
| `picorv32` | `checks=1` | `checks=0 drives=1`（只有驱动、无可核对输出，仍 PASS —— 正确） |

### 踩坑一：静态断言把"有 checks++"当成唯一存活证据

`test_every_driven_interface_leaves_a_check_count` 里有一条：

```python
for name, body in tasks:
    assert "checks++" in body, f"{name} 驱动了接口却没有 checks++"
```

拆分后 `drive_axi4_stream_s0_axis` 只有 `drives++`，立刻变红。改成接受两者之一
（但**豁免必须仍是可加 1 的计数**，不能是注释 —— 这是 213 记过的教训）。

### 踩坑二：反向断言"那行有没有 if"会误伤

我加的兜底断言是"`checks++` 那一行必须含 `if`"。但生成物是：

```systemverilog
else begin
  $display("HARNESS_STREAM_VALID ...");
  checks++;                 // ← 单独一行，但确实在 else 块里
end
```

合法的形态被判红。改成**回溯该行之前最近的块开括号**是否条件块。

### 踩坑三：测试 fixture 自己写错了

第一版 fixture 用 `assign done = cfg_en;`，期望 `checks == 0` —— 实测
`checks = 1`，但这是**正确行为**：`done` 被驱动到 1，`ctrl_status` 确实核对到了
一个确定值。

**要考察的是"只有动作、没有任何确定观测"的 DUT**，所以改成
`assign done = mem[0];`（永远 X），此时唯一观测点是 UNVERIFIED。

这个插曲本身值得记：**写"应当为 0"的断言前，先问"这个 0 是设计意图还是恰好"**。
第一版 fixture 的 `done=1` 是真实可观测值，断言它 `checks==0` 会逼着实现
去说谎。

### 踩坑四（第二次）：正则又被新字段打红

`checks=(\d+) unverified=(\d+)? errs=(\d+)` 匹配不到 `... drives=N errs=M`。
与 218 同一个处理方向：**放宽正则容忍新字段**，而不是改断言迁就生成物。
两条正则（`HARNESS_DONE` 与 `HARNESS_UNVERIFIED`）都要改。

### 注入验证

把 `cfg` 分支的 `drives++` 改回 `checks++`（还原缺陷）→
`test_action_counter_is_separate_from_verified_counter` 立刻变红；复原后变绿。

## 沉淀（补充）

5. **"分母"缺陷会跨语言重复出现。** cocotb 是 `len(transactions())`，SV 是
   `checks` 计数 —— 表面完全不同，本质都是**把"动作"与"核对"混进同一个集合**。
   找到一个之后，必须去另一层找同构形态，而不是以为它是局部 bug。
6. **拆分计数器后，报告要多给一个数。** 只把 `checks` 改窄而不新增 `drives`，
   会丢失"驱动跑过了"这个存活证据（分不清"跑过没计数"与"压根没跑"，这是
   213 记过的问题）。两个数各自回答一个问题，缺一不可。
7. **写"应当为 0"的断言前先问"这个 0 是设计意图还是恰好"。** 第一版
   `cfg_only` fixture 的 `done=cfg_en` 让 `checks=1` 成为正确行为，我却断言它
   该是 0 —— 那会逼实现说谎。

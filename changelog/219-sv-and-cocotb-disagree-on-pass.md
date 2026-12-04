# 219 · 同一份 DUT 在两个层里得到相反的判定：SV 失败、cocotb 通过

## 来源：修完 SV 层，先问一句"另一层呢"

218 把 SV harness 的"全 X 观测计成通过"修好后 —— 规则变成
`checks == 0 && unverified > 0` 就 `$fatal` —— 我按 211 记下的
**对称性检查清单**问了一句：**cocotb 层对同一件事怎么判？**

答案是：**相反**。

## 实测：同一个 `xonly.sv`，两层相反

DUT（输出必然是 X）：

```verilog
module xonly (
  input  logic       clk, rst_n,
  output logic       out_valid,
  output logic [7:0] out_data
);
  logic [7:0] mem [0:3];
  logic [7:0] q;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) q <= mem[0];      // mem 从未初始化 -> X
    else        q <= mem[0];
  assign out_valid = 1'b1;
  assign out_data  = q;
endmodule
```

| 层 | 修前结果 |
|---|---|
| SV harness | `HARNESS_STREAM_UNINIT` + `unverified=1` → `$fatal(1)`，**非 0 退出** |
| cocotb | `interface handshake:out: 4 transfer(s)` → **PASS** |

使用者拿同一份 RTL 跑两层，会得到完全相反的结论；而两层对"什么算通过"给了
不同答案时，他信哪个都是赌。

## 根因：`_get()` 的容错默认值被用到了载荷上

```python
def _get(dut, name, default: int = 0) -> int:
    """Read a signal as int, tolerating `x`/`z` and missing ports."""
    try:
        return int(s.value)
    except (TypeError, ValueError):
        return default
```

这个容错**对控制信号是对的**：一个端口缺失不该让整轮崩掉，`_get(valid, 0)`
读不到就当"没有事务"。

但它被同时用在了**载荷**上：

```python
record(iface_id, data=_get(dut, data, 0), side='dut_request')
```

于是 `out_data = xxxxxxxx` 被记成 `data=0` —— "DUT 什么都没驱动"变成
"DUT 驱动了 0"，`seen` 累加，`assert seen` 通过，测试 **PASS**。

这是 218 缺陷 3 的**同构形态**，只是发生在 Python 层：**用默认值填掉"不可知"
这个信息**。

## 修法：载荷单独取，不可知就是"未验证"

新增 `_get_opt()`：`x`/`z`/缺端口返回 `None`。

```python
def _get_opt(dut, name):
    """读信号，x/z/缺端口返回 None（而不是 0）。

    与 _get() 的区别是语义，不是容错程度：_get() 的默认值适合控制信号，
    但载荷不能用默认值 —— 把 x 记成 0 会让"什么都没驱动"变成"驱动了 0"。
    """
```

两处 `record()` 调用点改为先判断：

```python
_d = _get_opt(dut, data) if data else True
if _d is None:
    UNVERIFIED.append(iface_id)
    seen += 1      # 事务确实发生（valid 为高），只是载荷未知
else:
    record(iface_id, data=_d, side='dut_request')
    seen += 1
```

新增 `UNVERIFIED` 列表，与既有 `STALLED` **语义分开**：

| 列表 | 含义 | 排查方向 |
|---|---|---|
| `STALLED` | 握手从未完成（ready/ack 没拉高） | 查反压为什么不来 |
| `UNVERIFIED` | 握手完成了，但载荷未定义 | 查数据通路 |

**两者混用会归因错误。** 第一版我把 `break` 写在 `UNVERIFIED` 分支里，于是
`seen` 停在 0，收尾先撞上 `STALLED` 断言，报：

> handshake never completed on: handshake:out. The DUT did not accept the stimulus...

而事实是握手**完成了**，坏的是载荷。测试确实红了（这一点没错），但**报错的
原因错了** —— 排错的人会去查 ready 为什么不拉高，而真正该查的是数据通路。
把 `UNVERIFIED` 的断言排在 `STALLED` 之前，错误信息才指向真正的原因。

## 判据必须与 SV 层一字不差（第一次我又走偏了）

我第一版写成 `assert not UNVERIFIED`（任何一个 X 都失败）。结果
`gen_dut`（四接口 DUT，`mem` 存储体确实未初始化）在两个层里又分歧了：

- SV 层：`checks=3 unverified=1 errs=0` → **DONE**（部分覆盖，带告警）；
- cocotb：**FAIL**（任何一个 X 都失败）。

**修一层不一致，引入了另一种不一致。** 根因是我没回去抄 SV 层的判据，而是
凭"X 就该失败"的直觉写了一个更严格的规则。

SV 层的规则是：

```systemverilog
if (checks == 0 && unverified > 0) $fatal(1);
```

即 **只有"整轮一个确定值都没核对到"才算失败**；部分接口载荷未定义只追加
告警（`unverified` 计数在报告里可见）。

cocotb 层对齐为：

```python
_verified_n = len(transactions())
if UNVERIFIED and not _verified_n:
    raise AssertionError("... Nothing was verified: no transfer produced a "
                         "defined payload ...")
if UNVERIFIED:
    dut._log.warning("payload read back as x/z on %s - those transfer(s) are "
                     "NOT counted as verification ...")
```

实测两层一致：

| DUT | SV 层 | cocotb 层 |
|---|---|---|
| `xonly`（全 X） | `$fatal` 非 0 退出 | `AssertionError` 失败 |
| `gen_dut`（部分 X） | `DONE unverified=1` | PASS + warning |
| `coco1`（全确定） | DONE | PASS |
| `coco3`（DUT 卡死） | 失败 | `STALLED` 失败 |

## 顺带挖出：多时钟域释复位只等了一个域

对齐判据的过程中 `coco2`（`axis_master`：aclk 域 + pclk 域）从 **PASS 变 FAIL**，
报 `UNVERIFIED handshake:default`。但那个 DUT 完全正常 —— 我写了独立 iverilog
探针确认，pclk 第一个沿就读到确定的 `wid=0000`。

看生成物：

```python
_set(dut, "aresetn", 0)   # assert
_set(dut, "presetn", 0)
await _tick(dut, 'aclk', cycles)     # 复位期间只等第一个时钟域
_set(dut, "aresetn", 1)   # release
_set(dut, "presetn", 1)
await _tick(dut, 'aclk', 2)          # ← 释复位后也只等 aclk
```

`presetn` 属于 `pclk` 域，但释复位后只等了 `aclk`。于是 `pclk` 域的第一次采样
发生在 `presetn` 还没被采到的时候，读到复位值 `x` —— 与 218 缺陷 1（sink 预热
不足）是同一形态：**采样早于被采样信号的稳定时刻**。

修法：释复位后等**每一个**时钟域：

```python
if len(clocks) > 1:
    for ck in clocks:
        out.append(f"    await _tick(dut, {ck!r}, 2)")
```

**为什么不是"多等一拍"**：谁先跑取决于 cocotb 调度与两个域的周期比，只等一个
域相当于赌它是周期最短的那个；换一个周期比就复发。所以要按域的数量循环。

## 测试与反假通过

新增两条，都在 `test_cocotb_harness.py`：

1. `test_x_payload_is_a_failure_not_a_recorded_transfer` —— 用 `xonly.sv`，
   断言退出码非 0 **且**归因是 "payload read back as x/z" **且**
   **不得**出现 "handshake never completed"（防归因错误）。
2. `test_multi_clock_reset_release_waits_every_domain` —— 静态断言生成物里
   `aclk` 与 `pclk` 两个域都出现 `await _tick(..., 2)`，再动态跑一遍要求 PASS。

两轮注入均确认变红后复原变绿：

- 注入 `_get_opt` 返回 `0`（还原旧行为）→ 测试 1 红；
- 注入 `if False:` 跳过"等所有域" → 测试 2 红。

## 沉淀

1. **修完一层必须问"另一层呢"。** 211 记的对称性清单（输入/输出、compare/golden、
   驱动/监视、expect/actual）这轮再加一项：**同一功能的多层实现**（SV harness
   / cocotb / 未来的 DPI 层）。两层对"什么算通过"给出不同答案，比任何一层单独
   出错都更难排查，因为使用者会挑自己愿意相信的那个结论。
2. **对齐判据要抄规则，不要凭直觉重写。** 我第一次写 `assert not UNVERIFIED`
   就是凭"X 就该失败"的直觉，结果把一个部分覆盖的合法场景判死，反而制造了新的
   层间不一致。正确做法是回 SV 层把 `checks == 0 && unverified > 0` 那条规则
   逐字读懂，再翻译。
3. **容错默认值的适用面要按语义分，不能按"方便"分。** `_get()` 的 `default=0`
   对控制信号是合理容错，对载荷是信息销毁。同一个 helper 被两处不同语义复用
   时，必须拆开（`_get` / `_get_opt`）。
4. **失败的错误信息也是缺陷的一部分。** 红是对的，但报"handshake never
   completed"会把排查引向完全错误的方向。断言顺序（UNVERIFIED 先于 STALLED）
   决定了报错是否指向真正的原因。

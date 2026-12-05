# 246 · `parse_vcd_traces` 把模块参数当成信号捕获（审计 P2，已修）

## 来源：审计 P2「切面录制回放」的采样层走查

245 确认 `trace_replay` 对**带参数 DUT** 的 `rec["signals"]` 为空、
`compare_replay_observed` 返回 `checked=0, ok=True`（假通过）。
本轮定位到**最上游的根因**并修好。

## 根因：`$dumpvars(0, tb)` 会把参数也 dump 进 VCD

```verilog
$dumpvars(0, tb);   // dump 整个层次，包括参数
```

VCD 里参数的类型是 **`parameter`**，与信号的 `wire`/`reg` 不同：

```verilog
$var parameter 32 ) STEP $end
$var parameter 32 * WIDTH $end
$var reg 8 + r [7:0] $end
```

而 `parse_vcd_traces` 的捕获循环**没有过滤 `parameter` 类型**，把它们当成
信号捕获。参数是**编译期常量**（整次仿真值不变），把它们当信号会导致：

| 后果 | 实测 |
|---|---|
| **污染时钟识别** | `find_clock_edges` 在参数里找从不翻转的"时钟"，`edges` 从 8 个掉到 **3 个** |
| **污染采样** | `sample_at_edges` 给参数也采一份值，`rec["signals"]` 混进 `STEP`/`WIDTH` |
| **连锁假通过** | `compare_replay_observed` 返回 `checked=0, ok=True` |

## 修法

捕获循环里跳过 `parameter` 类型：

```python
for cand_full, cand_w, cand_v in decls:
    if not _in_scope(cand_full, scope, want):
        continue
    # **跳过 `parameter` 类型**：参数是编译期常量，整次仿真值不变，
    # 把它们当信号捕获会污染时钟识别（edges 8 -> 3）与采样。
    if cand_v == "parameter":
        continue
    ...
```

`SignalTrace.var_type` 早已记录了 VCD 的 `$var` 类型（`wire`/`reg`/
`parameter`），**只是没被用来过滤** —— 这是一个"数据已在、判据未接"的缺口。

## 验证

| 项 | 修前 | 修后 |
|---|---|---|
| `edges` 数量 | **3**（被污染） | **8**（恢复） |
| 参数混入 signals | `STEP`/`WIDTH` | 无 |
| 真实信号 | 丢失部分 | 7 个全在 |
| `dout` 采样 | 空 | 正常 |

新增 `test_parameters_are_not_captured_as_signals`，四条断言：

1. 参数（`STEP`/`WIDTH`）不得混入 `cap.signals`；
2. 真实信号 7 个一个不能少；
3. `edges` 数量恢复正常（8 个）；
4. `dout` 采样值正常（不全为 `x`）。

**注入验证**：把 `cand_v` 强制改成 `"wire"`（让参数混入）→ 测试立刻红；
复原 → 绿。

## 沉淀

1. **"数据已在、判据未接"是最容易漏的缺口。** `var_type` 早就在
   `SignalTrace` 里，但没人用它过滤参数。这与 229 的 struct 字段（藏在
   `width_expr` 字符串里）同族：**数据已经采集，只是没用对地方。**
2. **`$dumpvars(0, tb)` 会把参数也 dump 进 VCD。** 真实工程里模块参数会
   出现在 VCD 信号列表，解析器若不区分参数与信号就会把编译期常量当运行期
   信号 —— 时钟识别/采样/比对全线受影响。
3. **`edges` 数量异常是最早的信号。** 8 个只剩 3 个，最容易发现、不需理解
   内部逻辑。**早期发现数量异常就要停下查根因**，而不是继续在错误的 edges
   上做后续分析。
4. **有效注入 vs 无效注入。** 第一版注入写成 `if False:` 导致缩进错误
   （收集失败），那不是有效注入。改成 `cand_v = "wire"`（语法正确、语义
   改变）才真正让测试变红。

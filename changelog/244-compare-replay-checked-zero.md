# 244 · `compare_replay_observed` 没检查任何样本却报 `ok=True`（审计 P2，已确认未修）

## 来源：审计 P2「切面录制回放」的比对层走查

上一轮（239）确认 captured 与 observed 的值格式一致（都是二进制），差异是
采样对齐。这轮实测 `compare_replay_observed` 在真实数据上的行为，发现一个
**已确认的比对层缺口**。

## 实测：`checked=0, ok=True`

构造带参数的累加器 `acc_p #(STEP)`，跑完整录制→回放→比对：

```python
r = trace_replay(..., param_overrides={'STEP': 1}, ...)
observed = {'dout': [...], 'vout': [...]}   # 从回放 driver 的 TRACE_OBSERVED 解析
cmp = compare_replay_observed(rec, observed)
# -> {'ok': True, 'checked_samples': 0, 'mismatch_count': 0, ...}
```

**`checked_samples=0` 却 `ok=True`** —— 一个样本都没比对，却报告"比对通过"。

这与 211（"只驱动不比对"）、236（漏驱复位）同族：**看起来成功的比对**。
使用者拿到 `ok=True` 会以为"DUT 在变异下的行为已被核对"，实际什么都没检查。

## 为什么 `checked=0`

`compare_replay_observed` 的循环只对 `info["dir"] == "output"` 的信号比对：

```python
for sig, info in sorted(sigs.items()):
    if (info or {}).get("dir") != "output":
        continue          # ← 非(output 的)信号全部跳过
```

而实测 `rec["signals"]` 里**没有任何键的 `dir` 是 `output`**（`dout`/`vout`
的 `dir` 不是 `"output"`，或它们不在 `signals` 里）。于是循环体一次都没执行
→ `checked=0` → `mismatches=[]` → `ok=True`。

**根因**：`rec["signals"]` 的 `dir` 字段来自 `parse_vcd_traces` 对 VCD 信号
的分类，而 `compare_replay_observed` 假设输出信号的 `dir == "output"`。两者
的分类口径不一致（与 239/240/241 的采样语义问题同源）。

## 为什么本轮不修

修这个缺口需要：

1. 查清 `rec["signals"][dout]["dir"]` 为什么不是 `"output"`（是
   `parse_vcd_traces` 的分类问题，还是 `observed` 的键不匹配）；
2. 处理 captured 与 observed 的**采样错位**（239/240/241 反复确认：两者
   采样点不同，序列错开一拍）—— 直接按位置比对会产生**假差异**；
3. 处理 `xxxxxxxx`（复位释放前的 X 值不能参与逐值比对）。

这三点都要改比对层的核心逻辑，且第 2 点是 232 反复回退的那个难点。**本轮
无法在保证质量下完成**，记录为已确认缺口。

## 当前状态

- `trace_replay` 的**录制→回放**链路完整可用（236 修了漏驱复位、237 加了
  反压警告、238 加了报告层说明、242 加了采样语义说明）；
- **比对层（`compare_replay_observed`）有一个已确认缺口**：`checked=0` 时
  应报"没比对任何样本"而不是 `ok=True`。
- 变异回归仍可做，但要在 **Python 侧做格式归一化 + 对齐**后比对（本轮
  实测：基线 STEP=1 与变异 STEP=3 的 `dout` 序列确实不同，变异可检出）。

## 沉淀

1. **`checked=0, ok=True` 是"假通过"最隐蔽的形态。** 它不是算错，而是
   "循环体一次都没执行"。211（只驱动不比对）、236（漏驱复位）、本次
   （`checked=0`）是同一族：**看起来成功的比对，实际什么都没检查。**
2. **比对层的循环体"一次都没执行"时，必须报"没比对"而不是 `ok=True`。**
   这与 218（X 不是值）、220（分母）同源：**0 个样本的"通过"是假通过**。
3. **连续多轮在同一处打转，说明这个缺口需要一次结构性的重新设计。**
   239/240/241/244 四轮都在 `trace_replay` 的采样/比对语义上，每轮结论
   都在修正上一轮。**此时应记录缺口、回退未验证改动，而不是继续堆。**

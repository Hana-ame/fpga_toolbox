# 231 · 配置时序：`cfg_seq` 让多模式设计跑完所有分支

## 来源：上一轮结尾点名的配置时序缺口

实测确认两个限制叠加，导致"先配 A 生效、再改写 B"无法表达：

1. **`cfg_values` 是静态单值**：每个 cfg 口只被赋值一次并保持到底。
   多模式设计只测一种模式，其它分支永远测不到。
2. **`phases` 按接口粒度编排且拒绝同一接口出现两次**：
   ```
   interface 'ctrl_status:default' is driven by BOTH phase #0 ('config')
   and phase #1 ('run'). The generated harness would call the same
   drive_* task twice ...
   ```
   这个拒绝本身是对的（第二次会覆盖寄存器），但它也意味着**不能用
   `phases` 来做配置时序**。

## 为什么这是 P0 第二条的核心

审计原文：

> 只覆盖 AXI4-Lite 寄存器模型，**不支持「先配寄存器、再灌数据流、同时
> 响应下游反压」的跨接口协同序列**。

LLM 分解出多个分段后，最常见的需求是"同一个配置口在测试中途被改写"——
多模式/多状态设计要依次跑完所有分支。没有这个能力，LLM 只能生成"一个
模式一个 harness"，重复生成 N 份几乎相同的代码。

## 修法：新增 `cfg_seq` 有序配置步骤

```python
cfg_seq=[
  {"name": "mode0", "set": {"cfg_mode": 0}, "hold_cycles": 4},
  {"name": "mode1", "set": {"cfg_mode": 1}, "hold_cycles": 4},
  {"name": "mode2", "set": {"cfg_mode": 2}, "hold_cycles": 4},
]
```

生成物（cfg 驱动 task 内按序展开）：

```systemverilog
// step 0: mode0
h_cfg_mode <= 0;
repeat (4) @(posedge clk);
// step 1: mode1
h_cfg_mode <= 1;
repeat (4) @(posedge clk);
// step 2: mode2
h_cfg_mode <= 2;
repeat (4) @(posedge clk);
```

最后一步的值**保持到底**（与 `cfg_values` 语义一致）。序列里没碰到的
cfg 口仍保活 `1'b1`（不能因调用方只关心 `cfg_mode` 就让其它口悬空）。

## 校验：非法步骤必须整体失败

那一步等于没配 → harness 照常 `errs=0`，而调用方以为该模式被测过（假通过）：

| 错误 | 拦住它 |
|---|---|
| 端口不存在 | `cfg_nosuch` → 失败 |
| `set` 为空 | 失败（该步什么都不做却消耗时钟） |
| `set` 不是对象 | 失败 |
| 值为负 / 超位宽 | 失败（拦住静默截断） |

## 验证

新增两条测试：

1. `test_cfg_seq_drives_configuration_sequence`：
   - `cfg_seq` 三步按序展开成 `h_cfg_mode <= 0/1/2`；
   - 每步之间有 `repeat (4) @(posedge clk)`；
   - **反向断言**：静态 `cfg_values` 仍只赋值一次（防两机制互相覆盖）；
   - 真跑一遍确认 `exit 0`。
2. `test_cfg_seq_rejects_bad_steps`：五类非法步骤逐个断言失败且错误信息
   含具体原因。

**注入验证**：把 `hold_cycles` 的生成关掉 → 测试立刻红（步骤间没有时钟间隔）；
复原 → 绿。

## 沉淀

1. **"改写同一个寄存器多次"和"多接口各驱动一次"是两种不同的时序需求。**
   `phases` 解决后者，`cfg_seq` 解决前者。硬用 `phases` 承载配置时序必然
   撞上"同接口出现两次被拒绝"—— 因为那个拒绝本身是**为了防覆盖**而设的，
   而配置时序恰恰需要的就是改写。
2. **静态配置参数会系统性限制可测分支数。** 一个"只接受单值"的配置入参，
   会让多模式设计的覆盖率**上限被固定在 1/N**，而所有报告仍显示通过。
   这与 218/220 的假通过同族，但形态更隐蔽（不是"漏验"，而是"没机会验"）。
3. **新机制要与旧机制互斥并说明优先级。** `cfg_seq` 与 `cfg_values` 同时给时
   `cfg_seq` 优先（否则两处都驱动同一个口会产生多驱动）。schema 描述里写明。

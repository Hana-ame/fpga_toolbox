# 236 · 回放 driver 漏驱复位 → 全程 X 无告警（审计 P2）

## 来源：审计 P2「切面录制回放」实测走查

审计原文：分段测试最实用的夹具能力是**切面波形录制与回放**（从顶层仿真录下
某子模块边界的输入/输出序列，在独立沙箱里重放并注入随机反压/变异）。

这轮构造了一个带复位的累加器实测 `trace_replay` 的完整闭环：

```verilog
module acc (input logic clk, input logic rst_n,
  input logic [7:0] din, input logic vin,
  output logic [7:0] dout, output logic vout);
  logic [7:0] r;
  always_ff @(posedge clk) if (!rst_n) r <= 0;
  else if (vin) r <= r + din;   // 累加
  assign dout = r;
endmodule
```

激励：复位后依次灌 `din=3`、`din=5`（`vin=1`），期望 `dout` 序列
`0 → 3 → 8 → 8`。

## 实测：两种调用方式，一个对一个错

| 调用方式 | 回放出的 `dout` 序列 | 结论 |
|---|---|---|
| **自动识别**（不传 `inputs`） | `0 → 3 → 8 → 8` | ✅ 正确 |
| **显式** `inputs=['din','vin']` | **8 个 `xxxxxxxx`** | ✗ 全程 X |

显式传 `inputs` 漏列 `rst_n` 时，driver **不驱 rst_n** → 悬空成 `x` → DUT
所有寄存器永远是 `x` → 回放结果全废。

而这比"少驱一个输入"严重得多：**复放结果看起来是合法波形，实际完全无效**。
使用者会以为是 DUT 行为变了（假差异）或 golden 模型错了——排查方向全错。

修前工具只报一条 **与 rst 无关** 的 W117（"no OUTPUT signals matched"），
对漏驱复位只字未提。

## 根因：两层叠加

### 1. 显式 `inputs` 分支构造的 `dirs` 不含 rst_n

```python
if inputs or outputs:
    for i in (inputs or []):
        dirs[i.split(".")[-1]] = "input"   # 只有 din / vin
```

我第一版检测基于 `dirs`，自然看不到 `rst_n` —— 它根本不在里面。

### 2. 修完后又触发误报

从完整模块端口重新取复位名单后，自动识别路径**误报** W118。根因是键形式：

- `dirs` 的键是**端口名** `rst_n`
- `ins` 的键是 **VCD 全路径** `tb.d.rst_n`

用 `pt not in ins` 比较时 `rst_n` 永远不在 `ins` 里 → 被误判成"未驱动"。

修法：用 **basename** 比较（`str(s).split(".")[-1].lower()`），两边的键形式
才能对上。

### 3. 只在显式 `inputs` 分支才补查

自动识别路径的 `dirs` 已含全部 input 端口（`rst_n` 在里面且会被驱动），
补查会误报。所以补查要限定在**显式 `inputs` 分支**。

## 验证

| 场景 | W118 |
|---|---|
| 显式 `inputs=['din','vin']`（漏 rst_n） | **触发**，且点名 `rst_n` |
| 自动识别（不传 inputs，rst_n 会被驱动） | **不触发** |

新增 `test_w118_fires_when_explicit_inputs_omit_reset`，两条独立断言
（触发 / 防误报），**注入禁用 W118 → 测试立刻红**，复原 → 绿。

## 沉淀

1. **漏驱复位是回放最致命的失效，且症状极具欺骗性。** 全 X 的波形看起来
   "合法"，使用者会以为是 DUT 变了或 golden 错了，排查方向全错。
2. **同一个值在两处以不同形式出现（全路径 vs basename）是键比较的经典坑。**
   与 227 的 `""` / `"default"`、235 的 `sub.DW` / `DW` 同族。**比较前先把
   两边归一化到同一形式。**
3. **自动识别与显式指定两条路径要分别测。** 修完一条路径不等于另一条也对
   —— 本轮自动路径的误报就是补查逻辑没限定分支导致的。
4. **告警要点名具体端口。** 只说"有复位没驱"不够，必须说 `rst_n`，否则
   使用者还是要回 RTL 里找。

# 178 — 实例参数传播 + 端口→时钟域映射

**用户审计第二部分第三条。**

审计原文：「缺少**实例参数传播**与**端口-时钟域-控制依赖**结构化视图：
同一子模块在不同父模块里可能以不同参数（DATA_W、CH_NUM）例化；目前
`extract_interfaces` 只看模块声明的默认参数，不结合父级例化覆盖值。LLM 做
接口分解时，还需要知道每个端口归属哪个时钟域、哪些控制寄存器/输入口影响
数据通路行为。」

## 缺口一：实例参数

`index_repo` 的 `parameters` 只记模块声明处的**默认值**。实测：

```systemverilog
module child #(parameter int DATA_W = 8, parameter int CH_NUM = 1) (...);

module parent (...);
  child #(.DATA_W(64), .CH_NUM(4)) u_big (.clk(pclk), .din(pdata), .dout());
endmodule
```

索引给出 `child.parameters = {DATA_W: 8, CH_NUM: 1}` —— 父模块里明明覆盖成
`64`/`4`，而**没有任何地方记录这件事**。按默认值 `8` 算位宽，生成的激励
位宽全错，而所有中间步骤都报成功。

**实现**：`_parse_param_override` + `_find_instantiation_params`，从例化的
`#(...)` 块里按顶层逗号切分、逐项解析 `.<NAME>(<expr>)`。新增返回字段：

```json
"instantiation_params": {
  "child": [{"instance": "u_big", "params": {"DATA_W": 64, "CH_NUM": 4}}]
}
```

三条刻意的处理：

1. **每实例一条**。同一子模块多次例化且参数不同时（`u_big` 64 位 /
   `u_small` 32 位 / `u_min` 16 位），逐个记录 —— 只留一份会把不同硬件混成
   一个。
2. **表达式求不出时保留原文**。`#(.DATA_W(TYPES_PKG_W * 2))` 解析不出常量
   是常态。填 0 会让下游以为位宽是 0；丢弃会让下游以为"没覆盖、用默认值"
   —— 两种都是错的。保留 `"TYPES_PKG_W * 2"` 至少让调用方知道"这个参数被
   覆盖了，值需要查宏"。
3. **位置式例化 `#(64, 4)` 显式标记** `__positional__`。没有名字就无法归属
   到具体参数（真实模块的参数顺序要看声明），猜顺序比不猜更糟。

## 缺口二：端口→时钟域

扁平端口列表不告诉 LLM 哪个端口在哪个时钟沿上被采样。搞错时钟域的表现是
"激励看起来驱动了、仿真也不报错，但数据根本没进寄存器" —— 最难排查的一类。

**实现**：`_clock_domain_map`，按**证据强度递减**判定：

| 判据 | confidence |
|---|---|
| 端口被某个 `always_ff @(posedge <clk>)` 块引用 | `high` |
| 端口名 token 含时钟名前缀（`aclk` → `a*`） | `low` |
| 无任何证据 | `none` → `domain: "unknown"` |

每条带 `evidence`（可核对）与 `gated_by`（控制依赖）。实测双域设计：

```
adata    -> aclk  conf=high  gated=['avalid']
avalid   -> aclk  conf=high  gated=[]
aready   -> aclk  conf=high  gated=['avalid']
cfg_data -> pclk  conf=high  gated=['cfg_en']
pstatus  -> pclk  conf=high  gated=[]
presetn  -> pclk  conf=high  gated=[]   also_in=['pclk']
```

`gated_by` 直接回应审计的「哪些控制寄存器/输入口影响数据通路行为」：漏了
`cfg_en`，`cfg_data` 看起来驱动了但根本进不了寄存器。

### 无证据时显式 unknown，绝不猜

纯 `assign` 设计（没有 `always` 块）里，所有端口都报 `domain: "unknown"` +
`confidence: "none"` + 说明为什么无法判断。**归到错的时钟域比报 unknown 更
危险**：生成的激励看起来对、实际在错的域上驱动，而组合直通能让仿真"通过"。

### 复位不算门控条件

第一版把 `aresetn`/`presetn` 也列进 `gated_by`（因为它们出现在
`if (!aresetn) ... else if (avalid) ...` 里）。这会让真正的使能信号
（`avalid`/`cfg_en`）被复位噪声掩盖 —— LLM 看到 `gated_by=[aresetn, avalid]`
无法判断哪个是它要驱动的。修法：复位/时钟名从门控条件里剔除，它们属于
"全局前提"而不是端口特有的门控。

### 跨块引用记录为 CDC 线索

同一端口被不同时钟域的 `always` 块引用时，追加到 `also_in`。这通常是 CDC
路径（真实多域采样需要同步器）或是复位这类全局信号 —— 记下来，LLM 才知道
这条路径要特别处理。

## 新增 `tests/test_param_and_domain.py`（7 个用例）

| # | 守住的不变量 |
|---|---|
| 1 | 实例参数覆盖被记录（`DATA_W: 64` vs 默认 `8`） |
| 2 | 同子模块多实例不同参数各自记录 |
| 3 | 不可求值表达式保留原文（不填 0、不丢弃） |
| 4 | 时钟域来自 `always` 块（`high` confidence） |
| 5 | `gated_by` 暴露控制依赖，且复位不算门控 |
| 6 | 纯组合设计必须显式 `unknown`，不猜 |
| 7 | 跨块引用的 `also_in` 去重正确 |

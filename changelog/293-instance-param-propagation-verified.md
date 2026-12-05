# 293 · 核实审计二.3「实例参数传播」已修

## 来源：审计二.3「缺少实例参数传播」

审计原文：

> 同一子模块在不同父模块里可能以不同参数（DATA_W、CH_NUM）例化；目前
> extract_interfaces 只看模块声明的默认参数，不结合父级例化覆盖值。

## 本轮实测：参数覆盖已修

构造参数化模块 `wide_core #(DATA_W=8, CH_NUM=2)`，端口宽度由参数决定
（`data_in[DATA_W-1:0]`、`ch_sel[CH_NUM-1:0]`）。三组调用 `extract_interfaces`：

| 调用 | parameters | 端口宽度（data_in/ch_sel/data_out） |
|---|---|---|
| 默认（无覆盖） | DATA_W=8, CH_NUM=2 | 8 / 2 / 8 |
| `param_overrides={DATA_W:32}` | DATA_W=32, CH_NUM=2 | **32** / 2 / **32** ✅ |
| `param_overrides={wide_core.DATA_W:64, CH_NUM:4}` | DATA_W=64, CH_NUM=4 | **64** / **4** / **64** ✅ |

每组都回显 `applied_param_overrides`（如 `{'DATA_W': 64, 'CH_NUM': 4}`），
让调用方知道覆盖是否生效。

**端口宽度随父级例化覆盖值变化**——不再是模块声明的默认值。

## 关键能力

### 1. 支持父级例化的 `子模块.参数名` 形式

`index_repo` 输出的 `instantiation_params` 键是
`{子模块: [{instance, params}]}`，调用方摊平成 `wide_core.DATA_W=64` 传入。
`_apply_param_overrides` 同时支持裸 `DATA_W` 与带前缀 `wide_core.DATA_W`
（后者是审计二.3 的典型用法）。

### 2. 未知参数名被剔除（防止生成物编译失败）

只接受模块**声明过**的参数。传入不存在的参数名时在写入前就跳过，并回显
`applied_param_overrides._unknown_param_overrides_` 列出未接受的名字——
避免 `emit_harness` 生成 `#(.NOSUCHPARAM(val))` 导致编译失败。

### 3. slang 后端位宽表达式回源

slang 把 `[DATA_W-1:0]` 求值成 `logic[7:0]`（丢失符号表达式），导致覆盖
`DATA_W=64` 后宽度仍是 8。修法是从原始 RTL 源码按端口名补回符号表达式，
只在"表达式里不含参数名"时回源。

## 审计二.3 状态

| 子项 | 状态 |
|---|---|
| 结合父级例化覆盖值 | ✅ 已修（DATA_W 8→32→64，端口宽度跟随） |
| 子模块.参数名 形式 | ✅ 已修（wide_core.DATA_W=64 生效） |
| 端口宽度重算 | ✅ 已修（data_in/ch_sel/data_out 全部跟随参数） |

## 沉淀

1. **参数覆盖要重算端口宽度，不只是更新 parameters 字典。** 旧 slang 后端
   只更新 parameters、端口宽度仍是旧值——因为丢了符号位宽表达式。
2. **带模块名前缀的参数键是真实需求。** `instantiation_params` 天然是
   `{子模块: params}` 结构，摊平后键带前缀，只认裸名会把典型用法判成未知。
3. **未接受的参数要回显，不能静默丢弃。** 否则调用方以为覆盖生效了，
   实际没有——用 `_unknown_param_overrides_` 显式列出。

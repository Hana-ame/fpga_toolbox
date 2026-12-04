# 230 · packed struct 端口按字段驱动 + 字段级 `cfg_values`

## 来源：229 只做了一半

229 让 `extract_interfaces` 展开出 struct 端口的字段层级（`struct_ports[cfg].fields`）。
但字段信息**到此为止** —— `emit_harness` 仍把整个 struct 当扁平向量：

```systemverilog
logic [2:0] h_cfg;
assign h_cfg = 3'b0;  // unmodeled input
```

LLM 无法单独配置 `.en` 或 `.mode`。字段已经"看见"了却用不上，等于只做了
诊断、没做激励。

## 顺带挖出一个位宽越界 bug

实现字段切片时立刻撞到：

```
logic [2:0] h_cfg;              // 声明 3 位
assign h_cfg[3:1] = 3'b0;       // .mode 需要 [3:1] —— 越界！
```

根因：解析器对 `struct packed { logic en; logic [2:0] mode; }` 给出的端口
width 是 **3** —— 它把**最后一个字段的宽度**（`[2:0]` → 3）当成了整个端口
的宽度，而字段实际总和是 `en(1) + mode(3) = 4`。

而 `plan_harness` 里只有 `width <= 0` 时才用 `total_width` 回填，于是错的
3 被保留下来。修法：**字段总和才是权威位宽**。

```python
if tw > 0:                      # 不再要求 width<=0
    row["width"] = tw
```

修前 `h_cfg[3:1]` 越界（iverilog/verilator 可能报错，也可能静默产生 X）；
修后 `h_cfg` 声明为 `[3:0]`，切片不越界。

## 字段级 `cfg_values`

```python
cfg_values={"cfg.mode": 2, "cfg.en": 1}
```

点号路径精确到字段。校验在规划阶段做：

| 错误 | 后果（不拦住） |
|---|---|
| `cfg.nosuch` 字段不存在 | 静默退回保活 0，用户以为配了 |
| 值超字段位宽（3 位字段配 8） | SystemVerilog **静默截断** |

生成物：

```systemverilog
logic [3:0] h_cfg;  // packed struct (4b)
assign h_cfg[0] = 1;        // .en     <- cfg.en=1
assign h_cfg[3:1] = 2;      // .mode   <- cfg.mode=2
.cfg(h_cfg),
```

仿真 `exit: 0`，`HARNESS_DONE ... errs=0`。

## 验证

新增 `test_struct_port_fields_are_driven_individually`，四条断言：

1. 端口位宽 = 字段总和（`4`，不是解析器给的 `3`）；
2. 生成物里每个字段都有独立切片赋值（`h_cfg[0]`、`h_cfg[3:1]`）；
3. `cfg_values` 点号路径 `cfg.mode` 精确命中；
4. 非法字段名必须报错（`cfg.nosuch` → `E109` 风格失败）。

**注入验证**：把 `total_width` 回填改回条件式（还原越界 bug）→ 测试立刻红；
复原 → 绿。

45 → 51 项相关测试通过，5 层不变量全过。

## 沉淀

1. **"看见"不等于"能用"。** 229 让字段被看见（进 `struct_ports`），但这轮
   才让它被驱动。诊断与激励是两条独立的通路，做完诊断只完成一半 ——
   审计要的是"LLM 能生成激励"，不是"LLM 能看见字段"。
2. **解析器给的宽度可能是错的，字段总和更权威。** `struct packed` 的端口
   width 被算成"最后一个字段的宽"，这是解析器把**端口**当成**字段**的错位。
   当两个来源冲突时，用能推导出更细粒度结构的那个。
3. **字段切片的 lsb 要从声明顺序累计。** packed struct 的标准布局是先声明的
   字段在最低位，这个约定必须显式写出来并测试（否则切片会叠在一起）。

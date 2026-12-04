# 229 · 匿名 inline struct 端口的字段层级未展开

## 来源：按审计清单走查二.2「SV interface/struct 未展开」

审计原文：

> `slang_backend.py` 虽然识别了 InterfacePort，但没有从 slang AST 中把
> interface 内部成员信号、modport 方向以及 typedef struct packed 的字段
> 层级展开出来

这轮逐项实测审计清单上的卡点，其中两项确认**已修好**：

- **一.4 多时钟/多复位**：三个 clk（`pclk`/`aclk`/`user_clk`）与三个 rst
  全部识别，且一个真正用三个时钟域同步的设计能跑出 `done=1`、
  `checks=1`、`errs=0`。审计说"只认第一个 clk/rst"已不成立。
- **一.2 依赖闭包 / 一.1 headers basename**：`_emit_run_script` 已接受
  `extra_rtl_files` + `compile_args`；`headers` 已按相对路径索引。

而 **二.2 的 struct 部分**仍有一个真实缺口。

## 缺陷：匿名 inline struct 端口只给一个 `width_expr` 字符串

SystemVerilog 允许在端口列表里**直接**写结构体：

```verilog
module sp (input logic clk,
  input struct packed { logic en; logic [2:0] mode; } cfg,
  output logic [7:0] y);
  assign y = cfg.en ? cfg.mode : 8'd0;
endmodule
```

实测 `extract_interfaces` 修前给出：

```json
{"struct_ports": {}, "ports": [
  {"name": "cfg", "width": 3,
   "width_expr": "struct packed{logic en;logic[2:0] mode;}sp.s"}]}
```

**字段信息只剩一个字符串。** 下游 `emit_harness` 把它当成一个扁平向量驱成
`3'b0`：

```systemverilog
logic [2:0] h_cfg;
assign h_cfg = 3'b0;  // unmodeled input
```

**无法单独配置 `.en` 或 `.mode`** —— 这正是审计二.2 说的「LLM 看不到完整
字段，无法做细粒度接口拆解」。

## 为什么 typedef 写法没暴露这个缺口

`parse_struct_typedefs()` 只认 `typedef struct packed { ... } name_t;`
形式。而 struct 端口有两种写法：

| 写法 | 是否被展开 | 修前 |
|---|---|---|
| `typedef struct packed {...} cfg_t;` + `input cfg_t cfg` | 是（`struct_ports["cfg"]` 带字段） | ✓ |
| `input struct packed {...} cfg`（**匿名 inline**） | **否** | ✗ |

匿名写法没有 typedef 名，`_tname` 查表查不到，`struct_ports` 直接跳过。
真实工程里这种写法并不少（从 UVM/VIP 拷过来的端口列表常这么写），而它
恰好绕过了已经做好的 typedef 展开路径。

## 修法

### 1. 新增 `parse_anonymous_struct_ports(source)`

专门解析端口声明位置上的 `struct packed { ... } portname`，返回
`端口名 -> 字段表`。内部把"逐 token 解析 `{ ... }` 内的字段"逻辑复用，
但不要求 typedef 名。

### 2. 接入 `struct_ports`

`_anon_structs` 在规划阶段解析一次；端口查不到 typedef 时改用端口名查
匿名表，同样产出 `fields` + `total_width`。

### 3. 顺带修一个误报

反向断言抓到 `parse_anonymous_struct_ports` 把 **typedef 形式的类型名**
也误报成端口名：

```python
# typedef struct packed{...} cfg_t; module norm(input cfg_t cfg ...)
parse_anonymous_struct_ports(src)
# -> {'cfg_t': [...], 'cfg': [...]}   # cfg_t 是假的！
```

判据：闭合括号 `}` 之后的 token——**typedef 形式是 `;`**（类型名），
**端口形式是 `,` / `)`**（端口列表分隔符）。加这个区分后两种写法互不干扰。

## 验证

| 写法 | `struct_ports` | 字段 |
|---|---|---|
| 匿名 inline | `cfg: {fields:[{en,1},{mode,3}], total_width:4}` | ✓ |
| typedef | `cfg: {fields:[{en,1},{mode,3}], total_width:4}` | ✓ |

`parse_anonymous_struct_ports(typedef_src)` 不再误报 `cfg_t`。

新增 `test_anonymous_inline_struct_port_is_expanded`，三条断言：

1. 解析器直接返回 `cfg -> [en(1), mode(3)]`；
2. typedef 写法不受影响（**反向断言**，防止修成"一律按匿名处理"）；
3. 端到端 `struct_ports` 带字段与总宽。

**注入验证**：关掉 `_anon_structs = parse_anonymous_struct_ports(...)`
→ 测试立刻红；复原 → 绿。

## 沉淀

1. **"字符串里藏着结构"是结构化输出的漏洞。** `width_expr` 本该是
   `"logic[2:0]"` 这种扁平表达式，但它把整个结构体定义当字符串塞进去了。
   下游只能"看"不能"用"——这与 220 的"分母"、221 的"x 当值"同族：**某个
   字段承载的信息形态与它的语义不符**。
2. **已经写好的展开路径会掩盖未覆盖的写法。** typedef 展开早就做了，所以
   struct 展开看起来"完成了"；只有换一种等价写法才会暴露缺口。
   **换写法测同一功能**是发现这类盲区的方法。
3. **反向断言这次抓到的是解析器的瑕疵，不是测试写错。** 我加的反向断言
   复原后仍然失败，第一次以为是断言写错了——查下去发现是匿名解析器把
   typedef 的类型名误报成端口名。**反向断言比正向断言更能暴露实现的多余
   行为**。

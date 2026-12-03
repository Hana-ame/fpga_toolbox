# 171 — SV interface / struct packed 成员展开

## 缺陷：interface 端口只有一行，内部成员看不到

现代大型 SV 仓库（Ibex、CVA6、企业级设计）大量使用 interface 与 struct 打包
端口。工具此前只识别「这个端口是 `axi_lite_if.slave` 类型」，**不展开内部
成员**：

```
module dut(axi_lite_if.slave s);
->  total_ports: 1
    port_map: {}                                    <- 空
    unexpanded_sv_interfaces: [{port: s, type: axi_lite_if, modport: slave}]
    interfaces_expandable: False
```

`unexpanded_sv_interfaces` 让限制**可见**（不是静默 —— 这是缺陷 140 的成果），
但 LLM 做接口分解时看不到 `awaddr` / `wdata` / `bresp`，生成不了细粒度激励；
`emit_testbench` 也只能拒绝生成 —— **这类仓库就完全用不了**。

## 做法：展开成与扁平端口同构的 port_map

```
port_map: {
  "awaddr": "s.awaddr",  "awvalid": "s.awvalid",  "awready": "s.awready",
  "wdata":  "s.wdata",   "wstrb":   "s.wstrb",    "wvalid":  "s.wvalid",
  "wready": "s.wready",  "bresp":   "s.bresp",    "bvalid":  "s.bvalid",
  "bready": "s.bready"
}
member_signals: {
  "awaddr":  {width: 32, direction: "input",  width_expr: "[AW-1:0]"},
  "awready": {width: 1,  direction: "output"},
  "wstrb":   {width: 4,  direction: "input",  width_expr: "[DW/8-1:0]"},
  "bresp":   {width: 2,  direction: "output", width_expr: "[1:0]"}
}
```

**与扁平端口的 port_map 同构** —— 下游（TB 生成、契约校验）不需要改就能按
成员名接线。

新增 `fpga_toolbox/core/sv_iface_expand.py`：

* `parse_interface()` —— 成员、`modport` 方向、参数
* `parse_struct_typedefs()` —— `typedef struct packed {...} name_t;` 字段
* `resolve_width()` —— 位宽表达式按参数求值
* `interface_port_maps()` —— 转成可绑定结构

## 三个实现中撞到的真实问题

### ① 位宽依赖 interface 参数

```systemverilog
interface axi_lite_if #(parameter AW = 32, DW = 32) (...);
  logic [AW-1:0]   awaddr;      // 直接解析 -> width=1
  logic [DW/8-1:0] wstrb;       // 直接解析 -> width=1
```

`[AW-1:0]` 含参数名，纯数字正则匹配不了，只能给 1 bit。

**这是静默错**：32 位地址总线被当成 1 bit，下游按 1 bit 生成激励 —— 编译能
过，但激励全错。

修法：`resolve_width()` 按 `#(parameter AW = 32)` 的**默认值**求值。实测：

```
[AW-1:0]     + {AW: 32}  -> 32
[DW-1:0]     + {DW: 32}  -> 32
[DW/8-1:0]   + {DW: 32}  -> 4      <- wstrb 真的是 4 位
[AW*2-1:0]   + {AW: 8}   -> 16
[WIDTH:0]    + {WIDTH: 4}-> 5
[N-1:0]      + {}        -> 1      <- 未知参数不猜
```

安全设计：白名单字符集校验 → 标识符替换成参数值 → 带空 builtins 的 `eval`。
任何未知标识符直接返回 1，**不去猜它的值**。

### ② builtin 解析器对 package 限定类型给 `<error>`

```systemverilog
module sm(input logic clk, input types_pkg::req_t req, output logic [7:0] q);
```

端口 AST：

```
req   dir=input   width=0   width_expr='<error>'
```

builtin 解析器不认识 `types_pkg::req_t`，struct 端口因此**永远展开不了**
（第一版 `struct_ports` 恒为 `{}`）。

修法：从**原始源码**的模块头部正则提取「类型 名字」对：

```python
r"(?:input|output|inout)\s+(?:logic\s+|wire\s+|reg\s+)?"
r"([A-Za-z_][A-Za-z0-9_$]*(?:::[A-Za-z_][A-Za-z0-9_$]*)?)"
r"\s*(?:\[[^\]]*\]\s*)?([A-Za-z_][A-Za-z0-9_$]*)"
```

于是 `types_pkg::req_t req` → `{"req": "types_pkg::req_t"}` →
去掉 package 前缀 → `req_t` → 命中 struct 定义。

实测输出：

```
struct_ports: {
  "req": {struct_type: "types_pkg::req_t", direction: "input",
          fields: [{addr,32}, {len,8}, {valid,1}], total_width: 41}
}
```

### ③ 展开后 `emit_testbench` 退化成缺陷 140（最有价值的一次）

`emitters/orchestrator.py` 的旧判据是：

```python
if _sv_if and not (chosen.get("port_map") or {}):   # 有 interface 端口 **且**未展开
    return err_result(... "the bus is declared as an SV interface port" ...)
```

展开让 `port_map` 非空 → 跳过这条专门报错 → 落到下面的：

```
Cannot emit a 'apb' testbench for iface_dut: DUT is missing port(s)
psel->apb.psel, penable->apb.penable, ... Detected RTL ports: ['apb', 'clk', 'rst_n']
```

**这正是缺陷 140 要消灭的误导** —— 把「端口是 interface 类型」误述成
「DUT 漏了端口」，排查方向完全错。

修法：判据改为「端口是 SV interface 类型」即成立，**与是否展开无关**：

> 展开只是让**调用方**看到字段，不代表扁平模板能驱动 interface 端口。

修完后消息里还补上了可用信息：

> NOTE: the interface members ARE expanded in extract_interfaces (10 member
> signals under 'apb.<name>'), so you can generate the flat signal list from there.

**这个回归被既有的 `test_unexpanded_sv_interface_ports_are_reported` 当场
抓住** —— 说明那条测试是真的在守，不是摆设。

## 既有测试需要调整（而不是删掉）

`test_unexpanded_sv_interface_ports_are_reported`（缺陷 140 的回归）断言
`interfaces_expandable is False` —— 那是旧限制。现在 interface 定义就在
目标文件里，能展开了。

**没有删断言，而是改成「要么展开出 port_map、要么如实标记未展开」**：
不变的核心要求是**调用方永远能区分「已展开」与「没展开」**，不存在
「`protocol=apb` + `port_map={}` + 零诊断」那种静默状态。

## 反假绿（3 项注入，全部确认会红）

```
1. 移除 interface 展开（恢复 port_map 空）
   -> "interface 定义在同批文件里时应该能展开"
2. 位宽不求值（32 位总线变 1 位）
   -> "{'awaddr': 1, 'wdata': 1, 'wstrb': 1, ...}"（应 32/32/4）
3. emit 判据恢复「port_map 为空才报」
   -> "DUT is missing port(s) psel->apb.psel, ..."（缺陷 140 复现）
```

第 3 项注入后独立复跑确认：恢复旧判据，`emit_testbench` 立刻退化成
「DUT is missing port(s)」，测试当场抓住。

## 测试

`tests/test_sv_iface_expand.py`（5 个测试）：

1. `test_resolve_width_uses_interface_parameters` —— 7 种位宽表达式 + 未知参数不猜
2. `test_parse_interface_members_and_modport_directions` —— 成员/方向/参数
3. `test_interface_members_expand_into_port_map` —— **核心能力**，含位宽与方向断言
4. `test_struct_packed_fields_are_expanded` —— struct 字段端到端
5. `test_expansion_does_not_break_interface_port_diagnosis` —— 缺陷 140 不退化

另更新 `test_sv_parser_coverage.py` 的既有断言（见上）。

## 变更清单

- +`fpga_toolbox/core/sv_iface_expand.py`
  - `parse_interface` / `parse_struct_typedefs` / `resolve_width`
  - `interface_port_maps` / `IfaceDef` / `StructDef` / `IfaceMember`
- `fpga_toolbox/iface_extractor.py`
  - `classify_module` +`iface_defs` / `struct_defs`
  - interface 端口填 `port_map` + `member_signals`
  - 输出 +`struct_ports`
  - `tool_extract_interfaces` 收集同批文件里的 interface/struct 定义
- `fpga_toolbox/emitters/orchestrator.py`
  - interface 端口判据去掉「未展开」前提（缺陷 140 回归修复）
  - 错误消息补展开信息与 `data.port_map`
- `tests/test_sv_parser_coverage.py`：断言改为「展开 or 如实标记」
- +`tests/test_sv_iface_expand.py`（5 个测试）

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_sv_iface_expand.py` → ALL PASSED
- `test_sv_parser_coverage` / `test_iface_binding_coverage` /
  `test_protocol_emitter_coverage` / `test_vendor_stub` / `test_regression`
  → 全 PASS
- `verify_invariants.py --fast` → 5 层全 PASS

## 限制

- 只处理**具名 modport**；没有 modport 时成员方向未知（如实标记，不猜）
- struct 只展开一层（嵌套 struct 记录类型名但不递归，避免爆炸）
- 位宽表达式求不出时给 1 并保持原文本（不猜）
- 不做完整 SV 语义解析 —— 这是**结构化提取**，不是编译器

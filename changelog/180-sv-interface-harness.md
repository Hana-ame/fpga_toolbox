# 180 — SV interface 端口在 harness 里的真实驱动

**补完审计第 2 类第 2 条的后半部分。**

## 审计原文

> `core/slang_backend.py` 虽然识别了 `InterfacePort`，但没有从 slang AST 中把
> interface 内部成员信号、modport 方向以及 `typedef struct packed` 的字段层级
> 展开出来；`emitters/orchestrator.py`（第 294–308 行）遇到 SV interface 端口
> 会直接拒绝生成。现代大型 SV 仓库（如 Ibex、CVA6 及企业级设计）大量使用
> interface 与 struct 打包端口，不展开就意味着 LLM 看不到完整字段，无法做
> 细粒度接口拆解。

changelog 171 解决了「展开成员」。但**展开 ≠ 能驱动**：本 changelog 修的是
harness 这一侧 —— 拿到展开后的成员信息，真的把 interface 实例化并驱动起来。

## 实测确认的两个缺陷

### 缺陷一：同目录的 interface 定义文件不被自动发现

`extract_interfaces` 的候选文件是 `[目标文件] + staged_rtl_files +
project_ctx.rtl_files`。真实工程惯例是把 interface 放独立的 `*_if.sv`，DUT 里
只有 `apb_if.slave apb` 一行。若调用方不知道要传 `staged_rtl_files`：

```
ports: [('pclk', 'input', 1), ('presetn', 'input', 1), ('apb', 'interface', 0)]
unexpanded_sv_interfaces: [{'port': 'apb', 'interface_type': 'apb_if', 'modport': 'slave'}]
port_map: {}          ← 空
```

**用户什么都没做错** —— `apb_if.sv` 就在 DUT 旁边。

**修法**：自动扫目标文件**所在目录**的 `*.sv`/`*.v`，只收含 `interface` 或
`package` 关键字的文件。不递归、不扫全仓 —— 这是"就近可选依赖"，与 C 编译器
的当前目录 include 语义一致；扫全仓会让大工程每次提取都很贵，还可能引入
不相干的同名 interface。

修后同一 DUT：`port_map` 有 7 个成员，`unexpanded_sv_interfaces` 为空。

### 缺陷二：harness 把 interface 端口当标量连

`emit_harness` 把 `apb` 当普通端口：

```systemverilog
logic h_apb;
...
.apb(h_apb)
```

编译必然失败（DUT 要 interface 实例，给标量不匹配）。更糟的是**成员路径被当成
端口名**：标准总线的 `port_map` 值是 `apb.psel` 形式，于是生成

```systemverilog
logic h_apb.paddr;   // 点号不是合法标识符
```

实测报 `syntax error / Syntax error in variable list`。

## 实现

`PortBinding` 新增 `how="sv_interface"` 与 `sv_interface` 元数据字段，渲染时：

1. **实例化 interface**：`apb_if h_apb_if();`，DUT 例化处 `.apb(h_apb_if)`；
2. **按 modport 方向驱动**：`_dut_facing_request_members()` 用协议表判定
   哪些 canonical 成员归 harness 驱动（APB 的 `psel`/`penable`/`pwrite`/
   `paddr`/`pwdata`/`pstrb`），响应侧（`prdata`/`pready`/`pslverr`）由 DUT
   驱动、harness 只读；
3. **成员名用展开得到的真实名**，不用 canonical 名（`port_map` 已经给出
   `apb.psel` → `psel`）；
4. **强制 verilator 后端**，并把原因写进 `W120` 诊断。

## 三个只有真编译才暴露的缺陷

1. **`logic h_apb.paddr;`** —— 把 `<port>.<member>` 当端口名。修法：interface
   类型端口的 `port_map` 只登记 `<port>` 本身，成员交给 sv_interface 分支。
2. **`'drive_apb_apb' has already been declared`** —— 同一协议的标准版与
   interface 版各生成一个同名 task。修法：有 sv_interface 版本时跳过标准版。
3. **`Can't find definition of variable: 'h_psel'`** —— 驱动代码写 `h_psel`，
   而 interface 模式下成员在 `h_apb_if.psel`。修法：`_sig()` 按
   `plan.bindings` 反查该成员属于哪个 interface。

## Icarus 不支持 modport 端口声明（硬约束）

实测两种工具链对同一份源码：

| 工具 | 结果 |
|---|---|
| `iverilog -g2012` | `dut_svif.sv:4: syntax error` / `Errors in port declarations` |
| `verilator --lint-only` | 通过（仅 timescale 警告） |

所以含 SV interface 端口时 `emit_harness` **在生成期就把后端切到 verilator**，
并把原因写进 `W120`。这不是偏好，是能不能跑的问题。

## 实证

```
$ bash run_dut_svif_harness.sh
...
g++ ... -o Vtb_dut_svif_harness
HARNESS_DONE module=dut_svif checks=0 errs=0
```

生成物关键行：

```systemverilog
  apb_if h_apb_if();
  dut_svif dut (
    .pclk(pclk), .presetn(presetn),
    .apb(h_apb_if)
  );
  task automatic drive_apb_apb();
    h_apb_if.paddr  <= '0;
    h_apb_if.psel   <= 1'b1;
    h_apb_if.penable<= 1'b1;
```

## 新增测试

`tests/test_multi_port_harness.py::test_sv_interface_port_is_instantiated_and_driven`
（5 个断言，逐个守住上面三个编译缺陷 + 后端切换 + 诊断披露）：

1. interface 必须被**实例化**（`apb_if h_apb_if();`）并接入 DUT；
2. 不能出现 `logic h_apb.` 这种非法标识符；
3. 驱动必须写 `h_apb_if.psel`（不是 `h_psel`）；
4. 同协议不能生成两个同名 task；
5. 后端必须切 verilator，且切换原因在诊断里。

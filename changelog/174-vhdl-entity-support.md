# 174 — VHDL entity 支持（审计第 3 条：厂商原语 / 加密 IP / VHDL 无法打桩）

**用户审计第 3 条工程难点。** 此前整个后端**完全不认 VHDL**：
`RTL_EXTS = {".v", ".sv", ".vh", ".svh"}` 里没有任何 VHDL 扩展名。

## 这造成了一条完整的具体误导链

真实 FPGA 工程里 IP 常以 VHDL 交付（Xilinx/Intel 老 IP、第三方编码器、加密
件）。旧行为对一个"Verilog 顶层例化 VHDL entity"的工程是这样反应的：

| 步骤 | 旧行为 | 实际事实 |
|---|---|---|
| `index_repo` | `total_rtl_files: 1` | 仓库里还有 `fifo_ctrl.vhd` |
| `unresolved_instantiations` | `{"top": ["fifo_ctrl"]}` | `fifo_ctrl` 就在 `.vhd` 里 |
| `resolve_deps` | `W102 ... has no definition in this repo` + `closure_is_complete=False` | 是完整合法依赖 |
| 用户据此行动 | 去"补一个不存在的文件" | 完全错路 |

## 实现

新增 `fpga_toolbox/vhdl_parser.py`——**刻意保守**的最小解析器，只做依赖闭包
需要的那点事，不做完整 VHDL 前端：

1. `entity <name> is ... end entity;` —— 让闭包认得这个名字；
2. `generic (...)` / `port (...)` —— 名字、方向、位宽，供打桩用；
3. `architecture <arch> of <entity>` —— 确认 entity 真的被实现。

**明确不做**：signal 赋值、process、component 例化、package/function、
generic map 实际值求值。解析不出就返回 `width=0` + warnings，**绝不猜** ——
猜错的端口方向会让生成的桩与真实 IP 冲突。

### 位宽解析

| VHDL 类型 | 位宽 |
|---|---|
| `std_logic` / `bit` / `std_ulogic` | 1 |
| `std_logic_vector(7 downto 0)` | 8 |
| `std_logic_vector(WIDTH-1 downto 0)` + `generic(WIDTH:=32)` | 32 |
| `std_logic_vector(0 to 7)`（ascending） | 8 |
| `integer` | 32 |
| 含属性/函数调用（`foo'length`、`to_integer(...)`） | 0（未知，不猜） |

## 踩到并修掉的真实缺陷

1. **VHDL 标识符不区分大小写，我却按大小写敏感存键。**
   `generic (WIDTH : integer := 32)` 与
   `din : in std_logic_vector(width-1 downto 0)` 是**同一个** generic。
   大小写敏感存键导致 `din`/`dout` 明明有 generic 默认值却都解析成
   `width=0`。generic 键统一小写后修复。这条只在真跑解析器时才暴露。
2. **`_ctx_warnings` 收集了却从不放进返回体**（与 changelog 173 的
   `multi_clock_notes` 完全同型的缺陷，两处一起补）。后端从 verilator
   切到 iverilog 这件事若不说，用户看到 `ok=True` 会以为照常能跑。
3. **桩的 banner 在撒谎**：从 VHDL entity 生成的桩仍印着
   "not defined in this repository" 和 "inferred from the instantiation
   site"。前者是假话（entity 就在 `fifo_ctrl.vhd` 里），后者也是假话
   （方向/位宽来自 entity 声明，是权威事实）。技术上生成对了、文字上撒谎，
   比不生成更坏 —— 用户会去补一个不存在的文件、或怀疑端口方向。
   拆成 `STUB_BANNER` / `STUB_BANNER_FROM_VHDL` 两份，按
   `StubModule.provenance` 选择。

## Verilator 不支持 VHDL —— 真实硬约束

实测 Verilator 5.020：

```
%Error-UNSUPPORTED: fifo_ctrl.vhd:1:1: Unsupported: Verilog 2001-config
reserved word not implemented: 'library'
```

而 `iverilog -g2012` 能编译混合语言设计并仿真出正确结果：

```
$ iverilog -g2012 -o mix.vvp tb_top.sv top.sv fifo_ctrl.vhd && vvp mix.vvp
dout=0000cafe full=0
MIXED_LANG_PASS
```

所以闭包含 `.vhd` 时，`emit_testbench` **在生成期就把后端切到 iverilog**
并写入 `warnings` 说明原因，而不是产出一份注定编译失败、却看起来"生成
成功"的 verilator 脚本。

## 端到端实证

APB 从机顶层例化 VHDL `fifo_ctrl`：

```
$ bash run_top_apb_vhdl_apb.sh
== sim: apb (top=tb_top_apb_vhdl_apb, iverilog -g2012) ==
```

编译行确实带上 VHDL：

```
run_one apb tb_top_apb_vhdl_apb  .../fifo_ctrl.vhd .../top_apb_vhdl.sv .../tb_....sv
```

## 回归

新增 `tests/test_vhdl_support.py`（**13 个用例**）：

| # | 守住的不变量 |
|---|---|
| 1 | entity 名/方向/一行多端口声明（`clk, rst_n : in std_logic;` 是两个端口） |
| 2 | generic 推导位宽 + **大小写不敏感**；求不出返回 0 不猜 |
| 3 | `index_repo` 扫到 VHDL，且不把有定义的 entity 报成缺失 |
| 4 | `resolve_deps` 把 `.vhd` 放进 `all_files`（只让 unresolved 变空不够） |
| 5 | 闭包含 VHDL 时换 iverilog 后端并说明原因 |
| 6 | 端到端混合语言真跑（编译 + 仿真出正确值） |
| 7 | 只有 entity 没有 architecture 必须告警 |
| 8 | 一个文件多个 entity |
| 9 | 注释掉的端口不能当真实端口 |
| 10 | 与 `parse_sv_file` 对齐的形状（供 `vendor_stub` 消费） |
| 11 | VHDL 桩用 entity 声明（方向/位宽权威）+ banner 不许撒谎 |
| 12 | 反推来的桩仍用旧 banner（两种来源说法不能混） |
| 13 | 位宽未知时桩必须告警（不静默出 0 位宽） |

第 6 条在无 `iverilog` 的节点（CI windows）跳过，但前 12 条静态断言始终跑。

## 抗假阳性验证

| 注入的缺陷 | 测试反应 |
|---|---|
| generic 键改回大小写敏感 | `AssertionError: {'DEPTH': 16, 'WIDTH': 32}` |
| 不扫 VHDL（退回旧行为） | `AssertionError: 0`（`total_vhdl_files` 不对） |
| 两种来源共用一份 banner | `AssertionError: ... is not defined in this repository ...` |

三处注入都让测试变红，恢复后变绿（每轮清 `__pycache__`）。

## 测试断言写法的一个坑

banner 里的句子是按 80 列**折行**的（`... is not defined in this\n//
repository`），整句子串匹配会因换行而假失败。断言改成先压平再比：
`" ".join(src.replace("//", " ").split())`。

更微妙的一处：VHDL banner 里本来就有 `NOT inferred from the instantiation
site` 这句**否定式**说明，所以"不含该短语"的判据会命中自己的否定句。必须
精确到肯定式 `were inferred from the instantiation site` 才行。

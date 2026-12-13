# fpga_toolbox 功能手册

面向 AI Agent 与人类工程师的 FPGA/ASIC 验证工具箱。32 个原子工具，统一信封、
统一错误码、可直接从 MCP / CLI / Python 三处调用。

---

## 1. 它解决什么问题

FPGA 验证里最常见的失败不是"断言失败"，而是**看起来通过了**：

| 症状 | 真实原因 | 本工具箱的对策 |
|---|---|---|
| CI 全绿，上板挂 | 测试台只 `$display("DONE")`，没有任何判定 | `lint_tb` 的 S1/S2/S3 规则检出静默通过 |
| 报告写 "0 errors" | 仿真崩在第 1 条断言，日志残缺 | `normalize_sim_result` 校验产物完整性 |
| "覆盖率 100%" | 覆盖率数据来自旧二进制 | `run_sim` 逐套件身份核对 + 版本守卫 |
| "已清理网表" | 清理器没匹配到实例，原样输出 | `clean_pt_netlist` 产物自检（E051）|
| "依赖完整" | 例化了仓库外的模块，静默丢失 | `index_repo` 的 W102 + `closure_is_complete` |

工具箱的核心主张：**任何"通过"都必须能被反问"你凭什么说它通过了"**。
每个工具除了给出结果，还要给出让结果可被质疑的证据——诊断码、产物校验、
自审计项。

---

## 2. 架构

```
                    ┌─────────────────────────────┐
   MCP / CLI / Python ──▶│  call_tool(name, params)    │
                    │  ① 未知参数名校验            │
                    │  ② required 校验             │
                    │  ③ type 校验                 │
                    │  ④ enum 校验                 │
                    └──────────────┬──────────────┘
                                   ▼
                    ┌─────────────────────────────┐
                    │  32 个原子工具（纯函数）      │
                    └──────────────┬──────────────┘
                                   ▼
                    ┌─────────────────────────────┐
                    │  ToolResult 统一信封         │
                    │  {ok, tool, data,           │
                    │   diagnostics, error}       │
                    └─────────────────────────────┘
```

**统一信封**意味着调用方只需写一次错误处理，32 个工具全部适用：

```python
r = call_tool("index_repo", {"project_root": "."})
if not r["ok"]:
    print(r["error"])                       # 人类可读的一句话
    for d in r["diagnostics"]:              # 结构化诊断
        print(d["code"], d["path"], d["message"])
```

---

## 3. 工具分组

### 3.1 仓库理解（1–3）

#### `index_repo` — 仓库索引

解析 RTL 仓库，得到模块、例化关系、头文件归属。

```bash
python3 -m fpga_toolbox index_repo --project-root examples/multi_bus_ref
```

```json
{
  "ok": true,
  "data": {
    "total_rtl_files": 36,
    "modules": {
      "apb_slave": {
        "file_path": "apb_slave.sv",
        "instantiated_modules": [],
        "unresolved_instantiations": [],
        "includes": []
      }
    },
    "unresolved_instantiations": {}
  }
}
```

**关键能力**：`unresolved_instantiations` 与 `W102`。

当 RTL 例化了一个仓库里**没有定义**的模块（厂商 IP、加密 IP、尚未克隆的子模块），
本工具不会静默忽略：

```json
{
  "unresolved_instantiations": {"soc_top": ["vendor_ddr_phy", "secure_boot_rom"]},
  "diagnostics": [
    {"severity": "WARNING", "code": "W102", "path": "soc_top",
     "message": "Instantiation of module 'vendor_ddr_phy' has no definition in this repo; ..."}
  ]
}
```

> 为什么重要：这类模块在真实项目里极常见。静默丢弃会让依赖闭包"看起来完整"，
> 沙箱缺文件、综合缺模块，而所有中间步骤都报成功。

**实例参数覆盖**：`instantiation_params` 记录 `{子模块: [{instance, params}]}`
—— 子模块**在这个父模块里**的实际参数。与 `parameters`（模块声明处的默认值）
互补：同一子模块在不同上下文里可能是不同硬件（`#(.DATA_W(64))` vs 默认 8），
只按默认值推算位宽会让生成的激励全错。每个实例单独一条（多实例不同参数各自
记录）；参数值是宏/包常量时**保留原表达式**而不是填 0 或丢弃。

**VHDL entity 也计入"已定义"**。真实 FPGA 工程里 IP 常以 VHDL 交付
（`.vhd`/`.vhdl`/`.vho`/`.vht`），而 Verilog 顶层可以正常例化 VHDL entity。
旧实现只认 Verilog 扩展名，于是 `fifo_ctrl.vhd` 里的 entity 被报成
`W102 ... has no definition in this repo`、`closure_is_complete=False`，
把用户引向"去补一个不存在的文件"。

现在返回体额外给 `total_vhdl_files`、`vhdl_entities`（含 `generics`、
`ports` 的方向与位宽、`architectures`、`warnings`）与 `vhdl_warnings`：

```json
{
  "total_rtl_files": 1,
  "total_vhdl_files": 1,
  "vhdl_entities": [
    {"entity_name": "fifo_ctrl", "file": "fifo_ctrl.vhd",
     "generics": {"depth": 16, "width": 32},
     "ports": [{"name": "din", "direction": "input", "width": 32}],
     "architectures": ["rtl"], "has_architecture": true, "warnings": []}
  ]
}
```

VHDL 解析刻意保守——只取依赖闭包与打桩需要的信息（entity 名、generic、
port 方向/位宽、architecture 是否存在），**不做完整 VHDL 前端**。位宽由
generic 默认值代入求得（`std_logic_vector(WIDTH-1 downto 0)` + `WIDTH:=32`
→ 32 位）；求不出（含属性/函数调用）返回 `width: 0` 表示未知，**绝不猜**。
VHDL 标识符**不区分大小写**，所以 `generic(WIDTH)` 与 `width-1` 指同一参数。

#### `resolve_deps` — 依赖闭包

BFS 计算目标模块的传递依赖。带环不死循环，并透传上游的未解析例化信息。

```bash
python3 -m fpga_toolbox resolve_deps --target-module axi_apb_bridge --project-root examples/axi_apb_ref
```

```json
{
  "ok": true,
  "data": {
    "dependency_closure": ["axi_apb_bridge", "apb_slave_regs"],
    "dependency_edges": [{"from": "axi_apb_bridge", "to": "apb_slave_regs"}],
    "rtl_files": ["axi/sv/axi_apb_bridge_sv.sv", "..."],
    "header_files": ["inc/defs.svh", "inc/base.svh"],
    "all_files": ["axi/sv/axi_apb_bridge_sv.sv", "...", "inc/defs.svh", "inc/base.svh"],
    "unresolved_instantiations": {},
    "closure_is_complete": true
  }
}
```

`closure_is_complete: false` 是给调用方的**单点信号**：这份文件清单不完整，
别直接拿去建沙箱。但布尔值本身**分不出原因**，所以配套 `closure_incomplete_reasons`：

| 原因值 | 含义 | 调用方该做什么 |
|---|---|---|
| `missing_include` | 某个 `` `include `` 找不到或同名歧义 | 修 include 路径、补 `-I` 顺序、或写完整相对路径消歧义 |
| `unresolved_instantiation` | 例化了仓库里没有定义的模块（厂商 IP / 加密 IP / 未克隆子模块） | 生成黑盒 stub、或挂载厂商仿真库 |

两者可以**同时出现**（列表里两条都在），顺序对应"先修哪个"：header 缺失会让
模块解析本身失真，所以排前面。完整闭包时该列表为空。

不靠解析诊断码（W101/W102/W118）反推是刻意的：诊断码是给人看的散文，而
"下一步该做什么"是**结构化决策**，两者不该让调用方去拼。

**`header_files` 是传递闭包**：header 之间可以互相 `` `include ``（`defs.svh`
里 include `base.svh` 很常见），工具会深度优先展开到最底层，不会只给模块
直接 include 的那一层——否则拿 `all_files` 去复制沙箱会缺文件，编译报
`Cannot find include file`。

**`rtl_files` 只含真正的编译单元**：被 `` `include "defs.sv" `` 引进来的
`.sv` 文件不会出现在 `rtl_files`（否则其中定义的 module 会被编译两次，
Verilator 默认 warning-as-error 直接失败），但仍保留在 `all_files` 里供沙箱
复制。`index_repo` 的 `included_files` 字段列出这些文件。

**编译上下文自动推导（不给 filelist 时）**：slang 后端要自己推导 include
路径与同批编译文件。这一步有两个真实盲区，都已修复：

- **兄弟 `inc/` 目录**：推导原本只沿「目标文件目录 → 逐级父目录」走，而真实
  工程是 `proj/{rtl,inc}/` **并列**布局，`inc/` 不在那条路径上。于是
  `` `include "mode.svh" `` 找不到 —— 而 **slang 出错时仍输出 AST**，所以
  不报错、只是解析了**另一份设计**（实测 `` `ifdef USE_FAST_PATH `` 的设计被
  解析成 `else` 分支的模块）。现在会把语义明确的子目录（`inc`/`include`/
  `hdr`/`defs`/`pkg` 等）加成 `-I`；**不盲目把所有子目录都加**，因为 `-I`
  顺序决定同名 header 的胜负。
- **CST 结论优先于启发式**：`instantiated_modules` 曾写启发式结果，而启发式
  对 `` `ifdef `` 是瞎的（把所有分支的模块名都收进来）。现在 slang CST 可用
  时直接采用其结论（只保留仓库内已知名字，未知的仍走
  `unresolved_instantiations`）；CST 不可用才退回启发式。这能让依赖闭包
  只包含真实分支的模块。

大规模索引侧：AST 与 CST 结果按「文件 + 解析上下文」做进程内缓存
（同一文件在不同宏下是不同设计，所以上下文必须进 key），目录条目数也按
mtime 缓存，避免同一个目录被反复重扫。缓存随一次工具调用结束清空。

**工程根自动探测**：调用方通常只给一个 `rtl_file`。真实工程的目录布局是
`proj/{rtl,inc,pkg}/` 并列，把 DUT 的 `parent`（`rtl/`）当工程根会让索引
看不到兄弟目录 `inc/`，于是头文件全报 `W101 not found`、
`closure_is_complete` 误报 `False`。`emit_testbench` 会从 RTL 文件逐级向上
找工程标志（`.git`、`rtl/`+`inc/` 并存、`*.f`/`*.qsf`/`*.xpr`、`Makefile`、
`CMakeLists.txt`），取最近的标志目录；找不到才回退 RTL 的 `parent`。
向上探测有 6 级上限——爬到文件系统根会让索引去扫整个磁盘，且混入无关目录
的同名模块。

**include 搜索路径会进编译脚本**：闭包里挑出 header 文件（`.vh`/`.svh`），
取它们所在目录加成 `+incdir+`（iverilog 侧转成 `-I`），并把 header 从编译
文件列表剔除。理由：DUT 里写的是 `` `include "defs.svh" ``（裸 basename，
真实标准写法），没有搜索路径会报 `Include file defs.svh not found`；而
header 又不能当编译单元传（`.svh` 里没有 module，iverilog 报
`No top level modules`）。

**VHDL 文件进闭包**：闭包内某个 Verilog 模块例化了定义在 `.vhd` 里的
entity 时，那个 `.vhd` 会出现在 `rtl_files` 与 `all_files` 里。只在"闭包
内确实例化了该 entity"时才加——不能把仓库里所有 VHDL 都塞进去，大工程里
几十个无关 VHDL IP 会让构建时间爆炸。少了这一步的后果很具体：只把
`unresolved_instantiations` 变空是不够的，调用方拿 `all_files` 去编译仍然
报 `Cannot find file containing module 'fifo_ctrl'`。

用 `stub_unresolved=True` 时还能把 VHDL entity **打成黑盒桩**
（`stubs_from_vhdl_entities`）。这条路径比从例化处反推更可靠：桩的端口
**方向与位宽来自 `entity ... port (...)` 这个权威声明**，而不是从
`.din(din)` 反推。桩文件顶部会明确标注来源（`provenance`），不会误写成
"inferred from the instantiation site"。适用场景是 VHDL 源码加密（需要厂商
license）或流程只支持 Verilog 时。

#### `copy_sandbox` — 隔离沙箱

带 SHA-256 校验的复制，且拒绝越界。

```bash
python3 -m fpga_toolbox copy_sandbox \
  --project-root examples/axi_apb_ref \
  --relative-files axi/axi_apb_bridge.sv axi/apb_slave_regs.sv \
  --sandbox-dir /tmp/sandbox
```

安全边界（都有测试锁定）：

| 行为 | 结果 |
|---|---|
| 沙箱 = 项目根 | 拒绝 |
| 沙箱是项目根的祖先 | 拒绝 |
| 清理非空目录但无 `.fpga_sandbox` 标记 | 拒绝（除非 `force=true`）|
| 相对路径含 `..` 或绝对路径 | 拒绝 |
| **项目内符号链接指向项目外** | **拒绝**（解析真实路径后校验）|

最后一条是实测发现的：`rtl/link.sv -> /outside/creds.txt` 这样的符号链接
曾能把项目外文件内容搬进沙箱。项目**内部**的符号链接（解析后仍在根内）正常放行。

---

### 3.2 接口与契约（4–6）

#### `trace_replay` — 切面录制回放

从顶层仿真录下某子模块边界的输入/输出序列，在独立沙箱里重放。除了**忠实
重放**，还支持**注入随机反压**（审计第三部分明确要求的能力）。

```bash
python3 -m fpga_toolbox trace_replay --waveform-path wave.vcd \
  --scope tb.dut --rtl-file dut.sv \
  --out-trace trace.json --out-driver replay.sv \
  --backpressure-signal out_ready --backpressure-probability 0.4 \
  --backpressure-seed 7 --backpressure-hold-min 1 --backpressure-hold-max 3
```

**为什么反压是必须的**：忠实重放只能验证「相同输入产生相同输出」，掩盖了
**时序弹性**问题 —— 真实下游会随机反压，而 DUT 在反压下是否正确保持数据、
是否丢失、是否死锁，恰恰是分段测试最该查的。

`--backpressure-signal` 必须指向记录里的**输入端口**（通常是 `ready` 类
信号），否则直接拒绝 —— 驱动 DUT 的输出会形成多驱动冲突，驱动不存在的信号
直接编译失败，两者都比明确拒绝更难排查。

**`--scope` 怎么给**（真实大项目里层级很深，如
`tb.dut_gen[0].u_subsys.u_leaf`）：

* 全路径 `tb.u_top.u_leaf` —— 严格前缀，永远可用；
* 裸实例名 `u_leaf` —— 后缀唯一时自动解析到完整路径；
* **有歧义时拒绝，不猜**。多个实例同名（`u_leaf` 遍地都是）时报
  `AMBIGUOUS` 并列出候选。猜一个会静默截到**另一个实例**的边界，回放"通过"
  但验证的是别的东西 —— 比报错危险得多。
* 注意 VCD 记录的是**实例名**，不是**模块类型名**：实例叫 `u_leaf` 就传
  `u_leaf`，传模块名 `leaf` 会报错并列出波形里真实存在的实例路径。

**共享 id 码的坑（已在解析器里处理）**：Icarus 会让 `clk`/`rst_n` 在多个
scope 里**共享同一个 VCD id 码**。只保留"最后一条声明"的实现会在捕获先声明的
兄弟实例时丢失 `clk`，症状是 `No rising edges found for clock '(auto)'` ——
根因与症状几乎无法联想。解析器现在保留每个 id 的**全部声明**并按 scope 过滤。

随机序列用**固定种子的确定性 LCG**（不是 `$random`：各仿真器的 `$random`
实现不一致，且失败必须可复现）。持低拍数由 `hold_min`/`hold_max` 约束，
不会出现「一拍低一拍高」的无意义抖动。实测 10 拍、概率 0.4、hold 1..3 时
`out_ready` 被拉低 3 次。

**边界（必须知道，否则会误判）**：回放只复现**输入序列**，不能复现原始
**环境** —— 复位释放时刻、窗口之前的内部状态、scope 之外被外部驱动的信号
都无法还原。若录制窗口被 `$finish` 截断、或初始条件依赖外部状态，
`compare_replay_observed` 会报出大量 mismatch，**那不是 DUT 退化**。
可信比对的前提是抓一个**自包含窗口**：复位已释放、所有输入都有确定初值。
（实测踩过：录 8 拍被截断、回放按 10 拍推进，得到 `mismatch_count=24`，
排查后才确认是边界而非缺陷。）

#### `compare_harness_transactions` — 事务比对（Scoreboard）

把 `emit_harness` 生成的事务记录与**你提供的**参考模型逐条比对。

```bash
python3 -m fpga_toolbox compare_harness_transactions \
  --log-path sim.log --expected-json expected.json
```

参数：`--log-path`（仿真 stdout，含 `HARNESS_TXN` 行）、`--expected-json`
（参考事务列表）、可选 `--keys`（比较字段，默认 `iface`+`data`）、
`--out-report`。

比对**顺序敏感**（事务顺序是行为的一部分），并区分两类失败：

| 失败类型 | 含义 |
|---|---|
| `payload differs at this position` | 数据变换错了 → DUT 逻辑 bug |
| `count differs` | 丢传输 / 多传输 → 握手 bug |

返回 `{ok, matched, total_expected, total_actual, first_mismatch}` ——
`first_mismatch` 给出首个不匹配的位置、期望值、实际值，而不是一句 `mismatch`。

**为什么参考模型要你提供**：工具不知道 `out_data` 该是两路相加还是 CRC，
那是**设计意图**。硬编码猜测的模型猜错 → 大量假失败，猜对 → 假通过（比没有
更危险）。所以分工是 harness 忠实记录、工具负责 diff、期望由你（或 LLM 从
规格推导）给出。

#### `parse_uvm_log` — UVM 日志解析

解析 UVM 1.2 仿真日志，提取 `UVM_ERROR` / `UVM_FATAL` / 事务计数 /
`delivered` / 校准窗口等指标，归一化为 `VerificationReport`。
配合 `normalize_sim_result` 汇总多来源结果。

#### `diagnose_waveform` — 波形诊断

扫描 VCD / `.vcd.gz`（FST 需先 `fst2vcd`），报告 X 传播点、握手死锁
（AXI/AXI-Stream/APB/AHB）、复位窗口、stuck 信号。

```bash
python3 -m fpga_toolbox diagnose_waveform --waveform-path wave.vcd \
  --max-time 100000 --track-signals clk,valid,ready
```

解析是**流式**的（不整文件读进内存）。判据热点做了纯函数缓存（信号名 → 复位
极性、信号名 → 是否握手类），因为这些判据原先在**每条值变化行**上都被重新
计算，而信号名只有几十个。实测 71 MB VCD / 60 信号 / 180 万条值变化行：
**7.05s → 2.93s（2.4 倍）**。

握手变迁历史有 `_MAX_TRANSITIONS_PER_SIGNAL` 上限。超限时不再追加，并把信号名
记进返回体的 `transitions_truncated` —— **截断会让"跑到末尾才死锁"漏报**，所以
必须如实披露而不是静默（假阴性比报错更危险）。看到该字段非空时应加大
`--max-time` 分段重扫。

#### `generate_remote_run_script` — 远程运行脚本生成

为同一套 RTL 生成可在**远程/容器环境**执行的运行脚本（含依赖拷贝、工具探测、
结果回传约定），便于把分段测试派发到别的机器。

#### `emit_harness` — 可组合多端口 harness

`emit_testbench` 按**单一协议**挑一个整体 SV 模板。多接口 DUT 只能覆盖一个
（其余端口悬空 + `W056`）。但真实分段模块往往**多口并存**：

```
APB 配寄存器 + 2 路 AXI-Stream 输入 + 1 路自定义输出
```

靠穷举协议两两组合的静态模板永远覆盖不完。`emit_harness` 换了个思路：
**不看协议组合**，机械地为**每个**接口挂对应驱动，并给出硬保证：

* **零悬空** —— 每个 DUT 端口都被连接（生成后自检，若有悬空则拒绝输出）；
* **所有时钟域都翻转**，且频率各不相同（同频会让跨域握手退化）；
* **DUT 输出只读不驱动**（否则 multi-driver 冲突，实测会编译失败）；
* 未建模端口如实列进 `unmodeled_ports`（tie 到非活跃值 + 观察输出）。

```bash
python3 -m fpga_toolbox emit_harness --rtl-file combo_top.sv --out-dir /tmp/h
bash /tmp/h/run_combo_top_harness.sh
# HARNESS_STREAM_VALID out_valid=1 data=2000
# HARNESS_DONE module=combo_top checks=1 errs=0
```

驱动是**结构化最小激励**（不验证功能）：valid/ready 按握手推拍、存储口写读
几个地址、控制口脉冲 `start` 等 `done`（有超时保护）、标准总线只做握手合规。
所有接口的驱动**并发执行**（`fork/join`）——顺序驱动会让消费者采样时生产者
已收工，看到"数据正确但 valid=0"，极易误读成 DUT 没实现。

**事务级 Scoreboard**：每次成功传输都会打一行机器可读记录

```
HARNESS_TXN {"iface":"handshake:out","kind":"handshake","group":"out",
             "sig":"out_data","data":2000,"edge":1}
```

Python 侧用现成 API 解析并与**你提供的**参考模型比对：

```python
from fpga_toolbox.emitters.multi_port import (
    parse_harness_transactions, compare_transactions)
txns = parse_harness_transactions(sim_stdout)     # 容忍日志里的其它噪声
result = compare_transactions(txns, expected)      # 顺序敏感、逐条比对
# result["ok"] / result["matched"] / result["first_mismatch"]
```

比对区分两种失败（含义完全不同，不能混谈）：**载荷不符** = 数据变换错了
（DUT 逻辑 bug）；**数量不符** = 丢传输/多传输（握手 bug）。且都给出首个不
匹配的位置与原因，而不是一句 `mismatch`。

> **工具不提供参考模型**，这是刻意的。参考模型只能来自**设计意图** ——
> 工具不知道 `out_data` 该是 `s0_data + s1_data` 还是 CRC。硬编码一个猜测的
> 模型会产生两种坏结果：猜错 → 大量假失败让工具不可用；猜对 → 假通过，比
> 没有更危险。所以 harness **记录**事务，比对交给你（或 LLM 从规格推导）。

#### `emit_harness --cocotb` — Python 协同激励层

纯 SV harness 解决了"零悬空"和"结构激励"，但它的激励**写死在 SV 里** ——
要加一个功能检查就得改生成的 SV 源码。协同激励、随机约束、golden model 比对
全都更适合 Python。`--cocotb` 就是在同一个计划上**再加一层**：

```bash
python3 -m fpga_toolbox emit_harness --rtl-file combo_top.sv \
    --out-dir /tmp/h --cocotb
python3 /tmp/h/run_combo_top_cocotb.py     # 需要 cocotb 本体
# cocotb.combo  interface apb:default: 4 transfer(s)
# cocotb.combo  interface axi4_stream:s: 4 transfer(s)
```

产出三件套：

| 文件 | 职责 | 依赖 |
|---|---|---|
| `harness_txn.py` | 事务日志（`record`/`transactions`/`summary`） | **无** |
| `test_<mod>_cocotb.py` | 时钟/复位/每接口 driver + 录制 + `# TODO(golden)` | `cocotb` |
| `run_<mod>_cocotb.py` | 启动脚本（`cocotb_tools.runner`，1.x/2.x 兼容） | `cocotb` |

关键设计取舍（每条都对应一个实测踩到的坑）：

* **外部输入一律当数据，不当代码**。`sv_harness` / `runner` / `module_name` /
  `out_dir` 都是调用方可控的，最终会被拼进生成的 Python 源码。目录名可以合法
  含连续三个双引号（Linux 实测 `mkdir` 成功），直接插进三引号 docstring 会让
  产物语法非法，**并允许注入任意顶层语句**。所有外部值统一过 `_doc_safe()`
  （转义反斜杠 / 引号 / 三引号，压平换行）。同类缺陷在本项目已出现三次
  （Windows `\U` 路径、`re.sub` 替换串反斜杠、引号），已沉淀成固定审查清单。
* **生成零依赖**。生成器只写文本，不 import cocotb。CI 里没有 cocotb，若
  生成物必须在装了 cocotb 的机器上才验证，"产物可用"就永远不是事实。现在
  零 EDA 的 CI 也能生成并静态校验全部产物（连 `ast.parse` 都跑）。
* **不依赖 `cocotbext-axi`**。driver 全是手写引脚操作（valid/ready 逐拍
  握手），只用 cocotb 本体 —— 否则"生成物是否可用"在 CI 里无法验证。
* **方向是唯一权威**。协议角色表里的"请求侧"**故意包含** `tready`/`pready`
  这类回给 DUT 的信号（SV harness 两侧都动）；Python 层只驱 DUT 的
  `input`。不按方向过滤会去写 DUT 输出（多驱动冲突，表现为"驱动不生效"）。
  DUT 是 Master 时（请求侧全是 DUT 输出）生成 `respond_*` 而非 `drive_*`。
* **停滞必须 FAIL**。第一版在 `ready` 恒为 0 的 DUT 上记录了 4 条 transfer
  并 PASS —— 因为它记录的是"我驱动了什么"，不是"什么完成了"。现在握手
  超时会登记到 `STALLED` 并 assert，驱动立即停止且不记录该拍。
* **runner 自己定退出码**。`cocotb_tools.runner.Runner.test()` **只在
  pytest 下**才把失败测试变成非零退出码；直接 `python run_...py` 时测试
  失败进程照样 exit 0（实测：打印 `TESTS=1 PASS=0 FAIL=1` 而退出码 0）。
  CI 只看退出码，这就是完美假通过。生成的 runner 解析 JUnit XML 自己判，
  空报告/文件缺失也算失败（"无法确认通过"不等于"通过"）。
* **事务格式与 Scoreboard 原生兼容**。`record()` 产出的 dict 与
  `HARNESS_TXN` 同形，直接 `compare_transactions()`，无需转换层。这条在
  零 EDA 的 CI 里被**真的执行**（import 生成物 → record → 比对），不是注释承诺。

**零 EDA 下的条件编译**（审计一.1 的另一半）。`slang` 后端通过 `-D` 支持宏，
但内置解析器此前**完全没有预处理器**：`lexer.strip_comments()` 把所有反引号
开头的行整行丢弃（对 `timescale` 正确，对 `ifdef` 是灾难），于是
`ifdef WIDE` 下的 `define DW 31:0` 失效、端口位宽被解析成 **1**。
README 承诺「零 EDA 强依赖，仅 PyYAML」，所以这不是可选路径问题 ——
CI 的 `test-no-eda` / `no slang` 两个 job 走的正是它。

`lexer.preprocess()` 提供有限但真实的预处理：对象式 `define` 文本替换、
`ifdef` / `ifndef` / `elsif` / `else` / `endif` 嵌套求值、`undef`（文档里
省略反引号前缀，实现在指令名前有一个反引号）；带参宏只登记不展开、`include`
不展开（头文件宏由 filelist 的 `+define+` 提供）。`parse_sv_file(defines=...)`
显式传入或从 `project_ctx.defines` 兜底，`sv_tokenize` **无条件**预处理 ——
「没传宏」意味着「所有 ifdef 都不成立」，那是有效结论。

**通用接口 BFM 的四个坑**（每条都对应一个实测缺陷，见 changelog/201）：

* `cfg` 类接口必须驱动。`generic_iface` 分四类（`handshake`/`mem_port`/
  `ctrl_status`/`cfg`），`cfg` 没有"请求侧角色"，只写 `NOT_DRIVEN` 会让配置
  输入悬空成 `x`。实测链：`cfg_en=x -> done=x -> ctrl_status 判停滞`、
  `cfg_en=x -> out_valid=x -> handshake 零事务` —— 症状指向别的接口，根因在
  这条被"如实登记后忽略"的 `cfg` 上。
* `done`/`busy` 是**状态位**不是流控。流控超时该 **FAIL**（DUT 没接收激励，
  什么都没验证）；状态位超时该**报告**（它可能需要本层没设置的前置配置）。
  两者混谈会产生假失败。
* 一般原则：**被建模接口的每一个 DUT input 都必须驱动**。协议角色表只决定
  "按哪种节拍驱动"，不决定"要不要驱动" —— `cfg_mode` 挂在 `ctrl_status`
  名下却不属动作/状态信号，只驱 `start` 时它悬空，照样毒化下游输出。
* `.f` 的 `+define+` 必须透传到 cocotb runner。真实 RTL 用 `ifdef` 切换
  **端口位宽**，宏没传进去则 AST 与综合形态不一致，跑起来只是位宽截断/`x`，
  错误信息完全指不到"宏没传"。

返回体显式区分 `verifies` 与 `does_not_verify`：本工具保证连通性、liveness
与事务可观测性，**不**验证数据变换正确性（需要上层 golden model）。这一节
必须看，否则 `errs=0` 会被误读成功能正确。`does_not_verify` 里也写明了
「harness RECORDS transactions but has no reference model」，并附
`scoreboard_hint` 给出调用示例。

**声明式多阶段编排（`phases`）带语义校验**。真实分段模块普遍需要分阶段
协同（先写配置并使能 → 再并发灌流并响应 DUT 的读请求 → 最后读状态），
`phases` 让调用方用声明描述它：

```json
"phases": [
  {"name": "config", "interfaces": ["apb:default"]},
  {"name": "stream", "interfaces": ["s0_axis","s1_axis"], "parallel": true},
  {"name": "check",  "interfaces": ["handshake:out"]}
]
```

**编排声明本身会错，而错得非常隐蔽** —— 生成物依然编译、依然 `errs=0`，
只是验证的东西和调用方以为的不一样。所以生成前做四类校验，**不合法直接拒绝**：

| 校验 | 静默后果（不校验时） |
|---|---|
| 目标必须**唯一**匹配某接口 | 用裸协议名（`axi4_stream`）匹配到多路时"全都驱动"，几乎肯定不是本意 |
| 同一接口不能被两个阶段引用 | 同一个 `drive_*` 被调两次，第二轮覆盖寄存器/重灌流，时序错乱 |
| 阶段名不可重复 | 日志里两个 `// Phase 0: x` 无法区分，失败无法归因 |
| 两个流接口都标 `parallel` 时不能分属不同阶段 | 它们实际串行执行，第二个阶段看到的是已空闲的 DUT |

最后一条的判据刻意收窄：**只在两阶段都显式 `parallel=true` 时才报错**。把
"灌流"与"检查输出"分成顺序阶段是合理用法（先跑完激励再收结果），不该被拦
—— 过度校验和漏校验一样是缺陷。

返回体带 `phase_bindings`，逐条给出每个阶段**实际**绑定到哪些 `iface_id`，
以及一条 `(remaining)` 记录未被任何阶段显式分配的接口（设计上它们会在最后
被并发兜底执行，但必须让调用方知道）。

**SV interface 端口会被真正驱动**。DUT 端口若是 `apb_if.slave apb` 这种
modport 形态，harness 会（1）实例化 `apb_if h_apb_if();` 并把它接到 DUT；
（2）按 port_map 展开的真实成员名驱动请求侧成员（`h_apb_if.psel <= 1`），
响应侧只读；（3）**自动把后端切到 verilator** —— 实测 Icarus 解析不了
modport 端口声明（`dut_svif.sv:4: syntax error`），而 Verilator 5.020 正常。
切换原因写入诊断（`W120`），不静默换。

另外 `extract_interfaces` 会**自动发现同目录的 interface/package 定义文件**
（`*_if.sv` 这类交付惯例），不需要调用方显式传 `staged_rtl_files` —— 否则
用户什么都没做错，interface 却永远展不开（实测 `port_map` 为空、
`unexpanded_sv_interfaces` 报未展开，而 `apb_if.sv` 就在旁边）。

#### `extract_interfaces` — 多协议接口识别

除了 14 类**标准**总线，返回体里还有一节**通用（非标准）接口抽象**
（`generic_interfaces`）。原因很实际：LLM 把大项目切成测试段时，切出来的
边界很少全是标准 AXI/APB/PCIe，更多是自定义 `valid`/`ready` 流、SRAM/FIFO
读写口、`start`/`done` 控制口 —— 这些原本全部落进 `out_of_scope_ports` 并
被 tie 成 `1'b0`，调用方（尤其 LLM）根本无法据此生成激励。

识别用**结构证据**而不是猜名字：

| 抽象 | 判据 |
|---|---|
| `handshake` | 同 token 组内有 `*valid` 类输入 **且** `*ready` 类输出 |
| `mem_port` | 有写使能 **且** 地址 **且** 数据 |
| `ctrl_status` | 有 `start`/`enable` 启动类输入，或 `done`/`busy` 状态类输出 |
| `partial_handshake` | 只有一侧 —— **如实告警，不编造完整握手** |

每个结果带三项供直接消费：`role_map`（角色 → 实际端口名）、`evidence`
（靠哪些端口、什么判据）、`drive_hint`（该怎么驱动，并写明错误做法的后果）。

```json
"generic_interfaces": [
  {"kind": "handshake", "group": "s",
   "role_map": {"valid": "s_valid", "ready": "s_ready", "data": "s_data"},
   "evidence": ["valid=['s_valid'] + ready=['s_ready'] in the same token group 's' (opposite directions)"],
   "drive_hint": "valid/ready handshake: assert s_valid with s_data, wait for s_ready ..."},
  {"kind": "mem_port", "group": "ram",
   "role_map": {"wr_en": "ram_we", "addr": "ram_addr",
                "wdata": "ram_wdata", "rdata": "ram_rdata"}},
  {"kind": "ctrl_status", "group": "",
   "role_map": {"start": "start", "done": "done", "busy": "busy"}}
],
"unanchored_ports": [{"name": "clk", "direction": "input", "width": 1}]
```

`unanchored_ports` 是**真正剩下没被任何抽象覆盖**的端口（时钟/复位除外，
它们在 `clocks`/`resets` 里单独报告）。把"已解释"与"未解释"分开报，调用方
才能区分"我知道怎么驱动"与"这个口我不知道是什么"。

三处刻意保守：裸数据口不编造成握手（会让调用方等一个永不到来的 `ready`）、
一侧握手必须告警（固定延迟协议就是没有 `ready`）、时钟/复位不算接口成员
（否则会被误当成要驱动的信号）。标准总线已绑定的端口也不重复报（AXI4 的
`awvalid`/`awready` 结构上就是握手）。

**端口 → 时钟域映射**（`clock_domains`）：LLM 做接口分解时还需要知道每个端口
在哪个时钟沿上被采样、被哪个使能信号门控 —— 搞错时钟域的表现是「激励看起来
驱动了、仿真不报错，但数据根本没进寄存器」。

```json
"clock_domains": {
  "adata":    {"domain": "aclk", "confidence": "high",
               "evidence": "referenced inside `always @(... aclk ...)` block",
               "gated_by": ["avalid"]},
  "cfg_data": {"domain": "pclk", "confidence": "high", "gated_by": ["cfg_en"]},
  "din":      {"domain": "unknown", "confidence": "none",
               "evidence": "no always-block reference and no clock-name token match"}
}
```

判据按证据强度递减：端口被某个 `always_ff @(posedge <clk>)` 块引用 → `high`；
端口名 token 含时钟名前缀 → `low`；无任何证据 → `none` 且 `domain: "unknown"`
（**归到错的时钟域比报 unknown 更危险** —— 生成的激励看起来对、实际在错的域
上驱动，组合直通还能骗过仿真）。`gated_by` 指出该端口被哪个使能/有效信号
门控（漏了它，数据看起来驱动了但根本没被采样）；复位/时钟不算门控条件，它们
属于全局前提。同一端口被多个时钟域的块引用时记入 `also_in`，作为 CDC 线索。

#### `extract_interfaces` — 多协议接口识别（续）

从 RTL 识别 11 种接口，支持内置解析器与可选 `slang` AST 后端。

```bash
python3 -m fpga_toolbox extract_interfaces --rtl-file examples/multi_bus_ref/pcie_tlp_ep.sv
```

```json
{
  "ok": true,
  "data": {
    "modules": [{
      "module_name": "pcie_tlp_ep",
      "clock": {"port": "clk", "freq_mhz": 100.0},
      "reset": {"port": "rst_n", "active_low": true, "sync": true},
      "interfaces": [{
        "protocol": "pcie",
        "role": "endpoint",
        "pcie_gen": 4,
        "pcie_lanes": 4,
        "port_map": {"tx_valid": "pcie_tx_tvalid", "...": "..."}
      }]
    }]
  }
}
```

支持的协议：`axi4_lite` · `axi4`（Full）· `axi4_stream` · `apb` · `ahb_lite` ·
`ddr3` · `ddr4` · `ddr5` · `hbm` · `pcie` · `spi` · `ethernet`，外加 SV
`interface`/`modport`。

时钟/复位识别支持常见命名：`clk`/`aclk`/`pclk`/`hclk`（含 `clk_extra`/`clk2`/
`clk_i` 等第二时钟）、`rst_n`/`aresetn`/`hresetn`/`presetn`（含 `rst_extra`/
`rst_async` 等第二复位）。

##### `interface_state`：区分"没有接口"与"接口已就绪"

返回值里有两个与 SV `interface` 展开相关的字段：

| 字段 | 值 | 含义 |
|---|---|---|
| `interfaces_expandable` | `bool` | 已识别接口的成员**是否展开了**（无接口时也给 `True`） |
| `interface_state` | `none` / `unexpanded` / `expanded` | 三态，可区分上面那个 `True` 的两种来源 |

`interfaces_expandable` 单独看是**一词两义**的：

```
a.sv  无接口                  -> interfaces_expandable = True
b.sv  有 apb_if 但定义在别处  -> interfaces_expandable = False
c.sv  有 apb_if 且已展开      -> interfaces_expandable = True   ← 与 a 同值
```

`a` 与 `c` 同值，调用方据此判断"接口能不能用"会把**完全没有接口**与**接口已
就绪**混为一谈。所以另加 `interface_state` 三态：`none`（没有接口，谈不上
展开）/ `unexpanded`（有 interface 端口但成员没展开，通常是接口定义文件没随
`staged_rtl_files`/filelist 一起给）/ `expanded`（成员已就绪，可直接生成驱动）。

旧字段保留不动（既有消费者依赖它的值）。

##### 标准接口 + 绑定层（`canonical_iface`）

识别**不再靠逐信号正则**。命名风格是开放集合（`psel` / `p_sel` / `psel_i` /
`s0_psel` / `s_apb_psel` / `PSel` …），为每种风格维护一条正则必然会漏（历史上
三种不同缺陷都源于此）。现在的两层结构：

1. **标准接口**（`fpga_toolbox/canonical_iface.py`）：

   ```python
   CanonSignal(name="pwdata", direction="in", width_role="data", required=True)
   CanonSignal(name="pstrb",  direction="in", width_role="strb", required=False)
   ```

   每个协议只声明**协议语义**（信号名、从设备视角方向、位宽含义、是否必需），
   不描述拼写。另有 `min_signals`、`role_probes`、`burst_probes`、
   `required_tokens`/`forbidden_tokens`（`ddr3_`/`hbm_`/`pcie_` 这类强制前缀，
   防止 HBM 与 AXI4 互抢）、`group_neutral_tokens`（PCIe 的 `rx`/`tx` 不拆组）。

2. **绑定层**：把任意端口名 token 化后，按 **token 后缀拼接**匹配 canonical 名：

   | DUT 端口 | token | 绑定 |
   |---|---|---|
   | `i_psel` | `[i, psel]` | `psel`（`i` 是方向词，剔除） |
   | `psel_i` | `[psel, i]` | `psel` |
   | `PSlvErr` | `[p, slv, err]` | `pslverr` |
   | `p_sel` / `p_enable` | `[p, sel]` | `psel` / `penable` |
   | `s_apb_psel` | `[s, apb, psel]` | `psel`，组 `s_apb` |
   | `mem_ddr3_dq_out` | `[mem, ddr3, dq, out]` | `dq`，组 `mem_ddr3` |
   | `pcie_rx_tvalid` | `[pcie, rx, tvalid]` | `rx_tvalid`，组 `pcie` |
   | `awlen_o` | `[awlen, o]` | `awlen` → 升级为 `axi4` |

   方向词（`i`/`o`/`in`/`out`）**永不进入通道前缀**，所以一个接口不会被拆成两半。
   多个端口绑到同一 canonical 时，`binding.ambiguous` 记录被拒绝者与原因
   （错误映射**可见**而非静默丢弃）。

返回体中的绑定证据：

```json
{
  "port_map": {"psel": "i_psel", "pready": "o_pready"},
  "split_port_map": {"dq": {"in": "mem_ddr3_dq_in", "out": "mem_ddr3_dq_out"}},
  "binding": {
    "matched": {"psel": "psel", "pready": "pready"},
    "ambiguous": [{"canonical": "paddr", "chosen": "paddr",
                   "rejected": ["p_addr"], "reason": "..."}]
  }
}
```

`split_port_map` 表达**双向信号被拆成 in/out 两半**的常见写法（DDR 控制器的
`ddr3_dq_in` / `ddr3_dq_out`）；只有单个 `inout` 端口时为空。

##### 扩展新协议

只需在 `CANONICAL_INTERFACES` 里声明一次，绑定顺序由
`bind_order()` 自动派生，**不需要**改 `classify_module` 或写任何正则：

```python
"mybus": CanonInterface(
    protocol="mybus",
    min_signals=3,
    role_probes=("req",),
    required_tokens=("mybus",),          # 端口名必须含该 token
    signals=(
        _sig("req",  "in"), _sig("gnt", "out"),
        _sig("addr", "in", "addr"), _sig("data", "inout", "data"),
    ),
),
```

若 `emit_testbench` 尚无该协议的模板，会明确报告
「detected but this emitter has no testbench template」，而不是误用其它协议的
模板生成一个错误的 TB。

**多时钟域 DUT**（`pclk` + `aclk` + `user_clk` 这类）不再被拒绝，也不再被
tie-off 成死锁：模板仍在**主时钟域**跑完整激励（测试语义零回归），其余时钟域
由生成器真实驱动 —— 时钟按**各自周期**翻转、复位按**各自极性**同步释放。
返回体带 `multi_clock: true`、`clock_ports`、`reset_ports` 与
`multi_clock_notes`（逐条说明接了几个域、各是什么频率、复位按什么极性释放）。

两处设计是刻意的，因为省掉它们就会掩盖真实缺陷：

- **附加时钟不与主时钟同频**。三份 `always #5` 会让多域在仿真里等价于同步域，
  跨域握手退化成同拍完成 —— 真实的 CDC / 异步 FIFO 缺陷恰恰只在频率不同、
  相位漂移时才暴露。半周期按端口名确定性推导：`axi_clk_200m` → 2.5ns、
  `gt`/`serdes`/`pcie`/`ddr` → 2ns、`jtag`/`cfg`/`32k` → 32ns，无线索时用端口名
  CRC32 稳定散列到互质档位（可复现）。
- **复位极性逐个携带**。混合极性 DUT（`presetn` active-low + `user_rst`
  active-high）里统一按 active-low 处理，会把 `user_rst` 域**永久钉在复位**，
  而 TB 照常跑完报 PASS —— 这是「看起来通过、实际没验证」的假通过。

任一接线锚点找不到（模板形态变了）时**整体回退为 `err_result`**，不落盘
「声明了时钟却没接/没翻转」的半成品。实测三时钟域 APB 寄存器堆：8/8 检查
通过，VCD 上升沿数 `pclk=27` / `aclk=22` / `user_clk=19`（三数不同即证明
各域以不同频率真实翻转）。

**混合语言（Verilog 顶层 + VHDL IP）**：依赖闭包里有 `.vhd` 时，生成的运行
脚本会自动从 Verilator **切到 iverilog**——这不是偏好问题而是硬约束：实测
Verilator 5.020 对 VHDL 报 `Unsupported: ... 'library'`，而
`iverilog -g2012` 能编译混合语言设计并正常仿真。切换原因写入返回体的
`warnings`，不会静默换后端。返回体的 `warnings` 字段汇总了所有
非致命但影响可运行性的上下文（filelist 解析、闭包不完整、后端切换等）——
这些都不是 `ok=False`，但调用方不知道就可能在"生成成功"的假象下拿到一份
跑不起来的脚本。

#### `validate_contract` — 契约校验

校验 YAML/JSON 边界契约与寄存器位域规则。

```bash
python3 -m fpga_toolbox validate_contract --spec-path /tmp/bad_spec.yaml
```

```json
{
  "ok": false,
  "error": "Semantic validation failed.",
  "diagnostics": [
    {"severity": "ERROR", "code": "E001",
     "path": "boundary.axi4_lite.port_map.awvalid",
     "message": "Missing required 'awvalid'."}
  ]
}
```

诊断码（校验类）：

| 码 | 含义 |
|---|---|
| `E000` | 缺 `boundary` / `test_plan` 段 |
| `E001` | 必需端口未映射 |
| `E002` | `data_width` 不是 32/64 |
| `E011` | 契约里的端口在 RTL 中不存在 |
| `E012` | 端口方向与预期不符 |
| `E013` | 位域重叠 |
| `E014` | 位域超宽 |
| `E015` | 位域 `bits` 顺序写反（`hi<lo`）|
| `E016` | `module_name` 不是合法 SV 标识符（会拼进产物文件名与 Makefile，故拒绝路径穿越/命令注入）|
| `E018` | 契约数值字段不是有限数（`validate_contract`：`freq_mhz` / `min_rtl_coverage` / `min_mutation_score` 为 `'nan'`/`'inf'`/超范围值时拒绝——NaN 会静默让数值比较恒 False，污染 cocotb 时基或绕过覆盖率门禁）|

`E015` 值得一提：`bits: "7:0"` 写成 `"0:7"` 时，旧实现报 `E014 越界`，
误导用户去改宽度。现在专门报"顺序反了"。

`E016` 值得一提：`module_name` 不只是名字，它被拼进每个产物文件名
（`<mod>_axil_wrap.sv`、`test_<mod>_axil.py`）和生成 Makefile 的
`MODULE`/`TOPLEVEL`。`../../EVIL` 会把产物写到 `out_dir` 之外，
`m$(shell ...)` 会让用户执行 `make` 时执行任意命令 —— 两者实测可复现。
现在按 SV 标识符 `[A-Za-z_][A-Za-z0-9_$]*` 收口（`$` 在 SV 里合法，不误伤）。

`E018` 值得一提：`freq_mhz` / `min_rtl_coverage` / `min_mutation_score` 等契约
数值字段原本直接 `float()`，`'nan'`/`'inf'`/`'1e309'` 会无损进入 IR：
`freq_mhz=nan` 下沉到 cocotb `Clock()` 时基成 `nans`（仿真无法就绪）、
`min_rtl_coverage=nan` 让 `score < nan` 恒 False（12% 真实覆盖率照样过 90%
门槛，数值门禁被静默失效）。三处统一用 `_finite_float` 收口，非有限值报 E018。

#### `emit_testbench` — 两条路径

**路径 A：契约驱动**（生成 AXI4-Lite wrapper + SVA + bind + cocotb）

```bash
python3 -m fpga_toolbox emit_testbench \
  --spec-path contract.yaml --out-dir /tmp/tb --rtl-file dut.sv
```

产出 4 个工件：`unit_isolation_wrapper` / `sva_protocol_checker` /
`in_situ_bind_file` / `cocotb_testbench`，外加一个**可直接 `make` 的 `Makefile`**
（RTL 会一并复制进 out_dir，产物自包含）。若 DUT 是双侧桥（AXI4-Lite + APB master），
额外生成 `apb_slave_model` 并报 `dual_side: true`。

```bash
python3 -m fpga_toolbox emit_testbench \
  --spec-path contract.yaml --out-dir /tmp/tb --rtl-file dut.sv
cd /tmp/tb
make SIM=verilator VERILATOR_TRACE=1        # VERILATOR_TRACE=1 才产出波形
```

> **跑路径 A 的 cocotb TB** 需要额外依赖（`pip install cocotb cocotbext-axi`），
> 且 cocotb 2.x 的 Makefile 有 4 个反直觉的值（实测踩过，Verilator 5.054 +
> cocotb 2.1.0）—— 生成器已经把这几个坑都填好了，下面是它们各自的由来：
>
> ```makefile
> TOPLEVEL_LANG = verilog     # 不是 "verilator"！否则静默跳过仿真（仍报 TESTS=1/rc=0）
> SIM = verilator             # 默认 simulator 是 icarus，必须显式指定
> MODULE = test_reg_slave_axil
> TOPLEVEL = reg_slave_axil_wrap
> VERILOG_SOURCES = reg_slave_axil_wrap.sv reg_slave_axil_sva_checker.sv \
>                   reg_slave_axil_bind.sv dut.sv
> COCOTB_PLUSARGS = +WAVE     # 不加则 --trace 编了也拿不到波形
> include $(shell cocotb-config --makefiles)/Makefile.sim
> ```
>
> - `cocotb-config` 在 cocotb 2.x 里属于 `cocotb_tools`，不在 `cocotb`；
> - cocotb 要求 Verilator ≥ 5.036，系统自带 5.020 会被 `$(error)` 拦住，
>   需 `VERILATOR_BIN_DIR=/path/to/verilator/bin` 指向自建 5.040+；
> - 波形要用 `VERILATOR_TRACE=1`（**不是** `VERILATOR_EXTRA_ARGS=--trace`，
>   后者传给 verilator 的 `--trace` 会被 cocotb 的参数拼装吞掉，实测无波形）。
>   生成的 Makefile 已内置 `COCOTB_PLUSARGS = +WAVE`，所以
>   `make SIM=verilator VERILATOR_TRACE=1` 一条命令即可拿到 145 信号波形。

**路径 B：多协议直出**（从 RTL 直接生成自检 SV TB）

```bash
python3 -m fpga_toolbox emit_testbench \
  --rtl-file examples/multi_bus_ref/apb_slave.sv \
  --out-dir /tmp/tb_apb --protocol apb
```

```json
{"ok": true, "data": {"protocol": "apb", "suites": ["apb"],
 "artifacts": {"sv_testbench": "...", "sim_script": "..."}}}
```

11 种协议可用：`apb` / `axi4` / `axi4_stream` / `ahb_lite` / `ddr3` / `ddr4` /
`ddr5` / `hbm` / `pcie` / `spi` / `ethernet`（PCIe 自动展开
Gen3·4·5 × x1·x4·x16 共 9 套件）。

`axi4_stream` 是 sink（从端）模板：AXI4-Stream 没有地址、没有读通道，唯一的
流控是 TREADY/TVALID 握手，所以自检围绕「握手是否真的完成」而不是地址/数据
比对 —— 逐 beat 等 TREADY（1000 拍超时即报出卡在第几拍）、beat 计数必须精确
相等、TVALID 期间 payload 必须稳定、TKEEP/TLAST 包边界。可选的
`TLAST`/`TKEEP`/`TID`/`TDEST`/`TUSER` 按 DUT 是否真的暴露来决定是否生成，
所以只有 `TDATA`/`TVALID`/`TREADY` 三个信号的最小实现同样能跑。

`ddr5` / `spi` / `ethernet` 三个模板同样各自独立（都不复用总线时序）：

| 协议 | TB 扮演 | 自检内容 |
|---|---|---|
| `ddr5` | DRAM 器件 | CA 总线命令拍、CS_n/ACT_n 互斥、**差分 CK 必须互补**、读命令后必须出现 `rd_valid` |
| `spi` | SPI 从设备（flash/sensor） | CS_n 成帧、**每帧恰好 8 个 SCLK 沿**、空闲时钟静止（带 2 拍回落窗口）、全双工回环 |
| `ethernet` | 链路对端（peer MAC/PHY） | TX 帧长 **>= 60 字节**（最小帧硬约束）、`tx_en` 流式成帧、数据无 X |

三者的故障注入都已验证会 FAIL 而不是假装通过（短帧、帧截断、TREADY 方向写反）。

生成的 TB 自带 Verilator 运行脚本，跑起来是这样的：

```bash
$ bash /tmp/tb_apb/run_apb_slave_apb.sh
== sim: apb (top=tb_apb_slave_apb) ==
[CHECK] id=APB_001 | proto=APB | cat=reset_read | tx=RD addr=0x0000 | exp=0x12345678 | got=0x12345678 | status=PASS
[CHECK] id=APB_002 | proto=APB | cat=pstrb_write | tx=WR addr=0x0000 wdata=0xaa00bb00 strb=0xa | status=PASS
...
PASS: apb all 8 checks passed
```

**生成前的三道闸门**（每个都是实测缺陷的产物）：

1. **端口存在性** — DUT 缺模板要连的端口时 fail-fast（否则生成 `.pstrb(pstrb)`
   连到不存在的端口，Verilator 报 `PINNOTFOUND`）；
2. **端口方向** — DUT 把 `pready` 写成 `input` 时 fail-fast。这个比编译失败更危险：
   方向错**不会**编译失败，但 TB 的 `while (!pready)` 会**永久挂起**，CI 表现为超时；
3. **端口位宽** — 窄总线上测试向量按 `dw` 缩放，避免 `8'h12345678` 被静默截断。

---

### 3.3 结果归一化与可视化（7–8）

#### `normalize_sim_result` — 三源合一

把 cocotb XML/JSON、SVA 日志、Verilator 多套件日志归一化成统一报告。

```bash
python3 -m fpga_toolbox normalize_sim_result \
  --module-name apb_slave --verilator-log-path /tmp/sim.log --expected-suites apb dual
```

```json
{
  "ok": true,
  "data": {
    "overall_status": "PASS",
    "checks": [{"rule_id": "APB_001", "category": "reset_read", "status": "PASS", "detail": "..."}],
    "summary": {"total": 8, "passed": 8, "failed": 0, "skipped": 0, "pass_rate": 1.0}
  }
}
```

**三个输入源都有完整性信号**——这是本工具最重要的设计：

| 输入源 | 完整性信号 | 缺信号时的行为 |
|---|---|---|
| cocotb JSON | `completed: true` | `completed=false` → `COCOTB_INCOMPLETE` FAIL |
| SVA 日志 | `[SVA:HBEAT]` 心跳 | 有心跳无违例 → PASS；无心跳无违例 → NO_RESULTS |
| Verilator 日志 | `PASS:`/`FAIL:` 汇总行计数 | 启动 N 套件需 ≥N 条汇总，不足 → `VERILATOR_NO_SUMMARY` FAIL |

> 为什么必须有这层：仿真日志天然容易被截断（被杀、超时、崩溃）。只统计
> "我看到了什么"而不判断"我是否看完"，就会把残缺产物当成完整结论。
>
> SVA 的特殊之处：断言通过时**零输出**，所以加了周期性心跳
> `[SVA:HBEAT] rule=P_000 monitored_cycles=100 status=ACTIVE`，
> 让"全通过"与"引擎根本没跑"可区分。

#### `render_visual_report` — SVG + HTML 看板

```bash
python3 -m fpga_toolbox render_visual_report \
  --report-json /tmp/report.json --dep-graph-json /tmp/graph.json \
  --ifaces-json /tmp/ifaces.json --out-html-path /tmp/report.html
```

产出 SVG 依赖拓扑 + HTML 规则审计看板，内置 HTML 标签平衡与行数一致性自检
（`consistency_ok`）。看板包含 SV 语法高亮、方向/位宽徽章、mutation 矩阵。

---

### 3.4 反踩坑与执行（9–11）

#### `lint_tb` — 静态反踩坑

```bash
python3 -m fpga_toolbox lint_tb --target-path /tmp/bad_tb.sv
```

```json
{
  "ok": false,
  "data": {"error_count": 2, "warning_count": 0,
    "findings": [
      {"severity": "ERROR", "code": "C1",
       "message": "Blocking interface drive immediately after @(posedge) ..."}
    ]}
}
```

三组规则（S 组对 `.sh`/`.py` 与 `.sv` 都生效）：

| 组 | 码 | 抓什么 |
|---|---|---|
| 时钟竞争 | `C1` `C2` | `@(posedge)` 后立即用阻塞赋值驱动 interface 信号 |
| 握手死锁 | `R1`–`R4` | valid 撤回过早、ready 无限等待、响应超时 |
| 静默通过 | `S1` `S2` `S3` `S4` | 常量返回的 stub 函数、SKIP 后 exit 0、只数 PASS 行数、**SV 测试台只 `$display` 无任何判定** |

`S4` 是 SV 测试台的静默通过检测：文件里有 `$display` 却没有任何
`assert` / `$error` / `$fatal` / 自研 `check_*` 任务，说明它只在汇报、
从不表达失败——这样的仿真必然"通过"。判定前会剥掉注释，并对带真实判定的
TB 保持零误报（`examples/multi_bus_ref` 的 18 个 TB 全部干净）。

`C1`/`C2` 覆盖常见接口实例命名（`*_if` / `*_bus` / `axi` / `apb` / `s_axi` /
`m_axi` / `u_axi`），且只在 `@(posedge)` 上下文触发以控制误报。

#### `run_sim` — 仿真封装（含波形与完整日志）

```bash
python3 -m fpga_toolbox run_sim \
  --sim-script examples/multi_bus_ref/sim.sh --suite apb \
  --log-dir /tmp/out --waveform --require-waveform
```

```json
{
  "ok": true,
  "data": {
    "returncode": 0,
    "elapsed_sec": 7.871,
    "log": {
      "path": "/tmp/out/sim_apb.log",
      "size_bytes": 1619,
      "lines": 16,
      "truncated_in_response": false
    },
    "waveform": {
      "requested": true,
      "format": "vcd",
      "total_bytes": 2581,
      "files": [{"kind": "VCD", "size_bytes": 2581, "empty": false, "path": ".../wave_apb.vcd"}]
    }
  }
}
```

**抓 log**：`log_dir` 把**完整** stdout+stderr 落盘为 `sim_<suite>.log`。
不传时返回值只有 4000/2000 字符的尾部——长日志的开头会被丢弃，事后无法
回溯第一条断言失败附近的上下文（实测 27923 字符的日志，返回值里只有 4000）。

**抓波形**：`waveform=true` 会置 `WAVE=1`，让生成的 sim 脚本给 verilator 加
`--trace`（`waveform_format=fst` 时用 `--trace-fst`）。TB 里的
`$dumpfile`/`$dumpvars` 由 `+WAVE` plusarg 控制，产物落在脚本目录或 `log_dir`。

波形与日志的护栏：

| 码 | 触发条件 | 为什么需要 |
|---|---|---|
| `E020` | Verilator 版本 < 5.040 | 旧版本跨文件 virtual interface 有缺陷 |
| `E021` | `require_slang=true` 但 slang 缺失 | 显式要求就要显式失败 |
| `E022` | 仿真退出码非 0 | — |
| `E023` | 套件静默跳过 | 逐套件身份核对 |
| `E024` | 要求波形但没产出非空波形 / `require_waveform` 与 `waveform` 矛盾 | **Verilator 缺 `--trace` 时静默忽略 `$dumpvars`**，仿真 PASS 但波形不存在 |
| `E025` | `waveform_format=fst` 但环境缺 lz4 开发头文件 | 否则会产出「后缀 `.fst`、内容是 VCD」的假文件 |

> `require_waveform` 的判定不只看文件是否存在：它会与**运行前的波形快照**
> 比对 `(size, mtime)`，只认本次新增或变化的文件。否则上一次运行遗留的
> `.vcd` 会被当成本次证据，让「其实没抓到」也能通过。

#### `run_mutation` — 变异测试

```bash
python3 -m fpga_toolbox run_mutation \
  --workdir /tmp/mut --mutation-spec /tmp/muts.json --test-cmd "python3 -m pytest -q"
```

在 `try/finally` 里保证原文件还原，并拦截残留变异（`E030`）。

```json
{"ok": true, "data": {"mutation_score": 100.0, "killed": 4, "survived": 0}}
```

---

### 3.5 工程辅助（12–13）

#### `clean_pt_netlist` — PrimeTime 网表清理

DC 导出的网表里常有未解析的参数化黑盒（`RDBUS`/`CLKCROSSBUS`/`CLKCROSSDFF`），
导致 PrimeTime `link_design` 失败。

```bash
python3 -m fpga_toolbox clean_pt_netlist --in-verilog nl.v --out-verilog nl_clean.v
```

```json
{"ok": true, "data": {"removed_instances": 2, "tied_off_nets": ["dout[15:0]", "dout[16]"]}}
```

输出示例：

```verilog
module soc(clk, dout);
  input clk;
  output [31:0] dout;
// [fpga_toolbox:pt_clean] removed unresolved parameterized blackbox instance
// [fpga_toolbox:pt_clean] removed unresolved parameterized blackbox instance
  assign dout[15:0] = 1'b0;
  assign dout[16] = 1'b0;
endmodule
```

**产物自检**：清理后若输出里仍有黑盒实例（实例语法没被匹配到，如缺分号），
返回 `E051` 而不是静默报成功。

#### `audit_harness` — 故障注入自审计

给护栏本身做故障注入，证明它们出错时不会静默通过。

```bash
python3 -m fpga_toolbox audit_harness
```

```json
{
  "ok": true,
  "data": {
    "total": 19, "passed": 19, "failed": 0,
    "checks": [
      {"id": "A1_LINT_FAULT_CATCH", "passed": true, "detail": "ok=False codes=['C1', 'R2']"},
      {"id": "A2_MUTATION_RESIDUAL_GUARD", "passed": true, "detail": "ok=False codes=['E030']"},
      ...
      {"id": "A10_PT_NETLIST_RESIDUAL_GUARD", "passed": true, "detail": "ok=False codes=['E051']"}
    ]
  }
}
```

| 项 | 验证什么 |
|---|---|
| A1 | `lint_tb` 能抓到时钟竞争与握手缺陷 |
| A2 | `run_mutation` 拒绝残留变异（E030）|
| A3 | `normalize_sim_result` 拒绝垃圾 JSON，不静默 PASS |
| A4 | `copy_sandbox` 拒绝以项目根为沙箱 |
| A5/A6 | 套件身份核对能解析真实日志、套件齐时不假报警 |
| A7 | Verilator 版本守卫（E020）生效 |
| A8 | `emit_testbench` 缺 boundary 时 fail-fast |
| A9 | slang 回退对调用方可见（W013）|
| A10 | `clean_pt_netlist` 清理残留时报 E051 |
| A11 | SV 静默通过（S4）能检出，有真实判定时不误报 |
| A12 | `run_sim` 波形/日志产物守卫（E024、陈旧波形不冒充本次产物）|
| A13 | 契约路径 TB 的波形开关链路完整（$dumpfile + plusarg + 变量声明 + 无死 `ifdef`）|
| A14 | 生成的 shell 脚本语法 + `set -u` 运行期无未声明变量 |
| A15 | `run_mutation` 有 baseline 预检（坏 test_cmd 不能报假 100%）|
| A16 | 套件打印 PASS 后崩溃不算通过 |
| A17 | 审计报告 `summary`/`overall_status` 与 `checks` 矛盾必须可见（W052/W053）|
| A18 | 畸形 results（非对象元素、无名 testcase）必须报错/判 FAIL，不静默 NO_RESULTS |
| A19 | `REQUIRED_TB_PORTS` 覆盖各协议模板**实际硬连**的每个端口（防模板加连线而漏同步表格 → PINNOTFOUND 却报 ok）|

---

## 4. 诊断码总表

### 校验类（`validate_contract`）

| 码 | 含义 |
|---|---|
| `E000` | 缺必需段 |
| `E001` | 必需端口未映射 |
| `E002` | 数据宽度非法（非 32/64）|
| `E003` | `register_rules[].offset` **未对齐**（不是 `alignment` 的整数倍，且协议不允许非对齐地址）。与 `E004` 互斥：越界优先报 `E005`，对齐检查只在范围内做 |
| `E004` | `register_rules[].offset` **重复** —— 两个寄存器声明了同一地址。会指出与之冲突的寄存器名 |
| `E005` | 寄存器规格的数值/字段非法：`offset` 不是整数、`offset` 越界（`< 0` 或 `>= max_addr`），或 `apb-regfile-spec/v2` 归一化阶段产生的 `__spec_warnings__`（`offset`/`reset` 解析失败）—— 后者曾被静默回退到默认值，导致 `ok=true` + 零诊断，现统一转为本码 |
| `E006` | `access` / `fields[].attr` 不是合法访问模式（合法值见 `VALID_ACCESS_MODES`），或 `illegal_addr_rules[].expected_resp` 是未知响应码 |
| `E007` | 契约/规格参数缺失 | `validate_contract` / `emit_testbench`：`spec_path` 为空或所指文件不存在。空值报「spec_path is empty」并说明该传什么；路径不存在报「Spec file not found」——两者归因不同，便于 agent 立即定位 |
| `E008` | 网表参数缺失 | `clean_pt_netlist`：`in_verilog` 为空或网表文件不存在 |
| `E009` | 仿真脚本参数缺失 | `run_sim`：`sim_script` 为空或脚本不存在 |
| `E010` | RTL 路径参数缺失 | `extract_interfaces` / `detect_cdc` / `run_formal` / `run_yosys_lint` / `suggest_mutations`：`rtl_file` 为空或文件不存在 |
| `E011` | 变异参数缺失 | `run_mutation`：`workdir` / `mutation_spec` 为空或路径不存在 |
| `E010` | `out_of_scope_ports` 的输入端口缺 `tie_off` |
| `E011` | 契约端口在 RTL 中不存在 |
| `E012` | 端口方向不符 |
| `E013` | 位域重叠 |
| `E014` | 位域超宽 |
| `E015` | 位域 `bits` 顺序写反（`hi<lo`）|

### 运行时类

| 码 | 工具 | 含义 |
|---|---|---|
| `E020` | `run_sim` | Verilator 版本 < 5.040 |
| `E017` | `run_sim` | cocotb 后端 `suite` 含非法字符。`suite` 被拼成 GNU make 的 `TESTS=<suite>` 递归变量赋值，值里的 `$(shell ...)` 会在 make 展开时执行任意命令（实测 `TESTS='$(shell echo PWNED)'` 真的跑了 `echo`），故只放行 `[A-Za-z0-9_.,-]` |
| `E021` | `run_sim` | 要求 slang 但缺失 |
| `E022` | `run_sim` | 仿真退出码非 0 |
| `E023` | `run_sim` | 套件静默跳过 |
| `E024` | `run_sim` | 要求波形却无有效产物（缺 `--trace` 时 verilator 静默忽略 `$dumpvars`）；或 `require_waveform` 与 `waveform` 矛盾 |
| `E025` | `run_sim` | `waveform_format=fst` 但环境缺 lz4 开发头文件，无法构建 `--trace-fst` |
| `E026` | `run_yosys_lint` / `run_formal` | `top` 不是严格 SV 标识符。`top` 被直接拼进 `yosys -p` 脚本，`;` 可串联任意 Yosys 命令（实测可通过 `write_verilog` 写任意文件），故拒绝一切非标识符输入 |
| `E030` | `run_mutation` | 残留变异未还原 |
| `E031` | `run_mutation` | 变异得分低于门槛 |
| `E032` | `run_mutation` | 同一 `workdir` 上已有另一次变异测试在进行（目录级互斥锁被占用）。`run_mutation` 会就地改写 RTL 再还原，重叠执行时后来者读到的是前者变异后的文本，`old` 匹配不上，每个变异体都退化成 `SKIP_UNMATCHED` —— 用户会看到「所有变异都没匹配上」这种与事实相反的结论（实测 6 线程并发：5 个报 SKIP_UNMATCHED，而同一输入串行时均为正常的 `SURVIVED`）。锁用 `O_CREAT\|O_EXCL` 原子创建而非 `fcntl.flock`（Windows 无 flock），被占用时立即报错而不阻塞（阻塞在 MCP 客户端看来像超时）。锁文件记录持有者 PID：只有该 PID **确定已死**（`os.kill(pid,0)` 抛 `ProcessLookupError`）才回收，否则一律按存活处理 —— 进程被 SIGKILL / MCP server 崩溃后残留的锁不会把工具永久锁在门外，同时也不会误删他人正持有的锁（误抢锁会让互斥保护彻底失效） |
| `E040` | `audit_harness` | 自审计护栏失效 |
| `E051` | `clean_pt_netlist` | 清理后仍残留黑盒实例 |

### 警告类

| 码 | 工具 | 含义 |
|---|---|---|
| `W001` | `validate_contract` | 可选 axi4_lite 信号未映射 |
| `W010` | `extract_interfaces` | 未检测到时钟，用默认值 |
| `W011` | `extract_interfaces` | 未检测到复位，用默认值 |
| `W012` | `extract_interfaces` | builtin 解析到 SV interface 端口，建议装 slang |
| `W013` | `extract_interfaces` | slang 回退对调用方可见 |
| `W017` | `index_repo` / `resolve_deps` | `` `include `` 的文件只在**大小写不敏感**文件系统上能解析 —— 仓库里实际文件名的大小写不同。这类代码在 Windows/macOS 能编译、在 Linux 失败，是最常见的跨平台陷阱；旧实现在此静默跳过，只表现为「依赖闭包不完整、零诊断」 |
| `W016` | `run_sim` | 日志里**没有任何** `== sim: <name> ==` 套件头 —— 脚本跑完了但没有任何断言/套件结果被验证。不判失败（可能只是编译/清屏脚本，且未指定 `expected_suites` 时零套件是合法情形），但必须告警，避免调用方把「脚本退出 0」当成「仿真验证通过」 |
| `W015` | `extract_interfaces` | 端口位宽表达式无法求值（典型 `logic [W-1:0]` 而参数 W 未定义）。该端口 width 报为 **0（未知）** 而非静默退化成 1 bit，并在 message 里给出原始表达式；下游据此走保守路径，避免用错误宽度生成 TB |
| `W014` | `run_sim` | `waveform=true` 却没产出波形文件（脚本可能不响应 `WAVE=1` / 缺 `--trace`）；`require_waveform=true` 会把它升级成 `E024` 硬错误 |
| `W050` | `render_visual_report` | HTML 标签不平衡 |
| `W051` | `render_visual_report` | 规则行数不一致 |
| `W052` | `render_visual_report` | `summary.total/passed/failed` 与 `checks` 实际统计不符（报告会印出自相矛盾的结论）|
| `W053` | `render_visual_report` | `overall_status` 与行级结论矛盾（PASS 却无一行通过 / FAIL 却无一行失败）|
| `W054` | `emit_testbench` | 输出端口位宽无法解析（typedef/interface 类型），wrapper 未连接该观察端口 |
| `W055` | `lint_tb` | 目录模式下没有匹配到任何候选文件（`tb_` 前缀 / `vip` / `driver`），"没检查"≠"检查通过" |
| `W056` | `emit_testbench` | DUT 还有其它总线接口未被该 TB 驱动/检查，其端口保持悬空 |
| `W057` | `emit_testbench` | 同一 RTL 文件里还有别的模块带相同协议接口，但 TB 只针对选中的那个 |
| `W058` | `index_repo` | 同一 module 在多个文件中定义（旧版本/备份残留），一起编译会 `Duplicate declaration` |
| `W060` | `parse_vivado_qor` | utilization 报告非空但未解析出任何资源行（表格格式可能不匹配；不假通过） |
| `W061` | `parse_yosys_stat` | stat 报告非空但未解析出 Number of cells/wires/wire bits、Chip area 或任何 cell 行（格式可能不匹配；返回 ok=False，绝不把「什么都没读到」当成功） |
| `W062` | `parse_yosys_stat` | nextpnr 报告非空但未解析出任何 Device utilisation 行（格式可能不匹配；返回 ok=False） |
| `W063` | `parse_dc_pt_qor` | QoR 报告非空但未解析出任何时序/面积指标（格式可能不匹配；返回 ok=False，timing_clean 为 None 表示未知而非「时序脏」） |
| `W064` | `run_formal` | 有界模型检查通过，但结论**只覆盖最初 `depth` 个周期**，不是完整时序证明。`run_formal` 用 `sat -seq <depth> -set-init-zero -prove-asserts` 展开设计：缺 `-seq` 时任何含寄存器的断言都会失败在 `Failed to import cell $dff to SAT database`（时序设计事实上完全无效）；缺 `-set-init-zero` 时寄存器初值被当作任意值，等于从不可达状态检查，会**假失败**（实测真不变量「计数器 0→3 循环、永不超过 3」被误报 FAIL）。但展开深度有限：实测 8 位自增计数器上的 `assert cnt != 200`（第 201 拍才翻转）在 `depth=10` 与 `depth=50` 下都报 SUCCESS（漏报），`depth=210` 才抓到，故通过时必须提示这不是全时序证明 |
| `E092` | `detect_cdc`：检测到**未同步**的跨时钟域采样（`sync_chain_depth == 1`，即目标时钟域只打了一拍就使用）。已沿同域下游寄存器回溯同步链深度：`depth>=2` 视为两级同步器形态（`synchronized=True, risk=LOW`）不告警；本码仅对单级跨域采样告警，提示人工确认是否需要加同步器。判定**会穿透组合逻辑**：跨域信号经 `$mux` / `$and` / `$or` 等纯组合单元中转时，仍会回溯到真正的跨域源寄存器并归属到它 —— 旧实现只在 FF 的 `\D` 恰好等于另一寄存器的 `\Q` 时才判跨域，中间隔一层组合逻辑就整条消失（实测 `wire muxed = sel ? src_q : 1'b0`、`s1 <= src_q & en`、`s1 <= src_q \| x` 三种写法全部得到 `crossing_count=0`，即「无 CDC 风险」的假阴性，而组合毛刺进另一时钟域正是 CDC 最危险的形态）。另需注意 Yosys 自动生成线名形如 `$0\s1[0:0]`，其 `\s` 在正则里是空白类，解析 `connect \D` 时必须用 `(\S+)` 而非 `\\(\S+)`，否则同样漏检 |
| `E093` | `detect_cdc`：**多 bit 总线被逐 bit 并行同步**。同一源向量的多个 bit 各自由独立触发器同步到目标域 —— 结构上与安全的两级同步器**完全一样**（`synchronized=True`、`unsynchronized_count=0`，故 `E092` 不会报），但语义不安全：各位在同一目标沿由各自触发器采样，源向量在传输中变化时接收端可能锁到**从未存在过**的中间值（典型：二进制计数器回绕）。静态判定依据是 RTLIL 里的 `WIDTH`/位选：向量整体同步为 `WIDTH N` + `D <向量名>`，逐 bit 同步为多个 `WIDTH 1` + `D <向量名> [i]`。修法：握手 / 异步 FIFO / 格雷码 |
| `E094` | `detect_cdc`：**异步复位跨时钟域**（复位由另一时钟域的寄存器驱动，却直接作用于本域触发器的 `ARST`/`RST`/`SET` 端）。D 通路可能完全正常，故 `E092`/`E093` 都看不见它。复位撤销相对目标时钟异步 -> 触发器可能在不同拍退出复位并进入亚稳态。修法：在目标域加两级复位同步器 |
| `W116` | `detect_cdc`：异步复位未经本域同步（多为**直接来自输入端口**的电源/按键复位）。这是标准 `async assert / sync deassert` 写法本身正常，但若该端口实际由**另一时钟域**驱动，撤销就是异步的，必须先同步 |
| `W117` | `trace_replay`：方向/信号匹配有歧义或缺失 —— 同一端口名在捕获范围内匹配到多个层次信号（取了最短路径）；没有匹配到任何 **INPUT**（激励为空，输出单独无法重现场景）；或没有匹配到任何 **OUTPUT**（驱动照常但**不做任何比对**，此时 `errs=0` 不能说明数据变换正确性 —— 与「无输入」对称，是「看起来成功的回放」）。需显式传 `inputs`/`outputs` 或收窄 `scope` |
| `W118` | `resolve_deps`：`` `include `` 的 header **同名歧义**（如 `ip_a/defs.svh` 与 `ip_b/defs.svh` 同时存在）。闭包无法裁决该带哪一份，**猜一个会让宏值不同**（编译能过但设计行为变了），比缺失更危险。此时 `closure_is_complete=false`，需在 `` `include `` 写完整相对路径或修正 `-I` 顺序 |
| `W120` | `emit_harness`：多端口 harness 生成时的接口覆盖告警。三种情形：①某标准总线协议**没有实现驱动**（端口只接成观察者，DUT 在该接口上保持空闲）；②`partial_handshake`（只有 valid 或只有 ready）无法握手，可能要显式等若干拍；③**未建模端口**（不属于任何已识别接口）被 tie 到非活跃值并观察输出 —— DUT 能 elaborate 能跑，但那些端口没有被激励。三者都是「夹具不完全」的如实披露，不是失败；但看到它们就不该把 `errs=0` 当成功能全部正确 |
| `E095` | 波形格式无法处理：输入是二进制格式（FST/LXT2/WLF）且**找不到** `fst2vcd` 转换器，或转换器执行失败。设 `FPGA_TOOLBOX_FST2VCD=/path/to/fst2vcd` 可启用透明转换；FST 是 Verilator `--trace-fst` 的推荐格式 |
| `E082` | `aggregate_seed_medians`：`runs` 为空列表。对 0 个 run 求种子中位数不构成结论，返回 ok=False（避免把「没有运行数据」当成「聚合成功」） |
| `E060` | `parse_vivado_qor` | 时序门禁失败：`min_fmax_ghz` 给定但 Fmax 低于下限，或无 clock period 无法推导 Fmax；fail-closed |
| `E061` | `parse_vivado_qor` | 时序门禁失败：`require_timing_clean=true` 但 WNS<0 或有 failing endpoints；fail-closed |
| `W101` | `copy_sandbox` / `index_repo` | `copy_sandbox`：被 include 的文件未进沙箱。`index_repo`：索引结果为空 —— 一个 RTL 文件都没找到（极可能 `project_root` 指错），或扫到 RTL 却解析出 0 个模块（纯宏/注释/加密 IP，或模块全在 `ifdef 里需要 `-D`）。旧行为这两种都返回 `ok=True` + 零诊断，调用方会把「路径指错」当成「仓库确实没模块」，错误在两步之后才以 `Module 'x' not found. Available: []` 暴露 |
| `W102` | `index_repo` | 例化了仓库内无定义的模块 |

### `eda_campaign` 专用（Synopsys 论文复跑）

| 码 | 含义 |
|---|---|
| `E046` | DC `UID-423` / 假成功报告（`<700B` 且仅 `No paths.`）|
| `E047` | `set_max_fanout` 施加在 net 对象报 `UID-119` |
| `E048` | K-2015.06 调用 `write_db` 报 `UID-530` |
| `E049` | `Received Signal 15` 或磁盘满 |
| `E050` | 旧 `simv` / 截断日志 |

### `coverage_gate` 专用（覆盖率门禁）

| 码 | 含义 |
|---|---|
| `E090` | 覆盖率报告无法解析（不是 `# SystemC::Coverage` 报告且 `verilator_coverage` 不可用）；fail-closed，绝不隐式通过 |
| `E091` | 覆盖率门禁失败：line/toggle/branch 覆盖率低于配置下限（`min_line`/`min_toggle`/`min_branch`） |

### `parse_quartus_qor` / `parse_openlane_qor` 专用（厂商与开源 QoR 失败面）

这两个工具的重点**不是解析数字，是识别失败的构建**。Quartus 在 fit 失败时、
OpenLane 在 DRC/LVS 失败时，都会写出一份字段齐全的报告；只看「能解析出资源」
会把失败的构建当成成功。

| 码 | 含义 |
|---|---|
| `E106` | Quartus Fitter 报错/失败（`Error (N)`、`Fitter failed`）；fit_summary 仍完整，资源数字不可当作成功证据 |
| `E107` | OpenLane 流程失败：`flow_errors > 0` 或 `lvs_errors > 0`（版图与网表不一致） |
| `E108` | OpenLane DRC 不干净，或在 `--require-drc-clean` 下找不到 DRC 字段（缺失证据 ≠ 通过） |
| `E109` | `emit_harness` 的 `cfg_values` 被拒绝：端口名在 DUT 上不存在（拼错会静默退回 `1'b1` 保活常量）、目标端口不是 input、值不是整数/为负、或值超出端口位宽（SystemVerilog 会**静默截断**赋值）。配置值有错时整体失败而不生成 harness —— 否则会得到一份「配置了错误值但 `errs=0`」的假通过 |

`E060`（Fmax/WNS 低于门限）/ `E061`（时序不干净）与 Vivado 侧共用语义。

### `lint_constraints` 专用（XDC/SDC 约束防静默通过）

约束文件是「静默通过」重灾区：端口名拼错时 Vivado/DC 只报
`WARNING: No ports matched` 然后**继续跑完**，时序报告里所有路径
unconstrained、WNS/TNS 全为 0，看起来完美。本工具只查**语法合法但语义空转**
的写法：

| 码 | 含义 |
|---|---|
| `E100` | `create_clock` 指向 RTL 顶层不存在的端口（给 `--rtl-file` 时启用；附最接近候选名） |
| `E101` | `create_clock` 缺 `-period`，或 `-period` 非正数（该时钟被忽略） |
| `E102` | `-clock`/`-source`/`[get_clocks]` 引用从未 `create_clock` 的时钟（约束被静默丢弃） |
| `E103` | 同一对象被多次 `create_clock`（后者静默覆盖前者） |
| `E104` | `create_generated_clock` 缺 `-source`（无法推导，通常被忽略） |
| `E105` | **整个被扫描集合**无任何 `create_clock`；全部路径 unconstrained —— fail-closed |
| `W110` | 单个文件内无 `create_clock`（把一个设计拆到多个 xdc 是合法写法，故仅 warning） |
| `W111` | `set_false_path` 两端都用 `all_clocks`/`all_registers`（几乎放过整个设计） |
| `W112` | `set_max_delay -datapath_only` 掩码 CDC 却没有任何时钟组/false path 声明 |
| `W113` | 目录模式下没找到任何约束文件（「没检查」≠「检查通过」） |
| `W114` | RTL 里的时钟端口未被任何 `create_clock` 覆盖 |
| `W115` | `set_input_delay`/`set_output_delay` 缺 `-clock`（延迟不挂任何时钟域，无效） |

### `parse_yosys_lint` 专用（综合侧 Lint 门禁）

| 码 | 含义 |
|---|---|
| `E070` | 综合推断出 Latch（`Latch inferred` / `$dlatch` / `$_DLATCH_*` cell）；仿真可能碰巧通过，综合后行为不确定 —— fail-closed |
| `E071` | 检测到组合环（`combinational loop`）；不可时序收敛 —— fail-closed |
| `E052` | `run_yosys_lint` 跑 Yosys 综合超时（`timeout` 秒） |
| `E072` | Yosys 前端非零退出（语法/结构错误，没综合成）—— 不能算「综合干净」通过 |
| `E080` | `run_formal`：断言被证伪（Yosys 日志 `model found: FAIL`）。**注意 Yosys 此时退出码仍为 0**，所以必须从日志判定，不能看 returncode |
| `E081` | `run_formal`：无法判定证明结果（日志既无 SUCCESS 也无 FAIL），或 RTL 里**没有任何 assert**（Yosys 对零断言也打印 SUCCESS = 空洞真）。验证了 0 条性质不是通过 |

**反例闭环（P1-1）**：断言被证伪时，`run_formal` 用 `sat -dump_vcd` 导出 SAT
模型并解析成 `data.counterexample`：

| 字段 | 含义 |
|---|---|
| `violation_time` | assert 首次求值为假的那一拍（`EN=1` 且 `CHECK=0`） |
| `snapshot_time` | 违规拍的**前一拍** —— 时钟沿断言采样沿之前的值，取违规拍本身会看到更新后的值 |
| `snapshot` | 该拍的全体寄存器取值，向量附 `decimal` |
| `asserts` | 每条断言的 `$formal$<file>:<line>$<col>` 名与首个违规时刻 |
| `trace` | 翻转过（非常量）的信号时间线，常量信号已过滤 |

实现细节（含踩过的坑）：`-dump_vcd` 必须配 `-show-all`，否则 VCD 里只有 `#0`
和 `#1` 两拍、时间线被截断。信号极性是 `CHECK=1 表示断言成立`（0 才违规），
最初按相反理解写，把每个通过的拍都报成违规。

---

## 5. 三种调用方式

### Python

```python
from fpga_toolbox import call_tool, list_tool_schemas

r = call_tool("extract_interfaces", {"rtl_file": "dut.sv"})
if r["ok"]:
    print(r["data"]["modules"][0]["interfaces"])
```

### CLI

```bash
python3 -m fpga_toolbox list                          # 列出所有工具
python3 -m fpga_toolbox schemas                       # 导出 MCP JSON Schema
python3 -m fpga_toolbox extract_interfaces --rtl-file dut.sv
python3 -m fpga_toolbox @params.json                  # 从 JSON 文件传参
```

### MCP（stdio 服务 + 客户端接入）

内置零依赖 MCP server，不需要安装任何 MCP SDK：

```bash
python3 -m fpga_toolbox serve-mcp          # 在 stdio 上服务
```

Claude Desktop / Cursor 的 `mcpServers` 配置：

```json
{
  "mcpServers": {
    "fpga-toolbox": {
      "command": "python3",
      "args": ["-m", "fpga_toolbox", "serve-mcp"]
    }
  }
}
```

协议能力：

| 方法 | 说明 |
|---|---|
| `initialize` | 版本协商：`2025-06-18` / `2025-03-26` / `2024-11-05` / `2024-10-07`，未知版本回落最新 |
| `tools/list` / `tools/call` | 32 个工具；响应同时含 `content[0].text` 与 **`structuredContent`** |
| `resources/list` / `resources/read` | 只读上下文：诊断码速查表、11 类协议规范、工具清单 |
| `prompts/list` / `prompts/get` | `rtl-to-mutation-audit` / `debug-failing-simulation` / `analyze-eda-campaign` |

`structuredContent` 与 `content[0].text` 内容**完全一致**：强类型客户端直接读前者
（不用再解析文本里的 JSON），只认文本的客户端读后者。两个出口都填，才不会让其中
一半客户端拿到空结构。

resources 的内容来自仓库内的**唯一事实源**（`docs/FEATURES.md` 的诊断码表、
`canonical_iface.py` 的协议声明），不额外维护副本，因此不会与代码漂移。

三条硬约定（都是实现时踩过的坑）：

1. **stdout 只能有协议消息** —— 工具执行期间 `sys.stdout` 临时重定向到 stderr。
   否则工具里任何 `print` 都会污染协议流，客户端只表现为「工具超时」。
2. **工具失败 ≠ 协议失败** —— `ok: false` 返回正常响应 + `isError: true`，
   完整 `ToolResult` 在 `content` / `structuredContent` 里。走 JSON-RPC error
   会被客户端当成传输故障并重试。
3. **一条坏消息不能杀死 server** —— `-32700` / `-32601` / `-32602` 之后继续服务。

---

## 6. 边界与已知限制

诚实记录，避免误用：

- **`emit_testbench` 契约路径**只生成 AXI4-Lite wrapper。纯 APB 设备会明确拒绝
  （`Spec has no AXI4-Lite boundary`），不会生成坏产物。
- **多协议 TB 是定宽模型**：`ddr4` 模板固定 64 位数据总线（地址高 3 位编码命令，
  与位宽强耦合）；`ddr3` 的地址/数据位宽可随接口推断。DUT 位宽严重不符时会
  被端口校验拦下，但不会自动适配全部协议变体。
- **`eda_campaign`** 是库模块（不注册为工具），面向 Synopsys VCS/DC/PT 的论文
  复跑流程，需要远端环境，本地只做日志解析与网表处理。
- **`copy_sandbox` 不解析 include 依赖**，只复制调用方显式列出的文件；
  缺依赖时通过 `include_warnings`（`W101`）提醒，不自动补全。
- **Verilator < 5.040** 的跨文件 virtual interface 有缺陷，`run_sim` 会拒绝。

---

## 7. 相关文档

- [`docs/EXAMPLES.md`](EXAMPLES.md) — 端到端可运行示例（含真实输出）
- [`docs/EXAMPLES.html`](EXAMPLES.html) — 示例集 HTML 版（侧栏目录 + 页内搜索，可离线打开）
- [`docs/TEST_REPORT_AND_PLAN.md`](TEST_REPORT_AND_PLAN.md) — 全工具实测结果
- [`docs/eda-tutorials/`](eda-tutorials/) — Synopsys 工具手册与论文复跑指南
- [`changelog/INDEX.md`](../changelog/INDEX.md) — 缺陷修复记录（每篇含现象 / 根因 / 修复 / 验证）
- [`README.md`](../README.md) — 项目概览与快速开始

> 本手册的 HTML 版：[`FEATURES.html`](FEATURES.html)（由本文件生成，勿直接编辑）

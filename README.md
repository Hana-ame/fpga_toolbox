# fpga_toolbox v0.19.0 — 融合版 AI Agent FPGA 验证工具箱

将 **`fpga_toolbox`** 的 AI Agent / MCP 控制面与 **`agent/verilog`** 沉淀出的硬件验证与反静默通过护栏融为一体：

- **控制面（零 EDA 强依赖，仅 PyYAML）**：32 个原子工具统一走 `ToolResult(ok / tool / data / diagnostics / error)` 信封，自动导出 MCP JSON Schema 与 CLI 子命令。
- **验证与防假通过护栏**：支持 APB 协议分类、SV `interface/modport` 识别与可选 `slang` AST 后端、位域契约校验（兼容 `apb-regfile-spec/v2`）、三套静态反踩坑 Lint（时钟竞争 / AXI 握手 / 静默通过）、参数化变异测试（`try/finally` 强还原 + 残留拦截）、Verilator ≥ 5.040 封装与故障注入自审计。
- **参考靶场（`examples/axi_apb_ref/`）**：完整保留原 `agent/verilog` 的 AXI4-Lite ↔ APB 串行/并发桥、25 个 Verilator 测试套件、VIP/UVM-lite 与 `regfile_spec.json` 作为跨库集成回归基准。

## 安装

**运行时依赖只有 PyYAML**（EDA 工具如 yosys / verilator / slang 都是可选的，
缺失时对应工具会透明降级并给出说明，不会静默返回空结果）。

### 从 Git 仓库安装（当前推荐）

包尚未发布到 PyPI，直接从仓库装：

```bash
pip install "fpga-toolbox @ git+https://github.com/Hana-ame/fpga_toolbox.git"
```

或者克隆后本地装（可编辑模式，适合要改代码的场景）：

```bash
git clone https://github.com/Hana-ame/fpga_toolbox.git
cd fpga_toolbox
pip install -e .
```

装好后两个入口都可用：

```bash
fpga-toolbox list              # 控制台脚本
python3 -m fpga_toolbox list   # 等价的模块入口
```

> **不需要安装**也能用：仓库根目录下 `python3 -m fpga_toolbox <工具名>` 直接可用。
> `pip install` 主要解决「在别的目录 / 别的项目里调用」以及 MCP 客户端配置
> （客户端要一个稳定的 `command`，不能依赖当前工作目录）。

## 32 个原子工具一览

| # | 工具 | 职责 |
|---|---|---|
| 1 | `index_repo` | 解析 RTL 仓库模块、例化关系与头文件索引 |
| 2 | `resolve_deps` | BFS 计算目标模块传递依赖闭包与 DAG 边 |
| 3 | `copy_sandbox` | 带防误删保护与 SHA-256 校验的沙箱隔离复制 |
| 4 | `extract_interfaces` | 抽取 AXI4-Lite / AXI4-Full / AXI4-Stream / APB / AHB-Lite / DDR3 / DDR4 / DDR5 / HBM / PCIe / SPI / Ethernet / SV `interface` 与时钟复位（支持可选 `slang` AST）。命名风格由「标准接口 + 绑定层」统一处理（`i_psel` / `psel_i` / `p_sel` / `s0_psel` / `mem_ddr3_dq_out` 均可绑定），双向信号拆分见 `split_port_map` |
| 5 | `validate_contract` | 校验 YAML/JSON 边界契约与 `apb-regfile-spec/v2` 位域规则（E000–E015，E015 为位域 bits 顺序反了 hi<lo 的专门提示） |
| 6 | `emit_testbench` | 契约路径：生成 SV wrapper / SVA / bind 与含写回读、反压压测的 cocotb 测试平台；`protocol=` 路径：直接从 RTL 生成自检 SV testbench + Verilator 运行脚本，支持 `apb`/`axi4`/`axi4_stream`/`ahb_lite`/`ddr3`/`ddr4`/`ddr5`/`hbm`/`pcie`/`spi`/`ethernet`（PCIe 自动展开 Gen3·4·5 × x1·x4·x16 共 9 套件） |
| 7 | `normalize_sim_result` | 归一化 cocotb XML/JSON、SVA 日志与 Verilator 多套件日志（含逐套件身份核对） |
| 8 | `render_visual_report` | 渲染独立 SVG 拓扑 + HTML 规则审计看板，内置 HTML 标签与行数一致性自检 |
| 9 | `lint_tb` | 静态反踩坑检查：时钟沿竞争（C1–C2）、AXI 握手死锁（R1–R4）、静默通过（S1–S4，含 SV 测试台「只 `$display` 无判定」）|
| 10 | `run_sim` | 封装 Verilator ≥ 5.040 + slang 仿真、`stdbuf` 日志保活与逐套件身份校验 |
| 11 | `run_mutation` | 参数化 RTL 变异测试，含 `try/finally` 强还原与残留变异拦截（E030） |
| 12 | `clean_pt_netlist` | 清理 DC 网表中未解析的参数化黑盒（`RDBUS`/`CLKCROSSBUS`/`CLKCROSSDFF`）并插入标量 tie-off，使 PrimeTime `link_design` 可通过 |
| 13 | `audit_harness` | 故障注入式自审计（A1–A22），证明验证护栏出错时不会静默通过 |
| 14–17 | `parse_uvm_log` / `parse_dc_pt_qor` / `aggregate_seed_medians` / `generate_remote_run_script` | 商业 EDA 日志解析（VCS/UVM、DC/PT QoR）、多 seed 中位数聚合、远端启动脚本生成 —— 均无需 EDA 许可证 |
| 18 | `suggest_mutations` | 自动生成变异规格：解析 RTL 按结构产出 `mutation_runner` 可直接消费的变异（比较/边界/逻辑/位运算算子），解决手写 `mutations.yaml` 成本高 |
| 19–27 | `coverage_gate` / `parse_vivado_qor` / `parse_yosys_stat` / `parse_yosys_lint` / `run_yosys_lint` / `detect_cdc`（含多 bit 总线逐 bit 同步 `E093`、异步复位跨域 `E094`） / `run_formal` / `clean_pt_netlist`（见 12 行）/ **`lint_constraints`** | EDA 控制面：覆盖率门禁、厂商 QoR 解析、综合 lint、CDC 检测、形式验证，以及 **XDC/SDC 约束防静默通过 lint**（拼错端口/无时钟/引用未创建时钟） |
| 28–32 | **`emit_harness`** / **`trace_replay`** / **`compare_harness_transactions`** / **`diagnose_waveform`** / **`parse_openlane_qor`** | 分段测试夹具底座：`emit_harness` 机械绑定**每一个** DUT 端口（零悬空，区别于 `emit_testbench` 只驱动单一协议、其余端口悬空），按每个接口的协议与角色（Master/Slave）挂 BFM，支持 `phases` 多阶段编排（先配寄存器 → 再并发灌数据流）、多时钟各自翻转；`trace_replay` 切面录制→回放→比对（支持随机反压注入与参数变异，`compare_replay_observed` 跳过 X/Z 并容忍一拍偏移、保留判别真变异的能力）；`compare_harness_transactions` 解析 `HARNESS_TXN` 与 golden model 对账；`diagnose_waveform` 见协议能力表；`parse_openlane_qor` 见 `E106–E108` |

### 多总线原生测试台（`protocol=`）

不需要写契约，直接从 RTL 端口（内置 token 解析器，装了 slang 时用其 AST 增强）生成可编译、自检的 SystemVerilog testbench 与 Verilator 运行脚本：

```bash
python3 -m fpga_toolbox emit_testbench \
  --rtl-file examples/multi_bus_ref/pcie_tlp_ep.sv \
  --out-dir /tmp/tb_pcie --protocol pcie
bash /tmp/tb_pcie/run_pcie_tlp_ep_pcie.sh all     # Gen3/4/5 × x1/x4/x16 共 9 套件
```

`protocol` 支持 `apb` / `axi4` / `axi4_stream` / `ahb_lite` / `ddr3` / `ddr4` / `ddr5` / `hbm` / `pcie` / `spi` / `ethernet` / `auto`。
每个生成的 TB 都以 `[CHECK] id=... | proto=... | status=PASS|FAIL` 输出逐笔事务结果，
`normalize_sim_result` 会把这些行解析成 rule 级 check。

`examples/multi_bus_ref/` 是配套靶场：11 类协议 RTL + `complex_datapath/`（AXI4-64↔APB32、
AXI4 OoO 重排、PCIe repack loopback）+ `full_conversion_suite/`（可配 `BUF_CYCS=0/2/4` 的
APB→AXI4 / PCIe→AXI4 / AXI4→DDR3）+ `soc_fabric/`（SPI/ETH/PM/LTSSM）+ `omni_hub/`。

### 真实开源 IP 压测

自造的 `examples/` 夹具与工具是**一起设计**的，会系统性地遗漏真实写法。
`scripts/stress_real_ip.py` 用第三方 RTL 交叉验证：

```bash
python3 scripts/stress_real_ip.py            # PicoRV32 + Ibex，28 项断言
python3 scripts/stress_real_ip.py --ip ibex  # 单个 IP
```

断言的是**来自该 IP 的具体事实**（顶层端口数、时钟/复位是否识别、单时钟不得
误报跨域），不是只断言 `ok=True`。网络不可用时 SKIP 且 exit 0。
它已经抓到过真实缺陷：`rst_ni`（lowRISC 命名惯例）认不出复位。

### 诊断码补充

除工具表里的 `E000–E015` / `W001` / `W010–W013` / `W050–W058` / `W101` 外：

- `W102` — `index_repo` 检出「形态上是例化、但仓库内无定义」的模块（厂商 IP / 加密 IP /
  未克隆子模块）。此时 `resolve_deps` 会返回 `closure_is_complete: false`，明确告知依赖
  闭包不完整，不要把该文件清单直接当作可编译沙箱。

**`lint_constraints`（XDC/SDC 约束防静默通过）专用码 `E100–E105` / `W110–W115`**：

约束文件是「静默通过」重灾区 —— 端口名拼错时 Vivado/DC 只报
`WARNING: No ports matched` 然后继续跑完，时序报告里所有路径 unconstrained、
WNS/TNS 全为 0，看起来完美。本工具只查**语法合法但语义空转**的写法：

| 码 | 含义 |
|---|---|
| `E100` | `create_clock` 指向 RTL 顶层不存在的端口（给 `--rtl-file` 时启用；附最接近的候选名） |
| `E101` | `create_clock` 缺 `-period`，或 `-period` 非正数（该时钟被忽略） |
| `E102` | `-clock`/`-source`/`[get_clocks]` 引用了从未 `create_clock` 的时钟（约束被静默丢弃） |
| `E103` | 同一对象被多次 `create_clock`（后者静默覆盖前者） |
| `E104` | `create_generated_clock` 缺 `-source`（无法推导，通常被忽略） |
| `E105` | **整个被扫描集合**无任何 `create_clock`；全部路径 unconstrained，时序报告「干净」是幻觉（fail-closed） |
| `W110` | 整个文件没有任何 `create_clock`（所有路径 unconstrained） |
| `W111` | `set_false_path` 两端都用 `all_clocks`/`all_registers`（几乎放过整个设计） |
| `W112` | `set_max_delay -datapath_only` 掩码 CDC 却没有任何时钟组/false path 声明 |
| `W113` | 目录模式下没找到任何约束文件（「没检查」≠「检查通过」） |
| `W114` | RTL 里的时钟端口未被任何 `create_clock` 覆盖 |
| `W115` | `set_input_delay`/`set_output_delay` 缺 `-clock`（延迟不挂任何时钟域，无效） |

**`parse_quartus_qor` / `parse_openlane_qor`（厂商与开源综合/流片 QoR）专用码 `E106–E108`**：

这两个工具的核心不是「解析出数字」，而是**识别失败的构建** —— 因为 Quartus
在 fit 失败时、OpenLane 在 DRC/LVS 失败时，**都会写出一份字段齐全的报告**。
只看「能解析出资源」会把失败的构建当成成功。

| 码 | 含义 |
|---|---|
| `E106` | Quartus Fitter 报错/失败（`Error (N)`、`Fitter failed`）；此时 fit_summary 仍然完整，资源数字不可当作成功证据 |
| `E107` | OpenLane 流片流程失败：`flow_errors > 0` 或 `lvs_errors > 0`（版图与网表不一致） |
| `E108` | OpenLane DRC 不干净（`drc_violations != 0`），或在 `--require-drc-clean` 下**找不到 DRC 字段**（缺失证据 ≠ 通过） |

`E060`（Fmax/WNS 低于门限）与 `E061`（时序不干净）与 Vivado 侧共用同一语义。

**`eda_campaign`（Synopsys VCS/DC/PT 论文复跑集成）专用码 `E046–E050`**：

| 码 | 含义 |
|---|---|
| `E046` | DC K-2015.06 `UID-423`，或输出 <700B 且仅含 `No paths.` 的假成功报告 |
| `E047` | `set_max_fanout` 施加在 net 对象报 `UID-119` |
| `E048` | K-2015.06 调用 `write_db` / `-format db` 报 `UID-530` |
| `E049` | `Received Signal 15` 或 `No space left on device` |
| `E050` | 旧 `simv` / 截断日志（少于 3 行或缺 `UVM_ERROR :` 汇总）|
| `E051` | `clean_pt_netlist` 清理后输出网表仍残留黑盒实例（实例语法未被匹配，PT 仍会 link 失败）|

> 注：这批码原设计用 `E040–E045`，但 `E040` 已被 `audit_harness` 占用（自审计护栏失效），
> 故整体平移至空闲的 `E046–E050`，避免同一码两种语义。

## 作为 MCP 服务接入 Agent 客户端

`serve-mcp` 在 **stdio** 上提供 MCP（JSON-RPC 2.0）服务，让 Claude Desktop / Cursor
等客户端直接调用这 32 个原子工具。**零外部依赖** —— 只用标准库，不需要装任何
MCP SDK，与「仅 PyYAML」的部署口径一致。

### Claude Desktop

编辑 `claude_desktop_config.json`（macOS: `~/Library/Application Support/Claude/`；
Windows: `%APPDATA%\Claude\`）：

```json
{
  "mcpServers": {
    "fpga-toolbox": {
      "command": "python3",
      "args": ["-m", "fpga_toolbox", "serve-mcp"],
      "cwd": "/absolute/path/to/fpga_toolbox"
    }
  }
}
```

> `cwd` 指向仓库根目录（或 `pip install` 的 `site-packages` 上一层已无关紧要时
> 可省略）。MCP 客户端启动子进程时**不继承你终端的当前目录**，缺 `cwd` 且包未
> 安装时服务会以 `No module named 'fpga_toolbox'` 立即退出，客户端侧表现为
> 「工具列表为空」——没有任何报错提示，很容易误判成配置没生效。

### Cursor

`~/.cursor/mcp.json`（或项目内 `.cursor/mcp.json`），格式同上：

```json
{
  "mcpServers": {
    "fpga-toolbox": {
      "command": "python3",
      "args": ["-m", "fpga_toolbox", "serve-mcp"],
      "cwd": "/absolute/path/to/fpga_toolbox"
    }
  }
}
```

### CLI 冒烟

```bash
# 握手 + 列工具
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | python3 -m fpga_toolbox serve-mcp
```

### 协议能力

| 方法 | 说明 |
|---|---|
| `initialize` | 版本协商（支持 2025-06-18 / 2025-03-26 / 2024-11-05 / 2024-10-07，未知版本回落最新） |
| `tools/list` / `tools/call` | 32 个工具；结果同时给出 `content[0].text` 与 **`structuredContent`**（强类型客户端可直读） |
| `resources/list` / `resources/read` | 只读上下文：诊断码速查表、11 类协议规范、工具清单 |
| `diagnose_waveform` | **波形诊断工具**：把 VCD 压缩成文本结论 —— 首个 X/Z 传播点（信号+时刻）、握手死锁窗口（VALID 拉高后 READY 从未拉高）、恒定信号；零外部依赖 |
| `prompts/list` / `prompts/get` | 标准流程：`rtl-to-mutation-audit`、`debug-failing-simulation`、`analyze-eda-campaign` |
| `ping` / `shutdown` / `exit` | 健康检查与优雅退出（另支持 JSON-RPC 批量请求） |

三条硬约定：

1. **stdout 只承载协议消息** —— 工具执行期间的 `print` 会临时重定向到 stderr，
   否则客户端解析失败后只会表现为「工具超时」。
2. **工具失败 ≠ 协议失败** —— `ok:false` 走正常响应 + `isError:true`，完整
   `ToolResult` 信封在 `content` 与 `structuredContent` 里。
3. **一条坏消息不能杀死 server** —— 坏 JSON 回 `-32700`、未知方法回 `-32601`、
   非法参数回 `-32602`，之后继续服务。

## 快速验证与测试

```bash
pip install pyyaml
python3 tests/test_regression.py
python3 tests/test_fusion_and_cross_repo.py
python3 -m fpga_toolbox audit_harness
python3 -m fpga_toolbox list
```

### 两条测试运行方式

测试是**顶层 `def test_*()` 函数**（每个文件自带 `main()`），不是
`unittest.TestCase`。因此：

```bash
# 方式 A：pytest（推荐，一次跑全部套件）
pip install pytest
python3 -m pytest tests/ -q

# 方式 B：单文件直跑（CI 就是这么跑的，零测试框架依赖）
python3 tests/test_regression.py
```

> ⚠️ **不要用 `python3 -m unittest discover`** —— 它基于 `TestCase` 类发现，
> 对本仓库会显示 `Ran 0 tests`（假绿）。`pytest` 已列入
> `[project.optional-dependencies].dev`。

### 六层不变量门禁

```bash
python3 scripts/verify_invariants.py --fast   # 5 层（跳过函数覆盖率）
python3 scripts/verify_invariants.py --full   # 6 层，含 100% 函数覆盖率
```

## 离线文档

### 功能手册与示例

Markdown 是唯一事实源，HTML 由它派生（带侧栏目录 + 页内搜索，完全自包含、
双击即可离线打开）。

| Markdown | HTML | 内容 |
|---|---|---|
| [`docs/FEATURES.md`](docs/FEATURES.md) | [`docs/FEATURES.html`](docs/FEATURES.html) | **功能手册**：32 个工具的用途、参数与真实输出，诊断码总表，三种调用方式，边界与已知限制 |
| [`docs/EXAMPLES.md`](docs/EXAMPLES.md) | [`docs/EXAMPLES.html`](docs/EXAMPLES.html) | **示例集**：10 个可直接运行的端到端示例（契约生成链、多协议 TB、静默通过检测、变异测试、三源日志归一化、PT 网表清理、自审计、沙箱逃逸） |

重新生成 HTML（改了 md 之后必须执行，CI 会校验同步）：

```bash
python3 docs/build_docs_html.py           # 生成
python3 docs/build_docs_html.py --check   # 校验是否同步
```

### EDA 工具资料

`docs/eda-tutorials/` 存放可直接用浏览器打开的离线资料（纯文档，不含代码）：

| 文件 | 内容 |
|---|---|
| [`eda-tools-dark-guide.html`](docs/eda-tutorials/eda-tools-dark-guide.html) | Synopsys 六大 EDA 工具的指令、Flag、参数范围与错误码参考（夜间版） |
| [`paper-repro-guide.html`](docs/eda-tutorials/paper-repro-guide.html) | Paper 1 (DLR-MAC) / Paper 2 (RS+GBN) 实验复跑教程解读 |
| [`multi_bus_verification_report.html`](docs/eda-tutorials/multi_bus_verification_report.html) | 六接口全向核心（`examples/multi_bus_ref/omni_hub/`）的验证审计报告 |
| [`EXPERIMENT_REPRO_GUIDE.md`](docs/eda-tutorials/EXPERIMENT_REPRO_GUIDE.md) | Synopsys VCS/DC/PT 集成方案（对应 `fpga_toolbox.eda_campaign` 库模块，已实现并接入 CI） |

另见 [`docs/TEST_REPORT_AND_PLAN.md`](docs/TEST_REPORT_AND_PLAN.md) 与
[`docs/verification-schemes-report.html`](docs/verification-schemes-report.html)。

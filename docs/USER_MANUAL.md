# `fpga_toolbox` 完整使用说明书、设计原理与实战示例

> 版本：`v0.19.0`（32 个注册原子工具 · 12 类总线协议 · 100% 函数测试覆盖率 · Verilator 5.054 + slang 12.2 + cocotb 2.1.0 + Synopsys VCS/DC/PT 自动化）

---

## 1. 设计原理与核心架构

`fpga_toolbox` 的核心设计思想是 **“确定性验证流水线（Deterministic Verification Pipeline）”**——把 RTL 静态分析、契约校验、测试台生成、仿真防呆、变异杀伤与可视化审计拆解为 **18 个无状态原子工具**，所有工具统一返回结构化信封：

```json
{
  "ok": true,
  "tool": "<tool_name>",
  "data": { ... },
  "diagnostics": [ { "severity": "WARNING|ERROR", "code": "W013|E040", "path": "...", "message": "..." } ],
  "error": null
}
```

### 四大核心机制原理

1. **双后端 AST 解析（`core/sv_parser.py` + `iface_extractor.py`）**：
   - 优先调用 `slang 12.2` 获取工业级 IEEE 1800 SystemVerilog AST（自动处理跨文件 `import pkg::*;`、宏与参数求值）；无 `slang` 时显式降级到内置词法/递归下降解析器（支持 ANSI 与 Verilog-1995 非 ANSI 模块，并发出 `W013` 告警，绝不静默降级）。
   - 按「标准接口 + 绑定层」匹配 12 类总线协议（`axi4_lite`、`axi4`、`axi4_stream`、`apb`、`ahb_lite`、`ddr3`、`ddr4`、`ddr5`、`hbm`、`pcie`、`spi`、`ethernet`），输出规范端口映射 `port_map`、真实方向/位宽表 `port_details`、以及双向拆分的 `split_port_map`。命名风格（`i_psel` / `psel_i` / `p_sel` / `s0_psel` / `PSel` / `mem_ddr3_dq_out`）由绑定层统一处理，详见 `FEATURES.md` 的「标准接口 + 绑定层」一节。
2. **双路径测试台生成（`tb_emitter.py` + `protocol_tb_emitter.py`）**：
   - **契约路径（AXI4-Lite / 双侧 AXI4-Lite↔APB 桥）**：由 YAML/JSON 寄存器契约编译为不可变 `CompiledUnitIR`，生成隔离 wrapper、SVA 协议检查器（含 `[SVA:HBEAT]` 心跳防静默通过）、bind 文件、cocotb 测试台、自包含 `Makefile`；检测到双侧 APB master 时自动生成 `{mod}_apb_slave_model.sv` 彻底消除 `WIDTHEXPAND` 与 `P_003` 超时。
   - **多协议自动路径（`protocol="auto"`）**：直接从 `slang` AST 生成显式端口连接（无 `.*` 隐式编译错）、位宽自适应、复位极性自适应（兼容高/低有效复位）的自检 SV 测试台与增量编译 Verilator 运行脚本（PCIe 自动生成 Gen3/4/5 × x1/x4/x16 共 9 档）。
3. **五层防“假通过”守卫（`tb_linter.py` + `sim_runner.py` + `result_normalizer.py` + `mutation_runner.py`）**：
   - `lint_tb` 拦截时钟/复位错误（`C1/C2`）、单边握手死等（`R2/R3/R4`）与静默通过（`S1–S4`）。
   - `run_sim` 强制 `stdbuf -oL -eL` 保日志，校验每个命名套件的身份（`suite_identity`），拒绝截断日志与缺失汇总（`VERILATOR_NO_SUMMARY` / `COCOTB_INCOMPLETE`），并校验波形新鲜度（`E024` / `W014`）。
   - `run_mutation` 真实修改 DUT 源码 → 触发重编译与回归 → 在 `try/finally` 中逐字节恢复（兼容非 UTF-8 编码）并检查 `E030` 残余变异。
4. **Synopsys 商用签核桥接（`eda_campaign.py`）**：
   - 内置 VCS/UVM 1.2 黄金正则解析与旧 `simv` 拦截（`E050`）、DC K-2015.06 多时钟组最差 WNS/总违例汇总及 `UID-423`/`UID-119`/`UID-530` 陷阱拦截（`E046`–`E049`）、PrimeTime 参数化黑盒清理（支持 Verilog 转义标识符如 `\u_rd/0` 并逐根输出标量 `assign = 1'b0;`）。

---

## 2. 安装与环境准备

```bash
# 1. 进入仓库目录（Python >= 3.10，依赖 PyYAML）
cd fpga_toolbox-main
export PYTHONPATH="$(pwd):$PYTHONPATH"

# 2. （可选）挂载离线/本地 EDA 工具链
export PATH="$HOME/.local/verilator/bin:$HOME/.local/bin:$PATH"

# 3. 确认工具注册表与环境探活
python3 -m fpga_toolbox list
python3 -m fpga_toolbox audit_harness

# 4. （可选）作为 MCP 服务接入 Agent 客户端
python3 -m fpga_toolbox serve-mcp
```

### MCP 服务入口（`serve-mcp`）

`serve-mcp` 在 **stdio** 上提供 MCP（Model Context Protocol，JSON-RPC 2.0）
服务，让 Agent 客户端直接调用这 32 个原子工具。**零外部依赖** —— 只用标准库，
不需要安装 `mcp` 包，与「仅 PyYAML」的部署口径一致。

Claude Desktop 配置示例（`claude_desktop_config.json`）：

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

支持的方法：`initialize` / `notifications/initialized` / `tools/list` /
`tools/call` / `ping` / `shutdown` / `exit`。

协议行为有三条硬约定（都是实现时踩过的坑）：

1. **stdout 只能有协议消息**。工具执行期间任何 `print` 都会被临时重定向到
   stderr，否则客户端解析失败后只会表现为「工具超时」。
2. **工具失败不是协议失败**。工具返回 `ok: false` 时，`tools/call` 仍是正常
   响应（`isError: true`），完整 `ToolResult` 信封在 `content[0].text` 里。
3. **一条坏消息不能杀死 server**。坏 JSON 回 `-32700`、未知方法回 `-32601`、
   非法参数回 `-32602`，之后继续服务。

```bash
# 手工冒烟：列工具
echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
  | python3 -m fpga_toolbox serve-mcp
```

---

## 3. 32 个注册原子工具使用说明

支持三种调用方式：
- **统一 CLI**：`python3 -m fpga_toolbox <tool_name> --param value`（object/array 参数支持 `@file.json` 或行内 JSON）
- **单文件直跑**：`python3 fpga_toolbox/<module>.py --param value`
- **Python / MCP 调用**：`from fpga_toolbox.registry import call_tool; call_tool("<tool_name>", {...})`

| # | 工具名 | 核心参数 | 作用与典型输出 |
|---|---|---|---|
| 1 | `index_repo` | `--project-root` | 扫描全仓 SV/V 模块依赖图，标记未知实例化（`W102`） |
| 2 | `resolve_deps` | `--target-module [--project-root] [--repo-index]` | 计算顶层模块编译依赖闭包与排序文件清单 |
| 3 | `copy_sandbox` | `--project-root --relative-files --sandbox-dir` | 带符号链接逃逸拦截与安全标记校验的沙箱隔离拷贝 |
| 4 | `extract_interfaces` | `--rtl-file [--parser-backend auto\|slang\|builtin] [--emit-draft-yaml]` | 提取时钟/复位/12 类总线接口、真实方向与位宽（`port_details`） |
| 5 | `validate_contract` | `--spec-path [--rtl-file]` | 校验寄存器契约（含位域重叠 `E013`、越界 `E014`） |
| 6 | `emit_testbench` | `--out-dir [--spec-path] [--rtl-file] [--protocol auto\|apb\|axi4\|...]` | 生成 cocotb/SVA/Makefile 或多协议自检 SV 测试台 |
| 7 | `lint_tb` | `--target-path` | 静态扫描测试台时钟、握手与静默通过缺陷（`C/R/S` 规则） |
| 8 | `run_sim` | `--sim-script [--suite] [--backend auto\|verilator\|cocotb\|iverilog] [--waveform] [--require-waveform]` | 按后端分发运行仿真（verilator / cocotb Makefile / iverilog）、持久化全量日志、核验套件身份与波形新鲜度 |
| 9 | `run_mutation` | `--workdir --mutation-spec --test-cmd [--min-score 80]` | 注入真实 RTL 变异、统计杀伤率并保证 `try/finally` 恢复 |
| 10 | `normalize_sim_result` | `--module-name [--cocotb-results-json] [--verilator-log-path] [--sva-log-path]` | 归一化所有仿真日志与逐笔 `[CHECK]` 为统一 JSON 报告 |
| 11 | `render_visual_report` | `--report --dep-graph --extracted-interfaces --out-html-path` | 生成带 SV 语法高亮、方向/位宽标签与分项目标签页的离线 HTML+SVG |
| 12 | `clean_pt_netlist` | `--in-verilog --out-verilog [--blackbox-modules]` | 清理 DC 网表中的参数化黑盒并插入标量 `assign = 1'b0;` 供 PT 读取 |
| 13 | `audit_harness` | `[--strict]` | 运行 22 项故障注入自审计，验证工具链所有护栏未被破坏 |
| 14 | `parse_uvm_log` | `[--log-text\|--log-path] [--expected-frames]` | 解析 VCS/UVM 日志：delivered/fid_bad/retry、UVM_ERROR/FATAL、延迟 min/avg/max，并拦截陈旧 simv 与截断日志 |
| 15 | `parse_dc_pt_qor` | `[--report-text\|--report-path] [--raw-log-text\|--raw-log-path]` | 解析 DC/PT QoR 报告，标记 K-2015.06 假成功陷阱（`E046` UID-423、`No paths.` 迷你报告） |
| 16 | `aggregate_seed_medians` | `--runs <JSON>` | 多 seed 运行聚合为中位数，并标出偏离中位数带的 seed（< 3 seed 无统计意义） |
| 17 | `generate_remote_run_script` | `--host --tag --local-script-name [--remote-work-dir]` | 生成 csh 安全的远端 SSH/SCP 启动脚本（`/dev/shm` 暂存 + 安全清理），拒绝 shell 注入 |
| 18 | `diagnose_waveform` | `--waveform-path [--signals] [--max-time]` | 把波形压缩成文本结论：首个 X/Z 传播点（信号+时刻）、恒定信号、AXI/AXIS/APB/AHB 握手死锁窗口；**协议事务级摘要**（各通道完成笔数、每笔延迟、最慢通道）；**FST 透明回退**（自动找 `fst2vcd` 转换，可用 `FPGA_TOOLBOX_FST2VCD` 指定）；零外部依赖 |
| 19 | `suggest_mutations` | `--rtl-file [--seed] [--max-per-op] [--ops] [--out-spec] [--coverage-path]` | 自动生成 `run_mutation` 可消费的变异 spec（比较/边界/逻辑/位运算符）；给 `--coverage-path` 时进入覆盖率驱动模式：只对已覆盖行产变异，未覆盖热点反馈补用例 |
| 20 | `coverage_gate` | `--coverage-path [--min-line] [--min-toggle] [--min-branch]` | 解析 Verilator 覆盖率报告并强制最低覆盖率门禁；解析不出即失败（fail-closed，绝不隐式通过） |
| 21 | `parse_vivado_qor` | `--utilization-text|--utilization-path [--timing-text|--timing-path]` | 解析 Vivado utilization + timing 报告为资源计数（LUT/Registers/BRAM/DSP）与时序指标（WNS/TNS/Failing Endpoints/Fmax，由 clock period+WNS 推）；至少给一份，都空则 fail-closed 拒绝（绝不隐式通过） |
| 22 | `parse_yosys_stat` | `--stat-text|--stat-path [--nextpnr-text|--nextpnr-path]` | 解析 Yosys `stat` 报告为综合指标（cells/wires/wire bits/逐 cell 类型计数/chip area）+ 可选 nextpnr Device utilisation（used/available）；开源综合侧，与 `parse_vivado_qor` 并列；至少给一份，都空则 fail-closed 拒绝 |
| 23 | `parse_yosys_lint` | `--log-text|--log-path` | 解析 Yosys 综合日志，拦截推断出的 Latch（`Latch inferred` / `$dlatch`）与组合环；任一隐患即 fail-closed 拒绝（仿真通过 ≠ 综合干净） |
| 24 | `run_yosys_lint` | `--rtl-file [--top] [--timeout]` | 直接对 RTL 跑 Yosys 综合（read_verilog -sv + hierarchy + proc + opt + stat + check）并过 lint 门禁：推断 Latch -> E070、组合环 -> E071、Yosys 前端报错 -> E072；需本机装 Yosys |
| 25 | `detect_cdc` | `--rtl-file [--top]` | 检测跨时钟域（CDC）采样隐患：用 Yosys write_rtlil 归属每个寄存器的驱动时钟，沿同步链回溯深度区分「两级同步器」与「单级危险采样」（`E092`）；穿透组合逻辑回溯真正跨域源。另查两类深度检查看不见的漏报：**多 bit 总线逐 bit 同步**（`E093`，结构与安全的两级同步器相同但各位可能采到中间值）、**异步复位跨域**（`E094` fail-closed / `W116`，复位是独立于 D 通路的第二条路径，跨域撤销会致亚稳态）。**启发式**（不代表必然亚稳态，需人工确认）；需本机装 Yosys |
| 26 | `run_formal` | `--rtl-file [--top] [--timeout] [--depth] [--dump-cex]` | 用 Yosys 内建 `sat -prove-asserts` 做形式验证，**不需要 SymbiYosys/sby**。断言被推翻报 E080、无法判定/零断言（空洞真）报 E081，均 fail-closed。**关键**：Yosys 证伪时退出码仍为 0，故本工具从日志文本判定而非退出码。证伪时自动导出 SAT 反例并解成**结构化的首个违规拍 + 前一拍寄存器快照**（`data.counterexample`），无需再手工跑一遍 Yosys 找波形；需本机装 Yosys |
| 27 | `lint_constraints` | `--constraint-path [--rtl-file] [--strict]` | XDC/SDC 时序约束**防静默通过** lint：`create_clock` 指向拼错的端口（`E100`）、`-period` 缺失/非正（`E101`）、引用从未创建的时钟（`E102`）、重复 `create_clock`（`E103`）、`create_generated_clock` 缺 `-source`（`E104`）、`all_clocks` 全放过false path（`W111`）、RTL 时钟端口未被任何约束覆盖（`W114`）。Vivado/DC 对这些只报 warning 并照常出「干净」时序报告，本工具在综合前拦下 |
| 28 | `parse_quartus_qor` | `[--fit-summary-text\|--fit-summary-path] [--timing-text\|--timing-path] [--min-fmax-mhz] [--require-timing-clean]` | 解析 Intel Quartus Fitter Summary 为 ALM/寄存器/RAM/DSP 资源与 Fmax 门禁。**关键失败面**：Quartus fit 失败时照样写出字段齐全的 summary，故显式查 `Error (N)`/`Fitter failed`（`E106`），且 `require_timing_clean` 下「找不到 Timing requirements met」即判失败。`--min-fmax-mhz` 是 **MHz**（与 Vivado 侧的 GHz 刻意不同名） |
| 29 | `parse_openlane_qor` | `[--metrics-text\|--metrics-path] [--min-wns-ns] [--require-drc-clean] [--require-timing-clean]` | 解析 OpenLane/OpenROAD `metrics.json` 或 `summary.rpt` 为流片门禁（die/core 面积、利用率、功耗、setup/hold WNS/TNS、DRC、LVS、flow errors）。**关键失败面**：OpenLane 流程失败时也写出完整 metrics，故以 `flow_errors`/`lvs_errors`（`E107`）、`drc_violations`（`E108`）、负 WNS（`E061`）判定，**缺失 DRC 证据不算通过** |
| 30 | `trace_replay` | `--waveform-path [--scope] [--rtl-file] [--module-name] [--inputs] [--outputs] [--clock] [--out-trace] [--out-driver] [--tb-module] [--clk-port] [--max-time]` | 切面录制回放：从 VCD 按实例路径截取子模块边界信号，导出事务级 trace JSON（`ftb.trace.v1`，每次 posedge 的采样值）+ 生成可编译的 SV 回放驱动。段级回归/变异测试可直接复用全系统仿真的激励，无需重写。方向来源：显式 `inputs`/`outputs` 或 `rtl_file` 端口表；**两者都缺时拒绝而非猜测**（猜错会把激励注入 DUT 输出造成多驱动冲突）。时钟由驱动自行产生，从激励里剔除并在 `clock_signals` 单独报告 [scope 解析] `--scope` 支持三种写法：全路径 `tb.u_top.u_leaf`（严格前缀）、裸实例名 `u_leaf`（后缀唯一时自动解析）、空串（全部捕获）。**多实例同名时报 AMBIGUOUS 并列出候选，绝不猜** —— 猜一个会静默截到别的实例边界，回放通过但验证的是别的东西。注意 VCD 记录**实例名**不是模块类型名（实例叫 `u_leaf`，传 `leaf` 会报错并列出真实路径）。解析器保留每个 VCD id 码的**全部**声明并按 scope 过滤 —— Icarus 会让 `clk`/`rst_n` 在多个 scope 共享同一 id，只留最后一条的实现会在捕获先声明的兄弟实例时丢失时钟（症状是 `No rising edges found for clock '(auto)'`，与根因几乎无法联想） |
| 31 | `emit_harness` | `--rtl-file --out-dir [--module-name] [--backend] [--filelist] [--cocotb]` | 可组合多端口 harness：**不看协议组合**，机械地为每个接口挂驱动，硬保证**零悬空**（生成后自检例化体，有悬空即拒绝输出）。解决 `emit_testbench` 只采一个协议、其余端口悬空（W056）的问题 —— 实测「APB + 2×AXI-Stream + 自定义输出」的 DUT 走旧路径时 `s1_axis_*`/`out_valid`/`out_data` 一个都不出现。四类驱动：标准总线做握手合规、generic valid/ready **按方向分 source/sink**、mem_port 写读几个地址、ctrl_status 脉冲 start + 有界等 done；未建模端口 tie 非活跃值+ 观察输出并如实报告。所有接口驱动**并发**（`fork/join`）——顺序驱动会让消费者采样时生产者已收工，看到「数据正确但 valid=0」。返回体显式分开 `verifies` / `does_not_verify`（不验证数据变换正确性，需上层 golden model），防 `errs=0` 被误读成功能正确。[4.4 cocotb 层] `--cocotb` 额外产出**纯 Python 双语层**（测试 + 启动脚本 + 事务日志模块）：SV 侧降级为容器，激励与 golden model 全在 Python，LLM 只需改 Python 不必碰生成的 SV。**生成零依赖**（只写文本，没装 cocotb 也能生成并静态校验）；**运行**才需要 cocotb。事务 dict 与 `HARNESS_TXN` 同形，可直接喂 `compare_harness_transactions`。方向以 DUT 端口方向为唯一权威（DUT=Master 时生成 `respond_*` 而非 `drive_*`），不驱任何 DUT output；握手停滞（ready 恒低）判 **FAIL** 而不是记录一条假事务；生成的 runner 自己解析 JUnit XML 定退出码 —— `cocotb_tools.runner.Runner.test()` 非 pytest 下失败也 exit 0（实测假通过） |
| 32 | `compare_harness_transactions` | `--actual-log`, `--actual-txns`, `--expected-txns`, `--keys` | 解析 `HARNESS_TXN` 仿真日志并与 golden model 期望事务逐条比对 |

---

## 4. 实战使用示例（Examples）

### 示例 1：一键提取任意 RTL 的全部接口、方向与位宽

```bash
python3 -m fpga_toolbox extract_interfaces \
  --rtl-file examples/multi_bus_ref/omni_hub/soc_omni_bus_hub.sv
```

一次识别出该模块共存的 6 套标准接口（`spi`、`apb`、`axi4`、`ethernet`、`pcie`、`ddr4`）及每个端口的 `direction` 与 `width`。

### 示例 2：多协议自动生成测试台 → 静态 Lint → Verilator 实跑（含波形）

```bash
# 1) 自动生成 AXI4-Full 测试台与运行脚本
python3 -m fpga_toolbox emit_testbench \
  --rtl-file examples/multi_bus_ref/axi4_full_slave.sv \
  --out-dir /tmp/tb_axi4 \
  --protocol auto

# 2) 静态检查生成的测试台（期望 0 error）
python3 -m fpga_toolbox lint_tb --target-path /tmp/tb_axi4

# 3) 运行仿真并强制生成新鲜 VCD 波形
python3 -m fpga_toolbox run_sim \
  --sim-script /tmp/tb_axi4/run_axi4_full_slave_axi4.sh \
  --suite axi4 --expected-suites '["axi4"]' \
  --waveform --require-waveform
```

### 示例 3：双侧 AXI4-Lite ↔ APB 桥（契约路径 + 自动 APB 从设备模型 + Makefile）

```python
from fpga_toolbox.registry import call_tool

# 1. 从桥 RTL 生成草稿契约 YAML
call_tool("extract_interfaces", {
    "rtl_file": "examples/axi_apb_ref/axi/axi_apb_bridge.sv",
    "emit_draft_yaml": "/tmp/bridge_spec.yaml",
})

# 2. 生成隔离 wrapper + apb_slave_model.sv + SVA + cocotb TB + Makefile
res = call_tool("emit_testbench", {
    "spec_path": "/tmp/bridge_spec.yaml",
    "rtl_file": "examples/axi_apb_ref/axi/axi_apb_bridge.sv",
    "out_dir": "/tmp/bridge_tb",
})
print(res["data"]["artifacts"])
# 进入 /tmp/bridge_tb 直接执行 `make` 即可跑通 cocotb + Verilator 仿真
```

### 示例 4：Synopsys DC/PT 论文复跑与黑盒网表清理

```python
from fpga_toolbox.eda_campaign import parse_uvm_log, parse_dc_pt_qor
from fpga_toolbox.registry import call_tool

# 1. 清理 DC 网表中的 RDBUS/CLKCROSS* 黑盒供 PrimeTime link_design
call_tool("clean_pt_netlist", {
    "in_verilog": "/dev/shm/base/DLR_TOP.v",
    "out_verilog": "/dev/shm/base/DLR_TOP_clean.v",
})

# 2. 解析 DC/PT 多时钟组 QoR（跨组取最差 WNS 并拦截 UID-423/119/530）
qor = parse_dc_pt_qor(open("/dev/shm/base/report/qor.rep").read())
assert qor["ok"] and qor["data"]["timing_clean"]

# 3. 解析 VCS/UVM 黄金日志（自动拦截旧 simv 截断日志 E050）
uvm = parse_uvm_log(open("/tmp/run.log").read(), expected_frames=10000)
assert uvm["ok"] and uvm["data"]["passed"]
```

### 示例 5：一键跑全套参考仿真与仓库全部测试

```bash
# Python 全量门禁（100% 函数覆盖率）
ruff check fpga_toolbox tests
python3 tests/test_regression.py
python3 tests/test_fusion_and_cross_repo.py
python3 tests/test_eda_campaign.py

# 按领域拆分的回归套件（也可单独跑出问题的那个领域）
python3 tests/test_sv_parser_coverage.py          # SV 解析器双后端
python3 tests/test_protocol_emitter_coverage.py  # 7 协议 TB 模板
python3 tests/test_iface_binding_coverage.py     # 接口识别 + canonical 绑定
python3 tests/test_sim_and_normalizer_coverage.py # 仿真结果与伪 PASS 拦截
python3 tests/test_security_coverage.py          # 路径逃逸 / 注入 / 越界
python3 tests/test_repo_and_sandbox_coverage.py  # 仓库索引 / 沙箱原子性
python3 tests/test_tooling_coverage.py           # CLI / registry / 可视化 / 门禁

# Verilator 实时多协议参考仿真（34 套仿真）
bash examples/multi_bus_ref/sim.sh all
bash examples/multi_bus_ref/complex_datapath/sim_complex.sh all
bash examples/multi_bus_ref/soc_fabric/sim_soc.sh all
bash examples/multi_bus_ref/full_conversion_suite/sim_full_conv.sh all
bash examples/multi_bus_ref/omni_hub/sim_omni.sh all
```

---

## 5. 常见错误码速查

> 下表只列**最常遇到**的码。完整诊断码总表（含 `E000`–`E051`、`W001`–`W053`
> 全部 40 个码及触发条件）见 [`FEATURES.md`](FEATURES.md) 第 4 节。

| 错误码 | 触发模块 | 含义与处理 |
|---|---|---|
| `W013` | `iface_extractor` | `slang` 不可用或解析失败，已显式降级内置解析器 |
| `W014` / `E024` | `sim_runner` | 开启 `--waveform` 但未产出新波形（`require_waveform` 时升为错误） |
| `W102` | `repo_indexer` | 检测到未定义子模块实例化（闭包不完整） |
| `E013` / `E014` | `validate_contract` | 寄存器位域重叠或超出数据总线位宽 |
| `E023` | `run_sim` | 期望套件缺失（静默跳过）或仿真失败 |
| `E030` / `E031` | `run_mutation` | 检测到未恢复的残余变异 / 变异杀伤得分低于阈值 |
| `E050` | `eda_campaign` | UVM 日志截断或缺失 `UVM_ERROR :`（疑似拿错旧 `simv`） |
| `E046`–`E049` | `eda_campaign` | DC K-2015.06 `UID-423`（假成功）/ `UID-119` / `UID-530` / `Signal 15` |

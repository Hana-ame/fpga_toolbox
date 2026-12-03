# 183 — 面向真实大项目与 LLM 分段测试夹具的深度审计（v0.19.0）

**审计目标**：评估当前 `fpga_toolbox v0.19.0`（含 `changelog/167–182` 全部更新）直接落地到**真实大型 FPGA 工程**，由 **LLM 自动分解接口并驱动分段测试夹具**时仍存在的剩余困难与代码级隐患。

## 总体判断

`167–182` 已经把上一轮审计提出的骨架基本建齐（`.f` filelist、兄弟目录 `inc/`、通用非标准接口抽象、`instantiation_params` 采集、多端口零悬空 `emit_harness`、SV `interface` 实例化、VCD 切面录制与反压注入、`HARNESS_TXN` 事务记录）。

当前阶段的核心瓶颈已从「缺能力」转变为三类问题：

1. **能力孤岛（建了但未全链路接线）** —— 多个新能力只停留在各自模块里，没有流入下游夹具生成与 MCP 控制面；

2. **会直接导致丢数据/误判/编译失败的代码级硬伤** —— 集中在 `emitters/multi_port.py` 与 `trace_replay.py`；

3. **夹具架构面向大项目的扩展性与协同瓶颈** —— 巨型 `case` 展开、纯开环回放、仅支持并发烟雾而不支持分阶段协同。

## 一、应用于真实大项目的剩余困难（工程与编译层）

### 1.1 `emit_harness` 未接入依赖闭包与黑盒打桩

* **代码定位**：`fpga_toolbox/emitters/multi_port.py` L1062–1081。

* **现状**：`tool_emit_harness` 生成 `run_<mod>_harness.sh` 时，只拼入了 `rtl_file`、用户显式传入的 `filelist` 以及同目录下的 `<type>.sv`，**没有调用 `resolve_deps` 和 `vendor_stub`**。

* **后果**：真实大项目的分段子模块一旦存在多层子模块例化、兄弟目录 `inc/*.svh`、或 Xilinx/Intel 原语（`xpm_fifo`、`MMCME2_BASE`），生成的 harness 脚本直接编译失败——尽管这些能力在 `orchestrator.py` 与 `resolve_deps` 中已经实现。

### 1.2 `index_repo` 无法接收编译上下文

* **代码定位**：`fpga_toolbox/registry.py`（`index_repo` schema 仅含 `project_root`）。

* **现状**：`index_repo` 不接受 `filelist`、`-D` 宏或 `-I` 搜索路径。

* **后果**：真实大项目常用顶层宏（如 `` `ifdef FPGA_TARGET `` / `` `ifdef SYNTHESIS ``）决定例化树与端口集合，缺少工程级宏上下文时全仓扫描仍会静默走错分支。

### 1.3 `vendor_stub` 仅为端口空壳，缺少基础行为桩

* **代码定位**：`fpga_toolbox/vendor_stub.py`。

* **现状**：自动生成的原语 stub 只有端口声明，无功能行为。

* **后果**：分段测试只要跨越时钟/存储原语边界，PLL `locked` 永不拉高、异步 FIFO 不吐数据、BRAM 读出恒为 X，导致 DUT 停在复位等待或全 X 传播。

### 1.4 工程构建系统与混合语言鸿沟

* **代码定位**：`fpga_toolbox/project_context.py`、`fpga_toolbox/vhdl_parser.py`。

* **现状**：`ProjectContext` 仅解析标准 `.f` filelist（含 `-F`/`-y`/`-v`/`+libext`），未覆盖真实 FPGA 工程常用的 Vivado `.xpr`/`.bd`、Quartus `.qsf`、FuseSoC `.core` 等工程文件；`vhdl_parser.py` 虽能提取 entity 端口并生成 stub，但 `emit_harness` 与仿真执行器仍绑定 Verilator/Icarus，遇到 SV + VHDL 混合 IP 无法直接拉起功能仿真。

### 1.5 大仓索引缺少持久化增量缓存

* **代码定位**：`fpga_toolbox/repo_indexer.py`（每次 `index_repo` 结束执行 `clear_slang_ast_cache()`）。

* **后果**：单次索引内避免了重复解析，但跨工具调用无磁盘级哈希缓存，数千文件的大仓在 LLM 多轮交互中反复冷启动耗时显著。

## 二、LLM 分解接口时的剩余困难（语义与控制面层）

### 2.1 实例参数传播“只采不用”

* **代码定位**：`fpga_toolbox/repo_indexer.py`（采集 `instantiation_params`）；`fpga_toolbox/emitters/multi_port.py` L463（`{mod} dut (` 无 `#(...)`）。

* **现状**：全仓只有 `repo_indexer.py` 产出 `instantiation_params`，`extract_interfaces`、`emit_harness`、`trace_replay` 均未消费该字段。

* **后果**：同一子模块在不同父模块中以不同参数例化（如 `DATA_W=64, CH_NUM=4` vs 默认 `8, 1`）时，下游仍按默认参数推导位宽与驱动，生成的 DUT 例化也无法覆盖参数。

### 2.2 端口时钟域映射未接入 Harness 驱动与监控

* **代码定位**：`fpga_toolbox/emitters/multi_port.py` L660、L791、L810、L833。

* **现状**：`extract_interfaces` 已计算每个端口的 `clock_domains` 与 `gated_by`，但 `multi_port.py` 中所有接口驱动 task 与事务监视器全部硬编码使用 `plan.clocks[0]`。

* **后果**：多时钟域模块（如 `pclk` 配寄存器 + `aclk` 跑高速数据流）会在错误的时钟沿驱动激励和采样事务。

### 2.3 标准总线驱动写死 DUT = Slave 视角

* **代码定位**：`fpga_toolbox/emitters/multi_port.py` L745–827（`_drive_block`、`_axis_drive_block`）。

* **现状**：通用 `handshake` 驱动通过 `_dir_of` 区分了 source/sink，但标准总线驱动未检查端口方向。

* **后果**：当分段模块包含 Master 输出口（如 `m_axis_*` 或 `m_axi_*`）时，harness 仍会生成 `h_m_axis_tvalid <= 1'b1`，直接触发 multi-driver 编译错误。

### 2.4 复杂 SV 类型在 Harness 侧未闭环

* **`typedef struct packed`**：`iface_extractor.py` 已展开字段，但 `emit_harness` 仍按扁平 `logic [W-1:0]` 声明；当 `width == 0`（struct/enum/unpacked array）时退化为 1-bit `logic`，导致类型或位宽编译失败。

* **SV `interface` 双条目命名错位隐患**：`plan_harness` 同时为 SV interface 写入 `standard` 与 `sv_interface` 两条记录，而 `harness_run()`（L581）仅遍历 `kind in ("standard", "generic")`；若 `group_prefix` 与端口名不一致，会调用到不存在的 `drive_*` task。

### 2.5 Scoreboard 比对能力未注册为 MCP 工具

* **代码定位**：`fpga_toolbox/emitters/multi_port.py` L1167 / L1196；`fpga_toolbox/registry.py`。

* **现状**：`parse_harness_transactions` 与 `compare_transactions` 仅是模块内 Python 函数，未注册到 `TOOL_REGISTRY`。

* **后果**：通过 MCP 接入的 LLM 无法直接调用事务解析与比对工具，闭环在最后一公里断开。

## 三、作为分段测试夹具的硬伤（正确性与可扩展性）

### 3.1 `HARNESS_TXN` 存在两个直接导致丢包/误报的代码 Bug

1. **非引号十六进制导致合法事务被静默丢弃**（`multi_port.py` L675）：

   * 生成代码为 `"data":%0h`，十六进制值未加双引号。

   * 只要载荷含 `a–f` 或 `x/z`（如 `deadbeef`、`xxxxxxxx`），输出即是非法 JSON；`parse_harness_transactions` 的 `json.loads` 捕获异常后 `continue`，**整条事务被静默丢弃**（现有测试恰好使用 `1000`/`2000` 避开了该问题）。

2. **握手采样条件缺 `ready` / `psel && penable`**（`multi_port.py` L652–664）：

   * 监视器只判断单一信号（如 `tvalid === 1'b1` 或 `pready === 1'b1`），未判断完整握手条件（`tvalid && tready` 或 `psel && penable && pready`）。

   * 反压期间每拍 stall 都会重复记账；APB 从机若恒拉高 `pready`，空闲周期也会不断产出无效事务。

### 3.2 `trace_replay.py` 距离真实分段回归仍有明显缺口

1. **开环回放与随机反压语义冲突**（L577–619）：`backpressure` 拉低 `out_ready` 时，`case (edge_idx)` 仍每拍无条件推进 `edge_idx`，既不感知上游 `in_ready` 也不暂停输入，会导致 FIFO 溢出或违反握手协议；同时输出时序偏移，无法按拍比对。

2. **采样结果未导出或比对**（L612–618）：`observed_<name>[edge_idx]` 写入数组后直接 `$finish`，既不输出也不与录制值比对。

3. **时钟沿阻塞赋值竞争**（L590、L608）：在 `always @(posedge clk)` 中使用阻塞赋值 `=` 驱动 DUT 输入，违反仓库自身 `tb_linter` 的 C1 规则。

4. **大波形与多时钟扩展性不足**：仅支持 VCD / `.vcd.gz`（不支持大项目常用的 FST/FSDB）；`find_clock_edges` 仅支持单一时钟；将每一拍展开成 SV `case (edge_idx)` 在十万拍级波形下会生成数百 MB `.sv` 文件并撑爆仿真器编译。

### 3.3 缺少“跨接口分阶段协同”与可编程 Responder

* `emit_harness` 使用 `fork/join` 将所有接口同时启动（L586），但真实分段模块普遍需要**分阶段协同**（先经 APB/AXI-Lite 写配置并使能 → 再并发灌入多路流并动态响应 DUT 的 Master 读请求 → 最后读状态/中断寄存器）。当前写死的最小烟雾激励只验证连通性，LLM 要写功能测试仍需直接改造 SV 源码。

## 四、建议的修复优先级路线图

| 优先级 | 事项 | 目标与收益 | 
| ----- | ----- | ----- | 
| **P0** | 修复 `HARNESS_TXN` 的 `"data":"%0h"` 引号与完整握手条件（`valid && ready` / `psel && penable && pready`）；修复 `trace_replay` 阻塞赋值竞争并实际导出/比对 `observed_*` | 消除静默丢事务、重复记账与假绿/假红 | 
| **P1** | 打通已有孤岛：将 `resolve_deps` + `vendor_stub` + `instantiation_params` + `clock_domains` 全部接入 `emit_harness`；标准总线驱动按端口方向支持 Master/Slave 双视角；将 `parse_harness_transactions` / `compare_transactions` 注册为 MCP 工具；`index_repo` 支持传入 `filelist` | 让现有模块连成真实大项目可用的端到端流水线 | 
| **P2** | `trace_replay` 改用 `$readmemh`/`$fscanf` 流式激励替代巨型 `case`，增加握手感知的反压暂停与多时钟域支持，并支持 FST 切片 | 让切面回放扛住十万拍级真实波形 | 
| **P3** | 为 `emit_harness` 增加声明式阶段编排（`config -> fork(stream, responder) -> check_status`）或轻量 cocotb/DPI 胶水 | 让 LLM 用 Python 编写参考模型与跨接口协同激励，完成从连通性烟雾到功能分段测试台的跨越 | 

# Changelog

## [0.19.0] — 路线图收口：反例闭环 / 约束 lint / 厂商 QoR / CDC 深化 / 真实 IP 压测

> **0.16.16 – 0.19.0 的逐条明细在 [`changelog/`](changelog/INDEX.md)**（编号 100+，
> 每条含问题根因、复现、修法与反伪验证）。本文件只保留里程碑摘要，避免两份
> 事实源重复漂移 —— 这正是代码审查 F-11 指出的问题（本文件曾停在 0.16.15）。

### Added（新增 4 个工具，26 -> 29）
- **`lint_constraints`**（P1-3）XDC/SDC 约束防静默通过 lint：拼错端口 `E100`、
  `-period` 非法 `E101`、引用未创建时钟 `E102`、重复 `create_clock` `E103`、
  generated clock 缺 `-source` `E104`、整个集合无时钟 fail-closed `E105`。
- **`parse_quartus_qor`**（P2-2）Intel Quartus QoR：资源 + Fmax 门禁，识别
  「fit 失败但报告仍完整」`E106`。
- **`parse_openlane_qor`**（P2-2）OpenLane/OpenROAD 流片门禁：`flow_errors`
  `E107`、DRC `E108`（缺失证据不算通过）。
- `run_formal` 增强（非新工具）：**反例闭环**——证伪时导出 SAT 模型并解成
  首个违规拍 + 前一拍寄存器快照。

### Changed
- **`eda_campaign.py` 2,360 行拆分为 `eda/` 六模块**（parsers/cdc/netlist/
  formal/remote/yosys）+ 112 行门面，门面重导出**同一对象**（`is` 断言）。
- `detect_cdc` 深化：多 bit 总线逐 bit 同步 `E093`、异步复位跨域
  `E094`/`W116`；**F-01 修正**：位宽 > 1 的跨域触发器一律告警（向量整体两级
  同步与拆开写在综合后等价）。
- `diagnose_waveform`：协议事务级摘要（AXI4/AXIS/APB/AHB 各通道完成数与延迟）
  + FST 透明回退（自动查找 `fst2vcd`，`FPGA_TOOLBOX_FST2VCD` 可指定）。
- `suggest_mutations` 接通 slang CST（`data.targeting` 区分 `slang_cst`/`regex`）。

### Fixed（外部代码审查 12 项缺陷，4 项 P0）
- **F-01** CDC 多 bit 向量两级同步被误判安全（最常见的 Verilog CDC 错误漏报）。
- **F-02** Quartus 缺 Fmax 时静默放行 + 标准 `used / total ( % )` 行解析不出。
- **F-03** `constraint_lint` 四条规则同时失效（W112 死代码、E102/W114 误报、
  `_strip_comments` 转义）。
- **F-04** 远程 SSH/SCP 选项注入（`host=-Fevil.cfg` 通过白名单）。
- **F-05** 包内 `_data/FEATURES.md` 过期快照被优先读取（MCP 丢失 19 个诊断码）；
  Layer 5 新增两者一致性 + 「每个码必须有表格行」校验。
- **F-06** MCP `_stdout_lock` 裸 acquire（异常即永久死锁）+ HTTP 无读超时。
- **F-07** `NaN`/`Inf` 绕过所有数值门禁（`x < NaN` 恒假）。
- **F-08** `coverage.dat` 中间文件写源目录且不清理。
- **F-09** 沙箱 `../` 相对 include 误报缺失。
- **F-10** OpenLane 科学计数法 `1.5e-3` 被截成 `1.5`（放大 1000 倍）。
- **F-11** `E003`–`E006` 未入码表（长期被 README 的 `E000–E015` 区间豁免）；
  本文件版本断层。
- **F-12** 5 处死常量 `_NUM`、`tb_emitter.py` 裸 assert、
  `parse_formal_result` 误加 `@_requires_tool("yosys")`。

### Added（工程机制）
- `scripts/check_zero_eda.py`：打桩 `shutil.which` 后在子进程重跑测试，按**测试
  函数**归因 skip，找出「声明零依赖却被跳过」的测试。当场抓到 9 个从未执行过的
  测试。已接入 CI 的 `test-no-eda` job。
- `scripts/stress_real_ip.py`：用 PicoRV32 + Ibex 压测真实开源 IP（28 项具体
  断言）。首跑抓到 `rst_ni` 复位命名识别缺失。
- Layer 5 新增：文档工具数对账、`_data/FEATURES.md` 与 docs 一致、
  每个诊断码必须有码表行。

### 测试基线
- 29 个原子工具 · 90 个诊断码 · 157 个 changelog 条目
- 六层不变量门禁全绿；CI 8 job 全绿（含 windows-latest / zero-EDA / no-slang）

## [0.16.15] — slang_mutation_targets：CST 遍历修复（slang_backend 辅助函数，非注册工具）

P1「slang AST 变异定位」落地：`slang_mutation_targets` 用 slang CST 找出可变异
token 候选（操作符/字面量/标识符），作为 AST 变异定位的替代方案。

### Fixed
- **P1 — `_iter_cst_nodes` 遍历 bug**：旧实现 `node.get("kind") == kind` 在
  `kind=None` 时只命中顶层无 kind 的根节点，整棵树被漏掉（实测只返回 1 个
  节点 → 0 个变异候选）。改为 `kind is None or node.get("kind") == kind`，
  修后遍历出 202 个节点。

### Added
- **新工具 `slang_mutation_targets`**：用 slang CST 找出可变异 token 候选
  （`LessThanEquals` / `Identifier` / `IntegerLiteral` 等操作符与字面量类型）。
  与 `slang_instantiation_targets` 同一套 CST 基础设施，但目标不同：找可变异
  表达式，而非例化目标。CST 节点自带精确 text，天然避开注释与空白（比正则
  扫源码少假匹配）。slang 不可用返回 `None`（不是 `[]`）。
- 测试：`test_slang_mutation_targets_cst_walk` 锁 ≥5 候选、含操作符 `<=`、
  含标识符、不含空白。

### Changed
- 版本号 `0.16.14` → `0.16.15`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.13] — CI 补齐 3 个测试套件（消除「只跑部分套件」漂移）

评审发现的 P2「CI 矩阵缺测试文件」已修：`.github/workflows/ci.yml` 此前只列
11 个测试文件（靠 Layer 4 glob 间接覆盖其余），漏掉
`test_bridge_coverage.py` / `test_waveform_diag.py` / `test_eda_tools.py` 三个。
若只跑前序 step，这 3 个套件不会被独立执行。

### Added
- primary job 新增独立 step：bridge / waveform-diag / eda-tools 三个套件。
- release（degraded）job 同步补上同一批。

### Changed
- 版本号 `0.16.12` → `0.16.13`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.12] — 评审修复：无 pytest 运行、stdout leak 捕获、陈旧计数/死代码清理

外部评审发现并本机复现确认的 4 处问题修复（P1×1 / P3×3）。

### Fixed
- **P1 — `test_regression.py` 无 pytest 环境下 ModuleNotFoundError**（违背文件头
  "Dependency-free regression suite" 与 pyproject 仅声明 pyyaml 的口径）：
  - 改为 `try: import pytest ... except ImportError`，`_HAS_PYTEST` 标志控制是否挂
    `tmp` fixture；无 pytest 时套件仍可 `python tests/test_regression.py` 直跑。
  - 本机复现确认：屏蔽 pytest 后原代码报 `ModuleNotFoundError: pytest`，修后
    `ALL CHECKS PASSED`；有 pytest 时 23 项全过。
- **P3 — `_call_tool` 的 stdout leak 捕获是死代码**：
  - 旧实现 `sys.stdout = sys.stderr`（而非 trap），`trap.getvalue()` 恒为空 →
    `out["_stdout_leak"]` 永远不出现。改为重定向到 trap，工具 `print()` 的泄漏
    现在真能被捕获进诊断字段（实测含 print 的工具路径已捕获）。
  - 删掉未使用的 `progress_token` 局部变量。
- **P3 — 陈旧工具计数 docstring**：`mcp_server.py`（"13 个原子工具"）与
  `registry.py`（"13 atomic tools"）改为从 `TOOL_REGISTRY` 派生（当前 25）。

### Changed
- 版本号 `0.16.11` → `0.16.12`。

## [0.16.11] — MCP Streamable HTTP 传输（第 26 个入口，零外部依赖）

P2「MCP 远程部署」落地：`serve-mcp --http` 用 Streamable HTTP 传输（单端点
POST /mcp），让本地 Cursor / Claude 直接连远端 EDA 机上的 fpga-toolbox。
零外部依赖（标准库 `http.server`），与 stdio 复用同一 `McpServer.handle`。

### Added
- **`serve-mcp --http [--host] [--port]`**（默认 127.0.0.1:8815，仅本机）：
  - POST /mcp 复用 stdio 的同一 JSON-RPC 分发（tools/list、tools/call、ping…）
  - **安全默认**：只绑 127.0.0.1；不发 CORS 头（降低浏览器跨源打本地工具风险）；
    非 /mcp 路径 404；坏 JSON 400 + parse error；超大 body（>4MiB）413
    （先排空 body 再响应，否则客户端 BrokenPipe 看不到 413）
  - 批量请求逐条处理；纯通知批量返回 202 无 body
  - 不做鉴权：面向**本机 Agent**，暴露到网络须由调用方前置鉴权
- `fpga_toolbox/cli.py`：`serve-mcp` 子命令新增 --http/--host/--port，并修复
  「cli 把 [] 传给 mcp_main 丢掉所有 flag」的 bug（实测 `--http` 被当未知参数拒绝）
- 测试：`test_mcp_http_transport`（tools/list、真实工具调用、404/400/413、无 CORS 头）
- registry.py：emit_testbench 的 inputSchema 暴露 backend + 新工具 23/24/25 的 schema

### Changed
- 版本号 `0.16.10` → `0.16.11`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.10] — detect_cdc 回归测试覆盖（锁启发式边界与单时钟无交叉）

补上 detect_cdc（第 25 个工具）此前缺失的测试覆盖。

### Added
- `tests/test_eda_tools.py::test_detect_cdc_cross_domain_sampling`：
  - 多时钟设计（q1 在 clkA、q2 在 clkB 采样 q1）-> 报出跨域交叉，且每条
    crossing 都 `source_clk != dest_clk`。
  - 单时钟设计 -> `multi_clock=False` + 空 crossings（「无 CDC 交叉」是正向结论）。
  - 返回体必带 note（启发式边界说明，不代表必然亚稳态，需人工确认同步器）。
  - RTL 文件不存在 -> 结构化报错（fail-closed）。
- `main()` 注册新测试，与 pytest 收集口径一致。

### Changed
- 版本号 `0.16.9` → `0.16.10`。

## [0.16.9] — detect_cdc 跨时钟域采样隐患检测（第 25 个工具）

P2「CDC 隐患」落地：用 Yosys `write_rtlil` 归属每个寄存器的驱动时钟，标出
「D 来自时钟域 X、但本寄存器在时钟域 Y（X != Y）」的交叉采样。

### Added
- **新工具 `detect_cdc`**（第 25 个）：
  - `_parse_rtlil_dff_domains`：从 Yosys write_rtlil 输出提取
    `{Q 寄存器: 驱动它的 CLK}`（每个 `$dff` cell 的 `connect \CLK` / `\Q`）。
  - 再扫一遍找「D 来自另一时钟域寄存器」的交叉，标出 `source_reg`/`source_clk`/
    `dest_clk`。
  - **启发式**：仅标记跨域采样，不代表必然亚稳态（可能已有同步器），需人工确认
    —— 返回体里带 note 说明这一边界，绝不假称「有 CDC 必有亚稳态」。
  - 无多时钟域时 `ok=True` + 空 crossings（那是「无 CDC 交叉」，不是缺失数据）。
  - Yosys 不在 PATH -> E020；前端非零退出 -> E072；超时 -> E052。
- `registry.py`：注册为第 25 个工具（并补 `tool_detect_cdc` import）。
- USER_MANUAL：新增第 25 行工具说明。

### Changed
- 版本号 `0.16.8` → `0.16.9`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.8] — run_yosys_lint 可执行综合 lint（第 24 个工具）

P2「可综合性与 Lint 门禁」可执行侧：parse_yosys_lint 只解析已有日志，现在
`run_yosys_lint` 直接对 RTL 跑 Yosys 综合并过 lint 门禁。

### Added
- **新工具 `run_yosys_lint`**（第 24 个）：对 RTL 跑
  `yosys -p 'read_verilog -sv ...; hierarchy [-top]; proc; opt; stat; check'`
  再用 parse_yosys_lint 判定。
  - 推断出 Latch -> E070；组合环 -> E071（与 parse_yosys_lint 同码）。
  - Yosys 前端非零退出（语法/结构错，没综合成）-> E072，不能算「综合干净」通过。
  - 超时 -> E052。Yosys 不在 PATH -> E020 指明缺什么。
  - `top` 可选（给了走 `hierarchy -top`，不给由 Yosys 自动推断）。
- `eda_campaign.py`：`tool_run_yosys_lint`（用 `shlex.quote` 安全传 RTL 路径，
  防止路径里的空格/元字符破坏 Yosys 命令行）。
- `registry.py`：注册为第 24 个工具。
- 测试：`test_run_yosys_lint_live` 锁推断 Latch -> E070、语法错 -> E072、
  RTL 文件不存在 -> 结构化报错三路径（装了 Yosys 才跑，否则跳过）。

### Changed
- 版本号 `0.16.7` → `0.16.8`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.7] — Yosys 综合 Lint 门禁（拦截推断 Latch 与组合环）

P2「可综合性与 Lint 门禁」落地：解析 Yosys 综合日志，拦截「仿真通过但综合后行为
不确定/不可时序收敛」的隐患 —— 这正是「反静默通过」定位在综合侧的延伸。

### Added
- **新工具 `parse_yosys_lint`**（第 23 个）：
  - 拦截**推断出的 Latch**（`Latch inferred for signal` 行 + stat 里的
    `$dlatch` / `$_DLATCH_*` cell）。组合逻辑缺 else/default 分支即推断锁存器，
    仿真可能碰巧通过，综合后行为不确定。
  - 拦截**组合环**（`Found a combinational loop`）—— 不可时序收敛。
  - fail-closed：任一隐患即 `ok=False`（与 coverage_gate 口径一致）。
- `eda_campaign.py`：`parse_yosys_lint` + `tool_parse_yosys_lint`。
- `registry.py`：注册为第 23 个工具。
- 测试：`test_parse_yosys_lint_gate` 锁 latch（E070）、组合环（E071）、干净设计
  通过、空输入 fail-closed 四条路径。

### Changed
- 版本号 `0.16.6` → `0.16.7`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.6] — Vivado QoR 时序门禁（E060/E061 回归门禁）

P2「资源与时序门禁」补上门禁层：0.16.4 的 parse_vivado_qor 只产数据，**门禁才
产生回归价值** —— 现在支持强制最低 Fmax 与时序清洁度。

### Added
- **`parse_vivado_qor` 时序门禁**：
  - `min_fmax_ghz`：Fmax 低于该值（GHz）记 `E060`；给了该参数但无 clock period
    无法推导 Fmax 时同样记 `E060`（不静默放行）。
  - `require_timing_clean`：WNS<0 或有 failing endpoints 记 `E061`。
  - 任一违例即 `ok=False`（与 coverage_gate 的 fail-closed 一致）。
- `registry.py`：`min_fmax_ghz` / `require_timing_clean` 暴露在 schema（否则
  call_tool 会把 `require_timing_clean` 当 unknown param 拒掉 —— 实测踩中）。
- `eda_campaign.py`：`tool_parse_vivado_qor` 接收并转发两个门禁参数。
- 测试：`test_parse_vivado_qor_resources_and_timing` 覆盖 E061（不干净时序）与
  E060（Fmax 低于下限）两路径。

### Changed
- 版本号 `0.16.5` → `0.16.6`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.5] — Yosys/nextpnr 解析（P2 FPGA 综合侧门禁，开源侧）

P2「FPGA 综合侧门禁」开源侧落地：解析 Yosys `stat` + nextpnr Device utilisation，
与 0.16.4 的 parse_vivado_qor（Vivado）并列，覆盖开源综合/布局布线链路。

### Added
- **新工具 `parse_yosys_stat`**（第 22 个）：
  - Yosys `stat`：cells/wires/wire bits 计数、逐 cell 类型计数（`$_AND_`/`$_DFF_`/
    `$_MUX_`…）、chip area。
  - nextpnr Device utilisation：`TYPE used/available` 两列（门禁要算占用率，光有
    used 不够）。
  - 至少给一份（stat/nextpnr），都空则 fail-closed 拒绝（绝不隐式通过）。
- `eda_campaign.py`：`parse_yosys_stat` + `tool_parse_yosys_stat` + Yosys/nextpnr
  正则（`_YOSYS_*`/`_NEXTPNR_ROW_RE`）。
- `registry.py`：注册为第 22 个工具。
- 测试：`test_parse_yosys_stat_and_nextpnr` 锁 cells/wires/bits/area/逐 cell 计数、
  nextpnr used+available、都空 fail-closed。

### Changed
- 版本号 `0.16.4` → `0.16.5`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.4] — Vivado QoR 解析（P2 FPGA 综合侧门禁首个落地项）

P2「FPGA 专属能力」首个落地：补齐 Vivado utilization/timing 报告解析，与已有的
parse_dc_pt_qor（Synopsys）并列，把工具箱从前端仿真域延伸到综合侧。

### Added
- **新工具 `parse_vivado_qor`**（第 21 个）：解析 Vivado utilization (.rpt) +
  timing summary 为资源计数与时序指标。
  - 资源取每行 **Used 列**（表格第 2 个数字），不取 Available —— 否则会把资源
    总量当已用量、门禁形同虚设。
  - 时序解析支持表格式汇总（WNS/TNS 在表头、值在下一行同列），按语义取值而非
    列序对齐（表头多词如 Failing Endpoints 会与数据行列数对不上）。
  - Fmax：Vivado 不直接给，从 Clock Period + WNS 推（WNS<0 时实际可达周期 =
    period+|WNS|，Fmax=1000/该周期 ns 得 GHz）。Clock Summary 两种真实形状都覆盖
    （表头含 Period(ns) 或只有 Clock Summary 段）。
  - 至少给一份报告（utilization/timing），都空则 fail-closed 拒绝（绝不隐式通过）。
- `eda_campaign.py`：`parse_vivado_qor` + `tool_parse_vivado_qor` + Vivado 正则 +
  `_parse_timing_table`/`_parse_clock_period` 表格式解析 helper。
- `registry.py`：注册为第 21 个工具。
- 测试：`test_parse_vivado_qor_resources_and_timing` 锁资源 Used 列、WNS/TNS/FEP、
  Fmax 推导、只给 utilization 不假通过、都空 fail-closed、path 读取。

### Changed
- 版本号 `0.16.3` → `0.16.4`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.3] — MCP 进度通知（notifications/progress）避免长任务误判超时

P2「进度通知与取消机制」首个落地项。

### Added
- **`notifications/progress`**：长任务工具（`run_mutation`）跑几分钟时给客户端发
  MCP 进度帧，每跑完一个变异回调一次（带 `progressToken`/`progress`/`total`/
  `message`）。
  - `mutation_runner.py`：`tool_run_mutation` 新增 `_progress(done, total, id)` 可选
    回调；进度回调异常绝不影响主流程。
  - `registry.py`：以 `_` 开头的参数视为**传输层参数**，跳过 inputSchema 参数名/类型
    校验，且只传给**签名里声明了该形参**的工具（否则 `audit_harness` 等未声明
    `_progress` 的工具会收到多余形参，实测 8 项全红）。
  - `mcp_server.py`：`McpServer.emit` 出口 + `_make_progress_cb`；`serve()` 把写
    stdout 并 flush 绑进 `emit`，`_call_tool` 给声明了 `_progress` 的工具注入回调。
- `verify_invariants.py`：Layer 1 bijection 排除 `_` 前缀形参（传输层参数故意不进
  inputSchema，否则会误判成 schema↔签名不一致）。

### Changed
- 版本号 `0.16.2` → `0.16.3`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.2] — Wishbone 契约生成（emit_testbench 补齐 APB 之外的协议覆盖）

P0「补齐 emit_testbench 契约路径的协议覆盖」完成 APB（0.16.1）后的 Wishbone 落地。

### Fixed
- **`apb-regfile-spec/v2` 声明 `bus.protocol: WISHBONE` 被误归一化成 APB 端口**：
  - `_normalize_regfile_spec_v2` 此前无条件产出 PCLK/PRESETn/PSEL 的 APB boundary，
    用户的 Wishbone 契约得到 APB 测试台，实测报 `PCLK missing in RTL` —— 完全跑不起来。
  - 按 `bus.protocol` 分支：WISHBONE 归一化成 wishbone boundary，时钟/复位用
    `wb_clk`/`wb_rst`（与 canonical_iface / emitters 的 wb_ 命名约定一致；大写
    `WB_CLK` 会与 RTL 对不上，实测报 `WB_CLK missing`）。
  - validator 新增 wishbone 段解析：E001 缺信号、E002 数据位宽、W001 可选信号
    （sel）；wb-only spec 不再误回退进 AXI 校验分支。

### Added
- `core/types.py`：`WishboneBoundaryIR` + `BoundaryIR.wishbone` 字段 +
  `REQUIRED/OPTIONAL_WISHBONE_SIGNALS`（cyc/stb/we/ack/adr/dat_w/dat_r + sel）+
  `WISHBONE_SLAVE_EXPECTED_DIR`。
- `tb_emitter.py`：无 axil/apb 但有 wishbone boundary 时路由到已实测的原生
  `emitters/wishbone.py`。
- 实测：WISHBONE 契约 + `wb_` 前缀端口 RTL 端到端 `ok=True`，产出
  `sv_testbench` + `sim_script`。

### Changed
- 版本号 `0.16.1` → `0.16.2`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.1] — 纯 APB 契约不再被拒绝（emit_testbench 路由到原生 APB 生成器）

P0「补齐 emit_testbench 契约路径的协议覆盖」首个落地项。

### Fixed
- **`emit_testbench` 契约路径此前无条件要求 AXI4-Lite boundary，纯 APB 寄存器
  契约被直接拒绝**（实测复现 `Spec has no AXI4-Lite boundary`）：
  - 契约 IR 本来就带 `boundary.apb`，`emitters/apb.py` 也早有已实测的原生 APB
    测试台生成器 —— 拒绝是死胡同，而不是能力边界。
  - 改为：契约只声明 APB boundary 时路由到原生 APB 生成器，产出 SV 测试台 +
    Verilator 运行脚本。
  - 两个前置条件缺一不可：必须有 `apb.port_map`；必须给了 `rtl_file`（`self_auditor`
    的 A8 探针用无 `rtl_file` 的纯寄存器契约，锁「缺输入必须 fail-fast」这条护栏，
    不能改判成 `ok=True`）。
  - 实测：`apb-regfile-spec/v2` + 完整 APB4 端口 RTL 端到端 `ok=True`。

### Changed
- 版本号 `0.16.0` → `0.16.1`（`pyproject.toml` + `__init__.__version__`）。

## [0.16.0] — 覆盖率驱动变异闭环（suggest_mutations 消费 coverage_gate）

P0「打通覆盖率闭环」落地：`suggest_mutations` 此前只是注释里写的「覆盖率驱动变异的前半」
——纯正则扫 RTL 算子，从不消费 `coverage_gate` 解析出的覆盖率数据。现在接成闭环。

### Added
- **`coverage_gate.extract_covered_lines(coverage_path)`**：per-line 解析覆盖率报告，
  返回 `{file: {covered_line_numbers}}`。只认 `v_line` 点（toggle/branch 点复用 `l` 键做
  自己的锚定，语义不同）。原始 `coverage.dat`（`\x01` 分隔 key、`\x02` 分隔 key/value）
  经 `verilator_coverage --write` 转文本后解析；已是文本报告则直接解析。fail-soft：解析
  不出返回空映射（调用方退化为「无覆盖数据」）。
- **`suggest_mutations(coverage_path=...)` 覆盖率驱动模式**：只对**已覆盖**行生成变异
  —— 死代码上的变异永远不会被任何用例逃逸（杀死），纯属浪费回归预算。未覆盖的含算子行
  作为 `uncovered_hotspots` 反馈给 Agent 补用例。
- `coverage_driven` 标志 + `coverage_note`：无该文件覆盖数据时退化为旧行为并显式说明
  （不静默当成已过滤）。
- `coverage_path` 暴露在 registry schema（否则 MCP/CLI 调用方传不进来）。

### Fixed
- **零覆盖文件必须仍激活覆盖率驱动模式**：一个被仿真过但完全没执行到的文件（覆盖率 0%）
  在 `extract_covered_lines` 返回里是 `{file: set()}`。若用 set 的 truthiness 判断，`set()`
  是 falsy，会误判成「没有覆盖数据」从而把变异泄漏到所有行——恰恰是覆盖率驱动要拦掉的情形。
  改用 key 存在性判断（`file_name in per_file`）。

### Tests
- 新增 `test_suggest_mutations_coverage_driven`：锁三件事——覆盖率驱动只保留覆盖行变异、
  未覆盖热点反馈、零覆盖文件仍激活模式。
- 新增 `test_suggest_mutations_coverage_path_in_schema`：`coverage_path` 必须暴露在 schema。

### Changed
- 版本号 `0.15.5` → `0.16.0`（`pyproject.toml` + `__init__.__version__`）。

## [0.15.5] — ahb_lite 模板结构断言（最后一个 emit+lint 盲区补防）

### Tests
- 新增 `test_ahb_lite_template_structural_soundness`：`ahb_lite` 是最后一个只 emit+lint、
  没有真实 Verilator 端到端跑通的协议。用一份合法 AHB-Lite 从机（HREADYOUT 输出 +
  单调 HREADY 输入）端到端实测：模板能编译、能跑完（`$finish` 正常触发，无非法 SV）。
  把该结论固化成不依赖 Verilator 的结构断言：
  - 含自由运行时钟（否则挂死 —— 同 uart 类缺陷）；
  - 含 `ahb_write`/`ahb_read` 两个 task，且用 HREADY 握手；
  - HREADYOUT 优先于 HREADY 作为从机 ready 端口名（标准 AHB-Lite 从机同时有
    HREADY 输入 + HREADYOUT 输出，混用会被误判方向不符而拒绝 emit）。

### Verified
- 端到端扫描收尾：全部 12 个 TB 发射器都确认含自由运行时钟（`always #N <clk> = ~<clk>;`），
  无 uart 类「缺时钟 -> 挂死」残留；无 wishbone 类空实参、无 i2c 类窄位宽字面量。
  本轮**未发现新缺陷** —— ahb_lite 模板结构健全，扫描中的 FAIL 均为最小 stub DUT 的
  时序/寄存器实现问题，非模板缺陷。

## [0.15.4] — wishbone/i2c 模板编译不过（端到端扫描发现）

对全部 15 个协议发射器做端到端 Verilator 扫描（此前只有 3 个协议有真实跑通，
其余只 emit+lint —— axi4_stream/uart 两轮的真实 bug 都藏在这类盲区里），又抓出两个：

### Fixed
- **`wishbone` 模板 `wb_read` 调用留空 output 实参 -> 非法 SV，整 TB 编译不过**：
  - 模板 emit `wb_read(<addr>, );`，但 wb_read 第二参数是 `output logic [...] d`。
  - 空参数非法，Verilator 报 "Missing argument on non-defaulted argument 'd' in
    function call to TASK 'wb_read'" -> Wishbone 路径完全跑不起来。
  - 改为传模块级变量 `wb_rd_data` 接读回值。改后真实 Verilator 跑通（PASS）。
- **`i2c` 模板 `TARGET_ADDR = 7'h50` 触发 WIDTHEXPAND -> warning-as-error 编译失败**：
  - `int` 是 32 位但字面量带 7'h 位宽前缀 -> 宽度不匹配 -> Verilator 报
    WIDTHEXPAND，warning-as-error 时整个 i2c TB 编译不过。
  - 改为 `'h50`（无位宽前缀）。改后编译通过、仿真正常终止。
  - 注意：模板注释里不能出现裸 `verilator` 字样（会被当成 lint pragma）。

### Tests
- 新增 `test_wishbone_read_has_output_arg`：不依赖 Verilator，断言 wb_read 调用传了 output 实参、无空参数。
- 新增 `test_i2c_target_addr_no_width_expand`：不依赖 Verilator，断言 TARGET_ADDR 字面量不带窄位宽前缀。

## [0.15.3] — uart 模板缺失时钟产生（仿真挂死）

### Fixed
- **`uart` 模板 TB 从不产生时钟 -> 仿真永久挂死**：
  - 模板声明 `logic clk = 0` 但从不翻转，而 TB 全是 `always @(posedge clk)` /
    `repeat (N) @(posedge clk)` -> 时钟永不跳变，这些语句永久阻塞，`$finish`
    永不执行 -> `obj_uart` 二进制 100% CPU 跑不完（实测挂死）。
  - `i2c`/`wishbone` 模板都有 `always #5 clk = ~clk;`，**唯独 uart 漏了**。
  - 补上自由运行时钟 `always #5 clk = ~clk;`（时钟名跟 DUT 走，可能是 clk/aclk）。
  - 改后 uart 仿真正常终止（此前是无限挂起）。

### Tests
- 新增 `test_native_emitters_generate_clock`：不依赖 Verilator 的结构断言，
  对 uart/i2c/wishbone 三协议都断言 TB 含自由运行时钟（`always #N <clk> = ~<clk>;`，
  反向引用匹配任意时钟名）。

## [0.15.2] — coverage_gate 解析真实 Verilator 点格式 + axi4_stream 非法 disable

### Fixed
- **`coverage_gate` 此前无法解析任何真实 Verilator 覆盖率报告**（fail-closed 到形同虚设）：
  - 旧解析器只认 `L/T/B` 汇总行和 `"..."` 点格式，但真实 Verilator 5.020 的
    `verilator_coverage --write`（及原始 `coverage.dat`）输出的是 `C '<\x01 分隔 keys>' <count>` 行。
  - kind 编码在 `page` 键的值里（`v_line`/`v_toggle`/`v_branch`），covered 判定是 count > 0 —— 与
    `verilator_coverage --annotate` 一致（同样数据它报 "2/17"）。
  - 旧解析器对这些真实报告一个点都匹配不到 → `metrics` 恒为空 → 永远报 "Cannot parse"。
  - 新增 `_QUOTE_POINT_RE`/`_PAGE_KIND_RE` 解析 `C '...'` 点格式；三指标（line/toggle/branch）各按自身点归一。
  - 原始 `coverage.dat` 与 `--write` 文本两种路径都已验证（用真实 5.020 采样端到端跑通）。
- **`axi4_stream` 模板 emit 非法 `disable <task 名>`**，导致整模板编译不过：
  - 超时分支写 `disable axis_send_beat;`，但 disable 只作用于具名 begin 块，对 task 名非法
    —— Verilator 报 "disable isn't underneath a begin with name: 'axis_send_beat'"。
  - 卡死 DUT 的超时路径反而跑不起来（模板根本编译不过）。
  - 改为 `task automatic` 内合法的 `return;`。改后真实 Verilator 端到端跑通（good PASS、stuck FAIL）。

### Tests
- 新增 `test_coverage_gate_parses_real_verilator_point_format`：用保留 `\x01`/`\x02` 字节的真实采样，断言三指标各自的 total/covered。
- 新增 `test_coverage_gate_accepts_raw_coverage_dat`：原始 `.dat` 路径（自动转文本）也能解析。
- 新增 `test_axi4_stream_no_illegal_disable`：不依赖 Verilator 的结构断言，拦 `disable <task 名>` 并确认超时路径用 `return`。

### Changed
- 版本号 `0.15.1` → `0.15.2`（`pyproject.toml` + `__init__.__version__`）。

## [0.15.1] — run_sim cocotb make 失败可操作指引 + 版本号一致性

### Fixed
- **`run_sim` cocotb 后端 `make` 失败给出可操作指引**（缺陷 88 后半段，cocotb 装好后暴露）：
  - Makefile 类型检测能拦住 `bash Makefile`（127），但 cocotb 可用时 `run_sim` 真去 `make -C <dir> SIM=verilator`。
  - 一旦 Makefile 不可构建（缺 targets / 缺 VERILOG_SOURCES），make 报 `"No targets. Stop."`，返回值只剩 `"Simulation exited with code 2."` —— 用户不知道往哪查。
  - 现在识别 make 构建期失败（`No targets` / `*** ` / `no rule to make target`），补上与「工具链缺失」分支同一套 actionable hint（`run it with make` / `VERILATOR_TRACE=1`）。
- **`__version__` 版本号不一致**：`__init__.py` 的 `__version__` 停在 `0.7.7`，而 `pyproject.toml` 已到 `0.15.0`。`__version__` 是 CLI `-V` 和 MCP server 实际读取的版本号，长期误报。对齐到 `0.15.1`。

### Changed
- 版本号 `0.15.0` → `0.15.1`（`pyproject.toml` + `__init__.__version__`）。

## [0.15.0] — iface_extractor 检测 uart/i2c/wishbone

### Added
- **`iface_extractor` 新增 `_UART_PATS`/`_I2C_PATS`/`_WB_PATS` 正则模式表**，接入 `CANONICAL_INTERFACES` 自动绑定：
  - `emit_testbench` 支持 uart/i2c/wishbone 协议，但 `iface_extractor` 不识别这三个协议的端口模式 → 无法自动检测这些 DUT 的接口。
  - 新增三个协议的正则模式表，接入 `CANONICAL_INTERFACES` 自动绑定。

### Changed
- 版本号 `0.14.0` → `0.15.0`（`pyproject.toml`）。

## [0.14.0] — 覆盖率门禁测试（coverage_gate 回归防护）

### Tests
- 新增 `test_coverage_gate_pass_and_fail`：验证 coverage_gate 解析 Verilator 覆盖率文本报告、强制最低门禁（PASS/FAIL 两路径）、工具已注册。全套 162 项通过。

## [0.13.0] — 覆盖率门禁（coverage_gate，Verilator 覆盖率闭环）

### Added
- **新工具 `coverage_gate`（第 20 个原子工具）**，落地 v0.9.0 roadmap「Verilator --coverage 结果解析与最低覆盖率门禁」：
  - 解析 Verilator 覆盖率产物（`coverage.dat` 二进制 或 `verilator_coverage` 文本报告）为统一的 `line`/`toggle`/`branch` 指标。
  - 最低覆盖率门禁（`min_line`/`min_toggle`/`min_branch`），**fail-closed**：缺失或无法解析的指标即报错，绝不隐式通过。
  - 零硬依赖：import 本模块不需要 Verilator；仅当读二进制 `.dat` 时才调 `verilator_coverage`（运行时探测）。
  - 这是 v0.9.0 roadmap「覆盖率驱动变异」的另一半——`suggest_mutations`（变异推荐）+ `coverage_gate`（覆盖率门禁）双工具闭环。

### Changed
- 版本号 `0.12.0` → `0.13.0`（`pyproject.toml`）。工具总数 19 → 20。

### Tests
- 全套 161 项通过（1 项为 Verilator 依赖的既有失败）。

## [0.12.0] — self_auditor 覆盖 suggest_mutations（A23/A24）

### Added
- **`audit_harness` 新增 2 项故障注入自审计（A22 → A24）**，把 v0.9.0 新增的 `suggest_mutations` 纳入护栏审计：
  - `A23_SUGGEST_MUTATIONS_ROUNDTRIP` —— 生成的 spec 必须能被 `mutation_runner.load_mutations` 直接消费（若不可加载就是静默退化）。
  - `A24_SUGGEST_MUTATIONS_DETERMINISTIC` —— 同 RTL + 同 seed 必须产出同 spec（失败可复现）。
  - 自审计从 A1–A22 扩到 A1–A24（24 项）。

### Changed
- 版本号 `0.11.0` → `0.12.0`（`pyproject.toml`）。工具总数保持 19。

### Tests
- 全套 161 项通过（1 项为 Verilator 依赖的既有失败）。

## [0.11.0] — 自动生成变异规格（suggest_mutations，覆盖率驱动变异前半）

### Added
- **新工具 `suggest_mutations`（第 19 个原子工具）**，落地 v0.9.0 roadmap「覆盖率驱动变异」前半——解决点名的「手写 mutations.yaml 成本高」：
  - 解析 RTL 源码，按结构自动产出 `mutation_runner` 可直接消费的变异 spec（`file`/`old`/`new`/`desc`）。
  - 变异算子覆盖 5 类典型 RTL 缺陷：等值反转（`==`→`!=`）、边界偏移（`<`→`<=`、`>`→`>=`）、逻辑替换（`&&`→`||`）、位运算替换（`&`→`|`）。
  - 每个 `old` 带足上下文（±30 字符窗口），确保文件内唯一可定位（避免 mutation_runner 改错地方）。
  - **确定性**：同 RTL + 同 seed 产出同 spec（失败可复现）。
  - `out_spec` 直接落 YAML，管道进 `run_mutation`；`ops` 可按算子过滤。
  - round-trip 契约：生成的 spec 能被 `mutation_runner.load_mutations` 直接加载。

### Changed
- 版本号 `0.10.0` → `0.11.0`（`pyproject.toml`）。工具总数 18 → 19。

### Tests
- 新增 2 项：`test_suggest_mutations_generates_valid_spec`（round-trip + 多算子覆盖）、`test_suggest_mutations_deterministic`（同 seed 确定性）。全套 161 项通过。

## [0.10.0] — 拆分 waveform_diag.py（627 → scan/diagnosis 两层）

### Changed
- **拆分 `waveform_diag.py`（627 行）为扫描/诊断两层**，延续拆分节奏：
  - `waveform_scan.py`（459 行）—— 扫描层：格式探测（VCD/.vcd.gz/FST）、流式 VCD 解析（`_scan`）、首 X/Z 传播、复位窗口、AXI/AXI4-Stream/APB/AHB-Lite 死锁扫描、`_ready_of` 前缀剥离。纯扫描，不做结论解释。零硬依赖。
  - `waveform_diag.py`（175 行）—— 诊断层：把 `_scan` 结果压缩成面向文本 Agent 的结论 + 信号切片渲染。从 `waveform_scan` 导入扫描符号（含 `_ready_of`，供既有 import 点）。
- 版本号 `0.9.0` → `0.10.0`。工具总数保持 18。

### Tests
- 全套 158 项通过（1 项为 Verilator 依赖的既有失败）；standalone `test_regression.py` 全部通过。

## [0.9.0] — 拆分 sv_parser.py（1031 → lexer/builtin_parser/slang_backend）

### Changed
- **拆分 `core/sv_parser.py`（1031 行）为三个聚焦层**，延续拆分节奏、拆解 roadmap 点名的最大单体：
  - `core/lexer.py`（187 行）—— 词法层：`SVToken`/`SVPortAST`/`SVModuleAST` 节点、`strip_comments`/`sv_tokenize` 词法器、`_parse_sv_literal`/`_clog2`/`eval_int_expr` 常量表达式求值（含 clog2 与三目条件）。纯语法，零 slang 依赖。
  - `core/builtin_parser.py`（473 行）—— 内置递归下降解析器 `SVModuleParser` + `_read_rtl` + `_enrich_from_builtin`（用 builtin 补齐 slang 缺失的 interface/modport 与位宽）。
  - `core/slang_backend.py`（361 行）—— 可选 slang 子进程后端：`_find_slang_context`/`_run_slang`/`_parse_with_slang`/`slang_instantiation_targets`。零硬依赖。
  - `core/sv_parser.py`（77 行）退化为**门面**，原样 re-export 全部公共 API，既有 import 点零改动。
- 版本号 `0.8.0` → `0.9.0`。工具总数保持 18。

### Tests
- 全套 158 项通过（1 项为 Verilator 依赖的既有失败）；standalone `test_regression.py` 全部通过。

## [0.8.0] — 桥接生成器追平自家靶场 · 新增 3 条桥接联合 TB

### Added
- **`apb→axi4` 桥接联合 TB**（`emitters/bridges/apb_to_axi4.py`，既有 axi4_to_apb 的反向）：TB 作 APB 主机，AXI4 侧建模为从机；三段跨总线一致性自检（上游 APB 写被接受 → 下游 AXI4 写事务出现 → 响应沿原路返回）。
- **`pcie→axi4` 桥接联合 TB**（`emitters/bridges/pcie_to_axi4.py`）：TB 作 PCIe host，覆盖 PHY 链路训练（por_n/phy_deskew_ok）+ TLP 收发 + L1 电源管理 + LTSSM 状态检查；AXI4 侧建模为从机。
- **`axi4→ddr3` 桥接联合 TB**（`emitters/bridges/axi4_to_ddr3.py`）：TB 作 AXI4 主机，DDR3 侧建模为 PHY 从机；覆盖 POR 初始化守卫 + 全 256B 写 + 自刷新睡眠 + 唤醒 + 全 256B 读回 + DDR3 PHY 时序。
- `SUPPORTED_BRIDGES` 从 5 组扩到 **8 组**：新增 `('apb','axi4')` / `('pcie','axi4')` / `('axi4','ddr3')`。这三条靶场 RTL（`examples/multi_bus_ref/full_conversion_suite/`）此前只躺着 RTL 没有生成器，现在能直接用自家靶场跑 Verilator 端到端回归。

### Fixed
- **CHANGELOG 重复标题**（0.6.0–0.7.6 共 8 条）：自动同步脚本把同一版本标题写了两次。去重后每版本只剩一条（这正是 roadmap 点名的「自动同步脚本问题」）。

## [0.7.7] — 修复波形诊断的跨通道误配与 READY 前缀漏配

### Fixed

- **VALID/READY 跨通道误配**：`_find_handshake_deadlocks` 旧配对逻辑只按
  「READY 名以 ready_name 结尾」匹配，会把 `wvalid` 误配到 `awready`（后缀都是
  valid/ready 但通道不同）。改为同 scope + **通道前缀一致**才配对
  （`awvalid`/`awready` 的通道前缀都是 `aw`，`wvalid`/`wready` 都是 `w`）。
- **`_ready_of` 多段前缀漏配**：真实 RTL 里 VALID 名常带通道前缀
  （`axi_awvalid` / `axi_bvalid` / `u_tvalid`）。旧实现只剥 `s_`/`m_` + axis
  一段前缀，`axi_awvalid` 这类裸 `axi_` 前缀查不到 → 返回 None → 明明同时查了
  READY 仍漏报死锁（实测 `axi_awvalid`@10 拉高、`axi_awready` 从未拉高却检不出）。
  改为逐段剥前缀直到命中表项。

### 验证

| 场景 | 结果 |
|---|---|
| `axi_awvalid`@10 拉高、`axi_awready` 从未拉高 | 检出 1 个死锁，配对到 awready（修复前漏报） |
| `wvalid` 不跨通道误配到 awready | 正确配对到 wready |
| `_ready_of` 11 个前缀变体 | 全部正确（含 `axi_`/`u_`/`axis_`） |

## [0.7.6] — 波形诊断新增 APB 握手死锁检测

### Added

- **APB 握手死锁检测**（`diagnose_waveform`）。APB 是**三信号协议**
  （PSEL+PENABLE 构成请求、PREADY 应答），与 AXI 的 VALID/READY 两信号握手
  不同。死锁模式：PSEL 拉高后 PREADY 一直为低 —— 主设备等从机应答，从机永不
  应答，仿真挂死。

  日志只会说「APB 事务超时」，波形能直接指出「PSEL 从 t=30 拉高，PREADY 到
  仿真结束从未拉高」—— 指向 DUT 流控实现。

### Fixed

- **APB 信号变迁未被收集**：`_scan` 的过滤器只收集以 VALID/READY 结尾的信号，
  APB 的 `psel`/`penable`/`pready` 全被排除 → APB 死锁检测完全不工作（实测
  deadlock count=0，假阴性）。扩展过滤器加入 `PSEL`/`PENABLE`/`PREADY`。
- **`_find_apb_deadlocks` 缺 `max_t` 变量**（NameError，重构时遗漏）。

### 验证

| 场景 | 结果 |
|---|---|
| APB 死锁（psel@30 拉高、pready 从未拉高） | `deadlock count=1`，报出 psel→pready 对 |
| APB 健康（pready 会拉高） | `deadlock count=0`（无假阳性） |
| 六层门禁（完整 EDA） | **6/6**，Layer 4 `218/218` 函数 / 46 模块 |

## [0.7.5] — 修复 slang 后端对**多维 unpacked** 端口的位宽错误（两后端不一致）

### 现象

```systemverilog
input  logic [7:0] arr [2][3],      // packed [7:0]=8 位 × unpacked 2×3
input  logic [3:0] mat [0:1][0:2],  // packed [3:0]=4 位 × unpacked 2×3
```

| 后端 | `arr` | `mat` | 
|---|---|---|
| builtin | 8 ✓ | 4 ✓ |
| slang（旧） | **24**（8×3） | **12**（4×3） |

两个后端**不一致**，且 slang 的值是错的。

### 根因

slang 用 `$` 明确分隔 packed 与 unpacked：`logic[7:0]$[0:1][0:2]` 表示 packed
只有 `[7:0]`=8 位，`$` 之后全是 unpacked（两个维度）。

旧实现用 `re.sub(r"\$\s*\[..\]", "", tstr)` 逐个剥 `$[...]`。但多维 unpacked
**只有一个 `$`**：剥掉 `$[0:1]` 后，剩下的 `[0:2]` 没有前缀、不被正则匹配 →
被误算成 packed → `8*3=24`。缺陷 186 只修了**单维** unpacked 的 case
（`logic[7:0]$[0:3]` → 剥掉后无残留），多维是它的漏网之鱼。

### 修复

改为**截断到第一个 `$`**：`$` 之后（无论几维 unpacked）一律不计入端口连线宽度。

```python
_dollar = tstr.find("$")
if _dollar >= 0:
    tstr = tstr[:_dollar]   # $ 之后全是 unpacked
```

语义正确性依据：SystemVerilog 中端口连线宽度只算 **packed** 维度；unpacked
维度定义的是「多少个元素」，不改变单个连线宽度（下游 TB 按元素数展开连线，
但端口本身的位宽是 packed 部分）。

### 验证

| 端口 | builtin | slang（修复后） |
|---|---|---|
| `logic [7:0] a [0:3]` | 8 | 8 ✓ |
| `logic g [2]` | 1 | 1 ✓ |
| `logic [3:0][7:0] packed_only` | 32 | 32 ✓（多维 packed 相乘） |
| `logic [1:0][1:0][1:0] triple` | 8 | 8 ✓（三维 packed） |
| `logic [7:0] arr [2][3]` | 8 | **8** ✓（修复前 24） |
| `logic [3:0] mat [0:1][0:2]` | 4 | **4** ✓（修复前 12） |

两后端**一致且正确**。既有测试 `test_fz_unp_widths` 断言的 6 个 case 全部保持
通过（未改断言），并新增多维 unpacked 的覆盖。

## [0.7.4] — 编排层后处理拆分（orchestrator 729 → 518 行）

### Changed

- **拆分 `emitters/orchestrator.py`**（729 行，子包最大文件）的后处理部分到
  `emitters/postprocess.py`（229 行）：`add_lint_off`、`add_waveform_dump`、
  `_emit_run_script`。这三件事对所有协议**完全一致**（不依赖具体协议语义），
  拆出后编排层专注「选哪个模板 + 三道闸门」，新增协议无需改动后处理。

编排层从 729 降到 518 行；`emit_protocol_testbench` 仍在一个文件内（选模块 →
三道闸门 → 派发 → 后处理调用 → 落盘），保持单一可读入口。

## [0.7.3] — 桥接子包再拆分（bridge.py 1,117 → 最大 271 行）

### Changed

- **拆分 `emitters/bridge.py`**（1,117 行，拆分后子包最大文件）到
  `emitters/bridges/` 子包：
  - `common.py`：桥接结构识别（`classify_bridge`）+ 端口声明 helper +
    `SUPPORTED_BRIDGES` 表
  - `axi4_to_apb.py` / `axi4_to_axi4.py` / `spi_to_apb.py` /
    `ethernet_to_apb.py` / `axi4_stream_to_apb.py`：每个组合一个文件
  - `__init__.py`：派发器 `emit_bridge`
  最大文件从 1,117 降到 271 行；`emitters/bridge.py` 保留为兼容门面
  （re-export 全部符号，含 `__all__` 防止 ruff 删兼容导出）。

### Fixed

- **`SUPPORTED_BRIDGES` 循环导入**：该常量原在 `bridges/__init__.py`，而
  `classify_bridge`（在 `common.py`）要查它 → `__init__` 导入 `common` 时
  `SUPPORTED_BRIDGES` 尚未定义。移到 `common.py` 解决。

## [0.7.2] — 桥接组合全覆盖（SUPPORTED_BRIDGES 声明 = 实现）

### Added

- **ethernet→apb** 与 **axi4_stream→apb** 桥接联合 TB。此前 `SUPPORTED_BRIDGES`
  声明了 5 个组合但只有 3 个有实现，`emit_bridge` 对其余 2 个抛错（声明与实现
  不一致）。现在 **5/5 全部有实现**，声明与实现对齐。
- 两个新模板都用 `@@SENTINEL@@` + `replace()` 填充（SV 模板里大量 `$display`
  的 `%0d`/`%08h` 与 Python `%` 占位符冲突，`%`-格式化会让占位符与参数元组错位）。

### Fixed

- **流式桥接 APB 从机的重复计数**：APB 的 access 相位会持续多拍（直到 `pready`
  拉高），旧写法每拍都 `ap_writes++`，2 个 beat 被计成 3 次 APB 写——让「几个
  beat 转成几次 APB 写」这条断言失效。改用 `ap_counted` 标志做边沿检测：只在
  access 相位第一拍计数，`pready` 拉高时清除。
- **`ap_counted` 类型**：用 `int` 会让 `!ap_counted` 触发 WIDTHTRUNC 警告，
  而 Verilator 默认警告即错误 → 构建失败。改为 1 位 `logic`。
- **位宽哨兵未替换**：新模板的位宽哨兵写成了单 `@` 前缀（`[@ADDR_W-1:0]`），
  `replace()` 只匹配双 `@`（`@@ADDR_W@@`），导致网线位宽未被代入 → Verilator
  隐式建 1 位 → WIDTHTRUNC 构建失败。实测在 ethernet/axi4_stream 两个模板
  各复现一次。

## [0.7.1] — 桥接 auto 选侧修复 · SPI→APB 桥接 TB

### Added

- **SPI→APB 桥接联合 TB**（`emitters/bridge.py`）。此前 `SUPPORTED_BRIDGES` 声明了
  5 个组合但只有 2 个有实现（axi4→apb、axi4→axi4），`emit_bridge` 对其余组合会
  抛错。现在 SPI→APB 有真实实现：TB 在 SPI 侧当 master（CS_n 成帧 + SCLK 移位
  驱动 MOSI）、在 APB 侧当 slave 建模应答，校验 SPI 成帧事务被转换成 APB 写。
  用命名哨兵 `@@NAME@@` + `replace()` 填充而非 `%`-格式化——SV 模板里大量
  `$display` 的 `%0d`/`%08h` 会与 Python 占位符冲突，手写 51 参数元组无法与
  55 个占位符对齐（F507）。

### Fixed

- **`emit_testbench` auto 在桥接 DUT 上选错侧**。auto 按文件里接口出现顺序取
  第一个命中的，桥接 DUT 同时暴露 slave 和 master 侧，可能选中 master 侧——
  而所有模板都是 slave 视角，方向校验随即以「DUT port direction(s) disagree」
  拒掉一个完全合法的桥接 DUT（实测 SPI→APB 桥复现：auto 选中 apb master 侧
  被拒，同一 DUT 传 `protocol='spi'` 反而能识别出 slave 侧）。修复：
  auto 优先选 `role=slave` 的接口，让桥接 slave 侧稳定入选、进而走桥接分支。
- **桥接识别提前到单协议校验之前**。单协议方向表是 slave 视角，而桥接的 slave
  侧方向恰好相反（SPI 从机的 sclk 是 input 而非 output），先跑单协议方向校验
  会在控制到达桥接分支之前就把桥接 DUT 拒掉。现在桥接路径跳过缺端口与方向
  两道单协议闸门（桥接 TB 自己处理两侧方向）。
- **`tb_linter` READY 映射缺前缀剥离**：`_ready_of()` 现在剥掉 `s_axi_`/`m_axi_`/
  `s_axis_` 前缀，`while (!(s_axi_bvalid && m_axi_bready))` 不再被误判 R3。

## [0.7.0] — 架构拆分 · 桥接 DUT 联合 TB · 波形诊断

### Added

- **桥接 DUT 联合测试台**（`emitters/bridge.py`）。桥接 DUT 同时暴露一个 slave 侧
  和一个 master 侧；单协议 TB 只驱动一侧、另一侧 tie-off，等于完全没验证桥接
  逻辑。`classify_bridge()` 按 **role 组合**（不靠端口名前缀）识别桥接结构，
  生成双边联合 TB：TB 在上游当 master 发事务、在下游当 slave 收事务，再校验
  **跨总线一致性**。两个 examples 桥接 DUT 现可自动生成并 Verilator 实跑通过：
  `axi4_64_to_apb_32_bridge`（64→32 拆成 4 次下游访问）、
  `axi4_ooo_reorder_fabric`（数据透传）。
- **波形诊断工具 `diagnose_waveform`**（工具 17 → 18）。把 VCD 压缩成面向文本
  Agent 的结论：首个 X/Z 传播点（信号+时刻+位宽）、握手死锁窗口（VALID 拉高后
  READY 从未拉高）、恒定信号。零外部依赖；FST/LXT2 给出可操作错误而非解码异常。

### Changed

- **拆分 2,428 行单文件 `protocol_tb_emitter.py`**（全仓最大）到
  `fpga_toolbox/emitters/` 子包：公共骨架（`common.py`）、按协议分文件（11 个
  协议模板）、编排层（`orchestrator.py`）、桥接（`bridge.py`）。最大文件从 2,428
  降到 694 行；门面保留 75 行 re-export，既有 import 与测试零改动。
- 版本号 0.6.0 → 0.7.0。

### Fixed

- **wheel 漏打包子包**：`pyproject.toml` 显式列 `packages` 在新增
  `fpga_toolbox.emitters` 时被静默漏掉，安装后 `No module named
  'fpga_toolbox.emitters'`，`audit_harness` 当场失败。改用 `packages.find` +
  include 前缀。源码安装正常所以本地未发现，只有打包后才暴露（CI build job 抓到）。
- **桥接 TB 的 7 个真实缺陷**（首次实现踩到，全部修复并固化测试）：
  AXI4 下游网线宽度退化（漏声明 arsize/arburst/awsize/awburst → 构建失败）、
  APB 在 setup 相位采样 pwdata（会误报「桥接不搬数据」而让人改正确的 RTL）、
  APB 访问重复计数、`while (!(s_axi_bvalid && m_axi_bready))` 被误判 R3
  （`tb_linter` 的 READY 映射缺 `s_axi_` 前缀剥离）、SV 拼接的四层花括号转义、
  测试向量只覆盖一半位、`top_module` 与实际 module 名不一致。
- **文档计数漂移**：README / FEATURES / USER_MANUAL 里残留的「13 个工具」
  「v0.5.0」等旧文案已统一为 18 个工具 / v0.7.0+。

## [0.6.0] — Agent 控制面打通 · MCP 生产化 · 11 协议 TB

本版把 fpga_toolbox 从「Python/CLI 工具集」推进为**可被 Agent 直接接入的验证控制面**，
并补齐发布流水线。全部改动在零 EDA 环境（仅 PyYAML）下通过 6 层门禁。

### Added

- **`run_sim` 后端分发**（`verilator` / `cocotb` / `iverilog` / `auto`）。
  此前 `run_sim` 硬绑 Verilator，契约路径产出的 cocotb Makefile 永远跑不通；
  现在「契约 → cocotb TB → 运行 → 归一化」在纯工具链内闭环。只校验被选中后端
  实际需要的工具链，缺什么就在 E020 里点名。已知两种入口形态错配（Makefile 交给
  `bash`、脚本交给 `make`）会在分发阶段拒绝并给出正确用法。
- **4 个 EDA 分析工具注册**：`parse_uvm_log`、`parse_dc_pt_qor`、
  `aggregate_seed_medians`、`generate_remote_run_script`。日志解析不需要任何
  商业 EDA 许可证 —— 正是「日志是别人跑出来的」这一现实场景。工具总数 13 → 17。
- **MCP 生产化**：协议协商支持 `2025-06-18` / `2025-03-26` / `2024-11-05` /
  `2024-10-07`；`tools/call` 增加 **`structuredContent`**（与 `content[0].text`
  内容完全一致）；暴露 3 个只读 **resources**（诊断码速查表、11 类协议规范、
  工具清单）与 3 个 **prompts**（从 RTL 到变异审计、排查仿真失败、分析 EDA 跑批）。
- **`ddr5` / `spi` / `ethernet` 原生 TB 模板**：可生成 TB 的协议 8 → 11。
  三者都不复用总线时序（DDR5 用 CA 总线编码命令 + 差分 CK 互补；SPI 靠 CS_n
  成帧 + SCLK 逐位移位；Ethernet 是 tx_en 流式成帧 + 60 字节最小帧硬约束），
  均已 Verilator 实跑绿并通过故障注入验证会 FAIL。
- **changelog 索引自动化**：`scripts/sync_changelog_index.py` 校验编号唯一、
  INDEX 完整、零死链、`CHANGELOG.md` 摘要同步，并接入 Layer 5 门禁。

### Changed

- **CI 矩阵显式化 slang 维度**：4 个 `slang: true` + 1 个 `slang: false` 节点，
  双向断言「声称的环境状态 == 实际状态」。此前 slang 安装是 `continue-on-error`，
  失败会静默退化成 builtin 回退，把内置解析器的回归掩盖掉。
- **`audit_harness` 19 → 22 项**：新增 A20（EDA 解析工具真能解析夹具并拒绝坏输入）、
  A21（run_sim 后端分发与形态错配拒绝）、A22（MCP tools/list 与注册表一致）。
- **`protocol_tb_emitter` 角色文案**：按协议给出准确对端角色（SPI slave /
  link partner / DRAM device），不再一律说 "bus slave"。
- **发布流水线**：`release.yml` 接入完整 6 层门禁（零 EDA 模式）、changelog 一致性、
  MCP 协议测试；wheel 冒烟改到干净 venv 并覆盖 `--version` / `audit_harness` /
  `serve-mcp` 握手与 `tools/list`。
- `SERVER_VERSION` 改为从 `__version__` 派生，消除发版漏改点。

### Fixed

- **`$PWD` 与子进程 cwd 不一致**：`subprocess.run(cwd=...)` 不改环境里的 `PWD`，
  而 cocotb Makefile 惯用 `$(PWD)/x.sv`，导致 `run_sim` 拉起时在错误目录找源文件
  （手工 `make` 完全正常，只有工具调用失败）。现在显式同步 `PWD`。
- **Windows UTF-8 编码链**：MCP stdio 流、`subprocess` 的 `text=True` 解码、
  以及门禁调用的辅助脚本自身 `print` 中文，在 cp1252 环境下逐层崩溃。全部显式
  指定 UTF-8（`errors="replace"`），并用 `PYTHONIOENCODING=cp1252` 本地复现验证。
- `aggregate_seed_medians` 工具包装：底层返回裸 dict（无 ok 信封），旧包装当成
  信封解析，导致一次成功的聚合看起来像失败。
- 解析工具的错误信封 `tool` 字段此前写成内部模块名（`eda_campaign`），
  调用方无法区分是哪个工具失败。
- README 旧文案：`A1–A19` → `A1–A22`、「7 类协议 RTL」→「11 类」、
  「直接从 slang AST 生成」→ 说明内置解析器为主、slang 可选增强。

### Breaking

- `run_sim` 的 `backend` 参数默认 `auto`：Makefile 现在走 cocotb 后端（此前一律
  拒绝并提示用 make）。若依赖旧的「Makefile 必被拒绝」行为，请显式传
  `backend="verilator"`。


All notable changes to `fpga_toolbox` and its companion verification workbench are documented in this file.

> **完整变更清单见 [`changelog/INDEX.md`](changelog/INDEX.md)** —— 本文件只保留早期（v0.4→v0.5 合并期）的精选摘要。
> 后续迭代（changelog 20–48：eda_campaign 三轮审计、集成层修复、跨工具/输入/输出侧一致性、
> 波形与日志、文档 HTML 派生、契约路径 Makefile 运行入口、文件名注入面、门禁健壮性等）
> 按主题归档在 [`changelog/`](changelog/INDEX.md)，每条含「现象 / 根因 / 修复 / 验证」四要素。

## [Unreleased] — `.*` 通配改显式连接

### Fixed
- **6 个协议模板用 `.*` 通配连接，DUT 有 TB 未声明端口时编译失败**（`protocol_tb_emitter.py`）。上一轮给 TB 插 `lint_off PINMISSING` 只覆盖了 APB，本轮把扫描器扩到 7 协议后发现 6/7 仍 BAD：`.*` 要求 DUT 每个端口在 TB 里都有同名变量，否则 Verilator 报 `%Error: Can't find definition of variable: 'dbg_status'`——**这是硬错误，不是 PINMISSING 警告**，`lint_off` 抑制不了。改为显式端口连接后，额外端口退化为可抑制的 `PINMISSING` 警告。

  附带修 `add_lint_off()` 对参数化多行 module 头（`module tb_x #( ... );`）不生效，导致 PCIe 的 PINMISSING 一直没被抑制。

  另有一次判断失误已回退：尝试参数化 DDR4 模板位宽，但 DDR4 是 64 位定宽模型（`ddr4_adr` 高 3 位编码命令、`midx` 索引、DM/DBI 掩码全与 64 位语义耦合），参数化后 `DDR4_001/002` 从 PASS 变 FAIL。已回退并在代码里注明。教训：位宽参数化必须以「测试语义不变」为前提。详见 [`changelog/19-wildcard-to-explicit-connections.md`](changelog/19-wildcard-to-explicit-connections.md)。

## [Unreleased] — 自动畸形矩阵扫出的 3 个 TB 生成器缺陷

前四轮是「测一个点修一个点」，本轮改成写自动扫描器（8 种畸形 RTL × `verilator --lint-only -Wall`）一次抓全。

### Fixed
- **缺 reset 端口时硬连不存在的 `rst_n`**（`protocol_tb_emitter.py`）。`extract_interfaces` 已正确报 `W011` 并给 `reset=None`，emitter 却回退到猜的名字 `rst_n`，生成 `.rst_n(rst_n)` → `%Error-PINNOTFOUND`，工具仍报 `ok=True`。修复：clock/reset 任一缺失即 fail-fast 并说明原因。
- **DUT 带额外端口时 `PINMISSING` 阻断构建**。`.*` 只连 TB 声明过的同名变量，真实设计常带 `dbg`/`test_mode`/`scan_en` 等 TB 不关心的端口；Verilator 报 `PINMISSING` 且**默认把 warning 当错误**（`Exiting due to 1 warning(s)`），而 `run_*.sh` 没关它。修复：TB 插 `lint_off PINMISSING` + 脚本补 `-Wno-PINMISSING`。
- **多模块文件盲取 `mods[0]`**。文件里第一个模块是 helper 时报 `Protocol 'apb' not found in helper`，尽管文件里有带 APB 的模块。修复：遍历所有模块挑含目标协议的那个；报错列出全部模块及协议。

扫描器自身踩的两个坑（否则结论全错）：产物按模块名命名（不是用例名）导致找错文件；`-Wall` 下任何 warning 都 rc=1，不能把 rc!=0 当硬错误。新增 6 项回归检查。详见 [`changelog/18-emitter-robustness-matrix.md`](changelog/18-emitter-robustness-matrix.md)。

## [Unreleased] — TB 测试向量随位宽缩放

### Fixed
- **`emit_testbench --protocol apb` 测试向量写死 32 位，窄总线上被静默截断**（`protocol_tb_emitter.py`）。模板用 `{dw}'h12345678` 这类「宽度标注可变、值写死」的写法，对 `data_width=8` 的设备生成 `8'h12345678`，Verilator 报 8 条 `WIDTHDIGITS` + 1 条 `WIDTHTRUNC`——测试仍显示跑通，但断言的是截断后的错误值。

  修复：按 `dw`/`aw` 计算掩码与十六进制位数。三个非平凡点：只掩码值不够（`{val:08X}` 仍写出 8 个十六进制数字，位数必须一起缩放）；地址字面量同样超宽；必须保留 `APB_002` 的 `4'b1010` 部分写语义（第一版改成全字节使能使 32 位标准靶场 `APB_003` 直接失败）。

  过程中一次失误：批量替换 `"0040"` 误伤 axi4/ahb_lite 的地址字面量，导致两协议 `NameError: ahex`。靠 7 协议全矩阵生成发现，用 `git show HEAD:` 整段还原修复。详见 [`changelog/17-tb-vectors-scale-with-width.md`](changelog/17-tb-vectors-scale-with-width.md)。

## [Unreleased] — 端口方向校验（防仿真永久挂起）

### Fixed
- **`emit_testbench --protocol` 不校验端口方向，方向反向时 TB 永久挂起却报 `ok=True`**（`protocol_tb_emitter.py`）。前两轮补的是"端口存不存在"，但方向错了照样出坏产物：APB 模板的握手是 `do begin @(posedge clk); waits++; end while (!pready);`，若 DUT 把 `pready` 误写成 `input`，TB 侧没有东西驱动它，循环永远等不到响应——实测 `timeout 30` 无任何输出、被 SIGTERM 杀死。

  比编译失败更危险：方向错**不会**编译失败（只有 `UNDRIVEN` 等通用 warning，容易被 `-Wno-fatal` 吞掉），到 CI 里症状是 **job 超时**而非失败，排查方向完全被误导。

  修复：新增 `EXPECTED_TB_DIR`（按协议列出 DUT 侧应有方向）与 `_wrong_dir_ports()`，写文件前与端口存在校验一起执行；`inout` 跳过；顺带把端口名/方向解析合并成一次。`test_multi_bus_emitter_port_guard` 扩到 15 项。详见 [`changelog/16-port-direction-guard.md`](changelog/16-port-direction-guard.md)。

## [Unreleased] — DDR/HBM/PCIe 模板端口校验缺口

### Fixed
- **`emit_testbench --protocol ddr3|ddr4|hbm|pcie` 端口名不匹配时生成坏 TB 却报 `ok=True`**（`protocol_tb_emitter.py`）。上一轮补的 `REQUIRED_TB_PORTS` 只覆盖 `apb`/`axi4`/`ahb_lite`，这四个协议仍无防护。

  它们与前三个实现方式不同：**不用 `port_map`**，直接按标准端口名声明 TB 变量并用 `.*` 兜底。`.*` 只连 TB 已声明的同名变量，所以 DUT 用真实设计常见的 `inout [15:0] ddr3_dq`（模板声明的是分离的 `ddr3_dq_in`/`ddr3_dq_out`）时，Verilator 报 `Can't find definition of variable: 'ddr3_dq'` 编译失败，而工具报成功。自带靶场没暴露是因为 `ddr3_mem_ctrl.sv` 恰好用分离端口。

  修复：按各模板**实际声明**的端口名补齐 `REQUIRED_TB_PORTS`（ddr3 11 / ddr4 11 / hbm 18 / pcie 11），至此 7 协议全覆盖。`test_multi_bus_emitter_port_guard` 从 6 项扩到 12 项，新增 inout-dq 拒绝与三个参考 DUT 不回归。详见 [`changelog/15-ddr-hbm-pcie-port-guard.md`](changelog/15-ddr-hbm-pcie-port-guard.md)。

## [Unreleased] — 多总线 TB 生成器端口校验

### Fixed
- **`emit_testbench --protocol <p>` 对缺端口的 DUT 生成无法编译的 TB 却返回 `ok=True`**（`protocol_tb_emitter.py`）。协议分类器只需 4 个信号就能认出 APB（APB3 允许无 `pstrb`/`pslverr`），但 TB 模板硬连全部 9 个，`_pm()` 对缺失项退回同名占位，于是 APB3 风格 DUT 得到 `.pstrb(pstrb)` 连到不存在端口的 TB——Verilator 报 `PINNOTFOUND`，而工具已报成功。

  修复：新增 `REQUIRED_TB_PORTS` 表（按模板**实际连线**而非分类器阈值）与 `_missing_tb_ports()`，写文件前校验 DUT 真实端口，缺失即 `err_result` 并点名缺哪个端口。注意 `extract_interfaces` 的模块数据不含 `ports` 字段，需 `parse_sv_file` 兜底。新增 `test_multi_bus_emitter_port_guard`（6 项检查，含「不写出坏产物」）。详见 [`changelog/14-multi-bus-tb-port-guard.md`](changelog/14-multi-bus-tb-port-guard.md)。

## [Unreleased] — multi-bus-pass 合并（多总线能力 + 缺陷修复并集）

把外部演进版 `fpga_toolbox-multi-bus-pass`（216 文件，9 个迭代阶段）与本仓 36 个缺陷修复做真正的三方合并，而非覆盖。该版本从同一 v0.5.0 基线分出，**不含**本轮的 W102/CST/符号链接/编码等修复，直接覆盖会全部丢失。

### Added（来自 multi-bus-pass）
- **多总线原生协议分类**（`iface_extractor.py`）：新增 AHB-Lite / DDR3 / DDR4 / HBM / PCIe Gen3·4·5 / SPI / Ethernet 的分类器，`[aps]` 时钟复位正则扩到 `[ahps]`（支持 HCLK）；AXI4-Full 由 `awlen/arlen/wlast/rlast/awburst/arburst` 判定并与 axi4_lite 区分。
- **多协议 `emit_testbench`**（新增 `protocol_tb_emitter.py`，622 行）：`protocol=apb|axi4|ahb_lite|ddr3|ddr4|hbm|pcie|auto` 时不再走契约路径，直接从 RTL AST 生成自检 SystemVerilog testbench + Verilator 运行脚本，PCIe 自动展开 Gen3/4/5 × x1/x4/x16 共 9 个套件。
- **`[CHECK]` 结构化日志解析**（`result_normalizer.py`）：Verilator TB 的逐笔事务 `[CHECK]` 行被解析成 rule 级 check；有明细时不再重复输出套件级 PASS 行，无明细时退回原行为。
- **报告渲染大改**（`visual_renderer.py` 132→504 行）：SV 语法高亮、方向/位宽徽章、多项目分页面板、mutation 矩阵。
- **多总线靶场** `examples/multi_bus_ref/`（82 文件）：7 类协议 RTL、complex_datapath（AXI4-64↔APB32、OoO 重排、PCIe repack loopback）、full_conversion_suite（带 BUF_CYCS）、soc_fabric（SPI/ETH/PM/LTSSM）、omni_hub（6 接口全向 hub）。
- **`web_tools/`**：协议编辑器与仓库对比报告页；**`release.yml`**：tag 驱动的构建/冒烟/Release/PyPI 流程。

### Fixed（合并期发现的新缺陷）
- **`emit_testbench` 的 `protocol` 参数未在 `registry.py` 声明**。`tb_emitter.py` 支持它，但 `inputSchema.additionalProperties=False` 且未列 `protocol`，导致通过 MCP/`call_tool` 调用时被 `Unknown parameter(s) ['protocol']` 拒绝——多协议功能只有 CLI 内部直调可用，对外宣称支持但实际不通。已补 `protocol` 枚举参数并把 `required` 从 `["spec_path","out_dir"]` 放宽为 `["out_dir"]`（多协议路径不需要 spec_path）。
- **测试 `test_multi_bus_classifiers` 是死代码**。它定义在 `if __name__ == "__main__": sys.exit(main())` 之后，且 `main()` 未调用它——永远不会执行，多总线分类器实际零覆盖。已移入 `main()` 正常执行。

### 合并验证（全部实跑）
- 7 种协议 TB 生成全部成功；**Verilator 5.054 实跑**：APB 8/8、AXI4 6/6、AHB-Lite 6/6、DDR3、DDR4、HBM 全 PASS；**PCIe 9/9 套件 PASS**（Gen3/4/5 × x1/x4/x16，DW=64/128/512）。
- 本仓 36 个缺陷修复**全部存活**（脚本化逐项复核 13 个关键锚点 + 行为实测：符号链接逃逸仍被拒、`unresolved_instantiations` 仍在）。
- `tests/test_regression.py` ALL CHECKS PASSED；`tests/test_fusion_and_cross_repo.py` ALL FUSION CHECKS PASSED（含新增 dual-side 与多总线分类器）；`audit_harness` 9/9；`docs_check` D1–D13 全绿；`ruff check fpga_toolbox tests` 通过；Python 3.10 语法门禁通过。
- 合并期回退并重新应用的修复：`iface_extractor` 的 pure-APB draft 修复被包版本回退（纯 APB 设备又写空 `axi4_lite` 段 → 17 条 E001），已按原逻辑重新应用并把 AXI4-Full 一并纳入。

详见 [`changelog/INDEX.md`](changelog/INDEX.md)。

## [Unreleased] — 未知例化不再静默丢弃

### Fixed
- **`index_repo` 静默丢弃「例化了但仓库里没有定义」的模块**（`repo_indexer.py`）。`_find_instantiations` 只记录 `value in known` 的名字，例化厂商 IP / 加密 IP / 未克隆子模块时被完全静默丢掉：`instantiated_modules` 只剩仓库内模块、`diagnostics` 为空，下游 `resolve_deps` 的依赖闭包与 `all_files` 因此少一截却回答 `ok: True`，`copy_sandbox` 的沙箱静默缺文件。

  第一版修复直接去掉 `in known` 守卫，实测在自带靶场产生 **106 条误报**（`int`/`automatic`/`void`/`axi_lite_if` 等），噪声淹没信号，已回滚。正确做法是用 slang CST 的显式节点 `HierarchyInstantiation.type.text` 精确取例化目标（零误报），slang 不可用时返回「无法判断」并退回旧行为（宁漏报不刷噪声）。新增 `unresolved_instantiations` 字段与 `W102` 诊断，并把 SV interface 定义名（`apb_if`/`axi_lite_if`）排除，否则靶场会有 45 条误报。修复后靶场 W102 = 0 条，真实未知例化精确上报。并补上缺陷的后半段：`resolve_deps` 原来不读该字段，仍返回「看起来完整」的文件清单，现透传 `unresolved_instantiations` 并新增 `closure_is_complete` 布尔信号（`False` 表示清单不完整、不要直接拿去建沙箱）。新增 `tests/test_regression.py::test_unknown_instantiations_reported`（9 项检查，含防误报与下游透传回归）。详见 [`changelog/12-unknown-instantiation-w102.md`](changelog/12-unknown-instantiation-w102.md)。

## [Unreleased] — copy_sandbox 符号链接逃逸修复

### Fixed
- **`copy_sandbox` 跟随符号链接，把项目根之外的文件拷进沙箱**（`sandbox_copier.py`）。旧实现只做字符串层面的路径校验（拒绝对路径与 `..`），随后 `src.is_file()` 与 `shutil.copy2(src, dst)` 都会跟随符号链接，因此项目内的一个符号链接就能把项目外任意文件读进沙箱、算进 sha256 与 `file_count`。实测两条逃逸路径均成立：文件级（`rtl/link.sv -> /outside/creds.txt`）与目录级（`rtl/extdir -> /outside`，再取 `rtl/extdir/creds.txt`）。

  这是「声称隔离却泄漏」——沙箱的存在意义就是不把项目外内容带进来，而共享头文件目录、monorepo 软链这类写法很常见，契约会被轻易破坏。

  修复：字符串校验之后补一次真实路径校验（`resolve(strict=True)` 跟随所有链接），确认解析结果仍在 `project_root` 内；项目内部的相对符号链接解析后仍在 root 内，照常放行。新增 `tests/test_regression.py::test_sandbox_symlink_escape`（5 项检查）覆盖文件/目录两种逃逸与内部链接放行。详见 [`changelog/11-sandbox-symlink-escape.md`](changelog/11-sandbox-symlink-escape.md)。

## [Unreleased] — 纯 APB draft 契约修复

### Fixed
- **`extract_interfaces --emit-draft-yaml` 对纯 APB 设备生成自家 validator 拒绝的 draft**（`iface_extractor.py`）。生成 draft 时 `axi4_lite` 段是无条件写出的：RTL 只有一套 APB 端口、根本没有 AXI4-Lite 接口时，也会写出空的 `axi4_lite.port_map: {}`。而 `validator.py` 的 `has_axil = isinstance(axil_raw, dict) or not has_apb` 把空 dict 也当作「存在 AXI 边界」，于是对空 `port_map` 逐条检查 16 个必需信号，产生 **17 条 E001**。

  后果：README 推荐的两步流程（`extract_interfaces --emit-draft-yaml` → `emit_testbench --spec-path`）用在纯 APB RTL 上，第一步产物被第二步以 17 条 E001 拒绝；用户只会以为自己契约写错，而不是工具只生成 AXI4-Lite wrapper。

  修复：仅当 RTL 真有 AXI4-Lite 接口（或两种接口都没有，保持旧行为）时才写 `axi4_lite` 段。纯 APB 设备 draft 现在 0 ERROR、`validate_contract` 返回 `ok: True`；`emit_testbench` 的报错也从 17 条 E001 变为可读的 `Spec has no AXI4-Lite boundary ...`。新增 `tests/test_regression.py::test_pure_apb_draft`（4 项检查）锁死该行为。详见 [`changelog/10-pure-apb-draft.md`](changelog/10-pure-apb-draft.md)。

## [Unreleased] — 独立审计修复

本轮对 v0.5.0 做外部审计（非作者视角重跑全部工具），发现并修复 3 处「声称能做但实际静默退化」的真实缺陷。这些缺陷的共同点恰好是本项目 README 反复批判的行为——静默通过。

### Fixed
- **`slang` AST 后端此前从未真正生效**（`core/sv_parser.py`）。两个叠加的根因：
  1. `slang --ast-json -` 会把人类可读 banner（`Top level design units:` / `Build succeeded: ...`）与 JSON 混在同一个 stdout，旧代码直接 `json.loads(整段)` 必然失败；
  2. 真实 RTL 普遍 `import xxx_pkg::*` / 引用 SV interface，只把单个文件喂给 slang 会报 `unknown package/interface` 并以非 0 退出（但仍输出完整 AST），旧代码因 `returncode != 0` 整段丢弃。

  修复后：从第一个 `{` 定位 JSON；自动收集同目录 `*_pkg.sv` / `*_if.sv` 作为同批编译文件并加 `-I` include 目录；加 `--timescale 1ns/1ps` 消除缺 timescale 的噪声报错。实测：参考靶场含 module 的 39 个 `.sv` 文件 **100% 走 slang 后端、0 静默回退**（修复前几乎全为 builtin）。

- **`slang` 不导出 `InterfacePort.interfaceDef/modport`**（slang 12.x 的 ast-json 只有 `{name,kind,addr,isGeneric}`）。直接切到 slang 会丢掉 `axi_lite_if.slave` 这类信息。新增 `_enrich_from_builtin`：slang 为主后端，用 builtin 解析补齐它缺失的 interface 类型/modport，两种后端互补而非二选一。

- **`slang` 回退对调用方不可见**。新增 `W013` 诊断（`iface_extractor.py`）：slang 装了却没生效时明确上报原因，而不是静默退回 builtin。相关 W 码：`W001`（可选 axi4_lite 信号未映射）、`W010`/`W011`（无 clock/reset 时默认值提示）、`W101`（`include` 头文件未找到）。

- **`emit_testbench` 报错只有 `'awaddr'` 一个单词**（`tb_emitter.py`）。spec 缺 AXI4-Lite boundary（如纯 APB 寄存器文件）时，IR 会带着空 `port_map` 往下走，最终在生成 wrapper 时抛 `KeyError('awaddr')`，调用方看不出根因。修复后两处 fail-fast：
  - 存在 ERROR 级诊断（如 E001 缺必需 port_map）时提前失败并透传完整诊断；
  - spec 无 AXI4-Lite boundary 时明确提示「需提供 axi4_lite boundary，或用 `extract_interfaces --emit-draft-yaml` 生成」。

### Fixed（续，第二轮实机验证）

第二轮把文档标注为「待实机仿真」的 `run_sim` / `run_mutation` 真正跑通，又发现并修复 2 类缺陷：

- **`run_sim` / `run_mutation` 的数值参数不接受字符串**（`sim_runner.py` / `mutation_runner.py`）。MCP / CLI 调用方常把数字序列化成字符串（JSON number → str），schema 虽声明 `integer`/`float`，但 `call_tool` 不做类型强制。结果 `timeout_sec='1700'` 传进 `subprocess.run(timeout=...)`，其内部 `timeout - (now - start)` 抛 `TypeError: unsupported operand type(s) for +: 'float' and 'str'`。单套件路径不触发，只有全量回归（需显式传大 timeout）才暴露。修复后：入口显式 `int()`/`float()` 转换，非法值给出可读错误而非裸 TypeError。

- **「逐套件身份核对」护栏对真实日志从不生效**（`verify_suite_identities`，最严重）。旧正则 `==\s*sim:\s*(\w+)\s*==` 要求套件名后紧跟 `==`，但 `sim.sh` 实际打印 `== sim: <name> (top=<top>) ==`（套件名后带 `(top=...)` / `(WAIT=...)` 参数）。正则永远匹配不到 → 把**所有**套件误判为 missing，即使日志里套件全 PASS。后果：反静默通过护栏形同虚设——它报的是「全套件 missing」而非「哪个套件真漏了」，调用方拿到的是噪声而非信号。修正则后容忍套件名后的参数；实测真实格式日志：4 PASS 正确识别、漏跑的 `dual` 被精确标为 missing。

  该缺陷长期未被发现的原因：现有测试 fixture 用的是理想化格式 `== sim: counter ==`（套件名后直接 `==`），自己造了能匹配的假日志。已把 fixture 改为真实格式，并新增 `test_suite_identity_real_format`（6 项检查，覆盖 `(top=)` 与 `(WAIT=)` 两种变体、FAIL 识别、漏跑精确报告）。

- **`lint_tb` 违规时丢失结构化汇总**（`tb_linter.py` / `core/types.py`）。有 finding 时返回 `err_result` 且 `data={}`，调用方拿不到 `error_count/warning_count/findings` 计数字段，只能从 `diagnostics` 重新解析——与 `run_mutation`（`ok=False` 也带 `data`）等工具不一致。修复：`err_result` 新增可选 `data` 参数（默认 `{}` 保持向后兼容，不影响现有调用点），`lint_tb` 违规时显式带结构化汇总。

- **`audit_harness` 自审计漏掉最核心的反静默护栏**（`self_auditor.py`）。A1–A4 只覆盖 lint_tb / mutation 残留 / normalizer 拒垃圾 / sandbox 拒根目录四条路径，**唯独不含「逐套件身份核对」**——而它是 `run_sim` / `normalize` 的守门逻辑。这正是本轮套件身份正则失效（护栏形同虚设）却始终显示「自审计 4/4 PASS」的原因：自审计有结构性盲区。新增三项检查，自审计覆盖从 4 项扩至 7 项：
  - **A5** `SUITE_IDENTITY_REAL_FORMAT`：真实格式日志能解析 + 漏跑套件被精确抓出；
  - **A6** `SUITE_IDENTITY_ALL_PASS`：套件齐时 `all_verified=True` 不假报警；
  - **A7** `RUN_SIM_VERSION_GUARD`：伪造 `meets_min_version=False` 环境，确认 `run_sim` 在 Verilator 版本不达标时显式 E020 拒绝而非静默运行。

  连带修掉一处测试脆性：`test_audit_and_registry` 硬编码断言 `passed == 4`，加检查即误报为回归。改为断言「全部通过且 `passed >= 9`」（增检查不破、删检查会报），并给 A7 的 `r_sim`/`e020` 加了预置初值守卫，避免 `tool_run_sim` 抛异常时变成未定义变量 TypeError。

  自审计覆盖最终从 4 项扩至 **9 项**（A1–A9），新增的三项分别锁死：套件身份核对解析真实日志（A5）、套件齐时不假报警（A6）、Verilator 版本守卫 E020（A7）、emit_testbench 缺 boundary 时 fail-fast（A8）、slang 回退对调用方可见（A9）。后两项专门覆盖本轮修的两个静默退化缺陷，确保它们不会再次悄悄回归。

## [Unreleased] — 真实第三方代码验证

用 GH 上 3 个真实 AXI↔APB 桥仓库（`axi_to_apb`、`AXI4-Lite-to-APB-Bridge`、`AXI4_Lite_APB4_Bridge`，共 11 个 RTL/TB 文件）实测工具箱，验证其在非自带靶场上的表现。

### 结果
- `index_repo`：3/3 正确解析（模块/端口/参数/例化）。
- `extract_interfaces`：3/3 正确识别 AXI4-Lite(slave) + APB(master) 协议、时钟/复位、端口映射。
- `lint_tb`：**发现 1 个真实漏报**（见下）。

### Fixed
- **`index_repo` 的 `file_path` 归属在 `include` 拼接仓库上错乱**（`repo_indexer.py`）。做跨工具集成测试（index_repo → resolve_deps → extract_interfaces）时发现：`datapath` 实际定义在 `datapath.v`，但 index_repo 标成 `top_proc.v`——因为 `top_proc.v` include 了 `datapath.v`，解析器展开后 `datapath` 出现在两个文件的解析结果里，modules 字典按名去重时「排序靠后的文件覆盖前面的」，`top_proc.v` 覆盖了正确的 `datapath.v`。下游 `extract_interfaces(file_path)` 因此返回的第一个模块是 `top_proc` 而非 `datapath`（跨工具不一致）。

  修复：新增 owner 归属表——模块应归属到**原始文本里真正声明 `module <name>`** 的文件（`_module_body` 在该文件能定位到自身定义体），而非 include 展开后恰好覆盖的文件。实测 riscv-cpu：`datapath→datapath.v`、`regfile→regfile.v`、`DATA_MEMORY→ram.v` 全部修正。

  这是 #12（例化归属）的姊妹缺陷：#12 修的是「例化归属错」，本条修的是「file_path 归属错」，两者同源于 `include` 展开，但需分别处理。

- **`audit_harness` strict 失败时丢失逐项结果**（`self_auditor.py`）。排查全部 12 工具的错误路径后，又发现 `audit_harness` 在 `strict` 且有失败时返回 `err_result` 丢 `data`——调用方只看到「自审计 N 项失败」的汇总，看不到**哪几项失效**（而那正是自审计的核心价值：定位哪个护栏坏了）。修复后 E040 返回时显式带 `data`（含逐项 `passed/failed` 的 `checks`）。至此 `lint_tb`(#6)、`run_mutation`(#10)、`audit_harness` 三处同类缺陷全部修完，根因都是 `err_result` 默认丢 `data`。

- **`run_mutation` 分数低于门槛时丢失逐变异结果**（`mutation_runner.py`）。`score < min_score` 返回 `err_result` 且 `data={}`，调用方只看到一句「50% < 100%」，看不到**哪些变异存活**——而那正是变异测试的核心价值（存活变异 = 测试盲区）。与上轮 `lint_tb` 同类修复：E031 返回时显式带 `data`（含 killed/survived/results）。

  实测：include 拼接仓库（`leaf.v` + `top.v`）上，M01（加法改减法）被杀、M02（改实例名）存活——修复后能看清 M02 是等价变异，而非只有一句分数不足。

- **`index_repo` 例化归属在 `include` 拼接仓库上全错**（`repo_indexer.py`）。用 2 个真实 RISC-V 核仓库实测时发现：这些仓库用 `` `include`` 把多个子模块定义拼进一个翻译单元（如 `Single_Cycle_Top.v` include 了 PC/ALU/寄存器堆/存储器全部子模块）。旧实现把**整个文件源**交给例化扫描，导致文件里**每一个**模块都继承该文件的全部例化——12 个模块里有 11 个被误标「例化了 PC/寄存器堆/存储器」，而那些其实是顶层 `Single_Cycle_Top` 的例化。叶子模块 ALU/Register_File 呈现 8 条错误例化。

  修复：新增 `_module_body(name, src)`，用 token 行号定位 `module <name>` 到配对 `endmodule`，只把该模块**自身定义体**交给例化扫描。`include` 展开进来的子模块在本文件原始文本里没有自身 `module` 声明时不归属任何例化（返回空串，而非回退到整个文件源）。

  实测两个真实 RISC-V 仓库：32-bit Single-Cycle（include 拼接）修复前 11 个模块误带 8–9 条例化 → 修复后仅 `Single_Cycle_Top` 带 9 条、叶子全 0；riscv-cpu 同样修正。新增 `test_index_repo_include_boundary`（3 项检查）锁死该行为。

- **`lint_tb` 漏报 `wait()` 形式的握手风险**（`tb_linter.py`）。R1/R3 旧实现只匹配 `while (!BVALID) @(posedge clk);`，不识别语义等价的 `wait (BVALID);`。而真实第三方 testbench 广泛使用 `wait()`——实测 GH 的 `AXI4_Lite_APB4_Bridge`，其 write task 在 `bready=1'b0` 下 `wait(bvalid)`，与 R1 抓的 `while(!bvalid)` 是同一风险模式，却完全漏报。修复后新增 `wait(expr)` 检查（兼容裸信号名 `bvalid` 与带前缀 `axi.BVALID`，大小写不敏感），并在 `wait` 同时检查 READY 时正确判定为干净。实测该真实 TB：旧实现 0 报告 → 修后抓出 3 处 R3（bvalid×2、rvalid×1）。

### Tests
- 新增 `test_lint_wait_form`（3 项检查）：`wait(bvalid)` 无 READY → R3；`wait(bvalid && bready)` → 干净。
- 新增 `test_index_repo_include_boundary`（3 项检查）：include 拼接项目的例化归属正确。

- **参考靶场 `mutate.py` 的路径与靶场布局不一致**。`MUTATIONS` 里 33 条的 `file` 是相对 `mutate.py`（原 `axi/` 平铺布局）的裸文件名，但靶场把这些 RTL 放进了 `axi/sv/` 子目录，导致 `run_mutation` 用 `<workdir>/<file>` 解析时 33 条全部 `Missing file`。这是靶场拷贝时目录布局漂移，属已知限制：使用 `run_mutation` 时需让 spec 的 `file` 路径与实际布局一致（靶场为 `axi/sv/` 前缀）。

- **`emit_testbench` 生成的测试台对 AXI↔APB 桥无法运行**（`tb_emitter.py`，核心用途）。用真实 AXI↔APB 桥实测时发现：生成的 cocotb 测试台只驱动 AXI4-Lite 侧，完全不驱动 APB 侧——而桥的 APB 侧是 master，需要连 APB slave 才能完成事务。APB 侧 input（pready/prdata/pslverr）被 tie 0，桥发起读后等不到 pready，触发 P_003 RVALID timeout（240ns 失败）。

  修复：`_emit_cocotb` 生成 APB slave 响应器（`cocotb.start_soon`），响应桥的 APB 读写（write 存 mem、read 返回 mem、拉高 pready）。APB 端口经 wrapper 连到 obs_ 探针，cocotb 从 `dut.obs_*` 驱动。实测：AXI↔APB 桥的 cocotb 测试台 `test_axil_rules` **PASS**（4470ns，TESTS=1 PASS=1 FAIL=0）—— emit_testbench 生成的测试台首次对真正的 AXI↔APB 桥运行通过。

  另：APB obs_ 探针/tie_off 位宽改用该端口实际宽度（paddr/pwdata/prdata=32，pstrb=4），修 WIDTHEXPAND。

### Verified（实机，第二轮续）
- `render_visual_report` 实际渲染验证：生成 1036 字节 SVG（含 DUT 框 + 2 个依赖模块 + `axi4_lite(2), apb(2)` 接口端口数标注）与 1799 字节 HTML，`consistency_ok: True`，无静默退化。注意 CLI 的 `extracted_interfaces` 需传 JSON **数组**（传两个独立 dict 会被当成字符串报 `'str' object has no attribute 'get'`）。
- `lint_tb` 对真实 testbench（非故障注入脚本）跑通：在 `axi/sv/` 扫出 2 ERROR（R3）+ 22 WARNING（R1）。经代码核对，R1 全是「READY 在循环外预先置高」的合法模式（静态规则无法做数据流追踪，归为 WARNING 合理）；R3 抓到的是 testbench **故意**保持 READY=0 等 VALID 的边界场景（测「响应未取走时另一通道可完成」），spec 上确有死锁风险，报 ERROR 是有价值的真实信号而非误报。

### Verified（实机）
- Verilator 5.054 完整 `make install`（补装 `help2man` 后）——此前手工安装把源码树误拷进 `share/verilator/include`，导致包装脚本 `verilator` 推导的 `VERILATOR_ROOT` 找不到 `verilated_std.sv`，所有依赖内置 std 的构建报 `%Error: Cannot find verilated_std_waiver.vlt`。重装后 include 干净、`verilated_std.sv` / `verilated_std_waiver.vlt` / `verilated.mk` 齐全。
- `run_sim` 单套件（counter，20 checks）首次跑（清空产物）端到端 PASS；`run_mutation` 单变异（M01 地址译码错位）被正确 KILLED（`mutation_score: 100.0`），`try/finally` 强还原验证通过（跑完无残留），E030 残留拦截验证通过（预置未还原变异时拒绝运行）。
- 说明：25 套件全量回归在 `run_sim` 默认 300s 超时内跑不完（实测需更久），属超时配置问题而非缺陷，需显式传更大的 `--timeout-sec`。

### Tests
- `tests/test_fusion_and_cross_repo.py` 新增两组回归：
  - `test_slang_backend_real_rtl`（7 项检查）：锁死 slang 后端在真实 RTL 上的生效、无静默回退、W013 可见性；
  - `test_emit_testbench_error_paths`（5 项检查）：锁死两条错误路径都给出清晰信息而非 cryptic KeyError。

## [0.5.0] - 2026-11-22

### Added
- **4 个新原子工具（总数由 8 个扩展至 12 个）**：
  - `lint_tb`（`fpga_toolbox/tb_linter.py`）：整合原 `agent/verilog` 的时钟沿竞争（C1–C2）、AXI 握手死锁（R1–R4）与静默通过（S1–S3）静态检查规则。
  - `run_sim`（`fpga_toolbox/sim_runner.py`）：封装 Verilator ≥ 5.040 + slang 仿真、`stdbuf` 日志保活与逐套件身份校验（`verify_suite_identities`），缺工具时显式报 `E020/E021` 拒绝静默通过。
  - `run_mutation`（`fpga_toolbox/mutation_runner.py`）：参数化 RTL 变异测试引擎，内置 `try/finally` 强还原、残留变异拦截（`E030`）与杀死率门槛（`E031`）。
  - `audit_harness`（`fpga_toolbox/self_auditor.py`）：A1–A4 故障注入式自审计，验证护栏出错时必非零/非 ok 退出。
- **环境探测模块**：新增 `fpga_toolbox/eda_env.py`，移植 `vlt_env.sh` 的 Verilator ≥ 5.040 最低版本拦截逻辑。
- **现代 SV 解析与 APB 协议支持**：
  - `sv_parser.py` 新增可选 `slang --ast-json` 后端，内置解析器原生识别 SV `interface/modport` 端口并输出 `W012` 告警，消除 1-bit `tie_off` 误判。
  - `iface_extractor.py` 新增 APB3/APB4 分类器与主从角色判定。
  - `types.py` / `validator.py` 新增 `ApbBoundaryIR`、`BitFieldIR`、`QualityGatesIR`，兼容 `apb-regfile-spec/v2` JSON 规格，新增位域重叠（`E013`）与位宽越界（`E014`）校验，扩展寄存器属性至 `RO/RW/W1C/W1S/RC/RSVD/WO`。
- **交互式 Web 工具与报告（`web_tools/`）**：
  - `web_tools/protocol-editor.html`：单文件自定义协议编辑器（全 Pills/按钮组、`TB ➔ DUT` ⇄ `TB ⬅ DUT` 单击切换、`control/state/data` 分类、Verilog 复位字面量、可隐藏位宽列、彩色单胶囊通道组枚举与管理弹窗、每通道对称 `TX/RX` 与一键镜像补齐、交互式波形沙箱、内置 Mini-TLC BFS 模型检测器，支持导出 YAML / SV Monitor / TLA+ `.tla` / JSON）。
  - `web_tools/repo-comparison.html`：双仓库架构与跨库实测对比报告。
- **参考靶场与测试文档**：
  - `examples/axi_apb_ref/`：完整纳入 `agent/verilog` 的 AXI4-Lite ↔ APB 桥 DUT、VIP、25 个 Verilator 测试套件与 `regfile_spec.json`。
  - `tests/test_fusion_and_cross_repo.py`：跨库解析、位域校验、静态 Lint、变异测试、Verilator 身份核对与自审计回归套件。
  - `docs/TEST_REPORT_AND_PLAN.md`：全工具实测结果与外部 EDA/CI 环境测试方案。
  - `docs/verification-schemes-report.html`：FPGA 仿真与验证全景方案说明报告（5 类仿真引擎 + 6 大验证方法论 + 3 套项目落地配方与缺陷拦截地图）。

### Changed
- `tb_emitter.py`：补全 cocotb 生成器对 `write_mask`、RO/RSVD 不可变检查、`random_backpressure` 与 `iterations` 压测的消费，采用 `startup → 阶段测试 → drain → finalize` 生命周期。
- `result_normalizer.py`：支持 Verilator 多套件日志身份核对及 `coverage_summary` / `mutation_summary` 透传（schema 升至 `1.1`）。
- `visual_renderer.py`：内置 HTML 标签平衡与规则行数一致性自检（`W050/W051`），并渲染覆盖率与变异摘要。
- `.github/workflows/ci.yml` 与 `pyproject.toml`：升级至 `0.5.0`，新增跨库回归测试与 `audit_harness` CI 门槛，并在 ruff 配置中排除 `examples/` 参考靶场。

## [0.4.0] - Prior Baseline
- 原始 `hana-ame/fpga_toolbox` 8 个原子工具、MCP Schema 导出、CLI 三层入口与沙箱防误删契约。

<!-- BEGIN AUTO-GENERATED CHANGELOG SUMMARY -->
<!-- 本段由 scripts/sync_changelog_index.py 自动生成，请勿手工编辑。
     完整清单见 changelog/INDEX.md；运行 `python3 scripts/sync_changelog_index.py --write` 重新生成。 -->

### 最近 12 条变更

- **198** · [切面回放的两个修复：`fscanf` 换行转义 + `module` 字段被覆盖成空](changelog/198-replay-boundary-and-module-field.md)
- **197** · [大 VCD 扫描热点缓存（2.4 倍加速）](changelog/197-vcd-scan-hotpath-caching.md)
- **196** · [`emit_harness` 支持声明式多阶段编排 `phases`](changelog/196-harness-declarative-phases-and-responder.md)
- **195** · [`trace_replay` 全面升级（NBA / 输出比对 / 握手反压 / 流式向量 / 多时钟 / FST）](changelog/195-trace-replay-nba-export-backpressure-streaming-fst.md)
- **194** · [修复 `HARNESS_TXN` JSON 引号与完整握手触发条件](changelog/194-harness-txn-json-quoting-and-handshake.md)
- **193** · [注册 `compare_harness_transactions` MCP 工具（第 32 个原子工具）](changelog/193-mcp-tool-compare-harness-transactions.md)
- **192** · [修复 `struct packed` 端口位宽退化与 SV `interface` 任务名错配](changelog/192-harness-struct-packed-and-sv-interface.md)
- **191** · [`multi_port` 标准总线驱动器方向感知（支持 DUT=Master）](changelog/191-harness-master-slave-direction-aware.md)
- **190** · [`multi_port` 夹具接入 `clock_domains` 按接口分域驱动与监测](changelog/190-harness-per-interface-clock-domain.md)
- **189** · [实例参数覆盖 `param_overrides` 全链路传播](changelog/189-param-override-propagation.md)
- **188** · [`repo_indexer` 持久化磁盘增量索引缓存](changelog/188-repo-indexer-persistent-cache.md)
- **187** · [`ProjectContext` 支持 `.xpr`/`.bd`/`.qsf`/`.core` 与 `emit_harness` VHDL 混合语言感知](changelog/187-project-context-build-systems-and-vhdl-harness.md)

<!-- END AUTO-GENERATED CHANGELOG SUMMARY -->

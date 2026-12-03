# Changelog 索引

按迭代阶段拆分为独立变更记录，避免单文件臃肿：

- [01 · v0.5.0 双仓融合基线](01-v0.5.0-fusion.md) — 12 原子工具、参考靶场、协议编辑器与对比报告
- [02 · 独立审计与第三方真实仓库验证](02-independent-audit-and-third-party.md) — 外部独立审计、第二轮实机验证与第三方仓库实测修复
- [03 · 双侧 AXI4-Lite + APB 桥支持与零 WIDTHEXPAND 重构](03-dual-side-bridge-support.md) — `emit_testbench` 双侧桥 APB 从机模型重构、`cocotb + Verilator` 端到端通过
- [04-multi-bus-hbm-pcie-ddr-ahb.md](04-multi-bus-hbm-pcie-ddr-ahb.md) — Native AHB-Lite / DDR3 / DDR4 / HBM / PCIe Gen3·4·5 (×1/×4/×16) classifiers, simulatable SV benchmark, and 7-stage live Verilator + mutation verification
- [05-multi-protocol-emitter-and-pcie-3x3.md](05-multi-protocol-emitter-and-pcie-3x3.md) — Multi-protocol `emit_testbench` (APB/AXI4/AHB/DDR3/DDR4/HBM/PCIe 3×3), native `[CHECK]` parsing, and per-project tabbed interface report pages
- [06-complex-dual-if-repack-ooo-loopback.md](06-complex-dual-if-repack-ooo-loopback.md) — Dual-interface translation (AXI4-64↔APB32), AXI4 OoO/same-ID fabric, PCIe 3DW/4DW/Split-CplD loopback, 256B golden scoreboards, and 3/3 middle-logic mutation kills
- [07-soc-fabric-spi-eth-pm-an-ltssm-mem.md](07-soc-fabric-spi-eth-pm-an-ltssm-mem.md) — SPI/Ethernet classifiers, bidirectional conversions (SPI↔APB, ETH↔AXI4, APB+PCIe, AXI4→DDR), POR/negotiation-fail/sleep handshakes, built-in shared MEM, and 12/12 (100%) RTL mutation kills
- [08-full-conversion-matrix-buf-cycs-syntax-color.md](08-full-conversion-matrix-buf-cycs-syntax-color.md) — Real direction/width pills (zero `-`), SV syntax color highlighting, configurable `BUF_CYCS=0/2/4` bridges (`APB→AXI4`, `PCIe→AXI4`, `AXI4→DDR3`), and full 256B sweeps (97 Verilator + 7 cocotb checks)
- [09-unified-omni-bus-hub-hotplug-buf.md](09-unified-omni-bus-hub-hotplug-buf.md) — Unified 6-IF all-directional hub (`soc_omni_bus_hub.sv`), Ethernet/PCIe hot-plug disconnect/reconnect, tri-domain sleep/wake, `BUF_CYCS=0/2/4`, 115 Verilator + 7 cocotb checks, and 15/15 (100%) RTL mutations

## eda_campaign 集成

- [10-synopsys-vcs-dc-pt-campaign-integration.md](10-synopsys-vcs-dc-pt-campaign-integration.md) — Synopsys VCS/UVM `parse_uvm_log`、DC/PT `parse_dc_pt_qor`、PT 黑盒网表清理与远端 `csh`/`/dev/shm` 启动器。⚠ 诊断码已从 `E040–E045` 平移为 `E046–E050`（`E040` 被 `audit_harness` 占用）

## eda_campaign 审计

- [20-eda-campaign-audit.md](20-eda-campaign-audit.md) — 审计 `clean_netlist_for_pt` 发现 2 个真实缺陷：参数化 `#(...)` blackbox 实例完全不被清理（`removed=0`）、注释中的 `endmodule` 导致成块扫描错位并往注释里注入 assign。附一次自我纠偏：位选择不应被合并成根 net
- [21-eda-campaign-audit-2.md](21-eda-campaign-audit-2.md) — 第二轮审计剩余 5 个函数：`generate_remote_run_script` **命令注入**（实测可执行任意命令）、`aggregate_seed_medians` 传错层级静默返回空、配对基线用不完整数据判「逐位一致」
- [22-eda-campaign-audit-3.md](22-eda-campaign-audit-3.md) — 第三轮审 `parse_uvm_log` 正则层：千分位 `10,000` 被截成 `10`（**可致假通过**）、`delivered=` 依赖字段顺序

## 集成层修复

- [23-clean-pt-netlist-tool-registration.md](23-clean-pt-netlist-tool-registration.md) — `tool_clean_pt_netlist` 是 ToolResult 信封却不注册（CLI/MCP 都调不到）；README 仍称 `eda_campaign`「尚未实现」；顺带把硬编码 `tools==12` 断言改为下限
- [24-pt-netlist-residual-guard.md](24-pt-netlist-residual-guard.md) — `clean_pt_netlist` 只检查「有没有清理动作」不检查「清理是否生效」，缺分号网表静默产出仍含黑盒的坏网表；新增产物自检 + `E051` + A10 自审计项

## 跨工具一致性

- [25-call-tool-required-and-outdir-cwd.md](25-call-tool-required-and-outdir-cwd.md) — 跨工具 schema↔签名扫描发现：`out_dir` 为空时 4 个产物静默写进调用方 cwd；根因是 `call_tool` 从不校验 schema 的 `required`
- [26-call-tool-enum-and-type-validation.md](26-call-tool-enum-and-type-validation.md) — `call_tool` 也不校验 enum 与 type：非法协议名报错指向 RTL，「string 传 int」漏出 CPython 内部错误；同时保留数字字符串兼容（MCP 序列化）

## 输出侧一致性

- [27-sva-heartbeat-anti-silent-pass.md](27-sva-heartbeat-anti-silent-pass.md) — SVA checker 通过时零输出，导致「全部通过」与「checker 没跑」都归一化成 `NO_RESULTS`；加心跳探针使三态可区分
- [28-cocotb-incomplete-report.md](28-cocotb-incomplete-report.md) — cocotb 每记录一条 check 就落盘却无「已跑完」信号，测试崩在第 1 条断言时残缺报告仍判 PASS；加 `completed` 标记 + `COCOTB_INCOMPLETE`
- [29-verilator-missing-summary.md](29-verilator-missing-summary.md) — Verilator 套件在 CHECK 之后崩、无 `PASS:`/`FAIL:` 汇总行时仍被判 PASS；改用「启动套件数 vs 汇总行数」计数校验（逐名匹配会误伤 `PASS: all 20 ...` 这类日志）

## 输入侧一致性

- [30-lint-tb-sv-silent-pass.md](30-lint-tb-sv-silent-pass.md) — `scan_silent_pass` 只被喂 `.sh`/`.py`，SV 测试台从不进入该扫描器，于是 README 头号宣传场景（TB 只 `$display("DONE")` 就结束、无任何判定）返回 `ok=True`；新增 `S4` 规则 + 自审计 `A11`

## 观测能力（波形 / 日志）

- [32-waveform-and-log-capture.md](32-waveform-and-log-capture.md) — 工具箱原先没有波形与日志持久化（只返回 4000 字符 tail）；新增 `run_sim --log-dir/--waveform/--require-waveform` 与 TB 内 `$dumpfile/$dumpvars`。修 4 个「说抓到了其实没有」的缺陷：`wave_path` 未声明编译失败、矛盾组合静默通过、**旧波形冒充本次证据**、**FST 缺 lz4 头时产出后缀 .fst 内容是 VCD 的假文件**；新增诊断码 `E024`/`E025` 与自审计 `A12`
- [33-contract-path-waveform.md](33-contract-path-waveform.md) — **契约路径（文档示例 1）完全没有波形支持**：`--spec-path` 走 tb_emitter 而非 protocol_tb_emitter，产出的 wrapper 一个 `$dumpfile` 都没有。修时连踩 3 个坑：兜底文件名裸输出导致契约 TB **编译不过**、编译期 `` `ifdef WAVE_DUMP `` 是没人 define 的**死宏**（静默失效）、`waveform=True` 脚本不响应 `WAVE=1` 时无声返回空。新增 `W014` 与自审计 `A13`
- [34-blockquote-code-block.md](34-blockquote-code-block.md) — `convert()` 的 blockquote 分支不认 ```` ``` ```` 围栏，引用块内的代码被平铺成一段、整段内容丢失并泄漏 `\x00` 占位符（自检当场报）。围栏解析抽成 `_render_fence`，blockquote 递归调 `convert()`；附确认契约路径 cocotb TB 能真跑通 + cocotb 2.x 的 4 个反直觉配置点

## 契约路径 Makefile 与运行入口

- [35-contract-path-makefile.md](35-contract-path-makefile.md) — 契约路径 cocotb TB **没有运行入口**（只产 4 个源文件，多协议路径却有 run_*.sh）。实测踩坑 cocotb 2.x 的 4 个反直觉配置：`TOPLEVEL_LANG=verilog`（写成 verilator 会**静默跳过**仍报 TESTS=1）、默认 simulator=icarus、`cocotb-config` 属 cocotb_tools、波形须 `VERILATOR_TRACE=1`。生成可直接 `make` 的 Makefile
- [40-run-sim-makefile.md](40-run-sim-makefile.md) — `run_sim` 把契约路径的 Makefile 当 shell 脚本执行（code 127）。加 Makefile 类型检测，返回可操作指引（用 `make -C ...`、波形加 `VERILATOR_TRACE=1`）
- [44-makefile-cocotb-missing.md](44-makefile-cocotb-missing.md) — 契约路径 Makefile **无 cocotb 时报晦涩的路径错误**（`$(shell cocotb-config ...)` 展开成空串 → `include /Makefile.sim`）。加 cocotb 前置检查报明确安装指引
- [45-contract-makefile-incdir.md](45-contract-makefile-incdir.md) — 契约路径 Makefile **不支持 RTL 的 `include 依赖**（make_project 生成的 RTL 首行就是 `include "defs.svh"`）。复制 inc 目录 + Makefile 加条件 `-I$(INCDIR)`

## 文件名与命令注入面

- [39-makefile-name-collision.md](39-makefile-name-collision.md) — RTL 与生成产物**同名时覆盖 wrapper、产物销毁**（`--rtl-file .../reg_slave_axil_wrap.sv`）。修两层：加冲突检测 + 把检测提到写产物之前（旧实现只拦 RTL 复制，拦不住产物已写入）
- [41-makefile-name-collision-rtl.md](41-makefile-name-collision-rtl.md) — RTL 文件名就叫 **`Makefile`**：模板覆盖 RTL，产物损坏（`grep "module dut"` 0 命中）。冲突检测的 `_reserved` 列表漏了 Makefile 本身，补上
- [42-rtl-filename-makefile-injection.md](42-rtl-filename-makefile-injection.md) — `--rtl-file` 文件名含 make 元字符（`$`/空格/引号/分号）**损坏 Makefile 语法 / 命令注入面**（与 eda_campaign 的 SSH/SCP 注入同类）。加文件名白名单 `^[A-Za-z0-9_.-]+$`

## 文档与门禁健壮性

- [31-docs-html-derivation.md](31-docs-html-derivation.md) — 文档 HTML 版定位为派生产物（markdown 唯一事实源）：写派生器时踩到 4 个真实缺陷——`<strong>` 被转义成可见文本、把 `.md` 无脑改 `.html` 造成 3 个死链、页面出现两个 `<h1>`、**f-string 表达式含反斜杠（仅 py3.12+ 允许，本地 3.13 测不出、CI 3.10/3.11 直接 SyntaxError）**；后者暴露语法门只扫 `fpga_toolbox`+`tests` 的覆盖漏洞，一并修好并加本地回归
- [36-non-utf8-rtl.md](36-non-utf8-rtl.md) — **非 UTF-8 RTL 报误导性诊断**：latin-1 注释让 `read_text(utf-8)` 抛 UnicodeDecodeError → 整份 RTL 变空 → 误报 **19 个 E011 端口缺失**（真错因是编码）。新增 `_read_rtl` 容错解码
- [37-mutation-non-utf8-rtl.md](37-mutation-non-utf8-rtl.md) — **变异测试的非 UTF-8 RTL：崩溃 + try/finally 永久破坏风险**。`errors="replace"` 会让 finally 把含 U+FFFD 的文本写回（实测 2 个 0xe9 全丢）—— 变异测试测完把被测 RTL 改坏。改按字节读写
- [38-cli-atfile-non-utf8.md](38-cli-atfile-non-utf8.md) — CLI `@file.json` 非 UTF-8：未捕获 `UnicodeDecodeError` 带完整堆栈直接冒泡给用户。捕获转 `ValueError` + `main()` 输出结构化错误
- [43-git-hook-repo-root.md](43-git-hook-repo-root.md) — `install_git_hook.sh` 从非 scripts/ 目录运行时**误报 Not a git repository**（REPO_ROOT 依赖脚本自身位置）。改用 `git rev-parse --show-toplevel`
- [46-tb-linter-comment-strip-hardening.md](46-tb-linter-comment-strip-hardening.md) — tb_linter 9 处朴素 `split("//")[0]` 加固为 `_strip_comment`（跳过字符串内 `//`）。**诚实标注**：2590 行真实 SV 验证行为等价 0 差异，未证实造成实际错误判定，故非缺陷修复
- [47-boolean-string-coercion.md](47-boolean-string-coercion.md) — **boolean 参数不接受字符串**（`waveform="true"` 被 Invalid type 拒，而 `timeout_sec="300"` 接受）。加字符串兼容（只接受明确布尔字面量，**绝不静默转 False**）
- [48-generated-shell-syntax-audit.md](48-generated-shell-syntax-audit.md) — 自审计新增 **A14**：生成的 shell 脚本语法/`set -u` 运行期校验（真跑 stub 脚本抓 unbound variable）。含 runtime 检查的「假验证」陷阱教训（BIN echo 0 次 = 没跑到 run_one）


## 输入健壮性与误报封堵（沙箱 / shell / CLI / 依赖解析 / lint）

- [49-mutation-target-containment.md](49-mutation-target-containment.md) — `run_mutation` 变异目标无沙箱约束，绝对路径 / `..` / 指向外部的符号链接会被 `write_bytes` 改写工作目录之外的文件（`try/finally` 还原只在正常走到时生效，crash 落在 write 与 restore 之间就永久破坏外部文件）。加 `_resolve_mutation_target`：越界目标跳过不改写，合法目标照常变异并还原
- [50-remote-work-dir-injection.md](50-remote-work-dir-injection.md) — `generate_remote_run_script` 的 `remote_work_dir` 参数被原文插进**远端执行**的脚本，却没有任何白名单（host/tag/local_script_name 都有校验）。实测 `remote_work_dir='x; touch /tmp/PWNED; #'` 让远端 bash 真的执行 touch，使三道白名单形同虚设。加 `_REMOTE_WORK_DIR_RE`（允许目录分隔符与 `~`，拒绝 shell 元字符）
- [51-cli-atfile-structured-error.md](51-cli-atfile-structured-error.md) — CLI 的 `@file` 参数指向不存在的路径时，`read_text` 抛 `FileNotFoundError`（`OSError` 子类）而非 `ValueError`，`main()` 的 `except ValueError` 接不住，堆栈直接冒泡。`_parse_json_or_file` 加 `except OSError` 归一成 `ValueError`，与「非法 UTF-8」「JSON 语法错」同构处理
- [52-resolve-deps-prefixed-include.md](52-resolve-deps-prefixed-include.md) — `resolve_deps` 对带路径前缀的 `` `include "inc/defs.svh"``（headers 按 basename 索引）直接 `hdrs[inc]` 查不到 -> 真实存在的 header 被误报 W101 not-found 并排除在 `all_files` 之外，`copy_sandbox` 拿这份清单就漏拷 header、沙箱 RTL 编译报 Cannot find include file。加 `_resolve_include` 按 basename 两级查找
- [53-validator-bad-offset.md](53-validator-bad-offset.md) — 契约 spec 由用户/AI 手写，`offset` 写成非数字（`"abc"` / `4.5` / `"0xZZ"`）时 `_to_int` 里 `int(str(val), 0)` 直接抛 `ValueError` 冒泡成裸堆栈，而同一字段越界输入走的是 E005 诊断 —— 同一字段非法输入一条给诊断一条给崩溃，不一致且无定位。加 `_to_int_or_none`，解析不出按 E005（register）/ E008（illegal_addr）报可定位诊断并 `continue` 避免级联假 E004
- [54-handshake-while-case-insensitive-ready.md](54-handshake-while-case-insensitive-ready.md) — `lint_tb` while 分支的 READY 映射用 `sig.replace("axi.", "")` 不做大小写归一（wait 分支用 `.split(".")[-1].upper()`）。实测同一份代码 `while (!axi.BVALID)` 报 R1 而 `while (!axi.bvalid)` 报 R3 假错误 —— 纯大小写差异，真实的第三方 TB 大量用小写全中。改用与 wait 分支一致的归一
- [55-handshake-r2-r4-case-insensitive.md](55-handshake-r2-r4-case-insensitive.md) — `lint_tb` 的 R4（等 VALID 后立刻拉低 READY）/ R2（if(VALID) 分支内拉低 READY）正则只认大写 `axi\.([A-Z_]+VALID)`，且 drop 检测 `\b{READY}\b` 大小写敏感。实测同一握手 bug `axi.BVALID` 报 R4/R2 而 `axi.bvalid` **静默漏报** —— 真实第三方 TB 大量用小写，死锁风险被 lint 说「没问题」。与缺陷 104 同根（假阴性方向）。加 `re.IGNORECASE` + `.upper()` 映射
- [56-ready-raised-before-case-insensitive.md](56-ready-raised-before-case-insensitive.md) — `_ready_raised_before` 被 R1/R3/R2 三条规则共用，`ready_sig` 是规范大写但源码可能是小写，`\b{ready_sig}\b` 大小写敏感。实测 `bready = 1; wait(axi.bvalid);` 仍报假 R3（READY 已拉高却判「未拉高」）。缺陷 104/105 改了各自位置漏了这个共用 helper。两处搜索加 `re.IGNORECASE`，并验证拉低/无 READY 仍报 R3（不假通过）
- [57-s1-sv-literal-constant-stub.md](57-s1-sv-literal-constant-stub.md) — `lint_tb` S1（验证 helper 只返回常量 = stub）旧正则 `^return [-]?\d+;` 只认纯整数，漏掉 SV 最地道的常量 stub `return 1'b0 / '0 / 8'hFF / 0.0` —— 语义与 `return 0;` 等价（helper 无任何真实判定，静默通过的根源）。假阴性，与 105 同向。扩成覆盖纯整数/位宽字面量/未位宽 '0/'1/实数，保留无分支守卫，表达式 `return a+1` 与含分支函数不误报

- [58-pcie-tb-parameterization.md](58-pcie-tb-parameterization.md) — `emit_testbench(protocol="pcie")` 模板把参数覆盖与网线位宽全部写死，DUT 稍不同形就产出**编译不过**的 TB 却报 `ok=True` + 9 个 suite。三个同根变体实测（Verilator 5.054 全部非零退出）：① 固定配置 DUT 未声明 `GEN/LANES/DW` → 3 条 `Parameter not found`；② 有 `GEN/LANES` 但无 `DW` → `Parameter not found: 'DW'`；③ cfg 端口 8 位 → TB 网线写死 `[3:0]/[5:0]` 触发 `WIDTHEXPAND`（Verilator 默认警告即错误）。修复：参数覆盖只对 DUT **真实声明**的参数发出，网线位宽取 RTL 真实端口位宽，只有 `GEN`+`LANES` 都声明才算 9 配置矩阵（且仅当 `DW` 真映射 `tdata` 位宽时覆盖它），固定配置退化单 suite 且 run 脚本不再传 `-GGEN/-GLANES`。四种 DUT 形态实测全 `rc=0`

- [59-module-name-unsafe-filename.md](59-module-name-unsafe-filename.md) — 契约 `boundary.module_name` 被原样拼进产物文件名与 cocotb Makefile，validator 只查了「非空」。两类实测后果：① `../../EVILMOD` 让 4 个产物里 **3 个写到 `out_dir` 之外**（`Path/..` 静默越界），仍报 `ok=True`；② `m$(shell touch PWNEDMK)_x` 让生成的 Makefile 出现 `$(shell ...)`，用户一 `make` 就**执行任意命令**（实测文件被真实创建）。新增诊断 **E016** 按 SV 标识符 `[A-Za-z_][A-Za-z0-9_$]*` 收口（v1 与 `apb-regfile-spec/v2` 两入口共用同一 validator，一处覆盖两路），tb_emitter 再在写产物前做一次纵深防御。`$` 在 SV 标识符里合法故不误伤 `a$b`

- [60-ddr-hbm-template-widths.md](60-ddr-hbm-template-widths.md) — DDR3/DDR4/HBM 的 TB 模板把端口位宽、数据常量、`$display` 格式宽度全部写死，而 Verilator **默认警告即错误**，DUT 位宽不符时生成的 TB 编译不过却报 `ok=True`（DUT 一点没验到）。三个协议实测：DDR3 写死 BA=3 位/常量 `8'hBEEF` → 4 条 WIDTHDIGITS + 1 条 WIDTHTRUNC；DDR4 写死 adr=17/dq=64/dm_dbi_n=8 位 → 4 条 WIDTHTRUNC；HBM 写死 data=256/ID=6/addr=28 位 → 64 位与 512 位 DUT 各 2/6 条 WIDTHEXPAND。新增 `_pw()` 从 `port_details` 取 RTL 真实位宽（三级回退），三个模板全部跟随，数据常量按位宽掩码、格式宽度同步。顺带修掉一个按十六进制字符截断数据图案的 off-by-one（dw=256 时低 64 位错成 `0xF123456789ABCDEF`）。6 个参考 DUT 全部 0 宽度告警 rc=0

- [61-axi4-template-id-len-widths.md](61-axi4-template-id-len-widths.md) — AXI4 `ID` 宽度是实现自选（常见 4/8/16 位）、`LEN` 可窄到 4 位，而 TB 模板把 `awid/bid/arid/rid` 写死 `[3:0]`、`awlen/arlen` 写死 `[7:0]`。Verilator 默认警告即错误，8 位 ID DUT → 4 条 WIDTHEXPAND、4 位 len DUT → 2 条 WIDTHTRUNC，构建失败却返回 `ok=True`。修复：ID/len/size/burst/resp 全部按 `_pw()` 取真实端口位宽，**测试向量同步缩放**（ID 掩码、地址/数据掩码、十六进制格式宽度、beats 收紧到 2^len_w），并**保留原有 6 个检查含 SLVERR 语义**（参数化期间一度砍掉用例属覆盖回退，已恢复）

- [62-power-on-reset-names.md](62-power-on-reset-names.md) — 复位名识别只认 `rst/reset` 家族，**完全不含 `por` / `poreset` / `power_on_reset` / `pon`**。而仓库自带的 6 协议集成 DUT `soc_omni_bus_hub.sv` 唯一复位就叫 `por_n`（`if (!por_n)`）—— 后果不是少一条 warning，而是 `emit_testbench` 的**每条协议模板都硬连复位脚**，检测不到就拒绝生成，于是 pcie/ddr4/axi4/apb 四条路径全被挡掉，报错还误导用户「加一个 rst/rst_n/aresetn/hresetn」。修复 `_RST_RE` + `_reset_active_low` 覆盖 POR 家族（含 `n` 前缀与 `_n/n/b` 后缀），并保留原有 `[ahps]?` 分支；锚定+后缀严格可选，`port`/`ponder`/`por_ready`/`por_cnt` 不误伤。16 个极性用例 0 mismatch，7 参考 DUT 回归全绿

- [63-code-review-batch-fixes.md](63-code-review-batch-fixes.md) — v0.5.0 外部代码评审的批量修复（14 项，逐条复现后确认）。**最严重**：`run_mutation` 无 baseline 预检，`test_cmd` 坏掉时每个变异都非零退出 → **假 100% 变异得分**，且 `ERROR` 被 `survived = total - killed` 算成存活。另有 `index_repo` 用展开源码覆写子模块的 `instantiated_modules`/`includes`（实测 datapath 被错标 include 了 datapath.v）+ O(F×M) 次重复 tokenize；`lint_tb` 的 S1 写在 `scan_handshake` 里（规则路由错位）、`s_apb`/`m_apb` 漏检、R2/R4 写死 `axi.` 前缀、S4 被 `"no error(s)"` 字符串绕过；`call_tool` 的 Optional enum 拒绝 None / required 接受 None / number 接受 bool / 原地改写调用方 dict；`sv_parser` 把 int/byte/shortint/longint 当 1 位、`$clog2(1)` 返回 1（应为 0）；`_to_int` 对 17 个字段仍抛裸 ValueError；`eda_campaign` 的 dev_shm 路径不一致 + PT 网表编码 + 转义实例名残留漏检；生成的 cocotb 用 `json.loads(r"""...""")` 会因描述含三引号而 SyntaxError、`WAVE_FILE` 未转义、复位极性靠脆弱 replace（模板一变就静默反相）。新增 4 个回归测试

- [64-suite-identity-and-empty-mutation.md](64-suite-identity-and-empty-mutation.md) — 又两处同根静默假通过：「只看某条证据存在，不看它是否属于该对象/是否覆盖完整边界」。① `verify_suite_identities` 对任意含 `\bPASS\b` 的行判该套件 PASS —— 套件打印 `[CHECK] ... status=PASS` 后在 `$finish` 前崩溃（断言挂/段错误/超时被杀）仍被判 PASS；② `result_normalizer` 的完成度只比**汇总行总数** vs 启动套件数，A 重复两条 `PASS:` + B 崩溃一条没有时仍放行（实测 `overall_status=PASS`）。修复：按套件边界归集各自的结束汇总行，启动过却没有自己汇总行的套件判 FAIL，`VERILATOR_NO_SUMMARY` 点名具体套件。真实 apb(1)/pcie(9) 日志不误伤。另修 `old: ""` 被当成「匹配任意位置」：`replace(b"", new, 1)` 把 new 插到文件开头，变异「成功」却无语义 —— 现显式拒绝且不动文件

- [65-normalizer-malformed-results.md](65-normalizer-malformed-results.md) — `normalize_sim_result` 违背自己的 docstring 承诺（「无法识别的输入报错而非静默 NO_RESULTS」）三处：① `checks` 混入非对象 → 裸 `AttributeError: 'str' object has no attribute 'get'`（无字段名无索引）；② `tests` 混入非对象被 `isinstance(t, dict)` **静默过滤** → 零检查 + `overall_status=NO_RESULTS` + **`ok=True`**，调用方看到「成功、零检查」而真相是文件无法解析（本轮最危险）；③ JUnit 里无名 `<testcase/>` 被判 PASS —— 比真正空的 XML（正确判 NO_RESULTS）还宽松，零证据反而成了通过。另把写死的 `engine="Verilator 5.054"` 改成从日志抓真实版本

- [66-visual-report-data-consistency.md](66-visual-report-data-consistency.md) — `render_visual_report` 的自检只查 HTML 标签配平与渲染行数（W050/W051），**完全不看 report 数据是否自相矛盾**：`summary.passed=2` 而 checks 全 FAIL、`overall_status=PASS` 却没有任何检查通过等四种情形，全部 `consistency_ok=True` + 零诊断被原样印进 HTML —— 读者面对「通过率 100%」和满屏 FAIL 行无从判断。新增 **W052**（summary 计数与实际不符）与 **W053**（overall_status 与行级结论矛盾）。另修六种畸形 report 字段抛裸 `AttributeError: 'str' object has no attribute 'get'`（无字段名无索引），改为渲染前统一结构校验 + 可定位错误（与上轮 normalize_sim_result 同口径）；**另暴露流程盲区**：新增诊断码必须在 `docs/FEATURES.md` 登记，但该检查只在 CI 的 `docs_check.py`（D13）里跑，本地 `--fast` 的 Layer 5 不查 —— 本地全绿、CI 四个 test job 全红。已把 D13 前移到本地门禁（与 CI 同口径：字符串字面量声明 + README/docs 范围覆盖）

- [67-self-audit-covers-new-guardrails.md](67-self-audit-covers-new-guardrails.md) — `audit_harness` 是「护栏的护栏」，但最近几轮修的缺陷（变异 baseline / 套件身份 / 报告自洽 / 畸形 results）**都不在矩阵里** —— 这些护栏将来被回退，自审计本身发现不了。新增 **A15–A18**（矩阵 14 → 18 项，18/18 通过）。更关键的是加完 A18 后做回退验证时发现：探针在被测护栏坏掉时会**抛异常把整个 `audit_harness` 打崩**，调用方拿到 traceback 而不是「A18 失败」—— 而自审计的全部价值就是「护栏被回退时必须报 FAIL」。加 `_audit_call` 包装器把任意异常折算成 `(None, "Type: msg")`，A15/A17/A18 全部改用；两次回退验证现在都干净报 FAIL 并指名异常。顺带补全 FEATURES.md 能力表里一直缺失的 A11–A14

- [68-ddr-required-ports-dq-in.md](68-ddr-required-ports-dq-in.md) — `emit_testbench` 的生成前端口校验表 `REQUIRED_TB_PORTS` 里 ddr3/ddr4 **只列了 `dq_out`、漏了 `dq_in`**，而模板对 DUT 是双向语义（dq_in 由 TB 驱动写数据、dq_out 由 DUT 驱动读数据）。于是一个没有 `dq_in` 端口的 DDR3 DUT 通过了校验，产出的 TB 硬连 `.ddr3_dq_in(...)` → `%Error-PINNOTFOUND: Pin not found: 'ddr3_dq_in'` 而工具报 `ok=True`（与缺陷 14/15 同类）。补表后拒绝并点名端口，参考 DUT 仍全绿。**另加自审计 A19**：从模板源码抽「同名成对」的 `.foo(foo)` 连线与必需表做差集，以后模板加连线忘同步表格会被当场抓到（已验证生效；实现时第一版只匹配 `.name(` 前缀导致七协议全假 gap，改成同名匹配才正确 —— 探针自身也要防误报）

- [69-strobe-width-follows-port.md](69-strobe-width-follows-port.md) — APB `pstrb` / AXI4 `wstrb` 的位宽被写成 `dw // 8` **推导值**，而规范并不要求 strobe 位宽 == DATA/8。实测一个合法 APB 从设备（16 位 `pwdata` + 4 位 `pstrb`，`extract_interfaces` 也如实报告 `pstrb.width=4`）生成的 TB 是 `logic [1:0] pstrb`，连线 `%Warning-WIDTHEXPAND: 'pstrb' expects 4 bits ... generates 2 bits` → Verilator 警告即错误、构建失败，而工具报 `ok=True`。修复：strobe 位宽改走 `_pw()` 取真实端口（`dw//8` 仅兜底），并把 APB/AHB 的 `aw`/`dw` 也统一到 `_pw`（此前只有 AXI4/DDR/HBM 走），七协议位宽来源口径一致：**端口真实位宽 > classifier 推导 > 标准默认**。A19 扩展为同时断言 strobe 必须经 `_pw` 取得

- [70-ahb-trans-size-resp-widths.md](70-ahb-trans-size-resp-widths.md) — AHB 模板把 `htrans`/`hsize`/`hresp` 位宽写死成规范默认值（2/3/1 位），而真实 IP 常扩展它们（如 2 位 HRESP 表达 SPLIT/RETRY）。DUT 用 2 位 HRESP 时 TB 声明的是 1 位标量 → `WIDTHEXPAND` → Verilator 警告即错误、构建失败而工具报 `ok=True`。修复 `_pw` 取真实位宽 + 声明/常量/task 形参**调用点字面量**全部同步（`1'b0` 在 2 位形参上同样 EXPAND）+ `!exp_err` 改 `exp_err == 0`（LOGNOT 只接受 1 位）。记录一个教训：第一版只改声明和形参，TB 侧仍有 7 条告警（调用点没改），第二版又漏了文本重复的 `AHB_003` —— **改声明不改调用点的漏改只有实际编译才能发现**

- [71-ddr-control-widths.md](71-ddr-control-widths.md) — DDR3/DDR4 模板把整组控制信号塞进同一个 `logic` 标量声明（`ddr3_cke = 1, ddr3_cs_n = 1, ...`），但**多 rank 控制器用多位 CKE/CS_n**（每 rank 一位，JEDEC 标准做法）。DUT 用 2 位 `ddr3_cke` 时 TB 侧 2 条 WIDTHEXPAND → Verilator 警告即错误、构建失败而工具报 `ok=True`。修复：DDR3 的 cke/cs_n/ras_n/cas_n/we_n/rd_valid 与 DDR4 的 act_n/cs_n/odt/rd_valid 全部 `_pw()` 取真实位宽并独立声明；驱动改成按位赋值（多位信号无法用 `{ras,cas,we} = cmd` 拼接整体赋值，否则 WIDTHTRUNC）与 `'0`/`'1` 全位赋值。两台变体 TB 侧告警清零，6 参考 DUT 全绿

- [72-data-destruction-and-cocotb-json.md](72-data-destruction-and-cocotb-json.md) — 三处**工具报 `ok=True` 的同时毁掉用户东西**的缺陷，优先级最高。① 生成的 cocotb 用 `json.loads(repr(...))`：repr 是 Python 字面量（单引号）不是合法 JSON，**只要 spec 里有任何寄存器，测试一导入就 JSONDecodeError 必崩**（这是我上一轮修「描述含三引号」时引入的回归 —— 修 A 引入 B；正解是 `repr(json.dumps(...))`，repr 只负责安全嵌入、JSON 合法性由 json.dumps 保证）；② `emit_testbench` 无条件 `rmtree(od/"inc")`：`out_dir` 恰为 RTL 目录时把**用户源码 inc/ 目录永久删除**（实测 `inc/defs.svh` 消失、工具仍报 ok）；③ `emit_protocol_testbench` 不检查产物与输入同名：用户把上次的 `tb_*.sv` 当 RTL 传回时**静默覆盖用户 RTL**。均已修复并加断言

- [73-security-hardening.md](73-security-hardening.md) — review 第二类（安全漏洞）逐条复现确认 4 项。① `generate_remote_run_script` 四个白名单用 `$` 结尾，Python 的 `$` 也匹配末尾换行**之前**，于是 `host='host1\\n'` 能通过校验、生成的 `HOST="host1` + 换行把字符串字面量截断成命令注入（实测纯末尾换行才是真入口，带内容的换行被字符类挡下容易误判为安全）；② `remote_work_dir` 只查字符不查语义，`'/'`→`WORK="//t"`、`'~/work/..'`→`~/work/../t`，而脚本末尾是 `rm -rf $WORK`，会删预期范围外的目录；③ `find_verilator()` 把 `/tmp/verilator/bin/verilator`（`/tmp` 是 1777）排在 `shutil.which` **之前**，共享服务器上可被劫持；④ `extra_meta` 未转义插入 HTML（`<img src=x onerror=...>` 原样落盘）构成存储型 XSS，且 `mutation_score` 非数字时渲染器抛 TypeError 整个失败。全部修复并加断言

- [74-silent-pass-gates.md](74-silent-pass-gates.md) — review 第三类（静默误判）确认 4 组共 9 种绕过。① `parse_uvm_log` 只读 `UVM_ERROR` **完全忽略 `UVM_FATAL`**（`UVM_FATAL : 3` 仍判 passed）；② 未传 `expected_frames` 时 `target_frames=frames_obs`，`delivered=0`+`frames=0` 满足 `0==0` → **什么都没跑的仿真通过**；③ `COCOTB_INCOMPLETE` 门禁用 `is False`，`"false"` / `0` / `tests` 分支（整条丢弃 completed）三种形态全绕过；④ `_from_xml` 不校验根标签、不读 suite 级 failures/errors、无名检查用 `if not name`（纯空白是 truthy）—— 非 JUnit XML 得到 `ok=True+NO_RESULTS`、suite 级 `<error>`/`failures="3"`/`name="   "` 全判 PASS。另记一个方法论教训：修 ④ 时第一版只查 suite 内部，而 fixture 把 `<errors>` 放在 `<testsuites>` 下，测出仍 PASS —— 用例构造位置决定能否发现漏洞

- [75-residual-and-rerun-gates.md](75-residual-and-rerun-gates.md) — 三处「判定信号选错」（用子串存在代替状态一致）。① `check_residual_mutations` 用 `m["new"] in txt` 判残留，**删除型变异（`new=""`）时 `"" in txt` 恒真** → 任何 old 已消失的文件都误报 E030，合法的删除型变异永远无法运行；② 变异主循环 `replace(...,1)` 只改第一处，old 多次出现时「第一处已改、第二处仍是 old」→ `old in txt` 为真 → **漏报真实混合态**（实测返回空残留列表）；③ `verify_suite_identities` 用 `setdefault`，同名 suite **重跑**不重置状态 → 第一次 PASS、第二次被截断时沿用旧 PASS 与 summaries，判 `all_verified=True`。修复：删除型跳过残留检查（与合法变异态不可区分，还原靠 try/finally）、增加「old 与 new 并存」混合态判据、suite 头每次重置并清空该 suite 汇总记录。真实 9-suite pcie 日志不误伤

- [76-sv-parser-tokenizer-header.md](76-sv-parser-tokenizer-header.md) — review 第四类（SV 解析核心）确认 5 项，共同后果是 **builtin 后端（slang 不可用时的唯一后端）系统性给出错误位宽/参数**。① 分词器 `IDENT` 不允许 `$` 开头且 `$` 不在 `SYM` 里 → **`$clog2(DEPTH)` 被丢成 `clog2(DEPTH)`、宽度退化 1**（slang 正确给 4）；② `<<`/`>>` 被拆成单字符，`_parse_params` 用空格重拼成 `< <` → `parameter int W = 1 << 3` 解析失败、params 空、端口退化 1；③ `module automatic foo` 把生命周期修饰符当模块名（模块名变成 `automatic`、端口全空）；④ `module foo import pkg::*; #(...)` 遇 import 即跳出，**参数与端口全丢**；⑤ 多维 packed `[1:0][7:0]` 总位宽应为乘积 16，builtin 给 8、slang 给 2（**两个后端都错**）。全部修复后两后端结果一致

## 文档交付

- [31-docs-html-derivation.md](31-docs-html-derivation.md) — 文档 HTML 版定位为派生产物（markdown 唯一事实源）：写派生器时踩到 4 个真实缺陷——`<strong>` 被转义成可见文本、把 `.md` 无脑改 `.html` 造成 3 个死链、页面出现两个 `<h1>`、**f-string 表达式含反斜杠（仅 py3.12+ 允许，本地 3.13 测不出、CI 3.10/3.11 直接 SyntaxError）**；后者暴露语法门只扫 `fpga_toolbox`+`tests` 的覆盖漏洞，一并修好并加本地回归

## 合并期缺陷修复（multi-bus-pass 合并审查）

- [10-pure-apb-draft.md](10-pure-apb-draft.md) — **已迁移**（转发文件）：正文在 [`130-pure-apb-draft.md`](130-pure-apb-draft.md)，此处保留以兼容旧外链
- [130 · 纯 APB 设备的 draft 契约自相矛盾](130-pure-apb-draft.md) — `extract_interfaces --emit-draft-yaml` 曾对纯 APB 设备写入空 `axi4_lite` 段，导致自家 validator 报 17 条 E001；仅在有 AXI 接口（或两种都没有）时写出（原 `10-pure-apb-draft.md`，编号冲突已迁移，旧路径保留转发文件）
- [11-sandbox-symlink-escape.md](11-sandbox-symlink-escape.md) — `copy_sandbox` 曾跟随项目内符号链接把项目外文件拷进沙箱（隔离泄漏）；补 `resolve(strict=True)` 真实路径校验
- [12-unknown-instantiation-w102.md](12-unknown-instantiation-w102.md) — `index_repo` 曾静默丢弃仓库外模块的例化；改用 slang CST 的 `HierarchyInstantiation` 精确检出并报 `W102`，`resolve_deps` 透传 `closure_is_complete`
- [13-windows-decoding-and-process-lessons.md](13-windows-decoding-and-process-lessons.md) — Windows cp1252 解码崩溃（`subprocess text=True` → `UnicodeDecodeError` → `AttributeError`），以及三个开发过程错误（stash 致代码漏提交、脆断言、测试依赖 CI 缺失环境）
- [14-multi-bus-tb-port-guard.md](14-multi-bus-tb-port-guard.md) — 多总线 TB 生成器未校验必需端口，对 APB3 风格 DUT 产出 `PINNOTFOUND` 坏 TB 却报 `ok=True`；新增 `REQUIRED_TB_PORTS` 生成前校验
- [15-ddr-hbm-pcie-port-guard.md](15-ddr-hbm-pcie-port-guard.md) — DDR3/DDR4/HBM/PCIe 模板用 `.*` 兜底，DUT 端口名不匹配（如三态 `inout ddr3_dq`）时生成 `Can't find definition of variable` 坏 TB 却报 `ok=True`；补齐 4 协议端口校验
- [16-port-direction-guard.md](16-port-direction-guard.md) — 端口方向反向（如 `pready` 写成 input）时 TB 的握手等待永久挂起，工具却报 `ok=True`；新增 `EXPECTED_TB_DIR` 方向校验
- [17-tb-vectors-scale-with-width.md](17-tb-vectors-scale-with-width.md) — APB 测试向量写死 32 位字面量，窄总线上 `WIDTHDIGITS` 截断、断言值失真；按 `dw`/`aw` 缩放值与十六进制位数，并保留部分写语义
- [18-emitter-robustness-matrix.md](18-emitter-robustness-matrix.md) — 用自动畸形矩阵扫出 3 个缺陷：缺 reset 时硬连 `rst_n`（PINNOTFOUND）、额外端口触发 PINMISSING 阻断构建、多模块文件盲取 `mods[0]`
- [19-wildcard-to-explicit-connections.md](19-wildcard-to-explicit-connections.md) — 6 协议模板的 `.*` 通配在 DUT 有额外端口时报硬错误（`Can't find definition of variable`），上轮的 `lint_off PINMISSING` 无效；改为显式连接，并修 `lint_off` 对多行 module 头不生效
- [77 · 方向前缀拆组与 AHB HREADY/HREADYOUT 键冲突](77-iface-prefix-ahb-ready-split.md)
- [78 · resolve_deps 丢失 header 之间的传递 include](78-resolve-deps-transitive-headers.md)
- [79 · 被 include 的 .sv 被当成独立编译单元](79-included-source-not-compilation-unit.md)
- [80 · 剔除被 include 的源文件时保留了独立可编译的目标](80-rtl-files-keep-independent-modules.md)
- [81 · 不带 timescale 的 DUT 会让 TB 构建失败](81-tb-timescale-for-user-rtl.md)
- [82 · typedef 端口位宽未解析时生成非法或致败代码](82-typedef-port-width-placeholders.md)
- [83 · interface 打包的总线端口被误报成 DUT 缺端口](83-unexpanded-sv-interface-ports.md)
- [84 · lint_tb 目录模式扫到 0 个文件却报 clean](84-lint-tb-zero-match-not-clean.md)
- [85 · 归一化报告忽略 %Error 且零核对被当作通过](85-normalizer-verilator-errors-and-empty-verification.md)
- [86 · schema 数值边界缺失，负/零超时被当成仿真超时](86-numeric-bounds-at-entry.md)
- [87 · eda_campaign 的 tag=.. 让清理临时目录变成删除 /dev](87-eda-tag-dot-escape.md)
- [88 · import pkg::* 依赖的 package 文件不在依赖闭包里](88-package-imports-in-closure.md)
- [89 · 协议没识别到 vs 识别到了但没有 TB 模板](89-detected-but-unsupported-protocol.md)
- [90 · 主设备配从设备模板时错误信息不指向角色反了](90-master-role-direction-mismatch.md)
- [91 · regfile spec 类型错误崩栈、数值错误被静默吞掉](91-regfile-spec-type-value-validation.md)
- [92 · cocotb JSON 里无名结果项被当成通过证据](92-json-unnamed-testcase.md)
- [93 · CHECK 明细行被静默丢弃又会篡改套件结论](93-check-lines-and-suite-summary.md)
- [94 · mutation spec 里的非对象元素被静默丢弃](94-mutation-spec-non-object-entries.md)
- [95 · copy_sandbox 参数描述与真实行为/默认值不符](95-schema-descriptions-match-defaults.md)
- [96 · min_score 没有 0-100 边界](96-min-score-bounds.md)
- [97 · parser_backend 描述列举取值却没有 enum](97-parser-backend-enum.md)
- [98 · staged_rtl_files 从未真正传给解析器](98-staged-rtl-files-reach-parser.md)
- [99 · PT 网表清理会把注释里的黑盒实例一并删掉](99-netlist-cleaner-preserves-comments.md)
- [100 · 黑盒输出端口未识别导致悬空 wire](100-netlist-tieoff-blackbox-outputs.md)
- [101 · 第二时钟 clk_extra/clk2/clk_i 识别不到被静默 tie 到 0](101-secondary-clock-names.md)
- [102 · 第二复位 rst_extra/rst2/rst_i 识别不到被静默 tie](102-secondary-reset-names.md)
- [103 · 方向后缀 psel_i/pready_o 让协议识别彻底失败](103-direction-suffixed-ports.md)
- [104 · 多接口 DUT 只测第一个接口其余静默悬空](104-uncovered-interfaces.md)
- [105 · 多模块文件里静默只测第一个匹配模块](105-multiple-candidate-modules.md)
- [106 · 请求错误协议时错误信息不指出 DUT 实际协议](106-wrong-protocol-names-detected.md)
- [107 · 架构重构：标准接口定义 + 绑定层](107-canonical-interface-binding.md)
- [108 · 非标准前缀与双向 dq 的绑定/接线](108-prefix-binding-and-bidirectional-dq.md)
- [109 · 绑定顺序派生、DDR5 声明、新架构文档](109-bind-order-derivation-and-docs.md)
- [110 · draft 只导出 AXI/APB 且非 AXI 契约无法校验](110-draft-exports-all-protocols.md)
- [111 · builtin 解析器 P0（typedef 位宽/局部参数）与 CI 门禁缺口](111-builtin-parser-typedef-and-localparam.md)
- [112 · slang 后端位宽两处退化：模块体参数、unpacked 维度](112-slang-width-parity.md)
- [113 · 空报告宣称 PASS；多接口 TB 未连接端口风险未披露](113-empty-report-and-multibus-ports.md)
- [114 · coverage/mutation summary 的非法字段原样透传](114-summary-payload-type-check.md)
- [115 · 无预期套件时不核对；STARTED 漏成没失败](115-suite-verification-without-expectations.md)
- [116 · log_files 出现重复条目](116-log-files-dedupe.md)
- [117 · mutation 会计缺断言；重复定义 module 静默取第一个](117-dup-module-and-mutation-accounting.md)
- [118 · copy_sandbox 失败时留下半成品沙箱（原子性）](118-copy-sandbox-atomicity.md)
- [119 · 按领域拆分 test_full_coverage.py（5530 行 → 7 个套件）](119-split-coverage-suite-by-domain.md)
- [120 · 新增 axi4_stream 原生自检 TB 模板（7 → 8 协议）](120-axi4-stream-tb-template.md)
- [121 · 验收评审（181–184）：无 EDA 环境下的解析缺陷、测试强依赖与 CI 漏跑](121-acceptance-review.md)
- [122 · 修复内置 SV 解析器把自定义 typedef 端口误判为 1-bit（181）](122-builtin-typedef-port-width.md)
- [123 · 消除 test_full_coverage.py 对 slang/verilator 的硬依赖（182）](123-eda-free-full-coverage-tests.md)
- [124 · CI 接入全覆盖回归套件与六层不变量门禁（183）](124-ci-full-coverage-and-invariants.md)
- [125 · 同步 USER_MANUAL.html 派生校验并补全 ddr5 协议文档（184）](125-docs-sync-user-manual-and-ddr5.md)
- [126 · 零 EDA 环境下达成 100% 函数覆盖率](126-zero-eda-100pct-function-coverage.md)
- [127 · CLI 补全 --version / -V 标准版本查询参数](127-cli-version-flag.md)
- [128 · 修正 FEATURES.html 副标题中过期诊断码计数](128-features-deck-diag-count.md)

> 注：`10-` 历史上曾有两个文件（`10-pure-apb-draft.md` 与
> `10-synopsys-vcs-dc-pt-campaign-integration.md`，来自不同分支各自独立编号）。
> 现已把前者迁移为 `130-pure-apb-draft.md`，并在原路径保留一个**转发文件**
> 以兼容已发布的外部链接；编号自此唯一。后续新增必须取当前最大编号 + 1，
> 不得复用（`scripts/verify_invariants.py` Layer 5 会自动校验）。
- [129 · 零 EDA 环境下六层门禁不可通过 + CI 缺降级节点](129-zero-eda-gate-and-ci-degraded-job.md)
- [131 · CI 显式 slang 矩阵维度 + changelog 索引自动化](131-ci-slang-matrix-changelog-automation.md)
- [132 · 零依赖 MCP stdio server（serve-mcp）](132-mcp-stdio-server.md)
- [133 · 补齐 ddr5/spi/ethernet 原生 TB 模板（8 → 11 协议）](133-ddr5-spi-ethernet-tb-templates.md)
- [134 · Agent 控制面打通 + MCP 生产化 + v0.6.0](134-agent-control-plane-and-v0.6.0.md)
- [135 · 拆分 protocol_tb_emitter + 桥接 DUT 联合 TB](135-emitter-split-and-bridge-tb.md)
- [136 · Agent 友好的波形诊断工具 diagnose_waveform](136-waveform-diagnostic-tool.md)
- [137 · 桥接组合全覆盖（SUPPORTED_BRIDGES 声明 = 实现）](137-bridge-combos-complete.md)
- [138 · 桥接子包再拆分（bridge.py 1,117 → 最大 271 行）](138-bridge-subpackage-split.md)
- [139 · 编排层后处理拆分（orchestrator 729 → 518 行）](139-postprocess-split.md)
- [140 · slang 后端多维 unpacked 端口位宽错误（两后端不一致）](140-slang-multidim-unpacked-width.md)
- [141 · 波形诊断新增 APB 握手死锁检测](141-apb-handshake-deadlock.md)
- [142 · 波形诊断的跨通道误配与 READY 前缀漏配](142-waveform-cross-channel-pairing.md)
- [143 · CI 首次真实运行暴露的问题全集（12 个）](143-ci-first-real-run-issues.md) — 本仓库此前从未 push 过，GitHub Actions 一次都没执行。首次真跑暴露 12 个问题：lint 长期红（89 个 ruff）、`Path` 未导入致 `get_type_hints()` 崩、autofix 删掉刻意的再导出、零 EDA 节点 Layer 4 失败、Windows 的 POSIX 命令/`/tmp`/cp1252/`bash` 依赖、目录 mtime 不可靠致缓存漏文件、`import _utf8` 在 runpy 下 ModuleNotFound、以及最难的 `os.kill(pid,0)` 在 Windows 等于给自身发 Ctrl+C
- [144 · P0 路线图落地：slang CST 接通 / eda_campaign 拆分 / 文档漂移门禁](144-p0-roadmap.md) — P0 三项完成（`slang_mutation_targets` 接通 `suggest_mutations`；2,360 行 `eda_campaign.py` 拆成 `eda/` 六模块 + 112 行门面；文档工具数对账门禁）。**明确声明 P1/P2/P3 未实现**。附拆分踩到的 3 个坑（常量未跟随、跨模块引用、重复定义）
- [145 · 新增第 27 个工具 `lint_constraints`：XDC/SDC 约束防静默通过 lint](145-lint-constraints.md) — P1-3。查「语法合法但语义空转」的约束：拼错端口（E100）、-period 缺失/非正（E101）、引用未创建时钟（E102）、重复 create_clock（E103）、generated clock 缺 -source（E104）、全集合无时钟 fail-closed（E105）+ W110–W115。附自测抓到的 3 个 bug（`-clock` 判定恒假、E102 重复、E105 缺失）
- [146 · P1-1 反例闭环：`run_formal` 证伪时给出「首个违规拍 + 前一拍寄存器快照」](146-formal-counterexample-loop.md) — 新增 `eda/cex.py`；`dump_cex` 默认开启，证伪时挂 `data.counterexample`。附 5 个实测踩坑（`-show-all` 必需、`-dump_json` 在 0.33 有转义 bug、`CHECK=1` 是**成立**不是违规、本拍/`$0$` 镜像之别、名字归约顺序错一步就配不上断言对）
- [147 · CI 真实失败：新增 `cex.py` 在 zero-EDA job 打红 Layer 4（6 个 test job 全红）](147-l4-cex-zeroda-coverage.md) — 根因是测试分层不清：`cex.py` 是纯文本解析、自身不需要 yosys，我却把整个测试挂在 `shutil.which("yosys")` 上，于是 zero-EDA job 一行都没跑到。修法：用真实格式 VCD 文本夹具直接测解析器（附三个坏输入边界）。附教训：`--fast` 绿 ≠ CI 绿，它本就跳过 Layer 4
- [148 · P2-2：新增 `parse_quartus_qor` + `parse_openlane_qor`（第 28、29 个工具）](148-quartus-openlane-qor.md) — 核心不是解析数字，是**识别失败的构建**（Quartus fit 失败/OpenLane DRC·LVS 失败时报告依然完整）。新增 E106/E107/E108。附 2 个设计取舍（单位刻意不同名、Fmax 取最慢角）与一处真实文档漂移修正（`cdc.py` 声称有「多 bit 总线判定、复位同步器识别」，实际没实现）
- [149 · P2-3：`detect_cdc` 识别逐 bit 同步的多 bit 总线（E093）](149-cdc-multibit-bus.md) — 这类漏报最隐蔽：逐 bit 同步的宽总线**结构上与安全的两级同步器完全一样**，所以 E092 的深度检查会判它 `synchronized=True`。静态判定依据在 RTLIL 的 `WIDTH`/位选（向量整体 `WIDTH N`+`D <向量名>` vs 逐 bit 多个 `WIDTH 1`+`D <向量名> [i]`）。含 4 个反证 + 2 次反伪通过验证
- [150 · CI 真实失败（第二次同类）：P2-3 辅助函数在 zero-EDA job 打红 Layer 4](150-again-tests-depended-on-yosys.md) — 与 147 完全重复的错误：`_parse_rtlil_ff_widths` / `_analyze_multibit_bus` 是纯文本解析、不碰 yosys，但测试整体挂在 `shutil.which("yosys")` 上。**关键新认知**：本地 Layer 4 预检显示 PASS 却仍失败，因为本地装了 yosys —— zero-EDA 是 CI 特有约束，必须主动模拟。附可复用的 `shutil.which` 打桩验证手法
- [151 · 把「隐藏 EDA 工具跑测试」做成门禁：`scripts/check_zero_eda.py`](151-zero-eda-preflight-gate.md) — 同一错误已让 CI 红两次（147、150），且**本地发现不了**（开发机装了 yosys）。脚本打桩 `shutil.which` 后在子进程重跑测试、把每行输出归因到具体测试函数。当场抓到 **9 个定义了却从未登记进 main() 的测试**。附 4 个实现坑（settrace 的 call 在进入时触发、SystemExit 跳过输出、`_SHIM` 必须是 raw string、启发式过宽误报）。已接入 `test-no-eda` job
- [152 · P2-3 收尾：`detect_cdc` 识别异步复位跨时钟域（E094 / W116）](152-cdc-reset-synchronizer.md) — 异步复位是**独立于 D 通路的第二条路径**，E092/E093 都看不见。最大的坑：第一版按「复位信号同步链深度」判定，把**标准复位同步器误报成缺陷**（`rst_async_n` 直接进 ARST 恰恰是正确做法）。修正为按「驱动者是谁」分档：别域寄存器=E094 ERROR / 裸输入端口=W116 WARNING / 本域不报。附新门禁首次实战：它发现新诊断码未登记文档导致 test_eda_tools 在 zero-EDA 下整体崩溃。另记录一轮**降噪**：W116 初版会对正常单时钟设计告警、且把门控时钟误判成多域，修正为「仅多域时告警」+「primary clock 归并后再数域」
- [153 · P1-2：协议事务级摘要 + FST 透明回退](153-p1-2-protocol-txn-and-fst.md) — 过去波形诊断只在**出错**时给结论，回答不了「跑通了几笔/哪个通道最慢」。新增 AXI4/AXIS/APB 事务解码（每通道完成数 + 延迟分布）。附 **4 个真 bug**：通道查表没剥前缀致解码恒 unknown、ready 前缀剥离错误致 channels 全空、**子串陷阱**`awready`末尾就是`wready`、APB 完成点只遍历 PENABLE 漏掉 PREADY 拉高。另加 FST 透明回退（自动找转换器，本机两个 Verilator 都没装 fst2vcd）。**P1 全部收口**
- [154 · CI 真实失败（仅 windows-latest）：`.py` 转换器无法直接执行（WinError 193）](154-win-py-converter-exec.md) — `subprocess.run([converter, ...])` 在 POSIX 上靠 shebang + 可执行位可用，**Windows 没有 shebang 机制**，直接 exec `.py` 抛 `%1 is not a valid Win32 application`。修法在产品代码：检测 `.py/.pyw` 扩展名时改用 `sys.executable` 启动（判据是扩展名而非平台）。附教训：测试用 `.py` 桩脚本恰好覆盖了「转换器是脚本」这个真实场景
- [155 · P3-1：真实开源 IP 压测 —— 当场抓到 `rst_ni` 复位命名识别缺失](155-real-ip-stress-p3-1.md) — 自造夹具与工具一起设计，会系统性遗漏真实写法。`scripts/stress_real_ip.py` 压测 PicoRV32（26 模块）+ Ibex（342 模块、693 文件），28 项具体断言。**首跑就抓到**：`rst_ni`（lowRISC 主流命名）认不出复位，端口被 tie 死且无警告。附同时发现的 3 个**我自己的错误**（硬编码错误期望、期望语义反向、`--workdir` 重跑失败）。**补记**：CI 首次跑又红 zero-EDA job —— 未解析例化检测依赖 slang（`repo_indexer` 的「宁缺勿噪」设计），同一 IP 本地 False / CI True，两者都对；改为断言「自洽性」而非绝对值
- [156 · 外部代码审查 12 项缺陷：4 项 P0 全部复现并修复](156-audit-12-defects-fixed.md) — 审计报告 12 项**全部成立**（我逐条本地复现）。4 项 P0 有 3 项落在我最近几轮刚写的代码上：**F-01** E093 的核心假设错了（`WIDTH 8` 的单一触发器综合后就是 8 个独立 FF，最常见的 `s1<=cnt_a; s2<=s1` 写法被判 risk=LOW）；**F-02** Quartus 缺 Fmax 时静默放行（与同文件 OpenLane 侧口径矛盾）+ 标准 `used/total ( % )` 行解析不出；**F-03** constraint_lint 四条规则同时失效（W112 死代码、E102/W114 误报）；**F-04** SSH 选项注入（`host=-Fevil.cfg` 通过白名单）。附最重要教训：**新增检查器必须同时测「命中」与「不命中」**，只测命中会让死代码永远隐藏
- [157 · 代码审查 F-06 / F-11 / F-12：MCP 死锁面、诊断码表缺行、代码卫生](157-audit-f06-f11-f12.md) — **F-11 根因是门禁假阴性**：README 的区间概览 `E000–E015` 被当成逐条登记，`E003`–`E006` 从未入码表却永久豁免（MCP `resources/read` 只解析表格行）。修法把「出现过」与「有表格行」分离。**F-12** 删 5 处死常量 `_NUM`、裸 `assert` 改 `ValueError`（`python -O` 会编译掉）、移除 `parse_formal_result` 误加的 `@_requires_tool`（会让它在 zero-EDA 下被排除出覆盖率分母）。**F-06** 锁改 `with` + HTTP socket 读超时；**反伪验证抓到我自己测试调错方法名**（`srv.call` 而非 `_call_tool`），若只跑「修复后通过」这个假测试会一直躺着。**至此 12 项全部处理完毕**
- [158 · 补上「Layer 4 分母完整性」检查：4 个纯函数被误标 `@_requires_tool`](158-layer4-denominator-integrity.md) — 上轮遗留缺口。新脚本 `check_requires_tool.py` 校验每个标记的函数体是否**真的**调外部工具（subprocess/which/或调用另一个带标记函数）。首跑抓到 4 个滥用：`_parse_rtlil_dff_domains`、`_parse_rtlil_derived_clocks`、`_safe_yosys_top`（纯正则安全校验！）、`_iter_cst_nodes`。标记 9->5。**这次本地模拟 zero-EDA 就抓到了缺测（310/313）**，没等 CI；补纯文本测试后 313/313。附写测试时又一个「我以为的规则」被推翻：`dut$` 在 SV 里是合法标识符
- [159 · 补上「诊断码可达性」门禁：13 个码从未被任何测试触达](159-diag-code-reachability-gate.md) — 新脚本 `check_diag_coverage.py`。**关键实现细节**：必须剥注释与 docstring，否则注释里写的码会被当成「已触达」（初版就这么假通过，反证时才发现）。首跑 13 个未覆盖 -> 收紧判据后 22 个 -> **全部补齐达 90/90 (100%)**。附多处「我以为的路径是错的」（E007 属 validate_contract 不属 emit_testbench、E003/E006 在 `test_plan.register_rules` 不在 `registers`、E009 必须显式传空串否则被 required 校验拦下）。**三个门禁现在覆盖三类「看起来通过」**：测试被跳过 / 函数被移出分母 / 诊断码从未触发
- [160 · P3-2 可逆部分：PyPI 元数据 + 打包配置门禁](160-pypi-metadata-and-packaging-gate.md) — 补元数据时连续踩两个**只有 build job 才会暴露**的错误（`test` 矩阵 6 个节点全绿，因为测试只 import 不构建）：**PEP 621** 的 `authors[]` 不允许 `url` 字段（失败在 `get_requires_for_build_sdist`，连 sdist 都产不出）；**PEP 639** 禁止 `license` 表达式与 `License::` classifier 共存（新版 setuptools 直接拒绝，不是警告）。setuptools 是**串行校验**的，一次只报一个错 —— 必须构建到 `Successfully built` 才算真通过。踩完顺便把「差点加入的虚假声明」记下来：没有 `py.typed` 却想声明 `Typing :: Typed`，会让 mypy/pyright 把缺注解推断成 `Any`、**静默放弃检查**，比不声明更有害。新增 `test_pyproject_metadata_is_pypi_and_setuptools_valid` 把校验搬到所有矩阵节点（py3.10 无 `tomllib` 则 SKIP），5 条断言**逐条注入验证会红**。另补 README 缺失的 `## 安装` 章节，并修正 2 处 MCP 示例缺 `cwd` 的真实缺陷 —— 实测缺 `cwd` 时服务以 `No module named fpga_toolbox` 立即退出，而客户端只显示「工具列表为空」**无任何报错**。**未执行 PyPI 发布**（不可逆，需授权）
- [161 · MCP P2：协作式取消 + progressToken 归属修正](161-mcp-cancel-and-progress-token.md) — `notifications/cancelled` 此前**完全没实现**，落到通用通知分支被静默丢弃，长任务只能等它跑完。顺带发现进度通知一直「在发」但 token 是 server 自造的 `f"{name}-{seq}"` —— 规范要求回显**客户端**的 `params._meta.progressToken`，未知 token 的通知会被客户端**静默丢弃**，于是「日志有、客户端无、双方都不报错」。取消必须协作式（Python 无线程安全终止，而 `finally` 还原 RTL 是必须跑完的关键路径），检查点挂在进度回调上。最易错的一点：`_Cancelled` 必须继承 **BaseException** —— `run_mutation` 的进度回调外面套着 `except Exception: pass`，用 Exception 会被静默吞掉，表现为「点了取消但没用」。附端到端首次跑出的真实缺陷：取消后 `.fpga_toolbox_mutation_journal` **残留**（清理写在循环后的正常路径），RTL 已还原却留下「可能残留」的假证据，下次运行报虚假告警 —— 改用 `try/finally` 包住循环。另修 `["sleep","0.6"]` 在 Windows 静默失效（没有 sleep 命令，变异全判 ERROR），改用 `sys.executable -c`
- [162 · P2-2 深化：Quartus 默认表格排版 + OpenLane 真实字段](162-quartus-table-and-openlane-fields.md) — 方法不是读代码，是拿**真实报告格式**去跑解析器：上一轮 F-02 修的是单行 used/total 变体，但 Quartus `.fit.summary` 的**默认**排版是多列分号表格，一试**一行都解析不出**（resources={}）。同一个正则上连着五个缺陷：**A** 尾部要求紧接行尾（表格行后面还有更多单元格）；**B** 放宽尾部时用了含 `\s` 的字符类，`\s` 含换行让正则**跨行吞掉后续 8 行资源**（9 行只出 1 个键）—— 最隐蔽的一个；**C** 归一表里写 `dsp blocks`/`total pll`，真实报告是 `Total DSP Blocks`/`Total PLLs`，**死映射**；**D** `Total ALMs`（器件总量）被映射成 `alm`，覆盖了 `ALMs needed`（已用量），门禁读到的变成「器件有多大」；**E** 黑名单漏掉报告头部，`Revision Name : 5` 冒充资源使 `parsed=True`，**掩盖「一行都没解析到」** —— 改白名单。OpenLane 侧同类：真实 metrics 8 字段只归一出 1 项（缺 `design__instance__area` 等），另加 `_ol_lookup` 支持 `__corner:` 版本相关后缀（多角取**最差**）。附一个被推翻的假设：我以为「最差角违例必须 ok=False」，实际三个解析器一致地由显式参数控制门禁，解析器只如实报告 —— 改的是测试不是实现
- [163 · 用 20 个 Verilog 变体探测：CDC 两个静默漏检](163-verilog-variants-cdc-blindspots.md) — 换方法：造 20 个风格差异很大的 Verilog 变体（组合/时序/CDC/AXI/APB/interface/参数化/FSM/存储器/三态/宏/层次/结构体/Verilog-2001/generate if/门控时钟/格雷码）逐个跑工具。**大部分「不一致」是我期望写错**（AXI-Lite 我数 21 实际 18、APB 数 9 实际 10、层次化我以为顶层无时钟），只有 2 个站得住。**缺陷1**：Yosys 脚本 `proc; opt` 含 `opt_clean`，会删掉输出未使用的寄存器 —— 若某时钟域只有死寄存器，整个域消失，该域跨域**完全不检测且不报错**（ok=true、multi_clock=false）。改 `opt_expr`；副作用是门控时钟的 `$and` 输出落到自动线名导致同源判定失效，补「间接连接别名转发」后两性质同时成立。**缺陷2**：RTLIL 只给多位端口加 `width N`，旧正则 `wire\s+input\s+\d+` 只匹配单 bit 端口 —— **所有总线输入端口识别不到**（复位检测没暴露，因为复位总是 1 bit）。改 `_RTLIL_INPUT_RE`。另补盲区：多域设计里端口输入直接采样以 INFO 呈现（端口时钟域无法从 RTL 推断，单域里这是常态，一律报错会变噪音源）
- [164 · RTL 变体库固化 + Yosys 错误消息可操作化](164-rtl-variant-library-and-actionable-errors.md) — 把上轮临时造的 20 个 Verilog 变体**固化进仓库**（`tests/fixtures/rtl_variants/`，4KB），加批量 smoke 测试并接进 CI 两个 job。理由：「拿真实输入去跑」已在本仓库生效三次（`rst_ni` 认不出 / Quartus 表格排版 / 死寄存器让时钟域消失），但一直是**临时动作**、靠人想起来。smoke 职责是**广度**（20 变体 × 4 工具 = 80 组合，只验结构健全），语义断言留给 `test_eda_tools.py`。零 EDA 下同样成立（结构化错误即合格），并特意验证了模拟真的生效（历史上踩过「替换没生效但显示 PASS」）。固化时发现**真实缺陷**：`detect_cdc`/`run_formal`/`run_yosys_lint` 三个工具都丢弃 Yosys 的 stderr，把「第 3 行语法错误」压成一句 `front-end error`（`run_formal` 甚至说 "see log" 而调用方拿不到 log）。**这类缺陷任何断言都不会红**——工具确实正确判定了失败，只能靠消息质量断言守。修法：共用 `parsers.yosys_frontend_error_hint`（只取第一行根因、剥绝对路径、仅 syntax error 才附「该写法不被支持」的提示）。6 项注入全部验证会红
- [165 · 约束文件变体矩阵：一个漏报 + 一个误报](165-constraint-variant-matrix.md) — 沿用「真实变体探测」，造 21 个 XDC/SDC 变体。**18/21 探针只有 1 个真缺陷**，其余不一致全是我期望写错。**漏报（E103）**：只查「时钟**名**是否重复」，漏掉更常见的「同一端口被两个不同名时钟约束」（`sys_clk`/`sys_clk2` 都打 `clk`）——Vivado 后一条静默覆盖前一条，设计实际频率与以为的不同而报告仍"干净"，旧实现 `codes=[]`。**误报（E101）**：真实工程周期几乎都是 `$PERIOD`/`[expr 1e9/$FREQ]`，旧实现 `float()` 失败就报「不是正数」，把正确约束判成错误 —— **误报比漏报更伤**，它训练用户忽略 E101。修时又踩「过度放宽」（裸标识符一律当变量，`-period abc` 也蒙混过关），收窄为「本文件确有 `set` 声明才放过」，并把这条**我自己写的 bug** 也做成注入验证。附两个被推翻的假设：`set_clock_groups` 只列部分时钟**不是**缺陷（未进组的时钟走默认同步分析）；「正确写法全报 W114」是**测试设计错了**（把「约束文件是否干净」与「RTL 端口覆盖度」两个正交检查混在一起断言）
- [166 · 模拟器日志变体矩阵：10 个日志的失败被静默丢弃](166-sim-log-variant-matrix.md) — 造 15 个模拟器日志变体（Verilator 5.x/4.x、VCS、Questa、Xcelium、iverilog、cocotb、UVM 1.2、ANSI 色、截断、SVA 失败、混合、矛盾、空）。**缺陷1（系统性漏报）**：12 个含真实失败的日志里只有 2 个能识别，其余全 `NO_RESULTS` —— 一份含 `Error-[NOA]`（VCS 空指针崩溃）的日志被报告成「无结果」，仿真崩了却既不失败也不提示。补 `_scan_native_sim_errors` 覆盖各家稳定格式。**缺陷2**：CI 里模拟器带 ANSI 颜色，`\x1b[31mUVM_ERROR` 让行首锚定失效。**缺陷3（最坏的假阳性）**：第一版把逐条报告和末尾汇总混在一起，于是 `UVM_ERROR : 0` + `TEST PASSED` 的**全通过日志被判 2 个 fatal** —— 漏报会漏问题，误报会让所有报告失去意义。修法：逐条只认 `@ <time>`，汇总仅非零算失败（截断日志只剩 `UVM_ERROR : 3` 时那是唯一证据）。附刻意不做的两件事：不识别用户自定义 `Mismatch` 文本（矛盾日志判 NO_RESULTS 才对）、不解析 `delivered=` 专有字段（那是 `parse_uvm_log` 的职责，探测时我先用错工具）
- [167 · 真实工程编译上下文：filelist / -D 宏 / -I 顺序 / 同名 header](167-project-compile-context.md) — 从「变体探测局部正确性」转向「真实大项目能不能用」。评审提四条卡点，我**逐条实测全部成立**。**最有说服力的一条**：同一份用 `` `ifdef SIMULATION ``/`` `ifdef FPGA `` 切换端口的 RTL，无宏解析出 `asic_bus`、带宏解析出 `sim_debug, fpga_pin` —— **端口列表完全不同**，缺宏等于在解析另一份设计，后续接口分类/契约校验/TB 生成全对着不存在的模块。另三个：`headers` 以 basename 为键导致 `ip_a/defs.svh` 被 `ip_b/defs.svh` 静默覆盖（实测 2 条只剩 1）；同名 include 无法裁决时**猜一个比缺失更危险**（编译能过但宏值不同）→ 显式 W118 并列出候选；`closure_is_complete` 只看实例化不看 header，有歧义时仍报 True（自相矛盾）。新增 `ProjectContext`（filelist 嵌套/glob/+incdir+/+define+/-D/-I，未识别选项**保留**不静默丢弃），接线到 slang_backend/sv_parser/iface_extractor/repo_indexer，并把生效上下文回显在 `data.project_context`（「宏真的传进去了」要可验证，不能靠信仰）。3 项注入全部验证会红
- [168 · 多时钟/多复位：全部报告 + 不再 tie 死 + emit 明确拒绝](168-multi-clock-domain-and-tieoff.md) — `classify_module` 的 `if clk is None` **只认第一个**时钟/复位，其余落进 `out_of_scope` 被 `tie_off=1'b0` —— 三时钟子系统（pclk+aclk+user_clk）接上去**直接死锁**（被 tie 的时钟永不翻转，逻辑停在复位态），而工具报 ok=True。改为收集全部（`clocks`/`resets` 列表 + 保留单值字段向后兼容）。随后撞到一个**回归**：SPI 从 protocols 里整个消失，因为 `s_spi_sclk` 名字以 `clk` 结尾被时钟启发式抢走 —— 协议绑定用「token 后缀+方向+位宽」多重证据，比名字后缀可靠，**更具体的证据优先**。（这里踩了个静默失败：`BoundSignal.port` 该阶段是 SVPortAST 不是 str，第一版排除逻辑永远 False。）另加：多时钟 DUT 上 `emit_testbench` **明确拒绝**并给出选项 —— 单协议模板只驱动一个时钟，此前会生成一个「能编译但永远跑不通」的 TB 还报 ok=True。**最值得记的**：两个既有测试（缺陷 164/165 的回归）断言 `clk_extra`/`rst_extra` 必须落进 oos 并带 warning —— 那是**把缺陷当规格**。落进 oos 就被 tie 死，「有告警」不等于「行为正确」，断言方向已反转
- [169 · 生成的 run.sh 编译依赖闭包（多文件 + 宏 + package 顺序）](169-run-script-dependency-closure.md) — `run_one` 只把**单个** DUT 文件传给仿真器，真实项目里 DUT 例化子模块就必然 `%Error: Cannot find file containing module` —— 而 emit 仍报 ok=True。改为三级来源组装（filelist → staged_rtl_files → `resolve_deps` 自动闭包，默认开）。修的过程中连撞三个缺陷：**①相对路径**（resolve_deps 返回相对 project_root，而 run.sh 用 `HERE` 定位自己，相对路径相对**脚本目录**解析）→ 绝对化；**②package 顺序**（pkg 排在 importer 之后报 `%Error-PKGNODECL`，SystemVerilog 要求 package 在 importer 前）→ extra 排到 rtl_abs 之前；**③拼接少空格**（`{_extra_s}{rtl_abs}` 把两个路径粘成一个）。另修两后端宏语法差异：Verilator 用 `+define+`/`+incdir+`，iverilog 必须转 `-D`/`-I`（传 `+define+` 会被当文件名，宏**静默不生效**）—— 这是「缺宏导致 AST 错位」在**生成物**侧的对应缺陷。**端到端实证**：修复前 `Cannot find file containing module: 'apb_sub'`，修复后同一份 DUT 编译通过并跑到 `[CHECK] id=APB_001...` 输出
- [170 · 厂商原语 / 加密 IP 的端口级黑盒 Stub](170-vendor-primitive-stub.md) — 真实 FPGA 工程大量例化仓库里没有的模块（MMCME2_BASE / xpm_fifo_sync / IBUFDS / 加密 IP），`resolve_deps` 只报 W102 就停住 —— **「知道有问题」不等于「能跑起来」**：沙箱里 `verilator --lint-only` 直接 `Cannot find file containing module`，分段测试从这里断。新增 `vendor_stub.py`：从**例化处**反推端口方向与位宽生成空壳。**三个实现中撞到的缺陷**：①方向推理写反（「接父模块 input 端口」应判原语 **input**，数据流是外部→父input→原语，第一版判成 output 导致 elaboration 冲突）；②`8'h00` 被扫出 `h00` 当成信号名污染用法表；③只靠父端口方向时 **inout 占 92%**（桩几乎没信息量），加「信号用法反推」（被 assign 驱动→input，只被消费→output）后降到 50% —— 期间又发现 `q <= d` 的 **RHS `d` 完全没被记录**、`always_comb begin y = a & b;` 的 `=` 前面是 `begin` 匹配不到。**三条诚实性硬要求**：桩文件带 `AUTO-GENERATED STUB — NOT A REAL IMPLEMENTATION` banner、`stubbed_modules` 明确列出、**默认不生成**（静默生成会让「编译通过」掩盖「功能缺失」）。桩化后 W102 与 `closure_is_complete=False` 仍保留。端到端实证：无桩 4 个错误 → 有桩 exit=0
- [171 · SV interface / struct packed 成员展开](171-sv-interface-struct-expansion.md) — 现代 SV 仓库（Ibex/CVA6/企业级）大量用 interface 与 struct 打包端口，此前只识别「这个端口是 `axi_lite_if.slave` 类型」而**不展开成员**：`port_map={}`，LLM 看不到 `awaddr`/`wdata`/`bresp`，`emit_testbench` 只能拒绝 —— 这类仓库完全用不了。展开后 `port_map` 与**扁平端口同构**（`{canonical: "s.member"}`），下游不用改。**三个实现中撞到的问题**：①位宽依赖 interface 参数（`[AW-1:0]` 直接解析给 1 bit → 32 位地址总线被当 1 bit 是**静默错**），加 `resolve_width` 按参数默认值求值，`[DW/8-1:0]` 也正确算出 4；②builtin 解析器对 `types_pkg::req_t` 给 `<error>`，struct 端口永远展开不了 → 从原始源码模块头部提取「类型 名字」；③**展开后 emit 退化成缺陷 140**（旧判据「有 sv_interface 且 port_map 为空」，展开后跳过专门报错，落到「DUT is missing port(s) psel->apb.psel」的误导）—— **这个回归被既有测试当场抓住**，说明那条测试真的在守。判据改为「端口是 SV interface 类型」即成立，与是否展开无关。既有测试没删断言，改成「要么展开、要么如实标记」（核心要求是调用方永远能区分两者）。3 项注入全部验证会红
- [172 · 切面录制回放（Trace Replay）](172-cuttrace-record-replay.md) — 评审 P2 最后一块，也是分段测试夹具的最后一环：从顶层仿真按实例路径截取子模块边界信号，导出事务级 trace JSON（`ftb.trace.v1`）+ 生成可编译的 SV 回放驱动，段级回归/变异测试可直接复用全系统仿真的激励。**五个只有真去编译才暴露的缺陷**：①VCD 把时钟也当信号捕获导致 `logic pclk` **重复声明**+端口重复连接；②塞了 DUT 不存在的 `._unused` 假端口；③`prdata_cur` 在例化**之后**才声明；④`+ "\n" +` 拼出 `always #5 \n pclk =` 断行；⑤调用方没给 `module_name` 时 DUT 模块名回退成 `"dut"` → `Unknown module type: dut`（加 `infer_ports_and_module` 返回真实模块名）。**方向来源缺失时拒绝而非猜测**（猜错会把激励注入 DUT 输出造成多驱动冲突）。新增码 `W117` —— **被 `check_diag_coverage.py` 抓出来**：我写完只加产生逻辑没写触发测试，门禁立刻报未覆盖（正是 F-03 的 W112 死代码形态），补测试后 92/92。工具数 29→30，**Layer 5 精确抓出 6 处文档漂移**。端到端实证：iverilog 编译通过、vvp 跑到 `TRACE_REPLAY_DONE edges=10`
- [173 · 多时钟域 DUT 的真实 TB 生成](173-multi-clock-domain-testbench.md) — 用户审计第 4 条「单时钟/单复位假设锁死多域模块」的真正解决。**三代实现三种病**：①只驱动第一个时钟、其余 tie 成 `1'b0` → TB 能编译、报 `ok=True`、被 tie 的域永不翻转 → 仿真永久挂起且零提示；②检测到多时钟就拒绝 → 不再骗人但用户拿不到 TB；③本次真实接线。关键设计：**附加时钟必须与主时钟不同频**（三份 `#5` 会让多域在仿真里退化成同步域，掩盖 CDC 缺陷）——半周期按名字确定性推导，`axi_clk_200m` → 2.5ns、`gt/serdes/pcie/ddr` → 2ns、`jtag/cfg/32k` → 32ns，兜底用端口名 CRC32 稳定散列到互质档位；**复位极性必须逐个携带**（`presetn` active-low 与 `user_rst` active-high 同在一个 DUT，统一按 active-low 处理会把后者永久钉在复位 → TB 照常 PASS 但该域从未启动，典型假通过）；任一锚点找不到就**整体回退为 err_result**，绝不落盘半接线 TB。实测三时钟域 APB 寄存器堆：`PASS: apb all 8 checks passed`，VCD 上升沿数 pclk=27 / aclk=22 / user_clk=19 ——三数各不相同，这是「真的在翻转且频率不同」的决定性证据。**踩到并修掉 4 个真实缺陷**：①声明被插到翻转之后 → 编译报 `Can't find definition of variable`；②主复位被释放两次（`_resets` 含主复位未剔除）；③镜像复位插入点 `_m.end()+1` 跳过换行符、挤到行尾；④`multi_clock_notes` 收集了却没放进返回体。**抗假阳性**：注入 tie-off → `aclk 未翻转`；注入极性统一 → `user_rst 是 active-high，初值应为 1`，两处注入都变红、恢复后变绿（每轮清 `__pycache__`）。新增 `tests/test_multi_clock_domains.py`（7 用例含端到端 VCD 证据）
- [174 · VHDL entity 支持](174-vhdl-entity-support.md) — 审计第 3 条「厂商原语/加密 IP/VHDL 无法打桩」。此前 `RTL_EXTS` 不含任何 VHDL 扩展名，造成完整误导链：`total_rtl_files:1`（漏数）、`unresolved_instantiations:{'top':['fifo_ctrl']}`、`W102 has no definition in this repo` + `closure_is_complete=False` —— 而 `fifo_ctrl` 就在 `fifo_ctrl.vhd` 里，用户被引向「去补一个不存在的文件」。新增 `vhdl_parser.py`（刻意保守：只解析 entity/generic/port/architecture，不做完整前端；解析不出返回 width=0 不猜）。**踩到并修掉 3 个真实缺陷**：①**VHDL 标识符不区分大小写**，`generic(WIDTH)` 与 `std_logic_vector(width-1 downto 0)` 是同一个 —— 按大小写敏感存键导致 `din`/`dout` 明明有默认值却都解析成 width=0；②`_ctx_warnings` 收集了却从不放进返回体（与 173 的 `multi_clock_notes` 完全同型）；③**桩的 banner 在撒谎**（从 entity 生成的桩仍印 `not defined in this repository` + `inferred from the instantiation site`，而 entity 就在仓库里、方向来自权威声明）—— 拆 `STUB_BANNER`/`STUB_BANNER_FROM_VHDL` 按 `provenance` 选择。**Verilator 不支持 VHDL 是硬约束**（实测 5.020：`Unsupported: ... 'library'`），而 `iverilog -g2012` 能编译混合语言并仿真出正确值（`dout=0000cafe MIXED_LANG_PASS`），故闭包含 `.vhd` 时生成期自动切后端并写入 `warnings`。新增 `tests/test_vhdl_support.py`（13 用例，含端到端混合语言真跑）；抗假阳性 3 处注入（大小写敏感/不扫 VHDL/banner 共用）全部变红、恢复变绿。另记两个断言写法坑：banner 按 80 列折行需先压平再比；VHDL banner 自带 `NOT inferred...` 否定句，判据必须精确到肯定式 `were inferred from the instantiation site`
- [175 · 真实工程目录布局下的依赖闭包](175-real-project-layout-closure.md) — 审计第 2 条「多文件依赖闭包在生成脚本里是断的」。闭包实现本身早有（169），但只按「文件全平铺在一个目录」验证过；真实工程是 `proj/{rtl,inc,pkg}/` 并列，于是暴露**三个互不相同的真实缺陷**：①orchestrator 把 DUT 的 parent（`rtl/`）当工程根 → 索引看不到兄弟 `inc/` → 报假 `W101 Header not found` + `closure_is_complete=False`（实测同仓库给 `proj/` 是 True、给 `rtl/` 是 False 且 `all_files` 只剩 3 个 .sv）—— 新增 `_guess_project_root()` 逐级向上找工程标志（`.git`/`rtl`+`inc` 并存/`*.f`/`*.qsf`/`Makefile`），上限 6 级防爬到 `/`；②相对路径被**三重拼接**成 `proj/rtl/rtl/apb_wrap.sv`（绝对化基准与传给 resolve_deps 的不一致）；③缺 `+incdir+`/`-I` → 实测 `/proj/rtl/leaf_mem.sv:2: Include file defs.svh not found`（裸 basename 是真实标准写法），而 header 又不能当编译单元传（`.svh` 无 module → `No top level modules`）。修后脚本带 `-I /tmp/deep_dep/inc`，编译通过并跑到 8 条 APB 检查。新增 `tests/test_real_project_layout.py`（8 用例，含抽编译行真跑 iverilog）。**最重要的教训：测函数 ≠ 测接线** —— 第 1 条测试最初只断言 `_guess_project_root(dut)==proj/`，注入「orchestration 改回 `rp.parent`」时它**依然全绿**（那次变红纯属 incdir 断言连带），补上「直接调 emit_testbench 断言 warnings 无 INCOMPLETE」的接线断言后才在正确位置变红
- [176 · 编译上下文自动推导的两个静默盲区](176-compile-context-autodetect.md) — 审计第 1 条「编译上下文（.f/宏/-I 顺序/大规模索引）」。`ProjectContext` 早就能解析对（167），但「解析得对」与「被用上」是两条通路，本次修自动推导那条：**盲区一** `_find_slang_context` 只沿父目录走，而真实工程是 `proj/{rtl,inc}/` **并列** —— `inc/` 不在路径上 → `include "mode.svh" 找不到 → slang **出错仍输出 AST** → 静默解析错分支（实测 `ifdef USE_FAST_PATH：inc_dirs 缺 inc/ 时 CST 给 `slow_unit`，加 `-I inc` 后给 `fast_unit`）；**盲区二** 即使 slang 算对了，旧实现仍把 **ifdef-盲的启发式**写进 `instantiated_modules`（两个分支都收），只在找未知模块时用 CST —— 闭包从 `[top_ifdef, fast_unit, slow_unit]` 修为只含 `fast_unit`。性能侧：221 文件实测 `index_repo` 8.6s，profile 显示 **663 次 slang 子进程**，据此加三层缓存（AST 缓存 key 必须含解析上下文——同文件不同宏是不同设计；CST 缓存区分 `None`/`[]`；目录条目数缓存修掉 130 万次 iterdir），并在 `index_repo` 结束清空。新增 `tests/test_compile_context.py`（5 用例）。**既有测试救了我**：CST 改权威后 `test_regression::test_unknown_instantiations_reported` 立刻红（我把 vendor_ip 混进了 instantiated_modules）——该字段契约是「仓库内已知」，未知走 unresolved；修法是采用 CST 结论时**保留过滤**而非放宽断言
- [177 · 通用（非标准）接口抽象](177-generic-interface-abstraction.md) — 审计第二部分第一条「内部切面多为非标准接口，标准分类器覆盖不到」。`canonical_iface` 的 14 类标准总线覆盖不到自定义 valid/ready 流、SRAM/FIFO 口、start/done 控制口 —— 实测 11 端口的自定义 DUT **全部**落进 `out_of_scope_ports` 并被 tie 成 `1'b0`（`s_valid=1'b0`/`start=1'b0`/`ram_rdata=32'b0`），LLM 无法生成激励。新增 `fpga_toolbox/generic_iface.py`：用**结构证据**（非猜名字）识别 —— 同 token 组内 valid+ready = 握手、使能+地址+数据 = 存储口、start/done = 控制口；token 尾段拼接匹配使 `s_valid`/`in_vld`/`wr_valid` 都命中，`s_*`/`m_*` 各自成组。每项带 `role_map`/`evidence`/`drive_hint`（明确写出错误后果："Do not tie s_valid to 0"）。三处刻意保守：裸数据口不编造握手、一侧握手必须告警（`partial_handshake`）、时钟/复位不是接口成员。**接线到 `extract_interfaces`**（`generic_interfaces`+`unanchored_ports`，标准总线已绑定端口不重复报）。**修掉自己两个 bug**：①`_drive_hint` 引用未定义 `rd`（`.replace` 拼在 f-string 之后）→ 一调用就 NameError；②握手数据载荷没归入（`s_data` 没命中角色词故未进组）→ LLM 知道拉高 valid 却不知道送哪个口，等于没解决问题；修法是未命中角色词的端口也按前缀归组 + `members` 记录同组全部端口（防 `s_meta` 被重复报成 unanchored）。新增 `tests/test_generic_iface.py`（9 用例，含端到端接线断言）

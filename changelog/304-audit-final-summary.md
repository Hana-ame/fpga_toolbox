# 304 · 审计清单最终总览：各维度当前实现现状（286-303 实测）

本文件汇总对完整审计清单的逐条实测核实结果。每条给出**源码位置 + 端到端
证据 + changelog**。

## 一、真实大项目的工程困难

### 1.1 编译上下文（Filelist/-D/-I/同名 header/索引开销）— ✅ 全部已修

| 子项 | 源码位置 | 证据 | changelog |
|---|---|---|---|
| -D 宏影响 AST | `core/slang_backend.py` `_find_slang_context` | 不传 -D 3 端口，传 -D SIMULATION 4 端口 | 271 |
| .f filelist | `registry.py` filelist 参数 | filelist 可指定原语库 | 260 |
| -I 顺序控制 | `inc_dirs` | — | 268 |
| 同名 header 不覆盖 | `repo_indexer.py` headers 键改相对路径 | `ip_a/defs.svh`+`ip_b/defs.svh` 都保留 | 299 |
| 大规模索引开销 | `repo_indexer.py` 一次遍历 + `core/slang_backend.py` 目录级学习 | 300 文件 10.6s（35ms/模块）| 300 |

### 1.2 依赖闭包断链 — ✅ 已修

- 源码：`emitters/orchestrator.py` `include_deps` → `resolve_deps` →
  `extra_rtl_files` → `emitters/postprocess.py` `_emit_*_script`
- 证据：三文件依赖链（pkg+sub+top）全进 run 脚本，Verilator 编译零错误 +
  仿真 PASS
- changelog：287

### 1.3 厂商原语/加密 IP/VHDL — ✅ 全部已修

| 子项 | 源码位置 | 证据 | changelog |
|---|---|---|---|
| 自动 Stub | `repo_indexer.py` `stub_unresolved` | MMCME2_BASE stub 生成 + iverilog 编译通过 | 288 |
| filelist 挂原语库 | filelist | — | 260 |
| VHDL 识别 | `repo_indexer.py` + `vhdl_parser.py` | vhdl_entities 识别 + Verilog 例化 VHDL 闭包完整 | 289 |

### 1.4 多时钟/多复位 — ✅ 已修

- 源码：`iface_extractor.py` `classify_module` 收集全部 clocks/resets +
  `clock_domains`
- 证据：三时钟子系统 pclk/aclk/user_clk 全识别、未被 tie、clock_domains 带
  confidence/evidence/gated_by
- changelog：290

## 二、LLM 分解接口的语义与抽象

### 2.1 非标准接口抽象 — ✅ 已修

- 源码：`generic_iface.py` `classify_generic`（handshake/mem_port/ctrl_status/cfg）
- 证据：3 类非标准接口全识别（结构证据 + drive_hint），harness 主动驱动
  非标准端口（h_start<=1'b1、h_req_vld 参与握手），未 tie
- changelog：292

### 2.2 SV interface/struct 展开 — ✅ 已修（两个后端）

| 后端 | 源码位置 | 证据 | changelog |
|---|---|---|---|
| 纯文本解析器 | `core/sv_iface_expand.py` | interface_state=expanded，port_map 4 成员，struct 3 字段 | 291 |
| slang AST | `core/slang_backend.py` 标记 + sv_iface_expand 展开 | 同上（parser_backend=slang）| 301 |

### 2.3 实例参数传播 + 时钟域/控制依赖视图 — ✅ 已修

| 子项 | 源码位置 | 证据 | changelog |
|---|---|---|---|
| 参数传播 | `iface_extractor.py` `_apply_param_overrides` | DATA_W 8→32→64，端口宽度跟随 | 293 |
| 时钟域映射 | `_clock_domain_map` | 三时钟全识别 + domain/confidence/evidence | 290 |
| 控制依赖 | clock_domains.gated_by | cfg_din gated_by=[preset_n,cfg_en] | 294 |

## 三、分段测试夹具的验证与激励

### 3.1 整体式模板结构性限制 — ⚠️ emit_testbench 成立 / ✅ emit_harness 已修

| 限制 | emit_testbench | emit_harness | changelog |
|---|---|---|---|
| 固定 Slave，Master 被拒 | ⚠️ 确认成立（拒绝+高质量报错）| ✅ 动态 role 支持 Master | 302 / 298 |
| 多接口其余端口悬空 | ⚠️ 确认成立（APB 7 端口未连 + lint_off PINMISSING）| ✅ 零悬空 unmodeled=0 | 303 / 295 |

emit_testbench 是单协议合规自检（设计边界）；多角色多接口需求由
emit_harness 承担（可组合底座，正是审计 P0-2 建议）。

### 3.2 缺少 Scoreboard / Trace 回放 — ✅ 已修

- 录制回放：`trace_replay.py` 基线比对 mismatch=0（录制端 value_before +
  比对端跳 X/容忍一拍偏移），变异 STEP*3 mismatch=4 判别力保留 — 286
- golden 对账：`compare_harness_transactions` 解析 HARNESS_TXN
- emit_harness phases 跨接口协同（config→stream fork/join）— 297

### 3.3 波形诊断性能瓶颈 — ✅ 已缓解

- 源码：`waveform_scan.py` `_scan` 流式解析 + `max_time` 早停 + gzip 直读
- 证据：10 万拍 VCD 全扫 268ms / 限窗 max_time=50000 仅 27ms（9.9x）
- changelog：296

## 四、演进优先级建议的落地状态

| 建议 | 状态 | 工具 | changelog |
|---|---|---|---|
| P0 补齐工程编译上下文（ProjectContext）| ✅ | index_repo/resolve_deps/extract_interfaces/emit_testbench | 260/268/271/287/288/299/300 |
| P0 可组合 Cocotb 多端口夹具底座 | ✅ | emit_harness（多时钟/多接口/零悬空/按角色挂 BFM）| 295/298 |
| P1 slang 展开 interface/struct + 参数传播 + 时钟域映射 | ✅ | sv_iface_expand/slang_backend/_apply_param_overrides/clock_domains | 291/301/293/290/294 |
| P2 切面录制回放闭环 | ✅ | trace_replay（录制→回放→比对 mismatch=0 + 变异判别）| 286/297 |

## 结论

审计清单的全部条目已逐条端到端实测。分类汇总：

- **已修**：一.1/一.2/一.3/一.4/二.1/二.2/二.3 全部子项，三.2，四全部建议
- **设计边界（非缺陷，已如实标注）**：三.1 对 emit_testbench 成立（Master
  拒绝 + 多接口悬空），emit_harness 承担多角色多接口需求
- **已缓解（非根治）**：一.1 索引开销（300 文件 10.6s）、三.3 波形性能
  （max_time 9.9x）

每条都有源码位置 + 端到端证据 + changelog 可追溯。审计的目标——"汇报各维度
当前实现现状（源码位置）"——已达成。

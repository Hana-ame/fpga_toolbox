# 341 · 审计 P0/P1/P2 十缺陷实测复现与修复

## 背景：外部审计报告

外部审计对 v0.19.0 快照报告了 **4 P0 + 4 P1 + 2 P2** 共 10 个「尚未覆盖的真实缺陷」。
本轮对每一条**先实测复现、再修复、再补回归测试**，不轻信审计文本。

## 复现结论：10/10 全部确认为真实缺陷

| 级别 | 缺陷 | 复现结果 |
|---|---|---|
| P0-1 | copy_sandbox 父目录/marker 符号链接逃逸写 | ✅ 两个场景均逃逸成功（`ok=True` 且外部文件被覆盖） |
| P0-2 | MCP 畸形 cancel 杀死服务 | ✅ `handle()` 抛未捕获 `TypeError: unhashable type: 'list'` |
| P0-3 | trace_replay `zero_checked` 循环外读取 | ✅ 无 output 信号抛 `UnboundLocalError` |
| P0-4 | lexer 裸宏替换破坏同名参数/端口 | ✅ `parameters={'32':16}` + MODE 端口丢失 |
| P1-5 | MCP resources/list 混入模板 + 缺 templates/list + 非法 URI 静默接受 | ✅ 三处违规全部确认 |
| P1-6 | 10 个子包直接运行入口失效 | ✅ `ImportError: attempted relative import beyond top-level package` |
| P1-7 | cocotb `TESTS=<suite>` make 变量注入 | ✅ `TESTS='$(shell echo PWNED)'` 真的执行了 `echo` |
| P1-8 | registry 大整数 `float()` OverflowError | ✅ 抛 `OverflowError` 逃出 err_result 信封 |
| P2-9 | tb_emitter 文件名 `$` 换行绕过 + 写盘时机 | ✅ `dut.sv\n` 被放行 + apb_slave_model 校验前落盘 |
| P2-10 | waveform_scan VCD 正则遗漏大写 B/R 与实数 | ✅ `B1010`/`r3.14`/`R1.5e3` 全漏 |

## 修复要点

### P0-1（`sandbox_copier.py`）—— 最严重的安全逃逸
阶段 1 预校验加三层防护：(a) `_dst` 自身是符号链接拒绝；(b) `_dst` 到 `dst_root`
间任一祖先目录是符号链接拒绝；(c) `resolve()` 后断言仍在 `dst_root` 内。写 marker
前同样拒绝 `(dst_root/MARKER_NAME).is_symlink()`。

### P0-2（`mcp_server.py`）—— 三层兜底兑现「一条坏消息不杀 server」
① 新增 `_valid_request_id()`（`str/int` 且非 `bool`），`_begin_call`/`_end_call`/
`_cancel` 入口校验，非法值视为「无法关联的取消」静默忽略；② 整个通知分支包进
try/except（通知无响应通道，异常静默丢弃）；③ `serve()` 主循环 + batch 路径对
`handle()` 再兜一层，逃出的异常转 `-32603`。

### P0-3（`report/trace_replay.py`）
`zero_checked = False` 移到 `for sig` 循环**之前**，循环内只置 `True`。修掉
「无 output 抛 UnboundLocalError」和「多 output 时前一个信号置的 True 被后一个
循环开头重置」两个问题。

### P0-4（`core/lexer.py`）—— 本轮最精妙
裸宏替换**只在 `defined` 字典的值之间**展开（那些值是我们自己解析的宏体，替换不
碰用户源码标识符），正文**只**替换带反引号的 `` `NAME ``。既保住链式宏完整展开
（值内裸引用靠分层不动点：外层重复直到表稳定、内层用**其它**宏的 pattern 展开
每个值，处理前向依赖），又绝不篡改与宏同名的 parameter/端口名。

### P1-5（`mcp_resources.py` + `mcp_server.py`）
① 模板项从 `list_resources()` 拆出到新 `list_resource_templates()`（`resources/list`
每项必有 `uri`）；② server 注册 `resources/templates/list`（键 `resourceTemplates`）；
③ `read_resource()` 改 `urlsplit` 精确比对 `scheme`/`netloc`/`path`，
`fpga-toolbox://tools/search_bogus` 等非法 URI 返回 KeyError（转 -32602）。

### P1-6（10 个域子包文件）
bootstrap 的 `parents[1]`→`parents[2]`（指向 repo root）、
`__package__`→对应完整子包名。**审计漏报的连带缺陷**：`report/result_normalizer.py`
与 `report/visual_renderer.py` 的 `__main__` 块误用 `from .cli`（`cli` 在顶层，
应为 `from ..cli`），一并修复。10/10 入口 `--help` 全通过。

### P1-7（`eda/sim_runner.py`）
`suite` 传给 make 前加白名单 `^[A-Za-z0-9_.,-]+\Z`（任何 `$`/括号/分号/空白拒绝，
返回结构化 E017）；`script_p.name` 非 `Makefile/makefile/GNUmakefile` 时显式传
`-f`（自定义 Makefile 名不再被静默忽略）。

### P1-8（`registry.py`）
整数走**精确比较**（`val < lo` / `val > hi`）不转 float，绕开 `float(10**400)` 的
`OverflowError`；字符串转 float 兜住 `OverflowError`。大整数现在返回结构化
`must be >= 1` 而非逃出信封变 -32603。

### P2-9（`validation/tb_emitter.py`）
① 文件名正则 `$`→`\Z`（`dut.sv\n` 不再被放行破坏 Makefile）；② apb_slave_model
**登记名**仍在冲突检测前（供检测覆盖），但**写盘**移到冲突检测之后（校验失败不留
残留文件）。

### P2-10（`report/waveform_scan.py`）
`_VECTOR_CHANGE` 类型字母 `[brh]`→`[brhBRH]`（IEEE 1364 大写合法），值字符类补
`. + -`（实数 `3.14`/`-0.5`/`1.5e+3` 不再被静默跳过）。

## 回归测试
新增 `tests/test_audit_p0p1p2.py`，10 个缺陷各一条测试集中固化，已登记进 ci.yml
两个测试块（测试发现守卫 33/33）。E017 登记进 `docs/FEATURES.md` + wheel 内
`_data/FEATURES.md` 快照（Layer 5 要求两处同步）。

## 验证
`verify_invariants --fast` 5/5 层、ruff 全过、新增回归 10/10、
`tests/test_fusion_and_cross_repo.py`（覆盖 apb_slave_model 产物）全 PASS、
诊断码 E017 无撞码（E016→E020 空档）。

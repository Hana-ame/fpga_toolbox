# P0 路线图落地：slang CST 接通 / eda_campaign 拆分 / 文档漂移门禁

本条目记录 P0（1–2 周范围）三项的实际落地情况。**范围声明在前**：P1/P2/P3
（反例闭环、XDC/SDC lint、MCP 取消/鉴权/SSE、Quartus/OpenLane QoR、CDC 深化、
真实 IP 压测、uvx 分发）在本次提交中**未实现**，不在本条目范围。

## P0-1 · `slang_mutation_targets` 接通到 `suggest_mutations`

**问题**：`core/slang_backend.slang_mutation_targets` 早已实现（用 slang CST 取
真实表达式 token），但 `suggest_mutations` **从未调用过它** —— 能力处于半成品
状态，装不装 slang 对变异定位没有任何影响。

**修复**：
- `_suggest_from_source` 新增 `slang_candidates` 形参；
- 新增 `_slang_confirms(m_start, m_end)` 交叉校验：正则命中所在**整行**必须
  包含某个 CST 候选 token 才被采纳；
- 无 slang 时 `_slang_set is None` -> 一律放行（纯正则回退，行为同旧版）；
- 有 slang 但候选为空 -> 一律拒绝（CST 一个可变异 token 都没找到，说明命中
  位置必然不在表达式上，典型是 `ifdef 未选中分支）；
- `data.targeting` 暴露 `slang_cst` / `regex`，regex 模式带 `targeting_note`
  —— 避免「装了 slang 却没生效」被静默忽略。

**为什么保守丢弃而不是全收**：宁可漏一个变异，也不要产出一个改错位置的等价
变异体 —— 后者会污染 `mutation_score`。

**实测**：注释里的 `// a == b` 不被变异，真实代码 `if (a == b)` 被选中。

## P0-2 · 拆分 2,360 行的 `eda_campaign.py`

按 `emitters/` 已验证的先例拆成 `fpga_toolbox/eda/` 子包：

| 模块 | 行数 | 职责 |
|---|---|---|
| `eda/parsers.py` | 1029 | 纯文本解析（UVM / DC-PT / Vivado / Yosys / nextpnr）+ 门禁 |
| `eda/cdc.py` | 465 | RTLIL 结构分析（跨时钟域 / 同步链 / 复位同步器） |
| `eda/netlist.py` | 369 | PrimeTime 网表清理 + 成对基线复现性 |
| `eda/formal.py` | 287 | Yosys sat 有界形式验证 + 反例导出 |
| `eda/remote.py` | 155 | 远端 EDA 机 SSH/SCP 脚本生成（csh 安全） |
| `eda/yosys.py` | 119 | Yosys 综合 lint（需二进制） |

`eda_campaign.py` → **112 行门面**，重导出的都是**同一对象**（不是副本）。
新增 `test_eda_subpackage_split_keeps_facade_contract` 用 `is` 断言对象同一性，
并断言 `TOOL_REGISTRY` 里注册的也是拆分后的对象。

### 拆分踩到的 3 个坑（都在运行到才暴露）

1. **模块级常量没跟着走**：按函数边界切分会漏掉散落在函数之间的 `_SV_IDENT_RE`
   / `_DFF_CELL_RE` / `_HOST_RE` / `_REMOTE_WORK_DIR_RE` / `_TAG_RE`。最终改为
   **按行范围切**（常量与其后函数一起搬）才正确。
2. **跨模块引用**：`yosys.py` 需要 `parsers.parse_yosys_lint`，
   `formal.py` 需要 `yosys._safe_yosys_top` —— 拆开后必须显式 import。
   用 AST 系统性检查「引用了但未定义且不在本模块」的符号才找全。
3. **重复定义**：`verify_paired_baseline_reproducibility` 一度同时存在于
   `parsers.py` 与 `netlist.py`，Section 4 覆盖率门禁立刻抓到
   （`uncovered: parsers.py:verify_paired_baseline_reproducibility`）。

## P0-3 · 消除文档工具数漂移，并让它无法再漂移

**问题**：README / FEATURES / USER_MANUAL 长期写「18/19 个原子工具」，
而 `TOOL_REGISTRY` 实际 26 个。

**修复**：Layer 5 新增 item 0，扫三份文档的「N 个原子工具」并与
`len(TOOL_REGISTRY)` 对账。

**它自己抓到了我漏改的两处**：README 第 9 行「19 个」、USER_MANUAL 第 59 行
「18 个」。防伪验证：把 README 改回 18 -> 门禁精确报出
`README.md:5 claims 18 atomic tools, TOOL_REGISTRY has 26`。

另删除 CHANGELOG 中混入的无关条目（广安知识库，与本仓库无关）。

## 一并修复：两条 flaky 并发测试

`test_stale_mutation_lock_*` 与 `test_concurrent_mutation_on_same_workdir_*`
只 `start()` 线程不设同步，而 mutant 命令只跑几毫秒 —— 第一个线程拿锁-跑完-
释放后第二个才开始，请求被内核调度串行化，于是「没有一个被拒绝」造成假失败。

修法：`threading.Barrier` 对齐起跑 + 慢命令拉长锁持有窗口。
（注：Windows 上 Barrier 后来又被证明有问题，见 changelog/143 #11 —— 那次的
根因其实是 `_pid_alive` 的 `os.kill(pid,0)`，与 Barrier 无关。）

## 验证

- 279 tests 全绿
- 六层不变量门禁全绿：286/286 函数（64 模块）、26 工具、71 诊断码
- CI 8 个 job 全绿（含 windows-latest）
  https://github.com/Hana-ame/fpga_toolbox/actions/runs/46799017363

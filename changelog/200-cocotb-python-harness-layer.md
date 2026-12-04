# 200 · `emit_harness --cocotb`：Python 协同激励层（审计四.P0 的最后一环）

## 这条补的是审计原文里被我一直回避的一句话

> 改自动生成一个多时钟、多接口、零悬空的顶层 Wrapper + **Cocotb Harness**…
> 让 LLM 只需写高层 Python 协同激励和 Golden Model 比对逻辑。

`emit_harness` 的纯 SV harness（179/180）解决了"零悬空"和"结构激励"，但它的
激励**写死在 SV 里**。LLM 要加一个功能检查就得改生成的 SV 源码 —— 那是错的
语言层级：协同激励、随机约束、golden model 比对全都更适合 Python。之前一直
没做，是因为 cocotb 不在 CI 里（`.github/workflows/ci.yml` 全文没有 cocotb），
新增一层"无法在 CI 验证的生成物"等于给自己埋雷。

本条目说明为什么这次的实现**能被 CI 验证**，以及实现过程中抓到的两个真实
假通过。

## 设计：三层物 + 生成/运行解耦

| 文件 | 职责 | 依赖 |
|---|---|---|
| `harness_txn.py` | 事务日志 `record`/`transactions`/`summary` | **无** |
| `test_<mod>_cocotb.py` | 时钟/复位/每接口 driver/录制/`# TODO(golden)` | `cocotb` |
| `run_<mod>_cocotb.py` | `cocotb_tools.runner` 启动（1.x/2.x 兼容） | `cocotb` |

**生成器只写文本，不 import cocotb**（实现在独立模块
`fpga_toolbox/emitters/cocotb_harness.py`，349 行）。这条不是洁癖：

* 零 EDA 的 CI 节点（只装 PyYAML）现在也**真的执行**生成流程，并对三份产物
  跑 `ast.parse`；
* 事务日志拆成纯 Python 模块后，CI 可以**真的** import 它、record 两条、
  喂给 `compare_transactions()` 并断言正反面 —— "格式与 Scoreboard 兼容"
  从注释里的承诺变成了可执行的事实。若把 `record()` 写进 cocotb 测试文件，
  这条契约就只能在装了 cocotb 的机器上验证，等于永远不验证。

`cocotb` 默认 `false`：默认口径保持"纯 SV、零 Python 依赖"，只在需要往上
补高层激励时才打开。

## 实测坑 1：驱动 DUT 的输出（方向没有当权威）

第一版用协议角色表当可驱动集合：

```python
ctrl = ('s_tvalid', 's_tready')   # s_tready 是 DUT 的 OUTPUT !
```

`_dut_facing_request_members()` 的语义是"harness 站在 DUT 对端时需要关心的
请求侧角色"，它**故意**包含 `tready`/`pready`（SV harness 同时当 source 和
sink，两侧都要动）。但 Python 层只该驱 DUT 的 **input**。驱一个 DUT output
在 cocotb 里表现为"值完全不生效"（DUT 每拍重新赋值覆盖），看起来像驱动没
作用，根因却是多驱动冲突 —— 比直接报错更难排查。

更严重的是 DUT=Master 的场景（`m_tvalid`/`m_tdata` 是 DUT 输出、
`m_tready` 是 DUT 输入）：按角色表生成会把 `m_tready` 当成 valid 去"等它
变高"，握手条件完全反过来，一次传输都观测不到。症状很像"接口没识别出来"。

修法：**DUT 端口方向是唯一权威**，协议表只用来界定"哪些成员属于该接口"。
DUT 是 Master 时生成 `respond_*`（只驱 input、采样 output），否则生成
`drive_*`。采样信号也必须是 DUT 的 output 或方向未知 —— 采一个自己刚写进去
的 input 会永远对得上，那是假通过。

## 实测坑 2：停滞握手被记录成"成功传输"（假通过）

`ready` 恒为 0 的 DUT，第一版生成物输出：

```
interface axi4_stream:default: 4 transfer(s)
** TESTS=1 PASS=1 FAIL=0 **
```

而 DUT 一个字节都没收到。原因：driver 记录的是"我驱动了什么"，不是"什么
完成了"。

修法：握手有界等待（64 拍）失败时**不记录该拍**，登记到 `STALLED`、立即
`break`，主测试 `assert not STALLED`。

## 实测坑 3：生成的 runner 在测试失败时 exit 0（最危险的一个）

修完坑 2 后，dead-DUT 夹具在 cocotb 里明确打印
`TESTS=1 PASS=0 FAIL=1`，**而进程退出码是 0**。

根因在 `cocotb_tools.runner.Runner.test()`：只有 pytest 下才走
`pytest_current_test` 分支把失败变成非零退出码；脱离 pytest（即
`python run_..._cocotb.py`）它只 `return results_file`。CI 只看退出码 ——
仿真跑了、cocotb 报了、进程成功，完美的假通过。

修法：生成的 runner 自己解析 JUnit XML 定退出码。空报告（0 个 testcase）
与文件缺失也判失败 —— **"无法确认通过"不等于"通过"**。

这条特别值得记：假通过出现在**验证层自身**。如果只验证"生成物能跑起来、
exit 0"，坑 2 与坑 3 会完整穿过 CI。

## 其它实现细节

* **cocotb 版本差异**：`Clock(..., unit=)` vs `units=`、`Timer`、`build(sources=)`
  vs `build(verilog_sources=)` 三处都在 2.0 改名。生成物里用
  `try/except TypeError` 双写，不锁死用户的 cocotb 版本。
* **不用 `cocotb-config --makefiles` + make**：实测 `cocotb-config` 不在非
  交互 shell 的 PATH 上时，`include $(shell cocotb-config --makefiles)/Makefile.sim`
  直接报 "No rule to make target"。Python runner 是同一份安装里的模块，没有
  这个失效模式。
* **模板占位符不能用 `str.format`**：模板正文有 dict 字面量 `{}`，
  `format` 把它们当位置参数占位符（实测 `IndexError: Replacement index 0
  out of range`）。改用不可能出现在生成代码里的 `@@NAME@@` + `replace`。
* **接口清单必须注释掉**：第一版把 `INTERFACES MODELLED BY THIS HARNESS`
  和 `- axi4_stream:s (...)` 当裸文本写进模块顶层 —— 生成物语法非法。
  这类错误只在"生成后解析"时暴露，所以测试里对每份产物都跑 `ast.parse`。

## 端到端实证（本地，cocotb 2.1.0 + Icarus 12.0）

三个 RTL 夹具，全部走 `emit_harness(cocotb=True)` → `python run_..._cocotb.py`：

| 夹具 | 形态 | 结果 |
|---|---|---|
| `combo` | APB 从机 + AXI-Stream sink + 自定义输出，单时钟 | PASS，`apb:default 4`、`axi4_stream:s 4` |
| `axis_master` | DUT 是 AXI-Stream **主机**，双时钟域 `aclk`/`pclk` | PASS，`axi4_stream:m 4`、`handshake:default 4`，生成 `respond_*` |
| `dead_dut` | `ready` 恒 0 | **FAIL（退出码 1）**，`handshake never completed on: axi4_stream:default` |

三个都验证了"所有 driver 并发执行"（`cocotb.start_soon`）—— 顺序 await 会让
消费者在生产者收工后才采样，读到全 `x` 后看起来像 DUT 坏了。

## 新增测试 `tests/test_cocotb_harness.py`（11 条）

1. `test_generation_needs_no_cocotb_and_emits_parseable_python` —— 子进程里用
   `sys.meta_path` 拦截器**彻底屏蔽** cocotb 后仍能生成，且三份产物都能
   `ast.parse`。
2. `test_generated_test_has_driver_per_interface_and_golden_todos` —— 每接口
   一个 driver、每处都有 `# TODO(golden)`、并发、零 `cocotbext-*` 依赖。
3. `test_dut_outputs_are_never_driven_by_the_python_layer` —— 反例一：
   `tready`/`pready` 是 DUT 输出，生成物里不得出现 `_set(dut, "<它们>"`。
4. `test_dut_as_master_responds_instead_of_driving` —— 反例二：DUT=Master 时
   生成 `respond_*`，不驱任何 output，且必须驱 `m_tready`。
5. `test_every_clock_domain_is_started` —— 每域都启动且**周期各不相同**。
6. `test_txn_module_records_dicts_that_the_scoreboard_accepts` —— **真的**
   import 生成物、record、与 `compare_transactions()` 双向比对（含错数据与
   数量不等必须 FAIL）。
7. `test_stalled_handshake_is_a_failure_not_a_recorded_transfer` —— 静态断言
   `STALLED`/`assert not STALLED`/停滞即 `break`；有 cocotb 时**真的跑**
   dead-DUT 且断言 `returncode != 0`。
8. `test_runner_exit_code_reflects_failing_testcase` —— 用**合成** JUnit XML
   驱动生成 runner 的 `check_results()`：全过=0、有失败=1、空报告=2、缺文件=2。
   这样在没装 cocotb 的 CI 上也能测到真实逻辑。
9. `test_cocotb_layer_is_opt_in` —— 默认不产生任何 `.py`。
10. `test_schema_declares_cocotb_and_call_tool_reaches_it` —— MCP `call_tool`
    路径可达，且 `cocotb` 不在 `required`（否则所有既有调用方全断）。
11. `test_report_states_runtime_requirement_and_run_command` —— 回传的 W120
    说明必须区分"生成零依赖"与"运行需要 cocotb"，并给出可直接执行的命令。

## 反假通过纪律

坑 2、坑 3 都是**先让测试红**才修的：

* 坑 2：dead-DUT 跑出 `PASS` → 记为假通过 → 改生成器 → 同一夹具 `FAIL`。
* 坑 3：坑 2 修完后 dead-DUT 在 cocotb 里 `FAIL` 但 `EXIT=0` → 改为解析
  JUnit XML → 同一夹具 `EXIT=1` 且 stderr 有 `handshake never completed`。

两条修复都不是靠读代码发现的，是靠**跑真夹具**发现的。这也解释了为什么本
条目要花篇幅记录三个夹具的形态 —— 静态检查对这两类缺陷完全无效。

## CI 抓到的两个 bug（本地全绿、push 后 6 个 job 全红/1 个红）

### CI-bug 1：生成的 runner 在模块顶层 import cocotb —— 6 个 job 全红

第一版 `run_<mod>_cocotb.py` 顶层写：

```python
try:                                    # cocotb >= 2.0
    from cocotb_tools.runner import get_runner
except ImportError:                     # cocotb 1.x
    from cocotb.runner import get_runner
```

「有 fallback 就安全」是错觉：非 cocotb 机器上**两个分支都失败**，于是
`ModuleNotFoundError: No module named 'cocotb_tools'` 直接抛出。后果不是
「运行失败」（那是预期的），而是**这个文件根本无法 import** —— 于是
`check_results()`（退出码判定）在 CI 上永远测不到，而本仓库 CI 恰恰不装
cocotb。6 个 job 一起红：

```
ModuleNotFoundError: No module named 'cocotb_tools'
ModuleNotFoundError: No module named 'cocotb'
```

修法：cocotb 改在 `_get_runner()` 里延迟 import。这个顺序很关键 —— 退出码
逻辑正是阻止"测试失败看起来像通过"的那一环，它必须在没有仿真栈的机器上
也能被测试。

### CI-bug 2：Windows 路径里的 `\U` 让产物语法非法 —— 只红 windows job

生成的 docstring 里嵌了源文件路径。Windows runner 的临时目录是
`C:\Users\RUNNER~1\AppData\Local\Temp\...`，其中 `\U` 是 Python 的
unicode 转义起始：

```
SyntaxError: (unicode error) 'unicodeescape' codec can't decode bytes
in position 124-125: truncated \UXXXXXXXX escape
```

Linux 路径没有反斜杠，5 个 Linux job 全绿，只有 windows job 红。修法：
嵌入 docstring 的路径统一过 `_doc_safe()`（反斜杠翻倍 + 换行压平）。

**注意这个 bug 的第一次"回归测试"是假的**：我用 `D:\a\fpga_toolbox\...`
当夹具，而 `\a`/`\f`/`\t` 全是**合法**转义，`ast.parse` 照样通过 ——
只有把夹具换成 CI 真实形态（含 `\Users`）才复现。这类"恰好合法"的假夹具
比没有夹具更危险：它让测试看起来在验某件事。

### 顺带发现的第 3 个问题：我的"屏蔽 cocotb"子进程其实没屏蔽

两个测试都用 `sys.meta_path` 钩子屏蔽 cocotb，但实现的是旧式
`find_module`/`load_module`。**Python 3.12 起 `find_module` 已从 import
协议里移除**，旧式 hook 是无声 no-op —— 拦截器看起来装着、实际什么都没拦。

这是注入测试抓出来的：我故意把 `import cocotb` 放回模块顶层，测试**仍然
绿**。换成 `find_spec` 后立即变红。若没有走"注入 → 确认红"这一步，这两条
回归测试会永远绿着，什么也守不住。

（连带修 `_cocotb_available()`：`importlib.util.find_spec` 会把 find_spec
钩子抛的 ImportError 往上抛，只判 `is not None` 不够，要吞异常。）

### 新增回归测试（第 12、13 条）

12. `test_generated_runner_is_importable_without_cocotb` —— 静态检查模块顶层
    无 cocotb import（按**缩进**判，因为 `_get_runner` 函数体里就该有）；
    动态在屏蔽 cocotb 的子进程里 `exec_module` 产物并跑 `check_results`。
13. `test_generated_artifacts_parse_on_windows_paths` —— 用 CI 真实路径形态
    （`C:\Users\...`）渲染测试与 runner，两者都必须 `ast.parse` 通过；并断言
    `_doc_safe()` 的反斜杠翻倍/换行压平行为。

两条都做了注入验证：把 bug 放回去 → 确认变红 → 复原 → 确认变绿。

## 死代码删除：`_response_members`

写完方向权威版 `_driven_members()` / `_observed_members()` 之后，早先的
`_response_members()` 就没有调用方了（它按"请求侧角色表之外 + 方向不是 input"
选成员，被更直接的 `_observed_members()` 取代）。

Layer 4 的函数级覆盖是"函数体命中任意一行即算覆盖"，这类**从未被调用**的函数
仍会被算作 100% —— 只有行级报告把 `cocotb_harness.py:_response_members` 的
`(0/10)` 显示出来。按本仓库既有口径（`_NUM`/`_signal_width`/`interface_port_maps`/
`HarnessPlan.as_dict` 的先例）：**死代码删除，不补测试**。测试一个没人调用的
函数等于给它发免死金牌。

删后模块从 21 个顶层函数降到 20 个，全仓 475→474（Layer 4 仍 100%）。

## 文档同步

* `docs/USER_MANUAL.md`：`emit_harness` 行加 `--cocotb` 参数与 [4.4 cocotb 层]
  说明段（生成/运行依赖分离、方向权威、停滞判 FAIL、runner 自定退出码）。
* `docs/FEATURES.md`：新增「`emit_harness --cocotb` — Python 协同激励层」小节
  （三件套表格 + 6 条设计取舍，每条对应一个实测坑），并同步
  `fpga_toolbox/_data/FEATURES.md` 快照（Layer 5 门禁要求两者逐字节相同）。
* `docs/*.html` 已用 `python3 docs/build_docs_html.py` 重新生成。

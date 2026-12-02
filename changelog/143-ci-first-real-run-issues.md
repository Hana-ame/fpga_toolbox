# CI 首次真实运行暴露的问题全集（12 个）

本仓库此前**从未 push 过**，所以 GitHub Actions 一次都没执行。首次真实跑 CI 后
连续暴露 12 个问题，逐条记录现象/根因/修法，避免重复踩坑。

> 背景教训：我最初把「本地手跑 `ci.yml` 里的命令」当成 CI，并在 `/tmp` 工作 →
> `/tmp` 被清理后全部成果丢失且无人察觉。真正的 CI 只有 push 后由 GitHub
> runner 执行才算。

## 1 · lint job 一直是红的（89 个 ruff 错误）

**现象**：`ruff check fpga_toolbox tests` 退出码 1。用 `git stash` 验证过：
在本轮改动**之前**就是 89 个错误，即 lint job 从未绿过。

**根因**：`select = ["E4","E7","E9","F","I"]` 覆盖未用 import（F401）、import
顺序（I001）、未定义名（F821）等，而仓库长期没有本地 pre-commit 把关。

## 2 · `Path` 未导入导致 `typing.get_type_hints()` 崩（真实 bug）

**现象**：`fpga_toolbox/core/builtin_parser.py:408,434`

    def _read_rtl(rtl_path: Path, ...)      # Path 从未 import

`F821 Undefined name 'Path'`。因为有 `from __future__ import annotations`，
注解延迟求值，平时不报错；但任何调 `typing.get_type_hints()` 的代码
（pydantic / FastAPI / MCP 结构化序列化）会当场 `NameError`。

**实测**：

    >>> typing.get_type_hints(builtin_parser._read_rtl)
    NameError: name 'Path' is not defined

**修复**：补 `from pathlib import Path`。这是 CI 实跑才暴露的 —— 本地只跑测试
永远看不到，因为没人在测试里调 `get_type_hints`。

## 3 · `ruff --fix` 删掉刻意的再导出

**现象**：autofix 后 2 条测试挂掉：

    waveform_diag.py:  _ready_of            ← tests/test_waveform_diag.py 从这取
    core/sv_parser.py: _find_slang_context  ← tests/test_repo_and_sandbox*.py 从这取

**根因**：它们在本模块没有直接调用，但**下游按这个路径 import**。ruff 的 F401
判定为未用导入。

**修复**：恢复并加 `# noqa: F401` + 注释说明「这是再导出，不是冗余」。
**教训**：autofix 后必须跑测试，不能看 ruff 绿了就信。

## 4 · 零 EDA 节点 Layer 4 失败（13 个函数未覆盖）

**现象**：`test-no-eda` job 跑 `--full` 门禁报：

    Coverage 297/310; uncovered: formal.py:parse_formal_result,
    formal.py:_parse_cex_vcd, formal.py:_report, eda_campaign.py:_find,
    eda_campaign.py:_union, eda_campaign.py:_looks_like_clock ...

**根因**：这些函数只在 yosys 可用时执行，但没打 `@_requires_tool("yosys")`，
门禁无法把它们从分母剔除。另有三处**重复的**嵌套 `def _report` 进度包装器。

**修复**：
- 依赖 yosys 的解析函数加 `@_requires_tool("yosys")`（既有机制）；
- 三处重复的 `_report` 抽成模块级 `core/progress.py:report()`，一次覆盖即可。

## 5 · Windows：`test_cmd` 用了 POSIX 命令（`sh` / `true` / `false`）

**现象**：

    test_cmd: ["sh", "run.sh"]       Windows 无 sh
    test_cmd: ["true"]               Windows 无 true
    test_cmd: ["false"]              Windows 无 false

**修复**：平台化常量

    OK_CMD   = ["cmd","/c","exit","0"]  if win32 else [sys.executable,"-c","pass"]
    FAIL_CMD = ["cmd","/c","exit","1"]  if win32 else [sys.executable,"-c","raise SystemExit(1)"]
    慢命令   = [sys.executable, str(td/"run_slow.py")]

## 6 · Windows：`bash` 依赖的 verilator 用例假红

**现象**：`test_bridge_coverage.py` / `test_protocol_emitter_coverage.py` 用
`subprocess.run(["bash", run_script])` 执行生成的 `run_*.sh`，守卫只查了
verilator。Windows runner 可能**有 verilator 但没有 bash**，于是不是跳过而是失败。

**修复**：守卫补 `and shutil.which("bash")`。

## 7 · Windows：`/tmp` + `/etc` 硬编码路径

**现象**：

    FileNotFoundError: [WinError 3] The system cannot find the path specified: '/tmp\\tmp5px378we'

**根因**：`test_eda_env_rejects_tmp_symlink_outside_tmp` 验证 POSIX 的
`/tmp` + `/etc/hostname` 语义，Windows 上两者都不存在。

**修复**：平台跳过（这是**平台不适用**，不是实现 bug）。

## 8 · 目录 mtime 不可靠导致缓存静默漏文件（真实缺陷）

**现象**：Windows 上新加 `*_pkg.sv` 后 `_cached_glob` 仍返回旧列表：

    新增 package 后缓存未失效，slang 上下文会漏掉新文件: ['old_pkg.sv']

**根因**：缓存键只用目录 `st_mtime_ns`。**Windows 上目录 mtime 的更新粒度/时机
与 POSIX 不同**（同一秒内新增文件后 mtime 可能不变）。原测试靠显式
`os.utime(d, None)` 把 mtime 推前去「凑」出失效 —— 那其实在掩盖缺陷：真实场景
（进程内新增 package 后重新解析）没人会 utime。

**修复**：缓存键改成 **(mtime_ns, 目录条目数)** —— 增删文件必然改变条目数。
测试也去掉 `os.utime`，证明失效是实现保证的。

## 9 · Windows：cp1252 stdout 让中文 print 崩溃

**现象**：失败点是一句**纯 print**：

    test_mcp_server.py:524
    print("coverage: MCP JSON-RPC 边界（空batch / 非法params / 传输键注入）")
    -> cp1252.py:19 encode UnicodeEncodeError

**根因**：Windows runner 默认控制台编码 cp1252，而本项目所有诊断都是中文。

**修复两层**：
- `ci.yml` 给三个 job 加 **job 级** env `PYTHONIOENCODING=utf-8` + `PYTHONUTF8=1`
  （逐 step 加极易漏，该 job 有 20+ step）；
- 新增 `tests/_utf8.py`，导入即把进程 stdout/stderr reconfigure 成 UTF-8，
  使 `python tests/x.py` / pytest / runpy 三条路径都不依赖外部环境变量。

## 10 · `import _utf8` 在 runpy 入口下 ModuleNotFoundError（我造成的破坏）

**现象**：`verify_invariants.py` 用 **`runpy.run_path()`** 载入测试文件，那时
`tests/` 不在 `sys.path`，直接 import 抛：

    ModuleNotFoundError: No module named '_utf8'
    at verify_invariants.py:220 _check_layer4_function_coverage

后果是 **ALL 6 层门禁全红**，且 Linux 上所有 matrix 节点一起红（我上一轮只看
pytest 通过就 push，没验证门禁的 runpy 路径）。

**修复**：import 包一层 fallback，失败时把 `tests/` 插入 `sys.path` 再导入。

## 11 · `_pid_alive` 在 Windows 上用 `os.kill(pid, 0)` → 给自身发 Ctrl+C（真实 bug）

**现象**（最难定位的一个）：windows-latest 上 `run_mutation` 稳定崩，但失败点
**随机漂移**：

    subprocess.py:1633  self.stdout_thread.start()
    threading.py:982    self._started.wait()
    KeyboardInterrupt
    ─────────────────────────────
    tempfile.py:170  dirlist.extend([_os.path.expanduser(r'~\AppData\Local\Temp'), ...])
    ntpath.py:356    expanduser
    KeyboardInterrupt

排查过程中我误判了多轮（先怪 `test_cmd`、再怪超时、再怪线程残留），并加了两个
平台跳过（`_SUBPROCESS_RELIABLE` / `_CONCURRENCY_RELIABLE`）——**那些跳过全是
基于错误结论**。

**真正的根因**：`mutation_runner._pid_alive` 用 `os.kill(pid, 0)` 探测进程存活。
CPython 在 Windows 上把 `CTRL_C_EVENT == 0`，而 `os.kill` 的实现是：

    case CTRL_C_EVENT:
        GenerateConsoleCtrlEvent(CTRL_C_EVENT, pid);

即 Windows 上 `os.kill(pid, 0)` **不是**「探测是否存在」，而是**给进程组 `pid`
发 Ctrl+C**。锁文件里写的往往就是自己的 pid，于是这句「探测」把 SIGINT 打到
自己身上 —— 表现为莫名的 `KeyboardInterrupt`，栈停在完全无关的地方。

**修复**：Windows 分支改用 ctypes：

    OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) + GetExitCodeProcess
    STILL_ACTIVE(259) => 存活
    ERROR_INVALID_PARAMETER(87) => 不存在
    ERROR_ACCESS_DENIED(5)      => 存在但无权访问（按存活处理）

POSIX 仍用 `os.kill(pid, 0)`（语义正确：ESRCH = 不存在）。

修复后两个错误加的平台跳过已全部移除。

**教训**：在无法复现的平台上，把失败归因为「环境问题」极易变成掩盖自己的 bug。
本轮 11 就是被我误判了 5 轮的真 bug。

## 12 · `scripts/` 未纳入本地 ruff 扫描范围

**现象**：本地 `ruff check fpga_toolbox tests` 通过，但门禁 Layer 3 报
`scripts/verify_invariants.py:303 F821 Undefined name 'Dict'`。

**根因**：我本地只扫 `fpga_toolbox tests`，而门禁扫的是整个仓库。新增的
`_check_changelog_numbering` 用了 `Dict` 但该文件只 import 了
`Callable, List, Tuple`。

**修复**：补 `Dict`；本地验证时一律用 `ruff check fpga_toolbox tests scripts`。

## 附 · 效率教训

本轮我反复在本地跑 `verify_invariants.py --full`（约 15 分钟/轮）来验证，
而 **CI 才是权威判定**且并行跑完只要约 7 分钟。正确做法是：

1. 本地只跑**受影响的**测试文件（秒级）；
2. push，让 CI 给判定；
3. 从 CI 日志取真实失败点。

而不是把本地慢速门禁当成 CI 的替代品。

## 验证

修复后 CI 结果（8 job）：

| Job | 结果 |
|---|---|
| lint | ✅ |
| build distributions | ✅ |
| test (ubuntu-24.04, py3.10) | ✅ |
| test (ubuntu-latest, py3.11) | ✅ |
| test (ubuntu-latest, py3.11, no slang) | ✅ |
| test (ubuntu-latest, py3.11, zero EDA tools) | ✅ |
| test (ubuntu-latest, py3.13) | ✅ |
| test (windows-latest, py3.13) | 修复 #11 后待验证 |

---

## 补充 · 修复 #11 后新暴露的 2 个问题

### 13 · Linux 节点全红：`_pid_alive_windows` 未被覆盖

**现象**：修完 #11（Windows 通过，首次！）后，**5 个 Linux 节点同时红**：

    [FAIL] Layer 4: Coverage 277/278;
    uncovered: mutation_runner.py:_pid_alive_windows

**根因**：该函数是 Windows 专用分支（依赖 `ctypes.WinDLL`），Linux 上没有任何
执行路径。门禁的工具门控机制基于 `shutil.which(tool)`，无法表达「平台门控」。

**修复**：测试里断言「在 POSIX 上它必须因缺 WinDLL 而不可用」：
```python
if sys.platform == "win32":
    assert _pid_alive_windows(os.getpid()) is True
    assert _pid_alive_windows(999999) is False
else:
    try:
        _pid_alive_windows(os.getpid())
    except (AttributeError, OSError):
        pass          # 预期：POSIX 上 ctypes 无 WinDLL
    else:
        raise AssertionError("must be Windows-only")
```
既覆盖函数体，又锁住它的平台专属属性（防止有人改成在 POSIX 静默生效）。

### 14 · 测试定义了但从不执行（main() 注册被误删）

**现象**：上面那个修复没生效，`_pid_alive_windows` 仍未被覆盖。

**根因**：`test_lock_pid_probe_helpers_are_covered_without_subprocess` 在
**test_security_coverage.py 里定义了，但 main() 里的注册行在撤回平台跳过时被我
一起删掉了** —— 文件里有函数、却从不执行，所以连它本该覆盖的
`_pid_alive` / `_read_lock_pid` 也丢了。

**检测方法**（可复用）：
```python
names = re.findall(r'^def (test_\w+)', src, re.M)
inmain = re.findall(r'^    (test_\w+)\(\)', src, re.M)
missing = [n for n in names if n not in inmain]
```

**修复**：补回 main() 注册。

> 这类「测试静默消失」很危险：pytest 收集到它、单跑也能过，但 CI 用的是
> `python tests/x.py`（走 main()），于是它**根本不执行**，覆盖率静默下降。
> 值得考虑加一个「所有 test_* 都必须在 main() 注册」的门禁。

---

## 最终 CI 结果（8 job 全绿）

| Job | 结果 |
|---|---|
| lint | ✅ |
| build distributions | ✅ |
| test (ubuntu-24.04, py3.10) | ✅ |
| test (ubuntu-latest, py3.11) | ✅ |
| test (ubuntu-latest, py3.11, no slang) | ✅ |
| test (ubuntu-latest, py3.11, zero EDA tools) | ✅ |
| test (ubuntu-latest, py3.13) | ✅ |
| test (windows-latest, py3.13) | ✅ |

Run: https://github.com/Hana-ame/fpga_toolbox/actions/runs/46799017363

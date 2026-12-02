# CI 真实失败（仅 windows-latest）：`.py` 转换器无法直接执行（WinError 193）

## 现象

`3d07272`（P1-2 协议事务摘要 + FST 回退）push 后：

```
success  build distributions
success  lint
success  test (ubuntu-latest, py3.11)
success  test (ubuntu-24.04, py3.10)
success  test (ubuntu-latest, py3.11, zero EDA tools)
success  test (ubuntu-latest, py3.13)
success  test (ubuntu-latest, py3.11, no slang)
failure  test (windows-latest, py3.13)        <- 只有这一个
```

日志：

```
File "tests/test_waveform_diag.py", line 468, in test_fst_transparent_conversion_via_env_converter
    assert r["ok"] is True, r
AssertionError: {'ok': False, ... 'error': "Failed to run waveform converter
'C:\\Users\\RUNNER~1\\AppData\\Local\\Temp\\...\\fake_fst2vcd.py':
[WinError 193] %1 is not a valid Win32 application"}
```

## 根因

`_convert_to_vcd` 直接用转换器路径当可执行文件启动：

```python
subprocess.run([converter, "-o", str(out), str(path)], ...)
```

这在 Linux/macOS 上可行（依赖 shebang `#!/usr/bin/env python3` + 可执行位），
但 **Windows 没有 shebang 机制**：`.py` 文件不是可执行格式，直接 exec 会抛
`WinError 193 (%1 is not a valid Win32 application)`。

## 这不是"只在测试里出现"的问题

本地（Linux）跑是绿的 —— 因为 `.py` 带 shebang 和可执行位就能跑，所以这个 bug
**本地发现不了**，只有 windows-latest 能暴露。

但它也不是测试桩的特例。真实场景同样会踩：

* 用户把 `FPGA_TOOLBOX_FST2VCD` 指向一个自定义包装脚本（`my_convert.py`）
* 某些发行版的 `fst2vcd` 本身是 Python/Perl 脚本而非 ELF 二进制

所以修法要落在**产品代码**，不是改测试。

## 修法

```python
cmd = [converter, "-o", str(out), str(path)]
if converter.lower().endswith((".py", ".pyw")):
    # Windows 没有 shebang 机制，必须显式用解释器启动
    cmd = [sys.executable] + cmd
```

判据是**扩展名**而不是平台：任何平台上「用 Python 脚本作为转换器」都需要这样
调用，否则就依赖「可执行位 + shebang」两个额外前提。这样修同时覆盖了
Windows 和「强制无执行位的 Linux 环境」。

## 验证

- 修复后本地两个 FST 测试仍通过
- 本地无法验证 Windows 行为（正是本 bug 的性质），只能靠 CI 判定
- 这是本轮唯一需要 CI 才能发现的失败；其余 7 个 job 全绿说明改动本身正确

## 教训

1. **跨平台 subprocess 调用要检查目标是不是脚本**。`subprocess.run([script, ...])`
   在 POSIX 上"能用"是假象 —— 它依赖文件系统元数据（可执行位）和内核的
   shebang 解析，Windows 两者都没有。
2. **测试用 `.py` 桩脚本做外部工具是好事**：它恰好覆盖了"转换器是脚本"这个真实
   场景，从而在 Windows CI 上抓到了产品代码的缺陷。如果测试用 ELF 二进制桩，
   这个 bug 会留在代码里直到真实用户踩到。
3. 这类问题**本地无法自查**（与 changelog/150 的 zero-EDA 相反：那次是本地
   环境太全，这次是本地平台不同）。只能靠 CI 矩阵里有 windows-latest。

"""测试进程的 UTF-8 stdout/stderr 保护（跨平台，零依赖）。

**为什么需要**：Windows runner 的默认控制台编码是 cp1252，而本项目的所有诊断
与 `print` 都是中文。真实 CI 抓到：`test_mcp_server.py` 里一句纯
`print("coverage: MCP JSON-RPC 边界（空batch / 非法params / 传输键注入）")`
就在 `cp1252.py` 的 encode 处抛 `UnicodeEncodeError`，把整个 job 打红 ——
失败点跟被测逻辑毫无关系。

**为什么是独立模块而不是改 14 个测试文件**：测试既能被 `python tests/x.py`
直接跑、也能被 pytest / `verify_invariants` 的 runpy 载入，既要覆盖又要保持
每个文件的 import 顺序不动。收敛到一个模块后只需 `import _utf8` 一行。

用法（测试文件顶部）::

    import _utf8  # noqa: F401  —— 导入即生效，修正本进程 stdout/stderr
"""

from __future__ import annotations

import sys


def install() -> None:
    """把本进程的 stdout/stderr 改成 UTF-8 + replace。可重复调用。"""
    for stream in (sys.stdout, sys.stderr):
        # StringIO（部分测试会替换 sys.stdout）没有 reconfigure
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:      # noqa: BLE001 - 平台差异，失败不影响测试
                pass


install()

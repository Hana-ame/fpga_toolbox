#!/usr/bin/env python3
"""门禁：`tests/fixtures/` 下的夹具文件必须全部被 **git 跟踪**。

## 为什么需要这条

本地测试读的是**磁盘**，CI 读的是 **git 跟踪的文件**。两者不一致时，
测试会在本地全绿、在 CI 上全红（或更糟：静默少测）。

真实事故（changelog/166）：
``tests/fixtures/sim_logs/*.log`` 被 ``.gitignore`` 的 ``*.log`` 规则
整体忽略，15 个夹具一个都没提交。本地 5 个测试全过，CI **6 个 job 全红**：

    AssertionError: 变体与期望表不一致:
      只在磁盘 []; 只在期望 ['l01_verilator_plain.log', ...]

修复不只是加 ``!tests/fixtures/sim_logs/*.log`` 例外——还要有门禁，否则
下次新增夹具目录踩同一个坑。

## 判据

对 ``tests/fixtures/`` 下的每个文件：
  * 若在磁盘上但 **不在** ``git ls-files`` 里 -> 报错（CI 上会缺失）
  * 若被 ``git check-ignore`` 命中 -> 报错（说明将被忽略）

无 git 环境（如构建产物里跑）时**跳过**，不是失败——这是可选的开发期门禁。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(ROOT),
                          capture_output=True, text=True, check=False)


def main() -> int:
    fixtures = ROOT / "tests" / "fixtures"
    if not fixtures.is_dir():
        print("SKIP: no tests/fixtures/ directory")
        return 0

    probe = _git("rev-parse", "--is-inside-work-tree")
    if probe.returncode != 0:
        print("SKIP: not inside a git work tree (fixture tracking not checkable)")
        return 0

    tracked = set()
    ls = _git("ls-files", "tests/fixtures")
    if ls.returncode != 0:
        print(f"SKIP: git ls-files failed: {ls.stderr.strip()[:200]}")
        return 0
    for line in ls.stdout.splitlines():
        if line.strip():
            tracked.add(line.strip())

    on_disk = sorted(
        str(p.relative_to(ROOT)).replace("\\", "/")
        for p in fixtures.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )

    untracked = [f for f in on_disk if f not in tracked]

    # 被 gitignore 命中的（即便 untracked 也要单独报，因为这是"根因"）
    ignored = []
    if untracked:
        ci = _git("check-ignore", "--no-index", *untracked)
        if ci.returncode == 0:
            ignored = [ln.strip() for ln in ci.stdout.splitlines() if ln.strip()]

    if not untracked:
        print(f"OK: all {len(on_disk)} fixture file(s) under tests/fixtures/ "
              f"are tracked by git.")
        return 0

    print(f"FAIL: {len(untracked)} fixture file(s) exist on disk but are NOT "
          f"tracked by git.", file=sys.stderr)
    if ignored:
        print("\n  These are matched by .gitignore (root cause):", file=sys.stderr)
        for f in ignored[:20]:
            print(f"    {f}", file=sys.stderr)
        print("  Fix: add a negation rule like "
              "`!tests/fixtures/<dir>/*.<ext>` to .gitignore.", file=sys.stderr)
    print("\n  Untracked fixtures (CI will NOT have these):", file=sys.stderr)
    for f in untracked[:40]:
        print(f"    {f}", file=sys.stderr)
    if len(untracked) > 40:
        print(f"    ... and {len(untracked) - 40} more", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

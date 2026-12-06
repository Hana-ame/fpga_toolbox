#!/usr/bin/env python3
"""测试发现完整性检查：CI 里枚举的测试必须覆盖 tests/ 下全部测试文件。

## 为什么需要这个

`ci.yml` 的测试步骤靠**显式列出文件名**（`python tests/test_xxx.py`）。新增一个
测试文件时它**不会自动进 CI** —— 必须有人记得登记到 ci.yml 的某个步骤里。
忘了登记，这个文件里的所有回归断言就**永不执行**，CI 照样全绿。

这在一个"反静默通过"仓库里是最讽刺的自指缺口：号称抓所有假通过，自己的 CI 却
静默跳过测试。实测发现过一次（changelog 311）：磁盘 31 个测试文件，ci.yml 只
枚举 22 个，9 个从不执行 —— 其中恰好覆盖多时钟域、通用接口、实例参数传播、
VHDL、filelist 等核心能力。

## 检查什么

1. `tests/test_*.py` 里每个文件都在 `ci.yml` 里被枚举（`python tests/<name>`）。
2. `ci.yml` 里枚举的每个文件都在磁盘上存在（死引用）。

## 用法

```bash
python3 scripts/check_test_discovery.py            # 正常检查，有缺口 exit 1
```

放在 CI 的 zero-EDA job（最先跑）里，任何新增测试文件漏登记都会当场报红。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _ci_enumerated_tests() -> set[str]:
    """从 ci.yml 里抓出所有被 `python tests/<name>` 形式调用的测试文件名。"""
    text = CI.read_text(encoding="utf-8")
    return set(re.findall(r"tests/(test_[A-Za-z0-9_]+\.py)", text))


def _on_disk_tests() -> set[str]:
    return {p.name for p in (ROOT / "tests").glob("test_*.py")}


def main() -> int:
    in_ci = _ci_enumerated_tests()
    on_disk = _on_disk_tests()

    missing = sorted(on_disk - in_ci)   # 磁盘有、CI 没枚举 -> 静默漏跑
    dead = sorted(in_ci - on_disk)      # CI 枚举、磁盘没有 -> 死引用

    print(f"tests/ 下的测试文件: {len(on_disk)}")
    print(f"ci.yml 里枚举的:     {len(in_ci)}")

    problems: list[str] = []
    if missing:
        problems.append(
            f"{len(missing)} 个测试文件在磁盘上但 ci.yml 没有枚举（CI 永不执行，"
            f"其中的断言全部形同虚设）:\n  "
            + "\n  ".join(missing)
            + "\n→ 把它们登记到 .github/workflows/ci.yml 的某个测试步骤里。"
        )
    if dead:
        problems.append(
            f"{len(dead)} 个 ci.yml 枚举的测试文件在磁盘上不存在（死引用）:\n  "
            + "\n  ".join(dead)
        )

    if problems:
        print("\nFAIL:", file=sys.stderr)
        for p in problems:
            print("  -", p, file=sys.stderr)
        return 1

    print("OK: ci.yml 枚举的测试与 tests/ 下的文件完全一致，无遗漏无死引用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

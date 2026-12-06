"""harness 生成后的悬空端口校验（从 multi_port.py 拆出）。

`verify_no_dangling`：生成的 harness 必须连上 DUT 的**每一个**端口（零悬空），
这是 emit_harness 的核心卖点。本函数静态扫描生成的 SV，确认没有未连接的端口。

`_strip_define_flag`：辅助函数，从 `-D NAME=VALUE` 形式的宏参数里剥出名字。

拆自 `multi_port.py`（曾 3100+ 行）。只依赖 `re` / typing 与 `HarnessPlan`
（仅类型注解，TYPE_CHECKING 导入避免循环依赖）。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, List

if TYPE_CHECKING:
    from .multi_port import HarnessPlan

def verify_no_dangling(src: str, plan: HarnessPlan) -> List[str]:
    """自检：每个 DUT 端口都必须在例化里被连接。

    这是本模块的**硬约束**——审计指出的核心缺陷正是"其余端口用 lint_off
    PINMISSING 悬空"。生成后自己查一遍，比信任"我们写对了"可靠。
    返回未连接的端口名列表（空 = 通过）。
    """
    missing: List[str] = []
    # 只看例化块 `dut (` ... `);` 之间的内容
    m = re.search(r"\bdut\s*\(", src)
    if not m:
        return [b.port for b in plan.bindings]
    depth, end = 0, -1
    for i in range(m.end() - 1, len(src)):
        if src[i] == "(":
            depth += 1
        elif src[i] == ")":
            depth -= 1
            if depth == 0:
                end = i
                break
    body = src[m.end():end] if end > 0 else ""
    for b in plan.bindings:
        if not re.search(rf"\.{re.escape(b.port)}\s*\(", body):
            missing.append(b.port)
    return missing


def _strip_define_flag(flag: str) -> str:
    """把 `-DNAME=VALUE` / `-D"NAME=VALUE"` 还原成裸的 `NAME=VALUE`。

    ## 为什么不用 `lstrip("-D")`

    第一版写的是 `d.lstrip("-D")`，两处都错：

    1. `lstrip` 剥的是**字符集合**而不是前缀 —— `"-DATA_W"` 会变成 `"ATA_W"`
       （把 `A` 当成 `-`/`D` 之后的又一个待剥字符）。真实宏名以 D/ATA 开头
       时就静默改名。
    2. 给 define flag 加引号（堵 shell 注入）之后，`lstrip` 还会留下引号：
       `-D"WIDE"` -> `"WIDE"`（带引号），而下游 `--define WIDE` 需要裸名。

    这里按**前缀**剥 `-D`，再去掉包裹的双引号。
    """
    f = str(flag)
    # 顺序：先剥 `-D` 前缀（长度 2），**再**剥引号。反过来会先看到引号、
    # 剥不掉前缀，留下 `-DWIDE`。
    if f.startswith("+define+"):
        f = f[len("+define+"):]
    elif f.startswith("-D"):
        f = f[2:]
    if len(f) >= 2 and f.startswith('"') and f.endswith('"'):
        f = f[1:-1]
    return f

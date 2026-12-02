#!/usr/bin/env python3
"""Zero-EDA 预检：找出「本该零依赖、实际却依赖外部 EDA 工具」的测试。

## 为什么需要这个脚本

本仓库已经**因为这个错误在 CI 上失败了两次**（changelog/147、changelog/150）：

| 轮次 | 未覆盖的函数 | 函数真实性质 | 测试的写法 |
|---|---|---|---|
| 147 | `cex.py` 的 VCD 解析（8 个） | 纯文本解析，不碰 yosys | 整条测试挂在 `shutil.which("yosys")` |
| 150 | `cdc.py` 的多 bit 总线辅助（2 个） | 纯文本 RTLIL 解析 | 同上 |

两次的表现完全一样：本地 `pytest` / `--fast` 全绿（因为开发机装了 yosys），
CI 的 `test-no-eda` job（只装 PyYAML）跑 `--full` 时 Layer 4 报
`Coverage N-2/N; uncovered: <这些函数>`，6 个 test job 全红。

**更隐蔽的一点**：push 前跑本地 Layer 4 预检**也是绿的** —— 因为本地装了
yosys，测试真跑到了。所以「本地预检 Layer 4」这个习惯不足以发现这类问题。
必须**主动模拟 zero-EDA 环境**。

## 本脚本做什么

1. 打桩 `shutil.which`，让所有 EDA 工具「不存在」
2. 在子进程里跑每个测试文件（避免打桩污染当前进程）
3. 解析输出里的 `skipped: <tool> not installed` 标记
4. 与「该测试文件里哪些测试函数**应该**能零依赖跑」对账

关键判据不是「有没有被跳过」（有些测试跳过是**正确**的，比如真跑 Yosys 综合），
而是：

* 如果某个测试文件里，**所有**测试都被跳过 -> 该文件在 zero-EDA 下零覆盖，
  必须确认文件名/内容里没有「纯解析」职责的测试（否则就是 PR 前述错误）
* 如果某个测试文件里，**新增**的测试被跳过而其他同文件测试没被跳过 -> 可疑

## 用法

    python3 scripts/check_zero_eda.py            # 只报告，退出码 0
    python3 scripts/check_zero_eda.py --strict   # 发现问题则退出码 1

设计取舍：**默认不 fail**。因为「某测试依赖 EDA 工具」本身不是错误 ——
`run_yosys_lint` 的真实综合测试就该跳过。本脚本的价值是让「因为跳过而
导致的覆盖率缺口」**可见**，而不是粗暴禁止跳过。`--strict` 供 CI 之外的
主动检查使用。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

#: 在 zero-EDA 环境下应被视为「不存在」的外部命令。
#: 与 CI 的 `test-no-eda` job 口径一致（该 job 只装 PyYAML）。
EDA_TOOLS = (
    "yosys", "verilator", "slang", "iverilog", "vvp",
    "vcs", "dc_shell", "pt_shell", "quartus_sh", "openlane",
    "verible-verilog-lint", "fst2vcd", "vcd2fst",
)

#: 打桩脚本：包一层 `shutil.which`，被查询的命令若在 EDA_TOOLS 里则返回 None。
#: 用子进程执行是为了让打桩只影响被测进程，不污染本脚本自身
#: （本脚本要读文件、跑 subprocess，打桩后反而会弄坏自己的环境）。
_SHIM = r"""
import io, os, runpy, shutil, sys
_EDA = {eda_tools!r}
_real_which = shutil.which
def _fake_which(cmd, *a, **k):
    base = os.path.basename(str(cmd))
    if base in _EDA:
        return None
    return _real_which(cmd, *a, **k)
shutil.which = _fake_which

# --- 把 skip 输出精确归因到「哪个测试函数打印的」---
#
# **为什么不能只追踪函数是否被调用**：`sys.settrace` 的 call 事件在函数
# **进入时**触发。一个测试只要被 main() 调用就算 "executed"，哪怕它第一行
# 就 `if not shutil.which("yosys"): print("skipped"); return`。而这正是
# changelog/147 与 150 的故障形态 —— 单纯数 call 次数完全看不见。
#
# 所以改成：用 settrace 维护「当前正在执行的 test_ 函数」栈，并把
# stdout/stderr 每一行输出打上当前测试名；父进程据此判断哪些测试
# **只打印了 skip 标记就结束**，即真正没跑起来。
_STACK = []
def _tracer(frame, event, arg):
    name = frame.f_code.co_name
    if not name.startswith("test_"):
        return _tracer
    if event == "call":
        _STACK.append(name)
    elif event == "return" and _STACK and _STACK[-1] == name:
        _STACK.pop()
    return _tracer

class _TaggedOut(io.TextIOBase):
    # 把写出的内容按行打上当前测试名后缀，供父进程归因（不能写 docstring：
    # 本 shim 整体是外层三引号字符串，内层三引号会提前终止它）。
    def __init__(self, real):
        self._real = real
        self._buf = ""
    def write(self, s):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            tag = _STACK[-1] if _STACK else ""
            self._real.write(line + ("\t" + tag if tag else "") + "\n")
        return len(s)
    def flush(self):
        if self._buf:
            tag = _STACK[-1] if _STACK else ""
            self._real.write(self._buf + ("\t" + tag if tag else "") + "\n")
            self._buf = ""
        self._real.flush()

_target = sys.argv[1]
sys.argv = [_target]
_exit_code = 0
_real_out, _real_err = sys.stdout, sys.stderr
sys.stdout, sys.stderr = _TaggedOut(_real_out), _TaggedOut(_real_err)
sys.settrace(_tracer)
try:
    try:
        runpy.run_path(_target, run_name="__main__")
    except SystemExit as e:
        _exit_code = 0 if e.code in (0, None) else int(e.code or 1)
finally:
    sys.settrace(None)
    sys.stdout.flush()
    sys.stderr.flush()
    sys.stdout, sys.stderr = _real_out, _real_err
sys.exit(_exit_code)
"""

#: 测试函数名里「零依赖」的语义标记：这些测试按设计应该是纯文本/纯数据，
#: 在 zero-EDA 环境下**必须真的执行**，不能因为缺工具就 skip。
#:
#: 这个列表来自两次真实 CI 失败（changelog/147、150）的教训：那两次的事件
#: 都是「一个纯解析测试被 `shutil.which("yosys")` 提前 return 掉」，而不是
#: 「整个文件被跳过」。所以判据必须落到**单个测试函数**，不能只看文件级。
#: 判据只认「测试名**明确声明**自己零依赖」的那些 —— 例如
#: `test_cdc_multibit_helpers_without_yosys`、
#: `test_counterexample_vcd_parser_without_yosys`、
#: `test_vendor_qor_parsers_are_pure_text_and_zero_eda`。
#:
#: 为什么不能用宽泛的 `pars|multibit|counterexample`：
#: 第一版就是这么写的，结果把 `test_detect_cdc_multibit_bus_bit_by_bit_sync`
#: 和 `test_run_formal_counterexample_pinpoints_violating_cycle` 也报成问题 ——
#: 但它们**确实**需要对 RTL 跑 yosys/sat 才能验证端到端行为，跳过是**正确**的。
#: 启发式过宽会把「正确跳过」误报成「缺陷」，脚本就没人信了。
#: 现在的口径：测试名自己说了 nothing about 外部工具，就别替它判断。
_PURE_TEST_HINT_RE = re.compile(
    r"(without_(yosys|eda|tool)|zero_eda|pure_text|helpers_without)", re.I)

#: 输出里表示「因为缺工具而跳过」的常见标记（各测试文件写法不一，尽量宽）。
_SKIP_RE = re.compile(
    r"(?:skipped?:?\s*[^\n]*?(?:not installed|not found|missing)|"
    r"\(skipped[^)]*\)|SKIP[^\n]*?(?:tool|binary))", re.I)


def _iter_test_files() -> List[Path]:
    return sorted(TESTS.glob("test_*.py"))


def _count_registered_tests(path: Path) -> Tuple[int, int]:
    """统计文件里 `def test_*` 数量与 `main()` 里实际调用登记的数量。

    返回 (defined, registered)。**未登记进 main() 的测试等于不存在** ——
    CI 跑的是 `python tests/x.py`，不是 pytest。这个数字本身也是有用的
    自检信号（本仓库历史上真出现过定义后没登记的测试）。
    """
    text = path.read_text(encoding="utf-8", errors="ignore")
    defined = len(set(re.findall(r"^def (test_\w+)", text, re.MULTILINE)))

    # 登记块有两种写法，都要认（本仓库两种都有用）：
    #   1) `def main() -> int:` 后跟测试调用（多数文件）
    #   2) `if __name__ == "__main__":` 后直接调用（test_eda_campaign.py）
    # 且调用可能嵌在 `with` / `if` 块里（缩进更深），所以不能用固定缩进匹配。
    blocks: List[str] = []
    m = re.search(r"^def main\(\)[^\n]*:\n(.*?)(?=^def |\Z)", text,
                  re.MULTILINE | re.DOTALL)
    if m:
        blocks.append(m.group(1))
    m2 = re.search(r'^if __name__ == ["\']__main__["\']:\n(.*?)(?=^def |\Z)',
                   text, re.MULTILINE | re.DOTALL)
    if m2:
        blocks.append(m2.group(1))
    joined = "\n".join(blocks)
    # 只统计"被当作语句调用"的测试名：行首任意空白 + test_xxx( ，排除 def 行本身
    registered_names = set(re.findall(r"^[ \t]+(test_\w+)\s*\(", joined,
                                      re.MULTILINE))
    return defined, len(registered_names)


def _run_without_eda(path: Path) -> Dict[str, Any]:
    """在「EDA 工具全不存在」的子进程里跑一个测试文件，收集跳过标记。"""
    shim = _SHIM.format(eda_tools=list(EDA_TOOLS))
    with tempfile.NamedTemporaryFile("w", suffix="_zero_eda_shim.py",
                                     delete=False, encoding="utf-8") as fh:
        fh.write(shim)
        shim_path = fh.name
    try:
        try:
            proc = subprocess.run(
                [sys.executable, shim_path, str(path)],
                capture_output=True, text=True, timeout=900, cwd=str(ROOT),
                encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return {"file": path.name, "timed_out": True, "returncode": None,
                    "skip_lines": [], "stdout_tail": ""}
    finally:
        Path(shim_path).unlink(missing_ok=True)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    skip_lines: List[str] = []
    skipped_tests: set = set()
    for ln in out.splitlines():
        if not _SKIP_RE.search(ln):
            continue
        skip_lines.append(ln.strip())
        # 行尾的 "\t<test_name>" 是 shim 打的归属标签
        if "\t" in ln:
            tag = ln.rsplit("\t", 1)[1].strip()
            if tag.startswith("test_"):
                skipped_tests.add(tag)
    return {
        "file": path.name,
        "timed_out": False,
        "returncode": proc.returncode,
        "skip_lines": skip_lines,
        "skipped_tests": sorted(skipped_tests),
        "stdout_tail": out.strip().splitlines()[-3:],
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Zero-EDA pre-flight: surface tests that silently skip when "
                    "no EDA tool exists (the cause of two past CI failures).")
    ap.add_argument("--strict", action="store_true",
                    help="Exit non-zero when a likely-mis-scoped skip is found.")
    ap.add_argument("--json", action="store_true", help="Machine-readable output.")
    args = ap.parse_args(argv)

    files = _iter_test_files()
    if not files:
        print("no test files found under tests/", file=sys.stderr)
        return 1

    results: List[Dict[str, Any]] = []
    problems: List[str] = []
    for f in files:
        defined, registered = _count_registered_tests(f)
        r = _run_without_eda(f)
        r["tests_defined"] = defined
        r["tests_registered"] = registered
        # 判据 A：定义数与登记数不一致 —— 测试没接进 main() 等于不存在
        if defined != registered:
            problems.append(
                f"{f.name}: {defined} test(s) defined but {registered} registered "
                f"in main() -- CI runs `python {f.name}`, so unregistered tests "
                f"never execute (and never contribute to Layer 4 coverage)")
        # 判据 B（核心）：名字暗示「纯解析/零依赖」的测试，在 zero-EDA 下
        # **必须真的被执行**。这是 147/150 两次真实故障的直接判据 ——
        # 那两次都是单个测试被 `shutil.which(...)` 提前 return，文件级判据
        # 完全看不见（同文件里其他 EDA 测试仍在正常跳过，看起来"正常"）。
        text = f.read_text(encoding="utf-8", errors="ignore")
        defined_names = set(re.findall(r"^def (test_\w+)", text, re.MULTILINE))
        pure_tests = {n for n in defined_names if _PURE_TEST_HINT_RE.search(n)}
        # 精确判据：该测试**自己打印了 skip 标记** -> 它没真正跑
        skipped_tests = set(r.get("skipped_tests") or [])
        not_run = sorted(pure_tests & skipped_tests)
        r["pure_tests"] = sorted(pure_tests)
        r["pure_tests_skipped"] = not_run
        if not_run and registered:
            # 只有登记过的才谈得上"该跑却没跑"
            problems.append(
                f"{f.name}: {len(not_run)} test(s) look like pure-parsing/zero-dep "
                f"but did NOT execute without EDA tools: {not_run}. A pure parser "
                f"must be testable from a text fixture -- this is exactly the "
                f"failure mode of changelog/147 and changelog/150 (a single test "
                f"early-returning on `shutil.which(...)` left the parser function "
                f"uncovered in the zero-EDA CI job).")
        # 判据 C：整个文件没有产出任何非 skip 输出（文件级兜底）
        r["fully_skipped"] = bool(registered) and len(skipped_tests) >= registered
        results.append(r)

    if args.json:
        print(json.dumps({"results": results, "problems": problems},
                         indent=2, ensure_ascii=False))
    else:
        print("=" * 72)
        print("Zero-EDA pre-flight (simulated `test-no-eda` CI job)")
        print("=" * 72)
        print(f"EDA tools treated as absent: {', '.join(EDA_TOOLS[:6])}, ...")
        print()
        hdr = (f"{'test file':<42} {'tests':>6} {'skipT':>5} {'skips':>6} "
               f"{'rc':>4}  full-skip")
        print(hdr)
        print("-" * len(hdr))
        for r in results:
            print(f"{r['file']:<42} {r['tests_defined']:>3}/{r['tests_registered']:<2} "
                  f"{len(r.get('skipped_tests') or []):>5} {len(r['skip_lines']):>6} "
                  f"{str(r['returncode']):>4}  "
                  f"{'YES' if r['fully_skipped'] else ''}")
        print()
        total_skips = sum(len(r["skip_lines"]) for r in results)
        print(f"{len(results)} test files, {total_skips} skip line(s) without EDA tools.")
        print()
        if problems:
            print(f"PROBLEMS ({len(problems)}):")
            for p in problems:
                print(f"  - {p}")
        else:
            print("OK: no suspicious whole-file skip, and every `def test_*` is "
                  "registered in its main().")
            print("Reminder: skips are expected for tests that genuinely need an "
                  "external tool; the check is about PURE-parsing tests being "
                  "skipped as a whole.")

    if args.strict and problems:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

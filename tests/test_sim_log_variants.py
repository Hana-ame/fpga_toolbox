"""模拟器日志变体矩阵回归（`normalize_sim_result` 的静默通过面）。

用 ``tests/fixtures/sim_logs/`` 里 15 个日志变体（见该目录 README）逐个跑
``normalize_sim_result``，断言「含失败证据的日志必须判 FAIL、无失败证据的
不能误判」。

## 本文件守护的三个真实缺陷

1. **只认 Verilator**：12 个含真实失败的日志里只有 2 个（Verilator 格式）
   能识别，其余 10 个全 `NO_RESULTS`。一份含 `Error-[NOA]`（VCS 空指针崩溃）
   的日志被报告成"无结果" —— 仿真崩了却既不失败也不提示。

2. **ANSI 颜色码破坏行首锚定**：CI 里模拟器默认带颜色，
   `\\x1b[31mUVM_ERROR @ ...` 让 `^\\s*UVM_ERROR` 匹配不到。

3. **`UVM_ERROR : 0` 被判成 fatal（最坏的假阳性）**：逐条报告与末尾汇总
   混在一起，导致一份 `TEST PASSED` 的全通过日志被报成 2 个 fatal。
   这会让用户在**全绿回归**里看到失败，从而彻底不信任工具。

## 为什么同时锁两个方向

只断言「失败日志判 FAIL」会漏掉第 3 类（误报）。只断言「通过日志不判 FAIL」
会漏掉第 1 类（漏报）。两类失败模式的后果都很严重，必须双向锁。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sim_logs"

#: 日志里确实有失败证据 -> overall_status 必须是 FAIL。
MUST_FAIL = {
    # Verilator 编译期 %Error
    "l01_verilator_plain.log": "Verilator %Error",
    "l02_verilator_v4.log": "Verilator 4.x %Error",
    # UVM 逐条报告 + 汇总非零
    "l04_uvm_standard.log": "UVM_ERROR @ / UVM_FATAL @",
    # 商业模拟器原生格式
    "l05_vcs_native.log": "VCS Error-[NOA]",
    "l06_questa_native.log": "Questa ** Error: (vsim-3033)",
    "l07_xcelium.log": "Xcelium xmsim: *E,",
    # 混合
    "l09_mixed_failure.log": "UVM_ERROR + $fatal",
    # ANSI 颜色码
    "l11_ansi_color.log": "带 ANSI 转义的 UVM_ERROR",
    # 截断日志：只剩汇总计数
    "l12_truncated.log": "只剩 UVM_ERROR : 3",
    # 旧式 VCS Error:
    "l14_sva_fail.log": "VCS 旧式 Error:",
}

#: 没有可用失败证据 -> 不能判 FAIL（NO_RESULTS / PASS 都行，但不是 FAIL）。
MUST_NOT_FAIL = {
    "l03_iverilog_vvp.log": "矛盾日志（TEST PASSED + 用户自定义 Mismatch 文本）",
    "l08_cocotb_text.log": "cocotb 文本（该工具要 results.xml）",
    "l10_all_pass.log": "UVM_ERROR : 0 + TEST PASSED（全通过）",
    "l13_vcd_pass.log": "PASS: 1000 checks, 0 errors",
    "l15_empty.log": "空/仅空白",
}


def _status(name: str) -> tuple:
    r = call_tool("normalize_sim_result",
                  {"module_name": "tb",
                   "verilator_log_path": str(FIXTURES / name)})
    assert r["ok"], f"{name}: 工具本身不该失败: {r.get('error')}"
    data = r["data"]
    rules = {c.get("rule_id") for c in (data.get("checks") or [])}
    return data.get("overall_status"), rules


def test_sim_log_fixture_inventory() -> None:
    """变体清单与期望表双向一致（防止「少测一个文件」的假绿）。"""
    print("coverage: 模拟器日志变体清单")
    assert FIXTURES.is_dir(), f"missing {FIXTURES}"
    on_disk = {p.name for p in FIXTURES.glob("*.log")}
    declared = set(MUST_FAIL) | set(MUST_NOT_FAIL)
    assert on_disk == declared, (
        f"变体与期望表不一致: 只在磁盘 {sorted(on_disk - declared)}; "
        f"只在期望 {sorted(declared - on_disk)}")
    assert not (set(MUST_FAIL) & set(MUST_NOT_FAIL))

    readme = (FIXTURES / "README.md").read_text(encoding="utf-8")
    missing = sorted(n for n in on_disk if n not in readme)
    assert not missing, f"README 未收录: {missing}"


def test_failing_logs_are_detected() -> None:
    """含失败证据的日志必须判 FAIL（漏报防护）。

    这是本文件的核心：修之前这 10 个里只有 2 个能识别（都是 Verilator）。
    """
    print("coverage: 失败日志必须判 FAIL")
    failures = []
    for name, why in sorted(MUST_FAIL.items()):
        status, rules = _status(name)
        if status != "FAIL":
            failures.append(f"{name} ({why}): 判成 {status}，应为 FAIL")
            continue
        # FAIL 必须给出**可定位的 rule**，否则调用方只知道"失败了"不知道原因
        assert rules, f"{name}: 判 FAIL 但 checks 为空（没有可定位的原因）"
    assert not failures, "\n  ".join(failures)


def test_passing_logs_are_not_misjudged() -> None:
    """无失败证据的日志不能判 FAIL（误报防护）。

    `l10_all_pass.log` 是重点：它是 `UVM_ERROR : 0` + `TEST PASSED`。
    第一版把汇总行 `UVM_ERROR :` 当成逐条报告，于是全通过日志被判 2 个
    fatal —— 用户在全绿回归里看到失败，会彻底不信任这个工具。
    """
    print("coverage: 无失败证据不能误判")
    failures = []
    for name, why in sorted(MUST_NOT_FAIL.items()):
        status, rules = _status(name)
        if status == "FAIL":
            failures.append(f"{name} ({why}): 误判为 FAIL，rules={sorted(rules)}")
    assert not failures, "\n  ".join(failures)


def test_uvm_summary_zero_is_not_a_failure() -> None:
    """`UVM_ERROR : 0` / `UVM_FATAL : 0` 是零计数，绝不能当失败。

    单独成测因为这是修 #3 时的核心判据：逐条报告（`@ <time>`）与末尾汇总
    （`: <number>`）必须分开。以后若有人放宽逐条正则，这条会立刻红。
    """
    print("coverage: UVM 零计数不判失败")
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        zero = Path(td) / "zero.log"
        zero.write_text(
            "UVM_INFO :  100\n"
            "UVM_WARNING :    2\n"
            "UVM_ERROR :    0\n"
            "UVM_FATAL :    0\n"
            "TEST PASSED\n", encoding="utf-8")
        status, rules = _status_path(zero)
        assert status != "FAIL", (
            f"UVM_ERROR : 0 不能判失败（最坏的假阳性）; got {status} rules={sorted(rules)}")

        # 反方向：非零计数**必须**判失败（截断日志只剩这行时是唯一证据）
        nonzero = Path(td) / "nonzero.log"
        nonzero.write_text("UVM_ERROR :    3\nUVM_FATAL :    0\n", encoding="utf-8")
        status2, _ = _status_path(nonzero)
        assert status2 == "FAIL", (
            f"UVM_ERROR : 3 必须判失败（截断日志的唯一证据）; got {status2}")


def _status_path(p: Path) -> tuple:
    r = call_tool("normalize_sim_result",
                  {"module_name": "tb", "verilator_log_path": str(p)})
    assert r["ok"], f"工具本身不该失败: {r.get('error')}"
    data = r["data"]
    rules = {c.get("rule_id") for c in (data.get("checks") or [])}
    return data.get("overall_status"), rules


def test_native_error_scanner_boundaries() -> None:
    """`_scan_native_sim_errors` 的直接边界断言（纯函数，零 EDA 依赖）。

    这层不经过工具信封，专门锁「模式本身」的行为：
      * 各家格式都能命中
      * ANSI 颜色码会被剥掉
      * 全通过日志零命中
    """
    print("coverage: 原生错误扫描器边界")
    from fpga_toolbox.result_normalizer import _scan_native_sim_errors

    # 各家都应命中
    cases = {
        "vcs": 'Error-[NOA] Null object access\n',
        "questa": '# ** Error: (vsim-3033) tb.sv(45): failed\n',
        "xcelium": 'xmsim: *E,TRNULLID: NULL pointer dereference\n',
        "iverilog": 'ERROR: tb.sv:10: something bad\n',
        "vcs_fatal": 'Fatal: tb.sv:90: $fatal called\n',
    }
    for family, text in cases.items():
        errs, fatals, fam = _scan_native_sim_errors(text)
        assert errs or fatals, f"{family} 格式未命中: {text!r}"

    # ANSI 颜色不影响识别
    errs, fatals, fam = _scan_native_sim_errors(
        "\x1b[31mUVM_ERROR @ 300: top [CMP] mismatch\x1b[0m\n")
    assert fatals, "带 ANSI 的 UVM_ERROR 必须命中"

    # 全通过 / 空日志零命中
    for text in (
        "UVM_ERROR :    0\nUVM_FATAL :    0\nTEST PASSED\n",
        "PASS: 1000 checks, 0 errors\n",
        "",
        "\n\n   \n",
    ):
        errs, fatals, fam = _scan_native_sim_errors(text)
        assert not errs and not fatals, f"不该命中: {text!r} -> {errs} {fatals}"


def test_fixtures_are_tracked_by_git() -> None:
    """夹具必须被 **git 跟踪** —— 这是 CI 与本地视角的差异点。

    真实事故（本文件的夹具就是当事人）：``tests/fixtures/sim_logs/*.log``
    被 ``.gitignore`` 的 ``*.log`` 规则整体忽略，15 个夹具一个都没提交。

    结果：本地 5 个测试全过（读磁盘），CI **6 个 job 全红**：

        AssertionError: 变体与期望表不一致:
          只在磁盘 []; 只在期望 ['l01_verilator_plain.log', ...]

    「只在磁盘 []」是关键线索——那些文件在 CI 上根本不存在。

    修法有两层：
      1. ``.gitignore`` 加 ``!tests/fixtures/sim_logs/*.log`` 例外
      2. ``scripts/check_fixtures_tracked.py`` 门禁（接进 CI），
         否则下次新增夹具目录会踩同一个坑

    这条测试跑那个门禁脚本，确保它本身可用（不是死的）。
    """
    print("coverage: 夹具必须被 git 跟踪")
    import subprocess

    gate = ROOT / "scripts" / "check_fixtures_tracked.py"
    assert gate.is_file(), f"missing gate script: {gate}"

    r = subprocess.run([sys.executable, str(gate)],
                       cwd=str(ROOT), capture_output=True, text=True, check=False)
    if r.returncode == 0:
        assert ("OK:" in r.stdout or "SKIP:" in r.stdout), f"门禁成功但输出异常: {r.stdout!r}"
        return
    # 非 git 环境（如构建产物里跑）时门禁会 SKIP 并返回 0，不会走到这里。
    # 真的失败时给出可操作信息。
    raise AssertionError(
        f"夹具未被 git 跟踪（CI 上会缺失）:\n"
        f"stdout: {r.stdout[-800:]}\nstderr: {r.stderr[-800:]}\n"
        f"修法: 在 .gitignore 加 `!tests/fixtures/<dir>/*.<ext>` 例外，"
        f"并 `git add` 这些夹具")


def test_sim_log_gitignore_exception_exists() -> None:
    """`.gitignore` 必须显式保留 sim_logs 夹具（根因修复）。

    只靠门禁会「红了再修」；这条直接断言例外规则存在，让根因不会回退。
    """
    print("coverage: sim_logs gitignore 例外")
    gi = ROOT / ".gitignore"
    assert gi.is_file(), "missing .gitignore"
    text = gi.read_text(encoding="utf-8")
    assert "!tests/fixtures/sim_logs/*.log" in text, (
        "`.gitignore` 的 `*.log` 会整体忽略 sim_logs 夹具；必须保留例外规则。"
        "历史事故：15 个夹具未提交，CI 6 个 job 全红而本地全绿。")


def main() -> int:
    test_sim_log_fixture_inventory()
    test_failing_logs_are_detected()
    test_passing_logs_are_not_misjudged()
    test_uvm_summary_zero_is_not_a_failure()
    test_native_error_scanner_boundaries()
    test_fixtures_are_tracked_by_git()
    test_sim_log_gitignore_exception_exists()
    print("ALL test_sim_log_variants.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

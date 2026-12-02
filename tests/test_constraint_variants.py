"""XDC/SDC 约束变体矩阵回归（`lint_constraints`）。

用 ``tests/fixtures/constraint_variants/`` 里 21 个变体（见该目录 README）
逐个跑 ``lint_constraints``，按**已知期望**断诊断码集合精确相等。

为什么用「精确相等」而不是「包含」：约束 lint 的核心失败模式是**双向**的 ——

* 漏报：该报的码没报（`x07` 同端口重复约束完全静默）
* 误报：不该报的码报了（`x20` 把 `-period $PERIOD` 判成非法数值）

只断言「包含期望码」会漏掉第二类。只断言「正确写法无诊断」会漏掉第一类。
两边都锁住才能真正守住。

## 本文件守护的两个真实缺陷

1. **E103 只查时钟名、不查目标端口**（`x07_dup_clock.xdc`）
   同一端口被两个不同名时钟约束时，Vivado 后一条静默覆盖前一条。旧实现
   `codes=[]` —— 设计实际频率与工程师以为的不同，时序报告却"干净"。

2. **E101 对 Tcl 变量误报**（`x20_tcl_variable_period.xdc`）
   真实工程几乎都用 `-period $PERIOD` / `[expr 1e9/$FREQ]`。旧实现直接
   `float()` 失败就报「不是正数」。**误报比漏报更伤**：它训练用户忽略告警。

   修的时候还踩了一个「过度放宽」：把裸标识符一律当好变量，于是
   `-period abc` 也蒙混过关。判据收窄为「本文件确有 `set abc ...` 声明」。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "constraint_variants"

#: 正确写法 -> 不许有任何诊断。
CORRECT = {
    "x01_vivado_ok.xdc",
    "x02_sdc_ok.xdc",
    "x12_continuation.xdc",
    "x13_real_project.xdc",
    "x14_pins_target.xdc",
    "x15_waveform.xdc",
    "x17_custom_name.xdc",
    "x18_semicolon.xdc",
    "x19_clock_groups_partial.xdc",
    "x20_tcl_variable_period.xdc",
    "x21_braced_clock_name.xdc",
}

#: 失效形态 -> 精确的诊断码集合。
BROKEN = {
    "x03_typo_port.xdc": {"E100", "W114"},
    "x04_no_period.xdc": {"E101"},
    "x05_neg_period.xdc": {"E101"},
    "x06_no_clock.xdc": {"E102", "E105", "W110"},
    "x07_dup_clock.xdc": {"E103"},
    "x08_unknown_clock.xdc": {"E102"},
    "x09_gen_no_source.xdc": {"E104"},
    "x10_all_clocks_fp.xdc": {"W111"},
    "x11_datapath_only.xdc": {"W112"},
    "x16_delay_no_clock.xdc": {"W115"},
}


def _codes(result: dict) -> set:
    return {d["code"] for d in (result.get("diagnostics") or [])}


def test_constraint_fixture_inventory() -> None:
    """变体清单与测试里的期望表必须一致（双向）。

    加/删变体但忘了更新期望表，测试会「少测一个文件」而仍然全绿 ——
    这正是本仓库一路在防的假绿形态。
    """
    print("coverage: 约束变体清单完整性")
    assert FIXTURES.is_dir(), f"missing {FIXTURES}"
    on_disk = {p.name for p in FIXTURES.glob("*.xdc")}
    declared = set(CORRECT) | set(BROKEN)
    assert on_disk == declared, (
        f"变体与期望表不一致: 只在磁盘 {sorted(on_disk - declared)}; "
        f"只在期望 {sorted(declared - on_disk)}")
    assert not (CORRECT & set(BROKEN)), "同一文件不能既是正确又是失效形态"

    readme = (FIXTURES / "README.md").read_text(encoding="utf-8")
    missing_doc = sorted(n for n in on_disk if n not in readme)
    assert not missing_doc, f"README 未收录: {missing_doc}"
    # E100 检查依赖的 RTL 顶层必须存在
    assert (FIXTURES / "top_for_e100.sv").is_file(), (
        "x03 的 E100 断言需要 top_for_e100.sv（端口 clk/clk2/clk3）")


def test_correct_constraints_produce_no_diagnostics() -> None:
    """正确写法**一个诊断都不能有**（误报防护）。

    这半边专门守「过度报警」。约束 lint 一旦对合法写法放噪音，用户就会
    整体忽略它的输出 —— 那时漏报也跟着失去意义。
    """
    print("coverage: 正确约束写法零诊断")
    # **不传 rtl_file**：这批变体各自只约束 1~2 个时钟，而共用的 RTL 顶层
    # 有 clk/clk2/clk3 三个时钟端口 + rst_n。传了 RTL 必然报 W114（有端口未被
    # 约束）—— 那是**正确的**交叉检查，不是误报。想验「约束文件自身是否干净」
    # 就不能把「RTL 端口覆盖度」这个正交的检查混进来。
    # （第一版正是这么写错的：11 个正确写法全报 W114，一度以为工具坏了。）
    failures = []
    for name in sorted(CORRECT):
        r = call_tool("lint_constraints",
                      {"constraint_path": str(FIXTURES / name)})
        codes = _codes(r)
        if codes:
            failures.append(f"{name}: 合法写法却报 {sorted(codes)}")
    assert not failures, "\n  ".join(failures)


def test_broken_constraints_produce_exact_codes() -> None:
    """失效形态的诊断码集合必须**精确相等**（漏报 + 误报双向防护）。"""
    print("coverage: 失效约束精确诊断码")
    # 传 rtl_file 才能触发 E100/W114 的交叉检查。副作用是**每个**变体都会
    # 额外得到 W114（共用的 RTL 顶层有 clk/clk2/clk3 三个时钟端口，而这些
    # 变体只约束其中一两个）。那是对的：W114 问的是"RTL 时钟端口有没有被
    # 约束"，与本文件自身的失效形态正交。
    # 所以期望集合 = 文件自身失效码 + W114。
    rtl = str(FIXTURES / "top_for_e100.sv")
    failures = []
    for name, expected in sorted(BROKEN.items()):
        r = call_tool("lint_constraints",
                      {"constraint_path": str(FIXTURES / name), "rtl_file": rtl})
        got = _codes(r)
        # x03 的期望本就含 W114（拼错端口导致真实端口无人约束）
        want = set(expected) | (set() if "W114" in expected else {"W114"})
        if got != want:
            missing = sorted(want - got)
            extra = sorted(got - want)
            failures.append(f"{name}: 期望 {sorted(want)} 实际 {sorted(got)}"
                            f"（漏 {missing} / 多 {extra}）")
    assert not failures, "\n  ".join(failures)


def test_e103_duplicate_target_port() -> None:
    """E103：同一端口被两个**不同名**时钟约束，必须报（真实缺陷）。

    ```tcl
    create_clock -period 10 -name sys_clk  [get_ports clk]
    create_clock -period 20 -name sys_clk2 [get_ports clk]
    ```

    旧实现只查「时钟**名**是否重复」，于是这里 `codes=[]` —— 完全静默。
    Vivado/DC 对同端口重复约束只 warning 并让后一条覆盖前一条：设计实际
    跑在 20ns（而非以为的 10ns），而时序报告仍然"干净"。

    断言三件事：报 E103、消息里点出重复的目标端口、并指出被哪个时钟占用了
    （否则调用方还得自己翻文件找前一条）。
    """
    print("coverage: E103 同端口重复约束")
    r = call_tool("lint_constraints",
                  {"constraint_path": str(FIXTURES / "x07_dup_clock.xdc")})
    assert r["ok"] is False, "同端口重复约束必须让 gate 失败"
    diags = [d for d in r["diagnostics"] if d["code"] == "E103"]
    assert diags, f"必须报 E103; got {_codes(r)}"
    msg = diags[0]["message"]
    assert "clk" in msg, f"消息必须点出重复的目标端口: {msg!r}"
    assert "sys_clk" in msg, f"消息应指出被哪个时钟占用: {msg!r}"

    # 反方向：不同端口用**不同**时钟名，不能误报 E103
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        ok = Path(td) / "ok.xdc"
        ok.write_text(
            "create_clock -period 10 -name a [get_ports clk]\n"
            "create_clock -period 20 -name b [get_ports clk2]\n",
            encoding="utf-8")
        r2 = call_tool("lint_constraints", {"constraint_path": str(ok)})
        assert "E103" not in _codes(r2), (
            f"不同端口的独立时钟不该报 E103; got {_codes(r2)}")


def test_e103_same_name_still_detected() -> None:
    """E103 的原始形态（同名重复）必须仍然能报 —— 修新路径不能弄坏老路径。"""
    print("coverage: E103 同名重复（回归）")
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "dup_name.xdc"
        f.write_text(
            "create_clock -period 10 -name sys_clk [get_ports clk]\n"
            "create_clock -period 20 -name sys_clk [get_ports clk2]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints", {"constraint_path": str(f)})
        assert "E103" in _codes(r), f"同名重复必须报 E103; got {_codes(r)}"


def test_e101_tcl_period_is_not_a_false_positive() -> None:
    """E101：Tcl 变量/表达式形式的 `-period` 不能误报（真实缺陷）。

    真实工程的周期几乎都是变量：

    ```tcl
    set PERIOD 10.0
    create_clock -period $PERIOD -name c [get_ports clk]
    create_clock -period [expr 1e9/$FREQ] -name d [get_ports clk2]
    ```

    旧实现 `float($PERIOD)` 抛 ValueError 就报「不是正数」——把完全正确的
    约束判成错误。**误报比漏报更伤**：它训练用户忽略 E101，于是真正的
    「负周期」也被一起忽略。
    """
    print("coverage: E101 Tcl 周期不误报")
    import tempfile
    cases_ok = {
        "变量 + set 声明": "set PERIOD 10.0\n"
                          "create_clock -period $PERIOD -name c [get_ports clk_a]\n",
        "expr 表达式": "create_clock -period [expr 1e9/$FREQ] -name c "
                      "[get_ports clk_a]\n",
        "裸变量名（本文件有 set）": "set PERIOD 10.0\n"
                                    "create_clock -period PERIOD -name c "
                                    "[get_ports clk_a]\n",
    }
    with tempfile.TemporaryDirectory() as td:
        for label, text in cases_ok.items():
            f = Path(td) / "ok.xdc"
            f.write_text(text, encoding="utf-8")
            r = call_tool("lint_constraints", {"constraint_path": str(f)})
            assert "E101" not in _codes(r), (
                f"{label}: Tcl 求值的周期不该误报 E101; got {_codes(r)}")

        # 真正非法的字面量仍必须报（不能因为放宽而放过）
        cases_bad = {
            "零周期": "create_clock -period 0 -name c [get_ports clk_a]\n",
            "负周期": "create_clock -period -10 -name c [get_ports clk_a]\n",
            # 关键：裸标识符但**本文件没有对应 set 声明** -> 真的写错了
            "无 set 声明的裸标识符": "create_clock -period abc -name c "
                                     "[get_ports clk_a]\n",
        }
        for label, text in cases_bad.items():
            f = Path(td) / "bad.xdc"
            f.write_text(text, encoding="utf-8")
            r = call_tool("lint_constraints", {"constraint_path": str(f)})
            assert "E101" in _codes(r), (
                f"{label}: 必须报 E101; got {_codes(r)}")


def main() -> int:
    test_constraint_fixture_inventory()
    test_correct_constraints_produce_no_diagnostics()
    test_broken_constraints_produce_exact_codes()
    test_e103_duplicate_target_port()
    test_e103_same_name_still_detected()
    test_e101_tcl_period_is_not_a_false_positive()
    print("ALL test_constraint_variants.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

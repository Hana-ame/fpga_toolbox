"""Vivado QoR 报告变体矩阵回归（`parse_vivado_qor` 的多时钟/多 corner 盲区）。

用 ``tests/fixtures/vivado_reports/`` 里 8 个真实格式变体（见该目录 README）
逐个跑 ``parse_vivado_qor``，按已知期望断言。

## 本文件守护的三个真实缺陷

1. **多时钟域只解析第一行 -> 时序违例被报告成通过**
   Vivado 多 clock domain 的 Timing Summary 是每个时钟一行。旧实现遇到第一个
   表头就 break，于是 `sys_clk +0.123` 掩盖了 `pcie_clk -0.456`（7 个违例端点），
   `timing_clean=True`、`ok=True`。**这是本项目最核心要防的假通过形态。**

2. **多时钟下 `fmax` 是两个时钟串味算出来的**
   `1/(period+|WNS|)` 只在单时钟成立。多时钟时 period 取 sys_clk(10ns)、
   WNS 取 pcie_clk(-0.456)，算出 0.0956 GHz —— 而真实值是 0.1000 / 0.1182，
   **跟谁都不对**。调用方可能拿它去过 `min_fmax_ghz` 门禁。

3. **`failing_endpoints` 必须在 WNS/TNS 之后找**（旧坑的回归守护）
   Vivado 会把整数 WNS（`0`/`1`）原样输出，从行首扫第一个整数会把 WNS 当成
   fep —— 「真实 5 个违例端点报成 0」同样导致 `timing_clean` 假通过。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "vivado_reports"


def _parse(name: str, **extra) -> dict:
    args = {"timing_path": str(FIXTURES / name)}
    args.update(extra)
    r = call_tool("parse_vivado_qor", args)
    return r


def test_vivado_fixture_inventory() -> None:
    """变体清单与 README 双向一致（防止少测一个文件的假绿）。"""
    print("coverage: Vivado 报告变体清单")
    assert FIXTURES.is_dir(), f"missing {FIXTURES}"
    on_disk = {p.name for p in FIXTURES.glob("*.txt")}
    assert len(on_disk) == 8, f"期望 8 个变体，实际 {len(on_disk)}: {sorted(on_disk)}"
    readme = (FIXTURES / "README.md").read_text(encoding="utf-8")
    missing = sorted(n for n in on_disk if n not in readme)
    assert not missing, f"README 未收录: {missing}"


def test_multi_clock_domain_worst_case_is_taken() -> None:
    """**多时钟域必须取最差**（本文件的核心断言）。

    `v02` 里 sys_clk WNS=+0.123、pcie_clk WNS=-0.456 且有 7 个违例端点。
    旧实现只解析第一行 -> `wns=0.123`、`timing_clean=True`、`ok=True`。

    这条断言四个值同时正确，任何一个错都会让违例被掩盖：
      wns  取 min(-0.456)
      tns  取 min(-12.345)
      fep  取 max(7)
      timing_clean = False -> require_timing_clean 时 ok=False
    """
    print("coverage: Vivado 多时钟域取最差")
    r = _parse("v02_timing_std_multi_clock.txt", require_timing_clean=True)
    d = r["data"]
    assert d["wns"] == -0.456, (
        f"多时钟必须取最差 WNS (-0.456)，不能只看第一行 sys_clk 的 +0.123; "
        f"got {d['wns']}")
    assert d["tns"] == -12.345, f"TNS 取最差; got {d['tns']}"
    assert d["failing_endpoints"] == 7, f"违例端点取最大; got {d['failing_endpoints']}"
    assert d["timing_clean"] is False, (
        f"有 -0.456 WNS 和 7 个违例端点，timing_clean 必须是 False; "
        f"got {d['timing_clean']}")
    assert r["ok"] is False, "require_timing_clean 时必须拒绝"
    assert "E061" in {x["code"] for x in r["diagnostics"]}, r["diagnostics"]


def test_multi_corner_takes_worst() -> None:
    """多 corner（Slow/Fast 两段报告）也必须取最差。"""
    print("coverage: Vivado 多 corner 取最差")
    r = _parse("v04_timing_multi_corner.txt", require_timing_clean=True)
    d = r["data"]
    assert d["wns"] == -0.789, f"多 corner 取最差 WNS; got {d['wns']}"
    assert d["tns"] == -45.678, f"got {d['tns']}"
    assert d["failing_endpoints"] == 23, f"got {d['failing_endpoints']}"
    assert d["timing_clean"] is False, d
    assert r["ok"] is False


def test_single_clock_old_format_still_works() -> None:
    """Vivado 2019.x 旧格式（无 Clock Domain 列）仍能解析 —— 向后兼容。"""
    print("coverage: Vivado 旧格式单域")
    r = _parse("v03_timing_old_format.txt", require_timing_clean=True)
    d = r["data"]
    assert d["wns"] == 0.123, d
    assert d["tns"] == 0.0, d
    assert d["failing_endpoints"] == 0, d
    assert d["timing_clean"] is True, d
    assert r["ok"] is True


def test_clean_report_passes() -> None:
    """全 clean 报告必须通过（误报防护）。"""
    print("coverage: Vivado 全 clean 通过")
    r = _parse("v05_timing_clean.txt", require_timing_clean=True)
    d = r["data"]
    assert d["wns"] == 0.5 and d["tns"] == 0.0, d
    assert d["timing_clean"] is True, d
    assert r["ok"] is True, r.get("error")


def test_positive_wns_with_failing_endpoints_is_not_clean() -> None:
    """WNS 为正但 TNS 为负 / 有违例端点 != 干净。

    Vivado 可以输出「最差 slack 为正但仍有违例端点」的矛盾组合。只看 WNS
    会误判成干净，所以 `timing_clean` 必须同时看 TNS 与 fep。
    """
    print("coverage: WNS 为正但仍有违例")
    r = _parse("v06_timing_contradict.txt", require_timing_clean=True)
    d = r["data"]
    assert d["wns"] == 0.1, d
    assert d["tns"] == -5.0, d
    assert d["failing_endpoints"] == 3, f"整数 WNS 不能被当成 fep; got {d['failing_endpoints']}"
    assert d["timing_clean"] is False, (
        f"TNS<0 且 fep=3 时不能判干净; got {d['timing_clean']}")
    assert r["ok"] is False


def test_multi_clock_fmax_is_not_derived() -> None:
    """多时钟下 `fmax` 必须为 None（两个时钟串味算不出有意义的数）。

    `v07` 有两个时钟：sys_clk 10ns / pcie_clk 8ns，WNS 最差 -0.456（pcie_clk）。

    ```
    旧实现: 1/(10+0.456) = 0.0956 GHz     <- period 来自 sys_clk、WNS 来自 pcie_clk
    真实值: sys_clk 1/(10+0.123)=0.0988, pcie_clk 1/(8+0.456)=0.1182
    ```

    这个 0.0956 跟谁都不对，但调用方可能拿它去过 `min_fmax_ghz` 门禁。
    宁可给 None 让调用方显式处理。
    """
    print("coverage: Vivado 多时钟不推导 fmax")
    r = _parse("v07_multi_clock_with_summary.txt", require_timing_clean=True)
    d = r["data"]
    # 时序部分仍要正确（取最差）
    assert d["wns"] == -0.456, d
    assert d["timing_clean"] is False, d
    # 关键是 fmax：多时钟下不给数字
    assert d["fmax_ghz"] is None, (
        f"多时钟不能推导单一 fmax（period 与 WNS 可能来自不同时钟）; "
        f"got {d['fmax_ghz']}")


def test_single_clock_fmax_still_derived_and_gated() -> None:
    """单时钟仍要正常推导 fmax，且 `min_fmax_ghz` 门禁生效（防过度收紧）。"""
    print("coverage: Vivado 单时钟 fmax 与门禁")
    r = _parse("v08_single_clock_summary.txt")
    d = r["data"]
    assert d["clock_period_ns"] == 10.0, d
    assert d["fmax_ghz"] == 0.1, f"1/10ns = 0.1 GHz; got {d['fmax_ghz']}"

    # 门禁：0.1 < 0.5 -> E060 拒绝
    r2 = _parse("v08_single_clock_summary.txt", min_fmax_ghz=0.5)
    assert r2["ok"] is False, "0.1 GHz < 0.5 GHz 必须被门禁拒绝"
    assert "E060" in {x["code"] for x in r2["diagnostics"]}, r2["diagnostics"]

    # 门禁：0.1 >= 0.05 -> 通过
    r3 = _parse("v08_single_clock_summary.txt", min_fmax_ghz=0.05)
    assert r3["ok"] is True, r3.get("error")


def test_utilization_takes_used_column() -> None:
    """资源必须取 **Used** 列（不是 Available/Util%）。

    取错会让资源门禁读到"器件有多大"，完全失去意义（Quartus 侧同款缺陷见
    changelog/162 的 `Total ALMs`）。
    """
    print("coverage: Vivado 资源取 Used 列")
    from fpga_toolbox.registry import call_tool as _ct
    r = _ct("parse_vivado_qor", {"utilization_path": str(FIXTURES / "v01_util_std.txt")})
    assert r["ok"], r.get("error")
    res = r["data"]["resources"]
    assert res.get("Slice LUTs") == 1234, f"取 Used 列; got {res}"
    assert res.get("Slice Registers") == 5678, res
    assert res.get("Block RAM Tile") == 8, res
    assert res.get("DSPs") == 16, res
    # 不能把 Available（63400）或 Util%（1.95）当成 Used
    assert 63400 not in res.values(), f"取到了 Available 列; got {res}"


def main() -> int:
    test_vivado_fixture_inventory()
    test_multi_clock_domain_worst_case_is_taken()
    test_multi_corner_takes_worst()
    test_single_clock_old_format_still_works()
    test_clean_report_passes()
    test_positive_wns_with_failing_endpoints_is_not_clean()
    test_multi_clock_fmax_is_not_derived()
    test_single_clock_fmax_still_derived_and_gated()
    test_utilization_takes_used_column()
    print("ALL test_vivado_qor_variants.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

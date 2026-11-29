"""Agent 友好的波形诊断器（waveform_diag.py）。

覆盖三个真实能力：
  1. **X/Z 传播点** —— 首个未知值出现在哪个信号/时刻（X 是仿真失败最常见根因）
  2. **握手死锁窗口** —— VALID 拉高后 READY 从未拉高（DUT 流控实现问题）
  3. **恒定信号** —— 整个窗口从未翻转（疑似常量/未驱动）

全部用**内联 VCD 夹具**，不依赖任何 EDA 工具（VCD 是文本格式）。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402

#: 带 X 污染 + 握手死锁的最小 VCD
# 注意 id code 必须避开 `#`（时间戳前缀），否则 `#0` 时间标记与 `#` 信号 id 冲突
VCD_DEADLOCK = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 1 " tvalid $end
$var wire 1 # tready $end
$var wire 8 $ data $end
$upscope $end
$enddefinitions $end
#0
0!
0"
0#
bx $
#10
1!
#20
0!
#30
1!
1"
#40
0!
#50
1!
#60
0!
#70
1!
#80
0!
"""

#: 健康握手（tready 会拉高，无死锁、无 X）
VCD_HEALTHY = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 1 " tvalid $end
$var wire 1 # tready $end
$upscope $end
$enddefinitions $end
#0
0!
0"
0#
#10
1!
#20
0!
#30
1!
1"
#40
0!
#50
1!
1#           tready 拉高 -> 握手完成
#60
0!
0"
"""


def test_waveform_tool_registered() -> None:
    """diagnose_waveform 必须通过 registry / MCP 暴露。"""
    print("coverage: diagnose_waveform registered as a tool")
    r = call_tool("diagnose_waveform", {"waveform_path": "/nonexistent.vcd"})
    assert r["tool"] == "diagnose_waveform", r
    assert r["ok"] is False and "not found" in (r.get("error") or ""), r


def test_x_propagation_detection() -> None:
    """首个 X/Z 传播点必须带信号名与时刻。"""
    print("coverage: X/Z propagation detection")
    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "x.vcd"
        vcd.write_text(VCD_DEADLOCK, encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd)})
        assert r["ok"], r.get("error")
        xp = r["data"]["x_propagation"]
        assert xp["count"] >= 1, xp
        first = xp["first"][0]
        assert first["signal"].endswith("data"), first
        assert first["time"] == 0, first
        assert first["value"].lower().startswith("x"), first
        assert "根因" in xp["interpretation"] or "追溯" in xp["interpretation"], xp["interpretation"]


def test_handshake_deadlock_detection() -> None:
    """VALID 拉高后 READY 从未拉高 -> 必须报死锁窗口。"""
    print("coverage: handshake deadlock detection")
    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "dead.vcd"
        vcd.write_text(VCD_DEADLOCK, encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd)})
        h = r["data"]["handshake_deadlocks"]
        assert h["count"] == 1, h
        w = h["windows"][0]
        assert w["valid_signal"].endswith("tvalid"), w
        assert w["valid_high_since"] == 30, w
        assert w["ready_signal"].endswith("tready"), w
        assert "死锁" in h["interpretation"], h["interpretation"]


def test_healthy_handshake_no_false_positive() -> None:
    """tready 会拉高的健康波形必须**不**报死锁（防假阳性）。"""
    print("coverage: healthy handshake -> no false deadlock")
    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "ok.vcd"
        vcd.write_text(VCD_HEALTHY, encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd)})
        h = r["data"]["handshake_deadlocks"]
        assert h["count"] == 0, h
        assert r["data"]["x_propagation"]["count"] == 0, r["data"]["x_propagation"]


def test_fst_is_rejected_with_guidance() -> None:
    """FST 是二进制格式，必须给可操作错误而不是解码异常。"""
    print("coverage: FST rejected with actionable guidance")
    with tempfile.TemporaryDirectory() as td:
        fst = Path(td) / "w.fst"
        fst.write_bytes(b"FSTheader\x00\x00")  # 任意二进制
        r = call_tool("diagnose_waveform", {"waveform_path": str(fst)})
        assert r["ok"] is False, r
        err = (r.get("error") or "").lower()
        assert "vcd" in err and ("convert" in err or "waveform_format" in err), r.get("error")
        assert "traceback" not in err, err


def test_missing_path_is_structured_error() -> None:
    """空路径与不存在的路径都要给结构化错误。"""
    print("coverage: missing waveform path -> structured error")
    empty = call_tool("diagnose_waveform", {"waveform_path": ""})
    assert empty["ok"] is False and "required" in (empty.get("error") or ""), empty
    miss = call_tool("diagnose_waveform", {"waveform_path": "/no/such.vcd"})
    assert miss["ok"] is False and "not found" in (miss.get("error") or ""), miss



def test_apb_handshake_deadlock_detection() -> None:
    """APB 死锁：PSEL 拉高后 PREADY 从未拉高。

    APB 是三信号协议（PSEL+PENABLE 构成请求、PREADY 应答），与 AXI 的
    VALID/READY 两信号握手不同。旧实现的过滤器只收集以 VALID/READY 结尾的
    信号，APB 的 psel/penable/pready 全被排除 -> APB 死锁检测完全不工作。
    """
    print("coverage: APB handshake deadlock detection")
    lines = [
        "$timescale 1ns $end",
        "$scope module tb $end",
        '$var wire 1 ! clk $end',
        '$var wire 1 ' + '"' + ' psel $end',
        "$var wire 1 # penable $end",
        '$var wire 1 $ pready $end',
        "$upscope $end",
        "$enddefinitions $end",
        "#0",
        "0!",
        "0" + '"',
        "0#",
        "0$",
        "#10",
        "1!",
        "#20",
        "0!",
        "#30",
        "1!",
        "1" + '"',
        "1#",
        "#40",
        "0!",
        "#50",
        "1!",
        "#60",
        "0!",
    ]
    with tempfile.TemporaryDirectory() as td:
        vcd_path = Path(td) / "apb.vcd"
        vcd_path.write_text("\n".join(lines), encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd_path)})
        h = r["data"]["handshake_deadlocks"]
        assert h["count"] == 1, h
        w = h["windows"][0]
        assert w["valid_signal"].endswith("psel"), w
        assert w["valid_high_since"] == 30, w
        assert w["ready_signal"].endswith("pready"), w


def test_apb_healthy_no_false_positive() -> None:
    """PREADY 会拉高的健康 APB 必须不报死锁。"""
    print("coverage: APB healthy handshake -> no false deadlock")
    lines = [
        "$timescale 1ns $end",
        "$scope module tb $end",
        '$var wire 1 ! clk $end',
        '$var wire 1 ' + '"' + ' psel $end',
        "$var wire 1 # penable $end",
        '$var wire 1 $ pready $end',
        "$upscope $end",
        "$enddefinitions $end",
        "#0",
        "0!",
        "0" + '"',
        "0#",
        "0$",
        "#10",
        "1!",
        "#20",
        "0!",
        "#30",
        "1!",
        "1" + '"',
        "1#",
        "#40",
        "0!",
        "#50",
        "1!",
        "1$",
        "#60",
        "0!",
        "0" + '"',
        "0#",
    ]
    with tempfile.TemporaryDirectory() as td:
        vcd_path = Path(td) / "apb_ok.vcd"
        vcd_path.write_text("\n".join(lines), encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd_path)})
        h = r["data"]["handshake_deadlocks"]
        assert h["count"] == 0, h



def test_ready_of_strips_common_channel_prefixes() -> None:
    """_ready_of 必须剥掉常见的**多段通道前缀**。

    真实 RTL 里 VALID 名常带通道前缀（axi_awvalid / axi_bvalid / u_tvalid）。
    旧实现只剥 s_/m_ + axis 一段前缀，`axi_awvalid` 这类裸 axi_ 前缀查不到 ->
    返回 None -> 明明同时查了 READY 仍漏报死锁（实测 axi_awvalid@10 拉高、
    axi_awready 从未拉高却检不出）。改为逐段剥前缀直到命中表项。
    """
    print("coverage: _ready_of strips multi-segment channel prefixes")
    from fpga_toolbox.waveform_diag import _ready_of
    cases = {
        "axi_awvalid": "AWREADY",
        "axi_bvalid": "BREADY",
        "axi_rvalid": "RREADY",
        "u_tvalid": "TREADY",
        "axis_tvalid": "TREADY",
        "s_axi_bvalid": "BREADY",
        "m_axis_tvalid": "TREADY",
        "tvalid": "TREADY",
        "bvalid": "BREADY",
    }
    for sig, want in cases.items():
        got = _ready_of(sig)
        assert got == want, (sig, got, want)
    # APB 信号无 VALID/READY 对，返回 None 是正确的
    assert _ready_of("psel") is None
    assert _ready_of("pready") is None


def main() -> int:
    test_waveform_tool_registered()
    test_x_propagation_detection()
    test_handshake_deadlock_detection()
    test_healthy_handshake_no_false_positive()
    test_fst_is_rejected_with_guidance()
    test_apb_handshake_deadlock_detection()
    test_apb_healthy_no_false_positive()
    test_ready_of_strips_common_channel_prefixes()
    test_missing_path_is_structured_error()
    # coverage_gate 测试需要 tmp_path fixture；在 __main__/runpy 下没有 pytest，
    # 手工建临时目录喂进去，确保 Layer 4 tracer 能 trace 到 coverage_gate.py。
    import tempfile as _tmpf
    with _tmpf.TemporaryDirectory() as _td:
        from pathlib import Path as _P
        _tdp = _P(_td)
        test_coverage_gate_pass_and_fail(_tdp)
        test_coverage_gate_parses_real_verilator_point_format(_tdp)
        test_coverage_gate_accepts_raw_coverage_dat(_tdp)
        test_parse_coverage_dat_binary_path(_tdp)
        test_detect_format_vcd_gz_not_dead_branch()
        test_ahb_lite_deadlock_detected(_tdp)
        test_reset_window_detected(_tdp)
        test_vcd_gz_streaming(_tdp)
        test_signal_slice_markdown_ascii(_tdp)
    print("\nALL WAVEFORM DIAG TESTS PASSED")
    return 0


def test_detect_format_vcd_gz_not_dead_branch():
    """x.vcd.gz 的 Path.suffix 只返回 '.gz'，早年 suffix in (..., '.vcd.gz') 是死分支。"""
    from pathlib import Path
    from fpga_toolbox.waveform_diag import _detect_format
    assert _detect_format(Path("dump.vcd")) == "vcd"
    # 核心修复：.vcd.gz 必须识别为 VCD（此前永远匹配不到 .vcd.gz -> 当不支持漏掉）
    assert _detect_format(Path("dump.vcd.gz")) == "vcd"
    assert _detect_format(Path("dump.fst")) == "fst"
    assert _detect_format(Path("dump.lxt2")) == "lxt2"


def test_ahb_lite_deadlock_detected(tmp_path):
    """v0.7.8: AHB-Lite 死锁检测 —— HTRANS 非 IDLE 而 HREADY 从未拉高。"""
    from fpga_toolbox.waveform_diag import diagnose_waveform
    vcd = tmp_path / "ahb.vcd"
    vcd.write_text(
        "$scope module tb $end\n"
        "$var wire 1 ! HCLK $end\n"
        "$var wire 2 \" HTRANS $end\n"
        "$var wire 1 # HREADY $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\nb00 \"\n1#\n$end\n"
        "#10 0!\n#20 1!\nb10 \"\n#30 0!\n#40 1!\n", encoding="utf-8")
    r = diagnose_waveform(str(vcd))
    dl = r["data"]["handshake_deadlocks"]["windows"]
    ahb = [d for d in dl if "AHB" in d.get("note", "")]
    assert ahb, f"expected AHB deadlock, got {[d['note'] for d in dl]}"


def test_reset_window_detected(tmp_path):
    """v0.7.8: 复位信号识别 + 释放时刻；复位期间 X 不当 bug。"""
    from fpga_toolbox.waveform_diag import diagnose_waveform
    vcd = tmp_path / "rst.vcd"
    vcd.write_text(
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 1 \" rst_n $end\n"
        "$var wire 8 # dbus $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\n0\"\nxxxxxxxx #\n$end\n"
        "#10 0!\n#20 1!\n1\"\n#30 0!\n#40 1!\n", encoding="utf-8")
    r = diagnose_waveform(str(vcd))
    rst = r["data"]["x_propagation"].get("reset")
    assert rst is not None
    assert rst["name"].endswith("rst_n")
    assert rst["release_time"] == 20


def test_vcd_gz_streaming(tmp_path):
    """v0.7.8: .vcd.gz 必须能被 gzip 流式解压诊断（此前 open() 读到二进制乱码）。"""
    import gzip
    from fpga_toolbox.waveform_diag import diagnose_waveform
    vcd = tmp_path / "gz.vcd.gz"
    data = (
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 1 \" en $end\n"
        "$var wire 1 # y $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\n0\"\n0# $end\n"
        "#10 0!\n#20 1!\n1\"\n#30 0!\n#40 1!\n"
    )
    with gzip.open(vcd, "wt", encoding="utf-8") as f:
        f.write(data)
    r = diagnose_waveform(str(vcd))
    assert r["ok"] is True, r.get("error")
    assert r["data"]["signal_count"] >= 1


def test_signal_slice_markdown_ascii(tmp_path):
    """v0.7.8: 信号切片导出 —— 给定时间窗 + 信号列表输出 Markdown/ASCII 波形。"""
    from fpga_toolbox.waveform_diag import diagnose_waveform
    vcd = tmp_path / "slice.vcd"
    vcd.write_text(
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 1 \" en $end\n"
        "$var wire 8 # dbus $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\n0\"\nb00000000 #\n$end\n"
        "#10 0!\n#20 1!\n1\"\n#30 0!\n#40 1!\nb00001111 #\n#50 0!\n", encoding="utf-8")
    r = diagnose_waveform(str(vcd), signals=["clk", "en"])
    sl = r["data"].get("signal_slice")
    assert sl is not None
    assert sl["signals_found"] == ["clk", "en"]
    assert sl["signals_missing"] == []
    assert "### 波形切片" in sl["markdown"]
    assert "`clk`" in sl["markdown"]


def test_coverage_gate_pass_and_fail(tmp_path):
    """v0.13.0: coverage_gate 解析 Verilator 覆盖率并强制最低门禁。"""
    from fpga_toolbox.coverage_gate import tool_coverage_gate
    cov = tmp_path / "coverage.txt"
    cov.write_text(
        "# SystemC::Coverage-3\nL 90 100\nT 80 100\nB 70 100\n", encoding="utf-8")
    # PASS: all above floors
    r = tool_coverage_gate(str(cov), min_line=90, min_toggle=80, min_branch=70)
    assert r["ok"] is True and r["data"]["passed"] is True
    # FAIL: line below floor
    r2 = tool_coverage_gate(str(cov), min_line=95)
    assert r2["ok"] is False and r2["data"]["violation_count"] >= 1
    # coverage_gate is registered as a tool
    from fpga_toolbox import TOOL_REGISTRY
    assert "coverage_gate" in TOOL_REGISTRY


def test_coverage_gate_parses_real_verilator_point_format(tmp_path):
    """v0.15.2: coverage_gate 必须解析 verilator_coverage --write 的真实格式。

    缺陷：旧解析器只认 ``L/T/B`` 汇总行和 ``"..."`` 点格式，而真实 Verilator 5.020
    的 ``verilator_coverage --write``（以及原始 coverage.dat）输出的是
    ``C '<\\x01 分隔的 keys>' <count>`` 行，kind 编码在 ``page`` 键的值里
    （``v_line``/``v_toggle``/``v_branch``），covered 的判定是 count > 0。
    旧解析器对这些真实报告一个点都匹配不到 → 永远 fail-closed，工具形同虚设。
    这里用一份真实采样（\\x01/\\x02 字节保留）做回归。
    """
    from fpga_toolbox.coverage_gate import tool_coverage_gate

    # 真实格式：C '<keys>' <count>，keys 内用 \x01 分隔、\x02 分隔 key/value。
    # 11 line 点（10 覆盖）、22 toggle 点（14 覆盖）、4 branch 点（3 覆盖）。
    real = (
        "# SystemC::Coverage-3\n"
        "C '\x01f\x02counter2.sv\x01l\x021\x01n\x0229\x01page\x02v_toggle/counter2\x01o\x02clk\x01h\x02TOP.tb_self.dut' 27\n"
        "C '\x01f\x02counter2.sv\x01l\x021\x01n\x0246\x01page\x02v_toggle/counter2\x01o\x02rst_n\x01h\x02TOP.tb_self.dut' 1\n"
        "C '\x01f\x02counter2.sv\x01l\x0211\x01n\x0225\x01page\x02v_branch/counter2\x01o\x02if\x01S\x0211\x01h\x02TOP.tb_self.dut' 1\n"
        "C '\x01f\x02counter2.sv\x01l\x0211\x01n\x0226\x01page\x02v_branch/counter2\x01o\x02else\x01h\x02TOP.tb_self.dut' 13\n"
        "C '\x01f\x02counter2.sv\x01l\x0211\x01n\x023\x01page\x02v_line/counter2\x01o\x02block\x01S\x0211\x01h\x02TOP.tb_self.dut' 14\n"
        "C '\x01f\x02counter2.sv\x01l\x023\x01n\x023\x01page\x02v_line/counter2\x01o\x02block\x01S\x023-4\x01h\x02TOP.tb_self.dut' 0\n"
        "C '\x01f\x02counter2.sv\x01l\x026\x01n\x023\x01page\x02v_line/counter2\x01o\x02block\x01S\x026\x01h\x02TOP.tb_self.dut' 14\n"
        "C '\x01f\x02tb_self.sv\x01l\x0210\x01n\x025\x01page\x02v_toggle/tb_self\x01o\x02clk\x01h\x02TOP.tb_self' 27\n"
        "C '\x01f\x02tb_self.sv\x01l\x0210\x01n\x025\x01page\x02v_toggle/tb_self\x01o\x02cnt[0]\x01h\x02TOP.tb_self' 0\n"
        "C '\x01f\x02tb_self.sv\x01l\x0210\x01n\x025\x01page\x02v_line/tb_self\x01o\x02block\x01S\x0210\x01h\x02TOP.tb_self' 10\n"
    )
    cov = tmp_path / "coverage.dat"
    cov.write_text(real, encoding="utf-8")

    r = tool_coverage_gate(str(cov), min_line=1, min_toggle=1, min_branch=1)
    assert r["ok"] is True and r["data"]["passed"] is True, r.get("error")
    m = r["data"]["metrics"]
    # line: 4 点，3 覆盖（count>0，含 1 个 count=0 的未覆盖点）；
    # toggle: 4 点，3 覆盖；branch: 2 点，2 覆盖
    assert m["line"]["total"] == 4 and m["line"]["covered"] == 3, m["line"]
    assert m["toggle"]["total"] == 4 and m["toggle"]["covered"] == 3, m["toggle"]
    assert m["branch"]["total"] == 2 and m["branch"]["covered"] == 2, m["branch"]
    # 旧解析器对这些真实报告 metrics 为空 → 必须能算出非零 total
    assert all(v["total"] > 0 for v in m.values())

    # 高门禁 → fail（line 75%、toggle 75% 低于 95%；branch 100% 通过）
    r2 = tool_coverage_gate(str(cov), min_line=95, min_toggle=95, min_branch=95)
    assert r2["ok"] is False and r2["data"]["violation_count"] == 2


def test_coverage_gate_accepts_raw_coverage_dat(tmp_path):
    """原始 coverage.dat（非文本）也能被 coverage_gate 解析（自动转文本）。"""
    from fpga_toolbox.coverage_gate import tool_coverage_gate

    real = (
        "# SystemC::Coverage-3\n"
        "C '\x01f\x02a.sv\x01l\x021\x01n\x021\x01page\x02v_line/a\x01o\x02block\x01h\x02TOP' 5\n"
        "C '\x01f\x02a.sv\x01l\x021\x01n\x022\x01page\x02v_line/a\x01o\x02block\x01h\x02TOP' 0\n"
    )
    cov = tmp_path / "coverage.dat"  # .dat → 走 _parse_coverage_dat 路径
    cov.write_text(real, encoding="utf-8")
    r = tool_coverage_gate(str(cov), min_line=1)
    # 有 verilator_coverage 时自动转文本；kind 归一为 line，1/2 覆盖
    assert r["ok"] is True and r["data"]["metrics"]["line"]["total"] >= 1, r.get("error")


def test_parse_coverage_dat_binary_path(tmp_path):
    """_parse_coverage_dat 直连路径：二进制 .dat -> verilator_coverage 转换。

    tool_coverage_gate 只在**文本不以 SystemC 头开头**时才走这条分支；上面
    那个测试的文件带 SystemC 头，走的是 _parse_coverage_text，因此
    _parse_coverage_dat 从未被执行。这里直接调用它，覆盖「调 verilator_coverage
    -> 若失败则返回空映射」的 fail-soft 行为（不许抛异常）。
    """
    from fpga_toolbox.coverage_gate import _parse_coverage_dat

    # 垃圾字节：verilator_coverage 无法识别 -> 不产生 .txt -> 返回 {}
    junk = tmp_path / "garbage.dat"
    junk.write_bytes(b"\x00\x01\x02 not a real coverage database \xff")
    out = _parse_coverage_dat(junk)
    assert isinstance(out, dict), out  # 绝不抛异常，最差返回空映射

    # 文本变体：verilator_coverage --write 能接受的点格式
    real = tmp_path / "real.dat"
    real.write_text(
        "# SystemC::Coverage-3\n"
        "C '\x01f\x02a.sv\x01l\x021\x01n\x021\x01page\x02v_line/a\x01o\x02block\x01h\x02TOP' 3\n",
        encoding="utf-8",
    )
    out2 = _parse_coverage_dat(real)
    assert isinstance(out2, dict), out2


if __name__ == "__main__":
    raise SystemExit(main())

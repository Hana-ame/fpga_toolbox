#!/usr/bin/env python3
"""Targeted regression tests for all 13 review items recorded in changelog/183."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.emitters.multi_port import (  # noqa: E402
    compare_transactions,
    parse_harness_transactions,
    plan_harness,
    render_harness,
    tool_compare_harness_transactions,
    tool_emit_harness,
)
from fpga_toolbox.iface_extractor import tool_extract_interfaces  # noqa: E402
from fpga_toolbox.project_context import ProjectContext  # noqa: E402
from fpga_toolbox.registry import call_tool  # noqa: E402
from fpga_toolbox.repo_indexer import tool_index_repo  # noqa: E402
from fpga_toolbox.trace_replay import (  # noqa: E402
    compare_replay_observed,
    find_multi_clock_edges,
    parse_replay_observed,
    parse_vcd_traces,
    render_replay_driver,
    tool_trace_replay,
    write_streaming_vectors,
)
from fpga_toolbox.vendor_stub import StubModule, StubPort  # noqa: E402


def test_1_1_emit_harness_dep_closure_incdir_and_vhdl() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / ".git").mkdir()
        (root / "inc").mkdir()
        (root / "rtl").mkdir()
        (root / "inc" / "defs.svh").write_text("`define DW 16\n", encoding="utf-8")
        (root / "rtl" / "leaf.sv").write_text(
            "module leaf(input logic clk, input logic [15:0] a, output logic [15:0] y);\n"
            "  assign y = a;\nendmodule\n",
            encoding="utf-8",
        )
        (root / "rtl" / "vhdl_ip.vhd").write_text(
            "entity vhdl_ip is\n  port (clk : in std_logic; d : in std_logic_vector(7 downto 0));\nend entity;\n",
            encoding="utf-8",
        )
        top = root / "rtl" / "top_seg.sv"
        top.write_text(
            '`include "defs.svh"\n'
            "module top_seg(\n"
            "  input logic clk, input logic rst_n,\n"
            "  input logic in_valid, output logic in_ready, input logic [15:0] in_data,\n"
            "  output logic out_valid, input logic out_ready, output logic [15:0] out_data\n"
            ");\n"
            "  leaf u_leaf(.clk(clk), .a(in_data), .y(out_data));\n"
            "  vhdl_ip u_vhd(.clk(clk), .d(in_data[7:0]));\n"
            "  assign in_ready = out_ready; assign out_valid = in_valid;\n"
            "endmodule\n",
            encoding="utf-8",
        )
        fl = root / "proj.f"
        fl.write_text("+incdir+inc\n+define+SIM_MODE=1\nrtl/leaf.sv\nrtl/top_seg.sv\n", encoding="utf-8")
        res = tool_emit_harness(
            str(top), str(root / "out"), filelist=str(fl),
            include_deps=True, project_root=str(root),
        )
        assert res["ok"], res
        d = res["data"]
        script = Path(d["artifacts"]["sim_script"]).read_text(encoding="utf-8")
        assert "-I" in script and "inc" in script, script
        # 断言**行为**（宏名与值都进命令行），不要钉死拼写。
        # 早先这里写 `"-DSIM_MODE=1" in script` —— 而我们随后给 define flag
        # 加了引号（`-D"SIM_MODE=1"`）来堵 shell 注入，于是这条断言把一个
        # **安全修复**判成了回归。拼写是实现细节，行为才是契约。
        assert "SIM_MODE=1" in script, script
        assert "-DSIM_MODE=1" in script or '-D"SIM_MODE=1"' in script, script
        assert "leaf.sv" in script, script
        assert "defs.svh" not in script.split("\n")[-3], "header must not be passed as compile unit"
        assert d["vhdl_deps"], "VHDL dependency should be reported"
        assert any("VHDL" in diag["message"] for diag in res["diagnostics"]), res["diagnostics"]


def test_1_2_and_1_5_index_repo_context_and_persistent_cache() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "inc").mkdir()
        f1 = root / "mod_a.sv"
        f1.write_text("module mod_a(input logic clk, input logic d, output logic q); assign q = d; endmodule\n", encoding="utf-8")
        fl = root / "proj.f"
        fl.write_text("+define+FPGA_BUILD=1\n+incdir+inc\nmod_a.sv\n", encoding="utf-8")
        cache_p = root / "custom_cache.json"

        r1 = tool_index_repo(
            str(root), filelist=str(fl), defines=["EXTRA_DEF"], inc_dirs=[str(root / "inc")],
            use_cache=True, cache_path=str(cache_p),
        )
        assert r1["ok"], r1
        assert r1["data"]["cache_hit"] is False
        assert "FPGA_BUILD=1" in r1["data"]["project_context"]["defines"]
        assert "EXTRA_DEF" in r1["data"]["project_context"]["defines"]
        assert cache_p.is_file()

        r2 = tool_index_repo(
            str(root), filelist=str(fl), defines=["EXTRA_DEF"], inc_dirs=[str(root / "inc")],
            use_cache=True, cache_path=str(cache_p),
        )
        assert r2["ok"] and r2["data"]["cache_hit"] is True

        # Modify file -> cache invalidates automatically
        f1.write_text("module mod_a(input logic clk, input logic d, output logic q); assign q = ~d; endmodule\n", encoding="utf-8")
        r3 = tool_index_repo(
            str(root), filelist=str(fl), defines=["EXTRA_DEF"], inc_dirs=[str(root / "inc")],
            use_cache=True, cache_path=str(cache_p),
        )
        assert r3["ok"] and r3["data"]["cache_hit"] is False


def test_1_3_vendor_stub_behavioral_templates() -> None:
    pll = StubModule(
        name="MMCME2_BASE",
        ports=[StubPort("CLKIN1", "input", 1), StubPort("CLKOUT0", "output", 1), StubPort("LOCKED", "output", 1)],
        source="top.sv",
    )
    assert pll.detect_primitive_kind() == "pll"
    v_beh = pll.to_verilog(behavioral=True)
    assert "BEHAVIORAL STUB (PLL)" in v_beh
    assert "assign LOCKED = 1'b1;" in v_beh
    assert "assign CLKOUT0 = CLKIN1;" in v_beh
    assert "assign LOCKED = 1'b1;" not in pll.to_verilog(behavioral=False)

    fifo = StubModule(
        name="xpm_fifo_sync",
        ports=[
            StubPort("wr_clk", "input", 1), StubPort("wr_en", "input", 1), StubPort("rd_en", "input", 1),
            StubPort("din", "input", 32), StubPort("dout", "output", 32),
            StubPort("full", "output", 1), StubPort("empty", "output", 1),
        ],
        source="top.sv",
    )
    vf = fifo.to_verilog(behavioral=True)
    assert "BEHAVIORAL STUB (FIFO)" in vf and "_mem[_wptr[3:0]]" in vf

    bram = StubModule(
        name="blk_mem_gen_0",
        ports=[
            StubPort("clka", "input", 1), StubPort("wea", "input", 1),
            StubPort("addra", "input", 8), StubPort("dina", "input", 32), StubPort("douta", "output", 32),
        ],
        source="top.sv",
    )
    vb = bram.to_verilog(behavioral=True)
    assert "BEHAVIORAL STUB (BRAM)" in vb and "_mem[addra[7:0]]" in vb


def test_1_4_project_context_build_systems() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "inc").mkdir()
        rtl = root / "dut.sv"
        rtl.write_text("module dut; endmodule\n", encoding="utf-8")

        xpr = root / "demo.xpr"
        xpr.write_text(
            '<Project><FileSets><FileSet Name="sources_1">'
            '<File Path="$PPRDIR/dut.sv"/>'
            '<Config><Option Name="IncludeDirs" Val="$PPRDIR/inc"/>'
            '<Option Name="VerilogDefines" Val="VIVADO_SYNTH=1"/></Config>'
            '</FileSet></FileSets></Project>\n',
            encoding="utf-8",
        )
        cx = ProjectContext.from_filelist(xpr)
        assert [p.name for p in cx.rtl_files] == ["dut.sv"]
        assert "VIVADO_SYNTH=1" in cx.defines
        assert [d.name for d in cx.include_dirs] == ["inc"]

        bd = root / "sys.bd"
        bd.write_text(json.dumps({"design": {"components": {"axi_dma_0": {"vlnv": "xilinx.com:ip:axi_dma:7.1"}}}}), encoding="utf-8")
        cb = ProjectContext.from_filelist(bd)
        assert any("axi_dma_0" in w for w in cb.warnings)

        qsf = root / "demo.qsf"
        qsf.write_text(
            'set_global_assignment -name SYSTEMVERILOG_FILE dut.sv\n'
            'set_global_assignment -name SEARCH_PATH inc\n'
            'set_global_assignment -name VERILOG_MACRO "QUARTUS_DEF=1"\n',
            encoding="utf-8",
        )
        cq = ProjectContext.from_filelist(qsf)
        assert [p.name for p in cq.rtl_files] == ["dut.sv"]
        assert "QUARTUS_DEF=1" in cq.defines

        core = root / "demo.core"
        core.write_text(
            "CAPI=2:\nname: demo:rtl:dut:1.0\nfilesets:\n  rtl:\n    files:\n"
            "      - dut.sv\n      - inc/defs.svh: {is_include_file: true}\n",
            encoding="utf-8",
        )
        cc = ProjectContext.from_filelist(core)
        assert [p.name for p in cc.rtl_files] == ["dut.sv"]
        assert [d.name for d in cc.include_dirs] == ["inc"]


def test_2_1_param_override_propagation() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rtl = root / "param_pipe.sv"
        rtl.write_text(
            "module param_pipe #(parameter int DATA_W = 8) (\n"
            "  input logic clk, input logic rst_n,\n"
            "  input logic s_axis_tvalid, output logic s_axis_tready, input logic [DATA_W-1:0] s_axis_tdata\n"
            ");\n  assign s_axis_tready = 1'b1;\nendmodule\n",
            encoding="utf-8",
        )
        ex = tool_extract_interfaces(str(rtl), param_overrides={"DATA_W": 64})
        assert ex["ok"], ex
        mod = ex["data"]["modules"][0]
        pw = {p["name"]: p["width"] for p in mod["ports"]}
        assert pw["s_axis_tdata"] == 64, pw

        eh = tool_emit_harness(str(rtl), str(root / "out"), include_deps=False, param_overrides={"DATA_W": 64})
        assert eh["ok"], eh
        sv = Path(eh["data"]["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        assert ".DATA_W(64)" in sv and "logic [63:0] h_s_axis_tdata;" in sv, sv


def test_2_2_2_3_2_4_3_1_3_3_multi_port_harness_fixes() -> None:
    # 2.2 clock_domains + 2.3 Master DUT (m_axis & m_apb) + 2.4 struct_ports + 3.1 JSON quoting & handshake + 3.3 phases
    mod = {
        "module_name": "seg_master",
        "clocks": [{"port": "clk_cfg"}, {"port": "clk_data"}],
        "resets": [{"port": "rst_n", "active_low": True}],
        "ports": [
            {"name": "clk_cfg", "direction": "input", "width": 1},
            {"name": "clk_data", "direction": "input", "width": 1},
            {"name": "rst_n", "direction": "input", "width": 1},
            {"name": "m_axis_tvalid", "direction": "output", "width": 1},
            {"name": "m_axis_tready", "direction": "input", "width": 1},
            {"name": "m_axis_tdata", "direction": "output", "width": 32},
            {"name": "m_psel", "direction": "output", "width": 1},
            {"name": "m_penable", "direction": "output", "width": 1},
            {"name": "m_pready", "direction": "input", "width": 1},
            {"name": "m_prdata", "direction": "input", "width": 32},
            {"name": "req_pkt", "direction": "input", "width": 0},
        ],
        "interfaces": [
            {
                "protocol": "axi4_stream",
                "group_prefix": "m_axis",
                "port_map": {"tvalid": "m_axis_tvalid", "tready": "m_axis_tready", "tdata": "m_axis_tdata"},
            },
            {
                "protocol": "apb",
                "group_prefix": "m_apb",
                "port_map": {"psel": "m_psel", "penable": "m_penable", "pready": "m_pready", "prdata": "m_prdata"},
            },
        ],
        "struct_ports": {
            "req_pkt": {"struct_type": "types_pkg::req_t", "direction": "input", "total_width": 48, "fields": []},
        },
        "clock_domains": {
            "m_axis_tvalid": {"domain": "clk_data"},
            "m_axis_tready": {"domain": "clk_data"},
            "m_axis_tdata": {"domain": "clk_data"},
            "m_psel": {"domain": "clk_cfg"},
            "m_penable": {"domain": "clk_cfg"},
        },
    }
    plan = plan_harness(
        mod,
        phases=[
            {"name": "config", "interfaces": ["apb:m_apb"], "parallel": False, "wait_cycles": 2},
            {"name": "stream", "interfaces": ["axi4_stream:m_axis"], "parallel": True},
        ],
    )
    src, _ = render_harness(plan)
    # 2.2: m_axis uses clk_data, m_apb uses clk_cfg
    assert "always @(posedge clk_data)" in src, src
    assert "always @(posedge clk_cfg)" in src, src
    # 2.3: DUT is Master -> harness must NOT drive m_axis_tvalid or m_psel; drives m_axis_tready / m_pready
    assert "h_m_axis_tvalid <=" not in src, src
    assert "h_m_psel <=" not in src, src
    assert "h_m_axis_tready <= 1'b1;" in src, src
    assert "h_m_pready <= 1'b1;" in src, src
    # 2.4: struct_ports width preserved as 48 bits
    assert "logic [47:0] h_req_pkt;  // packed struct types_pkg::req_t (48b)" in src, src
    # 3.1: quoted hex data and full handshake condition
    assert '\\"data\\":\\"%0h\\"' in src, src
    assert "(h_m_axis_tvalid === 1'b1) && (h_m_axis_tready === 1'b1)" in src, src
    assert "(h_m_psel === 1'b1) && (h_m_penable === 1'b1) && (h_m_pready === 1'b1)" in src, src
    # 3.3: declarative phases emitted in order
    assert "// Phase 0: config" in src and "// Phase 1: stream" in src, src
    assert src.index("// Phase 0: config") < src.index("// Phase 1: stream")

    # 3.1 parser handles quoted hex a-f and x/z without dropping!
    log = (
        'HARNESS_TXN {"iface":"axi4_stream:m_axis","data":"deadbeef","edge":1}\n'
        'HARNESS_TXN {"iface":"axi4_stream:m_axis","data":"00xx","edge":2}\n'
    )
    txns = parse_harness_transactions(log)
    assert len(txns) == 2, txns
    assert txns[0]["data"] == 0xDEADBEEF and txns[0]["data_hex"] == "deadbeef"
    assert txns[1]["has_unknown"] is True and txns[1]["data"] == "00xx"
    cmp = compare_transactions(txns[:1], [{"iface": "axi4_stream:m_axis", "data": "0xdeadbeef"}])
    assert cmp["ok"] is True, cmp


def test_2_5_mcp_tool_compare_harness_transactions() -> None:
    log = 'HARNESS_TXN {"iface":"s0","data":"1a2b","edge":1}\n'
    r1 = call_tool("compare_harness_transactions", {"actual_log": log})
    assert r1["ok"] and r1["data"]["parsed_count"] == 1 and r1["data"]["compared"] is False
    r2 = call_tool("compare_harness_transactions", {
        "actual_log": log,
        "expected_txns": [{"iface": "s0", "data": 0x1A2B}],
    })
    assert r2["ok"] and r2["data"]["ok"] is True and r2["data"]["matched"] == 1
    r3 = tool_compare_harness_transactions()
    assert r3["ok"] is False


def test_3_2_trace_replay_nba_export_pause_streaming_multiclock_fst() -> None:
    rec = {
        "schema": "ftb.trace.v1",
        "scope": "tb.u_dut",
        "clock_edges": [5, 15, 25],
        "edge_count": 3,
        "signals": {
            "in_valid": {"dir": "input", "width": 1, "values": ["1", "1", "0"]},
            "in_data": {"dir": "input", "width": 8, "values": ["00001010", "00010100", "00000000"]},
            "out_ready": {"dir": "input", "width": 1, "values": ["1", "1", "1"]},
            "in_ready": {"dir": "output", "width": 1, "values": ["1", "1", "1"]},
            "out_data": {"dir": "output", "width": 8, "values": ["00001010", "00010100", "00000000"]},
        },
    }
    # NBA <= + TRACE_OBSERVED export + pause_signal + param_overrides + extra_clocks
    sv = render_replay_driver(
        rec, dut_module="pipe_dut", clk_port="clk",
        backpressure={"signal": "out_ready", "probability": 0.5, "seed": 42},
        param_overrides={"W": 8},
        pause_signal="in_ready",
        extra_clocks=["clk_b"],
    )
    assert ".W(8)" in sv
    assert "always #7 clk_b = ~clk_b;" in sv
    assert "out_ready <= bp_active ? 1'b0 : 1'b1;" in sv
    assert "in_data <= 8'b00001010;" in sv
    assert "if ((in_ready_cur === 1'b1)) begin" in sv
    assert "TRACE_OBSERVED" in sv

    # Streaming $fscanf mode + vector file
    with tempfile.TemporaryDirectory() as td:
        vec_p = write_streaming_vectors(rec, Path(td) / "vecs.vec", clk_port="clk", skip_signal="out_ready")
        lines = vec_p.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3 and lines[0] == "00001010 1", lines
        sv_stream = render_replay_driver(rec, dut_module="pipe_dut", streaming=True, vector_file="vecs.vec")
        assert '$fopen("vecs.vec", "r")' in sv_stream and "$fscanf(_vec_fd" in sv_stream

        # FST without fst2vcd gives clear diagnostic
        fst = Path(td) / "sim.fst"
        fst.write_bytes(b"fakefst")
        cap, err = parse_vcd_traces(fst)
        assert cap is None and "fst2vcd" in (err or "")

        # Multi-clock edges via VCD
        vcd = Path(td) / "multi.vcd"
        vcd.write_text(
            "$timescale 1ns $end\n"
            "$scope module tb $end\n"
            "$var wire 1 ! clk $end\n"
            "$var wire 1 @ clk_b $end\n"
            "$var wire 1 # din $end\n"
            "$var wire 1 $ dout $end\n"
            "$upscope $end\n$enddefinitions $end\n"
            "#0\n0!\n0@\n0#\n0$\n"
            "#5\n1!\n1#\n"
            "#7\n1@\n1$\n"
            "#10\n0!\n"
            "#14\n0@\n"
            "#15\n1!\n"
            "#21\n1@\n",
            encoding="utf-8",
        )
        c2, e2 = parse_vcd_traces(vcd, scope="tb")
        assert e2 is None and c2 is not None
        mc = find_multi_clock_edges(c2, ["clk", "clk_b"])
        assert mc["clk"] == [5, 15] and mc["clk_b"] == [7, 21], mc
        r_tr = tool_trace_replay(
            waveform_path=str(vcd), scope="tb", inputs=["clk", "din"], outputs=["dout"],
            clock="clk", clocks=["clk", "clk_b"],
            out_driver=str(Path(td) / "drv.sv"), streaming=True, param_overrides={"W": 1},
        )
        assert r_tr["ok"], r_tr
        assert r_tr["data"]["multi_clock_edges"]["clk_b"] == [7, 21]

    # parse_replay_observed + compare_replay_observed
    obs_log = (
        'TRACE_OBSERVED {"edge":0,"sig":"out_data","val":"00001010"}\n'
        'TRACE_OBSERVED {"edge":1,"sig":"out_data","val":"00010100"}\n'
        'TRACE_OBSERVED {"edge":2,"sig":"out_data","val":"00000000"}\n'
        'TRACE_OBSERVED {"edge":0,"sig":"in_ready","val":"1"}\n'
        'TRACE_OBSERVED {"edge":1,"sig":"in_ready","val":"1"}\n'
        'TRACE_OBSERVED {"edge":2,"sig":"in_ready","val":"1"}\n'
    )
    obs = parse_replay_observed(obs_log)
    diff = compare_replay_observed(rec, obs)
    assert diff["ok"] is True and diff["mismatch_count"] == 0, diff


def main() -> int:
    # **逐个显式登记**，不要写成 `for fn in [test_a, test_b]: fn()` 的循环。
    # `scripts/check_zero_eda.py` 用正则 `^[ \t]+(test_\w+)\s*\(` 静态扫描
    # main() 里的"语句式调用"来判断有没有登记；列表 + 循环会让它扫到 0 个，
    # 直接报 "8 test(s) defined but 0 registered in main()" 并让 zero-EDA
    # job 变红。这个检查存在的理由很硬：没登记的测试既不在 CI 跑，也不计入
    # Layer 4 覆盖（等于死测试）。本仓库已经踩过三次同类（test_protocol_
    # emitter_coverage / test_multi_clock_domains / 本文件）。
    print("== test_1_1_emit_harness_dep_closure_incdir_and_vhdl ==")
    test_1_1_emit_harness_dep_closure_incdir_and_vhdl()
    print("== test_1_2_and_1_5_index_repo_context_and_persistent_cache ==")
    test_1_2_and_1_5_index_repo_context_and_persistent_cache()
    print("== test_1_3_vendor_stub_behavioral_templates ==")
    test_1_3_vendor_stub_behavioral_templates()
    print("== test_1_4_project_context_build_systems ==")
    test_1_4_project_context_build_systems()
    print("== test_2_1_param_override_propagation ==")
    test_2_1_param_override_propagation()
    print("== test_2_2_2_3_2_4_3_1_3_3_multi_port_harness_fixes ==")
    test_2_2_2_3_2_4_3_1_3_3_multi_port_harness_fixes()
    print("== test_2_5_mcp_tool_compare_harness_transactions ==")
    test_2_5_mcp_tool_compare_harness_transactions()
    print("== test_3_2_trace_replay_nba_export_pause_streaming_multiclock_fst ==")
    test_3_2_trace_replay_nba_export_pause_streaming_multiclock_fst()
    print("ALL test_review_183_fixes.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

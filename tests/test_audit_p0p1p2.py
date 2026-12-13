"""审计 P0/P1/P2 缺陷修复的集中回归测试。

每条对应一个**实测复现过**的缺陷，修复后必须保持：
- P0-1 copy_sandbox 父目录/marker 符号链接逃逸写
- P0-2 MCP 畸形 notifications/cancelled 杀死服务
- P0-3 trace_replay zero_checked UnboundLocalError / 多信号覆盖
- P0-4 lexer 裸宏替换破坏同名参数/端口
- P1-5 MCP resources/list 混入模板 + 缺 templates/list + 非法 URI 静默接受
- P1-6 10 个子包直接运行入口失效
- P1-7 cocotb TESTS=<suite> GNU make 变量注入面 + 自定义 Makefile 名
- P1-8 registry 大整数 OverflowError 绕过 err_result
- P2-9 tb_emitter 文件名 $ 换行绕过 + apb_slave_model 写盘时机
- P2-10 waveform_scan VCD 正则遗漏大写 B/R 与实数
"""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# ---------------------------------------------------------------------------
# P0-1：copy_sandbox 目标侧符号链接逃逸
# ---------------------------------------------------------------------------
def test_p01_sandbox_parent_and_marker_symlink_escape_blocked() -> None:
    from fpga_toolbox.sandbox_copier import MARKER_NAME, tool_copy_sandbox

    base = Path(tempfile.mkdtemp())
    proj = base / "proj"
    (proj / "sub").mkdir(parents=True)
    (proj / "sub" / "a.sv").write_text("module a(); endmodule\n")

    # 场景 A：父目录符号链接逃逸（clean=False）
    sb = base / "sb"
    (sb / "sub").mkdir(parents=True)
    outside = base / "outside"
    outside.mkdir()
    (outside / "a.sv").write_text("ORIGINAL-OUTSIDE\n")
    (sb / "sub").rmdir()
    (sb / "sub").symlink_to("../outside", target_is_directory=True)
    r = tool_copy_sandbox(str(proj), ["sub/a.sv"], str(sb), clean=False)
    assert r["ok"] is False, f"父目录符号链接逃逸必须被拒绝: {r}"
    assert "ORIGINAL" in (outside / "a.sv").read_text(), "沙箱外文件被覆盖"

    # 场景 B：marker 符号链接逃逸
    sb2 = base / "sb2"
    sb2.mkdir()
    victim = base / "victim.txt"
    victim.write_text("VICTIM-ORIGINAL\n")
    (sb2 / MARKER_NAME).symlink_to(victim)
    r2 = tool_copy_sandbox(str(proj), ["sub/a.sv"], str(sb2), clean=False)
    assert r2["ok"] is False, f"marker 符号链接逃逸必须被拒绝: {r2}"
    assert "VICTIM" in victim.read_text(), "外部文件被 marker 覆写"

    # 正常复制（无符号链接）仍工作
    sb3 = base / "sb3"
    sb3.mkdir()
    r3 = tool_copy_sandbox(str(proj), ["sub/a.sv"], str(sb3), clean=False)
    assert r3["ok"] is True and r3["data"]["file_count"] == 1
    print("  P0-1 ok")


# ---------------------------------------------------------------------------
# P0-2：MCP 畸形 cancel 不杀服务
# ---------------------------------------------------------------------------
def test_p02_mcp_malformed_cancel_does_not_kill_server() -> None:
    from fpga_toolbox import mcp_server as m

    for bad in ([], {}, True, 3.5, [1, 2], {"a": 1}):
        srv = m.McpServer()
        resp = srv.handle({"jsonrpc": "2.0", "method": "notifications/cancelled",
                           "params": {"requestId": bad}})
        assert resp is None, f"通知应返回 None，得到 {resp}"

    # serve() 端到端：坏消息后 server 继续服务
    stdin = io.StringIO(
        '{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":[]}}\n'
        '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
    )
    out = io.StringIO()
    rc = m.serve(stdin=stdin, stdout=out)
    assert rc == 0
    frames = [frame for frame in out.getvalue().splitlines() if frame.strip()]
    assert any('"id": 1' in frame and "result" in frame for frame in frames), frames
    print("  P0-2 ok")


# ---------------------------------------------------------------------------
# P0-3：trace_replay zero_checked
# ---------------------------------------------------------------------------
def test_p03_trace_replay_zero_checked() -> None:
    from fpga_toolbox.report.trace_replay import compare_replay_observed

    # 无 output 信号：不再抛 UnboundLocalError
    r = compare_replay_observed(
        {"signals": {"clk": {"dir": "input", "width": 1, "values": ["0", "1"]}}}, {})
    assert r["ok"] is True

    # 多 output：第一个信号触发的 zero_checked 不被第二个覆盖
    rec = {"signals": {
        "dout": {"dir": "output", "width": 8, "values": ["00000001"]},
        "cnt": {"dir": "output", "width": 4, "values": ["0000", "0001"]},
    }}
    r2 = compare_replay_observed(rec, {"dout": [], "cnt": ["0000", "0001"]})
    sigs = [m.get("signal") for m in r2.get("mismatches", [])]
    assert "<zero-checked>" in sigs, sigs

    # 全部 output 正常时不误报
    r3 = compare_replay_observed(
        {"signals": {"cnt": {"dir": "output", "width": 4, "values": ["0000", "0001"]}}},
        {"cnt": ["0000", "0001"]})
    sigs3 = [m.get("signal") for m in r3.get("mismatches", [])]
    assert "<zero-checked>" not in sigs3
    print("  P0-3 ok")


# ---------------------------------------------------------------------------
# P0-4：lexer 裸宏替换
# ---------------------------------------------------------------------------
def test_p04_lexer_bare_macro_corruption_fixed() -> None:
    from fpga_toolbox.core.lexer import preprocess
    from fpga_toolbox.core.sv_parser import parse_sv_file

    # 正文同名 parameter / 端口不被篡改
    assert "DATA_W = 16" in preprocess(
        "`define DATA_W 32\nmodule d #(parameter int DATA_W = 16)(input logic [DATA_W-1:0] x); endmodule\n")
    assert "input logic MODE" in preprocess(
        "`define MODE 1\nmodule d(input logic MODE); endmodule\n")
    # 带反引号的宏仍替换
    assert "`DATA_W-1:0" not in preprocess("`define DATA_W 32\nlogic [`DATA_W-1:0] x;\n")
    # 链式宏（值内裸引用）仍完整展开
    assert "4+1" in preprocess("`define LONGNAME 4\n`define S LONGNAME+1\nassign y = `S;\n")
    assert "9" in preprocess("`define A B\n`define B C\n`define C 9\nassign y = `A;\n")
    # 互引不死循环
    assert "assign" in preprocess("`define A B\n`define B A\nassign y = `A;\n")

    # 端到端：params 名正确、MODE 端口不丢
    src = ("`define DATA_W 32\n`define MODE 1\n"
           "module dut #(parameter int DATA_W = 16)(input logic MODE,\n"
           "  input logic [DATA_W-1:0] data_in);\nendmodule\n")
    p = Path(tempfile.mkdtemp()) / "dut.sv"
    p.write_text(src)
    mod = parse_sv_file(p, backend="builtin")[0]
    assert mod.parameters == {"DATA_W": 16}, mod.parameters
    names = [pp.name for pp in (mod.ports or [])]
    assert "MODE" in names and "data_in" in names, names
    print("  P0-4 ok")


# ---------------------------------------------------------------------------
# P1-5：MCP resource 模板协议合规
# ---------------------------------------------------------------------------
def test_p05_mcp_resource_template_protocol() -> None:
    from fpga_toolbox import mcp_server as m
    from fpga_toolbox.mcp_resources import list_resource_templates, list_resources

    # resources/list 每项都必须有 uri
    for r in list_resources():
        assert "uri" in r, f"resources/list 项缺 uri: {r}"
    # 模板经 templates/list 返回
    srv = m.McpServer()
    out = srv._dispatch("resources/templates/list", {})
    assert out.get("resourceTemplates"), out
    assert list_resource_templates()
    # 非法 search URI 返回 KeyError（转 -32602），合法的被接受
    for bad in ("fpga-toolbox://tools/search_bogus", "http://evil.com/tools/search"):
        try:
            m.read_resource(bad)
            raise AssertionError(f"{bad} 应被拒绝")
        except KeyError:
            pass
    m.read_resource("fpga-toolbox://tools/search?q=x")
    print("  P1-5 ok")


# ---------------------------------------------------------------------------
# P1-6：子包直接运行入口
# ---------------------------------------------------------------------------
def test_p06_subpackage_direct_run_entry_points() -> None:
    root = Path(__file__).resolve().parents[1]
    modules = [
        "eda/sim_runner", "report/result_normalizer", "report/visual_renderer",
        "rtl/constraint_lint", "rtl/iface_extractor", "rtl/repo_indexer",
        "validation/mutation_runner", "validation/self_auditor",
        "validation/tb_emitter", "validation/tb_linter",
    ]
    for mod in modules:
        # 每个文件的 bootstrap 必须指向 repo root + 正确子包
        src = (root / "fpga_toolbox" / f"{mod}.py").read_text()
        assert "parents[2]" in src, f"{mod} 缺 parents[2] bootstrap"
        sub = mod.split("/")[0]
        assert f'__package__ = "fpga_toolbox.{sub}"' in src, mod
        # 端到端：--help 不抛 ImportError
        r = subprocess.run(
            [sys.executable, str(root / "fpga_toolbox" / f"{mod}.py"), "--help"],
            capture_output=True, text=True, timeout=120)
        blob = r.stdout + r.stderr
        assert "attempted relative import" not in blob and "No module named" not in blob, \
            f"{mod}: {blob[:200]}"
    print("  P1-6 ok")


# ---------------------------------------------------------------------------
# P1-7：cocotb TESTS 注入面
# ---------------------------------------------------------------------------
def test_p07_cocotb_suite_injection_whitelist() -> None:
    # 端到端：恶意 suite 传给 run_sim(cocotb) 必须返回 E017 结构化错误。
    # 该校验在 env 探测**之前**，故 zero-EDA / 无 cocotb 环境同样可触发
    # （CI 的 check_diag_coverage 要求每个诊断码都有测试触达，否则报死代码）。
    from fpga_toolbox.registry import call_tool

    d = Path(tempfile.mkdtemp())
    mk = d / "Makefile"
    mk.write_text("all:\n\t@echo hi\n", encoding="utf-8")
    for bad in ("$(shell echo PWNED)", "a;rm -rf /", "x`id`", "a b"):
        r = call_tool("run_sim", {"sim_script": str(mk), "backend": "cocotb",
                                  "suite": bad})
        assert r["ok"] is False, (bad, r)
        codes = {diag.get("code") for diag in (r.get("diagnostics") or [])}
        assert "E017" in codes, f"{bad!r} 应触发 E017，得到 codes={codes}"
    # 合法 suite 不触发 E017（会继续走到 env/运行阶段，但不报 E017）
    r_ok = call_tool("run_sim", {"sim_script": str(mk), "backend": "cocotb",
                                 "suite": "normal_suite"})
    codes_ok = {diag.get("code") for diag in (r_ok.get("diagnostics") or [])}
    assert "E017" not in codes_ok, codes_ok
    print("  P1-7 ok")


# ---------------------------------------------------------------------------
# P1-8：registry 大整数
# ---------------------------------------------------------------------------
def test_p08_registry_bigint_overflow_returns_structured_error() -> None:
    from fpga_toolbox.registry import call_tool

    # 不再抛 OverflowError，走结构化信封
    r = call_tool("run_sim", {"timeout_sec": 10 ** 400})
    assert r["ok"] is False
    # seed（无边界）大整数同样不抛
    call_tool("run_sim", {"timeout_sec": 30, "seed": 10 ** 400})
    # 正常边界仍拒绝越界
    r2 = call_tool("run_sim", {"timeout_sec": 0})
    assert r2["ok"] is False and ">= 1" in str(r2.get("error"))
    print("  P1-8 ok")


# ---------------------------------------------------------------------------
# P2-9：tb_emitter 文件名换行 + 写盘时机
# ---------------------------------------------------------------------------
def test_p09_tb_emitter_filename_and_write_order() -> None:
    src = (Path(__file__).resolve().parents[1] / "fpga_toolbox"
           / "validation" / "tb_emitter.py").read_text()
    # 用 \Z 而非 $（$ 允许末尾换行绕过）
    assert "\\Z" in src
    # apb_slave_model 的写盘必须在冲突检测之后（登记 name 早于、写盘晚于检测）
    idx_register = src.index('artifacts["apb_slave_model"] = apb_model_path')
    idx_write = src.index('Path(artifacts["apb_slave_model"]).write_text')
    idx_collision = src.index("has the same name as a generated artifact")
    assert idx_register < idx_collision < idx_write, "apb_slave_model 写盘须在冲突检测后"
    print("  P2-9 ok")


# ---------------------------------------------------------------------------
# P2-10：waveform_scan VCD 正则
# ---------------------------------------------------------------------------
def test_p10_waveform_scan_vector_regex() -> None:
    from fpga_toolbox.report import waveform_scan as ws
    m = ws._VECTOR_CHANGE
    for line in ("b1010 #", "B1010 x!", "r3.14 #", "R1.5e3 x!",
                 "r-0.5 #", "r1.5e+3 #", "r2.5E-3 #", "h1a2f #"):
        assert m.match(line), f"{line!r} 应被识别"
    # 单 bit 标量不误吞
    assert not m.match("x #")
    assert not m.match("0 1")
    print("  P2-10 ok")


# ---------------------------------------------------------------------------
# P2-11（本轮新发现）：契约数值字段 NaN/Inf 污染 IR
# ---------------------------------------------------------------------------
def test_p11_contract_numeric_must_be_finite() -> None:
    from fpga_toolbox.core.validator import build_and_validate_ir

    base = {
        "boundary": {"module_name": "my_apb_slave", "instance_hierarchy": "top.m",
            "rtl_files": [], "parameters": {},
            "clock": {"port": "PCLK", "freq_mhz": 100.0},
            "reset": {"port": "PRESETn", "active_low": True, "sync": True},
            "apb": {"addr_w": 8, "data_w": 32, "role": "slave",
                "port_map": {"psel": "psel", "penable": "penable",
                    "pwrite": "pwrite", "paddr": "paddr",
                    "pwdata": "pwdata", "prdata": "prdata",
                    "pready": "pready", "pslverr": "pslverr"}},
            "registers": []},
        "test_plan": {"protocol_rules": {"max_resp_cycles": 16},
            "register_rules": [], "illegal_addr_rules": [],
            "quality_gates": {"min_rtl_coverage": 90.0,
                              "min_mutation_score": 80.0}},
    }
    import copy
    # 正常契约不受影响
    ir, diags = build_and_validate_ir(copy.deepcopy(base))
    assert ir is not None, diags
    assert ir.boundary.clock.freq_mhz == 100.0

    # freq_mhz 非有限值 -> E018 拒绝（不再污染 cocotb 时基）
    for bad in ("nan", "inf", "-inf", 1e309, "abc"):
        raw = copy.deepcopy(base)
        raw["boundary"]["clock"]["freq_mhz"] = bad
        ir2, d2 = build_and_validate_ir(raw)
        assert ir2 is None, f"freq_mhz={bad!r} 应被拒绝"
        assert "E018" in [x.code for x in d2], (bad, [x.code for x in d2])

    # quality_gates 阈值非有限值 -> E018 拒绝（不再让门禁恒通过）
    for key in ("min_rtl_coverage", "min_mutation_score"):
        raw = copy.deepcopy(base)
        raw["test_plan"]["quality_gates"][key] = "nan"
        ir3, d3 = build_and_validate_ir(raw)
        assert ir3 is None, key
        assert "E018" in [x.code for x in d3], (key, [x.code for x in d3])
    print("  P2-11 ok")


def main() -> int:
    test_p01_sandbox_parent_and_marker_symlink_escape_blocked()
    test_p02_mcp_malformed_cancel_does_not_kill_server()
    test_p03_trace_replay_zero_checked()
    test_p04_lexer_bare_macro_corruption_fixed()
    test_p05_mcp_resource_template_protocol()
    test_p06_subpackage_direct_run_entry_points()
    test_p07_cocotb_suite_injection_whitelist()
    test_p08_registry_bigint_overflow_returns_structured_error()
    test_p09_tb_emitter_filename_and_write_order()
    test_p10_waveform_scan_vector_regex()
    test_p11_contract_numeric_must_be_finite()
    print("\nALL AUDIT P0/P1/P2 REGRESSION TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())

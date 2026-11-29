"""Agent 控制面：eda_campaign 解析工具 + run_sim 后端分发。

这组用例全部使用**夹具日志**，不依赖任何商业 EDA（vcs / dc_shell / pt_shell）
许可证，也不依赖 Verilator —— 因为它们验证的是「拿别人跑出来的日志做解析」，
这正是无许可证机器与 Agent 场景的常态。

覆盖：
  1. 4 个新注册工具能被 registry / MCP 看到（控制面缺口回归）。
  2. parse_uvm_log：干净日志通过、UVM_FATAL / 帧数不符 / 缺字段 全部拦下。
  3. parse_dc_pt_qor：UID-423 与迷你 "No paths." 报告报 E046。
  4. aggregate_seed_medians：中位数聚合 + 非列表输入拒绝。
  5. generate_remote_run_script：注入串/危险路径拒绝，合法输入产出脚本。
  6. run_sim 后端分发：非法 backend、形态不符（Makefile vs shell）都被拒绝；
     iverilog 真实运行闭环（若装了 iverilog）。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import TOOL_REGISTRY, call_tool, list_tool_schemas  # noqa: E402

#: 一份**完整**的 UVM 汇总日志。注意门禁字段必须齐全：
#: fid_bad 缺失会被解析成 None（"不知道"），而门禁要求 fid_bad == 0，
#: 所以不完整的日志**不应该**通过 —— 这是解析器的防假通过设计。
CLEAN_UVM_LOG = (
    "UVM_INFO @ 0: reporter [RNTST] Running test case0...\n"
    "UVM_INFO : scoreboard delivered=1000 send_nums=1000 fid_bad=0 all_retry=0\n"
    # 延迟行必须用真实报告的 [C3900] NP_LAT: 前缀（解析器按该格式抽取）
    "[C3900] NP_LAT: frames=1000 min=12 avg=20 max=48\n"
    "UVM_ERROR : 0\n"
    "UVM_FATAL : 0\n"
    "PASSED: all frames delivered\n"
)

#: 真实风格的 DC QoR 报告：含 UID-423 陷阱（async_default 组在 DC 里不支持）
DC_QOR_WITH_TRAP = (
    "****************************************\n"
    "Report : timing\n"
    "Warning: UID-423 Invalid path group name 'async_default' (ignored).\n"
    + "Path group: **async_default**\n" * 40
)


def test_eda_tools_are_exposed_to_agents() -> None:
    """4 个解析工具必须同时出现在 registry 与 MCP tools/list 里。

    控制面缺口的表现是「工具函数存在、Agent 调不到」：注册表与 MCP 是两个
    独立出口，只改一个就会重现问题。
    """
    print("coverage: eda_campaign tools are exposed via registry and MCP")
    expected = {
        "parse_uvm_log", "parse_dc_pt_qor",
        "aggregate_seed_medians", "generate_remote_run_script",
    }
    assert expected <= set(TOOL_REGISTRY), sorted(expected - set(TOOL_REGISTRY))
    exposed = {t["name"] for t in list_tool_schemas()}
    assert exposed == set(TOOL_REGISTRY), (
        f"tools/list mismatch: only-registry={sorted(set(TOOL_REGISTRY) - exposed)}, "
        f"only-mcp={sorted(exposed - set(TOOL_REGISTRY))}")
    assert expected <= exposed, sorted(expected - exposed)
    # 每个工具都必须能通过 call_tool 分发（名字打错会得到 Unknown tool）
    for name in sorted(expected):
        r = call_tool(name, {"runs": []} if name == "aggregate_seed_medians"
                      else {"host": "h", "tag": "t", "local_script_name": "r.sh"}
                      if name == "generate_remote_run_script" else {})
        assert r["tool"] == name, (name, r["tool"])


def test_parse_uvm_log_fixtures() -> None:
    print("coverage: parse_uvm_log accepts clean logs and rejects bad ones")
    ok = call_tool("parse_uvm_log", {"log_text": CLEAN_UVM_LOG, "expected_frames": 1000})
    assert ok["ok"], ok.get("error")
    d = ok["data"]
    assert d["delivered"] == 1000, d
    assert d["fid_bad"] == 0 and d["uvm_error"] == 0 and d["uvm_fatal"] == 0, d
    assert d["lat_min"] == 12 and d["lat_avg"] == 20 and d["lat_max"] == 48, d

    # UVM_FATAL 必须判失败（致命错误后仿真结果不可信）
    fat = call_tool("parse_uvm_log", {"log_text": CLEAN_UVM_LOG.replace(
        "UVM_FATAL : 0", "UVM_FATAL : 2")})
    assert fat["ok"] is False, fat

    # 交付帧数与预期不符必须判失败（静默少跑是典型的假通过）
    short = call_tool("parse_uvm_log", {"log_text": CLEAN_UVM_LOG, "expected_frames": 2000})
    assert short["ok"] is False, short

    # 缺 fid_bad 字段：解析为 None，不能当成 0 通过
    partial = call_tool("parse_uvm_log", {"log_text": CLEAN_UVM_LOG.replace(
        " fid_bad=0", "")})
    assert partial["ok"] is False, "incomplete log must not pass"

    # 空输入：必须给出结构化错误（说明要 log_text 或 log_path），不是崩栈
    empty = call_tool("parse_uvm_log", {})
    assert empty["ok"] is False and "log_text" in (empty.get("error") or ""), empty

    # 文件路径输入
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "uvm.log"
        f.write_text(CLEAN_UVM_LOG, encoding="utf-8")
        byp = call_tool("parse_uvm_log", {"log_path": str(f), "expected_frames": 1000})
        assert byp["ok"], byp.get("error")
        assert byp["data"]["delivered"] == 1000, byp["data"]
        # 不存在的路径要给明确错误
        miss = call_tool("parse_uvm_log", {"log_path": str(Path(td) / "nope.log")})
        assert miss["ok"] is False and "not found" in (miss.get("error") or ""), miss


def test_parse_dc_pt_qor_trap_detection() -> None:
    print("coverage: parse_dc_pt_qor flags K-2015.06 fake-success pitfalls")
    r = call_tool("parse_dc_pt_qor", {"report_text": DC_QOR_WITH_TRAP})
    codes = {d.get("code") for d in (r.get("diagnostics") or [])}
    # UID-423（async_default 组在 DC 里不支持）必须被识别为 E046
    assert "E046" in codes, (codes, r.get("data"))
    # 迷你 "No paths." 报告同样是假成功信号
    tiny = call_tool("parse_dc_pt_qor", {"report_text": "No paths.\n"})
    tiny_codes = {d.get("code") for d in (tiny.get("diagnostics") or [])}
    assert "E046" in tiny_codes, tiny_codes
    # 空输入要结构化报错
    empty = call_tool("parse_dc_pt_qor", {})
    assert empty["ok"] is False, empty
    # 通过 report_path 读取
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "qor.rpt"
        f.write_text(DC_QOR_WITH_TRAP, encoding="utf-8")
        byp = call_tool("parse_dc_pt_qor", {"report_path": str(f)})
        assert "E046" in {d.get("code") for d in (byp.get("diagnostics") or [])}, byp


def test_aggregate_seed_medians_tool() -> None:
    print("coverage: aggregate_seed_medians tool")
    # 入参是 parse_uvm_log(...)["data"] 的**内层数据**（不是 ToolResult 信封）
    runs = [
        {"passed": True, "lat_avg": 20, "retry_rate": 0.0},
        {"passed": True, "lat_avg": 22, "retry_rate": 0.01},
        {"passed": True, "lat_avg": 24, "retry_rate": 0.02},
    ]
    r = call_tool("aggregate_seed_medians", {"runs": runs})
    assert r["ok"], r.get("error")
    d = r["data"]
    assert d["n_runs"] == 3 and d["n_passed"] == 3, d
    assert d["lat_avg_median"] == 22, d
    # 误传整条 ToolResult 信封时，必须给出**可操作**的错误而不是静默算出
    # n_passed=0（旧实现的表现）
    envelope = {"ok": True, "tool": "parse_uvm_log", "data": runs[0]}
    misleading = call_tool("aggregate_seed_medians", {"runs": [envelope]})
    assert misleading["ok"] is False, misleading
    msg = (misleading.get("error") or "").lower()
    assert "inner data" in msg or "envelope" in msg, msg
    # 非列表必须被拒绝（把 dict 当 runs 静默算错是最危险的情形）。
    # 注册层的 schema 类型校验会比工具内部更早拦住，信息也更直接
    # （"expected array, got str"），这里接受任一层给出的明确错误。
    bad = call_tool("aggregate_seed_medians", {"runs": "not-a-list"})
    assert bad["ok"] is False, bad
    msg_l = (bad.get("error") or "").lower()
    assert "list" in msg_l or "array" in msg_l, bad
    # 列表元素不是对象也要拒绝并指出下标
    bad2 = call_tool("aggregate_seed_medians", {"runs": [{"seed": 1}, "oops"]})
    assert bad2["ok"] is False and "runs[1]" in (bad2.get("error") or ""), bad2


def test_parse_vivado_qor_resources_and_timing() -> None:
    print("coverage: parse_vivado_qor 资源+时序解析（P2 FPGA 综合侧门禁）")
    util = (
        "|      CLB LUTs |  12345 | 218400 | 5.65 |\n"
        "| Slice Registers |  6789 | 436800 | 1.55 |\n"
        "| Block RAM Tile |     8 |    432 | 1.85 |\n"
        "|           DSPs |    16 |    900 | 1.78 |\n"
    )
    timing = (
        "Design Timing Summary\n"
        "    WNS(ns)      TNS(ns)  TNS(%)  Failing Endpoints\n"
        "    -------      -------  ------  -----------------\n"
        "     -0.123     -45.678     -            12\n"
        "Clock Summary\n"
        "   sys_clk   10.000     {0.000 5.000}\n"
    )
    r = call_tool("parse_vivado_qor", {"utilization_text": util, "timing_text": timing})
    assert r["ok"], r.get("error")
    d = r["data"]
    # 资源取 Used 列（第 2 个数字），不是 Available —— 否则门禁形同虚设
    assert d["resources"] == {"CLB LUTs": 12345, "Slice Registers": 6789,
                              "Block RAM Tile": 8, "DSPs": 16}, d["resources"]
    assert d["wns"] == -0.123, d["wns"]
    assert d["tns"] == -45.678, d["tns"]
    assert d["failing_endpoints"] == 12, d["failing_endpoints"]
    # Fmax 从 period+|WNS| 推。ns -> GHz 是 1/period（1 ns 周期 = 1 GHz），
    # 所以 1/(10+0.123) ≈ 0.09878 GHz。**旧断言写的是 98.78 GHz —— 差了 1000 倍**，
    # 等于把 bug 当成规格锁死；那种断言让 min_fmax_ghz 门禁永远骗过。
    assert d["fmax_ghz"] is not None and abs(d["fmax_ghz"] - 0.09878) < 1e-4, d["fmax_ghz"]
    assert d["timing_clean"] is False  # WNS<0

    # 只给 utilization（时序指标为 None，不假通过）
    r2 = call_tool("parse_vivado_qor", {"utilization_text": util})
    assert r2["ok"] and r2["data"]["wns"] is None and r2["data"]["fmax_ghz"] is None, r2

    # 都空 -> fail-closed（绝不隐式通过）
    r3 = call_tool("parse_vivado_qor", {})
    assert r3["ok"] is False, r3

    # 通过 path 读取
    with tempfile.TemporaryDirectory() as td:
        uf = Path(td) / "util.rpt"
        tf = Path(td) / "timing.rpt"
        uf.write_text(util, encoding="utf-8")
        tf.write_text(timing, encoding="utf-8")
        byp = call_tool("parse_vivado_qor", {
            "utilization_path": str(uf), "timing_path": str(tf)})
        assert byp["ok"] and byp["data"]["wns"] == -0.123, byp


def test_parse_yosys_stat_and_nextpnr() -> None:
    print("coverage: parse_yosys_stat 开源综合侧解析（cells/wires/area + nextpnr utilisation）")
    yosys = (
        "=== design ===\n\n"
        "   Number of wires:                 1234\n"
        "   Number of wire bits:             5678\n"
        "   Number of cells:                  234\n"
        "     $_AND_                          100\n"
        "     $_DFF_P_                         80\n"
        "     $_MUX_                           54\n"
        "   Chip area for module '\\\\design': 12345.678\n"
    )
    r = call_tool("parse_yosys_stat", {"stat_text": yosys})
    assert r["ok"], r.get("error")
    d = r["data"]
    assert d["number_of_cells"] == 234, d["number_of_cells"]
    assert d["number_of_wires"] == 1234, d["number_of_wires"]
    assert d["number_of_wire_bits"] == 5678, d["number_of_wire_bits"]
    assert d["chip_area"] == 12345.678, d["chip_area"]
    assert d["cell_types"] == {"$_AND_": 100, "$_DFF_P_": 80, "$_MUX_": 54}, d["cell_types"]

    # nextpnr utilisation：取 used/available 两列（门禁要算占用率）
    nxt = (
        "Device utilisation:\n"
        "   SLICE   1234/ 218400\n"
        "   LUT4    1000/ 218400\n"
        "   DSP     16/   900\n"
    )
    r2 = call_tool("parse_yosys_stat", {"nextpnr_text": nxt})
    u = r2["data"]["nextpnr_utilization"]
    assert u["SLICE"] == {"used": 1234, "available": 218400}, u.get("SLICE")
    assert u["DSP"] == {"used": 16, "available": 900}, u.get("DSP")

    # 都空 -> fail-closed（绝不隐式通过）
    r3 = call_tool("parse_yosys_stat", {})
    assert r3["ok"] is False, r3


def test_parse_yosys_lint_gate() -> None:
    """P2: parse_yosys_lint 拦截推断 latch 与组合环（综合侧 Lint 门禁）。

    仿真通过 ≠ 综合干净：组合逻辑缺 else 分支会推断出锁存器，综合后行为不确定、
    不可时序收敛，但前端仿真可能碰巧 PASS。fail-closed：发现任一隐患即 ok=False。
    """
    print("coverage: parse_yosys_lint 综合 lint 门禁（latch + comb loop）")
    # 真实 Yosys 0.33 日志（推断 latch）：stat 里有 $dlatch cell
    latch_log = (
        "  Latch inferred for signal `\\latchy.\\q' from process "
        "`\\latchy.$proc$1': $auto$proc_dlatch.cc:427:proc_dlatch$15\n"
        "   Number of cells:                  1\n"
        "     $dlatch                         1\n"
    )
    r = call_tool("parse_yosys_lint", {"log_text": latch_log})
    assert r["ok"] is False, r  # fail-closed：有 latch 必失败
    d = r["data"]
    assert d["latch_signals"] == ["\\latchy.\\q"], d["latch_signals"]
    assert d["dlatch_cells"] == 1, d["dlatch_cells"]
    codes = {x.get("code") for x in (r.get("diagnostics") or [])}
    assert "E070" in codes, codes

    # 组合环 -> E071
    loop_log = "Found a combinational loop in module `comb'.\n"
    r2 = call_tool("parse_yosys_lint", {"log_text": loop_log})
    d2 = r2["data"]
    assert r2["ok"] is False and d2["comb_loops"], d2
    codes2 = {x.get("code") for x in (r2.get("diagnostics") or [])}
    assert "E071" in codes2, codes2

    # 干净设计 -> ok=True
    clean_log = "   Number of cells:                  4\n     $_AND_        4\n"
    r3 = call_tool("parse_yosys_lint", {"log_text": clean_log})
    assert r3["ok"] is True and r3["data"]["synth_clean"] is True, r3

    # 空 -> fail-closed 拒绝（绝不隐式通过）
    r4 = call_tool("parse_yosys_lint", {})
    assert r4["ok"] is False, r4


def test_generate_remote_run_script_tool() -> None:
    print("coverage: generate_remote_run_script tool")
    ok = call_tool("generate_remote_run_script", {
        "host": "user@host1", "tag": "run01", "local_script_name": "run.sh"})
    assert ok["ok"], ok.get("error")
    d = ok["data"]
    assert d["script"].startswith("#!") or "#!/" in d["script"], d["script"][:60]
    assert d["bytes"] > 100 and len(d["sha256_prefix"]) == 16, d

    # shell 注入必须被拒（不只是"过滤"，而是拒绝生成）
    for host in ("h;rm -rf /", "h`id`", "h$(id)", "h\nrm -rf /"):
        r = call_tool("generate_remote_run_script", {
            "host": host, "tag": "t", "local_script_name": "run.sh"})
        assert r["ok"] is False, f"injection accepted: {host!r}"
        assert (r.get("diagnostics") or [{}])[0].get("code") == "E024", r

    # 纯点 tag 会让 `rm -rf $WORK` 删掉超范围目录，必须拒绝。
    # 注意 `a..b` 是**安全**的：它作为单个路径段解析成 /dev/shm/a..b，
    # 不会发生目录穿越（`..` 只有单独成段时才有语义），因此不在此列 ——
    # 过度拒绝合法 tag 同样是缺陷。
    for tag in (".", ".."):
        r = call_tool("generate_remote_run_script", {
            "host": "h", "tag": tag, "local_script_name": "run.sh"})
        assert r["ok"] is False, f"dangerous tag accepted: {tag!r}"
    safe_dots = call_tool("generate_remote_run_script", {
        "host": "h", "tag": "a..b", "local_script_name": "run.sh"})
    assert safe_dots["ok"], safe_dots.get("error")

    # 危险 remote_work_dir 同样拒绝
    for wd in ("/", "~/work/.."):
        r = call_tool("generate_remote_run_script", {
            "host": "h", "tag": "t", "local_script_name": "run.sh", "remote_work_dir": wd})
        assert r["ok"] is False, f"dangerous remote_work_dir accepted: {wd!r}"


def test_run_sim_backend_dispatch() -> None:
    """run_sim 必须按后端校验工具链，并拒绝「入口形态与后端不符」。"""
    print("coverage: run_sim backend dispatch")
    with tempfile.TemporaryDirectory() as td:
        mk = Path(td) / "Makefile"
        mk.write_text("SIM ?= verilator\nall:\n\t@echo hi\n", encoding="utf-8")
        sh = Path(td) / "run.sh"
        sh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        sh.chmod(0o755)

        # 非法 backend
        r = call_tool("run_sim", {"sim_script": str(sh), "backend": "questa"})
        assert r["ok"] is False, r

        # Makefile 交给 verilator/iverilog 后端：必须拒绝，并把用户指向 cocotb
        for be in ("verilator", "iverilog"):
            r = call_tool("run_sim", {"sim_script": str(mk), "backend": be})
            assert r["ok"] is False, (be, r)
            err = (r.get("error") or "").lower()
            assert "cocotb" in err, (be, r.get("error"))

        # shell 脚本交给 cocotb 后端：必须拒绝（make 会报 "No targets"）
        r = call_tool("run_sim", {"sim_script": str(sh), "backend": "cocotb"})
        assert r["ok"] is False, r
        assert "makefile" in (r.get("error") or "").lower(), r.get("error")

        # auto 检测：Makefile -> cocotb
        r = call_tool("run_sim", {"sim_script": str(mk), "backend": "auto"})
        # 环境里没装 cocotb 时应给 E020 说明缺什么；装了则应尝试运行。
        if not r["ok"]:
            codes = {d.get("code") for d in (r.get("diagnostics") or [])}
            assert "E020" in codes or "cocotb" in (r.get("error") or "").lower(), r


def test_run_sim_iverilog_backend_real_run() -> None:
    """iverilog 后端真实闭环（装了 iverilog 才跑）。"""
    print("coverage: run_sim iverilog backend real run")
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        print("  (skipped: iverilog not installed)")
        return
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "tb.v").write_text(
            "`timescale 1ns/1ps\n"
            "module tb;\n"
            "  logic clk = 0;\n"
            "  int errs = 0;\n"
            "  always #5 clk = ~clk;\n"
            "  initial begin\n"
            "    repeat (3) @(posedge clk);\n"
            "    if (errs == 0) begin $display(\"PASS: iverilog smoke ok\"); $finish; end\n"
            "  end\n"
            "endmodule\n", encoding="utf-8")
        (root / "run_iv.sh").write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            'iverilog -g2012 -o "$HERE/tb.vvp" "$HERE/tb.v"\n'
            'vvp "$HERE/tb.vvp"\n', encoding="utf-8")
        (root / "run_iv.sh").chmod(0o755)
        r = call_tool("run_sim", {
            "sim_script": str(root / "run_iv.sh"),
            "backend": "iverilog",
            "log_dir": str(root / "logs"),
            "timeout_sec": 120,
        })
        assert r["ok"], (r.get("error"), r.get("diagnostics"))
        tail = (r["data"].get("stdout_tail") or "")
        assert "PASS: iverilog smoke ok" in tail, tail[-400:]
        # 全量日志必须落盘（否则事后无法回溯）
        assert r["data"].get("log_files"), r["data"].keys()


def test_emit_testbench_iverilog_backend() -> None:
    """P1: emit_testbench backend=iverilog 必须产 -g2012 运行脚本。

    缺陷：emit_testbench 此前只产 Verilator 脚本（run_*.sh 里 VLT=verilator），
    run_sim backend=iverilog 无产物可跑。新加 _emit_icarus_script：产 iverilog+vvp
    脚本，**必须带 -g2012**（协议模板是 SystemVerilog，Icarus 默认 Verilog-2005
    解析会报 "Net data type requires SystemVerilog"，实测 APB 从机 emit ok=True
    但 iverilog rc!=0）。这里用 slang/iverilog 均未装时可跳过的守卫，装了才跑。
    """
    print("coverage: emit_testbench iverilog backend emits -g2012 script")
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        print("  (skipped: iverilog not installed)")
        return
    import subprocess
    with tempfile.TemporaryDirectory() as td:
        rtl = Path(td) / "dut_iv.sv"
        # 最小合法 APB4 从机（含 pstrb，否则 emit 会报缺端口）
        rtl.write_text(
            "module dut_iv(input logic pclk, input logic presetn, input logic psel,\n"
            "  input logic penable, input logic pwrite, input logic [9:0] paddr,\n"
            "  input logic [31:0] pwdata, input logic [3:0] pstrb,\n"
            "  output logic pready, output logic [31:0] prdata, output logic pslverr);\n"
            "  assign pready = 1'b1; assign prdata = pwdata; assign pslverr = 1'b0;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("emit_testbench", {
            "rtl_file": str(rtl), "out_dir": str(Path(td) / "out"),
            "protocol": "apb", "backend": "iverilog"})
        assert r["ok"], (r.get("error"), r.get("diagnostics"))
        art = (r.get("data") or {}).get("artifacts") or {}
        sh = Path(art["sim_script"])
        src = sh.read_text(encoding="utf-8")
        # 运行脚本必须用 iverilog -g2012（否则 SystemVerilog 模板编译不过）
        assert "-g2012" in src, "iverilog 脚本缺 -g2012 -> SystemVerilog 模板编译不过"
        assert "iverilog" in src and "vvp" in src, "脚本未调用 iverilog+vvp"
        # 不应残留 Verilator 变量（那说明产的是 Verilator 脚本）
        assert "VLT=" not in src, "iverilog 脚本里残留 Verilator 变量"
        # 真实执行：脚本本身能跑（APB 测试台对 stub DUT 会报功能 FAIL，但**编译必须过**，
        # 编译过才证明 -g2012 生效）
        p = subprocess.run([str(sh)], cwd=str(sh.parent), capture_output=True, text=True,
                           timeout=60)
        combined = p.stdout + p.stderr
        assert "Net data type requires SystemVerilog" not in combined, combined[-400:]


def test_emit_testbench_iverilog_full_pass() -> None:
    """P1：emit_testbench(backend=iverilog) 对**符合契约的 DUT** 能跑到全 PASS。

    补的是上一条的缺口：上一条只证明「编译过」（-g2012 生效），对 stub DUT 会报
    功能 FAIL。这里用一个**精确实现寄存器契约**的 APB4 从机，锁三件事：
      * 脚本用 iverilog -g2012 编译过（Net data type 报错即失败）；
      * vvp 跑完 8 条事务且**全部 PASS**（exit 0）；
      * 失败路径也有区分度——若故意让 DUT 读数不符，脚本非零退出。

    寄存器契约（从生成的 tb 反推，实测确认）：
      0x0000 r0     复位 0x12345678，pstrb 掩码写字节；
      0x0004 ro     复位 0xDEAD0001，写忽略（只读）；
      0x0008 w1c    复位 0xFF，写 1 清位，写 0 保持；
      >=0x10        非法地址，pslverr=1 且读 0。
    """
    print("coverage: emit_testbench iverilog 端到端全 PASS")
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        print("  (skipped: iverilog not installed)")
        return
    import subprocess
    with tempfile.TemporaryDirectory() as td:
        rtl = Path(td) / "dut_full.sv"
        # 逐字节 pstrb 掩码写 r0 / RO 忽略写 / W1C 写 1 清位 / 非法地址 pslverr
        rtl.write_text(
            "module dut_full(input logic pclk, input logic presetn, input logic psel,\n"
            "  input logic penable, input logic pwrite, input logic [9:0] paddr,\n"
            "  input logic [31:0] pwdata, input logic [3:0] pstrb,\n"
            "  output logic pready, output logic [31:0] prdata, output logic pslverr);\n"
            "  logic [31:0] r0, ro, w1c;\n"
            "  logic addr_ill;\n"
            "  assign pready = 1'b1;\n"
            "  assign addr_ill = (paddr[9:2] >= 8'd4);\n"
            "  assign pslverr = addr_ill;\n"
            "  assign prdata = addr_ill ? 32'h0 :\n"
            "                  (paddr[3:2] == 2'd0) ? r0 :\n"
            "                  (paddr[3:2] == 2'd1) ? ro : w1c;\n"
            "  always_ff @(posedge pclk or negedge presetn) begin\n"
            "    if (!presetn) begin\n"
            "      r0 <= 32'h12345678; ro <= 32'hDEAD0001; w1c <= 32'h000000FF;\n"
            "    end else if (psel && penable && pwrite && !addr_ill) begin\n"
            "      if (paddr[3:2]==2'd0) begin\n"
            "        if (pstrb[0]) r0[7:0] <= pwdata[7:0];\n"
            "        if (pstrb[1]) r0[15:8] <= pwdata[15:8];\n"
            "        if (pstrb[2]) r0[23:16] <= pwdata[23:16];\n"
            "        if (pstrb[3]) r0[31:24] <= pwdata[31:24];\n"
            "      end else if (paddr[3:2]==2'd1) begin\n"
            "        // 只读：忽略写\n"
            "      end else begin\n"
            "        w1c <= w1c & ~pwdata;\n"
            "      end\n"
            "    end\n"
            "  end\n"
            "endmodule\n", encoding="utf-8")

        r = call_tool("emit_testbench", {
            "rtl_file": str(rtl), "out_dir": str(Path(td) / "out"),
            "protocol": "apb", "backend": "iverilog"})
        assert r["ok"], (r.get("error"), r.get("diagnostics"))
        sh = Path(((r.get("data") or {}).get("artifacts") or {})["sim_script"])
        p = subprocess.run([str(sh)], cwd=str(sh.parent), capture_output=True,
                           text=True, timeout=90)
        out = p.stdout + p.stderr
        # 编译必须过（-g2012 生效）
        assert "Net data type requires SystemVerilog" not in out, out[-400:]
        # 8 条事务全部 PASS
        assert "PASS: apb all 8 checks passed" in out, out[-600:]
        assert p.returncode == 0, f"全 PASS 后脚本应 exit 0，实际 {p.returncode}"
        assert out.count("status=PASS") == 8, out[-600:]


def test_detect_cdc_distinguishes_synchronized_crossings() -> None:
    """CDC 必须区分「单级跨域采样（危险）」与「两级同步器（安全）」。

    核心价值缺陷：旧实现只报「D 来自另一时钟域」，于是
      * 单级采样（危险，需加同步器）
      * 两级同步器的第一级（正确设计）
    得到**完全相同**的告警。真实工程里同步器到处都有，告警被稀释到没有意义。

    现在沿同一时钟域的下游寄存器回溯同步链深度：
      depth==1 -> risk=HIGH + E092；depth>=2 -> synchronized=True, risk=LOW、不告警。
    """
    print("coverage: detect_cdc 区分同步器（链路深度）")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        # 1) 未同步：单级跨域采样
        unsync = Path(td) / "unsync.sv"
        unsync.write_text(
            "module m(input logic clkA, clkB, rst_n, input logic d, output logic q2);\n"
            "  logic q1;\n"
            "  always_ff @(posedge clkA or negedge rst_n) if(!rst_n) q1<=0; else q1<=d;\n"
            "  always_ff @(posedge clkB or negedge rst_n) if(!rst_n) q2<=0; else q2<=q1;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(unsync)})
        d = r["data"]
        assert d["crossing_count"] == 1, d
        assert d["unsynchronized_count"] == 1, d
        c = d["crossings"][0]
        assert c["sync_chain_depth"] == 1, c
        assert c["synchronized"] is False and c["risk"] == "HIGH", c
        assert "E092" in {x["code"] for x in r.get("diagnostics", [])}, r

        # 2) 两级同步器：必须判为安全且不告警
        sync2 = Path(td) / "sync2.sv"
        sync2.write_text(
            "module m(input logic clkA, clkB, rst_n, input logic d, output logic q2);\n"
            "  logic q1, meta;\n"
            "  always_ff @(posedge clkA or negedge rst_n) if(!rst_n) q1<=0; else q1<=d;\n"
            "  always_ff @(posedge clkB or negedge rst_n) if(!rst_n) begin meta<=0; q2<=0; end\n"
            "  else begin meta<=q1; q2<=meta; end\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("detect_cdc", {"rtl_file": str(sync2)})
        d2 = r2["data"]
        assert d2["crossing_count"] == 1, d2
        assert d2["unsynchronized_count"] == 0, d2
        c2 = d2["crossings"][0]
        assert c2["sync_chain_depth"] >= 2, c2
        assert c2["synchronized"] is True and c2["risk"] == "LOW", c2
        assert r2.get("diagnostics") == [], "已同步的跨域不应告警"

        # 3) 三级同步器同样安全
        sync3 = Path(td) / "sync3.sv"
        sync3.write_text(
            "module m(input logic clkA, clkB, rst_n, input logic d, output logic q3);\n"
            "  logic q1, s1, s2;\n"
            "  always_ff @(posedge clkA or negedge rst_n) if(!rst_n) q1<=0; else q1<=d;\n"
            "  always_ff @(posedge clkB or negedge rst_n) if(!rst_n) begin s1<=0; s2<=0; q3<=0; end\n"
            "  else begin s1<=q1; s2<=s1; q3<=s2; end\n"
            "endmodule\n", encoding="utf-8")
        r3 = call_tool("detect_cdc", {"rtl_file": str(sync3)})
        assert r3["data"]["unsynchronized_count"] == 0, r3["data"]
        assert r3["data"]["crossings"][0]["sync_chain_depth"] >= 2, r3["data"]


def test_detect_cdc_ignores_gated_clock_derived_from_same_source() -> None:
    """门控时钟 `gclk = clk & enable` 与 clk 同源，不得报 CDC 高危假阳性。

    实测缺陷：不识别派生时钟时，所有带时钟门控的设计都被报成 HIGH risk ——
    真实工程里时钟门控极其常见，这会制造大量假阳性把告警淹没。
    RTLIL 里 gclk 是 `$and` cell 的输出、clk 是一个输入。判据：派生信号的
    **主时钟源**（根源里唯一驱动过 FF CLK 的那个）与源时钟相同 -> 同源。
    注意不能拿根源集合直接比较：gclk 的根源是 {clk, enable}，永远不等于 {clk}。
    """
    print("coverage: detect_cdc 门控时钟同源识别")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        gated = Path(td) / "gated.sv"
        gated.write_text(
            "module m(input logic clk, enable, rst_n, input logic d,\n"
            "  output logic q1, q2);\n"
            "  logic gclk;\n"
            "  assign gclk = clk & enable;\n"
            "  always_ff @(posedge clk or negedge rst_n) if(!rst_n) q1<=0; else q1<=d;\n"
            "  always_ff @(posedge gclk or negedge rst_n) if(!rst_n) q2<=0; else q2<=q1;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(gated)})
        d = r["data"]
        assert d["crossing_count"] == 0, f"门控时钟不该报跨域: {d['crossings']}"
        assert d["unsynchronized_count"] == 0, d
        assert len(d.get("same_source_clock_crossings") or []) == 1, d
        assert r.get("diagnostics") == [], "同源门控不该告警"

        # 真实双时钟不能被误当作同源而不报
        real = Path(td) / "real.sv"
        real.write_text(
            "module m(input logic clkA, clkB, rst_n, input logic d, output logic q1, q2);\n"
            "  always_ff @(posedge clkA or negedge rst_n) if(!rst_n) q1<=0; else q1<=d;\n"
            "  always_ff @(posedge clkB or negedge rst_n) if(!rst_n) q2<=0; else q2<=q1;\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("detect_cdc", {"rtl_file": str(real)})
        assert r2["data"]["unsynchronized_count"] == 1, r2["data"]
        assert "E092" in {x["code"] for x in r2.get("diagnostics", [])}, r2


def test_detect_cdc_mixed_real_design() -> None:
    """混合真实设计：危险单级采样 + 安全同步器 + 门控时钟，必须各自判对。

    这是 CDC 工具的**集成验收**：同一设计里同时存在
      * 单级跨域采样（必须 HIGH + E092）
      * 两级同步器（必须 LOW + 不告警）
      * 门控时钟（必须归入 same_source、不告警）
    三种模式若不能同时区分，工具在实际工程里就没有使用价值。
    """
    print("coverage: detect_cdc 混合真实设计（危险/同步器/门控并存）")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "real_cdc.sv"
        f.write_text(
            "module real_cdc(\n"
            "  input logic clk_sys, clk_usb, clk_ddr, arst_n,\n"
            "  input logic [31:0] data_in, input logic sync_in,\n"
            "  output logic [31:0] data_out, output logic status);\n"
            "  logic [31:0] sys_data;\n"
            "  always_ff @(posedge clk_sys or negedge arst_n)\n"
            "    if(!arst_n) sys_data <= 0; else sys_data <= data_in;\n"
            "  always_ff @(posedge clk_usb or negedge arst_n)\n"
            "    if(!arst_n) data_out <= 0; else data_out <= sys_data;\n"
            "  logic s1, s2, sync_meta;\n"
            "  always_ff @(posedge clk_sys or negedge arst_n)\n"
            "    if(!arst_n) s1 <= 0; else s1 <= sync_in;\n"
            "  always_ff @(posedge clk_ddr or negedge arst_n)\n"
            "    if(!arst_n) begin sync_meta <= 0; s2 <= 0; end\n"
            "    else begin sync_meta <= s1; s2 <= sync_meta; end\n"
            "  logic gclk, g1;\n"
            "  assign gclk = clk_ddr & s2;\n"
            "  always_ff @(posedge gclk or negedge arst_n)\n"
            "    if(!arst_n) g1 <= 0; else g1 <= s2;\n"
            "  assign status = g1;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(f), "top": "real_cdc"})
        assert r["ok"], r.get("error")
        d = r["data"]
        # 危险项必须被标 HIGH 并触发 E092
        highs = [c for c in d["crossings"] if c["risk"] == "HIGH"]
        assert len(highs) == 1, f"应恰好 1 个 HIGH 危险项: {d['crossings']}"
        assert highs[0]["dest_clk"] == "clk_usb", highs[0]
        assert highs[0]["sync_chain_depth"] == 1, highs[0]
        assert "E092" in {x["code"] for x in r.get("diagnostics", [])}, r
        # 同步器项必须 LOW、depth>=2
        lows = [c for c in d["crossings"] if c["risk"] == "LOW"]
        assert len(lows) == 1, f"应恰好 1 个安全同步器项: {d['crossings']}"
        assert lows[0]["sync_chain_depth"] >= 2, lows[0]
        # 门控时钟必须归入同源、不计入 crossings
        assert len(d.get("same_source_clock_crossings") or []) == 1, d
        assert d["unsynchronized_count"] == 1, d


def test_slang_mutation_targets_cst_walk() -> None:
    """P1: slang_mutation_targets 遍历 slang CST 找出可变异 token 候选。

    历史 bug：_iter_cst_nodes 里 `node.get("kind") == kind` 在 kind=None 时只
    命中顶层无 kind 的根节点，整棵树被漏掉（实测只返回 1 个节点 → 0 候选）。
    修后必须能从真实 RTL 拿到操作符/标识符/字面量候选。
    同时锁：slang 不可用返回 None（不是 []）；CST 用精确 text，不含注释与空白。
    """
    print("coverage: slang_mutation_targets CST 变异候选发现")
    if not shutil.which("slang"):
        print("  (skipped: slang not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        rtl = Path(td) / "fsm.sv"
        rtl.write_text(
            "module fsm(input logic clk, input logic rst, output logic [1:0] y);\n"
            "  typedef enum logic[1:0] {IDLE, RUN, DONE} state_t;\n"
            "  state_t state;\n"
            "  always_ff @(posedge clk) begin\n"
            "    if (!rst) state <= IDLE;\n"
            "    else if (state == RUN) state <= DONE;\n"
            "    else state <= RUN;\n"
            "  end\n"
            "endmodule\n", encoding="utf-8")
        from fpga_toolbox.core.slang_backend import slang_mutation_targets
        r = slang_mutation_targets(rtl)
        assert r is not None, "slang 可用时必须返回列表，不能返回 None"
        # 必须能找到操作符与标识符/字面量候选（这是本次修复的核心断言）
        assert len(r) >= 5, f"候选太少，说明 CST 遍历仍未修好: {r}"
        # 操作符 <= 必须被捕获（CST token kind LessThanEquals 自带 text）
        assert any("<=" in t for t in r), f"操作符 <= 未被捕获: {r}"
        # 标识符必须出现（fsm/clk/rst/state 等）
        assert any(t in ("clk", "rst", "state") for t in r), f"标识符未捕获: {r}"
        # 不含空白/注释（CST text 天然干净）
        assert all(t == t.strip() for t in r), f"候选含空白: {r}"

        # 传 str 必须与传 Path 等价：_find_slang_context 内部会 .resolve()，
        # 早先只传 str 会抛 AttributeError: 'str' object has no attribute
        # 'resolve'（对外 API 没有类型强制，是真实可达的崩溃路径）。
        r_str = slang_mutation_targets(str(rtl))
        assert r_str == r, "slang_mutation_targets(str) 与 Path 结果不一致"

        from fpga_toolbox.core.slang_backend import slang_instantiation_targets
        inst_path = slang_instantiation_targets(rtl)
        inst_str = slang_instantiation_targets(str(rtl))
        assert inst_path == inst_str, "slang_instantiation_targets(str) 与 Path 不一致"


def main() -> int:
    test_eda_tools_are_exposed_to_agents()
    test_parse_uvm_log_fixtures()
    test_parse_dc_pt_qor_trap_detection()
    test_aggregate_seed_medians_tool()
    test_generate_remote_run_script_tool()
    test_run_sim_backend_dispatch()
    test_run_sim_iverilog_backend_real_run()
    test_emit_testbench_iverilog_backend()
    test_parse_vivado_qor_resources_and_timing()
    test_parse_yosys_stat_and_nextpnr()
    test_parse_yosys_lint_gate()
    test_run_yosys_lint_live()
    test_detect_cdc_cross_domain_sampling()
    test_detect_cdc_distinguishes_synchronized_crossings()
    test_detect_cdc_ignores_gated_clock_derived_from_same_source()
    test_detect_cdc_mixed_real_design()
    test_slang_mutation_targets_cst_walk()
    test_emit_testbench_iverilog_full_pass()
    print("\nALL EDA TOOL TESTS PASSED")
    return 0


def test_run_yosys_lint_live() -> None:
    """P2: run_yosys_lint 对 RTL 实跑 Yosys 并过 lint 门禁（推断 Latch -> E070）。

    与 parse_yosys_lint（解析已有日志）互补 —— 这里直接对 RTL 跑 Yosys，验证
    「工具自己起子进程」这条链路。同时锁：Yosys 缺失给 E020；前端语法错给 E072。
    """
    print("coverage: run_yosys_lint 实跑 Yosys 综合 lint 门禁")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        # 推断 latch 的设计：组合逻辑缺 else 分支
        latchy = Path(td) / "latchy.sv"
        latchy.write_text(
            "module latchy(input logic clk, input logic d, input logic en,"
            " output reg q);\n"
            "  always @* if (en) q = d;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("run_yosys_lint", {"rtl_file": str(latchy)})
        assert r["ok"] is False, r  # fail-closed：推断出 latch 必失败
        d = r["data"]
        assert d.get("latch_signals"), d  # 报告出推断到哪个信号
        codes = {x.get("code") for x in (r.get("diagnostics") or [])}
        assert "E070" in codes, codes

        # 非 SV / 语法错 -> E072（Yosys 前端非零退出），不能算通过
        bad = Path(td) / "bad.sv"
        bad.write_text("module bad(input logic a, output logic b);\n"
                       "  assign b = a + ;\nendmodule\n", encoding="utf-8")
        r2 = call_tool("run_yosys_lint", {"rtl_file": str(bad)})
        codes2 = {x.get("code") for x in (r2.get("diagnostics") or [])}
        assert r2["ok"] is False and "E072" in codes2, (r2.get("error"), codes2)

        # RTL 文件不存在 -> 结构化报错
        r3 = call_tool("run_yosys_lint", {"rtl_file": str(Path(td) / "nope.sv")})
        assert r3["ok"] is False, r3


def test_detect_cdc_cross_domain_sampling() -> None:
    """P2: detect_cdc 标出「D 来自另一时钟域寄存器」的采样（启发式，非亚稳态判定）。

    多时钟设计：q1 在 clkA，q2 在 clkB 采样 q1 -> 必须报出一个跨域交叉。
    单时钟设计：无交叉，multi_clock=False。
    均带 note 说明这是启发式（不代表必然亚稳态，需人工确认同步器）。
    """
    print("coverage: detect_cdc 跨时钟域采样隐患检测")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        multi = Path(td) / "cdc_multi.sv"
        multi.write_text(
            "module cdc_multi(input logic clkA, input logic clkB, input logic d,\n"
            "  output reg q1, output reg q2);\n"
            "  always @(posedge clkA) q1 <= d;\n"
            "  always @(posedge clkB) q2 <= q1;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(multi)})
        assert r["ok"], (r.get("error"), r.get("diagnostics"))
        d = r["data"]
        assert d["multi_clock"] is True, d
        assert d["crossing_count"] >= 1, d
        assert d["note"], "必须带启发式边界说明"
        # 每条 crossing 都要标出源寄存器/源时钟/目标时钟
        for c in d["crossings"]:
            assert c["source_clk"] != c["dest_clk"], c

        # 单时钟设计 -> 无交叉
        single = Path(td) / "cdc_single.sv"
        single.write_text(
            "module cdc_single(input logic clk, input logic d,\n"
            "  output reg q1, output reg q2);\n"
            "  always @(posedge clk) q1 <= d;\n"
            "  always @(posedge clk) q2 <= q1;\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("detect_cdc", {"rtl_file": str(single)})
        assert r2["ok"] and r2["data"]["multi_clock"] is False, r2
        assert r2["data"]["crossings"] == [], r2["data"]

        # RTL 文件不存在 -> 结构化报错
        r3 = call_tool("detect_cdc", {"rtl_file": str(Path(td) / "nope.sv")})
        assert r3["ok"] is False, r3


if __name__ == "__main__":
    raise SystemExit(main())

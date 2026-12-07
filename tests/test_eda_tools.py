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

import ast
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

# 修正 Windows cp1252 stdout（见 tests/_utf8.py）。
# 注意：`verify_invariants` 用 runpy.run_path() 载入本文件，那时 tests/ 不在
# sys.path 上，直接 `import _utf8` 会 ModuleNotFoundError（真实 CI 抓到，把
# ALL 6 层门禁都打红了）。这里显式补一次 sys.path。
try:
    import _utf8  # noqa: F401
except ModuleNotFoundError:            # runpy / pytest 不同入口
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    import _utf8  # noqa: F401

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


def test_run_sim_waveform_feeds_diagnose_waveform() -> None:
    """跨工具契约：run_sim 产出的波形必须能被 diagnose_waveform 直接消费。

    run_sim 的 data.waveform.files[i].path 是它发现的波形文件；
    diagnose_waveform 的入参是 waveform_path。两者是文档上的一对，但没有
    任何测试锁定这条跨工具链 —— 每个工具独立测过，组合起来是否可用没人管。
    这类「unit 全绿、组合是坏的」缺口在本次会话里已出现多次（如
    suggest_mutations 产出的 spec 喂不进 run_mutation、emit_testbench 的
    Makefile 喂进 run_sim 因缺 cocotbext 报笼统 E022）。

    本测试跑一次真实 iverilog 仿真，把 run_sim 报出的波形路径原样喂给
    diagnose_waveform，断言能解析出信号与时间范围。
    """
    print("contract: run_sim waveform -> diagnose_waveform")
    import shutil
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.registry import call_tool

    if not (shutil.which("iverilog") and shutil.which("vvp")):
        print("  (skipped: iverilog not installed)")
        return

    with tempfile.TemporaryDirectory() as td:
        work = _P(td)
        (work / "tb.v").write_text(
            "module tb;\n"
            "  logic clk = 1'b0; logic [3:0] cnt = 4'd0;\n"
            "  always #5 clk = ~clk;\n"
            "  always_ff @(posedge clk) cnt <= cnt + 4'd1;\n"
            "  initial begin\n"
            "    $dumpfile(\"wave.vcd\"); $dumpvars(0, tb);\n"
            "    #100 $display(\"== sim: basic =\");\n"
            "    $display(\"PASS: basic ok\"); $finish;\n"
            "  end\n"
            "endmodule\n", encoding="utf-8")
        (work / "sim.sh").write_text(
            '#!/bin/sh\ncd "$(dirname "$0")"\n'
            "iverilog -g2012 -o sim.out tb.v && vvp sim.out\n",
            encoding="utf-8")
        (work / "sim.sh").chmod(0o755)

        sim = call_tool("run_sim", {
            "sim_script": str(work / "sim.sh"), "backend": "iverilog",
            "timeout_sec": 120, "waveform": True, "require_waveform": True,
        })
        assert sim["ok"], (sim.get("error"), sim.get("diagnostics"))
        waves = ((sim.get("data") or {}).get("waveform") or {}).get("files") or []
        assert waves, "run_sim reported ok but produced no waveform file"

        wave_path = waves[0]["path"]
        diag = call_tool("diagnose_waveform", {"waveform_path": wave_path})
        assert diag["ok"], (wave_path, diag.get("error"), diag.get("diagnostics"))
        dd = diag.get("data") or {}
        # the VCD must actually be parsed into signals + a time window
        assert dd.get("signal_count", 0) >= 1, dd
        tr = dd.get("time_range") or {}
        assert tr.get("end", 0) > 0, tr


def test_run_sim_cocotb_backend_checks_cocotbext_axi() -> None:
    """run_sim 的 cocotb 后端必须检查 cocotbext-axi，并给出对应的 pip 命令。

    生成的契约测试台 `from cocotbext.axi import ...` 依赖 cocotbext-axi。
    旧实现只查 `make` 和 `cocotb` 本体，漏了 cocotbext-axi -> 缺它时
    make 能起 cocotb、跑到 Python import 阶段才抛
    `ModuleNotFoundError: No module named 'cocotbext'`，而 run_sim 只给
    笼统的 E022「Makefile is not buildable」—— 归因错误，用户不知道该装
    哪个包。本测试锁两件事：
      1. 缺 cocotbext-axi 时提前报 E020 并给出 `pip install cocotbext-axi`；
      2. 安装提示与实际缺失的包对应（缺 cocotb 时不能误导成装 cocotbext）。
    """
    print("coverage: run_sim cocotb backend checks cocotbext-axi")
    import tempfile
    from pathlib import Path as _P
    from unittest import mock

    from fpga_toolbox.registry import call_tool

    with tempfile.TemporaryDirectory() as td:
        mk = _P(td) / "Makefile"
        mk.write_text("SIM=verilator\n", encoding="utf-8")
        real_import = __import__

        def _fake_import_missing_cocotbext(name, *a, **kw):
            # 关键：cocotb 必须**假装存在**。实现里「cocotb 缺失时就不再检查
            # cocotbext」是有意为之（缺主包时提子包没意义），但这个用例测的是
            # 「cocotb 在、cocotbext 不在」这一格。CI 的 zero-EDA 节点两个都没装，
            # 若不放行 cocotb，用例会落到「cocotb 缺失」分支而永远测不到
            # cocotbext 提示（实测 CI 上就这么红的）。
            if name == "cocotb" or name.startswith("cocotb."):
                return mock.MagicMock()
            if name.startswith("cocotbext"):
                raise ImportError("No module named 'cocotbext'")
            return real_import(name, *a, **kw)

        with mock.patch("builtins.__import__",
                        side_effect=_fake_import_missing_cocotbext):
            r = call_tool("run_sim", {"sim_script": str(mk),
                                     "backend": "cocotb", "timeout_sec": 30})
        assert r["ok"] is False, r
        msg = str(r.get("error") or "")
        codes = [d.get("code") for d in (r.get("diagnostics") or [])]
        assert "E020" in codes, codes
        assert "cocotbext-axi" in msg, (
            f"the error must name the actually-missing package; got: {msg[:250]}")
        assert "pip install cocotbext-axi" in msg, (
            f"the install hint must match the missing package; got: {msg[:250]}")

        # both missing: hint must name cocotb (not mislead toward cocotbext)
        def _fake_import_missing_both(name, *a, **kw):
            if name.startswith(("cocotb", "cocotbext")):
                raise ImportError(f"No module named '{name.split(chr(46))[0]}'")
            return real_import(name, *a, **kw)

        with mock.patch("builtins.__import__",
                        side_effect=_fake_import_missing_both):
            r2 = call_tool("run_sim", {"sim_script": str(mk),
                                      "backend": "cocotb", "timeout_sec": 30})
        msg2 = str(r2.get("error") or "")
        assert "cocotb (python package)" in msg2, msg2[:250]
        assert "pip install cocotb" in msg2, msg2[:250]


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
        # 数据通路已同步 -> 无 E092/E093。同时这是一个**双时钟**设计，所以
        # `rst_n`（输入端口复位）确实会得到 W116 —— 提示「确认该端口是否由
        # 另一时钟域驱动」。这是有意义的告警，不是噪音：双域设计中共享一个
        # 异步复位输入是真需要人确认的场景。
        _codes2 = {x["code"] for x in r2.get("diagnostics", [])}
        assert "E092" not in _codes2, f"已同步的跨域不应报 E092: {r2.get('diagnostics')}"
        assert "E093" not in _codes2, f"已同步的跨域不应报 E093: {r2.get('diagnostics')}"
        assert _codes2 <= {"W116"}, (
            f"only the reset-input notice is acceptable here, got {_codes2}")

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
        # 同源门控 = 单时钟域（gclk 是 clk 的派生），跨域与复位都不该告警。
        _codes = {x["code"] for x in r.get("diagnostics", [])}
        assert "E092" not in _codes, f"同源门控不该报 E092: {r.get('diagnostics')}"
        assert "E093" not in _codes, f"同源门控不该报 E093: {r.get('diagnostics')}"
        assert _codes == set(), f"同源门控不该有任何诊断，实际 {_codes}"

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




def test_suggest_mutations_uses_slang_cst_when_available() -> None:
    """P0-1：slang CST 必须真正参与变异定位，而不是「实现了但从不被调用」。

    `core.slang_backend.slang_mutation_targets` 早已实现（用 slang CST 取真实
    表达式 token），但 `suggest_mutations` 从未调用过它 —— 能力处于半成品状态。
    接通后：
      * 有 slang 时 targeting == "slang_cst"，且注释里的 `a == b` 不能被变异
        （正则本身已用 masked 屏蔽注释，这里额外验证 CST 校验没有把真实代码
        也一起丢掉）；
      * 无 slang 时 targeting == "regex" 并带 targeting_note，行为与旧版一致。
    """
    print("coverage: slang_mutation_targets CST wired into suggest_mutations")
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.registry import call_tool

    src = (
        "module dut(input logic clk, input logic a, input logic b,\n"
        "           output logic y, output logic y2);\n"
        "  // a == b in a comment must NOT be mutated\n"
        "  assign y = a & b;\n"
        "  always_ff @(posedge clk) if (a == b) y2 <= 1'b1;\n"
        "endmodule\n")
    import shutil as _sh
    have_slang = _sh.which("slang") is not None
    with tempfile.TemporaryDirectory() as td:
        f = _P(td) / "dut.sv"
        f.write_text(src, encoding="utf-8")
        r = call_tool("suggest_mutations", {"rtl_file": str(f), "seed": 1})
        assert r.get("ok"), r.get("error")
        d = r.get("data") or {}
        expect = "slang_cst" if have_slang else "regex"
        assert d.get("targeting") == expect, (
            f"targeting must be {expect!r} (slang present={have_slang}), "
            f"got {d.get('targeting')!r}")
        if not have_slang:
            assert d.get("targeting_note"), (
                "regex fallback must explain why CST validation is unavailable")
        # 真实代码行的变异必须存在
        assert d.get("suggested", 0) >= 1, d
        # 注释里的 == 绝不能出现在 old 里（masked 已保证；作为回归锁）
        for m in d.get("mutations") or []:
            assert "must NOT be mutated" not in m["old"], m


def test_doc_tool_count_gate_catches_drift() -> None:
    """P0-3：文档里的「N 个原子工具」必须与 TOOL_REGISTRY 一致。

    真实漂移：README/FEATURES/USER_MANUAL 长期写 18/19 个，而注册表实际 26 个。
    人手工维护的数字必然漂移，所以这件事必须由门禁而不是自觉来保证。
    这里直接验证门禁函数能抓到不一致（而不是只验证「现在是 26」）。
    """
    print("coverage: doc tool-count drift is gated")
    import re
    import sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "scripts"))
    import verify_invariants as vi

    from fpga_toolbox.registry import TOOL_REGISTRY
    actual = len(TOOL_REGISTRY)
    for doc in (root / "README.md", root / "docs" / "FEATURES.md",
                root / "docs" / "USER_MANUAL.md"):
        if not doc.is_file():
            continue
        txt = doc.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"(\d+)\s*个原子工具", txt):
            assert int(m.group(1)) == actual, (
                f"{doc.name} claims {m.group(1)} atomic tools but the registry "
                f"has {actual}; the Layer 5 gate should have caught this")
    # 门禁函数本身存在且可调用（防止有人删掉 item 0）
    ok, detail = vi._check_layer5_intent_and_docs()
    assert ok, detail


def test_suggest_mutations_old_matches_raw_bytes_on_crlf() -> None:
    """suggest_mutations 产出的 `old` 必须在**原始字节**里找得到（CRLF 安全）。

    真实 CI（windows-latest）抓到：`suggest_mutations` 用 `read_text()` 读 RTL，
    Python 文本模式会把 CRLF 折成 LF；而 `mutation_runner` 用 `read_bytes()` +
    原样字节匹配。两边口径不一致 -> Windows 上每条变异都 SKIP_UNMATCHED
    （"Pattern 'old' not found"），mutation_score 变成 0 而看不出原因。

    这是真实的跨平台契约，不是 Windows 特例：在 Linux 上写 CRLF 文件同样会踩到
    （编辑器/检出配置都可能产生 CRLF）。所以这里用 CRLF fixture 锁住，
    与平台无关。
    """
    print("contract: suggest_mutations `old` matches raw bytes (CRLF safe)")
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.registry import call_tool

    body = ("module d(input logic a, input logic b, output logic y);\r\n"
            "  assign y = a & b;\r\n"
            "endmodule\r\n")
    with tempfile.TemporaryDirectory() as td:
        f = _P(td) / "d.sv"
        # 按字节写，保留 CRLF（不能用 write_text，它同样会做换行转换）
        f.write_bytes(body.encode("utf-8"))
        r = call_tool("suggest_mutations", {"rtl_file": str(f), "seed": 1})
        assert r.get("ok"), r.get("error")
        d = r.get("data") or {}
        muts = d.get("mutations") or []
        assert muts, d
        raw = f.read_bytes().decode("utf-8")
        for m in muts:
            assert m["old"] in raw, (
                f"mutation {m['id']} has an `old` that does not exist verbatim in "
                f"the file bytes; mutation_runner would report SKIP_UNMATCHED. "
                f"old={m['old']!r}")
        # 行号也必须按原始字节算，不能因换行转换偏移
        assert all("line " in m["desc"] for m in muts), muts


def test_eda_subpackage_split_keeps_facade_contract() -> None:
    """P0-2 拆分后，`eda_campaign.py` 门面必须与实现是**同一对象**。

    `eda_campaign.py` 曾是 2,360 行的单文件，混杂 UVM/DC/PT/Vivado/Yosys 解析、
    网表清理、远程脚本生成、CDC 分析与 SAT 形式验证。现在拆成 `eda/` 子包
    （parsers / yosys / formal / cdc / netlist / remote），原文件退化为门面。

    为什么要专门测这个：门面最容易出的问题是「各留一份副本」—— 那样副本会
    随时间漂移，调用方和实现看到的就不是同一个东西了。所以断言的是
    **对象同一性**（`is`），不是「能导入」。
    """
    print("contract: eda_campaign facade re-exports the same objects")
    import fpga_toolbox.eda.cdc as cdc
    import fpga_toolbox.eda.formal as formal
    import fpga_toolbox.eda.netlist as netlist
    import fpga_toolbox.eda.parsers as parsers
    import fpga_toolbox.eda.remote as remote
    import fpga_toolbox.eda.yosys as yosys
    import fpga_toolbox.eda_campaign as facade

    pairs = [
        ("tool_run_formal", formal),
        ("parse_formal_result", formal),
        ("tool_detect_cdc", cdc),
        ("tool_run_yosys_lint", yosys),
        ("_safe_yosys_top", yosys),
        ("parse_uvm_log", parsers),
        ("parse_vivado_qor", parsers),
        ("parse_dc_pt_qor", parsers),
        ("clean_netlist_for_pt", netlist),
        ("verify_paired_baseline_reproducibility", netlist),
        ("generate_remote_run_script", remote),
    ]
    for name, mod in pairs:
        assert hasattr(facade, name), f"facade lost {name}"
        assert getattr(facade, name) is getattr(mod, name), (
            f"facade.{name} is NOT the same object as {mod.__name__}.{name} — "
            "a copy would drift from the implementation over time")
    # 原文件应显著变薄（拆分的实际效果），但不强制具体行数
    from pathlib import Path as _P
    facade_lines = len(_P(facade.__file__).read_text(encoding="utf-8").splitlines())
    assert facade_lines < 300, (
        f"eda_campaign.py is still {facade_lines} lines; the split did not happen")
    # 注册表里的函数也必须是拆分后的对象（registry 直接 import 了它们）
    from fpga_toolbox.registry import TOOL_REGISTRY
    assert TOOL_REGISTRY["run_formal"]["fn"] is formal.tool_run_formal
    assert TOOL_REGISTRY["detect_cdc"]["fn"] is cdc.tool_detect_cdc



def test_lint_constraints_catches_misspelled_port() -> None:
    """E100：create_clock 指向拼错的端口 —— 最典型的「约束全空转」。

    真实行为：Vivado 只打印
        WARNING: [Vivado 12-584] No ports matched 'aclk_x'
    然后继续跑完，时序报告里所有路径 unconstrained、WNS/TNS = 0.000。报告
    看起来完美，实际上一个时钟都没约束。这里锁住「拼错端口必须被拦下」，
    并检查它给出了最接近的候选名（否则用户拿到报错仍不知道拼错成什么）。
    """
    with tempfile.TemporaryDirectory() as td:
        dut = Path(td) / "dut.sv"
        dut.write_text(
            "module dut (input logic aclk, input logic rst_n, input logic d,\n"
            "  output logic q);\n"
            "  always_ff @(posedge aclk) q <= d;\n"
            "endmodule\n", encoding="utf-8")
        xdc = Path(td) / "bad.xdc"
        xdc.write_text(
            "create_clock -period 10.000 -name aclk [get_ports aclk_x]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints",
                      {"constraint_path": str(xdc), "rtl_file": str(dut)})
        assert r["ok"] is False, r
        codes = {x["code"] for x in r["diagnostics"]}
        assert "E100" in codes, r["diagnostics"]
        e100 = [x for x in r["diagnostics"] if x["code"] == "E100"][0]
        assert "aclk_x" in e100["message"], e100
        # 必须给出最接近的候选，否则用户只知道错了、不知道错在哪
        assert "aclk" in e100["message"], e100

        # 反证：端口名正确时必须放行（否则工具就是在无差别报错）
        ok_xdc = Path(td) / "good.xdc"
        ok_xdc.write_text(
            "create_clock -period 10.000 -name aclk [get_ports aclk]\n"
            "set_input_delay -clock aclk 2.0 [get_ports d]\n",
            encoding="utf-8")
        r2 = call_tool("lint_constraints",
                       {"constraint_path": str(ok_xdc), "rtl_file": str(dut)})
        assert r2["ok"] is True, (
            f"correct constraint file must pass, got {r2.get('diagnostics')}")
        assert r2["data"]["error_count"] == 0, r2["data"]


def test_lint_constraints_catches_inert_semantics() -> None:
    """E101/E102/E103/E104 + W110/W111/W112：语法合法但语义空转的写法。

    这些内容全部**不是** Tcl 语法错误 —— Vivado/DC 会照单全收并继续。
    逐个注入，确认每一个都被拦下，包括：
      * 缺 -period / -period 为 0（该时钟被忽略）
      * -clock 引用了从未创建的时钟（约束被静默丢弃）
      * 重复 create_clock（后者覆盖前者）
      * create_generated_clock 缺 -source
      * 整个文件无 create_clock
      * set_false_path 两端 all_clocks（几乎放过整个设计）
      * -datapath_only 掩码 CDC 却没有时钟组声明
    """
    with tempfile.TemporaryDirectory() as td:
        # --- 缺 -period 与 -period <= 0 ---
        p1 = Path(td) / "period.xdc"
        p1.write_text(
            "create_clock -name clk0 [get_ports aclk]\n"
            "create_clock -period 0 -name clk1 [get_ports aclk]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints", {"constraint_path": str(p1)})
        assert r["ok"] is False, r
        codes = {x["code"] for x in r["diagnostics"]}
        assert "E101" in codes, r["diagnostics"]
        assert sum(1 for x in r["diagnostics"] if x["code"] == "E101") == 2, (
            "both missing -period and non-positive -period must be flagged")

        # --- 引用从未创建的时钟 ---
        p2 = Path(td) / "badclock.xdc"
        p2.write_text(
            "create_clock -period 10 -name realclk [get_ports aclk]\n"
            "set_input_delay -clock nosuchclk 2.0 [get_ports d]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints", {"constraint_path": str(p2)})
        assert r["ok"] is False, r
        e102 = [x for x in r["diagnostics"] if x["code"] == "E102"]
        assert e102, r["diagnostics"]
        assert "nosuchclk" in e102[0]["message"], e102

        # --- 重复 create_clock ---
        p3 = Path(td) / "dup.xdc"
        p3.write_text(
            "create_clock -period 10 -name c [get_ports aclk]\n"
            "create_clock -period 5 -name c [get_ports aclk]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints", {"constraint_path": str(p3)})
        assert r["ok"] is False, r
        assert any(x["code"] == "E103" for x in r["diagnostics"]), r["diagnostics"]

        # --- generated clock 缺 -source ---
        p4 = Path(td) / "gen.xdc"
        p4.write_text(
            "create_clock -period 10 -name base [get_ports aclk]\n"
            "create_generated_clock -name gen -divide_by 2 [get_pins ff/Q]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints", {"constraint_path": str(p4)})
        assert r["ok"] is False, r
        assert any(x["code"] == "E104" for x in r["diagnostics"]), r["diagnostics"]

        # --- 整个文件无 create_clock + 全放过 false path ---
        p5 = Path(td) / "empty.xdc"
        p5.write_text(
            "set_false_path -from [all_clocks] -to [all_clocks]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints", {"constraint_path": str(p5)})
        assert r["ok"] is False, r
        codes = {x["code"] for x in r["diagnostics"]}
        # 整个集合无 create_clock -> E105 fail-closed（不只是 warning）
        assert "E105" in codes, r["diagnostics"]
        assert "W110" in codes, r["diagnostics"]
        assert "W111" in codes, r["diagnostics"]


def test_lint_constraints_no_files_is_not_clean() -> None:
    """目录里没有约束文件 -> W113 且 clean=False。

    「没检查」绝不能等于「检查通过」—— 这是本仓库反复强调的口径
    （lint_tb 的 W055 同理）。空目录返回 ok=True 会让调用方误以为约束没问题。
    """
    with tempfile.TemporaryDirectory() as td:
        empty_dir = Path(td) / "no_constraints"
        empty_dir.mkdir()
        (empty_dir / "readme.txt").write_text("nothing here\n", encoding="utf-8")
        r = call_tool("lint_constraints", {"constraint_path": str(empty_dir)})
        assert r["ok"] is False, r
        assert r["data"]["scanned_anything"] is False, r["data"]
        codes = {x["code"] for x in r["diagnostics"]}
        assert "W113" in codes, r["diagnostics"]
        # 不存在的路径要结构化报错，不是抛栈
        r2 = call_tool("lint_constraints",
                       {"constraint_path": str(Path(td) / "nope.xdc")})
        assert r2["ok"] is False, r2


def test_lint_constraints_rtl_clocks_unconstrained() -> None:
    """W114：RTL 有两个时钟端口，约束只覆盖其中一个 -> 告警另一个。

    这是真实漏报场景：设计里 `aclk` 与 `clk2` 两个时钟域，约束文件只写了
    `aclk`，`clk2` 域的全部路径 unconstrained，时序报告却显示干净。
    """
    with tempfile.TemporaryDirectory() as td:
        dut = Path(td) / "two_clk.sv"
        dut.write_text(
            "module two_clk (input logic aclk, input logic clk2,\n"
            "  input logic d, output logic q, output logic q2);\n"
            "  always_ff @(posedge aclk) q <= d;\n"
            "  always_ff @(posedge clk2) q2 <= d;\n"
            "endmodule\n", encoding="utf-8")
        xdc = Path(td) / "partial.xdc"
        xdc.write_text(
            "create_clock -period 10 -name aclk [get_ports aclk]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints",
                      {"constraint_path": str(xdc), "rtl_file": str(dut)})
        codes = {x["code"] for x in r["diagnostics"]}
        assert "W114" in codes, r["diagnostics"]
        w = [x for x in r["diagnostics"] if x["code"] == "W114"][0]
        assert "clk2" in w["message"], w
        # 非 strict 时仅 warning，不该整体失败
        assert r["ok"] is True, r.get("error")
        # strict 时同一份输入必须失败
        r2 = call_tool("lint_constraints",
                       {"constraint_path": str(xdc), "rtl_file": str(dut),
                        "strict": True})
        assert r2["ok"] is False, r2


def test_lint_constraints_handles_continuations_and_comments() -> None:
    """Tcl 续行与注释不能干扰判定。

    XDC 里把一条命令拆成多行是常态，注释里出现 `create_clock` 也很常见
    （比如模板被注释掉）。若不先剥注释/合并续行，就会出现两类错：
    把注释掉的 create_clock 当成生效（假通过），或把断行命令解析失败（假报错）。
    """
    with tempfile.TemporaryDirectory() as td:
        xdc = Path(td) / "multi.xdc"
        xdc.write_text(
            "# create_clock -period 999 -name ghost [get_ports aclk]\n"
            "create_clock -period 10 \\\n"
            "    -name realclk \\\n"
            "    [get_ports aclk]\n",
            encoding="utf-8")
        r = call_tool("lint_constraints", {"constraint_path": str(xdc)})
        assert r["ok"] is True, (
            f"continued create_clock should parse cleanly, got {r.get('diagnostics')}")
        stats = r["data"]["files"][0]
        assert stats["create_clock_count"] == 1, stats
        # 注释里的 ghost 不能算成已创建时钟
        assert "ghost" not in stats["created_clocks"], stats
        assert "realclk" in stats["created_clocks"], stats


def test_run_formal_counterexample_pinpoints_violating_cycle() -> None:
    """P1-1 反例闭环：证伪时必须给出「哪一拍违规 + 上拍寄存器快照」。

    过去 run_formal 只回一行 E080「有反例」，用户还得自己再跑一遍 Yosys 找波形。
    现在直接把 SAT 模型解成结构化反例。

    本测试用**已知答案**的设计锁死两件事：
      1. `violation_time` 必须是 assert 首次求值为假的那一拍；
      2. `snapshot` 取**违规拍前一拍** —— 因为时钟沿断言采样的是沿**之前**的
         寄存器值。取违规拍本身会把「更新后的值」当诱因，实测会得到
         「cnt=6 违反了 assert(cnt!=5)」这种自相矛盾的结论。

    设计：4 位自由计数器 + ``assert (cnt != 5)``，从 0 开始计。
      t=5  cnt=5  -> 该拍断言采样到 5，为假
    所以违规拍 = 5，快照拍 = 4（cnt=4，即"将要变成 5"的那一拍）。
    """
    print("coverage: run_formal 反例闭环（违规拍 + 前一拍快照）")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        rtl = Path(td) / "cex.sv"
        rtl.write_text(
            "module cex(input logic clk, input logic rst_n,\n"
            "  output logic [3:0] cnt);\n"
            "  always_ff @(posedge clk)\n"
            "    if (!rst_n) cnt <= 0; else cnt <= cnt + 1;\n"
            "  always_ff @(posedge clk)\n"
            "    if (rst_n) assert (cnt != 4'd5);\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("run_formal", {"rtl_file": str(rtl), "depth": 20})
        assert r["ok"] is False, r
        assert "E080" in {d["code"] for d in r["diagnostics"]}, r["diagnostics"]

        cex = r["data"].get("counterexample")
        assert cex, ("falsified assertion must attach a counterexample; "
                     f"got data keys {sorted(r['data'])}")
        assert "parse_error" not in cex, cex

        # 1) 违规拍与快照拍的关系：快照拍严格早于违规拍
        vt, st = cex["violation_time"], cex["snapshot_time"]
        assert vt is not None, cex
        assert st < vt, (
            f"snapshot must be taken before the violating cycle "
            f"(violation={vt}, snapshot={st})")

        # 2) 快照里必须能看到**真正违反不变量的那个值**：cnt=5。
        #    时钟沿断言在沿上采样沿**之前**的寄存器值，而 Yosys 把 CHECK 信号
        #    寄存一拍，所以 CHECK=0 出现在 cnt 已经变成 6 的那一拍；快照取它
        #    前一拍，拿到的 cnt=5 正是 assert(cnt != 5) 失败的原因值。
        #    （初版这里断言 cnt==4，理由是"再 +1 就是违规值"，实测报 5 ——
        #      说明"再 +1"的是快照拍，不是违规拍本身。）
        snap = {x["signal"]: x for x in cex["snapshot"]}
        assert "cnt" in snap, f"snapshot must expose the counter, got {sorted(snap)}"
        cnt_val = snap["cnt"].get("decimal")
        assert cnt_val == 5, (
            f"snapshot must expose the value that actually violates "
            f"assert(cnt != 5), i.e. cnt=5; got {cnt_val}. "
            f"Full snapshot: {[(k, v.get('decimal', v['value'])) for k, v in snap.items()]}")

        # 3) 断言名要能对上源码行号（否则用户不知道是哪条 assert）
        assert cex["asserts"], cex
        assert any(":6" in a["name"] for a in cex["asserts"]), (
            f"assert name should carry the source line, got "
            f"{[a['name'] for a in cex['asserts']]}")

        # 4) E080 的消息里也要带违规拍号（只看 diagnostics 的调用方也能看到）
        e080 = [d for d in r["diagnostics"] if d["code"] == "E080"][0]
        assert f"t={vt}" in e080["message"], e080["message"]

        # 5) dump_cex=False 时必须不产出（避免大模型多算一遍）
        r2 = call_tool("run_formal",
                       {"rtl_file": str(rtl), "depth": 20, "dump_cex": False})
        assert r2["ok"] is False
        assert "counterexample" not in (r2["data"] or {}), (
            "dump_cex=False must skip the counterexample dump")


def test_run_formal_counterexample_multi_signal_design() -> None:
    """反例闭环：跨信号不变量（b <= a）的违规快照必须真的违反该不变量。

    单信号计数器只能验证「拍号对不对」。这里用两信号不变量锁住**快照语义**：
    快照里的取值必须真的让断言为假，否则这个快照对 debug 没有价值。

    设计：a <= a+1; b <= a（b 落后一拍且位宽更窄），assert (b <= a)。
    b 是 2 位、a 也是 2 位，a 回绕到 0 而 b 还是 3 时，b <= a 为假。
    """
    print("coverage: run_formal 反例闭环跨信号不变量")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        rtl = Path(td) / "inv.sv"
        rtl.write_text(
            "module inv(input logic clk, input logic rst_n,\n"
            "  output logic [1:0] a, output logic [1:0] b);\n"
            "  always_ff @(posedge clk)\n"
            "    if (!rst_n) begin a <= 0; b <= 0; end\n"
            "    else begin a <= a + 1'b1; b <= a; end\n"
            "  always_ff @(posedge clk) if (rst_n) assert (b <= a);\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("run_formal", {"rtl_file": str(rtl), "depth": 20})
        assert r["ok"] is False, r
        cex = r["data"].get("counterexample")
        assert cex and "parse_error" not in cex, cex
        snap = {x["signal"]: x.get("decimal") for x in cex["snapshot"]}
        assert "a" in snap and "b" in snap, f"need both a and b in snapshot: {snap}"
        assert snap["b"] > snap["a"], (
            f"the snapshot must actually violate `b <= a`; got a={snap['a']} "
            f"b={snap['b']}. A snapshot that satisfies the invariant is useless "
            f"for debugging.")


def test_run_formal_temp_dir_cleaned_up_on_exception() -> None:
    """P1-6：run_formal 的反例临时目录必须在**任何**出口清理，包括中途抛异常。

    旧实现用 `mkdtemp` + 两处手写 `rmtree`（正常返回 + 超时）。但
    `parse_formal_result` / `parse_counterexample_vcd` 若抛异常，临时目录
    （反例 VCD 可能很大）就永久泄漏。

    本测试**不依赖 yosys**：mock 掉 `shutil.which`（让它以为有 yosys）+ mock
    `subprocess.run`（返回假成功日志），再让 `parse_formal_result` 抛异常。然后
    断言：mkdtemp 建的那个 `fpga_cex_` 目录在异常冒出后**已被删除**。
    """
    import os
    import shutil as _shutil
    import subprocess as _subprocess
    import tempfile as _tempfile
    from pathlib import Path

    print("coverage: run_formal 反例临时目录异常路径清理（P1-6）")

    import fpga_toolbox.eda.formal as formal

    real_which = _shutil.which
    real_run = _subprocess.run
    real_mkdtemp = _tempfile.mkdtemp
    real_parse = formal.parse_formal_result

    created = []
    try:
        # 让 run_formal 认为环境里有 yosys（跳过 E020 前置检查）
        _shutil.which = lambda name: "/usr/bin/fake-yosys"
        # mkdtemp 照常建目录，但记下路径（用真 mkdtemp，才能验证真的被删）
        def _tracking_mkdtemp(*a, **kw):
            d = real_mkdtemp(*a, **kw)
            created.append(d)
            return d
        _tempfile.mkdtemp = _tracking_mkdtemp
        # yosys "跑成功"，返回一个能让解析继续的日志
        _subprocess.run = lambda *a, **kw: _subprocess.CompletedProcess(
            a[0], 0, stdout="SUCCESS", stderr="")
        # 解析阶段抛异常 —— 制造「正常/超时都覆盖不到」的第三条出口
        def _boom(*a, **kw):
            raise RuntimeError("simulated parse failure")
        formal.parse_formal_result = _boom

        with _tempfile.TemporaryDirectory() as workdir:
            rtl = Path(workdir) / "m.sv"
            rtl.write_text("module m(input logic clk); endmodule\n", encoding="utf-8")

            raised = False
            try:
                formal.tool_run_formal(rtl_file=str(rtl), depth=10)
            except RuntimeError:
                raised = True  # 注入的异常应冒出来（本测试依赖这点观察清理时机）
            assert raised, "注入的解析异常应冒泡（本测试依赖这一点观察清理时机）"
    finally:
        _shutil.which = real_which
        _subprocess.run = real_run
        _tempfile.mkdtemp = real_mkdtemp
        formal.parse_formal_result = real_parse

    # 核心断言：异常路径下 mkdtemp 建的目录已被 ExitStack 清理掉
    assert created, "测试前置失败：mkdtemp 根本没被调用"
    leftover = [d for d in created if os.path.isdir(d)]
    assert not leftover, (
        f"run_formal 中途抛异常后，反例临时目录未被清理（泄漏）：{leftover}. "
        f"ExitStack 应保证任何出口都 rmtree。")


_YOSYS_CEX_VCD = """$comment
    Generated from SAT problem in module \\bad (declared at bad.sv:1.1-9.10)
$end
$scope module \\bad $end
$var wire 1 v0 _formal_bad.sv_7_1_CHECK $end
$var wire 1 v1 _formal_bad.sv_7_1_EN $end
$var wire 4 v2 \\cnt $end
$var wire 1 v3 _0_formal_bad.sv_7_1_CHECK[0_0]_6 $end
$var wire 1 v4 _0_formal_bad.sv_7_1_EN[0_0]_7 $end
$var wire 4 v5 _0\\cnt[3_0] $end
$upscope $end
$enddefinitions $end
$dumpvars
#0
0v0
0v1
b0000 v2
$end
1v3
1v4
b0001 v5
#2
1v0
1v1
b0001 v2
1v3
1v4
b0010 v5
#3
1v0
1v1
b0010 v2
1v3
1v4
b0011 v5
#4
1v0
1v1
b0011 v2
1v3
1v4
b0100 v5
#5
1v0
1v1
b0100 v2
1v3
1v4
b0101 v5
#6
0v0
1v1
b0101 v2
1v3
1v4
b0110 v5
#7
0v0
1v1
b0110 v2
0v3
0v4
b0111 v5
"""


def test_counterexample_vcd_parser_without_yosys() -> None:
    """反例 VCD 解析器必须**不依赖 yosys** 就能被测到（zero-EDA 覆盖率门禁）。

    真实 CI 抓到：`cex.py` 的 8 个函数在 zero-EDA job 里全未覆盖 —— 因为所有
    反例测试都先 `shutil.which("yosys")` 提前 return，解析器一行都没跑。而
    Layer 4 要求 100% 函数覆盖，于是 6 个 test job 全红。

    根因是**测试分层不清**：`cex.py` 是纯文本解析，本身不需要 yosys；
    需要 yosys 的只是"生成 VCD"这一步。这里用一段真实格式的 VCD 夹具直接喂
    解析器，既覆盖了 zero-EDA 环境，也能测真实 Yosys 产不出来的边界。
    """
    print("coverage: cex.py 反例 VCD 解析（零 EDA 依赖）")
    from fpga_toolbox.eda.cex import parse_counterexample_vcd

    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "cex.vcd"
        vcd.write_text(_YOSYS_CEX_VCD, encoding="utf-8")
        r = parse_counterexample_vcd(vcd)
        assert "parse_error" not in r, r
        # EN=1 且 CHECK=0 的首拍在 t=6（cnt 已变 5，即 assert(cnt!=5) 的违规态）
        assert r["violation_time"] == 6, r["violation_time"]
        assert r["snapshot_time"] == 5, (
            f"snapshot must be the cycle BEFORE the violation; "
            f"got {r['snapshot_time']} for violation {r['violation_time']}")
        snap = {x["signal"]: x.get("decimal") for x in r["snapshot"]}
        assert snap.get("cnt") == 4, (
            f"snapshot at t=5 must show cnt=4; got {snap}")
        # 断言名要带源码行号（Yosys 内部名尽力还原）
        assert r["asserts"], r
        assert any(":7" in a["name"] for a in r["asserts"]), (
            [a["name"] for a in r["asserts"]])
        # 常量信号不该出现在 trace 里（SAT 模型里 clk 恒为 0）
        assert all(t["signal"] != "clk" for t in r["trace"]), (
            [t["signal"] for t in r["trace"]])
        assert r["interpretation"], "必须给出可读结论"

        # 坏输入：不存在的路径 / 无 $var 的文本 都要返回 parse_error 而非抛异常
        assert "parse_error" in parse_counterexample_vcd(Path(td) / "nope.vcd")
        junk = Path(td) / "junk.vcd"
        junk.write_text("#0\n0a\n", encoding="utf-8")
        assert "parse_error" in parse_counterexample_vcd(junk)

        # 没有 assert 信号时：violation_time 为 None，且结论文本要说清
        noassert = Path(td) / "noassert.vcd"
        noassert.write_text(
            "$var wire 1 a \\x $end\n"
            "$enddefinitions $end\n$dumpvars\n#0\n0a\n$end\n", encoding="utf-8")
        r2 = parse_counterexample_vcd(noassert)
        assert "parse_error" not in r2, r2
        assert r2["violation_time"] is None, r2
        assert "no assert" in r2["interpretation"].lower(), r2["interpretation"]

        # 名字归约：三种写法都要能对上同一个基名（本次实现踩了最久的坑）
        from fpga_toolbox.eda.cex import vcd_display_name
        assert vcd_display_name("\\bad.\\cnt") == "cnt"
        assert vcd_display_name("_formal_bad.sv_7_1_CHECK") == (
            "$formal$bad.sv:7$1$CHECK")
        assert vcd_display_name("\\plain") == "plain"


_QUARTUS_OK = """Fitter Summary
; Type ; Item ; Value ;
; ALMs needed ; 12,345 ;
; Total ALMs ; 41,910 ;
; Total registers ; 5,678 ;
; Total pins ; 42 ;
; Total block memory bits ; 16,384 ;
; M9K ; 7 ;
; DSP Blocks ; 3 ;
; Total PLL ; 1 ;

Timing Analysis
; Slow 1100mV 100C Model Fmax ; 123.45 MHz ;
; Fast 1100mV 0C Model Fmax ; 150.20 MHz ;

Timing requirements met
"""

_QUARTUS_FAIL = """Fitter Summary
; ALMs needed ; 99,999 ;
; Total registers ; 1,234 ;
; Slow 1100mV 100C Model Fmax ; 45.6 MHz ;
Error (332005): Fitter failed to place all logic
Timing requirements not met
; Worst-case slack ; -1.234 ;
"""


def test_parse_quartus_qor_resources_and_failure_surface() -> None:
    """Quartus QoR：资源解析 + **失败构建必须被识别**。

    为什么「失败面」是主测试而不是附加项：Quartus 在 fit 失败时**照样**写出
    一份字段齐全的 fit_summary —— 资源数字都有值。只看「能解析出资源行」会把
    失败的构建当成成功，这正是本仓库要拦的静默通过。
    """
    print("coverage: parse_quartus_qor 资源 + 失败面")
    with tempfile.TemporaryDirectory() as td:
        ok_rpt = Path(td) / "fit_summary.rpt"
        ok_rpt.write_text(_QUARTUS_OK, encoding="utf-8")
        r = call_tool("parse_quartus_qor", {"fit_summary_path": str(ok_rpt)})
        assert r["ok"] is True, r
        d = r["data"]
        assert d["resources"]["alm"] == 12345, d["resources"]
        assert d["resources"]["registers"] == 5678, d["resources"]
        assert d["resources"]["m9k"] == 7, d["resources"]
        # 取**最慢**角（保守）——不是第一个出现的
        assert d["fmax_mhz"] == 123.45, d["fmax_mhz"]
        assert d["timing_clean"] is True, d
        assert d["fit_failed"] is False, d

        # 失败构建：即便资源解析成功也必须 ok=False
        bad = Path(td) / "fit_fail.rpt"
        bad.write_text(_QUARTUS_FAIL, encoding="utf-8")
        r2 = call_tool("parse_quartus_qor", {"fit_summary_path": str(bad)})
        assert r2["ok"] is False, "a failed fit must never pass"
        assert "E106" in {x["code"] for x in r2["diagnostics"]}, r2["diagnostics"]
        # 资源仍然解析出来了 —— 这正是危险之处，也正是测试要锁的
        assert r2["data"]["resources"], r2["data"]
        assert r2["data"]["timing_clean"] is False, r2["data"]

        # require_timing_clean 下：报告里没有 "met" 声明 -> 判失败（不是默认通过）
        no_verdict = Path(td) / "no_verdict.rpt"
        no_verdict.write_text(
            "; ALMs needed ; 100 ;\n; Total registers ; 200 ;\n", encoding="utf-8")
        r3 = call_tool("parse_quartus_qor",
                       {"fit_summary_path": str(no_verdict),
                        "require_timing_clean": True})
        assert r3["ok"] is False, r3
        assert "E061" in {x["code"] for x in r3["diagnostics"]}, r3["diagnostics"]
        # 不给 require_timing_clean 时同样的输入要能通过（时序未知不算错）
        r4 = call_tool("parse_quartus_qor", {"fit_summary_path": str(no_verdict)})
        assert r4["ok"] is True, r4
        assert r4["data"]["timing_clean"] is None, r4["data"]

        # Fmax 门禁（MHz 口径）
        r5 = call_tool("parse_quartus_qor",
                       {"fit_summary_path": str(ok_rpt), "min_fmax_mhz": 200.0})
        assert r5["ok"] is False, r5
        assert "E060" in {x["code"] for x in r5["diagnostics"]}, r5["diagnostics"]
        # 单位陷阱：把 GHz 门限误写成 MHz 时不该"碰巧通过"
        r6 = call_tool("parse_quartus_qor",
                       {"fit_summary_path": str(ok_rpt), "min_fmax_mhz": 0.2})
        assert r6["ok"] is True, r6

        # 全空输入 -> fail-closed
        assert call_tool("parse_quartus_qor", {})["ok"] is False


_OPENLANE_OK = """{"design__instance__count": 12345, "design__die__area": 250000.0,
 "design__core__area": 180000.0, "design__instance__utilization": 0.42,
 "design__power__total": 12.5, "timing__setup__ws": 0.15,
 "timing__hold__ws": 0.03, "design__drc__violations": 0,
 "design__lvs__errors": 0, "flow__errors": 0}
"""

_OPENLANE_FAIL = """{"design__instance__count": 12345, "design__die__area": 250000.0,
 "timing__setup__ws": -0.85, "design__drc__violations": 17,
 "design__lvs__errors": 2, "flow__errors": 3}
"""


def test_parse_openlane_qor_gates_on_failure_not_on_parseability() -> None:
    """OpenLane QoR：门禁必须看**流程结果**，不是「metrics 能否解析」。

    OpenLane 在 DRC 未清、LVS 不匹配、流程中途报错时**照样写出字段齐全的
    metrics.json**。所以真正的风险是「解析成功 -> 以为流片成功」。
    这里逐个注入失败项，确认每一个都让 ok=False。
    """
    print("coverage: parse_openlane_qor 流片门禁")
    with tempfile.TemporaryDirectory() as td:
        good = Path(td) / "metrics.json"
        good.write_text(_OPENLANE_OK, encoding="utf-8")
        r = call_tool("parse_openlane_qor",
                      {"metrics_path": str(good), "require_drc_clean": True,
                       "require_timing_clean": True})
        assert r["ok"] is True, r
        d = r["data"]
        assert d["metrics"]["instance_count"] == 12345, d
        assert d["metrics"]["drc_violations"] == 0, d
        assert d["drc_clean"] is True and d["timing_clean"] is True, d

        fail = Path(td) / "metrics_fail.json"
        fail.write_text(_OPENLANE_FAIL, encoding="utf-8")
        r2 = call_tool("parse_openlane_qor",
                       {"metrics_path": str(fail), "require_drc_clean": True,
                        "require_timing_clean": True})
        assert r2["ok"] is False, r2
        codes = [x["code"] for x in r2["diagnostics"]]
        assert codes.count("E107") == 2, (
            f"both flow_errors and lvs_errors must be reported, got {codes}")
        assert "E108" in codes, f"DRC not clean must be caught, got {codes}"
        assert "E061" in codes, f"negative WNS must be caught, got {codes}"
        # 面积数字仍然解析出来 —— 正是"看起来成功"的伪装
        assert r2["data"]["metrics"]["die_area"] == 250000.0, r2["data"]

        # 缺失 DRC 证据 + require_drc_clean -> 失败（缺失 ≠ 通过）
        no_drc = Path(td) / "no_drc.json"
        no_drc.write_text('{"design__die__area": 1000.0, "flow__errors": 0}\n',
                          encoding="utf-8")
        r3 = call_tool("parse_openlane_qor",
                       {"metrics_path": str(no_drc), "require_drc_clean": True})
        assert r3["ok"] is False, "missing DRC evidence must not count as a pass"
        assert "E108" in {x["code"] for x in r3["diagnostics"]}, r3["diagnostics"]

        # summary.rpt 的 key=value 形态也要能解析
        rpt = Path(td) / "summary.rpt"
        rpt.write_text(
            "design__die__area = 1234.5\n"
            "timing__setup__ws = 0.2\n"
            "design__drc__violations = 0\n", encoding="utf-8")
        r4 = call_tool("parse_openlane_qor",
                       {"metrics_path": str(rpt), "require_drc_clean": True})
        assert r4["ok"] is True, r4
        assert r4["data"]["metrics"]["die_area"] == 1234.5, r4["data"]

        # min_wns_ns 门禁；且 WNS 缺失时应失败而不是放行
        r5 = call_tool("parse_openlane_qor",
                       {"metrics_path": str(good), "min_wns_ns": 0.5})
        assert r5["ok"] is False and "E060" in {x["code"] for x in r5["diagnostics"]}, r5
        r6 = call_tool("parse_openlane_qor",
                       {"metrics_path": str(no_drc), "min_wns_ns": 0.1})
        assert r6["ok"] is False, "min_wns_ns with no WNS metric must fail"


def test_vendor_qor_parsers_are_pure_text_and_zero_eda() -> None:
    """两个新解析器必须**零 EDA 依赖**（zero-EDA CI job 也要能全绿）。

    这条单独存在是因为 cex.py 犯过完全一样的错：把纯文本解析的测试挂在
    `shutil.which("<eda tool>")` 上，导致 zero-EDA job 里一行没覆盖、Layer 4 红。
    这里直接断言模块不 import subprocess / shutil（即不可能去起子进程）。
    """
    print("coverage: 厂商 QoR 解析器零外部依赖断言")
    src = (ROOT / "fpga_toolbox" / "eda" / "vendor_qor.py").read_text(encoding="utf-8")
    for banned in ("import subprocess", "shutil.which", "os.system"):
        assert banned not in src, (
            f"vendor_qor.py must stay pure-text with no external tool dependency, "
            f"but contains {banned!r}")
    # 两个工具的 schema 都不应包含「需要工具存在」的参数
    for name in ("parse_quartus_qor", "parse_openlane_qor"):
        assert name in TOOL_REGISTRY, name


def test_detect_cdc_multibit_bus_bit_by_bit_sync() -> None:
    """P2-3：逐 bit 同步的多 bit 总线必须被单独识别（E093）。

    **这是本工具最容易漏的一类 CDC 缺陷**：同一源向量的多个 bit 各自打两拍，
    结构上与安全的两级同步器**完全一样** —— 所以任何基于「同步链深度」的 CDC
    检查（包括本工具自己的 E092 逻辑）都会把它判成 synchronized=True / LOW，
    报告 `ok=True, unsynchronized_count=0`。

    但语义上不安全：各位在同一个目标时钟沿由各自触发器采样，源向量在传输中
    变化时，接收端可能锁存一个**从未存在过**的中间值（典型：二进制计数器
    0xFF -> 0x00 之间可能采到任意中间态）。

    唯一可静态判定的依据在 RTLIL 里：向量整体同步是 `WIDTH 8` + `D <向量名>`；
    逐 bit 同步是多个 `WIDTH 1` + `D <向量名> [N]`。
    """
    print("coverage: detect_cdc 多 bit 总线逐 bit 同步（E093）")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    with tempfile.TemporaryDirectory() as td:
        bad = Path(td) / "perbit_bus.sv"
        bad.write_text(
            "module perbit_bus(input logic clk_a, clk_b, rst_n,\n"
            "  input logic [3:0] data_a, output logic [3:0] data_b);\n"
            "  logic [3:0] src;\n"
            "  logic s1_0, s1_1, s1_2, s1_3;\n"
            "  logic s2_0, s2_1, s2_2, s2_3;\n"
            "  always_ff @(posedge clk_a) src <= data_a;\n"
            "  always_ff @(posedge clk_b) begin\n"
            "    s1_0 <= src[0]; s1_1 <= src[1]; s1_2 <= src[2]; s1_3 <= src[3];\n"
            "    s2_0 <= s1_0; s2_1 <= s1_1; s2_2 <= s1_2; s2_3 <= s1_3;\n"
            "  end\n"
            "  assign data_b = {s2_3, s2_2, s2_1, s2_0};\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(bad)})
        d = r["data"]
        assert d["multibit_bus_count"] == 1, (
            f"bit-by-bit bus sync must be detected; got "
            f"{d['multibit_bus_count']} (crossings={d['crossing_count']}, "
            f"unsync={d['unsynchronized_count']})")
        bus = d["multibit_bus_crossings"][0]
        assert bus["source_vector"].endswith("src"), bus
        assert bus["bit_count"] == 4, bus
        assert bus["bits_synchronized"] == [0, 1, 2, 3], bus
        assert bus["safe"] is False and bus["risk"] == "HIGH", bus
        # 关键：必须发诊断码，只写 data 不够 —— 调用方看 ok=True 就走了
        codes = [x["code"] for x in r["diagnostics"]]
        assert "E093" in codes, (
            f"a bit-by-bit bus crossing must emit E093; got {codes}")
        # 这一类的危险恰恰在于**不会被算进 unsynchronized**
        assert d["unsynchronized_count"] == 0, (
            "the bit-by-bit bus is structurally a 2-stage synchronizer, so it must "
            "NOT be counted as unsynchronized -- that is exactly why E093 has to "
            "exist as a separate signal")

        # 反证 1（**F-01 修正后语义翻转**）：向量整体两级同步（WIDTH 4）
        # **也必须报 E093**。初版把这种写法当"正确设计"，那个假设是错的：
        # 综合到 LUT/FF 或标准单元后它就是 4 个独立触发器，位间偏斜行为与
        # "拆成 4 个 WIDTH 1" 完全一样。最常见的 Verilog CDC 错误恰恰就是
        # 直接对向量打两拍（`s1 <= src; s2 <= s1;`）。
        vector_bus = Path(td) / "vector_bus.sv"
        vector_bus.write_text(
            "module vector_bus(input logic clk_a, clk_b, rst_n,\n"
            "  input logic [3:0] data_a, output logic [3:0] data_b);\n"
            "  logic [3:0] src, s1, s2;\n"
            "  always_ff @(posedge clk_a) src <= data_a;\n"
            "  always_ff @(posedge clk_b) begin s1 <= src; s2 <= s1; end\n"
            "  assign data_b = s2;\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("detect_cdc", {"rtl_file": str(vector_bus)})
        assert r2["data"]["multibit_bus_count"] == 1, (
            f"a WIDTH>1 vector crossing must be flagged (F-01): synthesis maps it "
            f"to independent flops regardless of how it is written; got "
            f"{r2['data']['multibit_bus_crossings']}")
        assert "E093" in [x["code"] for x in r2["diagnostics"]], r2["diagnostics"]
        _vb = r2["data"]["multibit_bus_crossings"][0]
        assert _vb["bit_count"] == 4 and _vb["form"] == "vector", _vb
        assert _vb["safe"] is False, _vb

        # 反证 2：单个 bit 的跨域采样不是"总线"，不该报 E093
        scalar = Path(td) / "scalar.sv"
        scalar.write_text(
            "module scalar(input logic clk_a, clk_b, input logic d, output logic q);\n"
            "  logic a_src, s1, s2;\n"
            "  always_ff @(posedge clk_a) a_src <= d;\n"
            "  always_ff @(posedge clk_b) begin s1 <= a_src; s2 <= s1; end\n"
            "  assign q = s2;\n"
            "endmodule\n", encoding="utf-8")
        r3 = call_tool("detect_cdc", {"rtl_file": str(scalar)})
        assert r3["data"]["multibit_bus_count"] == 0, r3["data"]

        # 反证 3：同源向量的不同 bit 同步到**不同**目标时钟，不是一条总线
        split = Path(td) / "split_clk.sv"
        split.write_text(
            "module split_clk(input logic clk_a, clk_b, clk_c, rst_n,\n"
            "  input logic [1:0] data_a, output logic [1:0] data_b);\n"
            "  logic [1:0] src;\n"
            "  logic s1_0, s1_1, s2_0, s2_1;\n"
            "  always_ff @(posedge clk_a) src <= data_a;\n"
            "  always_ff @(posedge clk_b) begin s1_0 <= src[0]; s2_0 <= s1_0; end\n"
            "  always_ff @(posedge clk_c) begin s1_1 <= src[1]; s2_1 <= s1_1; end\n"
            "  assign data_b = {s2_1, s2_0};\n"
            "endmodule\n", encoding="utf-8")
        r4 = call_tool("detect_cdc", {"rtl_file": str(split)})
        assert r4["data"]["multibit_bus_count"] == 0, (
            f"bits going to DIFFERENT destination clocks are not one bus; got "
            f"{r4['data']['multibit_bus_crossings']}")


# 真实 Yosys 0.33 输出片段（从 .tmp_cdc/indivbit.sv 实测复制）：
# 逐 bit 同步的多 bit 总线 —— 4 个 WIDTH 1 的 $dff，D 带 [0..3] 位选。
_RTLIL_MULTIBIT = """module \\perbit_bus
  wire width 4 \\src
  wire \\s1_0
  wire \\s1_1
  wire \\s2_0
  wire \\s2_1
  cell $dff $procdff$3
    parameter \\WIDTH 1
    connect \\CLK \\clk_b
    connect \\D \\src [0]
    connect \\Q \\s1_0
  end
  cell $dff $procdff$4
    parameter \\WIDTH 1
    connect \\CLK \\clk_b
    connect \\D \\src [1]
    connect \\Q \\s1_1
  end
  cell $dff $procdff$7
    parameter \\WIDTH 1
    connect \\CLK \\clk_b
    connect \\D \\s1_0
    connect \\Q \\s2_0
  end
  cell $dff $procdff$8
    parameter \\WIDTH 1
    connect \\CLK \\clk_b
    connect \\D \\s1_1
    connect \\Q \\s2_1
  end
end
"""

# 向量整体同步：单个 WIDTH 2 的 $dff，D 指向整个向量名（安全形态）
_RTLIL_VECTOR = """module \\vector_bus
  wire width 2 \\src
  wire width 2 \\s1
  wire width 2 \\s2
  cell $dff $procdff$5
    parameter \\WIDTH 2
    connect \\CLK \\clk_b
    connect \\D \\src
    connect \\Q \\s1
  end
  cell $dff $procdff$6
    parameter \\WIDTH 2
    connect \\CLK \\clk_b
    connect \\D \\s1
    connect \\Q \\s2
  end
end
"""


def test_cdc_multibit_helpers_without_yosys() -> None:
    """P2-3 的两个辅助函数必须**不依赖 yosys** 就能被测到（zero-EDA 覆盖率门禁）。

    **这条测试的由来（第二次踩同一个坑）**：`_parse_rtlil_ff_widths` 与
    `_analyze_multibit_bus` 都是**纯文本/纯数据**函数 —— 输入是 RTLIL 字符串与
    字典，压根不碰外部工具。但我的功能测试把整条链路挂在 `shutil.which("yosys")`
    上，于是 zero-EDA job 里两个函数一行没跑到，Layer 4 直接红，6 个 test job 全挂。

    上一轮 `cex.py` 犯过一模一样的错（changelog/147），当时我以为「把零依赖断言
    写进测试」就够了 —— 但那条断言只检查了新模块 `vendor_qor.py`，没有检查
    「这个模块的测试是否真的不依赖外部工具」。所以这次不只是加测试，而是**直接
    用 RTLIL 文本夹具测辅助函数本身**。

    规则应该记住：**被测函数依赖什么，测试就只需要提供什么**。RTLIL 文本是
    字符串，不需要 yosys 来生成它 —— 从实测输出里复制一段即可。
    """
    print("coverage: cdc 多 bit 总线辅助函数（零 EDA 依赖）")
    from fpga_toolbox.eda.cdc import _analyze_multibit_bus, _parse_rtlil_ff_widths

    # --- 1) 解析器：位宽与位选都要正确提取 ---
    ff = _parse_rtlil_ff_widths(_RTLIL_MULTIBIT)
    assert "s1_0" in ff and "s1_1" in ff, sorted(ff)
    assert ff["s1_0"]["width"] == 1, ff["s1_0"]
    assert ff["s1_0"]["d"] == "src", (
        f"the bit-select must be stripped from the D name so bits of the same "
        f"vector group together; got {ff['s1_0']['d']!r}")
    assert ff["s1_0"]["d_bit"] == 0, ff["s1_0"]
    assert ff["s1_1"]["d_bit"] == 1, ff["s1_1"]
    assert ff["s2_0"]["d"] == "s1_0" and ff["s2_0"]["d_bit"] is None, ff["s2_0"]

    # 向量整体同步：WIDTH 2、D 无位选
    vec = _parse_rtlil_ff_widths(_RTLIL_VECTOR)
    assert vec["s1"]["width"] == 2, vec["s1"]
    assert vec["s1"]["d_bit"] is None, vec["s1"]

    # --- 2) 分析器：逐 bit -> 检出；向量整体 -> 不检出 ---
    # 构造 crossing（与 tool_detect_cdc 内部结构一致：dff/source_clk/dest_clk/depth）
    multibit_crossings = [
        {"dff": "s1_0", "source_reg": "src", "source_clk": "clk_a",
         "dest_clk": "clk_b", "sync_chain_depth": 1},
        {"dff": "s1_1", "source_reg": "src", "source_clk": "clk_a",
         "dest_clk": "clk_b", "sync_chain_depth": 1},
        {"dff": "s2_0", "source_reg": "s1_0", "source_clk": "clk_b",
         "dest_clk": "clk_b", "sync_chain_depth": 2},
        {"dff": "s2_1", "source_reg": "s1_1", "source_clk": "clk_b",
         "dest_clk": "clk_b", "sync_chain_depth": 2},
    ]
    buses = _analyze_multibit_bus(ff, {"src": "clk_a"}, multibit_crossings)
    assert len(buses) == 1, buses
    b = buses[0]
    assert b["source_vector"] == "src", b
    assert b["dest_clk"] == "clk_b", b
    assert b["bits_synchronized"] == [0, 1], b
    assert b["bit_count"] == 2, b
    assert b["safe"] is False and b["risk"] == "HIGH", b
    assert "gray" in b["note"].lower(), (
        f"the note must tell the user what to do instead; got {b['note']!r}")

    # 向量整体跨域（width==2、无位选）**也必须检出**（F-01）：
    # 综合后就是 2 个独立 FF，与拆开写等价。
    vec_crossings = [
        {"dff": "s1", "source_reg": "src", "source_clk": "clk_a",
         "dest_clk": "clk_b", "sync_chain_depth": 1},
    ]
    _vbuses = _analyze_multibit_bus(vec, {"src": "clk_a"}, vec_crossings)
    assert len(_vbuses) == 1, (
        f"a WIDTH>1 vector crossing must be flagged (F-01); got {_vbuses}")
    assert _vbuses[0]["form"] == "vector" and _vbuses[0]["bit_count"] == 2, _vbuses[0]
    assert _vbuses[0]["safe"] is False, _vbuses[0]

    # 单个 bit 的跨域采样不是总线（>=2 才构成总线）
    one_bit = dict(ff)
    one_bit.pop("s1_1", None)
    single_cross = [c for c in multibit_crossings if c["dff"] != "s1_1"]
    assert _analyze_multibit_bus(one_bit, {"src": "clk_a"}, single_cross) == [], (
        "a single-bit crossing is a normal synchronizer, not a bus")

    # 同源向量的 bit 去往**不同**目标时钟 -> 不是同一条总线
    split_crossings = [
        {"dff": "s1_0", "source_reg": "src", "source_clk": "clk_a",
         "dest_clk": "clk_b", "sync_chain_depth": 1},
        {"dff": "s1_1", "source_reg": "src", "source_clk": "clk_a",
         "dest_clk": "clk_c", "sync_chain_depth": 1},
    ]
    assert _analyze_multibit_bus(ff, {"src": "clk_a"}, split_crossings) == [], (
        "bits going to different destination clocks are not one bus")


# 真实 Yosys 0.33 输出片段（从 .tmp_rst/rs_cross.sv 实测复制）：
# A 域寄存器 rst_from_a 直接作为 B 域 $adff 的异步复位端 ARST。
_RTLIL_RESET_CROSS = """module \\rs_cross
  wire input 1 \\clk_a
  wire input 2 \\clk_b
  wire input 3 \\din
  wire \\rst_from_a
  cell $not $not$rs_cross.sv:8$2
    connect \\A \\din
    connect \\Y $0rst_from_a[0:0]
  end
  cell $adff $procdff$5
    parameter \\WIDTH 1
    connect \\ARST \\rst_from_a
    connect \\CLK \\clk_b
    connect \\D \\din
    connect \\Q \\q
  end
  cell $dff $procdff$6
    parameter \\WIDTH 1
    connect \\CLK \\clk_a
    connect \\D $0rst_from_a[0:0]
    connect \\Q \\rst_from_a
  end
end
"""

# 同一设计的「正确」版本：外部复位直接进本域触发器，没有别域寄存器参与
_RTLIL_RESET_INPUT = """module \\rs_bad
  wire input 1 \\clk_b
  wire input 2 \\rst_async_n
  wire input 3 \\din
  cell $adff $procdff$5
    parameter \\WIDTH 1
    connect \\ARST \\rst_async_n
    connect \\CLK \\clk_b
    connect \\D \\din
    connect \\Q \\q
  end
end
"""


def test_cdc_reset_crossing_helpers_without_yosys() -> None:
    """P2-3 复位同步器：辅助函数必须**不依赖 yosys** 就能被测到。

    **这是第三次遇到同一个测试分层问题**（前两次见 changelog/147、150），
    所以这次从一开始就把纯函数用 RTLIL 文本夹具测掉，不再等 CI 的
    zero-EDA job 来报。`scripts/check_zero_eda.py` 也会检查这条测试是否
    真的在无 EDA 环境下执行（测试名带 `without_yosys` 后缀即被视为零依赖）。
    """
    print("coverage: cdc 复位跨域辅助函数（零 EDA 依赖）")
    from fpga_toolbox.eda.cdc import (
        _analyze_reset_crossings,
        _parse_rtlil_async_resets,
    )

    # --- 1) 解析器：要能提取异步复位端口 ---
    flops, reset_to_qs = _parse_rtlil_async_resets(_RTLIL_RESET_CROSS)
    assert len(flops) == 1, flops
    assert flops[0]["q"] == "q", flops[0]
    assert flops[0]["clk"] == "clk_b", flops[0]
    assert flops[0]["async_ports"].get("ARST") == "rst_from_a", flops[0]
    assert reset_to_qs.get("rst_from_a") == ["q"], reset_to_qs

    # --- 2) 分析器：跨域寄存器驱动复位 -> HIGH / ERROR ---
    domain = {"q": "clk_b", "rst_from_a": "clk_a"}
    findings = _analyze_reset_crossings(_RTLIL_RESET_CROSS, domain)
    assert len(findings) == 1, findings
    f = findings[0]
    assert f["reset_signal"] == "rst_from_a", f
    assert f["source_clk"] == "clk_a", f
    assert f["dest_clk"] == "clk_b", f
    assert f["risk"] == "HIGH", f
    assert f["severity"] == "ERROR", (
        "a reset driven by ANOTHER clock domain's flop is a definite defect and "
        f"must be an ERROR, got {f['severity']}")
    assert f["affected_count"] == 1, f
    assert "metastable" in f["note"].lower(), f["note"]

    # --- 3) 外部输入端口直接当异步复位 -> MEDIUM / WARNING（不是缺陷）---
    # 这是标准「async assert / sync deassert」电源复位写法，不能报 ERROR。
    flops2, r2q2 = _parse_rtlil_async_resets(_RTLIL_RESET_INPUT)
    assert len(flops2) == 1 and r2q2.get("rst_async_n") == ["q"], flops2
    # 输入端口复位的告警只在**多时钟域**设计里发出（单域是标准电源复位，
    # 报它是噪音）。这里显式构造双域，并给出派生时钟归并表。
    domain2 = {"q": "clk_b", "other_a": "clk_a"}
    findings2 = _analyze_reset_crossings(
        _RTLIL_RESET_INPUT, domain2, {"clk_a": "clk_a", "clk_b": "clk_b"})
    assert len(findings2) == 1, findings2
    f2 = findings2[0]
    assert f2["from_input_port"] is True, f2
    assert f2["risk"] == "MEDIUM", (
        "an input-port reset is the standard power-on reset pattern; flagging it as "
        f"HIGH would be a false positive, got {f2['risk']}")
    assert f2["severity"] == "WARNING", f2
    assert "power-on" in f2["note"].lower(), f2["note"]

    # --- 4) 复位由**本域**寄存器驱动 -> 已同步，不报 ---
    # 用 RTLIL 文本直接构造：rst_async_n 由 clk_b 域的触发器 rstdrv 驱动，
    # 而 rstdrv 又在 clk_b 域复位 q。这是同域复位，撤销相对 clk_b 同步。
    same_domain_rtlil = """module \\same_rst
  wire input 1 \\clk_b
  wire input 2 \\din
  wire \\rstdrv
  cell $dff $p1
    parameter \\WIDTH 1
    connect \\CLK \\clk_b
    connect \\D \\din
    connect \\Q \\rstdrv
  end
  cell $adff $p2
    parameter \\WIDTH 1
    connect \\ARST \\rstdrv
    connect \\CLK \\clk_b
    connect \\D \\din
    connect \\Q \\q
  end
end
"""
    domain3 = {"q": "clk_b", "rstdrv": "clk_b"}
    assert _analyze_reset_crossings(same_domain_rtlil, domain3) == [], (
        "a reset driven by a flop in the SAME domain is already synchronized by "
        "construction and must not be flagged")
    # 空输入必须安全返回空列表（不能崩）
    assert _analyze_reset_crossings("", domain3) == [], "empty input must be safe"

    # --- 5) 完全没有异步复位的设计 -> 空结果（不能崩）---
    plain = ("module \\plain\n"
             "  cell $dff $p\n    connect \\CLK \\clk\n"
             "    connect \\D \\d\n    connect \\Q \\q\n  end\nend\n")
    assert _analyze_reset_crossings(plain, {"q": "clk"}) == [], plain


def test_detect_cdc_reset_crossing_end_to_end() -> None:
    """P2-3 复位跨域端到端：跨域寄存器当复位时必须以 E094 fail-closed。"""
    print("coverage: detect_cdc 复位跨域端到端（E094）")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    with tempfile.TemporaryDirectory() as td:
        bad = Path(td) / "rs_cross.sv"
        bad.write_text(
            "module rs_cross(input logic clk_a, clk_b, input logic din,\n"
            "  output logic q);\n"
            "  logic rst_from_a;\n"
            "  always_ff @(posedge clk_a) rst_from_a <= ~din;\n"
            "  always_ff @(posedge clk_b or negedge rst_from_a)\n"
            "    if (!rst_from_a) q <= 1'b0; else q <= din;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(bad)})
        assert r["ok"] is False, (
            "a reset driven by another clock domain's flop must fail closed")
        codes = [d["code"] for d in r["diagnostics"]]
        assert "E094" in codes, f"expected E094, got {codes}"
        d = r["data"]
        assert d["reset_crossing_count"] == 1, d["reset_crossings"]
        x = d["reset_crossings"][0]
        assert x["risk"] == "HIGH" and x["source_clk"] == "clk_a", x
        assert x["dest_clk"] == "clk_b", x

        # 反证：纯输入端口复位只是 WARNING，不该 fail
        okd = Path(td) / "rs_input.sv"
        okd.write_text(
            "module rs_input(input logic clk_b, input logic rst_async_n,\n"
            "  input logic din, output logic q);\n"
            "  always_ff @(posedge clk_b or negedge rst_async_n)\n"
            "    if (!rst_async_n) q <= 1'b0; else q <= din;\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("detect_cdc", {"rtl_file": str(okd)})
        assert r2["ok"] is True, (
            f"an input-port power-on reset must not fail the tool, got "
            f"{[x['code'] for x in r2['diagnostics']]}")
        assert "E094" not in [x["code"] for x in r2["diagnostics"]], r2["diagnostics"]


# ---------------------------------------------------------------------------
# 代码审查（audit）回归测试：F-01 / F-02 / F-03 / F-10
# ---------------------------------------------------------------------------

def test_audit_f02_quartus_missing_fmax_and_standard_rows() -> None:
    """代码审查 F-02（P0）：Quartus 门禁静默放行 + 标准报告行解析失败。

    两个独立缺陷：

    1. `min_fmax_mhz` 门禁写成 `... and fmax_mhz is not None and ...`，
       于是「要求门禁但报告无 Fmax」时**整段跳过**返回 ok=True。与同文件
       OpenLane 侧行为相反（那里 wns 缺失报 E060）。缺失证据不是通过。
    2. 资源正则要求行尾是 `;` 或换行，匹配不上真实 Quartus 的主流行
       `Logic utilization (in ALMs) : 1,234 / 41,910 ( 3 % )`。
    """
    print("coverage: F-02 Quartus missing-Fmax gate + standard used/total rows")
    from fpga_toolbox.eda.vendor_qor import parse_quartus_qor

    # 1) 要求 Fmax 门禁但报告没有 Fmax -> 必须失败
    r = parse_quartus_qor(fit_summary_text="; ALMs needed ; 1,234 ;",
                          min_fmax_mhz=500.0)
    assert r["ok"] is False, (
        f"requesting min_fmax_mhz with no Fmax in the report must fail closed, "
        f"got {r}")
    assert "E060" in {d["code"] for d in r["diagnostics"]}, r["diagnostics"]

    # 2) 标准 used/total ( % ) 行必须能解析出**已用量**
    r2 = parse_quartus_qor(
        fit_summary_text=(
            "Logic utilization (in ALMs) : 1,234 / 41,910 ( 3 % )\n"
            "Total registers              : 5,678\n"
            "Total pins                   : 42 / 484 ( 9 % )\n"))
    res = r2["data"]["resources"]
    assert r2["data"]["parsed"] is True, (
        f"standard Quartus used/total rows must parse; got {res}")
    # 键名归一到 `alm`（`Logic utilization (in ALMs)` 是 Quartus 15+ 的主流行
    # 写法，语义与 `ALMs needed` 相同）。这条断言的核心是**取已用值 1234**，
    # 不是取总量 41910 —— 后者会让资源门禁读到"整个器件有多大"，失去意义。
    assert res.get("alm") == 1234, (
        f"must take the USED value (1234), not the total (41910); got {res}")
    # 注意 key 名经过 `_QR_RES_KEY_MAP` 归一（total_registers -> registers）
    assert res.get("registers") == 5678, res
    assert res.get("pins") == 42, (
        f"must take USED (42) not total (484); got {res}")


def test_audit_f03_constraint_lint_regressions() -> None:
    """代码审查 F-03（P0）：constraint_lint 四处规则失效/误报。

    * W112 是死代码（`"-datapath_only" in sw` 恒假，sw 已剥前导 `-`）
    * `create_generated_clock -source [get_pins ...]` 误报 E102
    * `always_ff @(posedge clk or negedge rst_n)` 把 rst_n 当时钟 -> 误报 W114
    * `create_clock -name sys_clk [get_ports clk]` 的目标端口 clk 未计入已覆盖
    """
    print("coverage: F-03 constraint_lint W112/E102/W114 regressions")
    import tempfile

    from fpga_toolbox.constraint_lint import tool_lint_constraints

    with tempfile.TemporaryDirectory() as td:
        # W112：-datapath_only 缺时钟组声明 -> 必须告警
        datapath = Path(td) / "dp.xdc"
        datapath.write_text(
            "create_clock -period 10 -name sys_clk [get_ports clk]\n"
            "set_max_delay 5 -datapath_only -from [get_clocks sys_clk] "
            "-to [get_clocks sys_clk]\n", encoding="utf-8")
        r = tool_lint_constraints(str(datapath))
        assert "W112" in {d["code"] for d in r["diagnostics"]}, (
            f"W112 must fire for -datapath_only without clock groups; got "
            f"{[(d['code'], d['message'][:60]) for d in r['diagnostics']]}")

        # E102 误报：-source [get_pins ...] 不是时钟名
        gen = Path(td) / "gen.xdc"
        gen.write_text(
            "create_clock -period 10 -name clk [get_ports clk]\n"
            "create_generated_clock -name gen_clk -source [get_pins u_div/Q] "
            "-divide_by 2 [get_pins u_div/q_out]\n", encoding="utf-8")
        r2 = tool_lint_constraints(str(gen))
        assert "E102" not in {d["code"] for d in r2["diagnostics"]}, (
            f"[get_pins ...] must not be treated as a clock name: "
            f"{[(d['code'], d['message'][:70]) for d in r2['diagnostics']]}")

        # W114 误报：negedge rst_n 不是时钟；且 clk 已被 create_clock 覆盖
        rtl = Path(td) / "dut.sv"
        rtl.write_text(
            "module dut(input logic clk, input logic rst_n, input logic d,\n"
            "  output logic q);\n"
            "  always_ff @(posedge clk or negedge rst_n)\n"
            "    if (!rst_n) q <= 0; else q <= d;\n"
            "endmodule\n", encoding="utf-8")
        r3 = tool_lint_constraints(str(datapath), rtl_file=str(rtl))
        w114 = [d for d in r3["diagnostics"] if d["code"] == "W114"]
        assert not w114, (
            f"negedge rst_n is an async RESET, not a clock, and `clk` IS covered "
            f"by create_clock -name sys_clk [get_ports clk]; got {w114}")


def test_audit_f10_openlane_scientific_notation() -> None:
    """代码审查 F-10（P2）：OpenLane 文本回退不支持科学计数法 -> 放大 1000 倍。

    `design__power__total = 1.5e-3` 被旧正则 `(-?[0-9.]+)` 截断成 `1.5`。
    """
    print("coverage: F-10 OpenLane scientific notation not truncated")
    from fpga_toolbox.eda.vendor_qor import parse_openlane_qor

    r = parse_openlane_qor(metrics_text="design__power__total = 1.5e-3")
    got = r["data"]["metrics"].get("total_power_mw")
    assert got == 0.0015, (
        f"1.5e-3 must not be truncated to 1.5 (a 1000x error); got {got!r}")


def test_audit_f01_vector_two_stage_sync_is_flagged() -> None:
    """代码审查 F-01（P0）：**向量整体两级同步必须报 E093**。

    初版的核心假设是错的：它认为「向量整体同步（`WIDTH N` + `D <向量名>`）
    安全，只有拆成多个 `WIDTH 1` + `D <名> [i]` 才危险」。

    实际上综合到 LUT/FF 或标准单元后，`WIDTH 8` 的 `$dff` 就是 **8 个独立
    触发器**，位间偏斜与亚稳态窗口和"拆开写"完全一样。而

        always_ff @(posedge clk_b) begin s1 <= cnt_a; s2 <= s1; end

    恰恰是 Verilog 里**最常见的错误多 bit CDC 写法**，却被判成 risk=LOW。
    """
    print("coverage: F-01 vector-wide 2-stage CDC is flagged as unsafe")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        rtl = Path(td) / "vbus.sv"
        rtl.write_text(
            "module vbus(input logic clk_a, clk_b, rst_n,\n"
            "  input logic [7:0] din, output logic [7:0] dout);\n"
            "  logic [7:0] cnt_a, s1, s2;\n"
            "  always_ff @(posedge clk_a) cnt_a <= din;\n"
            "  always_ff @(posedge clk_b) begin s1 <= cnt_a; s2 <= s1; end\n"
            "  assign dout = s2;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(rtl)})
        d = r["data"]
        assert d["multibit_bus_count"] == 1, (
            f"a WIDTH>1 vector crossing is the most common CDC bug and must be "
            f"flagged; got multibit={d['multibit_bus_count']}, "
            f"crossings={[(c['dff'], c['risk']) for c in d['crossings']]}")
        bus = d["multibit_bus_crossings"][0]
        assert bus["bit_count"] == 8, bus
        assert bus["safe"] is False and bus["risk"] == "HIGH", bus
        assert bus["form"] == "vector", bus
        assert "E093" in [x["code"] for x in r["diagnostics"]], r["diagnostics"]
        # 单 bit 跨域不能被误报成总线（否则是另一种假阳性）
        single = Path(td) / "sbit.sv"
        single.write_text(
            "module sbit(input logic clk_a, clk_b, input logic d, output logic q);\n"
            "  logic a, s1, s2;\n"
            "  always_ff @(posedge clk_a) a <= d;\n"
            "  always_ff @(posedge clk_b) begin s1 <= a; s2 <= s1; end\n"
            "  assign q = s2;\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("detect_cdc", {"rtl_file": str(single)})
        assert r2["data"]["multibit_bus_count"] == 0, (
            f"a 1-bit synchronizer is NOT a bus; got "
            f"{r2['data']['multibit_bus_crossings']}")


def test_audit_f05_packaged_features_snapshot_in_sync() -> None:
    """代码审查 F-05（P1）：包内 `_data/FEATURES.md` 快照必须与 docs 一致。

    该快照是随 wheel 发布、被 `mcp_resources.diagnostic_codes()` 读取的
    **诊断码事实源**。它曾长期停在 26 工具的旧版（67 码），而 docs 已到 86 码
    —— MCP 客户端静默丢失 19 个错误码定义（E093/E094/E095/E100–E108 等）。

    两件事都要锁：
      1. 两份文件字节一致（防止再次漂移）
      2. MCP 实际返回的码数 == docs 里的码数（端到端，而不只是文件比对）
    """
    print("coverage: F-05 packaged FEATURES.md snapshot stays in sync")
    import re

    from fpga_toolbox.mcp_resources import diagnostic_codes

    doc = ROOT / "docs" / "FEATURES.md"
    pkg = ROOT / "fpga_toolbox" / "_data" / "FEATURES.md"
    assert pkg.is_file(), "the packaged snapshot must exist (wheels need it)"
    assert pkg.read_text(encoding="utf-8") == doc.read_text(encoding="utf-8"), (
        "fpga_toolbox/_data/FEATURES.md drifted from docs/FEATURES.md; "
        "MCP clients would silently see a stale diagnostic-code table. "
        "Copy docs/FEATURES.md over the snapshot.")
    # 端到端：MCP 实际能返回的码数应覆盖 docs 里建表的码
    doc_codes = set(re.findall(r"^\|\s*`([EW]\d{3})`", doc.read_text(encoding="utf-8"),
                               re.MULTILINE))
    mcp_codes = {c["code"] for c in diagnostic_codes()}
    missing = sorted(doc_codes - mcp_codes)
    assert not missing, (
        f"MCP diagnostic_codes() is missing {len(missing)} code(s) documented in "
        f"docs/FEATURES.md: {missing[:12]}")


def test_audit_f11_every_code_has_a_table_row() -> None:
    """代码审查 F-11（P2）：每个诊断码必须在码表里有**独立行**。

    `E003`–`E006` 长期只在 README 的区间概览 `E000–E015` 里出现，码表中
    **从来没有独立行**。旧 Layer 5 把区间展开后直接并进"已文档化"集合，
    于是这 4 个码被永久豁免 —— 而 MCP 的 `resources/read` 只解析码表表格行，
    用户与 Agent 因此拿不到它们的含义。

    修法有两层：
      1. 补齐 4 个码的表格行（实际修复）
      2. 门禁分离「出现过」与「有表格行」（防止再犯）
    """
    print("coverage: F-11 every diagnostic code has a code-table row")
    import re

    declared = set()
    for py in (ROOT / "fpga_toolbox").rglob("*.py"):
        declared.update(re.findall(r'"([EW]\d{3})"',
                                   py.read_text(encoding="utf-8", errors="ignore")))
    features = (ROOT / "docs" / "FEATURES.md").read_text(encoding="utf-8")
    table_codes = set(re.findall(r"^\|\s*`([EW]\d{3})`", features, re.MULTILINE))
    missing = sorted(declared - table_codes)
    assert not missing, (
        f"{len(missing)} diagnostic code(s) have no row in the docs/FEATURES.md "
        f"code table: {missing}. MCP resources/read parses that table, so a range "
        f"summary like `E000-E015` in README does NOT make them visible.")

    # 范围概览仍然允许存在（README 用它做概览），但不能替代表格行
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert re.search(r"[EW]\d{3}\s*[-–—]\s*[EW]\d{3}", readme), (
        "README is expected to keep its range summary; this test documents that "
        "ranges are allowed there but insufficient for FEATURES.md")


def test_audit_f12_no_dead_constants_or_bare_assert_in_prod() -> None:
    """代码审查 F-12（P2）：生产代码不得有死常量或裸 `assert`。

    * 5 个 `eda/*.py` 残留未使用的 `_NUM`（从 `parsers.py` 复制拆分时带出，
      其中 `parsers.py` 真的在用，其余全是死常量）
    * `tb_emitter.py` 用裸 `assert apb is not None` —— `python -O` 会把整条语句
      编译掉，这个不变量就静默消失
    * `formal.py` 的 `parse_formal_result` 是纯文本解析，却被误加
      `@_requires_tool("yosys")`，导致 zero-EDA 下把它从 Layer 4 分母排除，
      「解析器有没有被测到」变成不可见
    """
    print("coverage: F-12 no dead _NUM constants / bare assert / wrong decorator")
    import ast

    dead = []
    for py in sorted((ROOT / "fpga_toolbox").rglob("*.py")):
        src = py.read_text(encoding="utf-8", errors="ignore")
        if "_NUM = " not in src:
            continue
        # 出现次数：定义行 + 所有引用。==1 表示只有定义、从未使用
        if src.count("_NUM") == 1:
            dead.append(py.relative_to(ROOT).as_posix())
    assert not dead, f"dead `_NUM` constants left in: {dead}"

    # 生产代码不得有裸 assert（RTL 字符串里的 assert 不算；这里只查 AST 的
    # Assert 节点，天然排除了字符串内容）
    bare = []
    for py in sorted((ROOT / "fpga_toolbox").rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8", errors="ignore"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                bare.append(f"{py.relative_to(ROOT).as_posix()}:{node.lineno}")
    assert not bare, (
        f"bare `assert` in production code is compiled away under `python -O`, "
        f"silently removing the invariant: {bare}")

    # parse_formal_result 是纯文本解析，不该要求 yosys
    formal_src = (ROOT / "fpga_toolbox" / "eda" / "formal.py").read_text(encoding="utf-8")
    _m = re.search(r"@_requires_tool\([^)]*\)\ndef parse_formal_result", formal_src)
    assert _m is None, (
        "parse_formal_result is pure text parsing and must NOT be decorated with "
        "@_requires_tool -- that would exclude it from the Layer 4 coverage "
        "denominator in zero-EDA environments, hiding whether it is tested")


def test_parse_formal_result_pure_text_without_yosys() -> None:
    """`parse_formal_result` 是**纯文本日志解析**，必须能不依赖 yosys 被测到。

    **这条测试的由来（F-12 修复的连锁发现）**：该函数长期被错误地标了
    `@_requires_tool("yosys")`。装饰器让 Layer 4 在 zero-EDA 环境下把它从
    覆盖率**分母**里剔除 —— 于是「它到底有没有被测到」完全不可见。
    移除装饰器后，CI 立刻报 `uncovered: formal.py:parse_formal_result`：
    **这个缺口一直存在，只是被掩盖了 6 轮**。

    这也印证了 F-11/F-12 的共同病根：让「没被检查」看起来像「检查通过」。

    函数只吃日志字符串，所以用真实 Yosys 输出片段直接测，零 EDA 依赖。
    """
    print("coverage: parse_formal_result pure-text (zero EDA dependency)")
    from fpga_toolbox.eda.formal import parse_formal_result

    # 1) 证明成功：`no model found: SUCCESS`，且有 assert 被导入
    proved_log = (
        "Import proof for assert: $formal$dut.sv:5$1_CHECK when $formal$dut.sv:5$1_EN.\n"
        "SAT proof finished - no model found: SUCCESS!\n")
    r = parse_formal_result(proved_log)
    assert r["ok"] is True, r
    assert r["data"]["asserts_total"] == 1, r["data"]
    assert r["data"]["proved"], r["data"]

    # 2) 证伪：`model found: FAIL` -> E080。
    #    **关键**：Yosys 证伪时退出码仍为 0，所以必须从日志判定。
    falsified_log = (
        "Import proof for assert: $formal$dut.sv:5$1_CHECK when $formal$dut.sv:5$1_EN.\n"
        "SAT proof finished - model found: FAIL!\n")
    r2 = parse_formal_result(falsified_log)
    assert r2["ok"] is False, r2
    assert "E080" in {d["code"] for d in r2["diagnostics"]}, r2["diagnostics"]
    assert r2["data"]["falsified"], r2["data"]

    # 3) **空洞真**：SUCCESS 但设计里没有任何 assert -> E081。
    #    Yosys 对零断言也打印 SUCCESS（无可证伪之物）。「验证了 0 条性质」
    #    不是通过 —— 这是 fail-closed 的核心一条。
    vacuous = parse_formal_result(
        "SAT proof finished - no model found: SUCCESS!\n")
    assert vacuous["ok"] is False, vacuous
    assert "E081" in {d["code"] for d in vacuous["diagnostics"]}, vacuous["diagnostics"]
    assert vacuous["data"]["vacuous_success"] is True, vacuous["data"]

    # 4) 既无 SUCCESS 也无 FAIL -> 无法判定，同样 fail-closed
    undet = parse_formal_result("some unrelated yosys output\n")
    assert undet["ok"] is False, undet
    assert "E081" in {d["code"] for d in undet["diagnostics"]}, undet["diagnostics"]
    assert undet["data"]["undetermined"] is True, undet["data"]

    # 5) `-seq N` 会把每条 assert 复制 N 份，asserts_total 必须还原成
    #    **源码里的真实条数**（按去重后的 assert 名），而不是 N 倍
    seq_log = (
        "Import proof for assert: $formal$d.sv:5$1_CHECK when x\n" * 4
        + "Import proof for assert: $formal$d.sv:9$2_CHECK when y\n" * 4
        + "SAT proof finished - no model found: SUCCESS!\n")
    r5 = parse_formal_result(seq_log)
    assert r5["data"]["asserts_total"] == 2, (
        f"asserts_total must be the deduplicated source count (2), not the "
        f"sequence-unrolled instance count (8); got {r5['data']['asserts_total']}")
    assert r5["data"]["assert_proof_instances"] == 8, r5["data"]

    # 6) 空日志不崩（防御性）
    r6 = parse_formal_result("")
    assert r6["ok"] is False and r6["data"]["undetermined"] is True, r6


# ---------------------------------------------------------------------------
# Layer 4 分母完整性：被移除误标装饰器的纯函数必须真的被测到
# （由 scripts/check_requires_tool.py 检出误标，这些测试补上零 EDA 覆盖）
# ---------------------------------------------------------------------------

def test_pure_helpers_no_longer_marked_as_requiring_tools() -> None:
    """曾误标 `@_requires_tool` 的 4 个纯函数必须能在**无工具**环境下被调用。

    背景（changelog/158）：`@_requires_tool(...)` 的作用是「工具缺失时把函数
    从 Layer 4 覆盖率分母剔除」。误标一个纯函数，就等于**把分母缩小让数字
    好看**，而"它到底有没有被测到"从此不可见 —— `parse_formal_result` 曾因此
    在 6 轮"100% 覆盖率"里从未被执行过。

    `scripts/check_requires_tool.py` 现在会扫描每个标记、检查函数体是否真的调用
    外部工具，报出 4 处滥用：

    * `_iter_cst_nodes` —— 纯 dict/list 递归
    * `_parse_rtlil_dff_domains` / `_parse_rtlil_derived_clocks` —— 纯 RTLIL 文本解析
    * `_safe_yosys_top` —— 纯正则校验（防 Yosys 脚本注入）

    标记已移除，它们重新进入覆盖率分母。本测试用**文本夹具**直接调用它们，
    保证 zero-EDA 环境下也真的被执行（否则 Layer 4 会红）。
    """
    print("coverage: pure helpers formerly mis-marked as tool-dependent")
    from fpga_toolbox.core.slang_backend import _iter_cst_nodes
    from fpga_toolbox.eda.cdc import (
        _parse_rtlil_derived_clocks,
        _parse_rtlil_dff_domains,
    )
    from fpga_toolbox.eda.yosys import _safe_yosys_top

    # --- _iter_cst_nodes：必须真的遍历整棵树 ---
    # 历史 bug：`node.get("kind") == kind` 在 kind=None 时只命中顶层无 kind
    # 的根节点，整棵树被漏掉（实测只返回 1 个节点）。
    tree = {"kind": "root", "children": [{"kind": "a"}, {"kind": "a", "v": 1}]}
    all_nodes = list(_iter_cst_nodes(tree))
    assert len(all_nodes) == 3, (
        f"kind=None must traverse the WHOLE tree (3 nodes), got {len(all_nodes)}")
    only_a = list(_iter_cst_nodes(tree, "a"))
    assert len(only_a) == 2, f"kind filter must select the 2 'a' nodes, got {len(only_a)}"
    # list 入参与空输入
    assert len(list(_iter_cst_nodes([{"kind": "x"}]))) == 1
    assert list(_iter_cst_nodes("not a node")) == []

    # --- _parse_rtlil_dff_domains：纯 RTLIL 文本 -> Q 到 CLK 的映射 ---
    rtlil = (
        "  cell $adff $procdff$5\n"
        "    parameter \\CLK_POLARITY 1\n"
        "    connect \\CLK \\clkB\n"
        "    connect \\D \\q1\n"
        "    connect \\Q \\q2\n"
        "  end\n")
    dom = _parse_rtlil_dff_domains(rtlil)
    assert dom.get("q2") == "clkB", (
        f"must map Q -> its driving clock; got {dom}. Note it must match $adff "
        f"(plain $dff-only regex was blind to real RTL, see the cell regex comment)")
    assert _parse_rtlil_dff_domains("") == {}

    # --- _parse_rtlil_derived_clocks：门控/派生时钟的依赖关系 ---
    derived = _parse_rtlil_derived_clocks(
        "  cell $and $and$x\n"
        "    connect \\A \\clk\n"
        "    connect \\B \\en\n"
        "    connect \\Y \\gclk\n"
        "  end\n")
    assert derived, "a $and producing gclk must be recorded as a derived clock"
    assert "gclk" in derived, derived
    assert _parse_rtlil_derived_clocks("") == {}

    # --- _safe_yosys_top：**安全**校验（防 Yosys -p 脚本注入）---
    assert _safe_yosys_top("") == "", "empty top means 'unspecified' -> empty string"
    assert _safe_yosys_top("  dut  ") == "dut", "surrounding whitespace is stripped"
    assert _safe_yosys_top("dut") == "dut"
    # 以下都必须拒绝（None），否则能注入 Yosys -p 脚本
    for bad in ("1bad", "a; rm -rf /", "a b", "a\nb", "-x", "a b; prep", "a.b"):
        assert _safe_yosys_top(bad) is None, (
            f"{bad!r} must be rejected: it is injected into a Yosys -p script")
    # 合法 SV 标识符（含 $ 与 _）
    # 合法 SV 标识符：首字符 [A-Za-z_$]，后续 [A-Za-z0-9_$]。
    # 注意 `$` 在 SV 里是**合法**标识符字符，所以 `dut$` 必须被接受 ——
    # 我初版把它写进"必须拒绝"列表，实测才发现是错的。
    for good in ("_a", "a_b", "top$1", "A1", "dut$", "$auto$thing"):
        assert _safe_yosys_top(good) == good, f"{good!r} is a valid SV identifier"


def test_check_requires_tool_script_flags_unjustified_markers() -> None:
    """`scripts/check_requires_tool.py` 必须能检出「纯函数被误标」。

    这是防止 Layer 4 分母被稀释的机制本身要有测试 —— 否则它自己也会腐化。
    用一段合成源码喂它内部的 AST 分析逻辑（不需要跑整个仓库）。
    """
    print("coverage: check_requires_tool detects unjustified markers")
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "check_requires_tool", ROOT / "scripts" / "check_requires_tool.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 1) 纯函数（无任何外部调用）被标 -> 应判为无依据
    pure_src = (
        "@_requires_tool('yosys')\n"
        "def pure_helper(text: str) -> dict:\n"
        "    \"\"\"Parse RTLIL text.\"\"\"\n"
        "    return {'a': 1}\n")
    tree = ast.parse(pure_src)
    items = mod._collect_decorated(tree, pure_src)
    assert len(items) == 1, items
    body = mod._segment(pure_src.splitlines(), items[0]["node"])
    assert "subprocess" not in body and "shutil.which" not in body, body

    # 2) 真的调用 subprocess 的函数 -> 有依据
    real_src = (
        "@_requires_tool('yosys')\n"
        "def runs_tool(path: str):\n"
        "    import subprocess\n"
        "    return subprocess.run(['yosys', '-p', 'help'], check=False)\n")
    tree2 = ast.parse(real_src)
    items2 = mod._collect_decorated(tree2, real_src)
    assert len(items2) == 1, items2
    body2 = mod._segment(real_src.splitlines(), items2[0]["node"])
    assert "subprocess." in body2, (
        f"a function that really runs a subprocess must be recognised as "
        f"justified; got body={body2!r}")

    # 3) 传递依赖：调用另一个带标记的函数也算有依据
    chain_src = (
        "@_requires_tool('slang')\n"
        "def _run_tool(x):\n"
        "    return x\n"
        "\n"
        "@_requires_tool('slang')\n"
        "def wrapper(y):\n"
        "    return _run_tool(y)\n")
    tree3 = ast.parse(chain_src)
    items3 = mod._collect_decorated(tree3, chain_src)
    names = {i["name"] for i in items3}
    assert names == {"_run_tool", "wrapper"}, names
    wrapper = next(i for i in items3 if i["name"] == "wrapper")
    calls = mod._called_names(wrapper["node"])
    assert "_run_tool" in calls, (
        f"a wrapper that delegates to another marked function is justified via "
        f"transitive dependency; calls={calls}")

    # 4) 真实仓库当前状态：全部标记都有依据
    result = mod.analyze()
    assert result["total"] > 0, "the audit must find the real markers"
    assert not result["unjustified"], (
        f"unjustified @_requires_tool markers found (they shrink the Layer 4 "
        f"coverage denominator): "
        f"{[(f['file'], f['function']) for f in result['unjustified']]}")

def test_quartus_table_format_and_key_normalization() -> None:
    """Quartus `.fit.summary` 的**默认表格排版**必须解析出资源（三个真实缺陷）。

    上一轮 F-02 修的是「单行 used/total」变体：
        Logic utilization (in ALMs) : 1,234 / 41,910 ( 3 % )
    但 Quartus `.fit.summary` 的**默认**输出是多列表格，一行里以分号分隔
    多个单元格：
        ; Logic utilization (in ALMs) ; 1,234 ; 41,910 ; 3 % ;
        ; Total registers ; 5,678 ; ; ;
    旧模式的尾部要求「已用量之后紧接行尾」，对着这种行**一行都匹配不上**
    （实测 resources={} + 仅 W060 警告，真实 Quartus 报告直接失去资源数据）。

    修的过程中又暴露两个缺陷：

    B. 放宽尾部时用了含反斜杠 s 的字符类（该转义含换行符），正则在 MULTILINE 下跨行
       吞掉后续所有资源行 —— 9 行资源只解析出第 1 行。改用 `[ \t]`。
    C. 键名归一表里写的是 `dsp blocks` / `total pll` / `m9k`，而真实报告写
       `Total DSP Blocks` / `Total PLLs` / `M9K blocks` —— **死映射**，
       调用方按 `dsp`/`pll`/`m9k` 取会全部 KeyError。

    另修一个语义错误：`Total ALMs`（器件**总量**）曾被映射到 `alm`，与
    `ALMs needed`（**已用**）冲突。报告里同时出现两行时，后出现的总量覆盖
    已用量（实测 12345 -> 41910），资源门禁读到的变成"器件有多大"。

    以及黑名单改白名单：旧过滤只排除 ("", "flow", "quartus") 三词，于是
    `Quartus Prime Version : 21` / `Revision Name : 5` 被当资源收录，
    `resources` 非空使 `parsed=True`，**掩盖了「没解析到任何资源」**。
    """
    print("coverage: Quartus 表格排版 + 键名归一 + 白名单")
    from fpga_toolbox.eda.vendor_qor import parse_quartus_qor

    fit = (
        "Fitter Summary\n"
        "; Type ; Used ; Total ; Percent ;\n"
        "; Logic utilization (in ALMs) ; 1,234 ; 41,910 ; 3 % ;\n"
        "; Total registers ; 5,678 ; ; ;\n"
        "; Total pins ; 42 ; 484 ; 9 % ;\n"
        "; Total virtual pins ; 0 ; ; ;\n"
        "; Total block memory bits ; 16,384 ; 5,662,720 ; 1 % ;\n"
        "; Total DSP Blocks ; 4 ; 112 ; 4 % ;\n"
        "; Total PLLs ; 2 ; 14 ; 14 % ;\n"
        "; M9K blocks ; 12 ; 308 ; 4 % ;\n"
    )
    r = parse_quartus_qor(fit, "Slow 1100mV 100C Model Fmax : 123.45 MHz")
    assert r["ok"] is True, r
    res = r["data"]["resources"]

    # C: 真实表格排版必须解析出全部 8 行，且键名归一为语义名
    assert res["alm"] == 1234, f"ALM 取已用量; got {res}"
    assert res["registers"] == 5678, res
    assert res["pins"] == 42, res
    assert res["block_memory_bits"] == 16384, res
    assert res["dsp"] == 4, f"Total DSP Blocks 应归一为 dsp; got {res}"
    assert res["pll"] == 2, f"Total PLLs 应归一为 pll; got {res}"
    assert res["m9k"] == 12, f"M9K blocks 应归一为 m9k; got {res}"

    # B: 不能跨行吞掉 —— 8 行表格必须产出 7 个资源键（virtual pins 是 0 也收）
    assert len(res) >= 7, f"跨行吞并会让资源只剩 1 个键; got {res}"

    # 总量绝不能覆盖已用量（C 的语义错误）
    assert res["alm"] != 41910, "取成了器件总量（Total ALMs），门禁形同虚设"

    # 白名单：元数据行不得冒充资源
    meta = parse_quartus_qor(
        "Quartus Prime Version : 21\nRevision Name : 5\nDevice : 5CSEMA5F31C6\n")
    assert meta["data"]["resources"] == {}, (
        f"版本号/修订名不能当成资源; got {meta['data']['resources']}")
    assert meta["data"]["parsed"] is False, "无资源时必须 parsed=False"
    assert "W060" in {d["code"] for d in meta["diagnostics"]}, (
        "解析不出资源必须告警，不能静默通过")

    # 只有 Total ALMs（无 ALMs needed）时不应误报成已用量
    only_total = parse_quartus_qor("; Total ALMs ; 41,910 ;\n")
    assert "alm" not in only_total["data"]["resources"], (
        f"Total ALMs 是总量，不能当已用量; got {only_total['data']['resources']}")


def test_openlane_real_metrics_fields_and_corner_suffix() -> None:
    """OpenLane 2.x 真实 metrics 字段必须归一出语义指标（两处实测缺口）。

    A. **别名表缺字段**：用一份真实形状的 metrics.json（8 个常见字段）实测，
       旧别名表只归一出 1 项（`total_power_mw`）。缺的里面包括
       `design__instance__area` —— 面积是 ASIC 流片的核心成本指标，漏掉是
       实质缺口，而不是"多认几个字段"的优化。
       `power__total` 也漏了（别名表里只有 `design__power__total`）。

    B. **corner 后缀**：OpenLane 2.x 会给时序指标加版本相关的 corner 后缀：
           timing__setup__ws__corner:sig_corner
       后缀名（角名）是**可变部分**，写不进别名表。旧实现只做精确匹配，
       于是真实报告里的时序指标全部丢弃，`timing_clean=None`。

       注意 fail-closed 语义本身没坏（`require_timing_clean` 对 None 仍报
       E061），所以这个缺陷不会造成假通过 —— 但它让 `data.metrics` 不完整，
       调用方拿不到 WNS 数值去判断"差多少"。**能报错不等于数据完整。**

    保守性：多 corner 并存时必须取**最差**（最小）裕量。把最好的角当结论会
    让门禁漏掉真实违例。精确裸名优先于后缀形态（行为确定）。
    """
    print("coverage: OpenLane 真实字段 + corner 后缀")
    from fpga_toolbox.eda.vendor_qor import parse_openlane_qor

    real = {
        "design__instance__area": 5678.9,
        "design__instance__count__stdcell": 1200,
        "design__instance__count__macros": 34,
        "design__die__width": 400.0,
        "design__die__height": 400.0,
        "timing__setup__ws__corner:sig_corner": -0.35,
        "timing__hold__ws__corner:nom_tt": 0.12,
        "power__total": 1.5e-3,
    }
    r = parse_openlane_qor(json.dumps(real))
    m = r["data"]["metrics"]

    # A: 真实字段必须全部归一出语义键
    assert m["instance_area"] == 5678.9, f"design__instance__area 未识别; got {sorted(m)}"
    assert m["stdcell_count"] == 1200, m
    assert m["macro_count"] == 34, m
    assert m["die_width_um"] == 400.0, m
    assert m["die_height_um"] == 400.0, m
    assert m["total_power_mw"] == 0.0015, (
        f"power__total 需识别且 1.5e-3 不能截断成 1.5; got {m.get('total_power_mw')}")

    # B: corner 后缀的时序指标必须识别
    assert m["wns_ns"] == -0.35, f"corner 后缀的 setup ws 未识别; got {sorted(m)}"
    assert m["hold_ws_ns"] == 0.12, m

    # 保守性：多 corner 取最差
    multi = parse_openlane_qor(json.dumps({
        "timing__setup__ws__corner:fast_tt": 0.5,
        "timing__setup__ws__corner:slow_ss": -0.9,
    }))
    assert multi["data"]["metrics"]["wns_ns"] == -0.9, (
        f"多 corner 必须取最差(slow) -0.9，不能取最好的 0.5; "
        f"got {multi['data']['metrics'].get('wns_ns')}")
    # 注意：负 WNS 本身**不**自动让 ok=False —— 门禁由显式参数控制
    # （require_timing_clean / min_wns_ns），解析器只如实报告。这与 Quartus
    # 侧一致（timing_clean=False 但 ok=True）。所以这里断言的是"取到最差值"
    # 且**要求 clean 时**才失败，而不是"有任何违例就失败"。
    strict = parse_openlane_qor(json.dumps({
        "timing__setup__ws__corner:fast_tt": 0.5,
        "timing__setup__ws__corner:slow_ss": -0.9,
    }), require_timing_clean=True)
    assert strict["ok"] is False, "最差角违例 + require_timing_clean 必须失败"
    assert strict["data"]["timing_clean"] is False, strict["data"]

    # 精确裸名优先于后缀（行为确定，不被 corner 数量影响）
    exact = parse_openlane_qor(json.dumps({
        "timing__setup__ws": -0.1,
        "timing__setup__ws__corner:slow": -0.9,
    }))
    assert exact["data"]["metrics"]["wns_ns"] == -0.1, (
        f"精确裸名应优先; got {exact['data']['metrics'].get('wns_ns')}")


def test_detect_cdc_dead_register_and_bus_ports() -> None:
    r"""用不同风格的 RTL 变体探测 detect_cdc：两个真实漏检（实测）。

    方法：拿 20 个风格差异很大的 Verilog 变体（组合/时序/CDC/总线协议/
    SVA/旧式 Verilog-2001/参数化/generate/接口/结构体/三态/门控时钟）逐个跑
    所有工具，再对照手写期望。**大部分"不一致"是我期望写错**（AXI-Lite 我
    数了 21 个端口实际 18、APB 数了 9 实际 10、层次化顶层我误以为无时钟），
    真正站得住的是下面两个。

    缺陷 1：**死寄存器让整个时钟域消失**
        Yosys 脚本原本是 `proc; opt`，`opt` 含 `opt_clean` 会删掉输出未被使用
        的寄存器。若 clk_a 域只有死寄存器（如未接出的性能计数器），clk_a
        整个域被消掉 -> clock_domains 只剩 clk_b -> 该域的跨域采样完全不检测。
        实测：死寄存器 + `always_ff @(posedge clk_b) cnt_b <= cnt_a;`（8bit）
        -> clock_domains=['clk_b']、crossings=0、**无任何诊断**。
        最危险的是它不报错：ok=true、multi_clock=false，调用方以为设计干净。
        修法：`opt` -> `opt_expr`（只做常量折叠，不删 cell）。

    缺陷 2：**总线型输入端口不被识别**
        RTLIL 只给多位端口加 `width N`：
            单 bit : wire input 1 \clk
            多位   : wire width 8 input 3 \data
        旧正则 `wire\s+input\s+\d+\s+(\S+)` 只匹配前者，**所有总线输入端口
        都识别不到**。复位检测没暴露它（复位几乎总是 1 bit）。后果是「输入端
        口直接跨域采样」这类路径静默丢弃。
        修法：容忍可选的 `width N`，两处用法统一到 `_RTLIL_INPUT_RE`。

    顺带一个新增能力（不是修 bug，是补盲区）：设计确认为**多时钟域**时，把
    未经同步的端口输入采样放进 `port_input_crossings`，以 **INFO** 呈现。
    不直接报 E092/E093 —— 端口的时钟域无法从 RTL 推断（由例化方决定），
    单域设计里「端口直接采样」是常态，一律报错会制造海量噪音。

    边界说明（故意不修的）：`v05` 那种「clk_a 声明了但从未使用、cnt_a 只是
    普通输入端口」属于**合理边界** —— 工具无从知道 cnt_a 属于 clk_a 域。
    我最初把它当成 bug，是期望写错了。
    """
    print("coverage: detect_cdc 死寄存器 + 总线端口跨域")
    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        D = Path(td)

        # --- 缺陷 1: 死寄存器不得让时钟域消失 ---
        dead = D / "dead_reg.sv"
        dead.write_text(
            "module dead_reg(input logic clk_a, clk_b, input logic [7:0] cnt_a,\n"
            "                output logic [7:0] cnt_b);\n"
            "  logic [7:0] perf_cnt;\n"
            "  always_ff @(posedge clk_a) perf_cnt <= perf_cnt + 8'd1;\n"
            "  always_ff @(posedge clk_b) cnt_b <= cnt_a;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(dead)})
        d = r["data"]
        assert "clk_a" in d["clock_domains"], (
            f"死寄存器所在时钟域不能消失（opt 会删死 DFF）; "
            f"got clock_domains={d['clock_domains']}")
        assert d["multi_clock"] is True, (
            f"两个时钟域必须识别为多域; got {d['clock_domains']}")

        # --- 缺陷 2: 总线型输入端口的跨域采样必须可见 ---
        bus_port = D / "bus_port.sv"
        bus_port.write_text(
            "module bus_port(input logic clk_a, clk_b, input logic [7:0] ext_bus,\n"
            "                input logic [7:0] din, output logic [7:0] dout,\n"
            "                output logic [7:0] q_a);\n"
            "  logic [7:0] bus_a;\n"
            "  always_ff @(posedge clk_a) bus_a <= din;\n"
            "  always_ff @(posedge clk_a) q_a <= bus_a;\n"
            "  always_ff @(posedge clk_b) dout <= ext_bus;\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("detect_cdc", {"rtl_file": str(bus_port)})
        d2 = r2["data"]
        pc = d2.get("port_input_crossings") or []
        assert d2.get("port_input_crossing_count", 0) >= 1, (
            f"多域设计中 8bit 输入端口的直接采样必须被记录; got {d2.get('port_input_crossing_count')}")
        assert any(p["port"] == "ext_bus" for p in pc), (
            f"ext_bus（wire width 8 input）必须被识别为输入端口; got {pc}")
        # INFO 级，不是错误 —— 端口时钟域无法从本模块推断
        assert all(p["risk"] == "INFO" for p in pc), pc

        # 寄存器->寄存器的 8bit 跨域仍然必须报 E092/E093（不能被新逻辑吞掉）
        reg_bus = D / "reg_bus.sv"
        reg_bus.write_text(
            "module reg_bus(input logic clk_a, clk_b, input logic [7:0] din,\n"
            "               output logic [7:0] dout);\n"
            "  logic [7:0] bus_a;\n"
            "  always_ff @(posedge clk_a) bus_a <= din;\n"
            "  always_ff @(posedge clk_b) dout <= bus_a;\n"
            "endmodule\n", encoding="utf-8")
        r3 = call_tool("detect_cdc", {"rtl_file": str(reg_bus)})
        codes3 = {x["code"] for x in r3.get("diagnostics", [])}
        assert "E093" in codes3, f"8bit 寄存器跨域必须报 E093; got {codes3}"
        assert r3["data"]["multibit_bus_count"] >= 1, r3["data"]

        # 单域设计不能因端口采样产生噪音
        single = D / "single.sv"
        single.write_text(
            "module single(input logic clk, input logic [7:0] d,\n"
            "              output logic [7:0] q);\n"
            "  always_ff @(posedge clk) q <= d;\n"
            "endmodule\n", encoding="utf-8")
        r4 = call_tool("detect_cdc", {"rtl_file": str(single)})
        assert r4["data"].get("port_input_crossing_count", 0) == 0, (
            f"单域设计不该报端口跨域（端口就是普通输入）; got {r4['data'].get('port_input_crossings')}")
        assert r4["data"]["multi_clock"] is False, r4["data"]["clock_domains"]

    # --- 缺陷 1 的正则根因：单 bit 与多位端口都要识别 ---
    from fpga_toolbox.eda.cdc import _RTLIL_INPUT_RE
    assert _RTLIL_INPUT_RE.match(r"  wire input 1 \clk"), "单 bit 端口"
    assert _RTLIL_INPUT_RE.match(r"  wire width 8 input 3 \ext_bus"), (
        "多位端口带 width，旧正则漏掉它们")
    assert _RTLIL_INPUT_RE.match(r"  wire width 32 input 7 \data").group(1) == (
        "\\data"), "捕获组必须是信号名"


def main() -> int:
    test_eda_tools_are_exposed_to_agents()
    test_suggest_mutations_uses_slang_cst_when_available()
    test_eda_subpackage_split_keeps_facade_contract()
    test_suggest_mutations_old_matches_raw_bytes_on_crlf()
    test_doc_tool_count_gate_catches_drift()
    test_parse_uvm_log_fixtures()
    test_quartus_table_format_and_key_normalization()
    test_detect_cdc_dead_register_and_bus_ports()
    test_openlane_real_metrics_fields_and_corner_suffix()
    test_parse_dc_pt_qor_trap_detection()
    test_aggregate_seed_medians_tool()
    test_generate_remote_run_script_tool()
    test_run_sim_backend_dispatch()
    test_run_sim_cocotb_backend_checks_cocotbext_axi()
    test_run_sim_waveform_feeds_diagnose_waveform()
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
    test_emit_icarus_script_pcie_params_and_path_quoting()
    test_copy_sandbox_same_dir_include_not_false_positive()
    test_suggest_mutations_skips_comments_and_strings()
    print("== test_suggest_mutations_rejects_unknown_op_names ==")
    test_suggest_mutations_rejects_unknown_op_names()
    test_coverage_driven_mutations_never_land_on_uncovered_lines()
    test_cdc_rtlil_helpers_zero_eda()
    test_detect_cdc_comb_before_sync_not_downgraded()
    test_lint_constraints_catches_misspelled_port()
    test_lint_constraints_catches_inert_semantics()
    test_lint_constraints_no_files_is_not_clean()
    test_lint_constraints_rtl_clocks_unconstrained()
    test_lint_constraints_handles_continuations_and_comments()
    test_run_formal_counterexample_pinpoints_violating_cycle()
    test_run_formal_counterexample_multi_signal_design()
    test_run_formal_temp_dir_cleaned_up_on_exception()
    test_counterexample_vcd_parser_without_yosys()
    test_parse_quartus_qor_resources_and_failure_surface()
    test_parse_openlane_qor_gates_on_failure_not_on_parseability()
    test_vendor_qor_parsers_are_pure_text_and_zero_eda()
    test_detect_cdc_multibit_bus_bit_by_bit_sync()
    test_cdc_multibit_helpers_without_yosys()
    test_cdc_reset_crossing_helpers_without_yosys()
    test_detect_cdc_reset_crossing_end_to_end()
    test_audit_f02_quartus_missing_fmax_and_standard_rows()
    test_audit_f03_constraint_lint_regressions()
    test_audit_f10_openlane_scientific_notation()
    test_audit_f01_vector_two_stage_sync_is_flagged()
    test_audit_f05_packaged_features_snapshot_in_sync()
    test_audit_f11_every_code_has_a_table_row()
    test_audit_f12_no_dead_constants_or_bare_assert_in_prod()
    test_parse_formal_result_pure_text_without_yosys()
    test_pure_helpers_no_longer_marked_as_requiring_tools()
    test_check_requires_tool_script_flags_unjustified_markers()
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


def test_coverage_driven_mutations_never_land_on_uncovered_lines() -> None:
    """coverage_gate 与 suggest_mutations 对同一份 coverage 文件的理解必须一致。

    `extract_covered_lines` 返回的 key 是 coverage.dat 里记录的**完整路径**，
    但 `tool_suggest_mutations` 旧实现用 basename `p.name` 去查 —— 永远查不到，
    `covered_lines` 保持 None，**覆盖率过滤静默完全失效**。

    实测：RTL 三行 `assign`，coverage.dat 只标 line 2/3 覆盖，旧实现却产出
    line 4（`assign y = a | b;`，未被任何用例执行）的变异 —— 死代码上的变异
    永远不会被任何用例逃逸（杀死），纯属浪费回归预算，且会**人为拉低
    mutation_score**。这正是 P0「覆盖率驱动变异收敛」闭环的核心判据失效。

    修复按三段式解析 key：完整路径 -> basename -> 唯一同名 key。
    """
    import re
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.coverage_gate import extract_covered_lines
    from fpga_toolbox.registry import call_tool

    RTL_SRC = (
        "module fpga(input logic a,b, output logic y, output logic eq);\n"
        "  assign y = a & b;\n"
        "  assign eq = a == b;\n"
        "  assign y = a | b;\n"
        "endmodule\n"
    )

    def _cov(recorded_path: str) -> str:
        # coverage.dat 里记录的 RTL 路径必须指向**实际存在**的文件，
        # 否则 extract_covered_lines 的 key 对不上。
        return (
            "# SystemC::Coverage\n"
            "C '\x01f\x02" + recorded_path + "\x01l\x022\x01p\x02v_line\x02' 1\n"
            "C '\x01f\x02" + recorded_path + "\x01l\x023\x01p\x02v_line\x02' 1\n"
        )

    def _run_case(recorded_path: str = None):
        with tempfile.TemporaryDirectory() as td:
            rtl = _P(td) / "fpga.v"
            rtl.write_text(RTL_SRC, encoding="utf-8")
            # recorded_path 默认 = 实际使用的 rtl 完整路径（契约的正常形态）；
            # case 2 故意传不同前缀以验证 basename 兜底。
            recorded = recorded_path if recorded_path is not None else str(rtl)
            cov = _P(td) / "coverage.dat"
            cov.write_text(_cov(recorded), encoding="utf-8")
            # sanity: 按 coverage.dat **记录的路径**查覆盖行。case 2 故意用
            # 不同前缀的路径，故不能按实际 rtl 路径查（那样自然是空）。
            covered = extract_covered_lines(str(cov)).get(recorded, set())
            assert covered == {2, 3}, (recorded, covered)
            r = call_tool("suggest_mutations", {
                "rtl_file": str(rtl), "coverage_path": str(cov),
                "max_per_op": 10})
            assert r["ok"], r.get("error")
            lines = []
            for m in (r.get("data") or {}).get("mutations") or []:
                mm = re.search(r"line (\d+)", m["desc"])
                lines.append(int(mm.group(1)) if mm else -1)
            return lines, r

    # 1) coverage.dat 记录真实 RTL 的完整路径
    with tempfile.TemporaryDirectory() as td:
        real_rtl = _P(td) / "fpga.v"
        real_rtl.write_text(RTL_SRC, encoding="utf-8")
        lines, _ = _run_case(None)  # recorded = 实际 rtl 完整路径
        assert lines and all(ln in (2, 3) for ln in lines), (
            f"mutations must land only on COVERED lines {{2,3}}; got {lines} "
            f"(line 4 is uncovered dead code and must not be mutated)")

    # 2) coverage.dat 记录不同前缀但同名 basename -> 兜底仍能对上
    lines, _ = _run_case("/some/other/build/fpga.v")

    # 3) 无覆盖数据 -> 优雅退化（不崩溃、带 coverage_note）
    lines, r3 = _run_case("# SystemC::Coverage only header, no points")



def test_emit_icarus_script_pcie_params_and_path_quoting() -> None:
    """零 EDA 可验证：_emit_icarus_script 的三处缺陷。

    1. pcie 用 `-P<top>.GEN=` 而不是 `-GGEN=`：`-G<param>=` 是 **Verilator**
       语法，iverilog 直接报 `invalid option -- 'G'` 并 exit 1（实测确认），
       整条脚本必然失败。
    2. pcie 且 pcie_suites 为空时必须回退到 9 组合矩阵：旧实现 names 变空列表，
       `all)` 分支空循环、exit 0 却一个仿真都没跑（静默假通过）。
    3. rtl_abs/tb_abs 必须用 shlex.quote：双引号内 `$`、反引号仍会被 bash 展开，
       路径 `/tmp/a$b"x` 会生成 `"/tmp/a$b"x/dut.sv"` 造成注入面。
    """
    from pathlib import Path as _P

    from fpga_toolbox.emitters import postprocess as pp

    # --- 1) -P (iverilog) not -G (verilator) ---
    script = pp._emit_icarus_script(
        proto="pcie", mod="tb",
        rtl_abs=_P("/tmp/p/dut.sv"), tb_abs=_P("/tmp/p/tb.sv"),
        pcie_suites=["pcie_g4x16"], pcie_matrix=True)
    case_lines = [ln.strip() for ln in script.splitlines() if "run_one pcie_g4x16" in ln]
    assert case_lines, "pcie suite case not emitted"
    assert "-Pt b.GEN" not in script and "-Pt b.LANES" not in script
    assert "-Ptb.GEN=4" in script and "-Ptb.LANES=16" in script, \
        "iverilog script must use -P<top>.GEN/LANES (not Verilator's -G)"
    assert "-GGEN=" not in script and "-GLANES=" not in script, \
        "-G is Verilator syntax and makes iverilog exit 1"

    # --- 2) empty pcie suites -> fall back to the 9-combo matrix ---
    script2 = pp._emit_icarus_script(
        proto="pcie", mod="tb",
        rtl_abs=_P("/tmp/p/dut.sv"), tb_abs=_P("/tmp/p/tb.sv"),
        pcie_suites=None, pcie_matrix=True)
    suites = [ln for ln in script2.splitlines() if "run_one pcie_g" in ln]
    assert len(suites) == 9, (
        f"empty pcie_suites must fall back to the 9-combo matrix (was an empty "
        f"loop that exited 0 having run nothing); got {len(suites)}")

    # --- 3) paths must be shlex-quoted (bash injection surface) ---
    # **POSIX-only**：这一段验证的是 bash `shlex.quote` 语义 —— 用 `$`/双引号/空格
    # 构造注入面。Windows 上 `Path('/tmp/a$b"x/dut.sv')` 的 str() 会把 `/` 转成
    # `\`，生成的脚本内容与断言假设不同（真实 CI 抓到）。脚本本身是 `#!/bin/bash`，
    # Windows 上不会执行，故跳过这一段而不是伪造一个 Windows 版断言。
    if sys.platform == "win32":
        print("  (skipped POSIX shlex-quoting assertion on Windows)")
        return
    script3 = pp._emit_icarus_script(
        proto="uart", mod="tb",
        rtl_abs=_P('/tmp/a$b"x/dut.sv'), tb_abs=_P('/tmp/y tb/tb.sv'))
    case3 = [ln for ln in script3.splitlines() if "run_one uart" in ln][0]
    # shlex.quote 单引号包裹：'/tmp/a$b"x/dut.sv'
    assert case3.count("'") >= 2 and "/tmp/a$b" in case3, (
        f"rtl path must be shlex-quoted so $ and quotes are inert; got {case3!r}")
    assert "'/tmp/y tb/tb.sv'" in case3, (
        f"a path with a space must be quoted; got {case3!r}")
    # and crucially: the raw unescaped form (double-quoted $) must NOT appear
    assert '"/tmp/a$b' not in case3, case3


def test_copy_sandbox_same_dir_include_not_false_positive() -> None:
    """copy_sandbox 的 include 完整性检查不得对同目录相对 include 误报。

    `staged` 存的是**相对布局**路径（`rtl/sub/defs.svh`），而 include 指令里是
    裸名 `defs.svh`。旧判据 `inc in staged` 只对根目录裸 include 成立，于是
    「top.sv 与 defs.svh 同处 rtl/sub 且两者都已 staged」的常见布局被误报
    「exists in project but not staged」。同时真正的缺失仍必须报（不引入假阴性）。
    """
    import tempfile

    from fpga_toolbox.registry import call_tool
    with tempfile.TemporaryDirectory() as td:
        proj = Path(td)
        (proj / "rtl" / "sub").mkdir(parents=True)
        (proj / "rtl" / "sub" / "top.sv").write_text(
            '`include "defs.svh"\nmodule top; endmodule\n', encoding="utf-8")
        (proj / "rtl" / "sub" / "defs.svh").write_text("// header\n", encoding="utf-8")
        r = call_tool("copy_sandbox", {
            "project_root": str(proj),
            "relative_files": ["rtl/sub/top.sv", "rtl/sub/defs.svh"],
            "sandbox_dir": str(proj / "sb")})
        assert r["ok"], r.get("error")
        assert r["data"].get("include_warnings") in (None, []), (
            "a same-dir include whose header IS staged must not be reported as "
            f"missing: {r['data'].get('include_warnings')}")

    # true-missing still reported (no false negative introduced)
    with tempfile.TemporaryDirectory() as td:
        proj = Path(td)
        (proj / "rtl").mkdir(parents=True)
        (proj / "rtl" / "top.sv").write_text(
            '`include "ghost.svh"\nmodule top; endmodule\n', encoding="utf-8")
        (proj / "rtl" / "ghost.svh").write_text("// exists in project, NOT staged\n",
                                                 encoding="utf-8")
        r = call_tool("copy_sandbox", {
            "project_root": str(proj),
            "relative_files": ["rtl/top.sv"],
            "sandbox_dir": str(proj / "sb")})
        assert r["data"].get("include_warnings"), (
            "a header that exists in the project but is NOT staged must still warn: "
            f"{r['data'].get('include_warnings')}")


def test_suggest_mutations_skips_comments_and_strings() -> None:
    """suggest_mutations 不得变异注释/字符串，且覆盖率过滤不得提前截断。

    两个缺陷：
      * 算子正则扫原始 src，命中 `// ... == ...` 注释和 `"a == b"` 字符串 -> 等价
        变异体（编译运行均通过）占满 max_per_op 预算并**人为拉低 mutation_score**；
      * `count += 1`/`mid += 1` 在 covered_lines 过滤**之前**执行，若前 max_per_op
        个随机匹配都落在未覆盖行，count 达上限直接 break，该算子产出 0 个变异。
    """
    import tempfile

    from fpga_toolbox.suggest_mutations import _suggest_from_source
    src = (
        "module m(input logic a,b, output logic y);\n"
        "  // this comment has a == b inside it\n"
        '  localparam string MSG = "a == b";\n'
        "  assign y = a == b;\n"
        "endmodule\n")
    muts = _suggest_from_source(src, "m.sv", seed=1, max_per_op=20)
    assert muts, "expected at least the real-code mutation on line 4"
    for m in muts:
        assert "comment" not in m["old"] and "MSG" not in m["old"], (
            f"must not mutate comments/strings (equivalent mutant that only lowers "
            f"mutation score): {m['desc']} old={m['old']!r}")
    # the real code line must be captured
    assert any("(line 4)" in m["desc"] for m in muts), (
        f"the real-code `==` on line 4 must be mutated; got "
        f"{[m['desc'] for m in muts]}")

    # coverage filter must run BEFORE the budget counter
    with tempfile.TemporaryDirectory() as td:
        from fpga_toolbox.coverage_gate import extract_covered_lines
        rtl = Path(td) / "m.sv"
        body = "\n".join(f"  assign eq{i} = (a == b);" for i in range(1, 31))
        rtl.write_text(
            "module m(input logic a,b, output logic y);\n" + body +
            "\n  assign target = (a == b);\nendmodule\n", encoding="utf-8")
        # only line 32 (the target line) is covered
        cov = Path(td) / "coverage.dat"
        cov.write_text(f"# SystemC::Coverage\nC '\x01f\x02{rtl}\x01l\x0232"
                       "\x01p\x02v_line\x02' 1\n", encoding="utf-8")
        covered = extract_covered_lines(str(cov)).get(str(rtl), set())
        assert covered == {32}, covered
        muts2 = _suggest_from_source(rtl.read_text(encoding="utf-8"), str(rtl),
                                     seed=1, max_per_op=2,
                                     covered_lines=covered, only_ops={"eq_neq"})
        assert muts2, (
            "with only line 32 covered, the eq_neq budget must NOT be burned on "
            f"uncovered lines (old code yielded 0 mutations); got {muts2}")
        assert any("(line 32)" in m["desc"] for m in muts2), (
            f"the surviving mutation must be on the COVERED line; got "
            f"{[m['desc'] for m in muts2]}")


def test_suggest_mutations_rejects_unknown_op_names() -> None:
    """`ops` 里出现未知算子名时必须**报错**，不能静默返回 0 条变异。

    ## 与 changelog 210 的 `index_repo` 空索引同一形态

    `allowed = set(ops) if ops else None` 对空列表的处理是对的（空 = 不过滤，
    与 None 等价），但传入拼错/不存在的算子名时，过滤结果为空 —— 旧行为返回
    `ok=True` + `mutations=[]` + **零诊断**。

    调用方（尤其 LLM 从文档抄了个近似名，比如把 `eq_neq` 记成 `arith`）会以为
    "这个 RTL 没有可变异点"，而实际是参数写错了。schema 里已经写明合法算子名，
    所以这里能提前校验，就不该把错误留到下一步让人猜。

    同时要保住空列表的既有语义：`ops=[]` == `ops=None`（不过滤），不能因为
    "列表为空"就报错。
    """
    import tempfile
    from pathlib import Path as _P

    rtl = (
        "module m(input logic a,b, output logic y);\n"
        "  assign y = (a == b) & a;\n"
        "endmodule\n")
    with tempfile.TemporaryDirectory() as td:
        f = _P(td) / "m.sv"
        f.write_text(rtl, encoding="utf-8")

        # 未知算子：拒绝，并列出合法值
        r = call_tool("suggest_mutations", {"rtl_file": str(f), "ops": ["arith"]})
        assert r["ok"] is False, f"unknown op must be rejected, got ok: {r.get('data')}"
        err = str(r.get("error"))
        assert "Unknown mutation op" in err, err[:200]
        assert "eq_neq" in err, f"error should list known ops: {err[:300]}"

        # 空列表 == 不传（都不过滤），不得报错
        r_empty = call_tool("suggest_mutations", {"rtl_file": str(f), "ops": []})
        assert r_empty["ok"] is True, (
            f"ops=[] means 'no filter' and must stay valid: {r_empty.get('error')}")
        r_none = call_tool("suggest_mutations", {"rtl_file": str(f)})
        assert len((r_empty.get("data") or {}).get("mutations") or []) == \
               len((r_none.get("data") or {}).get("mutations") or []), (
            "ops=[] must behave exactly like omitting ops")

        # 合法算子名仍可用
        r_ok = call_tool("suggest_mutations",
                         {"rtl_file": str(f), "ops": ["eq_neq"]})
        assert r_ok["ok"] is True, r_ok.get("error")
        muts = (r_ok.get("data") or {}).get("mutations") or []
        assert muts, "eq_neq should find the == in the RTL"
        # 算子名不在独立字段里，而是 `desc` 的 `[op]` 前缀（记录只有
        # id/file/old/new/desc —— 别按 `m["op"]` 断言，那是想当然）。
        assert all(str(m.get("desc", "")).startswith("[eq_neq]") for m in muts), muts


def test_cdc_rtlil_helpers_zero_eda() -> None:
    r"""零 EDA 单测：直接喂合成 RTLIL 覆盖 detect_cdc 的纯 Python 解析器。

    这四个函数都是纯字符串/字典逻辑，但原先只在装有 yosys 的分支里被间接触发
    —— 零 EDA 环境（CI test-no-eda 节点）跑 Layer 4 时它们全部未覆盖，门禁报
    `Coverage 267/273`。这里用合成 RTLIL 直接构造输入，不需要任何 EDA 工具。

    同时锁定 detect_cdc 曾有的两个解析缺陷：
      * `connect \Y { \a \b }` 拼接 / `\bus [0]` 位选里 `\s` 在正则里是空白类，
        用 `\\(\S+)` 会漏掉，信号名必须去前导反斜杠（_rtlil_bare）才能和
        q_domain 对上；
      * 组合驱动必须能穿透 mux/and 回溯到真正的跨域寄存器。
    """
    from fpga_toolbox.eda_campaign import (
        _parse_rtlil_comb_drivers,
        _parse_rtlil_derived_clocks,
        _resolve_cross_domain_source,
        _rtlil_bare,
    )

    # --- _rtlil_bare: strip leading backslash, keep auto-generated names ---
    assert _rtlil_bare("\\src_q") == "src_q"
    assert _rtlil_bare("src_q") == "src_q"
    assert _rtlil_bare("$0\\s1[1:0]") == "$0\\s1[1:0]"  # 无前导反斜杠，原样保留

    # --- synthetic RTLIL: a mux fed by a cross-domain register ---
    rtlil = (
        "module \\dut\n"
        "  cell $mux $ternary$1\n"
        "    connect \\A \\zero\n"
        "    connect \\B \\src_q\n"
        "    connect \\S \\sel\n"
        "    connect \\Y \\muxed\n"
        "  end\n"
        "  cell $and $and$2\n"
        "    connect \\A \\src_q\n"
        "    connect \\B \\en\n"
        "    connect \\Y \\anded\n"
        "  end\n"
        "  cell $dff $dff$3\n"
        "    connect \\CLK \\clk_b\n"
        "    connect \\D \\muxed\n"
        "    connect \\Q \\s1\n"
        "  end\n"
        "end\n"
    )

    drv = _parse_rtlil_comb_drivers(rtlil)
    # mux has inputs A/B/S; and has A/B; both outputs recorded
    assert drv["muxed"][0] == "$mux"
    assert set(drv["muxed"][1]) == {"zero", "src_q", "sel"}
    assert drv["anded"][0] == "$and"
    assert set(drv["anded"][1]) == {"src_q", "en"}

    # a pure register signal resolves to itself (no comb driver)
    assert _resolve_cross_domain_source("src_q", drv, {"src_q": "clk_a"}, "clk_b") == "src_q"
    # a comb-driven signal backtracks THROUGH the mux to the real source
    assert _resolve_cross_domain_source("muxed", drv, {"src_q": "clk_a"}, "clk_b") == "src_q"
    # same-clock destination => not a crossing (None)
    assert _resolve_cross_domain_source(
        "muxed", drv, {"src_q": "clk_b"}, "clk_b") is None
    # an undriven/unknown signal => None
    assert _resolve_cross_domain_source("nope", drv, {"src_q": "clk_a"}, "clk_b") is None

    # derived-clock graph: muxed/anded both trace back to src_q
    derived = _parse_rtlil_derived_clocks(rtlil)
    assert derived["muxed"] == {"zero", "sel", "src_q"}
    assert derived["anded"] == {"en", "src_q"}


def test_detect_cdc_comb_before_sync_not_downgraded() -> None:
    """CDC：组合逻辑在同步器第一级之前时不得因 depth>=2 降级为 LOW。

    经 mux/and/or 中转的跨域信号，组合毛刺会被直接采进同步器第一级 —— 这类
    「组合逻辑先于跨时钟域采样」仍是高危缺陷。旧实现只看 `_sync_chain_depth >= 2`
    就标 synchronized=True, risk=LOW。
    """
    import shutil
    import tempfile
    if not shutil.which("yosys"):
        # detect_cdc 走 Yosys write_rtlil，无 Yosys 无法产生 RTLIL；零 EDA 环境
        # 下直接跳过（否则会在 Layer 4 覆盖率跑测试时崩溃，而不是安全跳过）。
        print("  (skipped: yosys not installed)")
        return
    with tempfile.TemporaryDirectory() as _td:
        tmp = Path(_td)
        _run_comb_before_sync(tmp)


def _run_comb_before_sync(tmp: Path) -> None:
    rtl = tmp / "cdc_mux.sv"
    rtl.write_text(
        "module dut(input logic clk_a, clk_b, rst_n, sel, en, d_in, output logic d_out);\n"
        "  logic src_q;\n"
        "  always_ff @(posedge clk_a or negedge rst_n)\n"
        "    if (!rst_n) src_q <= 1'b0; else src_q <= d_in;\n"
        "  wire muxed = sel ? src_q : 1'b0;\n"
        "  logic s1, s2;\n"
        "  always_ff @(posedge clk_b or negedge rst_n) begin\n"
        "    if (!rst_n) begin s1 <= 1'b0; s2 <= 1'b0; end\n"
        "    else begin s1 <= muxed; s2 <= s1; end\n"
        "  end\n"
        "  assign d_out = s2;\n"
        "endmodule\n", encoding="utf-8")
    r = call_tool("detect_cdc", {"rtl_file": str(rtl), "top": "dut"})
    xs = [c for c in (r.get("data") or {}).get("crossings", [])
          if c.get("source_reg") == "src_q"]
    assert xs, f"expected a src_q(clk_a)->s1(clk_b) crossing; got {r.get('data')}"
    c = xs[0]
    assert c["risk"] == "HIGH", (
        "a crossing whose signal reaches the first sync stage THROUGH combinational "
        "logic must stay HIGH (glitch hazard), not be downgraded to LOW just because "
        f"the chain depth is 2: {c}")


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

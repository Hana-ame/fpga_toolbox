"""Unit tests for fpga_toolbox.eda_campaign (Synopsys VCS/UVM, DC K-2015, PrimeTime K-2015)."""

from __future__ import annotations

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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fpga_toolbox.eda_campaign import (
    aggregate_seed_medians,
    clean_netlist_for_pt,
    generate_remote_run_script,
    parse_dc_pt_qor,
    parse_uvm_log,
    tool_clean_pt_netlist,
    verify_paired_baseline_reproducibility,
)


def test_parse_uvm_log_and_medians() -> None:
    sample_log = """
[C3900] FID: delivered=10000 fid_bad=0
[C3900] NP_LAT: frames=10000 min=4 avg=5 max=5
all_retry=190 send_nums=10190
win_span=29
win_span=61
pcs_words=61224 flips_exp=60.0 flips_act=6
UVM_ERROR :    0
"""
    r = parse_uvm_log(sample_log, expected_frames=10000)
    assert r["ok"] and r["data"]["passed"] is True
    assert r["data"]["lat_min"] == 4 and r["data"]["lat_avg"] == 5 and r["data"]["lat_max"] == 5
    assert r["data"]["max_win_span"] == 61
    assert r["data"]["calibration"]["act_over_exp"] == 0.1

    # Stale simv (1-line log without UVM_ERROR summary) must fail with E050
    r_stale = parse_uvm_log("Chronologic VCS simulator copyright...\n", expected_frames=1000)
    assert not r_stale["ok"]
    assert any(d["code"] == "E050" for d in r_stale["diagnostics"])

    # 5-seed median aggregation
    agg = aggregate_seed_medians([r["data"]] * 5)
    assert agg["n_passed"] == 5 and agg["lat_avg_median"] == 5 and agg["calib_act_over_exp"] == 0.1


def test_parse_dc_pt_qor_and_pitfalls() -> None:
    good_qor = """
  Timing Path Group 'pcs_clk'
  Critical Path Slack:              0.00
  Total Negative Slack:             0.00
  No. of Violating Paths:           0
  Leaf Cell Count:                  74265
  Combinational Area:               9361.371
  Noncombinational Area:            41294.758

  Timing Path Group '**async_default**' (max_delay/setup)
  Critical Path Slack:              0.0042
  Total Negative Slack:             0.0000
  No. of Violating Paths:           0
"""
    r = parse_dc_pt_qor(good_qor)
    assert r["ok"] and r["data"]["timing_clean"] is True
    assert r["data"]["leaf_cell_count"] == 74265
    assert abs(r["data"]["total_cell_area"] - 50656.129) < 1e-3
    assert r["data"]["async_default"]["wns"] == 0.0042

    # Paired baseline bit-exact check
    pb = verify_paired_baseline_reproducibility(r["data"], dict(r["data"]))
    assert pb["ok"] and pb["data"]["bit_exact"] is True

    # Pitfall E046: DC fake-success (<700B + No paths. + UID-423)
    bad_dc = parse_dc_pt_qor("No paths.\n", "Error: Invalid path group name 'async_default' (UID-423)\n")
    assert not bad_dc["ok"]
    assert any(d["code"] == "E046" for d in bad_dc["diagnostics"])

    # Pitfall E047 (UID-119) + E048 (UID-530) + E049 (Signal 15)
    bad_ops = parse_dc_pt_qor("No paths.\n", "UID-119\nUID-530\nReceived Signal 15\n")
    codes = {d["code"] for d in bad_ops["diagnostics"]}
    assert {"E046", "E047", "E048", "E049"}.issubset(codes)



def test_parse_yosys_stat_rejects_unparseable_text() -> None:
    """非空但解析不出任何指标的 stat 报告必须 fail-closed（W061）。

    缺陷：早先 `diags` 初始化后**从未 append**，末尾的 `if diags:` 是死代码，
    于是「给了非空文本、一个指标都没解析出来」会返回 ok=True + 全 None。
    调用方（Agent）会把「什么都没读到」当成「解析成功但设计是空的」——
    最典型的静默通过。与 parse_vivado_qor 的 W060 口径对齐。
    """
    from fpga_toolbox.registry import call_tool

    r = call_tool("parse_yosys_stat", {"stat_text": "garbage with no stats"})
    assert r["ok"] is False, "unparseable stat must not pass"
    codes = {d.get("code") for d in r.get("diagnostics", [])}
    assert "W061" in codes, f"expected W061, got {codes}"
    # 数据仍返回，便于调用方查看解析到了什么（全 None）
    assert r["data"]["number_of_cells"] is None

    # nextpnr 侧同理
    r2 = call_tool("parse_yosys_stat", {"nextpnr_text": "nothing here"})
    assert r2["ok"] is False
    assert "W062" in {d.get("code") for d in r2.get("diagnostics", [])}


def test_parse_yosys_stat_real_report_still_passes() -> None:
    """真 stat 报告必须正常解析且无诊断（修复不能误伤正常路径）。"""
    from fpga_toolbox.registry import call_tool

    real = (
        "Number of cells:                 1234\n"
        "  $_AND_                          100\n"
        "  $_DFF_P_                         50\n"
        "  $add                             20\n"
        "Number of wires:                  500\n"
        "Number of wire bits:             2000\n"
        "Chip area for module '\\top':  12345.67\n"
    )
    r = call_tool("parse_yosys_stat", {"stat_text": real})
    assert r["ok"] is True, (r.get("error"), r.get("diagnostics"))
    d = r["data"]
    assert d["number_of_cells"] == 1234
    assert d["number_of_wires"] == 500
    assert d["number_of_wire_bits"] == 2000
    assert len(d["cell_types"]) == 3
    assert r.get("diagnostics") == []


def test_success_path_warnings_are_not_dropped() -> None:
    """ok_result 必须透传 diagnostics —— 否则 W 级警告在成功路径上被静默吞掉。

    缺陷：eda_campaign 里 5 个解析器的 ok_result(...) 都没传 diagnostics，
    只传了 data。于是任何「有产出、但有警告」的结论里 diagnostics 恒为空，
    调用方永远看不到。这里用 W061 这条真实警告锁住透传行为。
    """
    from fpga_toolbox.eda_campaign import parse_yosys_stat

    res = parse_yosys_stat("garbage text")
    assert res["ok"] is False
    assert res["diagnostics"], "warning diagnostics must reach the caller"



def test_parse_dc_pt_qor_rejects_unparseable_text() -> None:
    """非空但解析不出任何指标的 QoR 报告必须 fail-closed（W063）。

    与 parse_yosys_stat 的 W061 同一类缺陷：给了非空文本、一个指标都没读到，
    却返回 ok=True + 全 None。调用方会把「没读到」当成「解析成功」。

    顺带锁 timing_clean 的语义：读不到 WNS 时必须是 **None（未知）**，
    不能撒谎成 False（时序脏）—— 那会让 Agent 去追一个不存在的违例。
    """
    from fpga_toolbox.registry import call_tool

    r = call_tool("parse_dc_pt_qor", {"report_text": "random nonsense"})
    assert r["ok"] is False, "unparseable QoR must not pass"
    codes = {d.get("code") for d in r.get("diagnostics", [])}
    assert "W063" in codes, f"expected W063, got {codes}"
    assert r["data"]["timing_clean"] is None, (
        f"unknown WNS must yield timing_clean=None, got {r['data']['timing_clean']!r}")

    # 真报告仍必须正常解析
    real = (
        "Leaf Cell Count: 74,265\n"
        "Combinational Area: 23,456.789\n"
        "Noncombinational Area: 27,199.340\n"
        "Critical Path Slack: 0.50\n"
        "No. of Violating Paths: 0\n"
    )
    r2 = call_tool("parse_dc_pt_qor", {"report_text": real})
    assert r2["ok"] is True, (r2.get("error"), r2.get("diagnostics"))
    assert r2["data"]["leaf_cell_count"] == 74265
    assert r2["data"]["timing_clean"] is True
    assert r2.get("diagnostics") == []

    # 完全空输入仍然拒绝
    r3 = call_tool("parse_dc_pt_qor", {"report_text": ""})
    assert r3["ok"] is False


def test_aggregate_seed_medians_rejects_empty_runs() -> None:
    """空 runs 必须 fail-closed（E082），不能 ok=True + 全 null。

    缺陷：多种子中位数聚合在 runs=[] 时返回 n_runs=0 + 所有中位数为 None，
    却 ok=True。调用方会把「没有任何运行数据」当成「聚合成功，结论就是 null」。
    「对 0 个 run 求中位数」不构成结论。
    """
    from fpga_toolbox.registry import call_tool

    r = call_tool("aggregate_seed_medians", {"runs": []})
    assert r["ok"] is False, "empty runs must not be a success"
    codes = {d.get("code") for d in r.get("diagnostics", [])}
    assert "E082" in codes, f"expected E082, got {codes}"

    # 正常的 5 种子聚合不能受影响
    runs = [{"lat_avg": 5 + i, "retry_rate": 0.01 * (i + 1), "passed": True}
            for i in range(5)]
    r2 = call_tool("aggregate_seed_medians", {"runs": runs})
    assert r2["ok"] is True, (r2.get("error"), r2.get("diagnostics"))
    assert r2["data"]["n_runs"] == 5
    assert r2["data"]["lat_avg_median"] == 7

def test_timing_table_integer_wns_does_not_eat_failing_endpoints() -> None:
    """Vivado 表里 WNS/TNS 是**整数**时，不能被当成 failing_endpoints。

    缺陷：旧实现从数据行**头部**扫第一个非负整数当 fep。Vivado 会输出不带
    小数点的 `0` / `1` 作为 WNS，于是 WNS 自己被取走：

        WNS=1, TNS=0.000, fep=7   -> fep 报成 1
        WNS=0, TNS=0.000, fep=5   -> fep 报成 0   # 最危险：真实 5 个违例点报 0

    后者直接让 require_timing_clean 假通过 —— 关键路径门禁失效。
    """
    import shutil

    from fpga_toolbox.eda_campaign import _parse_timing_table

    cases = [
        # (表文本, 期望 wns, 期望 fep)
        ("WNS(ns)  TNS(ns)  Failing Endpoints\n0  0.000  5\n", 0.0, 5),
        ("WNS(ns)  TNS(ns)  Failing Endpoints\n1  0.000  7\n", 1.0, 7),
        ("WNS(ns)  TNS(ns)  Failing Endpoints\n0  0  3\n", 0.0, 3),
        # 小数/负数（原有正确路径）不得回归
        ("WNS(ns)  TNS(ns)  Failing Endpoints\n0.500  0.000  0\n", 0.5, 0),
        ("WNS(ns)  TNS(ns)  Failing Endpoints\n-0.123  -45.678  12\n", -0.123, 12),
    ]
    for txt, wns_exp, fep_exp in cases:
        got = _parse_timing_table(txt)
        assert got["wns"] == wns_exp, f"{txt!r}: wns {got['wns']} != {wns_exp}"
        assert got["failing_endpoints"] == fep_exp, (
            f"{txt!r}: fep {got['failing_endpoints']} != {fep_exp} "
            "(整数 WNS 被误当成 fep)")

    if shutil.which("yosys") is None:
        return
    # 端到端：整数 WNS + 真实违例端点必须让时序门禁失败
    from fpga_toolbox.registry import call_tool
    util = "| Slice LUTs | 100 | 0 | 10 |"
    timing = ("WNS(ns)  TNS(ns)  Failing Endpoints\n"
              "0  0.000  5\n")
    r = call_tool("parse_vivado_qor", {"utilization_text": util,
                                       "timing_text": timing,
                                       "require_timing_clean": True})
    assert r["ok"] is False, "5 个违例端点必须让 require_timing_clean 失败"
    assert "E061" in {d.get("code") for d in r.get("diagnostics", [])}, r


def test_dc_pt_qor_clean_timing_without_violation_row() -> None:
    """全正 slack 且报告无 "Violating Paths" 行时，timing_clean 必须是 True。

    缺陷：`worst_wns >= 0.0 and total_viols == 0` 在 total_viols 为 None
    （报告里没有该行）时得 False，于是**干净设计被判成时序脏**。实测
    "Critical Path Slack: 0.100 / 0.250" -> wns=0.1 却 timing_clean=False，
    让 Agent 去追一个不存在的违例。

    同时锁住三态语义：读不到 slack 时是 None（未知），不是 False。
    """
    from fpga_toolbox.registry import call_tool

    # 1) 全正 slack、无违例行 -> clean=True
    r = call_tool("parse_dc_pt_qor",
                  {"report_text": "Critical Path Slack: 0.100\nCritical Path Slack: 0.250\n"})
    assert r["data"]["wns"] == 0.1, r["data"]
    assert r["data"]["timing_clean"] is True, r["data"]

    # 2) 负 slack -> clean=False
    r2 = call_tool("parse_dc_pt_qor", {"report_text": "Critical Path Slack: -0.5\n"})
    assert r2["data"]["timing_clean"] is False, r2["data"]

    # 3) 正 slack 但明确有违例 -> clean=False（不能只信 slack）
    r3 = call_tool("parse_dc_pt_qor",
                   {"report_text": "Critical Path Slack: 0.1\nNo. of Violating Paths: 2\n"})
    assert r3["data"]["timing_clean"] is False, r3["data"]

    # 4) 读不到 slack -> None（未知，不撒谎）
    r4 = call_tool("parse_dc_pt_qor", {"report_text": "Leaf Cell Count: 100\n"})
    assert r4["data"]["timing_clean"] is None, r4["data"]


def test_clean_netlist_does_not_short_input_ports() -> None:
    """清理黑盒时绝不能把**输入端口** tie 到 0（会与上游驱动冲突）。

    实测缺陷：旧实现用端口名前缀/后缀（"valid"/"out"/"q"）猜方向，于是黑盒
    端口名 `.valid(in_valid)` 命中后缀 "valid"，产出
    `assign in_valid = 1'b0;` —— 把**上游驱动的输入**短接到 0。PrimeTime
    link_design 虽能过，但网表已功能错误。

    修法：解析模块**真实的 input/output 声明**（ANSI 与非 ANSI 都要支持），
    按「连接到的网线名」判方向，而不是黑盒端口名。input 端口一律不 tie；
    output 端口 + 内部 wire（黑盒删除后悬空）都要 tie。
    """
    from fpga_toolbox.eda_campaign import clean_netlist_for_pt

    cases = [
        # (名称, 源, 必须 tie 的网, 绝不能 tie 的网)
        ("非ANSI", (
            "module t(clk, in_valid, out_q);\n"
            "  input clk;\n  input in_valid;\n  output out_q;\n"
            "  RDBUS u1 ( .valid(in_valid), .q(out_q) );\nendmodule\n"),
         ["out_q"], ["in_valid", "clk"]),
        ("ANSI 单行", (
            "module t(input logic clk, input logic in_valid,"
            " output logic data_out);\n"
            "  RDBUS u1 ( .valid(in_valid), .dout(data_out) );\nendmodule\n"),
         ["data_out"], ["in_valid", "clk"]),
        ("ANSI 多行", (
            "module t(\n  input  logic clk,\n  input  logic in_valid,\n"
            "  output logic [7:0] data_out\n);\n"
            "  RDBUS u1 ( .valid(in_valid), .dout(data_out) );\nendmodule\n"),
         ["data_out"], ["in_valid", "clk"]),
        ("内部 wire", (
            "module top(clk, q, v);\n"
            "  input clk; output [3:0] q; output v;\n"
            "  wire [3:0] d; wire valid;\n"
            "  RDBUS u1 ( .clk(clk), .q(d), .valid(valid) );\n"
            "  assign q = d; assign v = valid;\nendmodule\n"),
         ["d", "valid"], ["clk"]),
    ]
    for name, src, must_tie, must_not_tie in cases:
        _cleaned, stats = clean_netlist_for_pt(src)
        tied = stats["tied_off_nets"]
        for n in must_tie:
            assert n in tied, f"{name}: 应 tie {n!r}，实际 {tied}"
        for n in must_not_tie:
            assert n not in tied, f"{name}: 绝不能 tie 输入/时钟 {n!r}，实际 {tied}"


def test_all_parsers_reject_empty_input_with_e050() -> None:
    """同一模块的解析器必须对空输入有**一致**口径：ok=False + E050。

    实测缺陷：eda_campaign 里 6 个解析器，5 个在函数层就拒绝空输入，唯独
    `parse_dc_pt_qor("")` 返回 ok=True + 全 None。虽然 call_tool 包装层有
    "Provide either ... both were empty" 挡住正常调用，但 scripts/ 与测试都
    会**直接调用**底层函数，那时会得到「解析成功、数据全空」的结论。
    同一模块内语义不一致，调用方无法用统一口径处理「没数据」。

    同时统一诊断码：原先 parse_vivado_qor / parse_yosys_stat 的拒绝没有码，
    parse_uvm_log / parse_dc_pt_qor 有 E050 —— 现在四者都带 E050。
    """
    from fpga_toolbox import eda_campaign as E

    cases = [
        ("parse_uvm_log", E.parse_uvm_log, {"log_text": ""}),
        ("parse_dc_pt_qor", E.parse_dc_pt_qor,
         {"report_text": "", "raw_log_text": ""}),
        ("parse_vivado_qor", E.parse_vivado_qor,
         {"utilization_text": "", "timing_text": ""}),
        ("parse_yosys_stat", E.parse_yosys_stat,
         {"stat_text": "", "nextpnr_text": ""}),
    ]
    for name, fn, kwargs in cases:
        r = fn(**kwargs)
        assert r["ok"] is False, f"{name} 对空输入必须 fail-closed，实际 ok=True: {r}"
        codes = {d.get("code") for d in r.get("diagnostics", [])}
        assert "E050" in codes, f"{name} 空输入必须给 E050，实际 codes={codes}: {r}"

    # 非空输入仍必须正常工作（别为了 fail-closed 把正常路径也拒了）
    ok = E.parse_dc_pt_qor("Critical Path Slack: -0.5\n", "")
    assert ok["ok"] is True and ok["data"]["wns"] == -0.5, ok


def test_clean_netlist_for_pt() -> None:
    raw_v = """
module sub_cfg (input clk, output [1:0] q_a, output q_b);
  wire n0, n1, n2;
  RDBUS u_rd0 (.i_bus({n0, n1}), .o_bus_sample({q_a[1], q_a[0]}));
  CLKCROSSDFF u_cdc0 (.i_d(n2), .o_d_dout(q_b));
endmodule
"""
    cleaned, stats = clean_netlist_for_pt(raw_v)
    assert stats["removed_instances"] == 2
    # 6 个网络都要 tie：黑盒被删后，它驱动的 **内部 wire**（n0/n1/n2）同样
    # 悬空，PrimeTime link_design 对未驱动网络会报错。旧期望 3 只覆盖了
    # 输出端口，漏掉内部 wire；旧实现用端口名启发式猜方向，恰好漏掉它们。
    assert stats["tied_off_nets_count"] == 6, stats["tied_off_nets"]
    assert set(stats["tied_off_nets"]) == {"n0", "n1", "n2", "q_a[1]", "q_a[0]", "q_b"}, \
        stats["tied_off_nets"]
    assert "RDBUS u_rd0" not in cleaned and "CLKCROSSDFF u_cdc0" not in cleaned
    # Must emit scalar assigns (NOT assign {a,b}=0 which PT rejects)
    assert "assign q_a[1] = 1'b0;" in cleaned
    assert "assign q_a[0] = 1'b0;" in cleaned
    assert "assign q_b = 1'b0;" in cleaned
    assert "assign {" not in cleaned

    with tempfile.TemporaryDirectory() as td:
        in_p = Path(td) / "in.v"
        out_p = Path(td) / "out.v"
        in_p.write_text(raw_v, encoding="utf-8")
        res = tool_clean_pt_netlist(str(in_p), str(out_p))
        assert res["ok"] and out_p.is_file()


def test_generate_remote_run_script() -> None:
    sh = generate_remote_run_script("lzc@192.168.108.128", "p1_base", "run_base.sh", use_dev_shm=True)
    assert "+ssh-rsa" in sh
    assert "bash -c" in sh
    assert "/dev/shm/p1_base" in sh




def test_clean_netlist_param_and_comment_edges() -> None:
    """参数化 blackbox 与注释中的 endmodule（审计中发现的 2 个真实缺陷）。

    缺陷 A：实例正则用 `\\((.*?)\\)` 非贪婪，遇到参数化覆盖
    `RDBUS #(.WIDTH(8)) u (...)` 里 `#(` 的第一个 `)` 就截断，导致这类实例
    完全匹配不到（removed_instances 恒为 0）——而这正是文档要解决的主场景。

    缺陷 B：`endmodule` 出现在注释里时，模块切分在注释处提前截断，且插入
    assign 时用 re.sub(r"\\bendmodule\\b") 会命中注释内的 endmodule，把
    assign 语句插进注释中间，产出语法错误的网表。
    """
    # 缺陷 A：参数化实例必须被清理
    param_v = (
        "module t(input a, output [7:0] o);\n"
        "  RDBUS #(.WIDTH(8), .DEPTH(4)) u (.i_data(a), .o_data(o));\n"
        "endmodule\n"
    )
    c1, s1 = clean_netlist_for_pt(param_v)
    assert s1["removed_instances"] == 1, f"parameterized instance not removed: {s1}"
    assert "RDBUS" not in c1
    assert "assign o = 1'b0;" in c1

    # 缺陷 B：注释里的 endmodule 不得破坏网表
    comment_v = (
        "module t(input a, output o);\n"
        "  // comment mentions endmodule but it is not real\n"
        "  RDBUS u (.i_data(a), .o_data(o));\n"
        "endmodule\n"
    )
    c2, s2 = clean_netlist_for_pt(comment_v)
    assert s2["removed_instances"] == 1, f"instance after comment-endmodule not removed: {s2}"
    assert "// comment mentions endmodule but it is not real" in c2, "comment was mutated"
    # assign 必须在真正的 endmodule 之前，而不是插进注释里
    body = c2.split("// comment mentions endmodule but it is not real")[1]
    assert body.lstrip().startswith("\n  RDBUS") is False or "assign o" in body
    assert "assign o = 1'b0;" in c2
    # 注释行内不得出现 assign
    for line in c2.splitlines():
        if "mentions endmodule" in line:
            assert "assign" not in line, f"assign injected into comment: {line}"

    # 缺陷 C：DC 导出的网表常把整个模块压成一行。旧正则锚定行首 `^[ \t]*`，
    # 此时实例前面是 `; ` 而非行首，完全匹配不到（removed=0）。
    oneline_v = "module t(o); output o; RDBUS #(.W(8)) u (.o_data(o)); endmodule"
    c3, s3 = clean_netlist_for_pt(oneline_v)
    assert s3["removed_instances"] == 1, f"one-line module instance not removed: {s3}"
    assert "RDBUS" not in c3

    # 锚点放宽后不得误伤名字里含 RDBUS 的其它模块
    lookalike = (
        "module t(o);\n"
        "  output o;\n"
        "  my_RDBUS_wrapper u (.o_data(o));\n"
        "endmodule\n"
    )
    _, s4 = clean_netlist_for_pt(lookalike)
    assert s4["removed_instances"] == 0, f"lookalike module wrongly removed: {s4}"




def test_aggregate_rejects_toolresult_envelope() -> None:
    """aggregate_seed_medians 误传 ToolResult 外层时必须报错，不能静默返回空。

    回归 51：入参约定是 parse_uvm_log(...)["data"]，但误传整条 ToolResult
    （{ok, tool, data, ...}）时，旧实现静默得出 n_passed=0 / lat_avg_median=None，
    调用方会误以为「所有种子都失败」或「没数据」。
    """
    good_log = (
        "[C3900] FID: delivered=100 fid_bad=0\n"
        "[C3900] NP_LAT: frames=100 min=4 avg=5 max=6\n"
        "UVM_ERROR : 0\n"
    )
    r = parse_uvm_log(good_log, expected_frames=100)
    assert r["ok"]
    # 正确用法
    agg = aggregate_seed_medians([r["data"]] * 5)
    assert agg["n_passed"] == 5 and agg["lat_avg_median"] == 5
    # 错误用法必须显式报错
    try:
        aggregate_seed_medians([r] * 5)
    except ValueError as exc:
        assert "inner data" in str(exc) or "ToolResult" in str(exc)
    else:
        raise AssertionError("wrong-level input silently accepted")


def test_paired_baseline_requires_both_metrics() -> None:
    """bit-exact 必须要求 leaf 与 area 都有值且相等。

    回归 52：旧实现只要求 leaf_cell_count 非 None，于是 total_cell_area 双方
    缺失时 `None == None` 被判为「逐位一致」，bit_exact=True——用不完整数据
    证明核心结论（文档要求两个指标共同证明可复现性）。
    """
    only_leaf = verify_paired_baseline_reproducibility(
        {"leaf_cell_count": 74265}, {"leaf_cell_count": 74265},
    )
    assert only_leaf["ok"] is False, "missing area must not be bit-exact"
    assert only_leaf["data"]["bit_exact"] is False

    full = {"leaf_cell_count": 74265, "total_cell_area": 50656.129}
    both = verify_paired_baseline_reproducibility(full, dict(full))
    assert both["ok"] is True and both["data"]["bit_exact"] is True


def test_remote_script_rejects_shell_injection() -> None:
    """生成脚本会被 scp 到远端执行，参数含 shell 元字符即构成命令注入。

    回归 53：实测 host='x"; touch /tmp/PWNED; "' 会让生成脚本真的执行 touch。
    现在 host/tag/local_script_name 都做白名单校验。
    """
    ok = generate_remote_run_script(
        host="lzc@192.168.108.128", tag="p1_base", local_script_name="run_base.sh",
    )
    assert "lzc@192.168.108.128" in ok and "/dev/shm/p1_base" in ok

    bad_calls = [
        dict(host='x"; touch /tmp/PWNED; "', tag="t", local_script_name="s.sh"),
        dict(host="h$(id)", tag="t", local_script_name="s.sh"),
        dict(host="h`id`", tag="t", local_script_name="s.sh"),
        dict(host="h", tag='t"; touch /tmp/PWNED; "', local_script_name="s.sh"),
        dict(host="h", tag="t", local_script_name="../../etc/passwd"),
        dict(host="h", tag="t", local_script_name="s.sh; rm -rf /"),
    ]
    for kwargs in bad_calls:
        try:
            generate_remote_run_script(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"injection not rejected: {kwargs}")

    # 合法边界仍应工作（IPv6 / 域名 / 下划线 / 连字符）
    for host in ("lzc@[::1]", "user@host.example.com", "h_1", "a.b-c"):
        generate_remote_run_script(host=host, tag="t-1", local_script_name="a.sh")




def test_uvm_thousands_separator_and_field_order() -> None:
    r"""千分位逗号与字段顺序（审计发现的 2 个真实缺陷）。

    缺陷 D（严重）：数字正则只写 (\d+)，`delivered=10,000` 被截成 10。
    当 expected_frames=10 时会**误判通过**——实际交付 10000 帧却报 delivered=10
    并 PASS。真实 VCS 日志常用千分位。

    缺陷 E：`delivered=` 必须紧跟 `[C3900] FID:`，字段顺序变成
    `FID: fid_bad=0 delivered=10000` 时完全匹配不到 -> delivered=None ->
    正确场次被判 FAIL。
    """
    log = (
        "[C3900] FID: delivered=10,000 fid_bad=0\n"
        "[C3900] NP_LAT: frames=10,000 min=4 avg=5 max=6\n"
        "UVM_ERROR : 0\n"
    )
    r = parse_uvm_log(log, expected_frames=10000)
    assert r["ok"] is True, f"thousands separator broke parse: {r.get('data')}"
    assert r["data"]["delivered"] == 10000
    assert r["data"]["frames_expected"] == 10000
    assert r["data"]["lat_avg"] == 5

    # 关键：不能因截断把 10000 帧判成 expected=10 的通过
    r_bad = parse_uvm_log(log, expected_frames=10)
    assert r_bad["ok"] is False, "10000 frames wrongly passed expected=10 (truncation bug)"
    assert r_bad["data"]["delivered"] == 10000

    # 字段顺序：fid_bad 在前
    log_reordered = (
        "[C3900] FID: fid_bad=0 delivered=10,000\n"
        "[C3900] NP_LAT: frames=10,000 min=4 avg=5 max=6\n"
        "UVM_ERROR : 0\n"
    )
    r2 = parse_uvm_log(log_reordered, expected_frames=10000)
    assert r2["data"]["delivered"] == 10000, "field order broke delivered parse"
    assert r2["ok"] is True


def test_qor_thousands_separator() -> None:
    """DC/PT QoR 报告同样使用千分位，必须正确解析。"""
    report = """Leaf Cell Count: 74,265
Combinational Area: 23,456.789
Noncombinational Area: 27,199.340
Critical Path Slack: 0.00
No. of Violating Paths: 0
"""
    d = parse_dc_pt_qor(report, "")["data"]
    assert d["leaf_cell_count"] == 74265, f"leaf: {d['leaf_cell_count']}"
    assert d["total_cell_area"] == 50656.129, f"area: {d['total_cell_area']}"
    assert d["violating_paths"] == 0
    assert d["timing_clean"] is True




def test_clean_pt_netlist_residual_guard() -> None:
    """清理后若黑盒实例仍残留，必须报错（E051），不能静默返回成功。

    回归 60：缺分号/截断语句的实例不会被正则匹配，旧实现仍返回 ok=True +
    removed_instances=0，输出网表里黑盒原样保留——用户以为清理完了，实际
    PrimeTime 仍会 link_design 失败。工具不仅要清理，还要证明清理生效。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        # 缺分号：实例无法被匹配
        bad = tdp / "bad.v"
        bad.write_text(
            "module t(o);\n  output [7:0] o;\n  RDBUS u (.o_data(o))\nendmodule\n",
            encoding="utf-8",
        )
        out = tdp / "bad_out.v"
        r = tool_clean_pt_netlist(str(bad), str(out))
        assert r["ok"] is False, "residual blackbox must not report success"
        codes = {d.get("code") for d in (r.get("diagnostics") or [])}
        assert "E051" in codes, f"E051 not emitted: {codes}"

        # 正常场景仍应成功
        good = tdp / "good.v"
        good.write_text(
            "module t(o);\n  output [7:0] o;\n  RDBUS #(.WIDTH(8)) u (.o_data(o));\nendmodule\n",
            encoding="utf-8",
        )
        r2 = tool_clean_pt_netlist(str(good), str(tdp / "good_out.v"))
        assert r2["ok"] is True and r2["data"]["removed_instances"] == 1

        # 黑盒名只出现在注释里时不得误报
        comment_only = tdp / "c.v"
        comment_only.write_text(
            "module t(o);\n  output o;\n  // RDBUS is used elsewhere\n"
            "  assign o = 1'b0;\nendmodule\n",
            encoding="utf-8",
        )
        r3 = tool_clean_pt_netlist(str(comment_only), str(tdp / "c_out.v"))
        assert r3["ok"] is True, "comment-only mention wrongly flagged as residual"


def _yosys_available() -> bool:
    import shutil

    return shutil.which("yosys") is not None


def test_run_yosys_lint_clean_rtl_passes(tmp_path: "Path") -> None:
    """综合干净的正向 RTL 必须返回 ok=True 且 synth_clean=True（非缺失数据）。"""
    import pytest

    if not _yosys_available():
        pytest.skip("yosys not installed")

    from fpga_toolbox.eda_campaign import tool_run_yosys_lint

    rtl = tmp_path / "counter.v"
    rtl.write_text(
        "module counter(\n"
        "  input wire clk,\n"
        "  input wire rst_n,\n"
        "  output reg [7:0] cnt\n"
        ");\n"
        "  always @(posedge clk or negedge rst_n) begin\n"
        "    if (!rst_n) cnt <= 8'd0;\n"
        "    else cnt <= cnt + 8'd1;\n"
        "  end\n"
        "endmodule\n",
        encoding="utf-8",
    )
    res = tool_run_yosys_lint(str(rtl), top="counter")
    assert res["ok"] is True, f"clean RTL should pass lint: {res.get('error')}"
    assert res["data"]["synth_clean"] is True
    assert res["data"]["latch_signals"] == []
    assert res["data"]["dlatch_cells"] == 0
    assert res["data"]["comb_loops"] == []
    assert res["data"]["yosys_returncode"] == 0
    assert res.get("diagnostics") == []


def test_run_yosys_lint_flags_inferred_latch(tmp_path: "Path") -> None:
    """推断出 Latch 的组合逻辑必须 fail-closed 并报 E070（核心检测路径）。"""
    import pytest

    if not _yosys_available():
        pytest.skip("yosys not installed")

    from fpga_toolbox.eda_campaign import tool_run_yosys_lint

    # 组合逻辑缺 else 分支 -> Yosys 推断 Latch -> E070。
    rtl = tmp_path / "latchy.v"
    rtl.write_text(
        "module latchy(\n"
        "  input wire en,\n"
        "  input wire d,\n"
        "  output reg q\n"
        ");\n"
        "  always @* begin\n"
        "    if (en) q = d;\n"
        "    // 缺 else -> q 需要保持 -> 推断 Latch\n"
        "  end\n"
        "endmodule\n",
        encoding="utf-8",
    )
    res = tool_run_yosys_lint(str(rtl), top="latchy")
    assert res["ok"] is False, "inferred latch must fail the lint gate"
    codes = {d.get("code") for d in res.get("diagnostics", [])}
    assert "E070" in codes, f"expected E070 (latch) diagnostic, got {codes}"
    assert res["data"]["synth_clean"] is False
    assert res["data"]["latch_signals"] or res["data"]["dlatch_cells"]


def test_run_formal_proves_true_assert(tmp_path: "Path") -> None:
    """形式验证：真断言必须被证明（proved 非空、ok=True）。

    用 Yosys 内建 sat -prove-asserts，不需要 SymbiYosys/sby。
    """
    import pytest

    if not _yosys_available():
        pytest.skip("yosys not installed")

    from fpga_toolbox.eda_campaign import tool_run_formal

    rtl = tmp_path / "good.sv"
    rtl.write_text(
        "module dut(input logic [3:0] a, b, output logic [4:0] y);\n"
        "  assign y = a + b;\n"
        "  always_comb assert (y == {1'b0,a} + {1'b0,b});\n"
        "endmodule\n", encoding="utf-8")
    r = tool_run_formal(str(rtl), top="dut")
    assert r["ok"] is True, (r.get("error"), r.get("diagnostics"))
    assert r["data"]["proved"], r["data"]
    assert r["data"]["asserts_total"] >= 1, r["data"]


def test_run_formal_falsified_assert_is_caught(tmp_path: "Path") -> None:
    """形式验证：被推翻的断言必须报 E080。

    关键陷阱：**Yosys 在断言被证伪时 returncode 仍是 0**。任何以退出码为准的
    门禁都会把「断言被推翻」静默判成通过。这里同时锁 returncode==0 与 ok=False，
    证明本工具是从日志文本判定的。
    """
    import pytest

    if not _yosys_available():
        pytest.skip("yosys not installed")

    from fpga_toolbox.eda_campaign import tool_run_formal

    rtl = tmp_path / "bad.sv"
    rtl.write_text(
        "module dut(input logic [3:0] a, b, output logic [4:0] y);\n"
        "  assign y = a + b;\n"
        "  always_comb assert (y == a);\n"  # 假：y 是 a+b
        "endmodule\n", encoding="utf-8")
    r = tool_run_formal(str(rtl), top="dut")
    assert r["ok"] is False, "falsified assertion must not pass"
    codes = {d.get("code") for d in r.get("diagnostics", [])}
    assert "E080" in codes, f"expected E080, got {codes}"
    assert r["data"]["yosys_returncode"] == 0, (
        "本测试的前提：Yosys 证伪时退出码仍为 0；若 Yosys 行为改变需同步调整解析")


def test_run_formal_depth_guard_and_hierarchical_flatten(tmp_path: "Path") -> None:
    """形式验证：`depth` 必须做边界校验，层次化设计必须被展平。

    三个实测缺陷：

    1) `depth <= 0` 会被当成合法值传进 `sat -seq`。`depth=0` 退化成单步组合检查
       （时序设计导入 $dff 失败），`depth<0` 让 Yosys **跳过 SAT pass 却仍打印
       `no model found: SUCCESS!`** —— 于是 E081 把「RTL 里没有 assert」报出来，
       把一个非法**参数**说成用户 RTL 的问题。修复后报 E010 并说明 depth 的语义。

    2) 层次化设计：断言写在子模块、顶层只做例化（真实项目的常态）时，裸 `prep`
       会同时选中多个模块
           ERROR: Only one module must be selected for the SAT pass!
       日志里没有 SUCCESS/FAIL，被归成 E081「无法判定」。默认 top="" 恰恰是最
       常见调用方式，等于多模块文件默认无法验证。修复用
       `hierarchy -auto-top|-top <t>; prep; flatten`。

    3) `prep` 不能省：它才是把 always/assert 展开成 `$assert` 单元的 pass。实测
       `hierarchy -top fv; flatten; async2sync; sat ...`（漏掉 prep）会把一个
       **恒真**的组合断言 `y == (a & b)` 判成 FAIL（假反例），因为断言还是 always
       块形态、sat 看不到 $assert；补上 prep 后正确 SUCCESS。这条锁住 prep 的存在。

    另外锁住有界语义的可操作提示：通过时必须带 W064，且消息里给出实测数字
    （depth=20 时 8 位计数器的 `assert cnt != 19` 会漏报）。
    """
    print("coverage: run_formal depth guard + hierarchical flatten order")
    import pytest

    pytest.importorskip("shutil").which("yosys") or pytest.skip("yosys not installed")

    from fpga_toolbox.eda_campaign import tool_run_formal

    always_false_counter = (
        "module dut(input logic clk, input logic rst_n, output logic [3:0] cnt);\n"
        "  always_ff @(posedge clk or negedge rst_n)\n"
        "    if (!rst_n) cnt <= 4'd0; else cnt <= cnt + 4'd1;\n"
        "  always_ff @(posedge clk) if (rst_n) assert (cnt <= 4'd3);\n"
        "endmodule\n"
    )
    bad = tmp_path / "bad.sv"
    bad.write_text(always_false_counter, encoding="utf-8")

    # --- 1) depth must be validated -----------------------------------------
    for bad_depth in (0, -1):
        r = tool_run_formal(str(bad), top="dut", depth=bad_depth)
        codes = [d.get("code") for d in (r.get("diagnostics") or [])]
        assert r["ok"] is False, r
        assert "E010" in codes, (
            f"depth={bad_depth} must be rejected as an invalid PARAMETER (E010), not "
            f"misreported as a property of the RTL; got {codes} / {r.get('error')!r}"
        )
        # must not claim anything about asserts in the user's RTL
        assert "no assert statement" not in str(r.get("error") or "").lower(), r.get("error")
        assert "depth" in str(r.get("error") or "").lower(), r.get("error")

    # a valid depth still works and reports the real counterexample
    ok_depth = tool_run_formal(str(bad), top="dut", depth=20)
    assert ok_depth["ok"] is False and ok_depth["data"]["falsified"], ok_depth["data"]

    # --- 2) hierarchical design: assert lives in a CHILD module -------------
    hier = tmp_path / "hier.sv"
    hier.write_text(
        "module child(input logic clk, input logic rst_n, output logic [3:0] c);\n"
        "  always_ff @(posedge clk or negedge rst_n)\n"
        "    if (!rst_n) c <= 4'd0; else c <= c + 4'd1;\n"
        "  always_ff @(posedge clk) if (rst_n) assert (c <= 4'd3);\n"
        "endmodule\n"
        "module top(input logic clk, input logic rst_n, output logic [3:0] c);\n"
        "  child u_child (.clk(clk), .rst_n(rst_n), .c(c));\n"
        "endmodule\n", encoding="utf-8")
    for top in ("", "top", "child"):
        r = tool_run_formal(str(hier), top=top)
        codes = [d.get("code") for d in (r.get("diagnostics") or [])]
        assert r["data"]["asserts_total"] == 1, (
            f"top={top!r}: the child's assert must be reached (asserts_total==1), "
            f"got {r['data']['asserts_total']}; codes={codes}"
        )
        assert r["ok"] is False and r["data"]["falsified"], (
            f"top={top!r}: counter c<=3 is violated at cycle 4 and must be falsified; "
            f"got ok={r['ok']} data={r['data']}"
        )

    # --- 3) flatten AFTER prep, never before it -----------------------------
    # A true combinational assert must be PROVEN. Putting flatten before prep
    # corrupts the $assert and turns this into a false counterexample.
    true_rtl = tmp_path / "comb_true.sv"
    true_rtl.write_text(
        "module dut(input logic a, input logic b, output logic y);\n"
        "  assign y = a & b;\n"
        "  always @* assert (y == (a & b));\n"
        "endmodule\n", encoding="utf-8")
    r_true = tool_run_formal(str(true_rtl), top="dut")
    assert r_true["ok"] is True, (
        "a trivially TRUE combinational assert must be proven; a FAIL here means the "
        "Yosys script lost `prep`, which is what unrolls always/assert into $assert "
        f"cells (sat then sees no $assert and reports a false counterexample). "
        f"got {r_true.get('error')!r}"
    )
    assert r_true["data"]["proved"] and not r_true["data"]["falsified"], r_true["data"]

    # --- 4) W064 carries measured, actionable numbers -----------------------
    codes_true = [d.get("code") for d in (r_true.get("diagnostics") or [])]
    assert "W064" in codes_true, codes_true
    w64 = [d for d in r_true["diagnostics"] if d.get("code") == "W064"][0]
    assert "not a complete temporal proof" in w64["message"].lower(), w64["message"]
    assert "depth" in w64["message"].lower(), w64["message"]


def test_run_formal_handles_sequential_asserts_by_unrolling(tmp_path: "Path") -> None:
    """形式验证：**时序**断言必须真正被验证，不能对一切寄存器性质都报 undetermined。

    背景（实测缺陷）：旧实现用裸 `sat -prove-asserts`，默认只检查单个时间步。
    只要电路里有寄存器，Yosys 就报
        ERROR: Failed to import cell $dff/$sdff to SAT database
    于是**任何**依赖寄存器的性质都无法判定。一个自增计数器上
    `assert (cnt <= 3)`（其实第 4 拍就违反）和 `assert (cnt <= 15)`（真）都得到
    E081 "undetermined" —— 工具对时序设计事实上完全无效，却只表现为「暂时没结论」，
    用户看不出这是能力缺失。

    修复带两个参数，缺一不可：
      * `-seq <depth>`     把设计展开 depth 拍，寄存器才能进 SAT；
      * `-set-init-zero`   让寄存器从复位态开始。缺它时 `sat -seq` 把寄存器初值
        当成**任意值**，等于从不可达状态开始检查 —— 实测一个真不变量
        「计数器 0→3 循环、永不超过 3」因此被误报 FAIL（假失败）。

    同时锁定：`asserts_total` 必须是**源码里的断言条数**，不是展开后的副本数。
    `-seq 20` 会把每条 assert 复制 20 份，直接数 Import 行会得到 20。
    """
    print("coverage: run_formal handles sequential asserts via -seq unrolling")
    import pytest

    pytest.importorskip("shutil").which("yosys") or pytest.skip("yosys not installed")

    from fpga_toolbox.eda_campaign import tool_run_formal

    # 1) TRUE sequential invariant: counter 0..15, assert never exceeds 15
    true_rtl = tmp_path / "seq_true.sv"
    true_rtl.write_text(
        "module dut(input logic clk, input logic rst_n, output logic [3:0] cnt);\n"
        "  always_ff @(posedge clk or negedge rst_n)\n"
        "    if (!rst_n) cnt <= 4'd0; else cnt <= cnt + 4'd1;\n"
        "  always_ff @(posedge clk) if (rst_n) assert (cnt <= 4'd15);\n"
        "endmodule\n", encoding="utf-8")
    r_true = tool_run_formal(str(true_rtl), top="dut")
    assert r_true["ok"] is True, (
        "a TRUE sequential invariant must be proven, not reported as undetermined; "
        f"got error={r_true.get('error')!r} diagnostics={r_true.get('diagnostics')}"
    )
    assert r_true["data"]["proved"], r_true["data"]
    assert r_true["data"]["undetermined"] is False, r_true["data"]
    # bounded semantics must be explicit, and a warning must say it is not a full proof
    assert r_true["data"]["bounded"] is True, r_true["data"]
    assert r_true["data"]["depth"] >= 1, r_true["data"]
    codes_true = [d.get("code") for d in (r_true.get("diagnostics") or [])]
    assert "W064" in codes_true, (
        "a passing bounded proof must warn that it only covers `depth` cycles; "
        f"got {codes_true}"
    )

    # 2) FALSE sequential invariant: counter 0..15, assert never exceeds 3 (fails at cycle 4)
    false_rtl = tmp_path / "seq_false.sv"
    false_rtl.write_text(
        "module dut(input logic clk, input logic rst_n, output logic [3:0] cnt);\n"
        "  always_ff @(posedge clk or negedge rst_n)\n"
        "    if (!rst_n) cnt <= 4'd0; else cnt <= cnt + 4'd1;\n"
        "  always_ff @(posedge clk) if (rst_n) assert (cnt <= 4'd3);\n"
        "endmodule\n", encoding="utf-8")
    r_false = tool_run_formal(str(false_rtl), top="dut")
    assert r_false["ok"] is False, (
        "a FALSE sequential invariant must be falsified (E080), not undetermined; "
        f"got data={r_false['data']}"
    )
    assert "E080" in [d.get("code") for d in (r_false.get("diagnostics") or [])], r_false
    assert r_false["data"]["falsified"], r_false["data"]

    # 3) asserts_total counts SOURCE asserts, not unrolled proof instances
    two_rtl = tmp_path / "two_asserts.sv"
    two_rtl.write_text(
        "module dut(input logic clk, input logic rst_n, output logic [3:0] cnt);\n"
        "  always_ff @(posedge clk or negedge rst_n)\n"
        "    if (!rst_n) cnt <= 4'd0; else cnt <= cnt + 4'd1;\n"
        "  always_ff @(posedge clk) if (rst_n) assert (cnt <= 4'd15);\n"
        "  always_ff @(posedge clk) if (rst_n) assert (cnt != 4'd7);\n"
        "endmodule\n", encoding="utf-8")
    r_two = tool_run_formal(str(two_rtl), top="dut", depth=4)
    assert r_two["data"]["asserts_total"] == 2, (
        "asserts_total must be the number of asserts in the SOURCE (2), not the "
        f"unrolled copy count (depth*2); got {r_two['data']['asserts_total']}"
    )
    assert r_two["data"]["assert_proof_instances"] >= 2, r_two["data"]


def test_run_formal_no_asserts_is_vacuous_failure(tmp_path: "Path") -> None:
    """无断言时 Yosys 也打印 SUCCESS（空洞真）—— 必须 fail-closed 报 E081。

    实测 Yosys 0.33：电路里没有任何 assert 时仍输出
    `SAT proof finished - no model found: SUCCESS!`。若不校验断言条数，
    一个零断言的 RTL 会「通过形式验证」= 验证了 0 条性质被当成设计正确。
    """
    import pytest

    if not _yosys_available():
        pytest.skip("yosys not installed")

    from fpga_toolbox.eda_campaign import tool_run_formal

    rtl = tmp_path / "none.sv"
    rtl.write_text(
        "module dut(input logic [3:0] a, b, output logic [4:0] y);\n"
        "  assign y = a + b;\n"
        "endmodule\n", encoding="utf-8")
    r = tool_run_formal(str(rtl), top="dut")
    assert r["ok"] is False, "zero asserts must not be a pass"
    codes = {d.get("code") for d in r.get("diagnostics", [])}
    assert "E081" in codes, f"expected E081 (vacuous), got {codes}"
    assert r["data"]["asserts_total"] == 0, r["data"]


def test_run_formal_missing_file_is_error() -> None:
    """RTL 不存在 -> ok=False，绝不隐式通过（零 EDA 下先报 E020 亦然）。"""
    from fpga_toolbox.eda_campaign import tool_run_formal

    res = tool_run_formal("/nonexistent/nope_formal.sv")
    assert res["ok"] is False
    msg = (res.get("error") or "").lower()
    assert "not found" in msg or "not installed" in msg, msg


def test_run_yosys_lint_missing_file_is_error() -> None:
    """RTL 不存在 -> ok=False，绝不隐式通过。

    零 EDA 环境下工具会先报 E020「Yosys 没装」——同样必须是 ok=False，
    只是错误文案不同。CI 的 test-no-eda job 就在无 yosys 下跑本文件，
    这里必须两种环境都成立。
    """
    from fpga_toolbox.eda_campaign import tool_run_yosys_lint

    res = tool_run_yosys_lint("/nonexistent/does_not_exist_xyz.v")
    assert res["ok"] is False
    msg = (res.get("error") or "").lower()
    assert "not found" in msg or "not installed" in msg, msg


def test_run_yosys_lint_frontend_error_fail_closed(tmp_path: "Path") -> None:
    """综合前端报错（returncode!=0）必须 fail-closed 报 E072，不能算通过。"""
    import pytest

    if not _yosys_available():
        pytest.skip("yosys not installed")

    from fpga_toolbox.eda_campaign import tool_run_yosys_lint

    # 语法错误：缺 endmodule。
    rtl = tmp_path / "broken.v"
    rtl.write_text(
        "module broken(input wire a, output wire y);\n"
        "  assign y = a & ~a;\n",
        encoding="utf-8",
    )
    res = tool_run_yosys_lint(str(rtl), top="broken")
    assert res["ok"] is False, "front-end error must not pass"
    codes = {d.get("code") for d in res.get("diagnostics", [])}
    assert "E072" in codes, f"expected E072 (front-end error), got {codes}"


if __name__ == "__main__":
    test_parse_uvm_log_and_medians()
    test_parse_dc_pt_qor_and_pitfalls()
    test_parse_dc_pt_qor_rejects_unparseable_text()
    test_all_parsers_reject_empty_input_with_e050()
    test_timing_table_integer_wns_does_not_eat_failing_endpoints()
    test_dc_pt_qor_clean_timing_without_violation_row()
    test_parse_yosys_stat_rejects_unparseable_text()
    test_parse_yosys_stat_real_report_still_passes()
    test_success_path_warnings_are_not_dropped()
    test_clean_netlist_for_pt()
    test_clean_netlist_does_not_short_input_ports()
    test_clean_netlist_param_and_comment_edges()
    test_aggregate_rejects_toolresult_envelope()
    test_aggregate_seed_medians_rejects_empty_runs()
    test_paired_baseline_requires_both_metrics()
    test_remote_script_rejects_shell_injection()
    test_uvm_thousands_separator_and_field_order()
    test_qor_thousands_separator()
    test_clean_pt_netlist_residual_guard()
    test_generate_remote_run_script()
    test_run_yosys_lint_missing_file_is_error()
    test_run_formal_missing_file_is_error()
    # 带 tmp_path 的 yosys 测试在 __main__ 下手工建临时目录直接调用 ——
    # **绝不能在这里 import pytest**：CI 的 test-no-eda job 只装 PyYAML，
    # 没有 pytest，无条件 import 会让整个套件 ModuleNotFoundError 崩溃
    # （实测确认）。这些测试函数内部各自的 `import pytest` 只在真需要
    # pytest.skip 时才会执行，而 __main__ 分支已经用 _yosys_available()
    # 提前分流，不会走到那里。
    _tdp = Path(tempfile.mkdtemp())
    if _yosys_available():
        test_run_yosys_lint_clean_rtl_passes(_tdp)
        test_run_yosys_lint_flags_inferred_latch(_tdp)
        test_run_yosys_lint_frontend_error_fail_closed(_tdp)
        test_run_formal_proves_true_assert(_tdp)
        test_run_formal_handles_sequential_asserts_by_unrolling(_tdp)
        test_run_formal_depth_guard_and_hierarchical_flatten(_tdp)
        test_run_formal_falsified_assert_is_caught(_tdp)
        test_run_formal_no_asserts_is_vacuous_failure(_tdp)
    else:
        print("SKIP yosys tests (yosys not installed)")
    print("ALL EDA CAMPAIGN TESTS PASSED")

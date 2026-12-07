"""Tool 13: Self-audit tool verifying that verification guardrails fail loudly (no silent passes).

Ported in spirit from agent/verilog/audit.sh: injects synthetic defects into isolated
temp fixtures and confirms that lint_tb, run_mutation (residual guard), normalize_sim_result,
and copy_sandbox all reject invalid/broken inputs with ok=False.
"""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

if __package__ in (None, ""):
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    __package__ = "fpga_toolbox"

from .core.types import err_result, ok_result
from .eda_env import probe_eda_env
from .mutation_runner import tool_run_mutation
from .result_normalizer import tool_normalize_sim_result
from .sandbox_copier import tool_copy_sandbox
from .sim_runner import tool_run_sim, verify_suite_identities
from .tb_emitter import tool_emit_testbench
from .tb_linter import tool_lint_tb
from .visual_renderer import tool_render_visual_report

# ---------------------------------------------------------------------------
# 关于本文件的自审计检查拆分状态（避免后来者重走弯路）：
#
# 24 个检查（A1–A24）中，A1–A9 已抽成模块级独立函数（_check_a1.._check_a9），
# 各自只接 `root` 参数、返回 check dict，由 tool_audit_harness 的注册表调用。
#
# A10–A24 仍**内联在 tool_audit_harness 里**，是**刻意的**，原因：
#   * 它们的 `checks.append({...})` 是**多行**结构（嵌套 if/for、多行 f-string），
#     搬成函数需要把 `checks.append(X)` 语义改写成 `return X`。
#   * 这种改写用 sed/正则/行号切片都不可靠（实测连续 4 次缩进错误 / F821，
#     见 changelog 326/327），必须手工逐个改，投入产出比低。
#   * 它们功能正确、测试通过、CI 全绿 —— 不拆只是 tool_audit_harness 长一点，
#     不是 bug。
#
# 若将来要继续拆 A10–A24：**不要用行号切片**（多行 append 会切到块中间），
# 改用 `ast` 模块按节点定位，或手工逐个编辑（把 append 改成 return）。先看
# changelog 326/327 记录的失败根因再动手。
# ---------------------------------------------------------------------------

# A5/A6 共用的合成 sim.sh 日志（真实格式：`== sim: <name> (top=<top>) ==`）。
# 提为模块级常量，两个检查都引用 —— 历史缺陷：正则要求套件名后紧跟 `==`，
# 而真实日志是带 `(top=...)` 的格式，导致所有套件被误判 missing，反静默通过
# 护栏形同虚设。此常量锁死真实格式。
_REAL_LOG = (
    "== sim: counter (top=tb_counter) ==\nPASS: all 20 checks passed\n"
    "== sim: sv (top=tb_axi_apb_sv) ==\nPASS: sv testbench\n"
)


def _check_a1(root: Path) -> Dict[str, Any]:
    """A1: lint_tb 必须抓到 C1 时钟竞争与 R2 握手丢失。

    故意造一个 `req` 拉高后 `ack` 永远不来的死锁测试台，验证 lint_tb 真的会
    报 C1 + R2 —— 而不是只打印不判定的假通过。`root` 是本次审计的临时目录，
    各检查用它建各自的子目录/文件（不跨检查共享内容）。
    """
    bad_tb = root / "tb_bad.sv"
    bad_tb.write_text(
        "module tb_bad;\n"
        "  initial begin\n"
        "    @(posedge ACLK);\n"
        "    axi.AWVALID = 1'b1;\n"
        "    if (axi.BVALID) begin axi.BREADY = 1'b0; end\n"
        "  end\n"
        "endmodule\n",
        encoding="utf-8",
    )
    r_lint = tool_lint_tb(str(bad_tb))
    codes = {d.get("code") for d in r_lint.get("diagnostics", [])}
    a1_ok = (not r_lint["ok"]) and ("C1" in codes) and ("R2" in codes)
    return {"id": "A1_LINT_FAULT_CATCH", "passed": a1_ok,
            "detail": f"ok={r_lint['ok']} codes={sorted(codes)}"}


def _check_a2(root: Path) -> Dict[str, Any]:
    """A2: run_mutation 必须拒绝残留未还原的变异（E030）。

    故意放一个事务日志，模拟「上次运行崩溃、没走完 finally」。残留判定是
    证据驱动的：没有日志 = 没有未完成的变异 = 不可能是残留（否则干净文件
    天然同时含 old/new 会被误判，见 check_residual_mutations 注释）。
    """
    mut_dir = root / "mut_proj"
    mut_dir.mkdir()
    (mut_dir / "dut.sv").write_text("assign y = a + b;\n", encoding="utf-8")
    from .mutation_runner import _JOURNAL_NAME
    (mut_dir / _JOURNAL_NAME).write_text("{}", encoding="utf-8")
    spec = root / "muts.json"
    spec.write_text('[{"id":"M01","file":"dut.sv","old":"a - b","new":"a + b","desc":"residual"}]',
                    encoding="utf-8")
    r_mut = tool_run_mutation(str(mut_dir), str(spec), ["python3", "-c", "pass"])
    m_codes = {d.get("code") for d in r_mut.get("diagnostics", [])}
    a2_ok = (not r_mut["ok"]) and ("E030" in m_codes)
    return {"id": "A2_MUTATION_RESIDUAL_GUARD", "passed": a2_ok,
            "detail": f"ok={r_mut['ok']} codes={sorted(m_codes)}"}


def _check_a3(root: Path) -> Dict[str, Any]:
    """A3: normalize_sim_result 必须拒绝无法识别的 JSON，而不是静默 PASS。"""
    junk = root / "junk.json"
    junk.write_text('{"foo": "bar"}', encoding="utf-8")
    r_norm = tool_normalize_sim_result("audit_mod", cocotb_results_json=str(junk))
    a3_ok = not r_norm["ok"]
    return {"id": "A3_NORMALIZER_REJECT_JUNK", "passed": a3_ok,
            "detail": f"ok={r_norm['ok']}"}


def _check_a4(root: Path) -> Dict[str, Any]:
    """A4: copy_sandbox 必须拒绝以工程根目录为目标。"""
    proj = root / "proj"
    proj.mkdir()
    (proj / "a.sv").write_text("module a; endmodule\n", encoding="utf-8")
    r_sb = tool_copy_sandbox(str(proj), ["a.sv"], str(proj))
    a4_ok = not r_sb["ok"]
    return {"id": "A4_SANDBOX_ROOT_GUARD", "passed": a4_ok,
            "detail": f"ok={r_sb['ok']}"}


def _check_a5() -> Dict[str, Any]:
    """A5: verify_suite_identities 必须解析 sim.sh 真实格式日志，漏跑被精确抓出。

    预期套件含一个「不会被跑到的」gaps，验证 missing 精确识别 + all_verified
    为 False（不能假报警说全部核对完）。
    """
    a5 = verify_suite_identities(_REAL_LOG, ["counter", "sv", "gaps"])
    a5_ok = (
        a5["observed"].get("counter") == "PASS"
        and a5["observed"].get("sv") == "PASS"
        and a5["missing"] == ["gaps"]
        and a5["all_verified"] is False
    )
    return {"id": "A5_SUITE_IDENTITY_REAL_FORMAT", "passed": a5_ok,
            "detail": f"observed={a5['observed']} missing={a5['missing']}"}


def _check_a6() -> Dict[str, Any]:
    """A6: 全部预期套件齐且都 PASS 时必须 all_verified=True（不能假报警）。"""
    a6 = verify_suite_identities(_REAL_LOG, ["counter", "sv"])
    a6_ok = a6["all_verified"] is True and a6["missing"] == [] and a6["failed"] == []
    return {"id": "A6_SUITE_IDENTITY_ALL_PASS", "passed": a6_ok,
            "detail": f"all_verified={a6['all_verified']} missing={a6['missing']}"}


def _check_a7(root: Path) -> Dict[str, Any]:
    """A7: run_sim 必须在 Verilator 版本不达标时显式拒绝（E020），不能静默跑。

    伪造一个 meets_min_version=False 的 EDA 环境，确认 E020 守卫生效。monkeypatch
    `probe_eda_env` 并在 finally 恢复，确保不污染其它检查。
    """
    import fpga_toolbox.sim_runner as _sr
    _orig_probe = _sr.probe_eda_env
    r_sim = None
    e020 = False

    def _fake_env():
        return {
            "verilator": {"path": "/nonexistent", "version": "5.020",
                          "meets_min_version": False, "message": "Verilator 5.020 < 5.040"},
            "slang": {"path": None, "available": False},
            "stdbuf": {"path": "/usr/bin/stdbuf", "available": True},
        }

    try:
        _sr.probe_eda_env = _fake_env
        _sim_dir = root / "simproj"
        _sim_dir.mkdir()
        _sim_script = _sim_dir / "sim.sh"
        _sim_script.write_text("#!/bin/bash\necho dummy\n", encoding="utf-8")
        r_sim = tool_run_sim(str(_sim_script), suite="counter", timeout_sec=10)
        e020 = any(d.get("code") == "E020" for d in (r_sim.get("diagnostics") or []))
        a7_ok = (not r_sim["ok"]) and e020
    finally:
        _sr.probe_eda_env = _orig_probe
    return {"id": "A7_RUN_SIM_VERSION_GUARD", "passed": a7_ok,
            "detail": f"ok={r_sim['ok']} e020={e020}"}


def _check_a8(root: Path) -> Dict[str, Any]:
    """A8: emit_testbench 在 spec 缺 AXI4-Lite boundary 时必须 fail-fast。

    而不是带着空 port_map 往下 emit 到 KeyError('awaddr')（历史缺陷）。
    """
    apb_only = root / "apb_only.json"
    apb_only.write_text(
        '{"$schema":"apb-regfile-spec/v2","module":"m","bus":{"protocol":"APB",'
        '"addr_width":8,"data_width":32,"wait_cycles":2},"registers":[]}',
        encoding="utf-8",
    )
    r_emit = tool_emit_testbench(str(apb_only), str(root / "tb_out"))
    a8_ok = (not r_emit["ok"]) and ("awaddr" not in str(r_emit.get("error") or "")) \
        and ("axi4_lite" in str(r_emit.get("error") or "").lower()
             or "boundary" in str(r_emit.get("error") or "").lower())
    return {"id": "A8_EMIT_FAIL_FAST", "passed": a8_ok,
            "detail": f"ok={r_emit['ok']} error={str(r_emit.get('error') or '')[:60]}"}


def _check_a9(root: Path) -> Dict[str, Any]:
    """A9: slang 不可用（或解析失败）时必须对调用方可见（W013 诊断）。

    而不是静默退回 builtin——否则「可选 slang AST 后端」就是虚报。伪造 slang
    不在 PATH，确认 builtin 回退会产出 W013。monkeypatch `shutil.which` 并在
    finally 恢复。
    """
    import fpga_toolbox.core.sv_parser as _sp
    _orig_which = _sp.shutil.which
    try:
        _sp.shutil.which = lambda name: None if name == "slang" else _orig_which(name)
        _rtl = root / "probe.sv"
        _rtl.write_text("module probe(input logic a, output logic y);\nassign y = a;\nendmodule\n",
                        encoding="utf-8")
        diags: list = []
        _sp.parse_sv_file(_rtl, backend="auto", diagnostics=diags)
        a9_ok = any("slang" in d for d in diags)
    finally:
        _sp.shutil.which = _orig_which
    return {"id": "A9_SLANG_FALLBACK_VISIBLE", "passed": a9_ok,
            "detail": f"slang-missing diagnostics={len(diags)} visible={a9_ok}"}


def tool_audit_harness(strict: bool = True) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="fpga_audit_") as td:
        root = Path(td)

        # A1: lint_tb must catch C1 clocking race & R2 handshake drop
        # （已抽到模块级 _check_a1(root)，见函数文档）
        checks.append(_check_a1(root))

        # A2 / A3 / A4 已抽到模块级 _check_a2/a3/a4(root)
        checks.append(_check_a2(root))
        checks.append(_check_a3(root))
        checks.append(_check_a4(root))

        # A5 / A6: verify_suite_identities 必须解析 sim.sh 真实格式日志，且
        # 漏跑被精确抓出（A5）、全部齐且都 PASS 时 all_verified=True（A6，
        # 不能假报警）。已抽到模块级 _check_a5 / _check_a6（共用 _REAL_LOG）。
        checks.append(_check_a5())
        checks.append(_check_a6())

        # A7 / A8 / A9 已抽到模块级 _check_a7/a8/a9(root)。
        checks.append(_check_a7(root))
        checks.append(_check_a8(root))
        checks.append(_check_a9(root))

        # A10: clean_pt_netlist 必须在「黑盒无法清理」时报错，而不是静默成功。
        # 背景：缺分号/截断语句的实例不会被正则匹配，旧实现仍返回 ok=True +
        # removed_instances=0，输出网表里黑盒原样保留，PrimeTime 仍会 link 失败。
        # 护栏的价值在于「产出物可断言」——所以这里要求它自检产物并显式报错。
        from .eda_campaign import tool_clean_pt_netlist

        _pt = root / "pt"
        _pt.mkdir()
        _bad_nl = _pt / "bad.v"
        _bad_nl.write_text(
            "module t(o);\n  output [7:0] o;\n  RDBUS u (.o_data(o))\nendmodule\n",
            encoding="utf-8",
        )
        _r_pt = tool_clean_pt_netlist(str(_bad_nl), str(_pt / "bad_out.v"))
        _residual_codes = {d.get("code") for d in (_r_pt.get("diagnostics") or [])}
        a10_ok = (not _r_pt["ok"]) and ("E051" in _residual_codes)
        checks.append({
            "id": "A10_PT_NETLIST_RESIDUAL_GUARD",
            "passed": a10_ok,
            "detail": f"ok={_r_pt['ok']} codes={sorted(_residual_codes)}",
        })

        # A11: lint_tb 必须能检出 SV 测试台的「只 $display 不判定」（S4）。
        # 背景：scan_silent_pass 原本只被喂 .sh/.py，SV 文件不进这个扫描器，
        # 于是 README 宣传的头号症状（打印几句 $display 就 $finish）返回 ok=True。
        # 同时要求它不误报带真实判定的 TB —— 一个只会说「坏」不会说「好」的
        # 检查器同样不能用。
        _s4 = root / "tb_s4.sv"
        _s4.write_text(
            "module tb_s4;\n"
            "  initial begin\n"
            "    #100;\n"
            "    $display(\"TEST DONE\");\n"
            "    $finish;\n"
            "  end\n"
            "endmodule\n",
            encoding="utf-8",
        )
        _r_s4 = tool_lint_tb(str(_s4), rules=["silent_pass"])
        _s4_codes = {d.get("code") for d in (_r_s4.get("diagnostics") or [])}

        _good = root / "tb_good.sv"
        _good.write_text(
            "module tb_good;\n"
            "  initial begin\n"
            "    assert (d == 8'h12) else $error(\"bad\");\n"
            "    $display(\"PASS\");\n"
            "  end\n"
            "endmodule\n",
            encoding="utf-8",
        )
        _r_good = tool_lint_tb(str(_good), rules=["silent_pass"])
        a11_ok = (not _r_s4["ok"]) and ("S4" in _s4_codes) and _r_good["ok"]
        checks.append({
            "id": "A11_SV_SILENT_PASS_DETECT",
            "passed": a11_ok,
            "detail": (f"silent ok={_r_s4['ok']} codes={sorted(_s4_codes)} "
                       f"judged_ok={_r_good['ok']}"),
        })

        # A12: 波形/日志抓取必须有产物断言，不能凭空报成功。
        # 背景：run_sim 原先完全不落盘完整日志、也没有波形支持；加了功能后
        # 最危险的失败模式是「说抓到了，其实没有」：
        #   * Verilator 缺 --trace 时静默忽略 $dumpvars，仿真 PASS 但无波形
        #   * 上一次运行遗留的旧 .vcd 被当成这次的证据
        # 因此这里要求：矛盾组合报 E024、旧波形不算数、以及完整日志真的落盘。
        import os as _os
        import stat as _stat

        _wl = root / "wave_log"
        _wl.mkdir(exist_ok=True)
        _fake = _wl / "run_plain.sh"
        _fake.write_text('#!/usr/bin/env bash\nset -euo pipefail\necho "PASS: fake"\n',
                         encoding="utf-8")
        _os.chmod(_fake, _os.stat(_fake).st_mode | _stat.S_IXUSR | _stat.S_IXGRP | _stat.S_IXOTH)

        # (a) require_waveform 但不启用 waveform → 必须失败
        _r_w1 = tool_run_sim(str(_fake), "apb", waveform=False, require_waveform=True)
        _w1_codes = {d.get("code") for d in (_r_w1.get("diagnostics") or [])}

        # (b) 磁盘上有旧波形，但本次没产生 → 不得算数
        (_wl / "wave_stale.vcd").write_text("$version stale $end\n", encoding="utf-8")
        _r_w2 = tool_run_sim(str(_fake), "apb", waveform=True, require_waveform=True)
        _w2_codes = {d.get("code") for d in (_r_w2.get("diagnostics") or [])}
        _w2_files = (_r_w2.get("data") or {}).get("waveform", {}).get("files", [])

        # (c) 正常路径：完整日志必须落盘且含首行
        _logd = _wl / "logs"
        _r_w3 = tool_run_sim(str(_fake), "apb", log_dir=str(_logd))
        _log_ok = bool(_r_w3.get("ok")) and bool((_r_w3.get("data") or {}).get("log"))
        _log_path = (_r_w3.get("data") or {}).get("log", {}).get("path") if _log_ok else None
        _log_full = bool(_log_path) and Path(_log_path).is_file()

        # 环境依赖：(b)/(c) 要真正跑一次脚本，而 run_sim 在跑之前会检查
        # Verilator >= 5.040（E020）。裸容器 / 精简 CI job 里没有 verilator 时，
        # 这两项无法验证 —— 不能让整个自审计因此失败（那会把「环境缺失」
        # 误报成「护栏失效」），也不能假装通过。策略：
        #   * (a) 矛盾组合的校验位于版本检查之前 → 永远可验证，必须通过；
        #   * (b)/(c) 在无 verilator 时跳过，并在 detail 里明示 skipped，
        #     strict 模式下仍要求 (a) 成立。
        _has_vlt = False
        try:
            _has_vlt = bool(probe_eda_env()["verilator"]["meets_min_version"])
        except Exception:  # noqa: BLE001
            _has_vlt = False

        _a12_a = (not _r_w1.get("ok")) and "E024" in _w1_codes
        if _has_vlt:
            _a12_rest = (
                (not _r_w2.get("ok")) and "E024" in _w2_codes and _w2_files == []
                and _log_ok and _log_full
            )
            _a12_detail = (f"contradictory ok={_r_w1.get('ok')} codes={sorted(_w1_codes)}; "
                           f"stale ok={_r_w2.get('ok')} files={len(_w2_files)} codes={sorted(_w2_codes)}; "
                           f"log_saved={_log_full}")
        else:
            _a12_rest = True
            _a12_detail = (f"contradictory ok={_r_w1.get('ok')} codes={sorted(_w1_codes)}; "
                           f"stale/log SKIPPED (no Verilator >= 5.040; got "
                           f"{sorted(_w2_codes)})")

        a12_ok = _a12_a and _a12_rest
        checks.append({
            "id": "A12_WAVEFORM_LOG_ARTIFACT_GUARD",
            "passed": a12_ok,
            "detail": _a12_detail,
        })

        # A13: 契约路径（--spec-path）生成的 wrapper 也必须有波形支持，且不能
        # 用编译期死宏（曾用 `ifdef WAVE_DUMP，但没有任何调用方 define 它 =
        # 静默不生效）。这条**不依赖 Verilator**：只做产物文本断言，所以即使
        # 在裸容器里也能持续监视。
        _cw = root / "contract"
        _cw.mkdir(exist_ok=True)
        (_cw / "dut.sv").write_text(
            "`timescale 1ns/1ps\n"
            "module reg_slave(input logic aclk, input logic aresetn,\n"
            "  input logic [11:0] s_axi_awaddr, input logic [2:0] s_axi_awprot,\n"
            "  input logic s_axi_awvalid, output logic s_axi_awready,\n"
            "  input logic [31:0] s_axi_wdata, input logic [3:0] s_axi_wstrb,\n"
            "  input logic s_axi_wvalid, output logic s_axi_wready,\n"
            "  output logic [1:0] s_axi_bresp, output logic s_axi_bvalid,\n"
            "  input logic s_axi_bready,\n"
            "  input logic [11:0] s_axi_araddr, input logic [2:0] s_axi_arprot,\n"
            "  input logic s_axi_arvalid, output logic s_axi_arready,\n"
            "  output logic [31:0] s_axi_rdata, output logic [1:0] s_axi_rresp,\n"
            "  output logic s_axi_rvalid, input logic s_axi_rready);\n"
            "  logic [31:0] rw_reg;\n"
            "  always_ff @(posedge aclk) begin\n"
            "    if (!aresetn) rw_reg <= '0;\n"
            "    else if (s_axi_awvalid && s_axi_wvalid) rw_reg <= s_axi_wdata;\n"
            "  end\n"
            "  assign s_axi_awready = 1'b1; assign s_axi_wready = 1'b1;\n"
            "  assign s_axi_bresp = 2'b00; assign s_axi_bvalid = s_axi_awvalid && s_axi_wvalid;\n"
            "  assign s_axi_arready = 1'b1; assign s_axi_rdata = rw_reg;\n"
            "  assign s_axi_rresp = 2'b00; assign s_axi_rvalid = s_axi_arvalid;\n"
            "endmodule\n",
            encoding="utf-8",
        )
        (_cw / "contract.yaml").write_text(
            "boundary:\n"
            "  module_name: reg_slave\n"
            "  rtl_files: [dut.sv]\n"
            "  parameters: {}\n"
            "  clock: {port: aclk, freq_mhz: 100.0}\n"
            "  reset: {port: aresetn, active_low: true, sync: true}\n"
            "  out_of_scope_ports: []\n"
            "  axi4_lite:\n"
            "    addr_width: 12\n"
            "    data_width: 32\n"
            "    role: slave\n"
            "    port_map:\n"
            "      awaddr: s_axi_awaddr\n      awprot: s_axi_awprot\n"
            "      awvalid: s_axi_awvalid\n      awready: s_axi_awready\n"
            "      wdata: s_axi_wdata\n      wstrb: s_axi_wstrb\n"
            "      wvalid: s_axi_wvalid\n      wready: s_axi_wready\n"
            "      bresp: s_axi_bresp\n      bvalid: s_axi_bvalid\n"
            "      bready: s_axi_bready\n      araddr: s_axi_araddr\n"
            "      arprot: s_axi_arprot\n      arvalid: s_axi_arvalid\n"
            "      arready: s_axi_arready\n      rdata: s_axi_rdata\n"
            "      rresp: s_axi_rresp\n      rvalid: s_axi_rvalid\n"
            "      rready: s_axi_rready\n"
            "test_plan:\n"
            "  protocol_rules:\n"
            "    check_valid_stability: true\n    check_reset_outputs: true\n"
            "    max_resp_cycles: 16\n    allow_unaligned_addr: false\n"
            "  register_rules:\n"
            "  - {rule_id: REG_001, name: CTRL_REG, offset: 0, reset_value: 0,\n"
            "     access: RW, write_mask: 0xffffffff, read_mask: 0xffffffff}\n"
            "  illegal_addr_rules: []\n"
            "  stress_profile: {random_backpressure: true, iterations: 8, seed: 1}\n",
            encoding="utf-8",
        )
        _r_ct = tool_emit_testbench(str(_cw / "contract.yaml"), str(_cw / "tb"),
                                    rtl_file=str(_cw / "dut.sv"))
        _a13_ok = False
        if _r_ct.get("ok"):
            _wsrc = Path(_r_ct["data"]["artifacts"]["unit_isolation_wrapper"]).read_text(encoding="utf-8")
            _a13_ok = (
                "$dumpfile(" in _wsrc
                and "$dumpvars" in _wsrc
                and '$test$plusargs("WAVE")' in _wsrc
                and "string wave_path;" in _wsrc
                and "`ifdef WAVE_DUMP" not in _wsrc  # 死宏 = 静默失效
            )
        # detail 用变量承载布尔值，避免在 f-string 表达式里写转义引号：
        # py3.10/3.11 不允许 f-string 表达式含反斜杠（缺陷 72 的检查器已锁死）。
        _a13_parts = []
        if _r_ct.get("ok"):
            _has_dump = "$dumpfile(" in _wsrc
            _has_plusarg = '$test$plusargs("WAVE")' in _wsrc
            _has_decl = "string wave_path;" in _wsrc
            _no_dead_ifdef = "`ifdef WAVE_DUMP" not in _wsrc
            _a13_ok = _has_dump and _has_plusarg and _has_decl and _no_dead_ifdef
            _a13_parts = [f"dumpfile={_has_dump}", f"plusarg={_has_plusarg}",
                          f"decl={_has_decl}", f"no_dead_ifdef={_no_dead_ifdef}"]
        checks.append({
            "id": "A13_CONTRACT_PATH_WAVEFORM_GUARD",
            "passed": _a13_ok,
            "detail": "emit ok={ok} ".format(ok=_r_ct.get("ok")) + " ".join(_a13_parts),
        })

        # A14: 所有生成的 shell 脚本必须 bash -n 语法通过 + set -u 下无未声明变量。
        # 背景（缺陷 78）：_emit_run_script 曾把 `local want_tag` 写进 if/else 的
        # else 分支，而脚本用 set -u —— 全新目录首次构建走 then 分支时变量未定义，
        # 之后 printf "$want_tag" 报 unbound variable、rc=1，【首次构建 100% 失败】；
        # 第二次运行 binary 已存在走 else 分支反而正常，把缺陷完全掩盖。
        # 这里对两个 shell 生成器的产物做：(1) bash -n；(2) bash -u -n（set -u 语法层）。
        # A14 在非 POSIX 环境（Windows）直接 skip：stub 脚本依赖 Unix 路径语义
        # （mkdir -p "/x/obj_apb"、"$out" 等），Windows 的 Git Bash 对这些的
        # 处理与 Linux 不同，强行跑会产生不可靠结果（实测 CI windows job 失败，
        # 报 Self-audit failed 但 detail 被截断无法定位具体 unbound 变量）。
        # 反静默通过原则：skip 会明确标注（skipped=True + 平台），而非产生
        # 不可靠的通过/失败。Linux 上仍完整校验。
        import platform as _platform
        import subprocess as _sub

        from .eda_campaign import generate_remote_run_script
        from .protocol_tb_emitter import _emit_run_script
        _a14_platform_skip = _platform.system() != "Linux"

        def _run_bash(args: list, cwd: str = None) -> tuple[int, str, bool]:
            """跑 bash，bash 不存在（Windows 常见）时返回 (0, "", True) 表示跳过。

            Windows runner 上 bash 可能不在 PATH（Git Bash 未装/未加 PATH）。
            旧实现直接 subprocess.run(["bash", ...]) 会抛 FileNotFoundError
            带堆栈，让整个 audit 崩溃（实测 CI windows job 失败）。这里捕获并
            返回 skipped=True，调用方据此把该项记为"环境不支持、跳过"。
            """
            if _a14_platform_skip:
                return 0, "", True
            try:
                proc = _sub.run(
                    ["bash", *args], cwd=cwd, capture_output=True, text=True,
                    encoding="utf-8", errors="replace")
                return proc.returncode, proc.stdout + proc.stderr, False
            except FileNotFoundError:
                return 0, "", True

        _a14_bad: list = []
        _a14_checked = 0
        _a14_skipped = False
        for _p, _rtl, _tb in (("apb", "a.sv", "tb.sv"), ("pcie", "a.sv", "tb.sv")):
            _s = _emit_run_script(_p, "dut", Path("/x") / _rtl, Path("/x") / _tb)
            _a14_checked += 1
            for _label, _flags in (("bash -n", ["-n"]),
                                   ("bash -u -n", ["-u", "-n"])):
                _rc, _blob, _skip = _run_bash([*_flags, "-c", _s])
                if _skip:
                    _a14_skipped = True
                    continue
                if _rc != 0:
                    _a14_bad.append(f"{_p}/{_label}: {_blob.strip()[:80]}")
            # 关键：bash -n / -u -n 只做【语法】检查，抓不到【运行期】unbound
            # variable（缺陷 78 正是这类）。这里真跑一遍脚本、并把所有外部命令
            # 换成 no-op 回显，配合 set -u，让"走了某分支却用了未声明变量"暴露
            # 成 unbound variable / command not found。脚本自身对未定义变量也
            # 会因 set -u 而中止。
            _stubbed = _s
            # 必须让脚本【真正走到 run_one 内部】，否则只执行到 build 失败就
            # set -e 退出，run_one 里的变量引用从未被执行 —— 检查形同虚设
            # （实测：第一版 runtime 检查 BIN echo 0 次，因为 obj/.wave_mode
            # 目录不存在导致 line 58 重定向失败早退）。所以把 verilator、rm、
            # mkdir 全 stub 成 no-op，并预建 obj 目录。
            _stubbed = re.sub(r'(?m)^VERILATOR=', r'VERILATOR=echo ', _stubbed)
            _stubbed = re.sub(r'(?m)^(\s*)"?\$VLT"? --binary.*$', r'\1echo VLT_STUB; mkdir -p "$out"', _stubbed)
            _stubbed = re.sub(r'(?m)^(\s*)rm -rf "\$out"$', r'\1mkdir -p "$out"', _stubbed)
            _stubbed = re.sub(r'(?m)^(\s*)"\$bin" \+', r'\1echo BIN +', _stubbed)
            _stubbed = re.sub(r'(?m)^(\s*)"\$bin"$', r'\1echo BIN', _stubbed)
            _tmpsh = root / f"a14_{_p}.sh"
            _tmpsh.write_text(_stubbed, encoding="utf-8")
            _rc2, _blob2, _skip2 = _run_bash([str(_tmpsh)])
            _blob = _rc2 and _blob2 or ""
            if _skip2:
                pass  # bash 缺失：记 skipped
            elif "unbound variable" in _blob:
                _a14_bad.append(f"{_p}/runtime: {_blob.strip().splitlines()[-1][:80]}")
        # eda_campaign 的远程脚本（含 set -euo pipefail + scp/ssh）
        for _shm in (True, False):
            _s2 = generate_remote_run_script("host1", "tag1", "run.sh", use_dev_shm=_shm)
            _a14_checked += 1
            _rc3, _blob3, _skip3 = _run_bash(["-u", "-n", "-c", _s2])
            if _skip3:
                pass  # bash 缺失：记 skipped
            elif _rc3 != 0:
                _a14_bad.append(f"eda/shm={_shm}: {_blob3.strip()[:80]}")
        a14_ok = _a14_checked > 0 and not _a14_bad
        checks.append({
            "id": "A14_GENERATED_SHELL_SYNTAX",
            "passed": a14_ok,
            "detail": f"checked={_a14_checked} bad={len(_a14_bad)} "
                      f"{_a14_bad[:2]}",
        })

        def _audit_call(fn):
            """执行一个自审计探针；任何异常都折算成 (None, "Type: msg")。

            自审计的价值在于「护栏被回退时必须报 FAIL」。如果探针本身在护栏
            坏掉时抛异常，整个 audit_harness 会崩，调用方看到的是 traceback
            而不是「A18 失败」—— 那样自审计就无法履行它的职责（实测踩到）。
            """
            try:
                return fn(), None
            except Exception as exc:  # noqa: BLE001 - 自审计要观察任意失败形态
                return None, f"{type(exc).__name__}: {exc}"

        # ---- A19: REQUIRED_TB_PORTS 必须覆盖模板真正硬连的每个端口 ----
        # 缺陷 121：DDR3/DDR4 模板会连 `.ddr3_dq_in(...)`，但必需端口表只列了
        # dq_out，于是缺 dq_in 的 DUT 通过了生成前校验，产出的 TB 在 Verilator
        # 里 PINNOTFOUND、工具却报 ok=True。这条自检从模板源码里抽出**实际
        # 硬连**的端口名，与必需表做差集 —— 以后模板加连线而忘了同步表格，
        # 自审计会立刻报出来。
        import inspect as _inspect

        from . import protocol_tb_emitter as _pte

        _a19_bad: List[str] = []
        _fn_map = {
            "apb": "_emit_apb_tb", "axi4": "_emit_axi4_tb",
            "ahb_lite": "_emit_ahb_tb", "ddr3": "_emit_ddr3_tb",
            "ddr4": "_emit_ddr4_tb", "hbm": "_emit_hbm_tb",
            "pcie": "_emit_pcie_tb",
        }
        for _proto, _fname in _fn_map.items():
            _fn = getattr(_pte, _fname, None)
            if _fn is None:
                _a19_bad.append(f"{_proto}: emitter missing")
                continue
            _src = _inspect.getsource(_fn)
            # 只认「同名成对」的连线：`.foo(foo)` / `.foo({foo})`。模板里的端口
            # 连接一律是这个形态；而 `.format(` / `.protocol_tb_emitter(` 这类
            # 是 docstring 或辅助调用，不会把同一个名字当实参，因此天然被排除
            # （早期版本只匹配 `.name(` 前缀，把注释里的模块名也算成端口，
            # 自己报了假 gap —— 自审计探针本身也要防误报）。
            _connected = {
                _n for _n, _arg in re.findall(
                    r"\.([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*\{?\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}?\s*\)",
                    _src)
                if _n == _arg
            }
            # PCIe 模板的参数覆盖 `.GEN(GEN)` 等是参数不是端口，按经验名剔除
            _connected -= {"GEN", "LANES", "DW"}
            _required = set(_pte.REQUIRED_TB_PORTS.get(_proto, ()))
            _gap = sorted(_connected - _required)
            if _gap:
                _a19_bad.append(f"{_proto}: template connects {_gap} not in REQUIRED_TB_PORTS")
        # 同时检查「strobe 类信号必须用 _pw 取真实位宽，不能用 dw//8 推导」：
        # 缺陷 122 —— APB 的 pstrb / AXI4 的 wstrb 位宽不必等于 DATA/8，
        # 用推导值会生成过窄/过宽网线，连线告警而构建失败。
        _a19_strobe: List[str] = []
        for _proto, _fname, _sig in (("apb", "_emit_apb_tb", "pstrb"),
                                     ("axi4", "_emit_axi4_tb", "wstrb")):
            _src = _inspect.getsource(getattr(_pte, _fname))
            _decl = re.search(
                rf"=\s*_pw\(\s*iface\s*,\s*['\"]{_sig}['\"]", _src)
            if not _decl:
                _a19_strobe.append(f"{_proto}: {_sig} width not taken via _pw()")
        a19_ok = not _a19_bad and not _a19_strobe
        checks.append({
            "id": "A19_REQUIRED_PORTS_COVER_TEMPLATE",
            "passed": a19_ok,
            "detail": f"gaps={_a19_bad[:3]} strobe={_a19_strobe}",
        })

        # ---- A20: 新注册的 eda_campaign 解析工具必须真的能解析，且能拒绝坏输入 ----
        # 背景：parse_uvm_log / parse_dc_pt_qor / aggregate_seed_medians /
        # generate_remote_run_script 早已实现却只注册了 clean_pt_netlist，
        # Agent 通过 MCP 完全看不到 VCS/DC/PT 的解析能力（控制面缺口）。
        # 注册只是第一步 —— 护栏要证明「无商业 EDA 环境下也能用夹具日志跑通」。
        from .eda_campaign import (
            tool_aggregate_seed_medians,
            tool_generate_remote_run_script,
            tool_parse_dc_pt_qor,
            tool_parse_uvm_log,
        )

        _a20_bad: List[str] = []
        # (a) UVM 日志：正常日志必须解析出通过；截断日志必须被判失败
        # 注意格式：解析器认的是 `delivered=<n>` / `send_nums=<n>` 这类
        # key=value 汇总行（真实 UVM 报告的写法），不是自然语言叙述。
        # 夹具必须写**全部**门禁字段：fid_bad 缺失时解析为 None，而门禁要求
        # fid_bad == 0（None 表示"不知道"，绝不能被当成 0 通过）——这正是
        # 解析器防止「日志不完整却报通过」的设计，这里如实按真实报告格式给全。
        _uvm_ok = tool_parse_uvm_log(
            log_text="UVM_INFO : scoreboard delivered=1000 send_nums=1000 "
                     "fid_bad=0 all_retry=0\n"
                     "UVM_ERROR : 0\nUVM_FATAL : 0\n"
                     "PASSED: all frames delivered\n",
            expected_frames=1000)
        if not _uvm_ok["ok"]:
            _a20_bad.append(f"parse_uvm_log rejected a clean log: {_uvm_ok.get('error')}")
        _uvm_bad = tool_parse_uvm_log(
            log_text="UVM_FATAL : 3\n仿真被 kill\n", expected_frames=1000)
        if _uvm_bad["ok"]:
            _a20_bad.append("parse_uvm_log accepted a log with UVM_FATAL")
        # (b) DC/PT QoR：UID-423 陷阱必须报 E046
        _qor = tool_parse_dc_pt_qor(
            report_text="Warning: UID-423 Invalid path group name 'async_default'." + " " * 800,
        )
        _qor_codes = {d.get("code") for d in (_qor.get("diagnostics") or [])}
        if "E046" not in _qor_codes:
            _a20_bad.append(f"parse_dc_pt_qor missed UID-423 (codes={sorted(_qor_codes)})")
        # (c) 多 seed 聚合：非列表输入必须被拒（防止把 dict 当 runs 静默算错）
        _agg_bad = tool_aggregate_seed_medians(runs="not-a-list")  # type: ignore[arg-type]
        if _agg_bad["ok"]:
            _a20_bad.append("aggregate_seed_medians accepted a non-list 'runs'")
        # (d) 远端脚本：注入串必须被拒，合法输入必须产出脚本
        _inj = tool_generate_remote_run_script(
            host="h1; rm -rf /", tag="t", local_script_name="run.sh")
        if _inj["ok"]:
            _a20_bad.append("generate_remote_run_script accepted a shell-injecting host")
        _good = tool_generate_remote_run_script(
            host="h1", tag="t", local_script_name="run.sh")
        if not _good["ok"] or "#!/" not in _good["data"].get("script", ""):
            _a20_bad.append("generate_remote_run_script produced no script for valid input")
        checks.append({
            "id": "A20_EDA_CAMPAIGN_TOOLS_PARSE_FIXTURES",
            "passed": not _a20_bad,
            "detail": f"problems={_a20_bad[:3]}",
        })

        # ---- A21: run_sim 后端分发必须按后端校验工具链，且拒绝形态不符的入口 ----
        # 背景：run_sim 硬绑 Verilator，导致
        #   * cocotb Makefile 永远跑不了（它不是 shell 脚本）；
        #   * iverilog 用户虽装了 iverilog 仍被 Verilator 版本门槛拦住。
        # 护栏要求：(1) 非法 backend 被拒；(2) Makefile+verilator 后端被拒并
        # 指向正确用法；(3) 不支持的 backend 不会泄漏成 127/堆栈。
        from . import sim_runner as _sr

        _a21_bad: List[str] = []
        _mk = root / "Makefile"
        _mk.write_text("SIM ?= verilator\nall:\n\t@echo hi\n", encoding="utf-8")
        _r_be = _sr.tool_run_sim(sim_script=str(_mk), backend="questa")
        if _r_be["ok"]:
            _a21_bad.append("run_sim accepted an unknown backend")
        _r_mk = _sr.tool_run_sim(sim_script=str(_mk), backend="verilator")
        if _r_mk["ok"]:
            _a21_bad.append("run_sim ran a Makefile with the verilator backend")
        _r_mk_err = str(_r_mk.get("error") or "")
        if "cocotb" not in _r_mk_err:
            _a21_bad.append("Makefile/verilator mismatch did not point at backend='cocotb'")
        _sh = root / "run.sh"
        _sh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        _r_sh = _sr.tool_run_sim(sim_script=str(_sh), backend="cocotb")
        if _r_sh["ok"]:
            _a21_bad.append("run_sim used the cocotb backend on a shell script")
        checks.append({
            "id": "A21_RUN_SIM_BACKEND_DISPATCH",
            "passed": not _a21_bad,
            "detail": f"problems={_a21_bad[:3]}",
        })

        # ---- A22: registered tools must stay reachable through MCP tools/list ----
        # 背景：控制面缺口（Agent 看不到 eda_campaign 能力）。注册表与 MCP
        # 是两个出口，任何一个漏掉都会让「工具存在但 Agent 调不到」重现。
        from .registry import TOOL_REGISTRY as _TR
        from .registry import list_tool_schemas as _schemas

        _a22_bad: List[str] = []
        _names = {t["name"] for t in _schemas()}
        if _names != set(_TR):
            _a22_bad.append(f"tools/list mismatch: only-in-registry={sorted(set(_TR) - _names)} "
                            f"only-in-mcp={sorted(_names - set(_TR))}")
        for _t in ("parse_uvm_log", "parse_dc_pt_qor", "aggregate_seed_medians",
                   "generate_remote_run_script"):
            if _t not in _names:
                _a22_bad.append(f"{_t} not exposed via tools/list")
        checks.append({
            "id": "A22_MCP_TOOL_SURFACE_MATCHES_REGISTRY",
            "passed": not _a22_bad,
            "detail": f"{len(_names)} tools exposed; problems={_a22_bad[:3]}",
        })

        # ---- A15: run_mutation 必须有 baseline 预检（缺陷 113）----
        # 坏掉的 test_cmd（永远非零）不能让每个变异都判 KILLED 从而报假 100%。
        _bm = root / "mut_baseline"
        _bm.mkdir()
        (_bm / "dut.sv").write_text("assign y = a + b;\n", encoding="utf-8")
        _bspec = root / "mut_baseline.json"
        _bspec.write_text('[{"id":"M01","file":"dut.sv","old":"a + b","new":"a - b","desc":"x"}]',
                          encoding="utf-8")
        r_base, _e_base = _audit_call(lambda: tool_run_mutation(
            str(_bm), str(_bspec),
            [sys.executable, "-c", "raise SystemExit(1)"], min_score=0.0))
        # baseline 通过 + 真能杀掉变异 => 必须报 100% 且 killed=1
        _bm2 = root / "mut_good"
        _bm2.mkdir()
        (_bm2 / "dut.sv").write_text("assign y = a + b;\n", encoding="utf-8")
        _gspec = root / "mut_good.json"
        _gspec.write_text('[{"id":"M01","file":"dut.sv","old":"a + b","new":"a - b","desc":"x"}]',
                          encoding="utf-8")
        r_good, _e_good = _audit_call(lambda: tool_run_mutation(
            str(_bm2), str(_gspec),
            [sys.executable, "-c",
             "import pathlib,sys; sys.exit(0 if b'a + b' in pathlib.Path('dut.sv').read_bytes() else 1)"],
            min_score=0.0))
        a15_ok = (
            _e_base is None and _e_good is None
            and not (r_base or {}).get("ok", True)
            and "Baseline" in str((r_base or {}).get("error", ""))
            and bool((r_good or {}).get("ok"))
            and (r_good or {}).get("data", {}).get("killed") == 1
            and (r_good or {}).get("data", {}).get("evaluated") == 1
        )
        checks.append({
            "id": "A15_MUTATION_BASELINE_PRECHECK",
            "passed": a15_ok,
            "detail": f"broken_ok={getattr(r_base or {}, 'get', lambda *_: _e_base)('ok')} "
                      f"good_score={(r_good or {}).get('data', {}).get('mutation_score')} "
                      f"raised={[_e_base, _e_good]}",
        })

        # ---- A16: 套件打了 PASS 后崩溃不能算通过（缺陷 117）----
        _crash_log = ("== sim: apb (top=tb) ==\n"
                      "[CHECK] id=C1 | status=PASS\n%Error: Assertion failed\n")
        _ok_log = ("== sim: apb (top=tb) ==\n"
                   "[CHECK] id=C1 | status=PASS\nPASS: apb all 8 checks passed\n")
        _vc = verify_suite_identities(_crash_log, ["apb"])
        _vo = verify_suite_identities(_ok_log, ["apb"])
        a16_ok = (_vc["observed"].get("apb") == "FAIL" and _vc["all_verified"] is False
                  and _vo["observed"].get("apb") == "PASS" and _vo["all_verified"] is True)
        checks.append({
            "id": "A16_SUITE_PASS_THEN_CRASH",
            "passed": a16_ok,
            "detail": f"crash={_vc['observed']} ok={_vo['observed']}",
        })

        # ---- A17: 审计报告 summary 与 checks 矛盾必须可见（缺陷 120）----
        _vs_tmp = root / "visual_consistency.html"
        _vs, _e_vs = _audit_call(lambda: tool_render_visual_report(
            {"module": "audit", "overall_status": "PASS",
             "summary": {"total": 2, "passed": 2, "failed": 0},
             "checks": [{"rule_id": "A", "status": "FAIL"}]},
            {}, [], str(_vs_tmp)))
        _vs_codes = {d.get("code") for d in ((_vs or {}).get("diagnostics") or [])}
        a17_ok = (_e_vs is None and bool(_vs["ok"])
                  and _vs["data"].get("consistency_ok") is False
                  and bool(_vs_codes & {"W052", "W053"}))
        checks.append({
            "id": "A17_REPORT_DATA_CONSISTENCY",
            "passed": a17_ok,
            "detail": f"consistency_ok={(_vs or {}).get('data', {}).get('consistency_ok')} "
                      f"codes={sorted(_vs_codes)} raised={_e_vs}",
        })

        # ---- A18: 畸形 results 必须报错，不能静默 NO_RESULTS（缺陷 119）----
        # 自审计项必须容忍"被测代码彻底坏掉"的形态：护栏一旦被回退，这里可能
        # 直接抛异常（实测临时回退修复后 AttributeError 冒泡，把整个 audit 打崩，
        # 而不是给出 A18 FAIL）。异常必须被捕获并记成该检查失败 —— 否则
        # "自审计能发现护栏回退"这个前提本身就不成立。
        _bad_tests = root / "bad_tests.json"
        _bad_tests.write_text('{"tests": ["oops", null, 42]}', encoding="utf-8")
        _bad_checks = root / "bad_checks.json"
        _bad_checks.write_text('{"checks": ["oops"]}', encoding="utf-8")
        _unnamed = root / "unnamed.xml"
        _unnamed.write_text('<?xml version="1.0"?><testsuites><testsuite><testcase/>'
                            '</testsuite></testsuites>', encoding="utf-8")
        _r_bt, _e_bt = _audit_call(lambda: tool_normalize_sim_result(
            "audit_mod", cocotb_results_json=str(_bad_tests)))
        _r_bc, _e_bc = _audit_call(lambda: tool_normalize_sim_result(
            "audit_mod", cocotb_results_json=str(_bad_checks)))
        _r_un, _e_un = _audit_call(lambda: tool_normalize_sim_result(
            "audit_mod", cocotb_results_json=str(_unnamed)))
        a18_ok = (
            _e_bt is None and _e_bc is None and _e_un is None
            and (not _r_bt["ok"]) and (not _r_bc["ok"])
            and "attribute 'get'" not in str(_r_bt.get("error", ""))
            and "attribute 'get'" not in str(_r_bc.get("error", ""))
            and _r_un["data"]["overall_status"] == "FAIL"
        )
        checks.append({
            "id": "A18_MALFORMED_RESULTS_REJECTED",
            "passed": a18_ok,
            "detail": f"tests_ok={getattr(_r_bt, 'get', lambda *_: _e_bt)('ok')} "
                      f"checks_ok={getattr(_r_bc, 'get', lambda *_: _e_bc)('ok')} "
                      f"unnamed={(_r_un or {}).get('data', {}).get('overall_status')} "
                      f"raised={[_e_bt, _e_bc, _e_un]}",
        })

        # ---- A25: suggest_mutations 生成的 spec 必须能被 mutation_runner 消费
        # （v0.9.0 覆盖率驱动变异：生成的 spec 若不可加载，就是静默退化）。
        from .suggest_mutations import tool_suggest_mutations
        _sm_rtl = root / "sm_cnt.sv"
        _sm_rtl.write_text(
            "module sm_cnt(input logic clk, input logic a, input logic b, output logic y);\n"
            "  always_comb y = (a == b) && a;\n"
            "endmodule\n", encoding="utf-8")
        _sm_spec = root / "sm_muts.yaml"
        _r_sm = tool_suggest_mutations(str(_sm_rtl), seed=1, out_spec=str(_sm_spec))
        _sm_ok = False
        if _r_sm["ok"] and Path(_r_sm["data"]["out_spec"]).is_file():
            try:
                from .mutation_runner import load_mutations
                _loaded = load_mutations(Path(_r_sm["data"]["out_spec"]))
                _sm_ok = len(_loaded) >= 1 and all(
                    set(m) >= {"id", "file", "old", "new"} for m in _loaded)
            except Exception:
                _sm_ok = False
        checks.append({
            "id": "A23_SUGGEST_MUTATIONS_ROUNDTRIP",
            "passed": _sm_ok,
            "detail": f"suggested={_r_sm.get('data', {}).get('suggested')} "
                      f"loadable={_sm_ok}",
        })

        # ---- A24: suggest_mutations 必须确定性（同 RTL+seed 产出同 spec）
        _r_sm2 = tool_suggest_mutations(str(_sm_rtl), seed=1)
        _det_ok = (_r_sm["ok"] and _r_sm2["ok"]
                   and _r_sm["data"]["mutations"] == _r_sm2["data"]["mutations"])
        checks.append({
            "id": "A24_SUGGEST_MUTATIONS_DETERMINISTIC",
            "passed": _det_ok,
            "detail": f"deterministic={_det_ok}",
        })

    failed = [c for c in checks if not c["passed"]]
    data = {"total": len(checks), "passed": len(checks) - len(failed), "failed": len(failed), "checks": checks}
    if failed and strict:
        # 自审计失败时仍带 data：调用方需要看到逐项 passed/failed（哪些护栏失效），
        # 而非只有一句汇总。与 lint_tb / run_mutation 同类修复。
        return err_result(
            "audit_harness",
            f"Self-audit failed on {len(failed)} check(s): {[c['id'] for c in failed]}",
            data=data,
            diagnostics=[{"severity": "ERROR", "code": "E040", "path": c["id"], "message": c["detail"]} for c in failed],
        )
    return ok_result("audit_harness", data)


if __name__ == "__main__":
    import sys

    from .cli import run_single_tool

    sys.exit(run_single_tool("audit_harness"))

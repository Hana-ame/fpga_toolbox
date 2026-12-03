"""可组合多端口 harness —— 用户审计第三部分第一条（P0）。

## 审计原文

「整体式模板导致组合爆炸，无法充当『中间段』夹具。当前多协议模板有两个
结构性限制：单协议模板全部固定为 DUT=Slave 视角；多接口 DUT 只驱动一个
接口，其余端口用 `lint_off PINMISSING` 悬空（W056）。虽然 emitters/bridges/
做了 8 种双边桥接联合 TB，但真实分段模块往往是多口并存（例如"APB 配寄存器
+ 2 路 AXI-Stream 输入 + 1 路 AXI4 读内存 + 1 路自定义输出"），靠穷举两两
组合的静态模板永远覆盖不完。」

建议方案：「放弃按协议组合写死 SV 整体模板，改为自动生成一个多时钟、多接口、
**零悬空**的顶层 Wrapper + Harness」。

## 实测确认的缺陷

`combo_top`（APB + 2 路 AXI-Stream + 自定义输出）走 `emit_testbench`：
只生成单 AXI-Stream 模板，`s1_axis_*` 与 `out_valid`/`out_data` **一个都不
出现**，`uncovered_interfaces` 报 2 个。

## 本文件守住的不变量

`emit_harness` 不看协议组合，机械地为**每个**接口挂驱动，硬保证零悬空。
"""

from __future__ import annotations

# Windows cp1252 stdout 修正 + import 路径引导（与其它 test 文件同一套）。
try:
    import _utf8  # noqa: F401
except ModuleNotFoundError:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    import _utf8  # noqa: F401

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fpga_toolbox.emitters.multi_port import (  # noqa: E402
    plan_harness,
    render_harness,
    verify_no_dangling,
)
from fpga_toolbox.registry import call_tool  # noqa: E402

#: 审计原文举的真实形态：APB 配置 + 2 路 AXI-Stream 输入 + 1 路自定义输出。
_COMBO = """module combo_top (
  input  logic         pclk,
  input  logic         presetn,
  input  logic         psel, penable, pwrite,
  input  logic [7:0]   paddr,
  input  logic [31:0]  pwdata,
  output logic [31:0]  prdata,
  output logic         pready,
  input  logic         s0_axis_tvalid,
  output logic         s0_axis_tready,
  input  logic [31:0]  s0_axis_tdata,
  input  logic         s1_axis_tvalid,
  output logic         s1_axis_tready,
  input  logic [31:0]  s1_axis_tdata,
  output logic         out_valid,
  input  logic         out_ready,
  output logic [31:0]  out_data
);
  assign s0_axis_tready = 1'b1;
  assign s1_axis_tready = 1'b1;
  assign prdata = pwdata;
  assign pready = psel;
  assign out_valid = s0_axis_tvalid & s1_axis_tvalid;
  assign out_data  = s0_axis_tdata + s1_axis_tdata;
endmodule
"""


def _has_sim() -> bool:
    return bool(shutil.which("iverilog")) and bool(shutil.which("vvp"))


def _write_dut(td: Path) -> Path:
    f = td / "combo_top.sv"
    f.write_text(_COMBO, encoding="utf-8")
    return f


# ---------------------------------------------------------------------------
# 1. 零悬空：每个 DUT 端口都被连接
# ---------------------------------------------------------------------------
def test_every_port_is_connected() -> None:
    """**本工具的核心契约**：没有任何 DUT 端口悬空。

    这正是审计指出的缺陷（其余端口用 lint_off PINMISSING 悬空）。所以生成
    之后自己查一遍例化体，比信任"我们写对了"可靠。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        mod = r["data"]["modules"][0]
        plan = plan_harness(mod)
        src, _notes = render_harness(plan)
        dangling = verify_no_dangling(src, plan)
        assert not dangling, f"生成物有悬空端口（审计要消灭的正是这个）: {dangling}"
        # 端口全集必须等于 RTL 的真实端口数
        assert len(plan.bindings) == 18, (
            f"应绑定 18 个端口，实际 {len(plan.bindings)}: "
            f"{[b.port for b in plan.bindings]}")


# ---------------------------------------------------------------------------
# 2. 所有接口都被识别并挂上驱动（不只第一个）
# ---------------------------------------------------------------------------
def test_all_interfaces_get_a_driver() -> None:
    """4 个接口（2×AXIS + APB + 自定义握手）都要有驱动，不能只挑一个。

    旧 `emit_testbench` 只驱动第一个接口，其余悬空 —— 这就是"整体式模板"
    的局限。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        plan = plan_harness(r["data"]["modules"][0])
        ids = sorted(i["iface_id"] for i in plan.interfaces)
        assert len(ids) == 4, f"应识别 4 个接口，实际 {ids}"
        # 每个接口都要有驱动 task（生成物里要有 drive_<safe> 定义）
        src, _ = render_harness(plan)
        for iface in plan.interfaces:
            import re as _re
            safe = _re.sub(r"\W", "_", f"{iface['protocol']}_{iface['group']}")
            assert f"task automatic drive_{safe}(" in src, (
                f"接口 {iface['iface_id']} 没有驱动 task:\n{src[:2000]}")


# ---------------------------------------------------------------------------
# 3. 所有时钟域都翻转（多时钟不 tie 死）
# ---------------------------------------------------------------------------
def test_all_clock_domains_toggle() -> None:
    """多时钟 DUT 的所有时钟都要有 `always #` 翻转，且频率不同。

    与 changelog 173 的多时钟策略一致：同频会让跨域握手退化成同拍完成。
    """
    src_multi = """module two_clk (
  input  logic       pclk,
  input  logic       aclk,
  input  logic       din,
  output logic       dout
);
  logic p_q, a_q;
  always_ff @(posedge pclk) p_q <= din;
  always_ff @(posedge aclk) a_q <= p_q;
  assign dout = a_q;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "two_clk.sv"
        f.write_text(src_multi, encoding="utf-8")
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        plan = plan_harness(r["data"]["modules"][0])
        src, _ = render_harness(plan)
        toggles = [ln for ln in src.splitlines() if "always #" in ln]
        assert len(toggles) == 2, f"两个时钟都要翻转: {toggles}"
        # 频率必须不同（否则多域等价于同步域）
        halves = set()
        import re as _re
        for ln in toggles:
            m = _re.search(r"always #(\d+)", ln)
            if m:
                halves.add(m.group(1))
        assert len(halves) > 1, f"所有时钟同频，会掩盖 CDC 缺陷: {toggles}"


# ---------------------------------------------------------------------------
# 4. DUT 输出不能被驱动（多驱动冲突）
# ---------------------------------------------------------------------------
def test_dut_outputs_are_read_not_driven() -> None:
    """DUT 的 output 端口只能被读，绝不能 `<=` 赋值。

    实测过的真实编译错误：
        error: reg h_out_valid; cannot be driven by primitives ...
        Port 16 (out_valid) of combo_top is connected to h_out_valid
    根因是驱动代码没区分方向。所以这里断言：所有 output 端口名都不出现在
    `h_<name> <=` 赋值语句的左侧。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        plan = plan_harness(r["data"]["modules"][0])
        src, _ = render_harness(plan)
        outs = [b.port for b in plan.bindings if b.direction == "output"]
        assert outs, "本夹具应有 output 端口"
        for pn in outs:
            # 允许出现在右值（读取），但不能出现在赋值左侧
            assert f"h_{pn} <=" not in src, (
                f"DUT output {pn} 被 harness 驱动了（会 multi-driver 冲突）:\n"
                + "\n".join(ln for ln in src.splitlines() if f"h_{pn} <=" in ln))


# ---------------------------------------------------------------------------
# 5. 严格区分"验证了什么"与"没验证什么"
# ---------------------------------------------------------------------------
def test_report_states_what_is_not_verified() -> None:
    """报告必须写明"没验证数据变换正确性"。

    否则 `HARNESS_DONE errs=0` 会被误读成功能正确 —— 而本工具只验证
    连通性/liveness。这是最容易造成假通过的表述问题。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        out = tdp / "out"
        r = call_tool("emit_harness", {"rtl_file": str(f), "out_dir": str(out)})
        assert r["ok"], r.get("error")
        d = r["data"]
        assert d["verifies"], d
        assert d["does_not_verify"], d
        blob = " ".join(d["does_not_verify"]).lower()
        assert "golden model" in blob or "correctness" in blob, d["does_not_verify"]
        # 生成物里的注释也必须写清楚，不能只有工具返回体写
        src = Path(d["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        assert "NOT a functional testbench" in src, src[:600]


# ---------------------------------------------------------------------------
# 6. 未建模端口如实报告
# ---------------------------------------------------------------------------
def test_unmodeled_ports_are_reported() -> None:
    """无法归类的端口必须列进 `unmodeled_ports`，不能假装已覆盖。

    这类端口会被 tie 到非活跃值并观察输出 —— DUT 能 elaborate 能跑，但那些
    端口没有被激励。如实报告才能让调用方决定是否要补接口抽象。
    """
    # 关键：用**带独立前缀**的端口。无前缀的 `mystery_in` 会被 `generic_iface`
    # 归进无前缀组的 `members`（与 start/done 同组），那是正确行为——它确实
    # 属于那个控制接口的边带。真正"无法归类"的是带独立前缀、又凑不成任何
    # 结构（没有 valid/ready 对、没有使能+地址+数据）的端口。
    src_dut = """module weird (
  input  logic        clk,
  input  logic [6:0]  dbg_probe_in,
  output logic [3:0]  dbg_probe_out,
  input  logic        start,
  output logic        done
);
  assign dbg_probe_out = dbg_probe_in[3:0];
  assign done = start;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "weird.sv"
        f.write_text(src_dut, encoding="utf-8")
        r = call_tool("emit_harness", {"rtl_file": str(f),
                                       "out_dir": str(tdp / "out")})
        assert r["ok"], r.get("error")
        un = {p["name"] for p in (r["data"]["unmodeled_ports"] or [])}
        assert "dbg_probe_in" in un and "dbg_probe_out" in un, (
            f"无法归类的端口必须如实报告: {un}（dbg_probe_* 凑不成任何结构）")
        # 但 DUT 整体仍要能生成（零悬空），不能因为有不认识的端口就拒绝
        assert Path(r["data"]["artifacts"]["sv_harness"]).is_file()


# ---------------------------------------------------------------------------
# 7. 端到端：生成的 harness 真的能编译并跑出 HARNESS_DONE
# ---------------------------------------------------------------------------
def test_generated_harness_compiles_and_runs() -> None:
    """**决定性判据**：真跑仿真，必须打印 `HARNESS_DONE` 且 errs=0。

    只断言"源码里有某个字符串"是不够的 —— 它可能编译不过。这里抽出生成物
    真编译真跑。无 iverilog 的节点（CI windows）跳过，但前 6 条静态断言
    始终跑。
    """
    if not _has_sim():
        # 用能被 scripts/check_zero_eda.py 的 _SKIP_RE 识别的措辞
        print("  (skipped: iverilog/vvp not found on this node; "
              "static assertions still ran)")
        return

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        out = tdp / "out"
        r = call_tool("emit_harness", {"rtl_file": str(f), "out_dir": str(out)})
        assert r["ok"], r.get("error")
        d = r["data"]
        tb = Path(d["artifacts"]["sv_harness"])
        vvp_out = tdp / "h.vvp"
        cp = subprocess.run(
            ["iverilog", "-g2012", "-o", str(vvp_out), str(f), str(tb)],
            capture_output=True, text=True)
        assert cp.returncode == 0, (
            f"生成的 harness 编译失败:\n{cp.stderr}")
        sim = subprocess.run(["vvp", str(vvp_out)], capture_output=True, text=True)
        assert sim.returncode == 0, f"harness 仿真失败:\n{sim.stdout}\n{sim.stderr}"
        assert "HARNESS_DONE" in sim.stdout, (
            f"harness 没跑到完成（可能挂死）:\n{sim.stdout}")
        assert "errs=0" in sim.stdout, sim.stdout
        # 自定义输出握手必须真的成立：这证明**多接口并发**在跑
        # （顺序驱动时 out_valid 恒为 0 —— 实测过）
        assert "HARNESS_STREAM_VALID out_valid=1" in sim.stdout, (
            f"DUT 的自定义输出 valid 没被拉到 1，说明接口驱动没并发起来:\n"
            f"{sim.stdout}")




# ---------------------------------------------------------------------------
# 8. W120 必须真的会触发（诊断码可达性）
# ---------------------------------------------------------------------------
def test_w120_fires_for_unmodeled_ports() -> None:
    """W120 必须有测试能真的触发它。

    `scripts/check_diag_coverage.py` 的核心判据就是"每个诊断码都要有测试
    提及"。这条码是 `emit_harness` 用来披露"夹具不完全"的，如果它永远不触发，
    就等于**死代码** —— 调用方看到 `errs=0` 却不知道有三个接口没被驱动。

    真实踩过两次（W112 / W117）：写完产生逻辑却没写触发测试，门禁立刻抓出。
    这里同时断言三种情形至少各能触发一次。
    """
    # 情形①：标准协议无驱动实现 + 情形③：未建模端口
    src_dut = """module w120_case (
  input  logic        clk,
  input  logic        spi_sclk,
  input  logic        spi_mosi,
  output logic        spi_miso,
  input  logic        spi_cs_n,
  input  logic [6:0]  dbg_probe_in,
  output logic [3:0]  dbg_probe_out
);
  assign spi_miso = spi_mosi;
  assign dbg_probe_out = dbg_probe_in[3:0];
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "w120.sv"
        f.write_text(src_dut, encoding="utf-8")
        r = call_tool("emit_harness", {"rtl_file": str(f),
                                       "out_dir": str(tdp / "out")})
        assert r["ok"], r.get("error")
        codes = [d.get("code") for d in (r.get("diagnostics") or [])]
        assert "W120" in codes, (
            f"未建模端口必须触发 W120（否则调用方不知道夹具不完整）: {codes}")

    # 情形②：partial_handshake（只有 valid 没有 ready）
    src_partial = """module w120_partial (
  input  logic        clk,
  input  logic        in_valid,
  input  logic [7:0]  in_data
);
  logic [7:0] q;
  always_ff @(posedge clk) if (in_valid) q <= in_data;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "w120p.sv"
        f.write_text(src_partial, encoding="utf-8")
        r = call_tool("emit_harness", {"rtl_file": str(f),
                                       "out_dir": str(tdp / "out")})
        assert r["ok"], r.get("error")
        msgs = " ".join(str(d.get("message") or "")
                        for d in (r.get("diagnostics") or []))
        assert "partial_handshake" in msgs or "cannot handshake" in msgs, (
            f"一侧握手应产生说明性告警: {msgs[:400]}")




# ---------------------------------------------------------------------------
# 9. SV interface 端口必须被实例化并驱动（不是当标量连）
# ---------------------------------------------------------------------------
def test_sv_interface_port_is_instantiated_and_driven() -> None:
    """DUT 的 SV interface 端口（modport 语法）必须被真正驱动。

    审计原文：「core/slang_backend.py 虽然识别了 InterfacePort，但没有从
    slang AST 中把 interface 内部成员信号、modport 方向...展开出来；
    emitters/orchestrator.py 遇到 SV interface 端口会直接拒绝生成。」

    `extract_interfaces` 展开成员（changelog 171）只是第一步 —— harness 这
    一侧也必须实例化 interface 并驱动其成员，否则生成物编译失败。实测踩到
    的三个错误：
      1) 把 `<port>.<member>` 当端口名 -> `logic h_apb.paddr;` 语法错误；
      2) 同一协议标准版与 interface 版各生成一个同名 task ->
         `'drive_apb_apb' has already been declared`；
      3) 驱动 task 里写 `h_psel` -> `Can't find definition of variable`
         （interface 模式下成员在 `h_apb_if.psel`）。
    """
    iface_src = """interface apb_if #(parameter AW = 8, DW = 32) (input logic pclk);
  logic psel, penable, pwrite;
  logic [AW-1:0] paddr;
  logic [DW-1:0] pwdata, prdata;
  logic pready;
  modport slave (input psel, penable, pwrite, paddr, pwdata,
                 output prdata, pready);
endinterface
"""
    dut_src = """module dut_svif (
  input  logic pclk,
  input  logic presetn,
  apb_if.slave apb
);
  assign apb.prdata = apb.pwdata;
  assign apb.pready = apb.psel;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        (tdp / "apb_if.sv").write_text(iface_src, encoding="utf-8")
        (tdp / "dut_svif.sv").write_text(dut_src, encoding="utf-8")

        # interface 定义文件必须被**自动发现**（同目录），不需要用户显式传
        ex = call_tool("extract_interfaces", {"rtl_file": str(tdp / "dut_svif.sv")})
        assert ex["ok"], ex.get("error")
        mod = ex["data"]["modules"][0]
        svifs = [i for i in (mod.get("interfaces") or [])
                 if i.get("sv_interface")]
        assert svifs, f"SV interface 端口必须被识别: {mod.get('interfaces')}"
        assert svifs[0]["port_map"], (
            "interface 成员必须被展开（同目录的 apb_if.sv 应被自动发现）: "
            f"{svifs[0]}")

        r = call_tool("emit_harness", {"rtl_file": str(tdp / "dut_svif.sv"),
                                       "out_dir": str(tdp / "out")})
        assert r["ok"], r.get("error")
        d = r["data"]
        src = Path(d["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        # (1) 必须实例化 interface，而不是声明标量端口
        assert "apb_if h_apb_if();" in src, (
            f"必须实例化 SV interface 而不是当标量连:\n{src[:1500]}")
        assert ".apb(h_apb_if)" in src, src[:1500]
        # (2) 不能出现 `<port>.<member>` 形式的非法标识符声明
        assert "logic h_apb." not in src, (
            f"成员路径被当成端口名了（语法错误）:\n"
            + "\n".join(ln for ln in src.splitlines() if "h_apb." in ln))
        # (3) 驱动必须走 interface 实例的成员
        assert "h_apb_if.psel" in src, (
            f"驱动必须写 h_apb_if.psel（不是 h_psel）:\n{src[:1500]}")
        # (4) 同一协议不能生成两个同名 task
        import re as _re
        tasks = _re.findall(r"task automatic (\w+)\(", src)
        assert len(tasks) == len(set(tasks)), f"task 名重复: {tasks}"
        # (5) 后端必须切到 verilator（Icarus 不支持 modport 端口语法）
        script = Path(d["artifacts"]["sim_script"]).read_text(encoding="utf-8")
        assert "VERILATOR" in script or "verilator" in script, (
            f"含 SV interface 时必须用 verilator 后端（Icarus 解析不了 "
            f"modport 端口声明）: {script[:400]}")
        # 切换原因必须披露
        blob = " ".join(str(x.get("message") or "")
                        for x in (r.get("diagnostics") or []))
        assert "verilator" in blob.lower(), (
            f"后端切换必须在诊断里说明: {blob[:400]}")


def main() -> int:
    # **逐个显式登记**：scripts/check_zero_eda.py 用正则
    # `^[ \t]+(test_\w+)\s*\(` 静态扫描 main() 里的语句式调用，写成
    # 列表+循环会让它扫到 0 个并让 zero-EDA job 变红。
    print("== test_every_port_is_connected ==")
    test_every_port_is_connected()
    print("== test_all_interfaces_get_a_driver ==")
    test_all_interfaces_get_a_driver()
    print("== test_all_clock_domains_toggle ==")
    test_all_clock_domains_toggle()
    print("== test_dut_outputs_are_read_not_driven ==")
    test_dut_outputs_are_read_not_driven()
    print("== test_report_states_what_is_not_verified ==")
    test_report_states_what_is_not_verified()
    print("== test_unmodeled_ports_are_reported ==")
    test_unmodeled_ports_are_reported()
    print("== test_generated_harness_compiles_and_runs ==")
    test_generated_harness_compiles_and_runs()
    print("== test_w120_fires_for_unmodeled_ports ==")
    test_w120_fires_for_unmodeled_ports()
    print("== test_sv_interface_port_is_instantiated_and_driven ==")
    test_sv_interface_port_is_instantiated_and_driven()
    print("ALL test_multi_port_harness.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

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

import re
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
# 7b. 每个被驱动的接口都必须留下 checks 计数（存活证据）
# ---------------------------------------------------------------------------
def test_every_driven_interface_leaves_a_check_count() -> None:
    """`checks` 是"驱动真的执行了"的唯一存活证据，不能有接口漏计。

    ## 实测缺陷

    标准总线 **DUT=Slave** 的驱动路径（APB/AXI-Lite/Wishbone 从机）与
    AXI-Stream 的 **source** 分支都没有 `checks++`，只有 AXI-Stream 的
    sink 分支和 generic 各路径有。于是「APB + AXI-Stream」的 DUT 报告

        HARNESS_DONE module=combo checks=0 errs=0

    —— 报告写零检查，看起来像"什么都没验证"，而实际两条总线都驱动了。

    更糟的是它掩盖了"这条驱动根本没执行"的情况：`checks` 恒为 0 时，
    **分不清"跑过但没计数"与"压根没跑"**。这与 changelog 194 的假通过
    同一口径 —— 驱动过就必须留下可核对的痕迹。

    修复后同一 DUT 报 `checks=2`（APB 1 + AXIS 1）。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        out = tdp / "out"
        r = call_tool("emit_harness", {"rtl_file": str(f), "out_dir": str(out)})
        assert r["ok"], r.get("error")
        d = r["data"]

        # 静态：**每条** drive_* 任务体里都必须有 checks++。
        #
        # 第一版给了"或含 nothing was driven 注释"的豁免 —— 结果注入
        # `if False: checks++` 后，else 分支正好生成了那句注释，**注入后
        # 测试仍然绿**。教训：静态检查里任何"可以用注释满足"的豁免都会被
        # 恰好满足，等于把检查变成摆设。
        #
        # 真正该问的是"这条 drive_* 是否被生成到 harness_run 里"，那是另一
        # 个断言（下面的动态 checks>=1 覆盖了"至少有一条真的跑了"）。
        src = Path(d["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        tasks = re.findall(r"task automatic (drive_\w+)\(\);\n(.*?)\n  endtask",
                           src, re.S)
        assert tasks, "no drive_* task generated"
        # 220 把「动作」与「核对」拆成两个计数器后，存活证据的正名是
        # `drives++`；`checks++` 只留给真正读到确定值的观测路径。
        # 所以这里必须接受**两者之一** —— 但先前的教训（"可以用注释满足的
        # 豁免会恰好被满足"）要求这个豁免也得是**可加1的计数**，不是注释。
        for name, body in tasks:
            assert ("drives++" in body) or ("checks++" in body), (
                f"{name} 驱动了接口却既没 drives++ 也没 checks++，"
                f"报告无从判断这条驱动有没有跑过:\n{body[:400]}")

        # 反过来：**只有观测任务**才可以 `checks++`。若某个纯驱动任务
        # （AXI-Stream source / 总线从机 / cfg）出现 `checks++`，说明
        # 220 的拆分被回退了 —— 那会让 `checks == 0 && unverified > 0`
        # 的收尾判据被绕过（假通过侧门）。
        # 反向：`checks++` 必须处于**条件块**内（读到的值确定才计数）。
        # 无条件自增就是 218 修掉的那个假通过形态，这里做静态兜底。
        #
        # 注意不能只看"同一行有没有 if" —— 生成物是
        #     else begin
        #       ... $display("HARNESS_STREAM_VALID ...")
        #       checks++;          <- 单独一行，但确实在 else（条件）块里
        #     end
        # 这种形态是合法的。所以要看**该行之前最近的块开括号**是不是条件块。
        for name, body in tasks:
            lines_b = body.splitlines()
            for idx, ln in enumerate(lines_b):
                if "checks++" not in ln:
                    continue
                # 向下找不到条件/缩进块时，回溯最近的 `if ...` / `else` 行
                window = lines_b[max(0, idx - 6):idx + 1]
                joined = "\n".join(window)
                assert ("if" in joined) or ("else" in joined), (
                    f"{name} 无条件 checks++ —— 会把未观测到确定值的运行"
                    f"算成通过:\n{joined}")

        # 动态：真跑一遍，checks 必须 >= 被建模接口数
        if not _has_sim():
            print("  (skipped: iverilog/vvp not found on this node; "
                  "static assertions still ran)")
            return
        sim = subprocess.run(["bash", str(d["artifacts"]["sim_script"])],
                             capture_output=True, text=True, timeout=600)
        assert sim.returncode == 0, sim.stdout + sim.stderr
        # `unverified` 是新增字段，正则必须容忍它出现在 checks/errs 之间：
        # 只认 `checks=N errs=M` 会让一个新字段把**旧断言全打红**，然后
        # 有人会去改断言而不是改字段语义。（changelog 233 现场。）
        # 行格式随字段增加而演进（unverified= 于 218、drives= 于 220 加入）。
        # 每次都要**放宽正则容忍新字段**，绝不能改写断言去迁就生成物 ——
        # 否则新增字段这种正常演进会把旧断言全打红，久了就有人删字段。
        m = re.search(
            r"HARNESS_DONE module=\S+ checks=(\d+)"
            r"(?: unverified=(\d+))?(?: drives=(\d+))? errs=(\d+)",
            sim.stdout)
        assert m, sim.stdout
        checks = int(m.group(1))
        errs = int(m.group(4))
        assert errs == 0, sim.stdout
        n_if = len([i for i in (d.get("interfaces") or [])
                    if i.get("kind") in ("standard", "generic", "sv_interface")
                    and not (i.get("kind") == "standard"
                             and i.get("drive") in (None, "unsupported"))])
        assert checks >= 1, (
            f"checks={checks} 说明没有任何驱动留下痕迹（存活证据缺失）:"
            f"\n{sim.stdout[-1500:]}")
        assert n_if >= 2, f"fixture should model >=2 interfaces, got {n_if}"



# ---------------------------------------------------------------------------
# 7b-bis. 全 X 观测不得计成"通过"的 check
# ---------------------------------------------------------------------------
def test_x_observation_is_not_counted_as_a_passing_check() -> None:
    """全 X 的观测不得计入 `checks`，否则"什么都没验证到"会被报成通过。

    ## 为什么要构造一个"只有 X"的 DUT

    如果 fixture 里还有别的接口能产出确定值，`checks` 就从 0 变成正数，
    而"X 观测被计成 check"只会让 `checks` **偏大** —— 任何 `checks >= 1`
    的断言都照样通过。这样的测试抓不住缺陷（实测：注入"X 也算 check"后
    teal 依旧全绿，比没有测试更糟）。

    所以 fixture 必须**只有一个接口、且它的输出必然是 X**：

        logic [7:0] mem [0:3];              // 未初始化的存储体
        always_ff @(posedge clk) q <= mem[0];  // 复位后立刻读成 X

    此时正确的实现给出 `checks=0 unverified=1`，并且因为
    `checks == 0 && unverified > 0` 触发 `HARNESS_UNVERIFIED` + `$fatal(1)`
    → 进程退出码非 0。若把 X 也 `checks++`，则 `checks=1`、`errs=0`，
    退出码变 0 —— 测试立刻变红。
    """
    if not _has_sim():
        print("  (skipped: iverilog/vvp not found)")
        return
    rtl_src = """module xonly (
  input  logic       clk,
  input  logic       rst_n,
  output logic       out_valid,
  output logic [7:0] out_data
);
  logic [7:0] mem [0:3];
  logic [7:0] q;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) q <= mem[0];   // 未初始化 -> X（这正是要观测的）
    else        q <= mem[0];
  end
  assign out_valid = 1'b1;
  assign out_data  = q;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        rtl = Path(td) / "xonly.sv"
        rtl.write_text(rtl_src)
        d = call_tool("emit_harness", {"rtl_file": str(rtl),
                                       "out_dir": str(Path(td) / "out"),
                                       "include_deps": False})["data"]
        sim = subprocess.run(["bash", str(d["artifacts"]["sim_script"])],
                             capture_output=True, text=True, timeout=600)
        out = sim.stdout
        # 1. 必须识别出这是"未验证"而不是"通过"
        assert "HARNESS_STREAM_UNINIT" in out, (
            f"全 X 的 stream 观测没有被标成 UNINIT（可能被当成确定值）:\n{out}")
        assert "HARNESS_UNVERIFIED" in out, (
            f"checks=0 且全是 X 时必须报 HARNESS_UNVERIFIED，不能报 DONE:\n{out}")
        assert "HARNESS_DONE" not in out, (
            f"全 X 的运行被报告成完成/通过，这是假通过:\n{out}")
        # 2. 退出码必须非 0（$fatal），否则 CI 不会红
        assert sim.returncode != 0, (
            f"全 X 运行必须失败退出（$fatal），实际 returncode={sim.returncode}:\n{out}")
        # 3. 字段自洽：checks=0 且 unverified>=1
        m = re.search(r"HARNESS_UNVERIFIED module=\S+ checks=(\d+)"
                      r"(?: unverified=(\d+))?(?: drives=(\d+))?", out)
        assert m, out
        assert int(m.group(1)) == 0, (
            f"全 X 观测不得计入 checks（应保持 0）:\n{out}")
        assert int(m.group(2)) >= 1, out



# ---------------------------------------------------------------------------
# 7b-ter. 「驱动动作」与「核对到确定值」必须是两个计数器
# ---------------------------------------------------------------------------
def test_action_counter_is_separate_from_verified_counter() -> None:
    """配置口/状态位驱动只能算 `drives`，不能算 `checks`。

    `checks` 的语义在 218 收紧为「观测到确定值」。但历史上很多驱动分支为了
    留「存活证据」也在打 `checks++`（总线从机、AXI-Stream source、cfg、
    ctrl_status 无状态输出的情形）。两者混用会让收尾判据
    `checks == 0 && unverified > 0` 被绕过：

      * 一个只有配置口的 DUT 驱动完就 `checks=1`；
      * 于是「整轮什么都没核对到」也不会触发 UNVERIFIED 失败 —— 假通过侧门。

    （cocotb 层同一缺陷见 changelog 220：分母 `len(transactions())` 把
    `configured=` / `completed=` 记录也算成了验证。）

    修法：分成 `checks`（核对到的确定值）与 `drives`（执行过的驱动动作）两个
    计数器，报告里同时给出。判据只认 `checks`。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        # 只有配置口与 ctrl_status、没有任何数据观测路径的 DUT：
        # 修前它报 checks>=1，从而「看起来验证过了」。
        # 关键：`done` 必须**不可观测**，否则它就是一个真实的核对点
        # （实测第一版写 `assign done = cfg_en;` 得到 checks=1，那是**正确
        # 行为** —— done 被驱动到 1 确实核对到了一个确定值）。
        # 这里要考察的是「只有动作、没有任何确定观测」的 DUT，所以让 done
        # 永远来自未初始化存储体（X），这样唯一的观测点是 UNVERIFIED。
        rtl = """module cfg_only (
  input  logic       clk,
  input  logic       rst_n,
  input  logic [3:0] cfg_mode,
  input  logic       cfg_en,
  input  logic       start,
  output logic       done
);
  logic [3:0] mem [0:1];
  assign done = mem[0];   // 永远 X：没有任何确定值可核对
endmodule
"""
        f = tdp / "cfg_only.sv"
        f.write_text(rtl)
        out = tdp / "out"
        r = call_tool("emit_harness", {"rtl_file": str(f), "out_dir": str(out)})
        assert r["ok"], r.get("error")
        d = r["data"]
        src = Path(d["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        # 静态：cfg 分支不得出现无条件 checks++
        assert "int drives = 0;" in src, (
            "生成物没有 drives 计数器，动作与核对仍混在一个数里")
        # 动态：跑一遍，checks 必须是 0（只有动作，没有观测）
        if not _has_sim():
            print("  (skipped: iverilog/vvp not found; static assertions ran)")
            return
        sim = subprocess.run(["bash", str(d["artifacts"]["sim_script"])],
                             capture_output=True, text=True, timeout=600)
        out_s = sim.stdout
        # 唯一的观测点是 X -> 整轮没有确定值 -> 必须失败（与 SV/cocotb 一致）
        assert sim.returncode != 0, (
            f"只有 X 观测的运行被判成通过（假通过）:\n{out_s[-1500:]}")
        m = re.search(r"HARNESS_UNVERIFIED module=\S+ checks=(\d+)"
                      r"(?: unverified=(\d+))?(?: drives=(\d+))?", out_s)
        assert m, out_s
        checks = int(m.group(1))
        drives = int(m.group(3) or 0)
        # **关键断言：驱动动作没有污染 checks。** 若 cfg/ctrl 的驱动也打
        # checks++，这里会是 1，收尾判据就不再触发，运行变绿（假通过）。
        assert checks == 0, (
            f"配置/状态驱动被算进了 checks={checks} —— 收尾的"
            f"「checks==0 且全 X」判据会被绕过，假通过侧门:\n{out_s[-1500:]}")
        assert drives >= 1, (
            f"驱动动作没有留下存活证据（drives={drives}），分不清"
            f"「跑过但没计数」与「压根没跑」:\n{out_s[-1500:]}")


# ---------------------------------------------------------------------------
# 7c. checks=0 的两义必须可区分（漏计 vs 确实没驱动）
# ---------------------------------------------------------------------------
def test_undrivable_dut_reports_zero_drivers_explicitly() -> None:
    """一个接口都没驱动时，报告必须显式说明，`checks=0` 才不会被误读。

    ## 208 的修复引入了新的阅读负担

    changelog 208 修好了 `checks` 漏计之后，`checks=0` 变成**两义**：

    1. 又漏计了（回归）；
    2. 这个 DUT **本来就没有可驱动接口**。

    实测场景：封面上只暴露单向 `valid`（或只有 `ready`）的 DUT —— 分类器给出
    `partial_handshake`，`_drive_block` 对它返回空（握不了手不能装作能驱动）。
    这种 DUT 在真实分段里并不罕见（切面边界只留了单向握手）。

    修前两个问题叠加：
    * `verifies` 无条件写着 "each bus/generic interface receives structural
      stimulus"，与 `checks=0` **自相矛盾** —— 报告自相矛盾比少写一句更糟，
      调用方会挑其中一句相信；
    * 没有任何字段能区分上面两种 `checks=0`。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        # 只有单向 valid/ready：无法握手
        f = tdp / "half.sv"
        f.write_text(
            "module half (input logic clk, input logic rst_n,\n"
            "             input logic vld, output logic [7:0] dout);\n"
            "  assign dout = 8'd0;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("emit_harness",
                      {"rtl_file": str(f), "out_dir": str(tdp / "out"),
                       "include_deps": False})
        assert r["ok"], r.get("error")
        d = r["data"]

        # 1) 显式字段：本次驱动了 0 个接口
        assert d.get("driven_iface_count") == 0, (
            f"driven_iface_count must expose 'nothing driven': "
            f"{d.get('driven_iface_count')}")

        # 2) verifies 不得再声称"每个接口都收到激励"
        joined = " ".join(d.get("verifies") or [])
        assert "receives structural stimulus" not in joined, (
            f"verifies contradicts checks=0 (nothing was driven): {d.get('verifies')}")
        assert "NOTHING was driven" in joined, (
            f"verifies must state explicitly that nothing was driven: "
            f"{d.get('verifies')}")

        # 3) 必须有一条告警解释这件事（否则 checks=0 看起来像工具 bug）
        msgs = " ".join(x.get("message", "") for x in (r.get("diagnostics") or []))
        assert "NO interface driver" in msgs, (
            f"a zero-driver harness must say so explicitly: {msgs[:300]}")

        # 3b) **所有** verifies 陈述都必须与"零驱动"一致。
        # 上一条只查了"激励"那句；实测同一份报告里还有另一句
        # "every successful transfer is recorded as a HARNESS_TXN JSON line"
        # —— 零驱动时不可能有任何成功握手，所以这句也是空话（实跑 0 条 TXN）。
        # 教训：修"报告自相矛盾"时要**逐条**核对整个 verifies 列表，
        # 只改被抓到的那一句，剩下的照样在说谎。
        txn_claims = [v for v in (d.get("verifies") or []) if "TXN" in v]
        assert txn_claims, "verifies should mention transaction recording at all"
        assert not any("every successful transfer is recorded" in v
                       for v in txn_claims), (
            f"with zero drivers there can be no successful transfer, so claiming "
            f"records is a lie: {txn_claims}")
        assert any("NO transaction is recorded" in v for v in txn_claims), (
            f"must state that no transaction is recorded: {txn_claims}")

        # 4) 相反：有可驱动接口的 DUT 不得出现上面任何一条
        f2 = tdp / "full.sv"
        f2.write_text(
            "module full (input logic clk, input logic rst_n,\n"
            "             input logic vld, output logic rdy,\n"
            "             input logic [7:0] din, output logic [7:0] dout);\n"
            "  assign rdy = 1'b1; assign dout = din;\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("emit_harness",
                       {"rtl_file": str(f2), "out_dir": str(tdp / "out2"),
                        "include_deps": False})
        assert r2["ok"], r2.get("error")
        d2 = r2["data"]
        assert (d2.get("driven_iface_count") or 0) >= 1, d2.get("driven_iface_count")
        assert "NOTHING was driven" not in " ".join(d2.get("verifies") or [])
        assert "NO interface driver" not in " ".join(
            x.get("message", "") for x in (r2.get("diagnostics") or []))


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

    # 情形②：真正无法驱动的半握手 —— 孤立 valid（**没有 payload**）
    #
    # 注意：`valid + 同向 data` 现在归为**单向流**（可驱动，按固定吞吐推送），
    # 不再算 partial —— 那是最常见的中间段形态，判成 partial 会让整个 harness
    # 零驱动。所以这里换成"孤立 valid"才是真正的 partial 场景。
    src_partial = """module w120_partial (
  input  logic        clk,
  input  logic        go_valid
);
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
            f"孤立 valid 应产生说明性告警: {msgs[:400]}")


def test_unidirectional_stream_is_driven_not_abandoned() -> None:
    """单向流（valid + 同向 data，无 ready）必须**被驱动**，不能整体放弃。

    ## 实测缺陷

    最常见的中间段形态：

        input  req_vld,  input  [7:0] req_data     // DUT 收流，无反压
        output resp_vld, output [7:0] resp_data    // DUT 发流，无反压

    旧实现把两组都判成 `partial_handshake` => `emit_harness` **一个接口都不
    驱动**（`driven_iface_count=0`），于是这个完全可测的分段拿到的是一份
    "零驱动"的 harness。

    修法见 `generic_iface.classify_generic`：valid 存在 + ready 缺失 +
    valid 与同组 payload 方向一致 => 归为可驱动的 `handshake`（`ready` 留空，
    **不编造信号名**），并保留一条"按固定吞吐处理"的告警。
    """
    src = """module mid (
  input  logic       pclk,
  input  logic       presetn,
  input  logic       req_vld,
  input  logic [7:0] req_data,
  output logic       resp_vld,
  output logic [7:0] resp_data
);
  assign resp_vld  = req_vld;
  assign resp_data = req_data + 8'd1;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "mid.sv"
        f.write_text(src, encoding="utf-8")
        r = call_tool("emit_harness", {"rtl_file": str(f),
                                       "out_dir": str(tdp / "out"),
                                       "include_deps": False})
        assert r["ok"], r.get("error")
        d = r["data"]

        # 核心：必须真的驱动了接口
        assert (d.get("driven_iface_count") or 0) >= 1, (
            f"单向流被整体放弃了（driven=0），真实中间段将无法测试: "
            f"{[(i['iface_id'], i['kind']) for i in d.get('interfaces') or []]}")

        # 两条流都应被识别为可驱动，且**没有编造的 ready**
        hs = [i for i in (d.get("interfaces") or [])
              if i.get("kind") == "generic" and i.get("protocol") == "handshake"]
        assert len(hs) >= 2, [(i["iface_id"], i["kind"]) for i in d.get("interfaces") or []]
        for i in hs:
            assert not (i.get("role_map") or {}).get("ready"), (
                f"不得编造 ready 信号名: {i['iface_id']} {i.get('role_map')}")

        # verifies 也不能再说"什么都没驱动"
        assert "NOTHING was driven" not in " ".join(d.get("verifies") or [])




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
            "成员路径被当成端口名了（语法错误）:\n"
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




# ---------------------------------------------------------------------------
# 10. 事务监测：harness 必须把每次传输记录成机器可读行
# ---------------------------------------------------------------------------
def test_transaction_monitor_emits_machine_readable_lines() -> None:
    """harness 必须把每次成功传输记录成 `HARNESS_TXN {json}` 行。

    审计三.2 原文：「目前偏向『协议烟雾测试』...并不验证数据变换的正确性」。
    本工具**不**自己判断数据对错（参考模型只能来自设计意图），但必须把
    可比较的事务**记录下来**，让调用方的 golden model 能比对。否则分段测试
    永远停在"不死锁、握手合规"这个层次。

    **两个只有真编译才暴露的缺陷**（本测试守住）：
    1. 监视器代码被追加到 `endmodule` **之后** —— 模块已关闭，生成物语法错误，
       而 iverilog 的报错位置指向模块内某一行（误导性极强）；
    2. 监视器里用 DUT 端口名 `s0_axis_tvalid` 而非 harness 实际路径
       `h_s0_axis_tvalid` —— 标识符不存在，同样是 syntax error。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        r = call_tool("emit_harness", {"rtl_file": str(f),
                                       "out_dir": str(tdp / "out")})
        assert r["ok"], r.get("error")
        src = Path(r["data"]["artifacts"]["sv_harness"]).read_text(encoding="utf-8")

        # 监视器代码必须在 `endmodule` **之前**（缺陷 1）
        _em = src.rfind("endmodule")
        _mon = src.rfind("transaction monitor")
        assert _mon > 0, f"没有事务监视器:\n{src[-1500:]}"
        assert _mon < _em, (
            f"监视器代码跑到 endmodule 之后了（模块已关闭 -> syntax error）:\n"
            f"monitor@{_mon} endmodule@{_em}")

        # 必须用 harness 实际信号路径，不能是裸 DUT 端口名（缺陷 2）
        assert "h_s0_axis_tvalid" in src, "监视条件必须用 h_* 前缀的实际信号"
        assert "if ((s0_axis_tvalid ===" not in src, (
            "监视条件用了裸端口名（该标识符在 harness 里不存在）")

        # 输出格式必须是机器可读的单行 JSON
        assert 'HARNESS_TXN {' in src, src[-1200:]
        assert '"iface"' in src or '\\"iface\\"' in src, (
            "事务行必须带 iface 字段以便区分接口")


# ---------------------------------------------------------------------------
# 11. Python 侧解析：能从仿真日志还原事务，且容忍噪声
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 7e. cfg_values：配置口必须能下发**业务值**，而不只是保活常量
# ---------------------------------------------------------------------------
def test_cfg_values_drive_real_configuration() -> None:
    """`cfg_values` 必须真的把配置值送到 DUT，而不是退回保活常量。

    ## 为什么需要

    cfg 口此前的驱动一律是 `h_<port> <= 1'b1;` —— 那是**结构保活**：只为
    防止端口悬空读成 `x` 污染下游。它不解决功能问题：一个 `cfg_mode` 有 4
    种取值的多模式设计，永远只能跑到 mode=1。

    真实分段测试的主线是「先配寄存器 → 再灌数据流 → 再读状态」。没有配置
    值入参，这条主线根本走不通（审计 P0 的第二条）。

    ## 判据

    用一个**输出直接反映配置值**的 DUT（`out_data = cfg_mode << 1`），
    这样"配置到底有没有生效"看输出就知道，不依赖任何猜测：

      * 默认          -> cfg_mode = 1 -> data = 2
      * cfg_values=3  -> cfg_mode = 3 -> data = 6
    """
    rtl = """module mode_dut (
  input  logic       clk,
  input  logic       rst_n,
  input  logic [3:0] cfg_mode,
  input  logic       cfg_en,
  output logic [7:0] out_data,
  output logic       out_valid
);
  assign out_valid = cfg_en;
  assign out_data  = {4'b0, cfg_mode} << 1;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "mode_dut.sv"
        f.write_text(rtl)

        def _run(out_sub: str, extra: dict):
            out = tdp / out_sub
            r = call_tool("emit_harness",
                          {"rtl_file": str(f), "out_dir": str(out),
                           "include_deps": False, **extra})
            assert r["ok"], r.get("error")
            sv = Path(r["data"]["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
            if not _has_sim():
                return sv, None
            sim = subprocess.run(["bash", str(r["data"]["artifacts"]["sim_script"])],
                                 capture_output=True, text=True, timeout=600)
            assert sim.returncode == 0, sim.stdout + sim.stderr
            return sv, sim.stdout

        # 1. 默认：保活常量 1
        sv_def, out_def = _run("d", {})
        assert "h_cfg_mode <= 1'b1;" in sv_def, (
            f"默认情况下 cfg 口应保持保活常量 1'b1:\n{sv_def[:2000]}")
        if out_def is not None:
            m = re.search(r"HARNESS_STREAM_VALID out_valid=1 data=(\S+)", out_def)
            assert m, out_def
            assert int(m.group(1), 16) == 2, (
                f"默认 cfg_mode=1 时 out_data 应是 2（1<<1），实际 {m.group(1)}")

        # 2. 指定 cfg_mode=3 -> 必须真的下发
        sv_v3, out_v3 = _run("v3", {"cfg_values": {"cfg_mode": 3, "cfg_en": 1}})
        assert "h_cfg_mode <= 3;" in sv_v3, (
            f"cfg_values 没有写进生成物:\n{sv_v3[:2000]}")
        if out_v3 is not None:
            m = re.search(r"HARNESS_STREAM_VALID out_valid=1 data=(\S+)", out_v3)
            assert m, out_v3
            assert int(m.group(1), 16) == 6, (
                f"cfg_mode=3 时 out_data 应是 6（3<<1），实际 {m.group(1)} —— "
                f"配置值没有真正送达 DUT")


def test_cfg_values_rejects_values_that_would_silently_mislead() -> None:
    """非法 `cfg_values` 必须**整体失败**，不能"警告 + 照常生成"。

    五类错，每一类都会产出"能编译、能跑、errs=0"的 harness，而寄存器里
    是调用方没期望的值 —— 这是最难排查的假通过（配置错了但仿真绿了）：

      1. 端口名拼错  -> 值被忽略，该口退回 `1'b1`（以为配了 3，实际 1）
      2. 值超位宽    -> SystemVerilog **静默截断**（以为配了 20，实际 4）
      3. 负数        -> 伪装的巨大无符号值
      4. 非整数      -> 生成物里是垃圾字面量
      5. 目标是 output -> 多驱动或编译失败
    """
    rtl = """module mode_dut (
  input  logic       clk,
  input  logic       rst_n,
  input  logic [3:0] cfg_mode,
  input  logic       cfg_en,
  output logic [7:0] out_data,
  output logic       out_valid
);
  assign out_valid = cfg_en;
  assign out_data  = {4'b0, cfg_mode} << 1;
endmodule
"""
    bad_cases = [
        ("typo", {"cfg_mod": 3}, "does not exist"),
        ("overflow", {"cfg_mode": 20}, "does not fit"),
        ("negative", {"cfg_mode": -1}, "negative"),
        ("notint", {"cfg_mode": "abc"}, "not an integer"),
        ("outport", {"out_data": 5}, "not an input"),
    ]
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "mode_dut.sv"
        f.write_text(rtl)
        for name, cv, needle in bad_cases:
            r = call_tool("emit_harness",
                          {"rtl_file": str(f), "out_dir": str(tdp / name),
                           "include_deps": False, "cfg_values": cv})
            assert r["ok"] is False, (
                f"非法 cfg_values {cv} 被接受了 —— 会生成一份配置错误的 "
                f"harness 且 errs=0: {r.get('data')}")
            codes = [d.get("code") for d in (r.get("diagnostics") or [])]
            assert "E109" in codes, (
                f"{name}: 拒绝时没有报 E109（调用方无法程序化识别）: {codes}")
            err = str(r.get("error") or "")
            assert needle in err, (
                f"{name}: 错误信息应说明具体原因（含 {needle!r}），实际: {err}")


# ---------------------------------------------------------------------------
# 7f. cfg 端口表 HTML：让"有哪些配置口、各多宽、这次取了什么值"可核对
# ---------------------------------------------------------------------------
def test_cfg_seq_drives_configuration_sequence() -> None:
    """`cfg_seq` 让配置口在运行中途被**改写**，跑完多个模式。

    ## 为什么需要独立的 cfg_seq

    `cfg_values` 是**静态单值**：每个 cfg 口只被赋值一次并保持到底。
    而真实分段测试常需要"先配 A 生效、再改写 B"—— 多模式设计要**依次
    跑完所有分支**。实测确认 `phases` 不能承载它：

      * `phases` 按**接口粒度**编排（每个接口一个 drive_* task）；
      * 且**拒绝同一接口出现两次**（第二次会覆盖第一次的寄存器）。

    而同一个 cfg 口需要被写多次才能切换模式。所以配置时序必须是一个
    独立机制。

    fixture 四种模式给不同数据，`cfg_seq` 依次配 0/1/2：

        case (cfg_mode) 2'd0: AA; 2'd1: BB; default: CC;
    """
    rtl = """module seq_dut (
  input  logic       clk,
  input  logic       rst_n,
  input  logic [1:0] cfg_mode,
  output logic [7:0] out_data
);
  always_comb begin
    case (cfg_mode)
      2'd0: out_data = 8'hAA;
      2'd1: out_data = 8'hBB;
      default: out_data = 8'hCC;
    endcase
  end
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "seq_dut.sv"
        f.write_text(rtl)

        # 1. 有 cfg_seq：生成物里有逐步赋值
        r = call_tool("emit_harness",
                      {"rtl_file": str(f), "out_dir": str(tdp / "seq"),
                       "include_deps": False,
                       "cfg_seq": [
                           {"name": "mode0", "set": {"cfg_mode": 0},
                            "hold_cycles": 4},
                           {"name": "mode1", "set": {"cfg_mode": 1},
                            "hold_cycles": 4},
                           {"name": "mode2", "set": {"cfg_mode": 2},
                            "hold_cycles": 4}]})
        assert r["ok"], r.get("error")
        sv = Path(r["data"]["artifacts"]["sv_harness"]).read_text(
            encoding="utf-8")
        # **只在 harness_run task 里找**：fork 里各 drive_* task 内也有一处
        # 同名赋值（那是每个 task 自己的初始化），用 task 边界限定才能
        # 精确断言 cfg_seq 的逐步驱动。
        m = re.search(r"task automatic harness_run\(\);(.*?)\n  endtask",
                      sv, re.S)
        assert m, "harness_run task 未找到"
        vals = re.findall(r"h_cfg_mode <= (\d+);", m.group(1))
        assert vals == ["0", "1", "2"], (
            f"cfg_seq 的三步没有按序展开: {vals}")
        # 每步之间必须有 hold_cycles
        assert sv.count("repeat (4) @(posedge") >= 3, (
            "步骤之间没有 hold_cycles:\n"
            + "\n".join(ln for ln in sv.splitlines() if "repeat" in ln))

        # 2. 静态 cfg_values：只有一个值（反向断言，防两机制互相覆盖）
        r2 = call_tool("emit_harness",
                       {"rtl_file": str(f), "out_dir": str(tdp / "static"),
                        "include_deps": False,
                        "cfg_values": {"cfg_mode": 1}})
        assert r2["ok"], r2.get("error")
        sv2 = Path(r2["data"]["artifacts"]["sv_harness"]).read_text(
            encoding="utf-8")
        vals2 = re.findall(r"h_cfg_mode <= (\d+);", sv2)
        assert vals2 == ["1"], f"静态 cfg_values 应只赋值一次: {vals2}"

        # 3. 真跑一遍 cfg_seq 版本
        if _has_sim():
            sim = subprocess.run(
                ["bash", str(r["data"]["artifacts"]["sim_script"])],
                capture_output=True, text=True, timeout=600)
            assert sim.returncode == 0, sim.stdout + sim.stderr


def test_cfg_seq_rejects_bad_steps() -> None:
    """`cfg_seq` 的非法步骤必须整体失败，不能静默跳过。

    那一步等于没配 -> harness 照常 `errs=0`，而调用方以为该模式被测过
    （假通过）。
    """
    rtl = """module seq_dut (
  input  logic       clk,
  input  logic       rst_n,
  input  logic [1:0] cfg_mode,
  output logic [7:0] out_data
);
  assign out_data = 8'h00;
endmodule
"""
    bad = [
        ("unknown port", [{"set": {"cfg_nosuch": 1}}], "does not exist"),
        ("empty set", [{"set": {}}], "empty"),
        ("set not object", [{"set": "cfg_mode"}], "must be an object"),
        ("negative", [{"set": {"cfg_mode": -1}}], "negative"),
        ("overflow", [{"set": {"cfg_mode": 9}}], "does not fit"),
    ]
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "seq_dut.sv"
        f.write_text(rtl)
        for name, seq, needle in bad:
            r = call_tool("emit_harness",
                          {"rtl_file": str(f), "out_dir": str(tdp / name),
                           "include_deps": False, "cfg_seq": seq})
            assert r["ok"] is False, (
                f"非法 cfg_seq 步骤 {name} 被接受了: {r.get('data')}")
            err = str(r.get("error") or "")
            assert needle in err, (
                f"{name}: 错误信息应含 {needle!r}，实际 {err}")


def test_domain_map_html_covers_every_port() -> None:
    """必须产出「端口 → 时钟域」映射表 HTML，且覆盖**每个**端口。

    审计 P1：LLM 分解接口必须知道每个端口归属哪个时钟域、被谁门控 ——
    只看扁平端口列表会漏使能条件或搞错时钟域。

    数据（`clock_domains`）早已算出，但只在 JSON 里。这张表让"哪个端口在
    哪个域、可信度多高、被谁门控"一眼扫完。

    判据：
      1. `artifacts.domain_map` 是已写出的 HTML；
      2. **每个**端口都有一行（漏一个 = LLM 会把它当成无域端口）；
      3. 多时钟 DUT 必须显示**多个**域（否则等于退回单时钟假设）；
      4. low/none 可信度必须标出来（诚实：不把推断伪装成确证）。
    """
    rtl = """module multi (input logic pclk, input logic presetn,
  input logic aclk, input logic aresetn,
  input logic s0_tvalid, input logic [15:0] s0_tdata, output logic s0_tready,
  input logic [3:0] cfg_mode, output logic done);
  logic [15:0] r0;
  always_ff @(posedge pclk) if (!presetn) r0 <= '0; else if (s0_tvalid) r0 <= s0_tdata;
  logic [15:0] r1;
  always_ff @(posedge aclk) if (!aresetn) r1 <= '0; else r1 <= r0;
  assign s0_tready = 1'b1;
  assign done = r1[0];
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "multi.sv"
        f.write_text(rtl)
        r = call_tool("emit_harness",
                      {"rtl_file": str(f), "out_dir": str(tdp / "out"),
                       "include_deps": False})
        assert r["ok"], r.get("error")
        dom = r["data"]["artifacts"].get("domain_map")
        assert dom, (f"没有产出端口-时钟域映射表: "
                     f"{sorted(r['data']['artifacts'])}")
        html = Path(dom).read_text(encoding="utf-8")
        assert Path(dom).suffix == ".html", dom

        # 1. 每个端口都要出现
        for port in ("pclk", "presetn", "aclk", "aresetn",
                     "s0_tvalid", "s0_tdata", "s0_tready",
                     "cfg_mode", "done"):
            assert port in html, f"域映射表缺少端口 {port}"

        # 2. 多时钟 DUT 必须显示多个域
        for domain in ("pclk", "aclk"):
            assert domain in html, f"域映射表缺少时钟域 {domain}"

        # 3. unknown 必须诚实标出（cfg_mode 不在任何 always 块里）
        assert "unknown" in html, "无法判定域的端口没有标成 unknown"

        # 4. evidence/gating 至少一处可读（门控信息对 LLM 判断使能条件关键）
        assert "s0_tvalid" in html


def test_cfg_table_html_lists_ports_widths_and_values() -> None:
    """必须产出一张可读的 cfg 端口表，且内容与 `cfg_values` 一致。

    ## 为什么需要这张表

    `cfg_values` 是**按端口名**传的 dict。真实 DUT 有十几个 cfg 口时，调用方
    （尤其 LLM）只能翻 `extract_interfaces` 的 JSON 去猜 "有哪些口、各多宽"。
    猜错的代价很高：端口名拼错会静默退回 `1'b1`（changelog 225 才加了 `E109`
    拦这个），位宽猜错会被 SystemVerilog **静默截断**。

    一张表把三件事一起说清。表格而不是 JSON，是因为"人核对配置"是视觉任务 ——
    一眼能发现"cfg_mode 我写的是 3，表里怎么是 1"。

    判据（缺一条都会让表失去意义）：
      1. `artifacts.cfg_table` 存在且是**已写出**的 HTML 文件；
      2. 每个 cfg 端口都有一行，含**位宽**与**本次取值**；
      3. 取值的来源（cfg_values vs 默认保活）必须标出来 ——
         否则"表里写着 1"分不清是我配的 1 还是保活的 1；
      4. 未指定值时必须有警告面板说明"这不代表 DUT 在期望模式下"。
    """
    rtl = """module mm (
  input  logic       clk,
  input  logic       rst_n,
  input  logic [1:0] cfg_mode,
  input  logic       cfg_en,
  output logic [7:0] out_data,
  output logic       out_valid
);
  assign out_valid = cfg_en;
  assign out_data  = {6'b0, cfg_mode};
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "mm.sv"
        f.write_text(rtl)

        # --- 1. 指定了值：三要素齐全 ---
        r = call_tool("emit_harness",
                      {"rtl_file": str(f), "out_dir": str(tdp / "set"),
                       "include_deps": False,
                       "cfg_values": {"cfg_mode": 3, "cfg_en": 1}})
        assert r["ok"], r.get("error")
        cfg_table = r["data"]["artifacts"].get("cfg_table")
        assert cfg_table, (
            f"没有产出 cfg 端口表 artifacts.cfg_table: "
            f"{sorted(r['data']['artifacts'])}")
        html = Path(cfg_table).read_text(encoding="utf-8")
        assert Path(cfg_table).suffix == ".html", cfg_table
        # 每个端口都有行
        for port in ("cfg_mode", "cfg_en"):
            assert port in html, f"表里缺少端口 {port}"
        # 位宽必须出现（2 bit / 1 bit）
        assert "2 bit" in html, "表里没有位宽信息，位宽猜错会被静默截断"
        assert "1 bit" in html
        # 取值与来源
        assert "cfg_values" in html, "表里没有标出取值来源"
        assert ">3<" in html or "3 (0x3)" in html, "cfg_mode=3 没有出现在表里"
        # 指定齐全时不该有"你在用保活值"的警告
        assert "没有</b>指定任何" not in html, (
            "三个口都配了却仍报'没指定任何 cfg_values'")

        # --- 2. 一个都不指定：必须有警告 ---
        r2 = call_tool("emit_harness",
                       {"rtl_file": str(f), "out_dir": str(tdp / "none"),
                        "include_deps": False})
        assert r2["ok"], r2.get("error")
        html2 = Path(r2["data"]["artifacts"]["cfg_table"]).read_text(
            encoding="utf-8")
        assert "保活" in html2, (
            "未指定任何配置值时，表里没有说清那是保活值而不是业务配置")
        assert "不代表" in html2 or "证明" in html2, (
            "未指定时应明确说明'这只证明端口不悬空，不代表配置正确'")

        # --- 3. 只指定一部分：要指出哪些还在用保活值 ---
        r3 = call_tool("emit_harness",
                       {"rtl_file": str(f), "out_dir": str(tdp / "part"),
                        "include_deps": False,
                        "cfg_values": {"cfg_mode": 2}})
        assert r3["ok"], r3.get("error")
        html3 = Path(r3["data"]["artifacts"]["cfg_table"]).read_text(
            encoding="utf-8")
        assert "cfg_en" in html3 and "未指定" in html3, (
            "部分指定时，表里没有指出 cfg_en 仍在用保活值")

        # --- 4. 没有 cfg 口的模块：表格要说明"没有"，不能静默空表 ---
        plain = tdp / "plain.sv"
        plain.write_text(
            "module plain(input logic clk, input logic rst_n,"
            " output logic [7:0] out_data, output logic out_valid);\n"
            "  assign out_valid = 1'b1; assign out_data = 8'h5A;\n"
            "endmodule\n")
        r4 = call_tool("emit_harness",
                       {"rtl_file": str(plain), "out_dir": str(tdp / "plain"),
                        "include_deps": False})
        assert r4["ok"], r4.get("error")
        html4 = Path(r4["data"]["artifacts"]["cfg_table"]).read_text(
            encoding="utf-8")
        assert "没有识别到" in html4, (
            "没有 cfg 口时表格应显式说明，而不是留一张空表让人以为漏了")


def test_transaction_parser_tolerates_noise() -> None:
    """解析器必须能从混杂日志里抽出事务，且**不因一行读不懂就整体失败**。

    仿真日志里混有 DUT 自己的 `$display` 输出是常态。若解析器遇到非事务行
    就抛异常，真实项目里几乎无法使用。
    """
    from fpga_toolbox.emitters.multi_port import parse_harness_transactions

    log = """
[DUT] some internal debug print
HARNESS_TXN {"iface": "s0", "kind": "axi4_stream", "data": 4096, "edge": 1}
HARNESS_STREAM_VALID out_valid=1 data=2000
HARNESS_TXN {"iface": "s1", "kind": "axi4_stream", "data": 4112, "edge": 2}
HARNESS_TXN this is not json at all
HARNESS_DONE module=x checks=2 errs=0
"""
    tx = parse_harness_transactions(log)
    assert len(tx) == 2, f"应解析出 2 条有效事务，实际 {len(tx)}: {tx}"
    assert tx[0]["iface"] == "s0" and tx[0]["data"] == 4096, tx[0]
    assert tx[1]["data"] == 4112, tx[1]
    # 空输入不该崩
    assert parse_harness_transactions("") == []
    assert parse_harness_transactions("no transactions here") == []


# ---------------------------------------------------------------------------
# 12. 跨接口 Scoreboard 比对
# ---------------------------------------------------------------------------
def test_compare_transactions_detects_payload_and_count_mismatch() -> None:
    """比对必须同时抓出**载荷不符**与**数量不符**，并给出定位信息。

    两种失败的含义不同，不能混为一谈：
      * 载荷不符 -> 数据变换错了（DUT 逻辑 bug）
      * 数量不符 -> 丢传输 / 多传输（握手 bug），一条都不差才可能是对的

    只回一句 "mismatch" 对排查毫无帮助，所以必须给出首个不匹配的位置与原因。
    """
    from fpga_toolbox.emitters.multi_port import compare_transactions

    actual = [{"iface": "s0", "data": 4096},
              {"iface": "s1", "data": 4112},
              {"iface": "out", "data": 8208}]

    # 完全一致
    r = compare_transactions(actual, list(actual))
    assert r["ok"] is True, r
    assert r["matched"] == 3, r

    # 载荷不符：第 1 条数据错
    expected_bad = [dict(actual[0]), dict(actual[1]), dict(actual[2])]
    expected_bad[1]["data"] = 9999
    r2 = compare_transactions(actual, expected_bad)
    assert r2["ok"] is False, r2
    assert r2["first_mismatch"]["index"] == 1, r2["first_mismatch"]
    assert r2["first_mismatch"]["expected"]["data"] == 9999, r2["first_mismatch"]
    assert r2["first_mismatch"]["actual"]["data"] == 4112, r2["first_mismatch"]
    assert "payload differs" in r2["first_mismatch"]["reason"], r2["first_mismatch"]
    # 前缀匹配数要如实给出（前 1 条是对的）
    assert r2["matched"] == 1, r2

    # 数量不符：少一条（丢传输）
    r3 = compare_transactions(actual, actual[:2])
    assert r3["ok"] is False, r3
    assert r3["total_expected"] == 2 and r3["total_actual"] == 3, r3
    assert "count differs" in r3["first_mismatch"]["reason"], r3["first_mismatch"]

    # 自定义比较键
    r4 = compare_transactions(
        [{"iface": "s0", "data": 1, "edge": 9}],
        [{"iface": "s0", "data": 1, "edge": 99}],
        keys=("iface", "data"))
    assert r4["ok"] is True, f"只比 keys 里的字段时应当相等: {r4}"



def test_unknown_payload_is_never_a_match_and_never_a_transaction() -> None:
    """`x` 载荷既不能算"匹配"，也不能算"事务"。

    ## 两个独立的假通过

    1. **`x == x` 判相等。** `compare_transactions` 若只做值比较，两边都是
       `xxxxxxxx` 时返回 `ok=True, matched=1` —— 一个什么都没核对到的比对
       被判通过。未定义不是值，`x` 与 `x` 相等不说明任何事。
    2. **无数据记录混进事务流。** 生成物会对**没有 data 角色**的接口也打
       `HARNESS_TXN`（证明握手发生了），但旧 `parse_harness_transactions`
       把它们和真数据事务一起返回。调用方拿 12 条（含 6 条无 data）去比参考
       模型的 6 条，报"传输数量不符" —— 根因是记录集合混了两类语义。

    这与 218/220 是同一族：**未定义 / 无数据 ≠ 验证通过**。
    """
    from fpga_toolbox.emitters.multi_port import (
        compare_transactions,
        parse_harness_transactions,
    )

    # 1a. 两边都是 X -> 不能判相等
    r = compare_transactions([{"iface": "o", "data": "xxxxxxxx"}],
                             [{"iface": "o", "data": "xxxxxxxx"}])
    assert r["ok"] is False, (
        f"`x` 与 `x` 被判相等 —— 未定义不是值，这是假通过: {r}")
    assert "no defined value" in r["first_mismatch"]["reason"], r["first_mismatch"]

    # 1b. X 与 0 -> 同样不能相等（这条旧实现已正确，防回退）
    r2 = compare_transactions([{"iface": "o", "data": "xxxxxxxx"}],
                              [{"iface": "o", "data": 0}])
    assert r2["ok"] is False, r2

    # 1c. 正常值仍然要能通过（防止修成"一律失败"）
    r3 = compare_transactions([{"iface": "o", "data": 0}],
                              [{"iface": "o", "data": 0}])
    assert r3["ok"] is True, r3
    # 1d. 两边都空仍是有效结论（空序列 == 空序列）
    r4 = compare_transactions([], [])
    assert r4["ok"] is True, r4

    # 2. 解析层：无数据记录默认不进事务流
    log = "\n".join([
        'HARNESS_TXN {"iface":"a","observed":true,"data":"10","edge":1}',
        'HARNESS_TXN {"iface":"b","observed":false,"edge":2}',
        'HARNESS_TXN {"iface":"a","observed":true,"data":"11","edge":3}',
        # 旧生成物没有 observed 字段：靠"有没有 data"回退推断
        'HARNESS_TXN {"iface":"c","data":"12","edge":4}',
        'HARNESS_TXN {"iface":"d","edge":5}',
    ])
    only_obs = parse_harness_transactions(log)
    all_rec = parse_harness_transactions(log, observed_only=False)
    assert len(only_obs) == 3, (
        f"默认应只返回带数据的观测事务，实际 {len(only_obs)}: {only_obs}")
    assert len(all_rec) == 5, (
        f"`observed_only=False` 应返回全部记录，实际 {len(all_rec)}")
    # 每条都带显式的 observed 标记，调用方不用靠字段缺失去猜
    assert all("observed" in r for r in all_rec), all_rec
    assert all(r["observed"] is True for r in only_obs), only_obs

    # 3. 用过滤后的列表比对，数量不再被无数据记录干扰
    expected = [{"iface": "a", "data": 16},
                {"iface": "a", "data": 17},
                {"iface": "c", "data": 18}]
    r5 = compare_transactions(only_obs, expected)
    assert r5["ok"] is True, (
        f"过滤后的观测事务应当与参考模型对上: {r5}\n{only_obs}")


def test_compare_transactions_refuses_degenerate_keys() -> None:
    """`keys` 退化成"什么都不比"时必须**拒绝**，不能回 ok。

    ## 这是最危险的一类假通过

    `_sig()` 用 `rec.get(k)` 取字段，取不到就是 `None`。于是 keys 里全是
    记录中没有的名字时，每条事务都变成同一个 `(None, ...)` 元组 —— 任意两份
    列表都会"完全相等"：

        compare_transactions([{iface:a,data:1}], [{iface:z,data:99}],
                             keys=())            -> ok=True  （一个字段没比）
        compare_transactions(..., keys=("nosuch",)) -> ok=True

    参考模型全错也会通过，而调用方看到 `ok=True` 就认为"Scoreboard 通过了"。
    实测确认这两种退化都能拿到 ok=True。

    修法是**显式拒绝**而不是回退到默认 keys：调用方显式传 keys 说明它想比
    特定字段；那个字段不存在是**调用方的错误**，静默改判据会让它永远不知道
    自己的参考模型根本没被检查。

    同时要保住"两边都空 = 相等"这条合法结论（空序列 == 空序列）。
    """
    from fpga_toolbox.emitters.multi_port import compare_transactions

    a = [{"iface": "a", "data": 1}]
    e = [{"iface": "z", "data": 99}]

    # 空 keys：拒绝
    r = compare_transactions(a, e, keys=())
    assert r["ok"] is False, f"empty keys must NOT compare as equal: {r}"
    assert "keys is empty" in r["first_mismatch"]["reason"], r["first_mismatch"]

    # 全不存在的 keys：拒绝，并列出可用字段
    r2 = compare_transactions(a, e, keys=("nosuchfield",))
    assert r2["ok"] is False, f"nonexistent key must NOT compare as equal: {r2}"
    assert "nosuchfield" in r2["first_mismatch"]["reason"], r2["first_mismatch"]
    assert "iface" in r2["first_mismatch"]["reason"], (
        f"error should list available fields: {r2['first_mismatch']}")

    # 部分存在的 keys 也要拒绝（否则缺失的那个维度静默不比）
    r3 = compare_transactions(a, e, keys=("iface", "nosuch"))
    assert r3["ok"] is False, r3

    # 合法边界：两边都空 = 相等（不能因为"无从判断字段"就报错）
    r4 = compare_transactions([], [])
    assert r4["ok"] is True, f"empty vs empty must be equal: {r4}"

    # 合法边界：真的相等仍然通过
    r5 = compare_transactions(a, [{"iface": "a", "data": 1}])
    assert r5["ok"] is True, r5




# ---------------------------------------------------------------------------
# 13. phases 语义校验：错的编排必须被拒绝，不能静默生成"假通过"的 harness
# ---------------------------------------------------------------------------
def test_invalid_phase_plan_is_rejected() -> None:
    """`phases` 引用不存在的接口必须**拒绝生成**，不能静默退化成空阶段。

    实测确认的静默失败：`phases=[{'name':'config','interfaces':['typo_xyz']}]`
    生成物里只有一行 `// Phase 0: config` 注释，后面什么都不跑，而工具报
    `ok=True`、0 诊断。用户以为"配置阶段跑过了"，实际什么都没发生。

    这类缺陷比编译失败危险得多：**生成物能编译、能跑、报 errs=0**，
    只是它验证的东西和调用方以为的不一样。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        r = call_tool("emit_harness", {
            "rtl_file": str(f), "out_dir": str(tdp / "out"),
            "phases": [{"name": "config", "interfaces": ["typo_xyz"]}],
        })
        assert r["ok"] is False, (
            f"引用不存在的接口必须拒绝（否则静默生成空阶段）: {r.get('data')}")
        err = r.get("error") or ""
        assert "typo_xyz" in err, err
        assert "does not exist" in err, err
        # 必须告诉调用方**正确**的接口名有哪些，否则用户无从修正
        data = r.get("data") or {}
        assert data.get("modelled_interfaces"), data
        # 不能落盘半成品
        assert not (tdp / "out" / "tb_combo_top_harness.sv").exists(), (
            "拒绝时不应产出 harness 文件")


def test_duplicate_phase_interface_is_rejected() -> None:
    """同一接口被两个 phase 引用必须拒绝 —— 否则同驱动被调用两次。

    实测：`phases=[p1:[axi4_stream], p2:[axi4_stream]]` 生成物里
    `drive_axi4_stream_s0_axis()` 出现 **2 次**。第二轮会重写寄存器、
    重灌数据流，时序不再是任一 phase 想要的样子，而 `errs=0` 照旧。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        r = call_tool("emit_harness", {
            "rtl_file": str(f), "out_dir": str(tdp / "out"),
            "phases": [
                {"name": "p1", "interfaces": ["s0_axis"]},
                {"name": "p2", "interfaces": ["s0_axis"]},
            ],
        })
        assert r["ok"] is False, f"重复引用必须拒绝: {r.get('data')}"
        err = r.get("error") or ""
        assert "BOTH phase" in err or "both phase" in err.lower(), err
        # 消息要说明后果（第二次覆盖）
        assert "twice" in err or "overwrite" in err, err


def test_ambiguous_phase_target_is_rejected() -> None:
    """用 protocol 名匹配到多个接口时必须拒绝，不能"全都驱动"。

    例如 `interfaces: ['axi4_stream']` 而 DUT 有 `s0_axis` 与 `s1_axis`
    两路 —— 闘入两个都驱动几乎肯定不是调用方想要的，而生成物不会报错。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        r = call_tool("emit_harness", {
            "rtl_file": str(f), "out_dir": str(tdp / "out"),
            "phases": [{"name": "all_stream", "interfaces": ["axi4_stream"]}],
        })
        assert r["ok"] is False, f"歧义匹配必须拒绝: {r.get('data')}"
        err = r.get("error") or ""
        assert "AMBIGUOUS" in err, err
        assert "iface_id" in err, f"必须建议用完整 iface_id: {err}"


def test_parallel_flagged_stream_phases_in_sequence_are_rejected() -> None:
    """两个流接口都在**独立的 parallel 阶段**时必须拒绝（声明与实际矛盾）。

    这是我**自己实测踩到的**：`phases=[in:[s0_axis], out:[handshake:out]]`
    顺序执行时，phase 2 开始时 `tvalid` 已被拉低，`out_valid` 恒为 0。
    生成物编译运行全绿（`errs=0`），但那不是"DUT 没实现"。

    **但只在两阶段都标了 `parallel=true` 时才报错**：把"灌流"和"检查输出"
    分成顺序阶段是**完全合理**的用法（先跑完激励再收结果），不该拦。
    真正矛盾的是"标了 parallel 却在不同阶段"—— 那说明调用方以为它们在并发。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        # (a) 两阶段都标 parallel -> 矛盾，应拒绝
        r = call_tool("emit_harness", {
            "rtl_file": str(f), "out_dir": str(tdp / "out"),
            "phases": [
                {"name": "in", "interfaces": ["s0_axis"], "parallel": True},
                {"name": "out", "interfaces": ["out"], "parallel": True},
            ],
        })
        assert r["ok"] is False, (
            f"两阶段都标 parallel 却在不同阶段，必须拒绝: {r.get('error')}")
        err = r.get("error") or ""
        assert "BOTH marked parallel" in err or "SEQUENCE" in err, err
        assert "SAME phase" in err, err

        # (b) 显式不标 parallel（意图就是串行）-> 不该拦（避免过度校验）
        r2 = call_tool("emit_harness", {
            "rtl_file": str(f), "out_dir": str(tdp / "out2"),
            "phases": [
                {"name": "in", "interfaces": ["s0_axis"]},
                {"name": "out", "interfaces": ["out"]},
            ],
        })
        assert r2["ok"] is True, (
            f"显式串行（未标 parallel）是合理用法，不该拒绝: {r2.get('error')}")


def test_valid_phase_plan_binds_and_renders_correctly() -> None:
    """合法的 phases 必须通过，且回传每阶段实际绑定的接口 + 渲染正确。

    只拒绝错的、不保证对的，等于只做了一半。这里验证：
    * `phase_bindings` 回传每个阶段的 iface_id（调用方能核对"声明的编排"
      与"实际跑的东西"是否一致 —— 只看生成物一行注释不够，它可能是空阶段）；
    * 渲染顺序正确（config 单跑 → stream 内并发 → check 单跑）；
    * 每个驱动只被调用一次。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = _write_dut(tdp)
        r = call_tool("emit_harness", {
            "rtl_file": str(f), "out_dir": str(tdp / "out"),
            "phases": [
                {"name": "config", "interfaces": ["apb"]},
                {"name": "stream",
                 "interfaces": ["s0_axis", "s1_axis"], "parallel": True},
                {"name": "check", "interfaces": ["handshake:out"]},
            ],
        })
        assert r["ok"], r.get("error")
        d = r["data"]
        bindings = d.get("phase_bindings") or []
        assert bindings, f"必须回传 phase_bindings: {sorted(d.keys())}"
        by_name = {b["phase"]: b for b in bindings}
        assert by_name["config"]["interfaces"] == ["apb:default"], by_name["config"]
        assert sorted(by_name["stream"]["interfaces"]) == [
            "axi4_stream:s0_axis", "axi4_stream:s1_axis"], by_name["stream"]
        assert by_name["check"]["interfaces"] == ["handshake:out"], by_name["check"]
        for b in bindings:
            assert not b["unmatched"], b

        src = Path(d["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        import re as _re
        m = _re.search(r"task automatic harness_run\(\);(.*?)endtask", src, _re.S)
        body = m.group(1) if m else ""
        # 顺序：apb 先，然后 fork 两路 stream，最后 handshake
        i_apb = body.find("drive_apb_default")
        i_s0 = body.find("drive_axi4_stream_s0")
        i_s1 = body.find("drive_axi4_stream_s1")
        i_out = body.find("drive_handshake_out")
        assert 0 <= i_apb < i_s0 and 0 <= i_apb < i_s1, (
            f"apb 应最先: {body}")
        assert i_s0 < i_out and i_s1 < i_out, f"stream 应在 check 之前: {body}"
        # 每驱动只调一次
        for name in ("drive_apb_default", "drive_axi4_stream_s0_axis",
                     "drive_axi4_stream_s1_axis", "drive_handshake_out"):
            assert body.count(name) == 1, (
                f"{name} 被调用 {body.count(name)} 次（应为 1）:\n{body}")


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
    print("== test_unidirectional_stream_is_driven_not_abandoned ==")
    test_unidirectional_stream_is_driven_not_abandoned()
    print("== test_undrivable_dut_reports_zero_drivers_explicitly ==")
    test_undrivable_dut_reports_zero_drivers_explicitly()
    print("== test_every_driven_interface_leaves_a_check_count ==")
    test_every_driven_interface_leaves_a_check_count()
    test_x_observation_is_not_counted_as_a_passing_check()
    test_action_counter_is_separate_from_verified_counter()
    test_cfg_values_drive_real_configuration()
    test_cfg_values_rejects_values_that_would_silently_mislead()
    test_cfg_seq_drives_configuration_sequence()
    test_cfg_seq_rejects_bad_steps()
    test_domain_map_html_covers_every_port()
    test_cfg_table_html_lists_ports_widths_and_values()
    print("== test_w120_fires_for_unmodeled_ports ==")
    test_w120_fires_for_unmodeled_ports()
    print("== test_sv_interface_port_is_instantiated_and_driven ==")
    test_sv_interface_port_is_instantiated_and_driven()
    print("== test_transaction_monitor_emits_machine_readable_lines ==")
    test_transaction_monitor_emits_machine_readable_lines()
    print("== test_transaction_parser_tolerates_noise ==")
    test_transaction_parser_tolerates_noise()
    print("== test_compare_transactions_detects_payload_and_count_mismatch ==")
    test_compare_transactions_detects_payload_and_count_mismatch()
    print("== test_compare_transactions_refuses_degenerate_keys ==")
    test_compare_transactions_refuses_degenerate_keys()
    test_unknown_payload_is_never_a_match_and_never_a_transaction()
    print("== test_invalid_phase_plan_is_rejected ==")
    test_invalid_phase_plan_is_rejected()
    print("== test_duplicate_phase_interface_is_rejected ==")
    test_duplicate_phase_interface_is_rejected()
    print("== test_ambiguous_phase_target_is_rejected ==")
    test_ambiguous_phase_target_is_rejected()
    print("== test_parallel_flagged_stream_phases_in_sequence_are_rejected ==")
    test_parallel_flagged_stream_phases_in_sequence_are_rejected()
    print("== test_valid_phase_plan_binds_and_renders_correctly ==")
    test_valid_phase_plan_binds_and_renders_correctly()
    print("ALL test_multi_port_harness.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

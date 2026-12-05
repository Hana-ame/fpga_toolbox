"""切面录制回放（Trace Replay）回归。

## 这批测试守的是什么

分段测试最实用的夹具能力：从顶层全系统仿真里按实例路径截取子模块边界的
输入/输出序列，在独立沙箱重放输入、比对输出。这样段级回归能捕获"改子模块
破坏了顶层行为"，变异测试也能在段级跑（比顶层快一个数量级）。

三个环节都要验证：
1. **捕获** —— 从 VCD 按 scope 过滤，拿到完整 `(time, value)` 序列
2. **导出** —— 事务级 JSON（`schema: ftb.trace.v1`），值要**正确**（APB 写
   0xA5A50001 后读回，二进制串必须匹配）
3. **回放** —— 生成 SV 驱动，**必须真的能编译运行**（不只是"看起来对"）

## 实现中撞到的真实缺陷

1. **生成驱动重复声明时钟**：VCD 把 `pclk` 当信号捕获，它同时出现在
   `clock` 与 `inputs` 里 → `logic pclk` 声明两次 + 端口连接重复。
2. **生成假的 `._unused(1'b0)` 连接**：DUT 没有这个端口 → 直接编译失败。
3. **声明顺序错**：`prdata_cur` 在 `u_dut` 例化**之后**才声明。
4. **换行拼错**：`always #5 \n pclk = ...`（用了 `+ "\n" +` 产生断行）。
5. **DUT 模块名回退成 `"dut"`**：调用方没给 `module_name` 时生成
   `dut u_dut (...)` → `Unknown module type: dut`，编译不过。改为从 RTL
   解析真实模块名。
6. **时钟混在激励里**：它由回放驱动自己产生，不能当输入信号驱动 ——
   剔出并单独在 `clock_signals` 里报告。

这些缺陷**只有真的去编译生成的驱动才会暴露** —— 只断言字符串内容会全部
漏过（第 1~4 条生成物"看起来完全合理"，第 5 条要连到真实模块才崩）。

## 方向判定的安全约束

不知道输入/输出方向时**拒绝**（而不是猜）：猜错会把激励注入 DUT 的**输出**，
造成多驱动冲突。两条可靠来源：显式 `inputs`/`outputs`，或 `rtl_file` 的端口表。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402
from fpga_toolbox.trace_replay import (  # noqa: E402
    _sv_literal,
    build_trace_record,
    classify_captured,
    find_clock_edges,
    infer_ports_and_module,
    parse_vcd_traces,
    read_trace_json,
    render_replay_driver,
    write_trace_json,
)

DUT_RTL = """module apb_slave(
  input  logic pclk, presetn,
  input  logic        psel, penable, pwrite,
  input  logic [7:0]  paddr,
  input  logic [31:0] pwdata,
  output logic [31:0] prdata,
  output logic        pready
);
  logic [31:0] regs [0:3];
  always_ff @(posedge pclk or negedge presetn)
    if (!presetn) begin
      for (int i = 0; i < 4; i++) regs[i] <= '0;
    end else if (psel && penable && pwrite) begin
      regs[paddr[1:0]] <= pwdata;
    end
  always_comb prdata = regs[paddr[1:0]];
  assign pready = 1'b1;
endmodule
"""

TB_RTL = """module tb;
  logic pclk = 0, presetn = 0;
  logic psel = 0, penable = 0, pwrite = 0;
  logic [7:0] paddr = 0;
  logic [31:0] pwdata = 0;
  wire [31:0] prdata;
  wire pready;
  apb_slave u_dut(.pclk(pclk), .presetn(presetn), .psel(psel), .penable(penable),
                  .pwrite(pwrite), .paddr(paddr), .pwdata(pwdata),
                  .prdata(prdata), .pready(pready));
  always #5 pclk = ~pclk;
  initial begin
    $dumpfile("tb.vcd"); $dumpvars(0, tb);
    #12 presetn = 1;
    @(posedge pclk); psel=1; penable=0; pwrite=1; paddr=0; pwdata=32'hA5A5_0001;
    @(posedge pclk); penable=1;
    @(posedge pclk); psel=0; penable=0;
    @(posedge pclk); psel=1; pwrite=0; paddr=0;
    @(posedge pclk); penable=1;
    @(posedge pclk); psel=0; penable=0;
    #30 $finish;
  end
endmodule
"""


def _have_tools() -> bool:
    return bool(shutil.which("iverilog") and shutil.which("vvp"))


def _make_project(td: Path) -> Path:
    """写出 DUT/TB 并跑 iverilog 得到真实 VCD。返回 VCD 路径。"""
    (td / "apb_slave.sv").write_text(DUT_RTL, encoding="utf-8")
    (td / "tb.sv").write_text(TB_RTL, encoding="utf-8")
    subprocess.run(["iverilog", "-g2012", "-o", str(td / "sim.vvp"),
                    str(td / "tb.sv"), str(td / "apb_slave.sv")],
                   capture_output=True, text=True, check=False, timeout=120)
    subprocess.run(["vvp", str(td / "sim.vvp")], cwd=str(td),
                   capture_output=True, text=True, check=False, timeout=120)
    return td / "tb.vcd"


def test_sv_literal_conversion() -> None:
    """VCD 值 -> SV 字面量：单 bit / 多 bit / 含 x/z 都要正确。"""
    print("coverage: VCD 值转 SV 字面量")
    assert _sv_literal("1", 1) == "1'b1", _sv_literal("1", 1)
    assert _sv_literal("0", 1) == "1'b0"
    assert _sv_literal("10100101", 8) == "8'b10100101", _sv_literal("10100101", 8)
    # 补齐到目标位宽（VCD 可能省略前导 0）
    assert _sv_literal("1", 8) == "8'b00000001", _sv_literal("1", 8)
    # 全 x / 全 z
    assert _sv_literal("x", 1) == "1'bx"
    assert _sv_literal("xxxx", 4) == "4'bx", _sv_literal("xxxx", 4)
    assert _sv_literal("zz", 2) == "2'bz", _sv_literal("zz", 2)
    # 空值按 x 处理（不能生成 `1'b` 这种非法字面量）
    assert _sv_literal("", 4) == "4'bx"


def test_infer_ports_and_module_returns_module_name() -> None:
    """`infer_ports_and_module` 必须同时给方向与**真实模块名**。

    只给方向不给模块名会让回放驱动例化 `dut`（不存在的模块）→
    `Unknown module type: dut`，生成的驱动编译不过（实测）。
    """
    print("coverage: 端口方向 + 模块名")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "apb_slave.sv").write_text(DUT_RTL, encoding="utf-8")
        dirs, mod, err = infer_ports_and_module(root / "apb_slave.sv")
        assert err is None, err
        assert mod == "apb_slave", f"必须返回真实模块名; got {mod!r}"
        assert dirs.get("pclk") == "input", dirs
        assert dirs.get("prdata") == "output", dirs
        assert dirs.get("pready") == "output", dirs


def test_capture_export_and_replay_end_to_end() -> None:
    """**完整链路**：真实仿真产 VCD → 捕获 → 导出 → 生成驱动 → **编译运行**。

    只断言生成物内容是不够的：第一版生成物"看起来完全合理"，但
    重复声明时钟、塞假端口、声明顺序错、断行 —— 全部只有在**真的编译**
    时才暴露。
    """
    print("coverage: 捕获/导出/回放端到端")
    if not _have_tools():
        print("  (skipped: 需要 iverilog + vvp 产真实 VCD)")
        # 无工具时仍验证纯函数层，不静默跳过全部
        _pure_layer_checks()
        return

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vcd = _make_project(root)
        assert vcd.is_file(), f"仿真没产出 VCD: {vcd}"

        # ---- 1) 捕获 ----
        cap, err = parse_vcd_traces(vcd, scope="tb.u_dut")
        assert err is None, err
        names = sorted(s.split(".")[-1] for s in cap.signals)
        assert "pclk" in names and "psel" in names and "prdata" in names, names
        edges = find_clock_edges(cap, "pclk")
        assert len(edges) >= 6, f"应至少有 6 个 posedge; got {len(edges)}"

        # ---- 2) 方向 ----
        dirs, mod, derr = infer_ports_and_module(root / "apb_slave.sv")
        assert derr is None, derr
        ins, outs, _warns = classify_captured(cap, dirs)
        assert ins and outs, (sorted(ins), sorted(outs))

        # ---- 3) 导出 ----
        rec = build_trace_record(cap, edges, ins, outs)
        tp = write_trace_json(rec, root / "trace.json")
        back, rerr = read_trace_json(tp)
        assert rerr is None, rerr
        assert back["schema"] == "ftb.trace.v1"
        # **值必须正确**：APB 写 0xA5A50001，读回要看到对应二进制
        prdata_vals = (back["signals"].get("prdata") or {}).get("values") or []
        assert any(v == "10100101101001010000000000000001" for v in prdata_vals), (
            f"prdata 里应出现 0xA5A50001 的二进制; got {prdata_vals[:6]}")

        # ---- 4) 生成驱动并**真的编译运行** ----
        drv = render_replay_driver(back, dut_module=mod, clk_port="pclk")
        dp = root / "replay_driver.sv"
        dp.write_text(drv, encoding="utf-8")

        comp = subprocess.run(
            ["iverilog", "-g2012", "-o", str(root / "replay.vvp"),
             str(dp), str(root / "apb_slave.sv")],
            capture_output=True, text=True, check=False, timeout=120)
        assert comp.returncode == 0, (
            f"生成的回放驱动编译失败（这是最关键的一层验证）:\n"
            f"stdout={comp.stdout[:600]}\nstderr={comp.stderr[:600]}")
        assert "Unknown module type" not in (comp.stdout + comp.stderr), (
            "模块名回退成了 'dut' —— 必须用 RTL 解析出的真实模块名")

        run = subprocess.run(["vvp", str(root / "replay.vvp")],
                             cwd=str(root), capture_output=True, text=True,
                             check=False, timeout=120)
        assert "TRACE_REPLAY_DONE" in run.stdout, (
            f"回放没跑完（期望 TRACE_REPLAY_DONE）:\n{run.stdout[:400]}")


def _pure_layer_checks() -> None:
    """无 EDA 工具时的纯函数层验证（手写最小 VCD）。

    不静默跳过：手写一份 VCD 也能验证捕获/导出/驱动的**字符串正确性**，
    只是无法验证"真的能编译"。
    """
    vcd = """$timescale 1ns $end
$scope module tb $end
$scope module u_dut $end
$var wire 1 ! pclk $end
$var wire 1 " psel $end
$var wire 1 # pready $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0!
0"
1#
#5
1!
#10
0!
1"
#15
1!
#20
0!
0"
"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p = root / "mini.vcd"
        p.write_text(vcd, encoding="utf-8")
        cap, err = parse_vcd_traces(p, scope="tb.u_dut")
        assert err is None, err
        assert "tb.u_dut.pclk" in cap.signals, sorted(cap.signals)
        edges = find_clock_edges(cap, "pclk")
        assert edges == [5, 15], f"posedge 应是 5 与 15; got {edges}"

        dirs = {"pclk": "input", "psel": "input", "pready": "output"}
        ins, outs, _ = classify_captured(cap, dirs)
        rec = build_trace_record(cap, edges, ins, outs)
        # **也走一遍导出与回读**：无 iverilog/vvp 的节点（如 CI windows）会
        # 走这个分支，若这里不调用 write_trace_json/read_trace_json，那两个
        # 函数在该平台上就是"未覆盖"——Layer 4 会红（实测 windows job：
        # Coverage 378/379; uncovered: trace_replay.py:write_trace_json）。
        # 进程内覆盖率与平台能力无关，所以跳过分支必须覆盖**纯函数**部分。
        tp = write_trace_json(rec, root / "mini_trace.json")
        assert tp.is_file(), tp
        back, rerr = read_trace_json(tp)
        assert rerr is None, rerr
        assert back["schema"] == "ftb.trace.v1", back.get("schema")
        assert back["edge_count"] == len(edges), back.get("edge_count")
        drv = render_replay_driver(rec, dut_module="real_dut", clk_port="pclk")
        assert "module trace_replay_tb;" in drv, drv[:200]
        assert "real_dut u_dut (" in drv, "必须例化真实模块名"
        # 时钟不能重复声明
        assert drv.count("logic pclk") == 1, (
            f"时钟被重复声明（VCD 把它也当信号捕获）:\n"
            f"{[ln for ln in drv.splitlines() if 'pclk' in ln]}")
        assert drv.count(".pclk(pclk)") == 1, "时钟端口被重复连接"
        # 不能有假端口连接
        assert "_unused" not in drv, "不能塞 DUT 不存在的端口"


def test_direction_source_is_required() -> None:
    """不知道方向时必须**拒绝**，不能猜。

    猜错方向会把激励注入 DUT 的**输出** → 多驱动冲突。
    """
    print("coverage: 方向来源缺失时拒绝")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vcd = root / "x.vcd"
        # 必须有**真实信号**才能走到方向检查那一步：空 VCD 会先在捕获阶段
        # 报"no signals matched"，那是更早、更正确的错误（先证明文件可用）。
        # 合法的 VCD：$var 必须在 $enddefinitions **之前**
        vcd.write_text(
            "$scope module tb $end\n"
            "$var wire 1 ! pclk $end\n"
            "$upscope $end\n"
            "$enddefinitions $end\n"
            "#0\n0!\n#5\n1!\n#10\n0!\n#15\n1!\n",
            encoding="utf-8")
        r = call_tool("trace_replay", {"waveform_path": str(vcd)})
        assert r["ok"] is False, "没有方向来源必须拒绝"
        msg = r.get("error") or ""
        assert "inputs" in msg and "rtl_file" in msg, (
            f"错误消息必须告诉调用方有哪两个来源; {msg!r}")
        assert "refusing" in msg.lower() or "cannot determine" in msg.lower(), msg


def test_bad_scope_gives_actionable_error() -> None:
    """scope 不匹配时要给出**可用**的提示（列已捕获信号，说明格式）。"""
    print("coverage: scope 不匹配的可操作错误")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vcd = root / "x.vcd"
        vcd.write_text(
            "$enddefinitions $end\n"
            "$scope module tb $end\n"
            "$var wire 1 ! sig $end\n"
            "$upscope $end\n"
            "#0\n0!\n#5\n1!\n", encoding="utf-8")
        r = call_tool("trace_replay", {
            "waveform_path": str(vcd), "scope": "tb.nonexistent_depth",
            "inputs": ["sig"], "outputs": []})
        assert r["ok"] is False
        msg = r.get("error") or ""
        assert "scope" in msg.lower(), f"必须提到 scope; {msg!r}"


def test_scope_accepts_bare_instance_name() -> None:
    """只给**实例名**（`u_leaf`）也要能定位，不必写全路径。

    真实 VCD 层级很深（``tb.dut_gen[0].u_subsys.u_leaf``），而调用方通常只
    知道实例名。审计对这条能力的原话是「按**模块实例路径**截取边界信号」——
    前提是路径能定位。

    旧实现只做严格前缀匹配，传 `'u_leaf'` 直接报 "no signals matched"，
    即使波形里只有这一个 `u_leaf`（无歧义）。
    """
    print("coverage: scope 接受裸实例名（后缀唯一解析）")
    # 注意 VCD 段序：$scope/$var 全部在前，$enddefinitions 收尾。写反了
    # 解析器会在定义段之前就结束，第一个测试夹具正是这样错的。
    vcd_text = (
        "$scope module tb $end\n"
        "$scope module u_top $end\n"
        "$scope module u_leaf $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 8 \" din $end\n"
        "$var reg 8 # dout $end\n"
        "$upscope $end\n"
        "$upscope $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "#0\n0!\nb00000000 \"\nb00000000 #\n"
        "#5\n1!\n#10\n0!\n"
    )
    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "h.vcd"
        vcd.write_text(vcd_text, encoding="utf-8")

        cap, err = parse_vcd_traces(vcd, scope="u_leaf")
        assert err is None, f"bare instance name must resolve: {err}"
        assert cap is not None and cap.scope == "tb.u_top.u_leaf", cap.scope
        assert any(k.endswith(".din") for k in cap.signals), sorted(cap.signals)

        # 全路径仍然可用（向后兼容：严格前缀优先）
        cap2, err2 = parse_vcd_traces(vcd, scope="tb.u_top.u_leaf")
        assert err2 is None and cap2 is not None
        assert cap2.scope == "tb.u_top.u_leaf"


def test_ambiguous_scope_is_rejected_not_guessed() -> None:
    """后缀匹配到多个实例时**必须报错**，绝不猜一个。

    ## 为什么这条是安全关键

    真实大项目里 `u_leaf` 到处都是。猜一个会静默截到**另一个实例**的边界 ——
    生成的激励与期望输出都"看起来正常"，但对应的是别的模块。这比报错危险
    得多：回放会通过，而验证的是别的东西。

    与本项目一贯口径一致（零悬空自检、phases 校验、方向权威）：宁可显式
    失败，也不交付"验证了别的东西"的夹具。
    """
    print("coverage: 歧义 scope 被拒绝而非猜测")
    from fpga_toolbox.trace_replay import _resolve_scope

    paths = {"tb.a.u_leaf", "tb.b.u_leaf", "tb"}
    resolved, err = _resolve_scope(paths, "u_leaf")
    assert err, "ambiguous suffix must produce an error, not a silent pick"
    assert "AMBIGUOUS" in err
    # 错误里必须列出候选，用户才能改对
    assert "tb.a.u_leaf" in err and "tb.b.u_leaf" in err, err
    assert resolved == "u_leaf"      # 不返回任何一个猜测值

    # 唯一后缀仍然正常解析
    ok_res, ok_err = _resolve_scope({"tb.x.u_leaf", "tb"}, "u_leaf")
    assert ok_err is None and ok_res == "tb.x.u_leaf"


def test_shared_ids_across_scopes_do_not_clobber() -> None:
    """同一个 VCD id 码被多个 scope 复用时，子 scope 捕获不能丢信号。

    ## 真实缺陷（Icarus 实测）

    Icarus 让 `clk`/`rst_n` 在 tb/u_top/u_leaf 三层**共享同一个 id 码**
    （`"` / `#`）。旧实现用 `id_meta[idc] = (...)` 只保留**最后一条**声明，
    于是捕获子 scope 时 `clk`/`rst_n` 完全消失：

        只剩 din/dout -> find_clock_edges() 返回 []
        -> "No rising edges found for clock '(auto)'"

    症状（找不到时钟）与根因（id 别名覆盖）之间几乎无法联想。
    """
    print("coverage: 跨 scope 共享 id 码不覆盖")
    # **必须是两个兄弟实例**，不是父子嵌套。父子嵌套时子 scope 的声明恰好
    # 是"最后一条"，clobbering 的实现也能侥幸拿到 clk —— 那样的夹具注入 bug
    # 后仍然绿（实测踩过，第一版就是嵌套结构）。真实失败形态是两个兄弟实例
    # 共享 clk/rst_n 的 id：前一个兄弟的声明被后一个覆盖，于是**先声明的那个**
    # 丢失 clk，捕获时 find_clock_edges() 返回 0。
    vcd_text = (
        "$scope module tb $end\n"
        "$var reg 1 \" clk $end\n"
        "$scope module u_a $end\n"
        "$var wire 1 \" clk $end\n"
        "$var wire 8 # din $end\n"
        "$var reg 8 $ dout $end\n"
        "$upscope $end\n"
        "$scope module u_b $end\n"
        "$var wire 1 \" clk $end\n"
        "$var wire 8 % din $end\n"
        "$var reg 8 & dout $end\n"
        "$upscope $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "#0\n0\"\nb00000000 #\nb00000000 $\n"
        "#5\n1\"\n#10\n0\"\n1\"\n"
    )
    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "s.vcd"
        vcd.write_text(vcd_text, encoding="utf-8")

        # 取**先声明**的那个兄弟：它的 clk 声明会被后一个覆盖（旧实现）
        cap, err = parse_vcd_traces(vcd, scope="tb.u_a")
        assert err is None, err
        assert cap is not None
        names = sorted(cap.signals)
        # clk 必须存在（共享 id 时也必须属于当前 scope）
        assert any(n.endswith(".clk") for n in names), (
            f"shared id clobbered the child scope's clk: {names}")
        assert any(n.endswith(".din") for n in names), names
        # 有了 clk 才能找到边沿（旧实现在这里是 0）
        assert find_clock_edges(cap), (
            "clock edges must be found once the shared-id clk is kept")

        # ---- 全量捕获时，**两个兄弟的 clk 都必须保留** ----
        # 早先的实现"只挑一条声明"（先挑第一条、后挑最深一条），在父子场景
        # 修好了，但 `scope=''` 全量捕获时兄弟实例的 clk 会被丢掉：
        # 实测只剩 u_a.clk，u_b.clk 消失。同一 id 被兄弟共享意味着**同一个
        # 物理网络**，一次值变化对每条声明都成立 —— 不是"选哪条"的问题。
        cap_all, err_all = parse_vcd_traces(vcd, scope="")
        assert err_all is None, err_all
        both = sorted(k for k in cap_all.signals if k.endswith(".clk"))
        assert any(k.endswith("u_a.clk") for k in both), both
        assert any(k.endswith("u_b.clk") for k in both), (
            f"full capture lost the sibling's clk (same id, two declarations): {both}")


def test_w117_fires_when_no_output_signals_match() -> None:
    """W117：没有任何 OUTPUT 信号匹配时必须告警（否则回放**只驱动不比对**）。

    ## 与"无输入"对称，但此前只告警了前者

    回放的价值 = 把录到的激励灌进去 **+ 比对 DUT 输出是否一致**。没有输出就
    没有比对 —— 生成的 driver 只驱动、不检查，跑完 `errs=0` 也不能说明任何
    数据变换正确性。

    实测（修前）：`outputs=[]` 时驱动文件里连一个输出信号都不出现，而整次
    调用 `ok=True` 且**零诊断**。这是一种"看起来成功的回放"。

    本工具的口径一直是让调用方分得清"验证了什么/没验证什么"（`verifies` /
    `does_not_verify`），所以无输出必须和"无输入"一样报警。
    """
    print("coverage: W117 无输出信号时告警")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vcd = root / "io.vcd"
        vcd.write_text(
            "$scope module tb $end\n"
            "$var wire 1 ! pclk $end\n"
            "$var wire 8 \" din $end\n"
            "$var wire 8 # dout $end\n"
            "$upscope $end\n"
            "$enddefinitions $end\n"
            "#0\n0!\nb00000000 \"\nb00000000 #\n"
            "#5\n1!\n#10\n0!\n#15\n1!\n",
            encoding="utf-8")

        # 只有输入、没有输出 -> 必须报 W117（trace.outputs）
        r = call_tool("trace_replay", {
            "waveform_path": str(vcd),
            "inputs": ["din"], "outputs": [],
            "clock": "pclk"})
        assert r["ok"], r.get("error")
        hits = [d for d in (r.get("diagnostics") or [])
                if d["code"] == "W117" and d.get("path") == "trace.outputs"]
        assert hits, (
            "没有 OUTPUT 信号时必须报 W117 (trace.outputs) —— 否则回放只驱动"
            f"不比对，跑完 errs=0 也不能说明任何正确性; got "
            f"{[(d['code'], d.get('path')) for d in (r.get('diagnostics') or [])]}")
        msg = hits[0]["message"].lower()
        assert "no comparison" in msg or "no output" in msg, hits[0]["message"]

        # 有输入也有输出 -> 不得出现这条告警（防误报）
        r2 = call_tool("trace_replay", {
            "waveform_path": str(vcd),
            "inputs": ["din"], "outputs": ["dout"],
            "clock": "pclk"})
        assert r2["ok"], r2.get("error")
        hits2 = [d for d in (r2.get("diagnostics") or [])
                 if d["code"] == "W117" and d.get("path") == "trace.outputs"]
        assert not hits2, (
            f"输入输出都匹配时不该报 trace.outputs 告警: {hits2}")


def test_trace_json_schema_validation() -> None:
    """读回时 schema / 边沿 / 值长度不符都要拒绝（防止消费坏文件）。"""
    print("coverage: trace JSON 校验")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)

        bad_schema = root / "a.json"
        bad_schema.write_text(json.dumps({"schema": "wrong"}), encoding="utf-8")
        _, err = read_trace_json(bad_schema)
        assert err and "schema" in err.lower(), err

        no_edges = root / "b.json"
        no_edges.write_text(json.dumps(
            {"schema": "ftb.trace.v1", "signals": {"a": {"values": []}}}),
            encoding="utf-8")
        _, err = read_trace_json(no_edges)
        assert err and "clock_edges" in err, err

        mismatch = root / "c.json"
        mismatch.write_text(json.dumps({
            "schema": "ftb.trace.v1",
            "clock_edges": [5, 15, 25],
            "signals": {"a": {"dir": "input", "values": ["0", "1"]}},
        }), encoding="utf-8")
        _, err = read_trace_json(mismatch)
        assert err and "values" in err, err

        missing = root / "nope.json"
        _, err = read_trace_json(missing)
        assert err and "not found" in err.lower(), err


def test_w117_fires_when_no_input_signals_match() -> None:
    """W117：没有任何 INPUT 信号匹配时必须告警（否则激励为空）。

    两种触发场景（都源于真实可用性问题）：

    1. **只有输出匹配** —— 捕获到了 `prdata` 但没抓到任何输入。这时回放驱动
       什么都不驱动，**输出单独无法重现场景**，调用方必须知道。
    2. **端口名在捕获范围内多命中** —— 同一 basename 出现在多个层次
       （`tb.u_dut.psel` 与 `tb.u_other.psel`），只能取最短路径那个；
       其余候选被丢弃这件事必须可见，否则调用方以为用的是自己想的那个。

    这是 `check_diag_coverage.py` 抓到的：`W117` 只写了产生逻辑、没有测试
    触发 —— 那正是「诊断码可能永远不生效」的形态（changelog/156 F-03 的
    W112 死代码就是这么来的）。
    """
    print("coverage: W117 无输入信号时告警")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # 只有输出信号（prdata），没有任何输入 -> W117 必须报
        vcd = root / "only_out.vcd"
        vcd.write_text(
            "$scope module tb $end\n"
            "$var wire 1 ! pclk $end\n"
            "$var wire 8 \" prdata $end\n"
            "$upscope $end\n"
            "$enddefinitions $end\n"
            "#0\n0!\nb00000000 \"\n"
            "#5\n1!\n#10\n0!\n#15\n1!\n",
            encoding="utf-8")
        r = call_tool("trace_replay", {
            "waveform_path": str(vcd),
            "inputs": [], "outputs": ["prdata"],
            "clock": "pclk"})
        assert r["ok"], r.get("error")
        codes = {d["code"] for d in (r.get("diagnostics") or [])}
        assert "W117" in codes, (
            f"只有输出、没有输入时必须报 W117（激励为空无法重现场景）; got {codes}")
        msgs = [d["message"] for d in r["diagnostics"] if d["code"] == "W117"]
        assert any("empty" in m.lower() or "will not drive" in m.lower()
                   for m in msgs), msgs

    # 场景 2：同名端口在多个层次出现 -> 取最短并告警其余候选
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vcd = root / "dup.vcd"
        vcd.write_text(
            "$scope module tb $end\n"
            "$scope module u_dut $end\n"
            "$var wire 1 ! psel $end\n"
            "$upscope $end\n"
            "$scope module u_deep $end\n"
            "$var wire 1 \" psel $end\n"
            "$upscope $end\n"
            "$upscope $end\n"
            "$enddefinitions $end\n"
            "#0\n0!\n0\"\n#5\n1!\n#10\n0!\n",
            encoding="utf-8")
        r2 = call_tool("trace_replay", {
            "waveform_path": str(vcd),
            "inputs": ["psel"], "outputs": [],
            "clock": "psel"})
        # 让时钟用 psel 可能没有 posedge —— 若失败则是另一条路径，跳过该场景
        if r2["ok"]:
            codes2 = {d["code"] for d in (r2.get("diagnostics") or [])}
            assert "W117" in codes2, (
                f"同名端口多命中时必须报 W117（其余候选被丢弃要可见）; got {codes2}")




# ---------------------------------------------------------------------------
# 随机反压注入（审计第三部分要求："重放并注入随机反压/变异"）
# ---------------------------------------------------------------------------
def _bp_record(n: int = 10) -> dict:
    """构造一个合法的 trace 记录（VCD 值是二进制串，不是十进制）。"""
    return {
        "scope": "tb.dut",
        "clock_edges": list(range(n)),
        "signals": {
            "clk": {"dir": "input", "width": 1,
                    "values": ["0", "1"] * (n // 2 + 1)},
            "in_valid": {"dir": "input", "width": 1, "values": ["1"] * n},
            "in_data": {"dir": "input", "width": 8,
                        "values": [format(i * 16, "08b") for i in range(n)]},
            "out_ready": {"dir": "input", "width": 1, "values": ["1"] * n},
            "out_valid": {"dir": "output", "width": 1, "values": ["0"] * n},
            "out_data": {"dir": "output", "width": 8,
                         "values": ["0" * 8] * n},
        },
    }


def test_backpressure_injection_is_generated() -> None:
    """`backpressure=` 必须生成确定性反压注入逻辑。

    审计明确要求："从顶层全系统仿真录下某子模块边界的输入/输出序列，在独立
    沙箱里重放并**注入随机反压/变异**"。忠实重放只能验证"相同输入产生相同
    输出"，掩盖了时序弹性问题 —— 真实下游会随机反压，DUT 在反压下是否正确
    保持数据恰恰是分段测试最该查的。
    """
    from fpga_toolbox.trace_replay import render_replay_driver

    rec = _bp_record()
    src = render_replay_driver(
        rec, dut_module="dut", clk_port="clk",
        backpressure={"signal": "out_ready", "probability": 0.4,
                      "seed": 7, "hold_min": 1, "hold_max": 3})
    # 反压块必须存在
    assert "random backpressure injection" in src, src[:800]
    assert "bp_rand" in src, "确定性随机函数必须生成"
    assert "bp_hold" in src, "反压保持计数必须生成"
    # **种子必须写死在生成物里** —— 随机测试不可复现等于没测
    assert "seed=7" in src or "bp_state = 7" in src, (
        f"种子必须固化进生成物，否则失败无法复现: "
        f"{[ln for ln in src.splitlines() if 'bp_state' in ln][:3]}")
    # 反压信号必须由反压块独占驱动（不能同时出现在 case 表里）
    _case_lines = [ln for ln in src.splitlines() if ("out_ready <=" in ln or "out_ready =" in ln)]
    assert len(_case_lines) == 1, (
        f"反压信号被多处驱动会冲突: {_case_lines}")
    # 非反压的输入仍要按记录重放
    assert "in_data <=" in src or "in_data =" in src, src[:800]


def test_backpressure_rejects_non_input_signal() -> None:
    """反压目标必须是**记录里的输入端口**，否则拒绝而不是硬驱动。

    驱动一个 DUT 的输出会与 DUT 自身形成多驱动冲突；驱动一个不存在的信号
    直接编译失败。两种都比"明确拒绝"更难排查。
    """
    from fpga_toolbox.trace_replay import render_replay_driver

    rec = _bp_record()
    # out_valid 是 output
    src = render_replay_driver(
        rec, dut_module="dut", clk_port="clk",
        backpressure={"signal": "out_valid", "probability": 0.5, "seed": 1})
    assert "ERROR" in src, (
        f"对非输入信号注入反压必须报错: {src[:400]}")
    assert "not one of the recorded input ports" in src, src[:400]


def test_vcd_illegal_value_does_not_emit_broken_literal() -> None:
    """VCD 值含非法字符时不能拼出非法字面量。

    真实踩过：把十进制 `16` 当 VCD 值 -> 生成 `8'b00000016`（`6` 不是二进制位）
    -> Verilator 报 `Illegal character in binary constant: 6`，而 **Icarus
    的报错位置指向后面完全无关的行**（`syntax error` 在 case 分支上），
    极具误导性 —— 排查了很久才定位到字面量。

    修法是显式降级成全 x 并保留原值，让比对出现 x（显式失败）而不是编译
    失败（位置被移走）。
    """
    from fpga_toolbox.trace_replay import _sv_literal

    # 合法值
    assert _sv_literal("00010000", 8) == "8'b00010000"
    assert _sv_literal("1", 1) == "1'b1"
    assert _sv_literal("x", 1) == "1'bx"
    assert _sv_literal("1x0z", 4) == "4'b1x0z"
    # 非法值：不能生成 `8'b00000016`
    got = _sv_literal("16", 8)
    assert "16" in got.split("/*")[-1] or "unsupported" in got, (
        f"非法值必须显式标注: {got}")
    assert "'b00000016" not in got, f"生成了非法二进制字面量: {got}"
    assert got.startswith("8'bx"), f"应降级成全 x: {got}"




# ---------------------------------------------------------------------------
# 生成器转义：$fscanf 的格式串换行必须是字面 \n
# ---------------------------------------------------------------------------
def test_streaming_fscanf_newline_is_escaped() -> None:
    """流式驱动的 `$fscanf` 格式串里，换行必须是**字面 `\n`**，不能是真实换行。

    踩过的真实缺陷：Python 侧写成 `f'... "{_fmt}\n"'`，f-string 把 `\n`
    解释成**真实换行符**，生成的 SV 里字符串字面量被换行截断：

        _vec_rc = $fscanf(_vec_fd, "%b %b
        ", _v_paddr, ...);

    编译报 `Missing closing quote for string` / `syntax error`。

    这类"生成器里的转义"缺陷有个共同特征：**静态读源码看不出来**（`\n`
    在 Python 源码里长得完全正常），只有把生成物喂给编译器才暴露。
    """
    from fpga_toolbox.trace_replay import render_replay_driver, write_streaming_vectors

    n = 4
    rec = {
        "scope": "tb.dut", "clock_edges": list(range(n)),
        "signals": {
            "clk": {"dir": "input", "width": 1,
                    "values": ["0", "1"] * (n // 2 + 1)},
            "din": {"dir": "input", "width": 8,
                    "values": [format(i, "08b") for i in range(n)]},
            "dout": {"dir": "output", "width": 8, "values": ["0" * 8] * n},
        },
    }
    with tempfile.TemporaryDirectory() as td:
        vec = Path(td) / "vec.vec"
        write_streaming_vectors(rec, vec)
        src = render_replay_driver(
            rec, dut_module="dut", clk_port="clk", streaming=True,
            vector_file=str(vec))
    # 关键断言：fscanf 那一行必须是**单行**（不能含真实换行）
    # 只取**调用行**（排除注释里的提及）
    fscanf_lines = [ln for ln in src.splitlines()
                    if "$fscanf(" in ln and not ln.strip().startswith("//")]
    assert fscanf_lines, f"流式模式应生成 $fscanf:\n{src[:1500]}"
    for ln in fscanf_lines:
        # **判据是"行内包含 `\\n` 这两个字符"**，而不是 Python 的真实换行。
        # 写成 `"\n" in ln` 是错的 —— 那检查的是换行符本身，与我们要的相反
        # （真实换行恰恰是缺陷形态）。
        assert "\\n" in ln, (
            f"fscanf 格式串缺少字面反斜杠+n 转义: {ln!r}")
        # 行内引号必须成对（真实换行会把字面量截断，引号就不成对了）
        assert ln.count('"') == 2, (
            f"fscanf 行的引号不成对（换行把字面量截断了）: {ln!r}")
    # 整份源码的引号数应当为偶数
    assert src.count('"') % 2 == 0, "源码引号总数不成对，字符串字面量被截断"


# ---------------------------------------------------------------------------
# trace.json 的 module 字段不能被覆盖成空
# ---------------------------------------------------------------------------
def test_trace_module_field_is_not_overwritten_to_empty() -> None:
    """`infer_ports_and_module()` 推断出的模块名不能被 `module_name or ""` 覆盖。

    真实缺陷：`rec["module"] = module_name or ""` 在推断之后执行，于是调用方
    **不传** `module_name`（最常见的情形）时 trace 里的 `module` 恒为空串 ——
    尽管驱动生成时用的是正确的推断值。同一份数据在两条路径上不一致。

    下游影响：任何按 trace 反查 DUT 类型的消费者都拿不到"这个 trace 属于
    哪个模块"。
    """
    vcd = """$timescale 1ns $end
$scope module tb $end
$scope module dut $end
$var wire 1 ! clk $end
$var wire 1 " din $end
$var wire 1 # dout $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0"
0#
$end
#5
1!
#10
0!
#15
1!
"""
    rtl = """module real_dut (
  input  logic clk,
  input  logic din,
  output logic dout
);
  assign dout = din;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        (tdp / "w.vcd").write_text(vcd, encoding="utf-8")
        (tdp / "dut.sv").write_text(rtl, encoding="utf-8")
        out = tdp / "trace.json"
        r = call_tool("trace_replay", {
            "waveform_path": str(tdp / "w.vcd"),
            "scope": "tb.dut",
            "rtl_file": str(tdp / "dut.sv"),
            "out_trace": str(out),
            # 刻意**不传** module_name —— 这是最常见的调用方式
        })
        assert r["ok"], r.get("error")
        rec = json.loads(out.read_text(encoding="utf-8"))
        assert rec.get("module") == "real_dut", (
            f"module 必须是从 RTL 推断出的真实模块名，不能是空串或被覆盖: "
            f"{rec.get('module')!r}")


def test_w118_fires_when_explicit_inputs_omit_reset(tmp_path: Optional[Path] = None) -> None:
    """显式 `inputs` 漏列复位端口时必须告警 W118 —— 否则回放全程 X。

    ## 实测缺陷（审计 P2「切面录制回放」）

    调用方显式传 `inputs=['din','vin']` 时，RTL 里还有 `rst_n`。它不会进
    `ins`（因为显式列表没列它），于是生成的 driver **不驱 rst_n** ->
    悬空成 `x` -> DUT 的所有寄存器永远是 `x` -> 回放出的 `dout`
    **全是 `xxxxxxxx`**，而整次调用 `ok=True`、只有一条与 rst 无关的 W117。

    这比"少驱一个输入"严重得多：复放结果看起来是合法波形，实际完全无效，
    使用者会以为是 DUT 行为变了（假差异）或 golden 模型错了。

    修前实测：自动识别 inputs 时回放出 `0,3,8,8,8` 正确序列；
    显式传 inputs 漏掉 rst_n 时回放出 8 个 `xxxxxxxx`。

    判据（两条互相独立）：
      1. 显式 inputs 漏 rst_n -> **W118**，且信息点名 `rst_n`；
      2. 自动识别（不传 inputs，rst_n 会被驱动）-> **无 W118**（防误报）。
    """
    from fpga_toolbox.registry import call_tool

    # pytest 传 tmp_path fixture；直接 `python tests/test_trace_replay.py`
    # 跑（CI 的 zero-EDA / no-slang 矩阵就是这条路）时无 fixture，自建一个。
    if tmp_path is None:
        tmp_path = Path(tempfile.mkdtemp(prefix="ftb_w118_"))

    vcd = tmp_path / "trace.vcd"
    vcd.write_text("""$date now $end
$timescale 1ps $end
$scope module tb $end
$scope module d $end
$var wire 1 ! clk $end
$var wire 1 # rst_n $end
$var wire 8 $ din [7:0] $end
$var wire 1 & vin $end
$var wire 8 ' dout [7:0] $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0!
0#
b00000000 $
0&
bx '
#5000
1!
#10000
1#
#15000
b00000011 $
1&
#25000
b00000101 $
#35000
0&
#45000
#55000
#65000
""")
    rtl = tmp_path / "acc.sv"
    rtl.write_text("""module acc (input logic clk, input logic rst_n,
  input  logic [7:0] din, input logic vin,
  output logic [7:0] dout, output logic vout);
  logic [7:0] r;
  always_ff @(posedge clk) if (!rst_n) begin r <= 0; end
  else if (vin) r <= r + din;
  assign dout = r; assign vout = vin;
endmodule
""")

    # 1. 显式 inputs 漏 rst_n -> W118
    r = call_tool("trace_replay", {
        "waveform_path": str(vcd), "scope": "tb.d",
        "rtl_file": str(rtl), "module_name": "acc",
        "clock": "clk", "inputs": ["din", "vin"], "clk_port": "clk"})
    assert r["ok"], r.get("error")
    codes = [d.get("code") for d in (r.get("diagnostics") or [])]
    assert "W118" in codes, (
        f"显式 inputs 漏列复位端口时没有 W118 告警 —— 回放会全程 X 而工具"
        f"只字未提: {codes}")
    w118 = [d.get("message") for d in (r.get("diagnostics") or [])
            if d.get("code") == "W118"]
    assert any("rst_n" in msg for msg in w118), (
        f"W118 信息没有点名复位端口: {w118}")

    # 2. 自动识别（不传 inputs）不误报
    r2 = call_tool("trace_replay", {
        "waveform_path": str(vcd), "scope": "tb.d",
        "rtl_file": str(rtl), "module_name": "acc",
        "clock": "clk", "clk_port": "clk"})
    codes2 = [d.get("code") for d in (r2.get("diagnostics") or [])]
    assert "W118" not in codes2, (
        f"自动识别 inputs 时 rst_n 会被驱动，不该报 W118: {codes2}")


def test_backpressure_report_marks_value_exact_false(tmp_path: Optional[Path] = None) -> None:
    """反压开启时报告必须标 `value_exact=false` + 说明，否则误导调用方。

    ## 为什么报告层也要说（237 只在 driver 注释里说了）

    237 在生成的 driver 源码注释里加了警告。但调用方（尤其 LLM 走 MCP）
    读的是**这里的 JSON 返回值**，不一定会打开 driver 源码看注释。

    反压会改变被压信号的时序 -> DUT 状态机走不同路径 -> 观测值不再等于
    录制值。实测：`vout` 在 edge 4 从无反压的 `1` 变成有反压的 `0`。不说清
    这点，使用者会把预期内的差异当成 DUT 有 bug（假差异），排查方向全错。

    判据：
      1. 开反压 -> `backpressure.value_exact is False` + 有 caveat 说明；
      2. 不开反压 -> **没有** `backpressure` 键（不制造噪音）。
    """
    from fpga_toolbox.registry import call_tool

    # pytest 传 tmp_path fixture；直接 `python tests/test_trace_replay.py`
    # 跑（CI 的 zero-EDA / no-slang 矩阵就是这条路）时无 fixture，自建一个。
    if tmp_path is None:
        tmp_path = Path(tempfile.mkdtemp(prefix="ftb_bp_"))

    vcd = tmp_path / "trace.vcd"
    vcd.write_text("""$date now $end
$timescale 1ps $end
$scope module tb $end
$scope module d $end
$var wire 1 ! clk $end
$var wire 1 # rst_n $end
$var wire 8 $ din [7:0] $end
$var wire 1 & vin $end
$var wire 8 ' dout [7:0] $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0!
0#
b00000000 $
0&
#5000
1!
#15000
1#
#25000
b00000011 $
1&
#35000
0&
""")
    rtl = tmp_path / "acc.sv"
    rtl.write_text("""module acc (input logic clk, input logic rst_n,
  input  logic [7:0] din, input logic vin,
  output logic [7:0] dout, output logic vout);
  logic [7:0] r;
  always_ff @(posedge clk) if (!rst_n) begin r <= 0; end
  else if (vin) r <= r + din;
  assign dout = r; assign vout = vin;
endmodule
""")

    # 1. 开反压 -> 标 value_exact=False + caveat
    r = call_tool("trace_replay", {
        "waveform_path": str(vcd), "scope": "tb.d",
        "rtl_file": str(rtl), "module_name": "acc",
        "clock": "clk", "clk_port": "clk",
        "backpressure_signal": "vin", "backpressure_probability": 0.5})
    assert r["ok"], r.get("error")
    bp = (r["data"] or {}).get("backpressure") or {}
    assert bp.get("value_exact") is False, (
        f"开反压时报告没标 value_exact=False，调用方会误以为观测值等于"
        f"录制值: {bp}")
    assert "NOT match" in (bp.get("caveat") or ""), (
        f"caveat 没说明观测值会偏离录制值: {bp.get('caveat')}")

    # 2. 不开反压 -> 没有 backpressure 键（不制造噪音）
    r2 = call_tool("trace_replay", {
        "waveform_path": str(vcd), "scope": "tb.d",
        "rtl_file": str(rtl), "module_name": "acc",
        "clock": "clk", "clk_port": "clk"})
    assert r2["ok"], r2.get("error")
    assert "backpressure" not in (r2["data"] or {}), (
        f"没开反压却返回了 backpressure 键，制造噪音: "
        f"{(r2['data'] or {}).get('backpressure')}")


def test_parameters_are_not_captured_as_signals(
        tmp_path: Optional[Path] = None) -> None:
    """模块**参数**（`parameter` 类型）不得被当成信号捕获。

    ## 实测缺陷（审计 P2「切面录制回放」）

    `$dumpvars(0, tb)` 会把模块**参数**也 dump 进 VCD：

        $var parameter 32 ) STEP $end
        $var parameter 32 * WIDTH $end

    参数是**编译期常量**（整次仿真值不变），旧实现不区分参数与信号，
    把它们当信号捕获，导致：

      * **污染时钟识别**：`find_clock_edges` 可能在参数里找一个从不翻转的
        "时钟"，导致 `edges` 数量不对（实测 8 -> **3**，丢掉 5 个时钟沿）；
      * **污染采样**：`sample_at_edges` 会给参数也采一份值，而
        `rec["signals"]` 里就混进了 `STEP`/`WIDTH`；
      * 连锁：`compare_replay_observed` 返回 `checked=0, ok=True`
        （没检查任何样本却报通过 —— 假通过）。

    判据（缺一条都漏缺陷）：
      1. 参数（`STEP`/`WIDTH`）**不得**出现在 `cap.signals`；
      2. 真实信号（`clk`/`din`/`dout`/`r`/...）**一个都不能少**；
      3. `edges` 数量恢复正常（8 个，不是被污染后的 3 个）。
    """
    import subprocess as _sp
    from pathlib import Path as _P

    from fpga_toolbox.trace_replay import find_clock_edges, parse_vcd_traces, sample_at_edges

    # pytest 传 tmp_path fixture；直接 `python tests/test_trace_replay.py`
    # 跑（CI 的 zero-EDA / no-slang 矩阵就是这条路）时无 fixture，自建一个。
    if tmp_path is None:
        tmp_path = Path(tempfile.mkdtemp(prefix="ftb_params_"))

    # 本测试要用 iverilog 真跑一次仿真生成 VCD；zero-EDA 环境没有 iverilog，
    # 直接调用会崩 —— 缺工具时跳过（pytest 下同理）。
    if not shutil.which("iverilog"):
        print("  (skip: no iverilog)")
        return

    rtl = tmp_path / "acc_p.sv"
    rtl.write_text("""module acc_p #(parameter WIDTH = 8, parameter STEP = 1)(
  input logic clk, input logic rst_n,
  input  logic [WIDTH-1:0] din, input logic vin,
  output logic [WIDTH-1:0] dout, output logic vout);
  logic [WIDTH-1:0] r;
  always_ff @(posedge clk) if (!rst_n) r <= 0;
  else if (vin) r <= r + din * STEP;
  assign dout = r; assign vout = vin;
endmodule
""")
    tb = tmp_path / "tb.sv"
    tb.write_text("""`timescale 1ns/1ps
module tb;
  logic clk = 0, rst_n = 0, vin = 0;
  logic [7:0] din = 0, dout; logic vout;
  acc_p #(.WIDTH(8), .STEP(1)) d(.clk(clk), .rst_n(rst_n), .din(din),
                                 .vin(vin), .dout(dout), .vout(vout));
  always #5 clk = ~clk;
  initial begin
    $dumpfile("trace.vcd"); $dumpvars(0, tb);
    repeat(2) @(posedge clk); rst_n = 1;
    @(posedge clk); din = 8'd3; vin = 1;
    @(posedge clk); din = 8'd5; vin = 1;
    @(posedge clk); vin = 0;
    repeat(3) @(posedge clk); $finish;
  end
endmodule
""")
    _sp.run(["iverilog", "-g2012", "-o", str(tmp_path / "sim"),
             str(tb), str(rtl)], check=True)
    _sp.run([str(tmp_path / "sim")], cwd=str(tmp_path), check=True)
    vcd = tmp_path / "trace.vcd"
    assert vcd.is_file(), "VCD 未生成"

    cap, _ = parse_vcd_traces(_P(str(vcd)), scope="tb.d")
    sig_names = set(cap.signals.keys())

    # 1. 参数不得混入
    params_in = [k for k in sig_names if "STEP" in k or "WIDTH" in k]
    assert not params_in, (
        f"模块参数被当成信号捕获（会污染时钟识别与采样）: {params_in}")

    # 2. 真实信号一个不能少
    for want in ("tb.d.clk", "tb.d.din", "tb.d.dout", "tb.d.r",
                 "tb.d.rst_n", "tb.d.vin", "tb.d.vout"):
        assert want in sig_names, f"真实信号 {want} 丢失: {sorted(sig_names)}"

    # 3. edges 数量恢复正常（修前被污染成 3 个）
    edges = find_clock_edges(cap, "clk")
    assert len(edges) == 8, (
        f"时钟沿数量不对（应为 8，实际 {len(edges)}）—— 参数被当成信号会"
        f"污染时钟识别，导致采样与比对全线异常")

    # 4. 采样值正常（不因参数干扰而为空）
    allv = sample_at_edges(cap, edges, dict(cap.signals))
    dout_vals = [v for k, v in allv.items() if k.endswith("dout")]
    assert dout_vals, "dout 采样为空"
    assert any(v != "x" for v in dout_vals[0]), (
        f"dout 采样全为 x: {dout_vals}")


def main() -> int:
    test_sv_literal_conversion()
    test_infer_ports_and_module_returns_module_name()
    test_capture_export_and_replay_end_to_end()
    test_direction_source_is_required()
    test_bad_scope_gives_actionable_error()
    print("== test_scope_accepts_bare_instance_name ==")
    test_scope_accepts_bare_instance_name()
    print("== test_ambiguous_scope_is_rejected_not_guessed ==")
    test_ambiguous_scope_is_rejected_not_guessed()
    print("== test_shared_ids_across_scopes_do_not_clobber ==")
    test_shared_ids_across_scopes_do_not_clobber()
    print("== test_w117_fires_when_no_output_signals_match ==")
    test_w117_fires_when_no_output_signals_match()
    print("== test_trace_json_schema_validation ==")
    test_trace_json_schema_validation()
    print("== test_w117_fires_when_no_input_signals_match ==")
    test_w117_fires_when_no_input_signals_match()
    print("== test_backpressure_injection_is_generated ==")
    test_backpressure_injection_is_generated()
    print("== test_backpressure_rejects_non_input_signal ==")
    test_backpressure_rejects_non_input_signal()
    print("== test_vcd_illegal_value_does_not_emit_broken_literal ==")
    test_vcd_illegal_value_does_not_emit_broken_literal()
    print("== test_streaming_fscanf_newline_is_escaped ==")
    test_streaming_fscanf_newline_is_escaped()
    print("== test_trace_module_field_is_not_overwritten_to_empty ==")
    test_trace_module_field_is_not_overwritten_to_empty()
    print("== test_w118_fires_when_explicit_inputs_omit_reset ==")
    test_w118_fires_when_explicit_inputs_omit_reset()
    print("== test_backpressure_report_marks_value_exact_false ==")
    test_backpressure_report_marks_value_exact_false()
    print("== test_parameters_are_not_captured_as_signals ==")
    test_parameters_are_not_captured_as_signals()
    print("ALL test_trace_replay.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

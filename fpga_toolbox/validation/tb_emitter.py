"""Tools 5 & 6: Contract validation and zero-touch SV wrapper / APB slave model / SVA+bind / cocotb codegen."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if __package__ in (None, ""):
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))
    __package__ = "fpga_toolbox.validation"

from ..core.types import (
    OPTIONAL_AXIL_SIGNALS,
    REQUIRED_APB_SIGNALS,
    REQUIRED_AXIL_SIGNALS,
    CompiledUnitIR,
    err_result,
    ok_result,
)
from ..core.validator import build_and_validate_ir, load_raw_spec

# module_name 会成为产物文件名的一部分，必须是合法 SV 标识符（见缺陷 109 / E016）。
_MODULE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")

_APB_CANON_WIDTH = {
    "psel": "1",
    "penable": "1",
    "pwrite": "1",
    "pready": "1",
    "pslverr": "1",
    "paddr": "APB_ADDR_W",
    "pwdata": "APB_DATA_W",
    "prdata": "APB_DATA_W",
    "pstrb": "APB_STRB_W",
    "pprot": "3",
}


def _has_dual_apb_master(u: CompiledUnitIR) -> bool:
    return u.boundary.apb is not None and u.boundary.apb.role == "master" and bool(u.boundary.apb.port_map)


def _emit_apb_slave_model(u: CompiledUnitIR) -> str:
    """Emit a Verilator-clean (-Wall, zero WIDTHEXPAND) behavioral APB slave responder for dual-side bridge DUTs."""
    b, tp = u.boundary, u.test_plan
    apb = b.apb
    # **代码审查 F-12（P2）**：生产代码不用裸 `assert` ——
    # `python -O` 会把 assert 整个编译掉，这个不变量就静默消失了。
    if apb is None:
        raise ValueError(
            "internal: APB interface must have been resolved before emission; "
            "got None. This is a bug in the caller, not in the user's input.")
    aw, dw, wait_c = apb.addr_width, apb.data_width, max(0, apb.wait_cycles)
    regs = tp.register_rules
    ills = tp.illegal_addr_rules

    reg_decls: List[str] = []
    rst_assigns: List[str] = []
    wr_cases: List[str] = []
    rd_cases: List[str] = []
    rc_clears: List[str] = []

    for i, r in enumerate(regs):
        rname = f"reg_{i}_{r.name.lower()}"
        rv_hex = f"{dw}'h{r.reset_value & ((1 << dw) - 1):X}"
        wm_hex = f"{dw}'h{r.write_mask & ((1 << dw) - 1):X}"
        rm_hex = f"{dw}'h{r.read_mask & ((1 << dw) - 1):X}"
        off_lit = f"APB_ADDR_W'('h{r.offset:X})"
        reg_decls.append(f"  logic [APB_DATA_W-1:0] {rname};")
        rst_assigns.append(f"      {rname} <= {rv_hex};")

        if r.access == "RW" and r.write_mask:
            wr_cases.append(f"          {off_lit}: {rname} <= ({rname} & ~{wm_hex}) | (pwdata & {wm_hex});")
        elif r.access == "WO" and r.write_mask:
            wr_cases.append(f"          {off_lit}: {rname} <= ({rname} & ~{wm_hex}) | (pwdata & {wm_hex});")
        elif r.access == "W1C":
            wr_cases.append(f"          {off_lit}: {rname} <= {rname} & ~(pwdata & {wm_hex});")
        elif r.access == "W1S":
            wr_cases.append(f"          {off_lit}: {rname} <= {rname} | (pwdata & {wm_hex});")
        else:
            wr_cases.append(f"          {off_lit}: ; // {r.access} immutable")

        if r.access == "WO":
            rd_cases.append(f"        {off_lit}: prdata = '0;")
        else:
            rd_cases.append(f"        {off_lit}: prdata = {rname} & {rm_hex};")
        if r.access == "RC":
            rc_clears.append(f"          {off_lit}: {rname} <= '0;")

    ill_checks = " || ".join(f"(paddr == APB_ADDR_W'('h{ill.offset:X}))" for ill in ills) or "1'b0"
    reg_decl_s = "\n".join(reg_decls) if reg_decls else "  logic [APB_DATA_W-1:0] reg_dummy;"
    rst_s = "\n".join(rst_assigns) if rst_assigns else "      reg_dummy <= '0;"
    wr_s = "\n".join(wr_cases) if wr_cases else "          default: ;"
    rd_s = "\n".join(rd_cases) if rd_cases else "        default: prdata = '0;"
    rc_block = ""
    if rc_clears:
        rc_s = "\n".join(rc_clears)
        rc_block = f"""
      if (apb_fire && !pwrite && !is_illegal) begin
        case (paddr)
{rc_s}
          default: ;
        endcase
      end"""

    return f"""`timescale 1ns/1ps
// Auto-generated behavioral APB slave responder for dual-side bridge verification (zero WIDTHEXPAND).
module {b.module_name}_apb_slave_model #(
  parameter int APB_ADDR_W  = {aw},
  parameter int APB_DATA_W  = {dw},
  parameter int WAIT_CYCLES = {wait_c}
) (
  input  logic                  clk,
  input  logic                  rst_n,
  input  logic                  psel,
  input  logic                  penable,
  input  logic                  pwrite,
  input  logic [APB_ADDR_W-1:0] paddr,
  input  logic [APB_DATA_W-1:0] pwdata,
  output logic                  pready,
  output logic [APB_DATA_W-1:0] prdata,
  output logic                  pslverr
);
{reg_decl_s}
  int unsigned wait_cnt;
  logic is_illegal;
  logic apb_fire;

  assign is_illegal = {ill_checks};
  assign pready     = (psel && penable) ? (wait_cnt >= WAIT_CYCLES) : 1'b0;
  assign pslverr    = (psel && penable && pready) ? is_illegal : 1'b0;
  assign apb_fire   = psel && penable && pready;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
{rst_s}
      wait_cnt <= 0;
    end else begin
      if (psel && penable) begin
        if (wait_cnt < WAIT_CYCLES)
          wait_cnt <= wait_cnt + 1;
        else
          wait_cnt <= 0;
      end else begin
        wait_cnt <= 0;
      end
      if (apb_fire && pwrite && !is_illegal) begin
        case (paddr)
{wr_s}
          default: ;
        endcase
      end{rc_block}
    end
  end

  always_comb begin
    prdata = '0;
    if (psel && !pwrite && !is_illegal) begin
      case (paddr)
{rd_s}
        default: prdata = '0;
      endcase
    end
  end
endmodule
"""


def _emit_wrap(u: CompiledUnitIR) -> Tuple[str, List[str]]:
    b, ax = u.boundary, u.boundary.axil
    pm = ax.port_map
    clk_p, rst_p = b.clock.port, b.reset.port
    rst_n_expr = rst_p if b.reset.active_low else f"~{rst_p}"
    dual_apb = _has_dual_apb_master(u)

    params = " #(\n" + ",\n".join(f"    .{k}({v})" for k, v in b.parameters.items()) + "\n  )" if b.parameters else ""
    conns = [
        f"    .{clk_p}({clk_p})",
        f"    .{rst_p}({rst_p})",
    ] + [f"    .{pm[s]}(s_axil_{s})" for s in REQUIRED_AXIL_SIGNALS if s in pm]
    conns += [f"    .{pm[s]}(s_axil_{s})" for s in OPTIONAL_AXIL_SIGNALS if s in pm]

    obs_decls: List[str] = []
    unresolved_obs: List[str] = []
    # A port already wired through clock/reset/port_map must never be connected twice.
    connected = {clk_p, rst_p} | set(pm.values())
    apb_pm = b.apb.port_map if b.apb is not None else {}
    apb_port_names = set(apb_pm.values())

    for o in b.out_of_scope_ports:
        if o.port in connected or o.port in apb_port_names:
            continue
        connected.add(o.port)
        if o.direction == "input":
            conns.append(f"    .{o.port}({o.tie_off})")
        elif o.width and o.width > 0:
            w = f"[{o.width - 1}:0] " if o.width > 1 else ""
            obs_decls.append(f"  logic {w}obs_{o.port};")
            conns.append(f"    .{o.port}(obs_{o.port})")
        else:
            # width<=0 = 「位宽未能解析」（typedef/interface 类型的端口）。
            # 此时**不连接**：任何猜测都不对 ——
            #   * 声明成 1 位 → 对 2 位 enum 端口产生 WIDTHTRUNC；
            #   * 声明成 64 位 → 对 2 位端口同样 WIDTHTRUNC（实测）。
            # Verilator 默认 warning-as-error，任一猜测都会让构建失败。
            # 声明一个同名变量但不接入 DUT 更糟（PINMISSING 又被触发，而
            # 模板已注入 lint_off 掩盖，反而留下未驱动信号）。
            # 正确做法：用**显式空连接** `.port()` —— Verilator 对空连接不产生
            # 任何位宽/缺失告警（实测 count=0），而完全省略该 pin 会触发
            # PINMISSING（同样是默认 error）。同时记录到 unresolved_obs，由
            # diagnostics 告知调用方该端口未被观察。
            conns.append(f"    .{o.port}()")
            unresolved_obs.append(o.port)

    apb_inst_s = ""
    if dual_apb and b.apb is not None:
        apb = b.apb
        obs_decls.extend([
            f"  localparam int APB_ADDR_W = {apb.addr_width};",
            f"  localparam int APB_DATA_W = {apb.data_width};",
            f"  localparam int APB_STRB_W = {max(1, apb.data_width // 8)};",
            "  logic                  apb_psel;",
            "  logic                  apb_penable;",
            "  logic                  apb_pwrite;",
            "  logic [APB_ADDR_W-1:0] apb_paddr;",
            "  logic [APB_DATA_W-1:0] apb_pwdata;",
            "  logic                  apb_pready;",
            "  logic [APB_DATA_W-1:0] apb_prdata;",
            "  logic                  apb_pslverr;",
        ])
        if "pstrb" in apb_pm:
            obs_decls.append("  logic [APB_STRB_W-1:0] apb_pstrb;")
        if "pprot" in apb_pm:
            obs_decls.append("  logic [2:0]            apb_pprot;")

        for canon, rport in apb_pm.items():
            if rport in connected:
                continue
            connected.add(rport)
            if canon in REQUIRED_APB_SIGNALS or canon in ("pstrb", "pprot"):
                conns.append(f"    .{rport}(apb_{canon})")
            else:
                obs_decls.append(f"  logic obs_{rport};")
                conns.append(f"    .{rport}(obs_{rport})")

        apb_inst_s = f"""
  {b.module_name}_apb_slave_model #(
    .APB_ADDR_W(APB_ADDR_W),
    .APB_DATA_W(APB_DATA_W),
    .WAIT_CYCLES({max(0, apb.wait_cycles)})
  ) u_apb_slv (
    .clk({clk_p}),
    .rst_n({rst_n_expr}),
    .psel(apb_psel),
    .penable(apb_penable),
    .pwrite(apb_pwrite),
    .paddr(apb_paddr),
    .pwdata(apb_pwdata),
    .pready(apb_pready),
    .prdata(apb_prdata),
    .pslverr(apb_pslverr)
  );
"""
    elif b.apb is not None and apb_pm:
        # Non-master APB ports: declare exact canonical widths so Verilator never triggers WIDTHEXPAND.
        apb = b.apb
        obs_decls.extend([
            f"  localparam int APB_ADDR_W = {apb.addr_width};",
            f"  localparam int APB_DATA_W = {apb.data_width};",
            f"  localparam int APB_STRB_W = {max(1, apb.data_width // 8)};",
        ])
        for canon, rport in apb_pm.items():
            if rport in connected:
                continue
            connected.add(rport)
            w_sym = _APB_CANON_WIDTH.get(canon, "1")
            if canon in ("pready", "prdata", "pslverr"):
                w_decl = "" if w_sym == "1" else f"[{w_sym}-1:0] "
                obs_decls.append(f"  logic {w_decl}obs_{rport};")
                conns.append(f"    .{rport}(obs_{rport})")
            else:
                tie = "1'b0" if w_sym == "1" else f"{{{w_sym}{{1'b0}}}}"
                conns.append(f"    .{rport}({tie})")

    obs_s = "\n".join(obs_decls) + ("\n\n" if obs_decls else "")
    # 波形落盘路径：优先 WAVE_FILE（若外部 export 了就用），否则模块名兜底。
    # 注意：环境变量会被**原文插进生成的 SV 字符串字面量** `$dumpfile("...")`。
    # 含 `"` 或 `\` 的路径（Windows 路径 `C:\tmp\w.vcd` 就是典型）会生成
    # 语法错误/转义错误的 SV，而工具已报 ok=True。这里转义成合法的 SV 字符串。
    _raw_wave = os.environ.get("WAVE_FILE") or f"{b.module_name}_axil_wrap.vcd"
    wave_file = _raw_wave.replace("\\", "/").replace('"', "")
    conn_s = ",\n".join(conns)
    _wrap_src = f"""`timescale 1ns/1ps
module {b.module_name}_axil_wrap #(parameter int ADDR_W={ax.addr_width}, DATA_W={ax.data_width}, STRB_W={ax.strb_width}) (
  input logic {clk_p}, input logic {rst_p},
  input logic [ADDR_W-1:0] s_axil_awaddr, input logic [2:0] s_axil_awprot, input logic s_axil_awvalid, output logic s_axil_awready,
  input logic [DATA_W-1:0] s_axil_wdata, input logic [STRB_W-1:0] s_axil_wstrb, input logic s_axil_wvalid, output logic s_axil_wready,
  output logic [1:0] s_axil_bresp, output logic s_axil_bvalid, input logic s_axil_bready,
  input logic [ADDR_W-1:0] s_axil_araddr, input logic [2:0] s_axil_arprot, input logic s_axil_arvalid, output logic s_axil_arready,
  output logic [DATA_W-1:0] s_axil_rdata, output logic [1:0] s_axil_rresp, output logic s_axil_rvalid, input logic s_axil_rready
);
{obs_s}  {b.module_name}{params} u_dut (
{conn_s}
  );{apb_inst_s}
  {b.module_name}_axil_sva_checker #(.ADDR_W(ADDR_W), .DATA_W(DATA_W), .STRB_W(STRB_W), .MAX_RESP_CYCLES({u.test_plan.protocol_rules.max_resp_cycles})) u_chk (
    .clk({clk_p}), .rst_n({rst_n_expr}),
    .awaddr(s_axil_awaddr), .awvalid(s_axil_awvalid), .awready(s_axil_awready),
    .wdata(s_axil_wdata), .wstrb(s_axil_wstrb), .wvalid(s_axil_wvalid), .wready(s_axil_wready),
    .bresp(s_axil_bresp), .bvalid(s_axil_bvalid), .bready(s_axil_bready),
    .araddr(s_axil_araddr), .arvalid(s_axil_arvalid), .arready(s_axil_arready),
    .rdata(s_axil_rdata), .rresp(s_axil_rresp), .rvalid(s_axil_rvalid), .rready(s_axil_rready)
  );
  // ---- waveform dump (optional) ----
  // 与 protocol_tb_emitter 保持一致：用**运行期 plusarg +WAVE** 开关，
  // 不用编译期 `ifdef —— `ifdef 必须有人 define 才生效，而没有任何调用方
  // 会 define，等于**静默不生效**（实测踩坑）。这里 $value$plusargs 读
  // +WAVE / +WAVE_FILE，verilator 同时要 --trace 编译（缺 --trace 只打一条
  // -Info 就静默忽略 $dumpvars，仿真 PASS 但无波形）。
  string wave_path;
  initial begin
    if ($test$plusargs("WAVE")) begin
      if ($value$plusargs("WAVE_FILE=%s", wave_path)) begin
        $dumpfile(wave_path);
      end else begin
        $dumpfile("{wave_file}");
      end
      $dumpvars(0, {b.module_name}_axil_wrap);
    end
  end
endmodule
"""
    return _wrap_src, unresolved_obs


def _emit_sva(u: CompiledUnitIR) -> str:
    b, ax, pr = u.boundary, u.boundary.axil, u.test_plan.protocol_rules
    return f"""`timescale 1ns/1ps
module {b.module_name}_axil_sva_checker #(parameter int ADDR_W={ax.addr_width}, DATA_W={ax.data_width}, STRB_W={ax.strb_width}, MAX_RESP_CYCLES={pr.max_resp_cycles}) (
  input logic clk, input logic rst_n,
  input logic [ADDR_W-1:0] awaddr, input logic awvalid, input logic awready,
  input logic [DATA_W-1:0] wdata, input logic [STRB_W-1:0] wstrb, input logic wvalid, input logic wready,
  input logic [1:0] bresp, input logic bvalid, input logic bready,
  input logic [ADDR_W-1:0] araddr, input logic arvalid, input logic arready,
  input logic [DATA_W-1:0] rdata, input logic [1:0] rresp, input logic rvalid, input logic rready
);
  logic prev_awvalid, prev_awready, prev_wvalid, prev_wready, prev_arvalid, prev_arready, prev_bvalid, prev_bready, prev_rvalid, prev_rready;
  int unsigned wr_cnt, rd_cnt;
  logic wr_pend, rd_pend;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      {{prev_awvalid, prev_awready, prev_wvalid, prev_wready, prev_arvalid, prev_arready,
        prev_bvalid, prev_bready, prev_rvalid, prev_rready, wr_pend, rd_pend}} <= '0;
      wr_cnt <= 0; rd_cnt <= 0;
      assert (!bvalid && !rvalid) else $error("[RULE:P_002] Response valid high during reset");
    end else begin
      if (prev_awvalid && !prev_awready) assert (awvalid) else $error("[RULE:P_001] AWVALID dropped");
      if (prev_wvalid  && !prev_wready)  assert (wvalid)  else $error("[RULE:P_001] WVALID dropped");
      if (prev_arvalid && !prev_arready) assert (arvalid) else $error("[RULE:P_001] ARVALID dropped");
      if (prev_bvalid  && !prev_bready)  assert (bvalid)  else $error("[RULE:P_001] BVALID dropped");
      if (prev_rvalid  && !prev_rready)  assert (rvalid)  else $error("[RULE:P_001] RVALID dropped");
      prev_awvalid <= awvalid; prev_awready <= awready; prev_wvalid <= wvalid; prev_wready <= wready;
      prev_arvalid <= arvalid; prev_arready <= arready; prev_bvalid <= bvalid; prev_bready <= bready;
      prev_rvalid  <= rvalid;  prev_rready  <= rready;
      if (awvalid && awready) begin wr_pend <= 1'b1; wr_cnt <= 0; end
      else if (bvalid && bready) begin wr_pend <= 1'b0; wr_cnt <= 0; end
      else if (wr_pend) begin wr_cnt <= wr_cnt + 1; assert (wr_cnt < MAX_RESP_CYCLES) else $error("[RULE:P_003] BVALID timeout"); end
      if (arvalid && arready) begin rd_pend <= 1'b1; rd_cnt <= 0; end
      else if (rvalid && rready) begin rd_pend <= 1'b0; rd_cnt <= 0; end
      else if (rd_pend) begin rd_cnt <= rd_cnt + 1; assert (rd_cnt < MAX_RESP_CYCLES) else $error("[RULE:P_003] RVALID timeout"); end
    end
  end

  // 心跳：证明 SVA checker **确实被 bound 且正在监控**。
  // 旧实现只有 `else $error(...)`——通过时零输出，于是 normalize_sim_result
  // 收到「零 SVA 行」时无法区分「全部通过」和「checker 根本没跑 / bind 失败」，
  // 两者都归一化成 NO_RESULTS + 0 checks。周期性打印一行探针，让下游能确认
  // 断言引擎在场且无违例（心跳存在但无 [RULE:...] 行 = 通过）。
  int unsigned sva_hb_cnt;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      sva_hb_cnt <= 0;          // 复位清零（避免 PROCASSINIT：声明初值 + 过程赋值）
    end else begin
      sva_hb_cnt <= sva_hb_cnt + 1;
      if (sva_hb_cnt % 100 == 99) $display("[SVA:HBEAT] rule=P_000 monitored_cycles=%0d status=ACTIVE", sva_hb_cnt + 1);
    end
  end
endmodule
"""


def _emit_bind(u: CompiledUnitIR) -> str:
    b, ax = u.boundary, u.boundary.axil
    pm = ax.port_map
    tgt = b.instance_hierarchy or b.module_name
    rst = b.reset.port if b.reset.active_low else f"~{b.reset.port}"
    wstrb_expr = pm["wstrb"] if "wstrb" in pm else f"{{{ax.strb_width}{{1'b1}}}}"
    return f"""bind {tgt} {b.module_name}_axil_sva_checker #(.ADDR_W({ax.addr_width}), .DATA_W({ax.data_width}), .STRB_W({ax.strb_width}), .MAX_RESP_CYCLES({u.test_plan.protocol_rules.max_resp_cycles})) u_bind_chk (
  .clk({b.clock.port}), .rst_n({rst}),
  .awaddr({pm['awaddr']}), .awvalid({pm['awvalid']}), .awready({pm['awready']}),
  .wdata({pm['wdata']}), .wstrb({wstrb_expr}), .wvalid({pm['wvalid']}), .wready({pm['wready']}),
  .bresp({pm['bresp']}), .bvalid({pm['bvalid']}), .bready({pm['bready']}),
  .araddr({pm['araddr']}), .arvalid({pm['arvalid']}), .arready({pm['arready']}),
  .rdata({pm['rdata']}), .rresp({pm['rresp']}), .rvalid({pm['rvalid']}), .rready({pm['rready']})
);
"""


def _emit_cocotb(u: CompiledUnitIR) -> str:
    b, ax, tp = u.boundary, u.boundary.axil, u.test_plan
    # 需要同时满足两个约束：
    #   (1) 内容要能安全嵌进生成的 Python 源码 —— 契约描述里可能有 `"""` 或结尾
    #       反斜杠，用 `r"""..."""` 会 SyntaxError；
    #   (2) 嵌进去的东西必须是**合法 JSON** —— 生成代码是 `json.loads(...)`。
    #
    # 上一版只做了 (1)：直接 `repr(list)`，得到的是 Python repr（单引号），
    # `json.loads("[{'rule_id': ...}]")` 直接抛
    # `JSONDecodeError: Expecting property name enclosed in double quotes` ——
    # 只要 spec 里有任何一个寄存器，生成的 cocotb 测试一导入就崩，而工具报 ok=True。
    #
    # 正确做法：**先 json.dumps 得到合法 JSON，再用 repr() 转义成 Python 字符串
    # 字面量**。repr 只负责"安全嵌入"，JSON 合法性由 json.dumps 保证。
    regs = repr(json.dumps([asdict(r) for r in tp.register_rules]))
    ills = repr(json.dumps([asdict(i) for i in tp.illegal_addr_rules]))
    rst_assert = 0 if b.reset.active_low else 1
    rst_idle = 1 - rst_assert
    return f'''import json, random, cocotb
from pathlib import Path
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge
from cocotbext.axi import AxiLiteBus, AxiLiteMaster, AxiResp

REGS = json.loads({regs})
ILLS = json.loads({ills})
STRESS = {{"random_backpressure": {tp.stress_profile.random_backpressure}, "iterations": {tp.stress_profile.iterations}, "seed": {tp.stress_profile.seed}}}
REPORT = {{"module": "{b.module_name}", "seed": {tp.stress_profile.seed},
          "completed": False, "checks": []}}

def _rec(rid, cat, ok, detail):
    REPORT["checks"].append({{"rule_id": rid, "category": cat, "status": "PASS" if ok else "FAIL", "detail": detail}})
    Path("test_results_{b.module_name}.json").write_text(json.dumps(REPORT, indent=2), encoding="utf-8")

@cocotb.test()
async def test_axil_rules(dut):
    # Phase 1: startup (power-on reset & settle)
    rng = random.Random(STRESS["seed"])
    cocotb.start_soon(Clock(dut.{b.clock.port}, {round(1000.0 / b.clock.freq_mhz, 3)}, units="ns").start())
    dut.{b.reset.port}.value = {rst_assert}
    for _ in range(4):
        await RisingEdge(dut.{b.clock.port})
    dut.{b.reset.port}.value = {rst_idle}
    for _ in range(2):
        await RisingEdge(dut.{b.clock.port})
    m = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.{b.clock.port}, dut.{b.reset.port}, reset_active_level={not b.reset.active_low})

    # Phase 2: reset value + write/readback (honoring access mode & write_mask)
    for r in REGS:
        acc = r["access"]
        if acc != "WO":
            res = await m.read(r["offset"], {ax.strb_width})
            got = int.from_bytes(res.data, "little") & r["read_mask"]
            exp = r["reset_value"] & r["read_mask"]
            _rec(r["rule_id"], "reset_value", res.resp == AxiResp.OKAY and got == exp, f"got=0x{{got:X}} exp=0x{{exp:X}}")
        if acc == "RW" and r["write_mask"]:
            pat = 0xA5A55A5A & r["write_mask"]
            wres = await m.write(r["offset"], pat.to_bytes({ax.strb_width}, "little"))
            rres = await m.read(r["offset"], {ax.strb_width})
            got = int.from_bytes(rres.data, "little") & r["write_mask"] & r["read_mask"]
            exp = pat & r["read_mask"]
            _rec(r["rule_id"] + "_WR", "rw_write_readback", wres.resp == AxiResp.OKAY and rres.resp == AxiResp.OKAY and got == exp, f"got=0x{{got:X}} exp=0x{{exp:X}}")
        elif acc in ("RO", "RSVD"):
            await m.write(r["offset"], (0xFFFFFFFF & {ax.data_mask}).to_bytes({ax.strb_width}, "little"))
            rres = await m.read(r["offset"], {ax.strb_width})
            got = int.from_bytes(rres.data, "little") & r["read_mask"]
            exp = r["reset_value"] & r["read_mask"]
            _rec(r["rule_id"] + "_RO", "ro_immutable", rres.resp == AxiResp.OKAY and got == exp, f"got=0x{{got:X}} exp=0x{{exp:X}}")

    # Phase 3: illegal address checks
    for ill in ILLS:
        res = await m.read(ill["offset"], {ax.strb_width})
        _rec(ill["rule_id"], "illegal_addr", res.resp.name == ill["expected_resp"], f"got={{res.resp.name}} exp={{ill['expected_resp']}}")

    # Phase 4: stress iterations with optional random idle gaps
    rw_regs = [r for r in REGS if r["access"] == "RW" and r["write_mask"]]
    for it in range(min(STRESS["iterations"], 64) if rw_regs else 0):
        r = rng.choice(rw_regs)
        pat = rng.getrandbits({ax.data_width}) & r["write_mask"]
        await m.write(r["offset"], pat.to_bytes({ax.strb_width}, "little"))
        if STRESS["random_backpressure"]:
            for _ in range(rng.randint(0, 2)):
                await RisingEdge(dut.{b.clock.port})
        rres = await m.read(r["offset"], {ax.strb_width})
        got = int.from_bytes(rres.data, "little") & r["write_mask"] & r["read_mask"]
        if got != (pat & r["read_mask"]):
            _rec(f"STRESS_{{it}}", "stress_rw", False, f"reg={{r['name']}} got=0x{{got:X}} exp=0x{{pat & r['read_mask']:X}}")
            break
    else:
        if rw_regs and STRESS["iterations"] > 0:
            _rec("STRESS_SUMMARY", "stress_rw", True, f"completed={{min(STRESS['iterations'], 64)}}")

    # Phase 5: drain & finalize
    for _ in range(3):
        await RisingEdge(dut.{b.clock.port})
    # 完成标记：只有 5 个阶段全部跑完才写 completed=True。
    # 旧实现每条 check 落盘一次却无「已跑完」信号——若测试中途崩溃（异常/
    # 超时/await 卡死），留下的 JSON 只含前几条 PASS，normalize_sim_result
    # 会把这份**残缺**结果判成 PASS。完成标记让下游区分「跑完」与「崩了」。
    REPORT["completed"] = True
    Path("test_results_{b.module_name}.json").write_text(json.dumps(REPORT, indent=2), encoding="utf-8")
'''


def tool_validate_contract(spec_path: str, rtl_file: Optional[str] = None) -> Dict[str, Any]:
    sp = Path(spec_path)
    if not sp.is_file():
        if not str(spec_path or "").strip():
            return err_result(
                "validate_contract",
                "spec_path is empty: provide the path to the register-map "
                "contract (YAML/JSON).",
                diagnostics=[{"severity": "ERROR", "code": "E007", "path": "spec_path",
                              "message": "spec_path is empty."}],
            )
        return err_result(
            "validate_contract",
            f"Spec file not found: {spec_path}",
            diagnostics=[{"severity": "ERROR", "code": "E007", "path": spec_path,
                          "message": "spec_path does not exist or is not a file."}],
        )
    unit, diags = build_and_validate_ir(load_raw_spec(sp), Path(rtl_file) if rtl_file else None)
    dd = [asdict(d) for d in diags]
    if unit is None:
        return err_result("validate_contract", "Semantic validation failed.", diagnostics=dd)
    return ok_result(
        "validate_contract",
        {
            "module": unit.boundary.module_name,
            "rtl_cross_checked": bool(rtl_file),
            "has_apb": unit.boundary.apb is not None,
            "register_count": len(unit.test_plan.register_rules),
        },
        diagnostics=dd,
    )


def _emit_cocotb_makefile(module: str, rtl_entries: str) -> str:
    """生成契约路径 cocotb 测试台的 Makefile。

    契约路径只产出 4 个源文件、没有运行入口；多协议路径（protocol_tb_emitter）
    会生成可直接 `bash` 的 run_*.sh，这里补齐同等的可运行性。

    cocotb 2.x 有 4 个反直觉的值（全部实测踩过，Verilator 5.054 + cocotb 2.1.0）：
      * ``TOPLEVEL_LANG`` 必须是 ``verilog``，写成 ``verilator`` 会**静默跳过**
        仿真并仍报 ``TESTS=1``（rc=0），极难发现；
      * 默认 simulator 是 icarus，必须显式 ``SIM=verilator``；
      * ``cocotb-config`` 在 cocotb 2.x 属于 ``cocotb_tools`` 包，不在 ``cocotb``；
      * 波形要用 ``VERILATOR_TRACE=1``（不是 ``VERILATOR_EXTRA_ARGS=--trace``），
        且 Verilator 必须 >= 5.036（系统 5.020 会被 ``$(error)`` 拦住）。

    wrapper 里的 ``$dumpvars`` 由运行期 ``+WAVE`` plusarg 门控，所以这里固定传
    ``COCOTB_PLUSARGS=+WAVE``，否则 ``--trace`` 编了也拿不到波形（又一个实测坑）。
    注意 cocotb 2.x 里 ``PLUSARGS`` 已弃用（改用 ``COCOTB_PLUSARGS``）。
    """
    return f"""# 契约路径 cocotb 测试台 —— 由 fpga_toolbox emit_testbench 生成
# 运行：make SIM=verilator
# 波形：make SIM=verilator VERILATOR_TRACE=1   （wrapper 的 $dumpvars 由 +WAVE 触发）
#
# 依赖：pip install cocotb cocotbext-axi
#       Verilator >= 5.036（系统自带 5.020 会被 cocotb $(error) 拦住；
#       指向自建版本：make VERILATOR_BIN_DIR=/path/to/verilator/bin）

TOPLEVEL_LANG = verilog
SIM ?= verilator
MODULE = test_{module}_axil
TOPLEVEL = {module}_axil_wrap
VERILOG_SOURCES = {module}_axil_wrap.sv {module}_axil_sva_checker.sv {module}_axil_bind.sv \\
  {rtl_entries if rtl_entries else "$(error no RTL: regenerate with --rtl-file)"}
COMPILE_ARGS += --timescale 1ns/1ps
# RTL 的 `include 依赖：inc 目录存在时加 -I，否则编译报
# "Cannot find include file: 'defs.svh'"（实测踩坑 —— make_project 生成的
# RTL 首行就是 `include "defs.svh"，inc 在 RTL 同级目录）。
INCDIR ?= inc
ifneq ($(wildcard $(INCDIR)),)
COMPILE_ARGS += -I$(INCDIR)
endif
# +WAVE 触发 wrapper 里的 $dumpvars（不加则 --trace 编了也拿不到波形）
COCOTB_PLUSARGS = +WAVE
# cocotb 依赖前置检查：无 cocotb 时给出明确安装指引，而不是让
# $(shell cocotb-config --makefiles) 展开成空串 → include /Makefile.sim
# → "No such file or directory" + "No rule to make target"（实测 rc=2，
# 用户完全不知道该 pip install cocotb）。cocotb-config 属 cocotb_tools。
COCOTB_CONFIG := $(shell command -v cocotb-config 2>/dev/null)
ifeq ($(COCOTB_CONFIG),)
$(error cocotb not found: install it with 'pip install cocotb cocotbext-axi' (needs cocotb >= 2.0). \
  cocotb-config must be on PATH — it ships with the cocotb package.)
endif
# 生成的测试台 `from cocotbext.axi import ...` 依赖 cocotbext-axi。只检查
# cocotb 本体不够：缺 cocotbext 时 make 能起 cocotb、却在 Python import 阶段
# 报 `ModuleNotFoundError: No module named 'cocotbext'`，用户完全不知道该装
# 哪个包（实测确认）。提前显式检查，把可操作的 pip 命令直接给出来。
COCOTBEXT_AXI := $(shell $(COCOTB_CONFIG) --python 2>/dev/null | head -1 >/dev/null && python3 -c "import cocotbext.axi" 2>/dev/null && echo ok)
ifeq ($(COCOTBEXT_AXI),)
$(error cocotbext-axi not found: the generated testbench imports cocotbext.axi. \
  install it with 'pip install cocotbext-axi'.)
endif
include $(shell $(COCOTB_CONFIG) --makefiles)/Makefile.sim
"""


def tool_emit_testbench(
    spec_path: str = "",
    out_dir: str = "",
    rtl_file: Optional[str] = None,
    protocol: Optional[str] = None,
    backend: str = "verilator",
    filelist: Optional[str] = None,
    staged_rtl_files: Optional[List[str]] = None,
    include_deps: bool = True,
) -> Dict[str, Any]:
    if protocol is not None:
        if not rtl_file:
            return err_result("emit_testbench", "rtl_file is required when protocol is specified.")
        from ..protocol_tb_emitter import emit_protocol_testbench

        return emit_protocol_testbench(
            rtl_file=rtl_file, out_dir=out_dir, protocol=protocol,
            backend=backend, filelist=filelist,
            staged_rtl_files=staged_rtl_files, include_deps=include_deps)
    sp = Path(spec_path)
    if not sp.is_file():
        # 准确归因：用户给了 rtl_file 却没给 protocol 时，本工具**不使用**
        # rtl_file（无 protocol 走契约驱动路径，需要 spec_path）。旧实现直接报
        # `Spec not found: `（spec_path 为空，消息里跟一个空串），调用方既不知道
        # 缺的是哪个参数、也不知道 rtl_file 在此路径下被忽略。
        # 实测：emit_testbench(rtl_file="/nonexistent.sv", out_dir=...) 报
        # "Spec not found: " —— 归因错误（用户根本没传 spec_path）。
        if rtl_file and not spec_path:
            return err_result(
                "emit_testbench",
                f"rtl_file={rtl_file!r} was given but no spec_path and no protocol: "
                "without a protocol this tool is contract-driven and requires "
                "spec_path (a register-map YAML/JSON). Pass either "
                "spec_path=<contract.yaml>, or protocol=<apb|axi4|...> together "
                "with rtl_file to use the protocol-driven path.",
                diagnostics=[{
                    "severity": "ERROR", "code": "E007", "path": "spec_path",
                    "message": ("Missing spec_path: rtl_file alone cannot drive "
                                "testbench emission without a protocol."),
                }],
            )
        if not spec_path:
            return err_result(
                "emit_testbench",
                "Either spec_path (contract-driven) or protocol + rtl_file "
                "(protocol-driven) is required.",
            )
        return err_result(
            "emit_testbench",
            f"Spec file not found: {spec_path}",
            diagnostics=[{"severity": "ERROR", "code": "E007", "path": spec_path,
                          "message": "spec_path does not exist or is not a file."}],
        )
    unit, diags = build_and_validate_ir(load_raw_spec(sp), Path(rtl_file) if rtl_file else None)
    dd = [asdict(d) for d in diags]
    hard_errors = [d for d in dd if str(d.get("severity", "")).upper() == "ERROR"]
    if hard_errors:
        summary = "; ".join(f"{d.get('code')}: {d.get('message')}" for d in hard_errors[:5])
        return err_result("emit_testbench", f"Spec has {len(hard_errors)} error(s): {summary}", diagnostics=dd)
    if unit is None:
        return err_result("emit_testbench", "Compilation failed.", diagnostics=dd)

    if not unit.boundary.axil.port_map:
        # 纯 APB 契约：AXI4-Lite wrapper 路径要求 axil boundary，但契约本身可以只
        # 声明 APB 寄存器文件（apb-regfile-spec/v2）。与其直接拒绝，改路由到已实现、
        # 已实测的原生 APB 测试台生成器（emitters/apb.py + 运行脚本），把死胡同报错
        # 变成可用产物。两个前置条件缺一不可：
        #   * 必须有 apb.port_map（否则没有 APB 信号可驱动）；
        #   * 必须给了 rtl_file —— 原生 APB 模板要连 RTL 真实端口（self_auditor 的
        #     A8 探针用无 rtl_file 的纯寄存器契约，正是用来锁「缺输入必须 fail-fast
        #     且错误指向 axi4_lite/boundary」这条护栏的，不能把它改判成 ok=True）。
        if (unit.boundary.apb is not None and unit.boundary.apb.port_map
                and rtl_file):
            # 局部 import（避免顶层循环 import）；注意：上面 protocol 分支里也有同名
            # 局部 import，故此名字在本函数内是局部的，这里必须自己 import 才能拿到绑定。
            from ..protocol_tb_emitter import emit_protocol_testbench as _emit_proto
            return _emit_proto(rtl_file=rtl_file, out_dir=out_dir, protocol="apb")
        # Wishbone 契约：apb-regfile-spec/v2 声明 bus.protocol: WISHBONE 时，normalize
        # 现在会产出 wishbone boundary（此前误归一化成 PCLK/PSEL 的 APB 端口，实测报
        # "PCLK missing"）。同样路由到已实测的原生 Wishbone 生成器（emitters/wishbone.py）。
        if (unit.boundary.wishbone is not None and unit.boundary.wishbone.port_map
                and rtl_file):
            from ..protocol_tb_emitter import emit_protocol_testbench as _emit_proto
            return _emit_proto(rtl_file=rtl_file, out_dir=out_dir, protocol="wishbone")
        return err_result(
            "emit_testbench",
            "Spec has no AXI4-Lite boundary (boundary.axi4_lite.port_map is empty). "
            "emit_testbench generates an AXI4-Lite wrapper; provide an axi4_lite "
            "boundary, or generate one via `extract_interfaces --emit-draft-yaml`.",
            diagnostics=dd,
        )

    # out_dir 为空时 Path("") 解析成当前工作目录，会把 4 个产物直接写进调用方的
    # cwd（实测：不传 out_dir 时在 /tmp/dircwd 里凭空出现 dev_axil_wrap.sv 等），
    # 且返回 ok=True。schema 虽把 out_dir 标为 required，但 call_tool 不校验
    # required，所以必须在函数内 fail-fast。
    if not str(out_dir).strip():
        return err_result(
            "emit_testbench",
            "out_dir is required: refusing to write generated artifacts into the "
            "current working directory. Pass an explicit output directory.",
            diagnostics=dd,
        )
    od = Path(out_dir)
    od.mkdir(parents=True, exist_ok=True)
    mod = unit.boundary.module_name
    # 纵深防御：validator 的 E016 已在契约层拒绝非 SV 标识符的 module_name
    # （它会被拼进产物文件名与 cocotb Makefile —— `../` 越界写、`$(shell ...)`
    # 命令注入）。但 build_and_validate_ir 也可能被直接调用（测试/内部复用），
    # 这里按同一口径再核一次，且在**写任何产物之前**返回结构化错误，而不是让
    # pathlib 抛裸的 FileNotFoundError（实测 `../x` 时那句
    # "No such file or directory: .../test_../x_axil.py" 完全没指向真因）。
    if not _MODULE_NAME_RE.match(str(mod)):
        return err_result(
            "emit_testbench",
            f"Refusing to emit artifacts for module_name {mod!r}: it must be a "
            "SystemVerilog identifier ([A-Za-z_][A-Za-z0-9_$]*). The name becomes part "
            "of every artifact filename and of the generated cocotb Makefile, so "
            "path separators, '..', spaces and shell/Make metacharacters are unsafe.",
            diagnostics=dd,
        )
    artifacts = {
        "unit_isolation_wrapper": str((od / f"{mod}_axil_wrap.sv").resolve()),
        "sva_protocol_checker": str((od / f"{mod}_axil_sva_checker.sv").resolve()),
        "in_situ_bind_file": str((od / f"{mod}_axil_bind.sv").resolve()),
        "cocotb_testbench": str((od / f"test_{mod}_axil.py").resolve()),
    }
    dual_apb = _has_dual_apb_master(unit)
    # 注意：apb_slave_model 的**文件名**在此登记进 artifacts（供下方同名冲突检测
    # 覆盖），但**写盘**推迟到冲突检测全部通过之后 —— 否则校验失败时
    # apb_slave_model.sv 已落盘，out_dir 被污染（残留文件）。
    if dual_apb:
        apb_model_path = str((od / f"{mod}_apb_slave_model.sv").resolve())
        artifacts["apb_slave_model"] = apb_model_path

    # 冲突检测必须**在写任何产物之前**：RTL 文件名若与任一生成产物同名，复制
    # 进 out_dir 会覆盖刚生成的 wrapper/checker/bind —— 产物被销毁而返回 ok=True
    # （实测：--rtl-file .../reg_slave_axil_wrap.sv 时 wrapper 被原始 RTL 覆盖，
    # dumpvars 2→0）。旧实现把检测放在写文件之后，届时 wrapper 已生成，只能
    # 拦住 RTL 复制却拦不住"产物已写入"，out_dir 仍被污染。
    # 注意比较 artifacts **value 的文件名**，不是 key（key 是别名，比不中）。
    if rtl_file:
        _rtl_name = Path(rtl_file).name
        # RTL 文件名会被写进 Makefile 的 VERILOG_SOURCES。若含 make 元字符
        # （$、空格、引号、; 等），会破坏 Makefile 语法甚至命令注入 —— 与
        # eda_campaign 的 SSH/SCP 参数注入同类（changelog 21，那里用白名单）。
        # 实测：RTL 名含 $(...) 时 make 报 "No rule to make target 'd+chr(116)...'"
        # 并停止，行为不可预测。SV 源文件名实际只会是 [A-Za-z0-9_.-]。
        # 用 \Z 而非 $：Python 的 $ 在字符串末尾换行前也匹配，"dut.sv\n" 会被
        # 放行 —— 换行写进 Makefile 的 VERILOG_SOURCES 破坏语法。\Z 严格匹配到
        # 字符串真正末尾。
        if not re.match(r"[A-Za-z0-9_.\-]+\Z", _rtl_name):
            return err_result(
                "emit_testbench",
                f"--rtl-file {_rtl_name!r}: filename contains characters that would "
                "corrupt the generated Makefile (make metacharacters like $, spaces, "
                "quotes, semicolons). Allowed: [A-Za-z0-9_.-]. Rename the RTL file.",
                diagnostics=dd,
            )
        # 产物名 + Makefile 本身都是不能被 RTL 覆盖的。漏了 Makefile 会导致：
        # RTL 复制为 out_dir/Makefile，随后 Makefile 模板再写同一路径把 RTL
        # 内容覆盖掉 —— RTL 丢失且 VERILOG_SOURCES 引用一个含模板的文件
        # （实测：--rtl-file .../Makefile 时 module dut 内容 0 命中）。
        _reserved = [Path(a).name for a in artifacts.values()] + ["Makefile"]
        _collisions = [n for n in _reserved if n == _rtl_name]
        if _collisions:
            return err_result(
                "emit_testbench",
                f"--rtl-file {_rtl_name!r} has the same name as a generated artifact "
                f"({', '.join(_collisions)}); copying it into "
                f"{od} would overwrite the generated wrapper. Rename the RTL file or "
                "choose a different --out-dir.",
                diagnostics=dd,
            )

    _wrap_src, _unresolved_obs = _emit_wrap(unit)
    Path(artifacts["unit_isolation_wrapper"]).write_text(_wrap_src, encoding="utf-8")
    Path(artifacts["sva_protocol_checker"]).write_text(_emit_sva(unit), encoding="utf-8")
    Path(artifacts["in_situ_bind_file"]).write_text(_emit_bind(unit), encoding="utf-8")
    # apb_slave_model 在冲突检测之后才落盘（登记在 artifacts 但上文不写），
    # 保证校验失败时 out_dir 不残留此文件。
    if dual_apb:
        Path(artifacts["apb_slave_model"]).write_text(
            _emit_apb_slave_model(unit), encoding="utf-8")
    Path(artifacts["cocotb_testbench"]).write_text(_emit_cocotb(unit), encoding="utf-8")

    # 契约路径只有 4 个源文件、没有运行入口。多协议路径（protocol_tb_emitter）
    # 会生成可直接 `bash` 的 run_*.sh，而这里用户拿到产物后得自己手写 cocotb
    # Makefile —— 且 cocotb 2.x 有 4 个反直觉的值（实测踩坑：TOPLEVEL_LANG 必须是
    # verilog 而非 verilator 否则静默跳过、默认 simulator 是 icarus、
    # cocotb-config 属 cocotb_tools、需 Verilator>=5.036 且用 VERILATOR_TRACE=1
    # 才会加 --trace）。生成一个可直接 `make` 的 Makefile，缺依赖时把要装什么
    # 说清楚。
    mk_path = od / "Makefile"
    # Makefile 需要真实 RTL 文件名（相对路径 → 只取文件名，并复制进 out_dir
    # 让产物自包含；否则 cocotb 在 out_dir 里找不到 RTL）。
    # 注意：与生成产物的同名冲突已在**写产物之前** fail-fast（见上方冲突检测）。
    rtl_entries = ""
    if rtl_file:
        rtl_src = Path(rtl_file)
        if rtl_src.is_file():
            # 按字节复制而不是 read_text/write_text：RTL 可能是 GBK/Shift-JIS/
            # latin-1 编码（工业界注释很常见），utf-8 解码会抛未捕获的
            # UnicodeDecodeError 直接冒泡（实测：ok=false + 一句原始异常，
            # 完全没指向编码问题）。按字节复制保留原始编码，交由解析器容错。
            (od / rtl_src.name).write_bytes(rtl_src.read_bytes())
            rtl_entries = rtl_src.name
            # RTL 依赖的 inc/ 目录一并复制（RTL 常含 `include "xxx.svh"`，
            # 实测 make_project 生成的 RTL 首行就是 `include "defs.svh"）。
            # 不复制则 cocotb 编译报 "Cannot find include file"。
            # inc 可能在 RTL 同级、RTL 父目录、或项目根（实测三种布局都见过，
            # 旧实现只查 RTL 同级 → 漏掉项目根布局，复现 make_project fixture）。
            import shutil

            _inc_dst = (od / "inc").resolve()
            _src_incs = [
                (rtl_src.parent / "inc").resolve(),
                (rtl_src.parent.parent / "inc").resolve(),
                (Path(rtl_file).resolve().parent / "inc").resolve(),
            ]
            # **致命保护**：当 out_dir 恰好是 RTL 所在目录时，od/"inc" 就是
            # 用户自己的源码 inc/ 目录。旧实现无条件 `shutil.rmtree(_inc_dst)`
            # 再 copytree —— 实测 `--out-dir <rtl 目录> --rtl-file <rtl>` 会把用户
            # 的 inc/defs.svh **永久删除**（工具还报 ok=True）。这是毁数据，不是
            # 输出瑕疵，必须先判"目标与任一源是同一路径"并完全跳过该步骤。
            _same_as_src = any(_inc_dst == _src for _src in _src_incs)
            if _same_as_src:
                # 源即目标：无需复制（本来就在原地），更不能先删。
                pass
            else:
                if _inc_dst.exists():
                    shutil.rmtree(_inc_dst)
                for _cand in _src_incs:
                    if _cand.is_dir():
                        # copytree 目标是 od/"inc"；用已存在的 od 确保父目录在
                        shutil.copytree(_cand, od / "inc")
                        break
    mk_path.write_text(_emit_cocotb_makefile(mod, rtl_entries), encoding="utf-8")
    artifacts["makefile"] = str(mk_path.resolve())

    # 位宽未能解析的输出端口（typedef / interface 类型）被有意**跳过连接**：
    # 任何猜测位宽都会触发 WIDTHTRUNC（Verilator 默认 warning-as-error，直接
    # 构建失败）。跳过是安全的，但必须让调用方知道 wrapper 里没有观察这些
    # 信号，否则"生成成功"会被误读成"所有端口都接好了"。
    for _port in _unresolved_obs:
        dd.append({
            "severity": "WARNING",
            "code": "W054",
            "path": f"wrapper[{_port}]",
            "message": (
                f"output port '{_port}' has an unresolved width (typedef/interface "
                "type); it was left unconnected in the generated wrapper. Add an "
                "explicit bit width in the RTL (e.g. use a logic vector) if the "
                "testbench needs to observe it."
            ),
        })
    return ok_result(
        "emit_testbench",
        {
            "module": mod,
            "dual_side": dual_apb,
            "output_dir": str(od.resolve()),
            "artifacts": artifacts,
            "unconnected_observation_ports": list(_unresolved_obs),
        },
        diagnostics=dd,
    )


if __name__ == "__main__":
    import sys

    from ..cli import run_single_tool

    # 传了 --out-dir 才生成测试台，否则只校验契约
    pick = "emit_testbench" if any(a.startswith("--out-dir") or a.startswith("--out_dir") for a in sys.argv[1:]) else "validate_contract"
    sys.exit(run_single_tool(pick))

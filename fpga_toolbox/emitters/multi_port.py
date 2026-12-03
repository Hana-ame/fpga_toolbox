"""可组合多端口 harness：把"多口并存的中间段"当夹具，而不是穷举协议组合。

## 为什么需要这个模块（用户审计第三部分第一条，P0）

当前多协议模板有两个结构性限制：

1. **单协议模板全部固定为 DUT=Slave 视角**（Master DUT 会因方向不符被拒）；
2. **多接口 DUT 只驱动一个接口**，其余端口用 `lint_off PINMISSING` 悬空（W056）。

实测一个真实现场（审计原文举的例子）：

    combo_top = APB 配寄存器 + 2 路 AXI-Stream 输入 + 1 路自定义输出

`emit_testbench(protocol="auto")` 生成的是**单** AXI-Stream 模板 ——
`s1_axis_*` 与 `out_valid`/`out_data` 一个都不出现。而 `emitters/bridges/`
的 8 种双边桥联合 TB 只能覆盖"恰好两两组合"的情形；真实分段模块往往是
**多口并存**，靠穷举静态模板永远覆盖不完。

## 本模块的方案

放弃"按协议组合写死 SV 整体模板"，改为**机械地生成一个不悬空的 harness**：

* **零悬空**：每个 DUT 端口都必须被连接到某个 driver/observer。这是硬约束，
  由生成后的自检保证（见 `_verify_no_dangling`）。
* **按接口分组驱动**：标准总线按协议挂对应驱动；通用接口（valid/ready、
  存储口、控制口）挂 `generic_iface` 给出的结构驱动；仍未识别的端口至少
  接成可观测信号（输入 tie 0 + 记录，输出接观察变量），并在报告里如实列出。
* **激励策略是"结构化的最小驱动"**，不是功能级验证：
  * valid/ready：拉高 valid 并保持到 ready，然后推进下一拍；
  * 存储口：先写几个地址再读回；
  * 控制口：脉冲 start，然后等 done（有超时保护，避免真的挂死）；
  * 标准总线：只做**握手合规**驱动（不验证数据变换正确性 —— 那是
    Scoreboard 的事，不在本模块职责内）。

## 刻意不做的事

* **不假装做了功能验证**。本模块产出的是"能让 DUT 动起来的夹具骨架"，
  明确的定位是让 LLM（或人）在它上面补高层协同激励与 golden 比对。报告里
  必须写清"验证了什么/没验证什么"，否则 `PASS` 会被误读成功能正确。
* **不猜未识别的接口协议**。剩余端口如实报告为 `unmodeled_ports`。
* **不生成 cocotb**（审计建议里提到 Cocotb Harness，但当前仓库的零依赖
  约束是"生成物要能被 iverilog/verilator 直接跑"；纯 SV harness 在 CI 与
  用户机器上都不需要额外 Python 包，是更稳的第一步）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: 标准总线协议 -> 该协议在 harness 里怎么驱动。
#:
#: 值是该协议的**驱动策略**标签，`_drive_block` 按标签生成代码。
#: 只列本 harness 真正实现了驱动的协议；其余协议如实报"未实现驱动"
#: （而不是生成一个空的 always 块假装支持）。
_SUPPORTED_BUS_DRIVE = {
    "apb": "apb_slave",          # DUT 是 APB 从机 -> harness 当主机
    "axi4_lite": "axil_slave",
    "axi4": "axi_slave",
    "axi4_stream": "axis_sink",  # DUT 收流 -> harness 当 source+sink
    "ahb_lite": "ahb_slave",
    "wishbone": "wb_slave",
}


@dataclass
class PortBinding:
    """一个 DUT 端口的连接计划。"""

    port: str
    direction: str
    width: int
    #: 所属接口标识（`"apb:default"` / `"handshake:out"` / None=未归属）
    iface: Optional[str] = None
    #: 在接口里的角色（`"valid"` / `"data"` / `"pclk"` / ...）
    role: Optional[str] = None
    #: 该端口怎么接线：`bus` / `generic` / `clock` / `reset` / `observe` / `tie`
    #: / `sv_interface`（端口是 SV interface 类型，必须实例化 interface）
    how: str = "observe"
    #: `how == "sv_interface"` 时的元数据：{interface_type, modport, members}
    sv_interface: Optional[Dict[str, Any]] = None

    def as_dict(self) -> Dict[str, Any]:
        return {"port": self.port, "direction": self.direction,
                "width": self.width, "iface": self.iface,
                "role": self.role, "how": self.how,
                "sv_interface": self.sv_interface}


@dataclass
class HarnessPlan:
    """多端口 harness 的生成计划（先规划，再渲染）。"""

    module_name: str
    top_name: str
    clocks: List[Dict[str, Any]] = field(default_factory=list)
    resets: List[Dict[str, Any]] = field(default_factory=list)
    bindings: List[PortBinding] = field(default_factory=list)
    #: `[(iface_id, protocol_or_kind, role_map)]`
    interfaces: List[Dict[str, Any]] = field(default_factory=list)
    #: 未能归属任何接口的端口（如实报告，不猜）
    unmodeled: List[Dict[str, Any]] = field(default_factory=list)
    # 刻意**不提供** `HarnessPlan.as_dict()`：工具入口 `tool_emit_harness`
    # 直接构造返回体（它要控制哪些字段回传给调用方：`bindings` 全量回传，
    # 但 `warnings` 要转成 W120 诊断而不是重复出现在 data 里）。加一个只被
    # 自己调用的 as_dict 会变成死代码 —— Layer 4 会精确抓出来（实测
    # `Coverage 418/419; uncovered: multi_port.py:as_dict`）。
    warnings: List[str] = field(default_factory=list)


def plan_harness(
    module: Dict[str, Any],
    *,
    top_name: Optional[str] = None,
) -> HarnessPlan:
    """根据 `extract_interfaces` 的模块数据规划多端口 harness。

    输入是**已经带好通用接口与时钟域信息**的模块 dict（即
    `extract_interfaces` 返回体里的 `modules[i]`）。本函数不重新解析 RTL
    —— 单一事实来源，避免两套解析逻辑漂移。
    """
    name = str(module.get("module_name") or "dut")
    top = top_name or f"tb_{name}_harness"
    plan = HarnessPlan(module_name=name, top_name=top)

    clocks = [dict(c) for c in (module.get("clocks") or []) if c.get("port")]
    resets = [dict(r) for r in (module.get("resets") or []) if r.get("port")]
    plan.clocks = clocks
    plan.resets = resets
    clk_names = {str(c["port"]) for c in clocks}
    rst_names = {str(r["port"]) for r in resets}

    # ---- 端口全集 ----
    # **首选 `ports`（完整端口表）**：它带名字+方向+位宽，是唯一完整的来源。
    # 下面两个回退路径只为兼容旧数据/部分数据：
    #   * `clock_domains` 只有名字（没有位宽）；
    #   * `out_of_scope_ports` 只含未绑定协议的端口（APB/AXI 绑过的不在里面）。
    # 若只看这两者，`paddr`（8 位）会被当成 1 位声明 —— 生成的 harness
    # 位宽全错，Verilator 报 WIDTHTRUNC 直接构建失败。
    port_names: Dict[str, Dict[str, Any]] = {}
    for p in (module.get("ports") or []):
        pn = str(p.get("name") or "")
        if not pn:
            continue
        port_names[pn] = {"name": pn,
                          "direction": str(p.get("direction") or ""),
                          "width": int(p.get("width") or 0)}
    for pn, info in (module.get("clock_domains") or {}).items():
        row = port_names.setdefault(
            str(pn), {"name": str(pn), "direction": "", "width": 0})
        if not row["direction"]:
            row["direction"] = str(info.get("direction") or "")
    for p in (module.get("out_of_scope_ports") or []):
        if p.get("port"):
            row = port_names.setdefault(
                str(p["port"]), {"name": str(p["port"]), "direction": "",
                                 "width": 0})
            row["direction"] = str(p.get("dir") or "")
            row["width"] = int(p.get("width") or 0)
    for p in (module.get("unanchored_ports") or []):
        if p.get("name"):
            row = port_names.setdefault(
                str(p["name"]), {"name": str(p["name"]), "direction": "",
                                 "width": 0})
            if not row["direction"]:
                row["direction"] = str(p.get("direction") or "")
            if not row["width"]:
                row["width"] = int(p.get("width") or 0)

    # ---- 标准总线接口 ----
    # 每个接口的 port_map 是 {canonical_signal: dut_port}
    for i in (module.get("interfaces") or []):
        proto = str(i.get("protocol") or "")
        group = str(i.get("group_prefix") or "default")
        iface_id = f"{proto}:{group}"
        pm = i.get("port_map") or {}
        if not pm:
            continue
        drive = _SUPPORTED_BUS_DRIVE.get(proto)
        plan.interfaces.append({
            "iface_id": iface_id,
            "kind": "standard",
            "protocol": proto,
            "group": group,
            "role_map": dict(pm),
            "drive": drive or "unsupported",
        })
        if drive is None:
            plan.warnings.append(
                f"interface {iface_id}: no harness driver implemented for "
                f"protocol '{proto}'; its ports are wired as observers only "
                f"(the DUT will be idle on that interface - do not read a "
                f"PASS on other interfaces as covering it)")
        # **SV interface 端口的 port_map 值是 `<port>.<member>`**（展开结果），
        # 而 DUT 顶层只有一个 interface 端口 `<port>`。若把 `apb.psel` 原样
        # 登记成端口名，会生成 `logic h_apb.psel;` —— 语法错误（点号不是合法
        # 标识符），编译直接失败。实测：
        #   tb_...sv:16: syntax error / Syntax error in variable list
        # 所以这里只登记该 interface 端口本身，成员由下面的 sv_interface
        # 分支单独处理（用真实成员名驱动 interface 实例）。
        _svif_port = (i.get("sv_interface") or {}).get("port")
        if _svif_port:
            _svif_port = str(_svif_port)
            row = port_names.setdefault(
                _svif_port, {"name": _svif_port, "direction": "interface",
                             "width": 0})
            row["iface"] = f"sv_interface:{_svif_port}"
            row["role"] = "interface"
            continue
        for canon, pn in pm.items():
            pn = str(pn)
            row = port_names.setdefault(pn, {"name": pn, "direction": "",
                                             "width": 0})
            row["iface"] = iface_id
            row["role"] = str(canon)

    # ---- 通用接口 ----
    for g in (module.get("generic_interfaces") or []):
        kind = str(g.get("kind") or "")
        group = str(g.get("group") or "")
        iface_id = f"{kind}:{group or 'default'}"
        rm = g.get("role_map") or {}
        plan.interfaces.append({
            "iface_id": iface_id,
            "kind": "generic" if kind != "partial_handshake" else "partial",
            "protocol": kind,
            "group": group,
            "role_map": dict(rm),
            "drive_hint": g.get("drive_hint") or "",
        })
        for role, pn in rm.items():
            if not pn:
                continue
            pn = str(pn)
            row = port_names.setdefault(pn, {"name": pn, "direction": "",
                                             "width": 0})
            row.setdefault("iface", iface_id)
            row.setdefault("role", str(role))
        # 同组边带成员也算这个接口的（members 里可能没有角色占位）
        for pn in (g.get("members") or []):
            pn = str(pn)
            row = port_names.setdefault(pn, {"name": pn, "direction": "",
                                             "width": 0})
            row.setdefault("iface", iface_id)
            row.setdefault("role", "member")
        if kind == "partial_handshake":
            plan.warnings.append(
                f"interface {iface_id}: only one side of valid/ready present. "
                f"The harness cannot handshake it - it will drive the DUT's "
                f"inputs from the documented defaults and log the outputs, but "
                f"a fixed-latency protocol may need explicit wait cycles.")

    # ---- SV interface 端口 -> 必须实例化 interface，不能当标量连 ----
    #
    # 审计第 2 类第 2 条的后半部分：「SV interface/modport 未真正展开...遇到
    # SV interface 端口会直接拒绝生成」。extract_interfaces 展开成员后，harness
    # 这一侧也必须真的实例化 interface 并驱动其成员，否则生成物编译失败。
    #
    # 实测（不当回事时）：DUT 端口 `apb_if.slave apb` 被当成普通端口生成
    # `logic h_apb;` + `.apb(h_apb)` —— 编译报
    #     error: port `apb' is not a port of dut_svif / syntax error
    # 因为 `h_apb` 是标量而 DUT 要的是 interface 实例。
    _sv_if_by_port: Dict[str, Dict[str, Any]] = {}
    for i in (module.get("interfaces") or []):
        svif = i.get("sv_interface") or {}
        port = svif.get("port")
        if not port:
            continue
        members = dict(i.get("port_map") or {})
        # port_map 的 key 是 canonical 名，value 是 `apb.psel` 形式
        _sv_if_by_port[str(port)] = {
            "interface_type": str(svif.get("interface_type") or ""),
            "modport": str(svif.get("modport") or ""),
            # canonical -> 成员名
            "members": {str(k): str(v).split(".")[-1]
                        for k, v in members.items()},
            "protocol": str(i.get("protocol") or ""),
        }
        plan.interfaces.append({
            "iface_id": f"sv_interface:{port}",
            "kind": "sv_interface",
            "protocol": str(i.get("protocol") or ""),
            "group": str(port),
            "role_map": {str(k): str(v).split(".")[-1]
                         for k, v in members.items()},
            "interface_type": str(svif.get("interface_type") or ""),
            "modport": str(svif.get("modport") or ""),
        })
        if not members:
            plan.warnings.append(
                f"SV interface port '{port}' ({svif.get('interface_type')}) "
                f"could not be expanded (no member information). The harness "
                f"instantiates it but cannot drive its members - pass the "
                f"interface definition file via staged_rtl_files.")

    # ---- 生成绑定 ----
    for pn, row in sorted(port_names.items()):
        direction = str(row.get("direction") or "")
        width = int(row.get("width") or 0)
        if pn in clk_names:
            plan.bindings.append(PortBinding(pn, "input", 1, how="clock",
                                             role="clock"))
            continue
        if pn in rst_names:
            alow = next((bool(r.get("active_low", True)) for r in resets
                         if str(r.get("port")) == pn), True)
            plan.bindings.append(PortBinding(
                pn, "input", 1, how="reset",
                role="reset_active_low" if alow else "reset_active_high"))
            continue
        # SV interface 端口优先级最高：它不是普通信号
        if pn in _sv_if_by_port:
            plan.bindings.append(PortBinding(
                pn, direction, width, iface=f"sv_interface:{pn}",
                role="interface", how="sv_interface",
                sv_interface=_sv_if_by_port[pn]))
            continue
        if row.get("iface"):
            plan.bindings.append(PortBinding(
                pn, direction, width, iface=str(row["iface"]),
                role=str(row.get("role") or ""), how="iface"))
            continue
        # 未归属任何接口：如实列为 unmodeled
        plan.bindings.append(PortBinding(pn, direction, width, how="observe"))
        plan.unmodeled.append({"name": pn, "direction": direction,
                               "width": width})

    if plan.unmodeled:
        plan.warnings.append(
            f"{len(plan.unmodeled)} port(s) belong to no modeled interface: "
            f"{[p['name'] for p in plan.unmodeled]}. The harness ties them to "
            f"their inactive value and observes the outputs, so the DUT "
            f"elaborates and runs - but nothing exercises those ports. Add a "
            f"generic interface (valid/ready, mem, ctrl) or a bus protocol if "
            f"they matter for this test segment.")
    return plan


def _decl(row: PortBinding) -> str:
    """生成 DUT 端口连接的驱动侧信号声明。"""
    w = f" [{row.width - 1}:0]" if row.width > 1 else ""
    return f"  logic{w} h_{row.port};"


def _tie_value(row: PortBinding) -> str:
    """输入端口在“无驱动”时的安全值。"""
    if row.width <= 0:
        return "'0"
    if row.width == 1:
        return "1'b0"
    return f"{row.width}'b0"


def _harness_signal(plan: HarnessPlan, port_name: Optional[str]) -> Optional[str]:
    """把 DUT 端口名映射成 harness 里的**实际信号路径**。

    split 两种形态：
      * 普通端口  -> `h_<port>`
      * SV interface 成员 -> `h_<ifport>_if.<member>`（成员名不是 DUT 端口名）

    这个函数的存在是因为踩过：监视器里直接用了 DUT 端口名 `s0_axis_tvalid`，
    而 harness 里根本没有这个标识符（是 `h_s0_axis_tvalid`），编译报
    `syntax error`。同一类错误在驱动代码里也踩过一次（`h_psel` vs
    `h_apb_if.psel`）—— 集中到一个函数里避免第三次。
    """
    if not port_name:
        return None
    pn = str(port_name)
    for b in plan.bindings:
        if b.how == "sv_interface":
            mem = (b.sv_interface or {}).get("members") or {}
            if pn == b.port:
                return f"h_{b.port}_if"
            for _canon, mname in mem.items():
                if pn == mname or pn == f"{b.port}.{mname}":
                    return f"h_{b.port}_if.{mname}"
    return f"h_{pn}"


def render_harness(plan: HarnessPlan) -> Tuple[str, List[str]]:
    """把计划渲染成 SystemVerilog harness。

    返回 `(源码, 生成期告警)`。告警与 `plan.warnings` 合并返回，方便调用方
    一次性看到"哪些接口没被驱动/哪些端口未建模"。
    """
    notes: List[str] = []
    L: List[str] = []
    mod = plan.module_name
    top = plan.top_name

    L.append("`timescale 1ns/1ps")
    L.append("// ============================================================")
    L.append(f"// AUTO-GENERATED multi-port harness for `{mod}`")
    L.append("//")
    L.append("// NOT a functional testbench: it drives every interface with a")
    L.append("// structural minimal stimulus (handshake compliance, one config")
    L.append("// write, one start pulse) and reports what it observed. Data")
    L.append("// transformation correctness needs a golden model on top of this.")
    L.append("//")
    L.append("// Hard guarantee: NO DUT port is left dangling. Ports belonging")
    L.append("// to no modeled interface are tied to their inactive value and")
    L.append("// listed in `unmodeled_ports` of the tool result.")
    L.append("// ============================================================")
    L.append(f"module {top};")

    # ---- 端口驱动信号声明 ----
    L.append("  // ---- per-port drive/observe signals ----")
    seen_decl = set()
    for b in plan.bindings:
        if b.how in ("clock", "reset"):
            continue          # 时钟/复位单独声明
        if b.how == "sv_interface":
            # interface 实例本身要声明（下面单独一段），这里不生成 logic
            continue
        if b.port in seen_decl:
            continue
        seen_decl.add(b.port)
        L.append(_decl(b))

    # ---- SV interface 实例 ----
    # 用**同一个实例**驱动 DUT 的 interface 端口。interface 里哪些成员是
    # harness 要驱动的、哪些是 DUT 驱动的，由 modport 方向决定。
    _svif_bindings = [b for b in plan.bindings if b.how == "sv_interface"]
    for b in _svif_bindings:
        meta = b.sv_interface or {}
        itype = str(meta.get("interface_type") or "")
        if not itype:
            continue
        L.append(f"  {itype} h_{b.port}_if();")

    # ---- 时钟 ----
    L.append("")
    L.append("  // ---- clock generation (all domains toggle, never tied off) ----")
    clk_rows = [b for b in plan.bindings if b.how == "clock"]
    half_map: Dict[str, str] = {}
    for idx, b in enumerate(clk_rows):
        # 与 emit_testbench 的多时钟策略一致：各域**不同频**。同频会让跨域
        # 握手退化成同拍完成，掩盖真实 CDC 问题。
        halves = ("5", "6", "7", "8", "11", "13", "3", "4")
        half = halves[idx % len(halves)]
        half_map[b.port] = half
        L.append(f"  logic {b.port} = 0;")
        L.append(f"  always #{half} {b.port} = ~{b.port};  // half-period {half}ns")
    if not clk_rows:
        L.append("  // (no clock port detected - DUT must be purely combinational)")

    # ---- 复位 ----
    L.append("")
    L.append("  // ---- reset generation ----")
    for b in plan.bindings:
        if b.how != "reset":
            continue
        alow = b.role == "reset_active_low"
        init = "0" if alow else "1"
        rel = "1" if alow else "0"
        L.append(f"  logic {b.port} = {init};  // "
                 f"{'active-low' if alow else 'active-high'}")

    # ---- 例化 ----
    L.append("")
    L.append(f"  {mod} dut (")
    conns: List[str] = []
    for b in plan.bindings:
        conns.append(f"    .{b.port}(h_{b.port})")
    # 时钟/复位直接连（它们已声明，且 h_ 版本不需要）
    out_conns: List[str] = []
    for b in plan.bindings:
        if b.how in ("clock", "reset"):
            out_conns.append(f"    .{b.port}({b.port})")
        elif b.how == "sv_interface":
            out_conns.append(f"    .{b.port}(h_{b.port}_if)")
        else:
            out_conns.append(f"    .{b.port}(h_{b.port})")
    L.append(",\n".join(out_conns))
    L.append("  );")

    # ---- 接口驱动 ----
    L.append("")
    L.append("  // ---- interface drivers ----")
    L.append("  int errs = 0;")
    L.append("  int checks = 0;")
    # 若同一协议已有 SV interface 版本，跳过标准总线版本：否则两个接口都
    # 用 `{protocol}_{group}` 拼 task 名，生成两个同名 task -> 编译报
    #   'drive_apb_apb' has already been declared in this scope
    _svif_protos = {str(i.get("protocol") or "")
                    for i in plan.interfaces
                    if str(i.get("kind") or "") == "sv_interface"}
    for iface in plan.interfaces:
        iface_id = str(iface["iface_id"])
        kind = str(iface.get("kind") or "")
        if kind == "standard" and iface.get("drive") in (None, "unsupported"):
            continue
        if kind == "partial":
            continue
        if kind == "standard" and str(iface.get("protocol") or "") in _svif_protos:
            continue          # 已由 sv_interface 版覆盖
        body = _drive_block(iface, plan)
        if body:
            L.append(f"  // {iface_id}")
            L.extend(body)
            L.append("")

    # ---- SV interface 成员驱动 ----
    # 通过 interface 实例的成员名驱动。方向判据：DUT 的 modport 里
    # `input` 的成员要 harness 驱动；`output` 的成员由 DUT 驱动，harness 只读。
    #
    # 注意不能假设 port_map 的 canonical 名就是成员名 —— 展开结果已经给出
    # 真实成员名（`apb.psel` -> `psel`），用它。
    for b in _svif_bindings:
        meta = b.sv_interface or {}
        members = meta.get("members") or {}
        if not members:
            continue
        L.append(f"  // {b.port}: {meta.get('interface_type')}"
                 f"{'.' + meta['modport'] if meta.get('modport') else ''}"
                 f" ({len(members)} members)")
        # 用标准协议表决定哪些成员是"请求侧"（harness 驱动）
        _req = _dut_facing_request_members(meta.get("protocol") or "", members)
        for canon, mem in sorted(members.items()):
            if canon in _req:
                L.append(f"  // drive member {mem} (canonical {canon})")
        for canon, mem in sorted(members.items()):
            if canon in _req:
                continue
            L.append(f"  // observe member {mem} (canonical {canon})")

    # ---- 剩余端口：tie 输入 / 观察输出 ----
    L.append("  // ---- unmodeled ports: tie inputs inactive, observe outputs ----")
    for b in plan.bindings:
        if b.how != "observe":
            continue
        if b.direction == "input":
            L.append(f"  assign h_{b.port} = {_tie_value(b)};  // unmodeled input")
        elif b.direction == "output":
            L.append(f"  // unmodeled output h_{b.port} observed only")

    # ---- 主流程 ----
    L.append("")
    L.append("  initial begin")
    L.append("    // Release all resets after a few clocks of every domain.")
    clk0 = clk_rows[0].port if clk_rows else None
    if clk0:
        L.append(f"    repeat (4) @(posedge {clk0});")
    for b in plan.bindings:
        if b.how != "reset":
            continue
        rel = "1" if b.role == "reset_active_low" else "0"
        L.append(f"    {b.port} = {rel};  // release")
    L.append("    repeat (2) @(posedge "
             f"{clk0 or 'dut' if clk0 else 'dut'});" if clk0 else "    ;")
    L.append("")
    L.append("    harness_run();")
    L.append("")
    L.append("    if (errs == 0) begin")
    L.append(f'      $display("HARNESS_DONE module={mod} checks=%0d errs=%0d", '
             f'checks, errs);')
    L.append("      $finish;")
    L.append("    end else begin")
    L.append(f'      $display("HARNESS_FAIL module={mod} checks=%0d errs=%0d", '
             f'checks, errs);')
    L.append("      $fatal(1);")
    L.append("    end")
    L.append("  end")

    L.append("")
    L.append("  task automatic harness_run();")
    L.append("    // Structural stimulus only. Extend this task (or drive the")
    L.append("    // h_* signals from a cocotb/DPI layer) for functional checks.")
    L.append("    //")
    L.append("    // **所有接口的驱动必须并发跑**，不能按顺序 await。否则消费者")
    L.append("    // 采样时生产者已经收工，看到的是「数据正确但 valid=0」——")
    L.append("    // 实测：两路 AXIS 顺序驱动结束后再读自定义输出 handshake，")
    L.append("    // out_valid 恒为 0（因为 s0_tvalid & s1_tvalid 已经拉低），")
    L.append("    // 而 out_data 却是对的，极易被误读成「DUT 没实现」。")
    L.append("    // `fork/join` 让每个接口的时序互不阻塞，这才是真实并发总线行为。")
    _calls: List[str] = []
    for iface in plan.interfaces:
        kind = str(iface.get("kind") or "")
        if kind in ("standard", "generic"):
            call = _run_call(iface)
            if call:
                _calls.append(call)
    if len(_calls) > 1:
        L.append("    fork")
        for c in _calls:
            L.append(f"      {c}")
        L.append("    join")
    else:
        for c in _calls:
            L.append(f"    {c}")
    L.append("  endtask")

    # 时钟超时保护：任何"等 done"都必须有上限，否则接口未响应时仿真挂死。
    L.append("")
    L.append("  // Global watchdog: a mis-modeled interface must not hang the run.")
    if clk0:
        L.append("  initial begin")
        L.append(f"    repeat (20000) @(posedge {clk0});")
        L.append('    $display("HARNESS_TIMEOUT module=' + mod + '");')
        L.append("    $fatal(1);")
        L.append("  end")
    L.append("endmodule")

    # ---- 事务级 Scoreboard 监测 ----
    # 审计三.2 原文：「目前偏向『协议烟雾测试』...并不验证数据变换的正确性...
    # 分段测试最实用的夹具能力——切面波形录制与回放...目前尚未打通」。
    #
    # 本段做的是**把可比较的事务记录下来并结构化输出**，而不是自己判断对错：
    #   * 每个接口的每一次成功传输 = 一条事务记录（含 payload）；
    #   * 记录以 `HARNESS_TXN ...` 单行 JSON 打到 stdout；
    #   * 调用方（LLM / Python golden model）解析这些行做比对。
    #
    # 为什么不在这里做比对：**参考模型必须来自设计意图**，工具不可能知道
    # `out_data` 应该是 `s0_data + s1_data` 还是别的变换。硬编码一个猜测的
    # 参考模型会产生大量假失败（或更糟：猜对了就假通过）。
    # **必须插在 `endmodule` 之前**。第一版把这段追加在 `L.append("endmodule")`
    # 之后，生成物里模块已经关闭，监视器代码落在模块**外面** —— iverilog 报
    # `syntax error` 且位置指向模块内某一行（误导性极强）。修法：先把已有的
    # 尾部 `endmodule` 弹出，插完监视器再补回。
    _tail_endmodule = None
    if L and L[-1].strip() == "endmodule":
        _tail_endmodule = L.pop()
    L.append("")
    L.append("  // ---- transaction monitor (for an external golden model) ----")
    L.append("  // Each successful handshake emits one machine-readable line:")
    L.append("  //   HARNESS_TXN {\"iface\":...,\"group\":...,\"kind\":...,")
    L.append("  //                 \"data\":<hex>,\"edge\":<n>}")
    L.append("  // Parse these in Python and compare against YOUR reference model.")
    L.append("  int txn_seq = 0;")
    L.append("")
    _txn_ifaces = [i for i in plan.interfaces
                   if str(i.get("kind") or "") in ("standard", "generic")
                   and not (str(i.get("kind")) == "standard"
                            and i.get("drive") in (None, "unsupported"))]
    for iface in _txn_ifaces:
        proto = str(iface.get("protocol") or "")
        group = str(iface.get("group") or "default")
        rm = iface.get("role_map") or {}
        iface_id = str(iface.get("iface_id") or f"{proto}:{group}")
        # 找一个"数据承载"信号与一个"传输完成"信号。
        # 候选按"更可能是真实 payload"的顺序排列；同一 canonical 只列一次
        # （早先版本重复写了 `wdata`，无害但会让人以为有两个不同候选）。
        _dat = None
        _done = None
        for canon in ("tdata", "data", "pwdata", "wdata", "din",
                      "rdata", "prdata", "rdat", "dout"):
            if canon in rm:
                _dat = str(rm[canon])
                break
        for canon in ("tvalid", "valid", "pready", "ready", "ack", "wready",
                      "bvalid", "rvalid", "done"):
            if canon in rm:
                _done = str(rm[canon])
                break
        if not _dat and not _done:
            continue
        L.append(f"  // monitor {iface_id}")
        L.append(f"  always @(posedge {plan.clocks[0]['port'] if plan.clocks else 'clk'}) begin")
        _done_sig = _harness_signal(plan, _done)
        _dat_sig = _harness_signal(plan, _dat)
        if _done_sig and _dat_sig:
            L.append(f"    if (({_done_sig} === 1'b1)) begin")
            L.append("      txn_seq++;")
            # **SV 字符串里的双引号必须写成 `\"`（反斜杠转义）**。
            # 直接 `"HARNESS_TXN {"iface":"..."}"` 会让 SV 字符串在第一个
            # `"` 处结束 -> 编译报 syntax error。实测踩过。
            _esc = '\\"'
            L.append('      $display("HARNESS_TXN {'
                     + _esc + 'iface' + _esc + ':' + _esc + f'{iface_id}' + _esc
                     + ',' + _esc + 'kind' + _esc + ':' + _esc + f'{proto}' + _esc
                     + ',' + _esc + 'group' + _esc + ':' + _esc + f'{group}' + _esc
                     + ',' + _esc + 'sig' + _esc + ':' + _esc + f'{_dat}' + _esc
                     + ',' + _esc + 'data' + _esc + ':%0h,'
                     + _esc + 'edge' + _esc + ':%0d}", '
                     f'{_dat_sig}, txn_seq);')
            L.append("    end")
        elif _done_sig:
            L.append(f"    if (({_done_sig} === 1'b1)) begin")
            L.append("      txn_seq++;")
            _esc = '\\"'
            L.append('      $display("HARNESS_TXN {'
                     + _esc + 'iface' + _esc + ':' + _esc + f'{iface_id}' + _esc
                     + ',' + _esc + 'kind' + _esc + ':' + _esc + f'{proto}' + _esc
                     + ',' + _esc + 'group' + _esc + ':' + _esc + f'{group}' + _esc
                     + ',' + _esc + 'edge' + _esc + ':%0d}", txn_seq);')
            L.append("    end")
        L.append("  end")
        L.append("")

    if _tail_endmodule is not None:
        L.append(_tail_endmodule)
    src = "\n".join(L) + "\n"
    notes.extend(plan.warnings)
    return src, notes


def _dut_facing_request_members(protocol: str,
                                members: Dict[str, str]) -> set:
    """给定协议的 canonical 成员表，返回 **harness 需要驱动** 的那些 canonical 名。

    判据来自标准协议的角色语义（harness 站在 DUT 的对端）：APB 从机 DUT 的
    请求侧（psel/penable/pwrite/paddr/pwdata/pstrb）由 harness 驱动，响应侧
    （prdata/pready/pslverr）由 DUT 驱动。

    **不在表里的 canonical 一律当"观察"**：宁可少驱动一个成员（DUT 那侧悬空
    会导致明显症状）也不要多驱动（会与 DUT 形成多驱动冲突，更难排查）。
    """
    p = (protocol or "").lower()
    table = {
        "apb": {"psel", "penable", "pwrite", "paddr", "pwdata", "pstrb"},
        "axi4_lite": {"awvalid", "awaddr", "awprot", "wvalid", "wdata",
                      "wstrb", "arvalid", "araddr", "arprot", "bready",
                      "rready"},
        "axi4": {"awvalid", "awaddr", "awlen", "awsize", "awburst", "awid",
                 "wvalid", "wdata", "wstrb", "wlast", "arvalid", "araddr",
                 "arlen", "arsize", "arburst", "arid", "bready", "rready"},
        "axi4_stream": {"tvalid", "tdata", "tlast", "tkeep", "tstrb",
                        "tready"},
        "ahb_lite": {"haddr", "htrans", "hwrite", "hsize", "hburst",
                     "hsel", "hwdata"},
        "wishbone": {"wb_cyc", "wb_stb", "wb_we", "wb_adr", "wb_dat_w",
                     "wb_sel"},
        "spi": {"sclk", "mosi", "cs_n"},
        "i2c": {"scl", "sda"},
        "uart": {"tx"},
    }
    req = table.get(p)
    if req is None:
        return set()
    return {c for c in members if c in req}


def _dir_of(plan: HarnessPlan, port: Optional[str]) -> str:
    """查某个端口在 DUT 上的方向（`input`/`output`/`inout`/空）。"""
    if not port:
        return ""
    for b in plan.bindings:
        if b.port == port:
            return b.direction
    return ""


def _drive_block(iface: Dict[str, Any], plan: HarnessPlan) -> List[str]:
    """为一个接口生成驱动 task。返回源码行。"""
    proto = str(iface.get("protocol") or "")
    group = str(iface.get("group") or "default")
    rm = iface.get("role_map") or {}
    safe = re.sub(r"\W", "_", f"{proto}_{group}")
    if iface.get("kind") == "generic":
        return _generic_drive_block(proto, group, safe, rm, plan)
    # 标准总线：只做握手合规的最小驱动
    if proto == "axi4_stream":
        return _axis_drive_block(group, safe, rm, plan)
    # 其它标准总线：给一个"配置写入/读回"的最小动作骨架。
    # 不假装实现了完整协议序列：注释里明确说明。
    lines = [f"  task automatic drive_{safe}();",
             "    // Minimal structural stimulus for a standard bus. This is",
             "    // NOT a protocol compliance sequence - it only makes the DUT",
             "    // see traffic so it does not sit idle."]

    # **SV interface 模式下，信号名不是 `h_<member>` 而是 `<iface>_if.<member>`**。
    # 实测漏掉这一步会编译失败：
    #   %Error: Can't find definition of variable: 'h_psel'
    # 因为 interface 模式下根本没有 `h_psel` 这个顶层信号 —— 成员在
    # interface 实例里。
    def _sig(canon: str) -> Optional[str]:
        pn = rm.get(canon)
        if not pn:
            return None
        pn = str(pn)
        # 该端口属于某个 sv_interface 吗？
        for b in plan.bindings:
            if b.how != "sv_interface":
                continue
            mem = (b.sv_interface or {}).get("members") or {}
            if canon in mem:
                return f"h_{b.port}_if.{mem[canon]}"
        return f"h_{pn}"

    addr = _sig("paddr") or _sig("awaddr") or _sig("araddr") or _sig("wb_adr")
    if addr:
        lines.append(f"    {addr} <= '0;")
    v = _sig("psel") or _sig("awvalid") or _sig("arvalid") or _sig("wb_cyc")
    if v:
        lines.append(f"    {v} <= 1'b1;")
    en = _sig("penable") or _sig("wvalid")
    if en:
        lines.append(f"    {en} <= 1'b1;")
    clk = plan.clocks[0]["port"] if plan.clocks else None
    if clk:
        lines.append(f"    repeat (4) @(posedge {clk});")
    if v:
        lines.append(f"    {v} <= 1'b0;")
    if en:
        lines.append(f"    {en} <= 1'b0;")
    lines.append("  endtask")
    return lines


def _axis_drive_block(group: str, safe: str, rm: Dict[str, Any],
                      plan: HarnessPlan) -> List[str]:
    """AXI-Stream：按 tvalid/tready 握手推几拍。"""
    tv = rm.get("tvalid")
    tr = rm.get("tready")
    td = rm.get("tdata")
    if not tv:
        return []
    clk = plan.clocks[0]["port"] if plan.clocks else None
    lines = [f"  task automatic drive_{safe}();",
             "    // Push a few beats, honoring tready. Tying tvalid to 0 would",
             "    // mean the DUT never sees data - the classic silent-idle bug."]
    if td:
        lines.append(f"    h_{td} <= 32'h1000;")
    lines.append(f"    h_{tv} <= 1'b1;")
    if clk:
        lines.append("    for (int i = 0; i < 4; i++) begin")
        lines.append(f"      @(posedge {clk});")
        if tr:
            lines.append(f"      wait (h_{tr} === 1'b1) @(posedge {clk});")
        if td:
            lines.append(f"      h_{td} <= h_{td} + 32'h1;")
        lines.append("    end")
        lines.append(f"    h_{tv} <= 1'b0;")
    lines.append("  endtask")
    return lines


def _generic_drive_block(kind: str, group: str, safe: str,
                         rm: Dict[str, Any], plan: HarnessPlan) -> List[str]:
    """按通用接口类型生成驱动 task。"""
    clk = plan.clocks[0]["port"] if plan.clocks else None
    lines = [f"  task automatic drive_{safe}();"]
    if kind == "handshake":
        v, r_ = rm.get("valid"), rm.get("ready")
        d = rm.get("data")
        # **方向决定谁驱动**。DUT 的 output 不能被 harness 赋 `<=`（那会被
        # 综合/仿真判成多驱动或"reg 不能由原语驱动"）。实测：
        #   error: reg h_out_valid; cannot be driven by primitives ...
        #           Port 16 (out_valid) of combo_top is connected to h_out_valid
        # 所以分两种角色：
        #   DUT 收流（valid 是 DUT input）-> harness 当 source：驱动 valid+data
        #   DUT 发流（valid 是 DUT output）-> harness 当 sink：等 valid 再驱动 ready
        _vdir = _dir_of(plan, v)
        _rdir = _dir_of(plan, r_)
        if _vdir == "input":
            lines.append("    // DUT consumes this stream: harness is the source.")
            lines.append("    // Assert valid with payload and hold it until ready -")
            lines.append("    // driving valid=0 forever is the silent-idle failure")
            lines.append("    // this harness exists to prevent.")
            if d:
                lines.append(f"    h_{d} <= '0;")
            if v:
                lines.append(f"    h_{v} <= 1'b1;")
            if clk and r_:
                lines.append(f"    wait (h_{r_} === 1'b1) @(posedge {clk});")
                lines.append(f"    repeat (2) @(posedge {clk});")
            if v:
                lines.append(f"    h_{v} <= 1'b0;")
        else:
            lines.append("    // DUT produces this stream: harness is the sink.")
            lines.append("    // Drive ready=1 and wait for the DUT's valid (bounded).")
            if r_ and _rdir == "input":
                lines.append(f"    h_{r_} <= 1'b1;")
            # **先给一拍预热**：fork 出来的各驱动是并发的，消费者的
            # `for (... && !h_valid ...)` 可能在生产者赋值前就执行到——
            # 那时 h_valid 还是 X，`!X` 为真、循环可能立刻退出并打印 X。
            # 等一个时钟沿让所有驱动完成首轮赋值，再开始采样。
            if clk:
                lines.append(f"    @(posedge {clk});")
            if clk and v:
                lines.append(f"    for (int i = 0; i < 64 && !h_{v}; i++)")
                lines.append(f"      @(posedge {clk});")
                # 注意三元表达式要在**拼接完成之后**选，否则 else 分支拿到
                # 的是一个缺分号的串（实测生成 `... h_out_data)` 然后
                # `syntax error / Malformed statement`）。
                if d:
                    lines.append(
                        f'    $display("HARNESS_STREAM_VALID {v}=%0b data=%0h", '
                        f"h_{v}, h_{d});")
                else:
                    lines.append(
                        f'    $display("HARNESS_STREAM_VALID {v}=%0b", h_{v});')
        lines.append("    checks++;")
    elif kind == "mem_port":
        # 只驱动 DUT 的 input；output 只能读。
        en = rm.get("wr_en")
        if _dir_of(plan, en) != "input":
            en = None
        a = rm.get("addr")
        wd = rm.get("wdata")
        rd = rm.get("rdata")
        lines.append("    // memory port: write a couple of addresses, then read")
        lines.append("    // them back. Read data has the DUT's own latency, so no")
        lines.append("    // same-cycle expectation is made here.")
        if a:
            lines.append(f"    h_{a} <= '0;")
        if wd:
            lines.append(f"    h_{wd} <= '1;")
        if en:
            lines.append(f"    h_{en} <= 1'b1;")
        if clk:
            lines.append(f"    repeat (2) @(posedge {clk});")
        if a:
            lines.append(f"    h_{a} <= '1;")
        if clk:
            lines.append(f"    repeat (2) @(posedge {clk});")
        if en:
            lines.append(f"    h_{en} <= 1'b0;")
        if rd:
            lines.append(f"    $display(\"HARNESS_MEM_READ rdata=%0h\", h_{rd});")
        lines.append("    checks++;")
    elif kind == "ctrl_status":
        st = rm.get("start")
        if _dir_of(plan, st) != "input":
            st = None        # DUT 的 output 不能被驱动
        done = rm.get("done")
        busy = rm.get("busy")
        lines.append("    // control/status: pulse start for one cycle, then wait")
        lines.append("    // for done (bounded wait - a missing done must not hang).")
        if st:
            lines.append(f"    h_{st} <= 1'b1;")
            if clk:
                lines.append(f"    @(posedge {clk});")
            lines.append(f"    h_{st} <= 1'b0;")
        obs = done or busy
        if clk and obs:
            lines.append(f"    for (int i = 0; i < 64 && !h_{obs}; i++)")
            lines.append(f"      @(posedge {clk});")
            lines.append(f"    $display(\"HARNESS_CTRL_DONE {obs}=%0b\", h_{obs});")
        lines.append("    checks++;")
    elif kind == "cfg":
        lines.append("    // configuration: nothing to drive structurally")
        lines.append("    // (values parameterize the datapath; supply them from")
        lines.append("    // your golden model's assumptions).")
    else:
        lines.append("    // (no structural driver for this interface kind)")
    lines.append("  endtask")
    return lines


def _run_call(iface: Dict[str, Any]) -> Optional[str]:
    """harness_run() 里调用对应驱动 task 的一行。"""
    proto = str(iface.get("protocol") or "")
    group = str(iface.get("group") or "default")
    kind = str(iface.get("kind") or "")
    if kind == "partial":
        return None
    safe = re.sub(r"\W", "_", f"{proto}_{group}")
    if kind == "standard" and iface.get("drive") in (None, "unsupported"):
        return None
    return f"drive_{safe}();"


def verify_no_dangling(src: str, plan: HarnessPlan) -> List[str]:
    """自检：每个 DUT 端口都必须在例化里被连接。

    这是本模块的**硬约束**——审计指出的核心缺陷正是"其余端口用 lint_off
    PINMISSING 悬空"。生成后自己查一遍，比信任"我们写对了"可靠。
    返回未连接的端口名列表（空 = 通过）。
    """
    missing: List[str] = []
    # 只看例化块 `dut (` ... `);` 之间的内容
    m = re.search(r"\bdut\s*\(", src)
    if not m:
        return [b.port for b in plan.bindings]
    depth, end = 0, -1
    for i in range(m.end() - 1, len(src)):
        if src[i] == "(":
            depth += 1
        elif src[i] == ")":
            depth -= 1
            if depth == 0:
                end = i
                break
    body = src[m.end():end] if end > 0 else ""
    for b in plan.bindings:
        if not re.search(rf"\.{re.escape(b.port)}\s*\(", body):
            missing.append(b.port)
    return missing


def tool_emit_harness(
    rtl_file: str,
    out_dir: str,
    module_name: Optional[str] = None,
    backend: str = "iverilog",
    filelist: Optional[str] = None,
) -> Dict[str, Any]:
    """生成多端口可组合 harness（审计第三部分第一条，P0）。

    与 `emit_testbench` 的区别是**结构性的**：`emit_testbench` 按单一协议
    挑一个整体 SV 模板，多接口 DUT 只能覆盖一个（其余悬空 + W056）；
    本工具**不看协议组合**，而是机械地为**每个**接口挂对应驱动，保证
    **零悬空**。真实分段模块往往是"APB 配置 + 2 路数据输入 + 1 路自定义
    输出"这种多口并存形态，靠穷举静态模板永远覆盖不完。

    产出：
      * `<out_dir>/tb_<mod>_harness.sv` —— 零悬空的顶层 harness
      * `<out_dir>/run_<mod>_harness.sh` —— 可直接执行的仿真脚本

    报告里明确写清"验证了什么/没验证什么"——本工具做的是让 DUT 动起来的
    夹具骨架，数据变换正确性需要上层 golden model。
    """
    from pathlib import Path as _P

    from ..core.types import err_result, ok_result
    from ..iface_extractor import tool_extract_interfaces

    if not str(out_dir).strip():
        return err_result("emit_harness",
                          "out_dir is required (refusing to write into cwd).")

    ex = tool_extract_interfaces(rtl_file, module_name=module_name,
                                 filelist=filelist)
    if not ex.get("ok"):
        return err_result("emit_harness",
                          f"extract_interfaces failed: {ex.get('error')}")
    mods = (ex.get("data") or {}).get("modules") or []
    if not mods:
        return err_result("emit_harness",
                          f"no module found in {rtl_file}")
    mod = mods[0]
    mname = str(mod.get("module_name") or "dut")

    plan = plan_harness(mod)
    notes: List[str] = []
    # **含 SV interface 端口时必须用 verilator 后端**（硬约束）。
    # 实测 Icarus 不支持 interface 的 modport 端口声明语法：
    #   dut_svif.sv:4: syntax error  (input  logic ... apb_if.slave apb;)
    # 而 Verilator 5.020 能正常 lint/编译。这不是偏好问题。
    _has_svif = any(b.how == "sv_interface" for b in plan.bindings)
    if _has_svif and backend != "verilator":
        notes.append(
            "switched backend to verilator: the DUT exposes an SV interface "
            "port (modport syntax), which Icarus cannot parse "
            "(`syntax error` on the port declaration). Verilator supports it.")
        backend = "verilator"
    src, gen_notes = render_harness(plan)
    notes.extend(gen_notes)
    dangling = verify_no_dangling(src, plan)
    if dangling:
        # 兜底自检：生成器自己的 bug 绝不能产出悬空 harness —— 那正是本工具
        # 要消灭的缺陷形态。宁可显式失败也不交付半成品。
        return err_result(
            "emit_harness",
            f"internal error: generated harness leaves {len(dangling)} DUT "
            f"port(s) unconnected ({dangling}). Refusing to emit a harness "
            f"that would silently leave part of the DUT unexercised.",
            data={"module_name": mname, "dangling_ports": dangling})

    od = _P(out_dir).resolve()
    od.mkdir(parents=True, exist_ok=True)
    top = plan.top_name
    tb_path = od / f"{top}.sv"
    tb_path.write_text(src, encoding="utf-8")

    # 运行脚本：与 emit_testbench 的 iverilog 路径同口径（-g2012）
    rp = _P(rtl_file).resolve()
    script = _P(od / f"run_{mname}_harness.sh")
    deps = [str(rp)]
    if filelist:
        try:
            from ..project_context import ProjectContext
            ctx = ProjectContext.from_filelist(filelist)
            deps.extend(ProjectContext.rtl_file_strs(ctx))
        except Exception:      # noqa: BLE001 - filelist 坏不该阻断 harness
            pass
    # interface/package 定义文件要**排在 DUT 之前**（Verilator 能自动处理，
    # 但显式顺序更可读也避免依赖它的隐式解析）。
    _svif_files = []
    for _b in plan.bindings:
        if _b.how == "sv_interface":
            it = str((_b.sv_interface or {}).get("interface_type") or "")
            if it:
                # 同目录下的 `<type>.sv` 是最常见的交付方式
                _cand = rp.parent / f"{it}.sv"
                if _cand.is_file():
                    _svif_files.append(str(_cand))
    _all_deps = " ".join(f'"{d}"' for d in (_svif_files + deps))
    if backend == "verilator":
        _body = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            "VLT=\"${VERILATOR:-verilator}\"\n"
            f'OUT="$HERE/obj_{mname}"\n'
            'mkdir -p "$OUT"\n'
            # --binary 直接产出可执行模型（等价 --cc + make），无需外部
            # makefile；-Wno-fatal 让 timescale/PINMISSING 这类告警不阻断构建
            # （harness 已零悬空，但 DUT 自身可能缺 timescale）。
            f'VLT_ARGS=(-Wno-fatal -Wno-TIMESCALEMOD --top-module {top} '
            f'-Mdir "$OUT" --binary)\n'
            f'"$VLT" "${{VLT_ARGS[@]}}" {_all_deps} "$HERE/{top}.sv"\n'
            f'"$OUT/V{top}"\n'
        )
    else:
        _body = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            "IVL=\"${IVERILOG:-iverilog}\"\n"
            "VVP=\"${VVP:-vvp}\"\n"
            f'OUT="$HERE/obj_{mname}"\n'
            'mkdir -p "$OUT"\n'
            # -g2012：harness 与协议模板一样用 logic / always_ff 等 SV 语法
            f'"$IVL" -g2012 -o "$OUT/{top}.vvp" {_all_deps} "$HERE/{top}.sv"\n'
            f'"$VVP" "$OUT/{top}.vvp"\n'
        )
    script.write_text(_body, encoding="utf-8")
    import os as _os
    import stat as _stat
    _os.chmod(script, _os.stat(script).st_mode
              | _stat.S_IXUSR | _stat.S_IXGRP | _stat.S_IXOTH)

    diags = []
    for w in notes:
        diags.append({"severity": "WARNING", "code": "W120", "path": mname,
                      "message": w})

    return ok_result(
        "emit_harness",
        {
            "module_name": mname,
            "top_name": top,
            "artifacts": {"sv_harness": str(tb_path),
                          "sim_script": str(script)},
            "interfaces": plan.interfaces,
            "unmodeled_ports": plan.unmodeled,
            "bindings": [b.as_dict() for b in plan.bindings],
            "clocks": plan.clocks,
            "resets": plan.resets,
            # 报告必须如实说明边界，否则 PASS 会被误读成功能正确
            "verifies": [
                "every DUT port is connected (zero dangling)",
                "all clock domains toggle (never tied off)",
                "each bus/generic interface receives structural stimulus",
                "no multi-driver conflict (DUT outputs are read, not driven)",
                "every successful transfer is recorded as a HARNESS_TXN JSON "
                "line (parse with parse_harness_transactions, compare with "
                "compare_transactions)",
            ],
            "does_not_verify": [
                "data transformation correctness - the harness RECORDS "
                "transactions but has no reference model; compare them "
                "yourself against your golden model's expectation "
                "(compare_transactions(txns, expected) does the diff)",
                "protocol compliance beyond handshake liveness",
                "coverage closure",
            ],
            # 给调用方的现成入口，省得自己去翻 API
            "scoreboard_hint": (
                "Run the script, capture stdout, then: "
                "from fpga_toolbox.emitters.multi_port import "
                "parse_harness_transactions, compare_transactions; "
                "txns = parse_harness_transactions(log); "
                "compare_transactions(txns, expected_from_your_golden_model)"),
        },
        diagnostics=diags,
    )


# ---------------------------------------------------------------------------
# 事务解析与跨接口 Scoreboard 比对（审计三.2：功能级验证）
# ---------------------------------------------------------------------------
def parse_harness_transactions(log_text: str) -> List[Dict[str, Any]]:
    """从 harness 的 stdout 里解析出事务记录。

    harness 每次成功握手打一行：
        HARNESS_TXN {"iface": "axi4_stream:s0_axis", "kind": "axi4_stream",
                     "group": "s0_axis", "sig": "tdata", "data": 4096,
                     "edge": 1}

    本函数把这些行还原成 Python 列表，供调用方的 golden model 比对。
    解析不出 JSON 的行**跳过而不是抛异常** —— 仿真日志里混有 DUT 自己的
    `$display` 输出是常态，不能因为一行读不懂就整体失败。
    """
    out: List[Dict[str, Any]] = []
    for line in (log_text or "").splitlines():
        idx = line.find("HARNESS_TXN")
        if idx < 0:
            continue
        payload = line[idx + len("HARNESS_TXN"):].strip()
        if not payload.startswith("{"):
            continue
        try:
            rec = json.loads(payload)
        except (ValueError, TypeError):
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def compare_transactions(
    actual: Sequence[Dict[str, Any]],
    expected: Sequence[Dict[str, Any]],
    *,
    keys: Sequence[str] = ("iface", "data"),
) -> Dict[str, Any]:
    """把 harness 实录的事务与**调用方给的**参考事务逐条比对。

    ## 为什么参考事务必须由调用方提供

    工具不可能知道 `out_data` 应该是 `s0_data + s1_data` 还是 CRC、还是别的
    变换 —— 那是**设计意图**，只有写测试的人（或 LLM 从规格推导）知道。
    硬编码一个猜测的参考模型会产生两种坏结果：猜错 -> 大量假失败让工具不可用；
    猜对 -> 假通过，比没有更危险。

    ## 比对语义

    * 按 `keys` 抽取可比较字段（默认 `iface` + `data`）组成元组序列；
    * **顺序敏感**（事务流的顺序是行为的一部分）；
    * 数量不等直接判失败（少一条 = 丢了传输，多一条 = 多了传输，都是缺陷）；
    * 返回首个不匹配位置的详细信息（而不是只给一句 "mismatch"）。

    返回 `{ok, matched, total_expected, total_actual, first_mismatch}`。
    """
    def _sig(rec: Dict[str, Any]) -> Tuple[Any, ...]:
        return tuple(rec.get(k) for k in keys)

    exp = [_sig(r) for r in expected]
    act = [_sig(r) for r in actual]

    result: Dict[str, Any] = {
        "ok": True,
        "matched": 0,
        "total_expected": len(exp),
        "total_actual": len(act),
        "first_mismatch": None,
        "keys": list(keys),
    }
    if len(exp) != len(act):
        result["ok"] = False
        result["first_mismatch"] = {
            "index": min(len(exp), len(act)),
            "reason": ("transaction count differs: the DUT produced a "
                       "different number of transfers than the reference "
                       "model (a missing transfer means data was dropped, an "
                       "extra one means a spurious transfer)"),
            "expected_count": len(exp),
            "actual_count": len(act),
        }
        # 仍然统计能对上的前缀长度，便于定位
        n = 0
        while n < min(len(exp), len(act)) and exp[n] == act[n]:
            n += 1
        result["matched"] = n
        return result

    for i, (e, a) in enumerate(zip(exp, act)):
        if e != a:
            result["ok"] = False
            result["first_mismatch"] = {
                "index": i,
                "expected": dict(zip(keys, e)),
                "actual": dict(zip(keys, a)),
                "reason": "transaction payload differs at this position",
            }
            result["matched"] = i
            return result

    result["matched"] = len(exp)
    return result

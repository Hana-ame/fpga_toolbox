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
    #: packed struct 端口的原始类型名（存在时避免 width==0 退化为 1-bit）
    struct_type: Optional[str] = None
    #: packed struct 端口的**字段表**：
    #: ``[{"name": "en", "width": 1, "lsb": 0}, ...]``（`lsb` = 该字段在
    #: 打包向量里的最低位）。
    #:
    #: 旧实现只回填 total_width，字段信息到此为止；harness 于是把整个
    #: struct 当一个扁平向量 `3'b0` 驱动 —— LLM 无法对 `.mode` / `.en`
    #: 单独下发配置（审计二.2）。有了字段表，`cfg_values` 就能用
    #: ``{"cfg.mode": 2, "cfg.en": 1}`` 点号路径精确到字段。
    struct_fields: Optional[List[Dict[str, Any]]] = None

    def as_dict(self) -> Dict[str, Any]:
        d = {"port": self.port, "direction": self.direction,
             "width": self.width, "iface": self.iface,
             "role": self.role, "how": self.how,
             "sv_interface": self.sv_interface}
        if self.struct_type:
            d["struct_type"] = self.struct_type
        if self.struct_fields:
            d["struct_fields"] = self.struct_fields
        return d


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
    #: 端口 -> 时钟域映射（来自 extract_interfaces.clock_domains）
    clock_domains: Dict[str, Any] = field(default_factory=dict)
    #: 例化参数覆盖（`{PARAM: value}` -> 生成 `mod #(.PARAM(value)) dut (...)`）
    param_overrides: Dict[str, Any] = field(default_factory=dict)
    #: 可选声明式多阶段编排（例如先配置、再并发跑流+Responder、最后检查状态）
    phases: List[Dict[str, Any]] = field(default_factory=list)
    #: `phases` 语义校验的结果（见 `validate_phases`）。
    #: 空 = 没有 phases 或全部合法；非空 = 有会被静默吞掉的错误。
    phase_errors: List[str] = field(default_factory=list)
    #: 每个 phase 实际绑定到的驱动 task 名（供回传，让调用方看到"这条 phase
    #: 到底跑了什么"，而不是只有一个名字）。
    phase_bindings: List[Dict[str, Any]] = field(default_factory=list)
    #: 实际生成了多少个驱动 task（`drive_*`）。**0 表示没有任何接口被驱动** ——
    #: 此时 `checks` 必然是 0，而"每个接口都收到激励"这句话就不成立。
    #: 报告里的话术必须据此切换，否则会出现"verifies 说都驱动了 / checks=0"
    #: 的自相矛盾（实测过：只有 partial_handshake 的 DUT 就是这样）。
    driven_iface_count: int = 0
    #: 调用方指定的**配置值**：端口名 -> 值。
    #:
    #: 为什么需要：cfg 口此前一律驱成 `1'b1` 保活（防止悬空 x 污染下游）。
    #: 那是"结构保活"，不是"功能配置" —— 真实分段测试的核心序列是
    #: 「先配寄存器 → 再灌数据流 → 再读状态」，配置值必须是**业务值**。
    #: 没有这个入参时，`cfg_mode=1` 这类设计永远只能跑到一种模式。
    cfg_values: Dict[str, Any] = field(default_factory=dict)
    #: **有序配置步骤**（配置时序）：
    #: ``[{"name": "init", "set": {"cfg_mode": 0}}, {"name": "run", "set": {"cfg_mode": 3}, "hold_cycles": 4}]``
    #:
    #: 为什么需要：`cfg_values` 是**静态单值**，一个口只被赋值一次并保持到
    #: 结束。真实分段测试常需要"先配 A 生效、再改写 B"——多模式设计要**依次
    #: 跑完所有分支**，而不是只测一个。实测确认 `phases` 不能承载它：
    #: `phases` 按**接口粒度**编排且拒绝同一接口出现两次，而同一个 cfg 口
    #: 需要被写多次才能切换模式。
    #:
    #: 有 `cfg_seq` 时生成物按顺序执行每一步（每步 `hold_cycles` 个时钟），
    #: 最后一步的值**保持到底**（与 `cfg_values` 的语义一致）。
    cfg_seq: List[Dict[str, Any]] = field(default_factory=list)
    #: `cfg_values` 的校验错误（端口不存在 / 非 input / 位宽溢出 / 非法值）。
    #: 非空时 `emit_harness` 必须返回失败，而不是生成一个"配错了值但照常
    #: 跑完 errs=0"的 harness。
    cfg_value_errors: List[str] = field(default_factory=list)


def plan_harness(
    module: Dict[str, Any],
    *,
    top_name: Optional[str] = None,
    param_overrides: Optional[Dict[str, Any]] = None,
    phases: Optional[List[Dict[str, Any]]] = None,
    cfg_values: Optional[Dict[str, Any]] = None,
    cfg_seq: Optional[List[Dict[str, Any]]] = None,
) -> HarnessPlan:
    """根据 `extract_interfaces` 的模块数据规划多端口 harness。

    输入是**已经带好通用接口与时钟域信息**的模块 dict（即
    `extract_interfaces` 返回体里的 `modules[i]`）。本函数不重新解析 RTL
    —— 单一事实来源，避免两套解析逻辑漂移。
    """
    name = str(module.get("module_name") or "dut")
    top = top_name or f"tb_{name}_harness"
    plan = HarnessPlan(module_name=name, top_name=top)
    # 配置值先原样收下，位宽/合法性校验在 `_validate_cfg_values` 里做
    # （需要 bindings 的 width 信息，而 bindings 在下面才建好）。
    plan.cfg_values = dict(cfg_values or {})
    plan.cfg_seq = [dict(x) for x in (cfg_seq or [])]

    clocks = [dict(c) for c in (module.get("clocks") or []) if c.get("port")]
    resets = [dict(r) for r in (module.get("resets") or []) if r.get("port")]
    plan.clocks = clocks
    plan.resets = resets
    plan.clock_domains = dict(module.get("clock_domains") or {})
    plan.param_overrides = dict(
        param_overrides if param_overrides is not None
        else (module.get("applied_param_overrides") or {})
    )
    plan.phases = [dict(ph) for ph in (phases or [])]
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
    # packed struct 端口展开宽度回填：避免 width==0 退化成 1-bit logic
    for pn, sinfo in (module.get("struct_ports") or {}).items():
        if not isinstance(sinfo, dict):
            continue
        row = port_names.setdefault(
            str(pn), {"name": str(pn), "direction": str(sinfo.get("direction") or ""),
                      "width": 0})
        tw = int(sinfo.get("total_width") or 0)
        if tw > 0:
            # **字段总和才是权威位宽**。解析器对 `struct packed {...}`
            # 给出的 width 常常是**错的**：它把最后一个字段的宽度
            # （`logic [2:0]` -> 3）当成整个端口的宽度，而实际总和是
            # `en(1) + mode(3) = 4`。若只按 `width<=0` 才回填，会保留错
            # 的 3 —— 于是字段切片会生成 `h_cfg[3:1]`，而 `h_cfg` 只声明了
            # `[2:0]`，**越界**。
            row["width"] = tw
        stype = str(sinfo.get("struct_type") or "")
        if stype:
            row["struct_type"] = stype
        # 字段表也要带过去（驱动层按 lsb 切片逐字段赋值）
        _flds = sinfo.get("fields") or []
        if _flds:
            # 按声明顺序从低位排起：第一个字段占 [0:...]，依次往上。
            # 这是 packed struct 的标准布局（先声明的字段在最低位）。
            _lsb = 0
            _with_lsb: List[Dict[str, Any]] = []
            for f in _flds:
                _w = int(f.get("width") or 0)
                _with_lsb.append({"name": str(f.get("name")),
                                  "width": _w, "lsb": _lsb})
                _lsb += _w
            row["struct_fields"] = _with_lsb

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
        _svif_p = (i.get("sv_interface") or {}).get("port")
        plan.interfaces.append({
            "iface_id": iface_id,
            "kind": "standard",
            "protocol": proto,
            "group": group,
            "role_map": dict(pm),
            "drive": drive or "unsupported",
            **({"sv_interface_port": str(_svif_p)} if _svif_p else {}),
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
            # **`role_map` 只能存一个 `cfg` 端口**（dict 单值），所以必须
            # 单独把全部配置口带过来 —— 否则一个组里有多个 cfg 口时，
            # 除第一个以外既不驱动、也不进表格，而它们会被
            # `out_of_scope_ports` 静默 tie 成 1'b0（实测三个 cfg 口只
            # 识别出一个，`cfg_bypass` 消失且无任何提示）。
            **({"cfg_ports": list(g["cfg_ports"])}
               if g.get("cfg_ports") else {}),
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
        # 额外的 cfg 端口（`role_map` 装不下的那些）同样要绑定到该接口，
        # 否则它们既不属于任何接口、又不在 unmodeled 里，会凭空消失。
        for _cp in (g.get("cfg_ports") or []):
            _cp = str(_cp or "")
            if not _cp:
                continue
            row = port_names.setdefault(_cp, {"name": _cp, "direction": "",
                                              "width": 0})
            row.setdefault("iface", iface_id)
            row.setdefault("role", "cfg")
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
        _stype = row.get("struct_type")
        if row.get("iface"):
            plan.bindings.append(PortBinding(
                pn, direction, width, iface=str(row["iface"]),
                role=str(row.get("role") or ""), how="iface",
                struct_type=_stype))
            continue
        # 未归属任何接口：如实列为 unmodeled
        _sf = row.get("struct_fields")
        plan.bindings.append(PortBinding(
            pn, direction, width, how="observe", struct_type=_stype,
            struct_fields=_sf))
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
    # 为每个接口标注解析出的所属时钟域（供诊断与渲染复用）
    for _iface in plan.interfaces:
        _iface["clock_domain"] = _iface_clock(_iface, plan)
    # ---- phases 语义校验 ----
    # **必须在生成前校验**：错的 phases 会产出"能编译、能跑、errs=0，但验证的
    # 东西和调用方以为的不一样"的 harness —— 这是最坏的一类缺陷（假通过）。
    if plan.phases:
        plan.phase_errors, plan.phase_bindings = validate_phases(
            plan.phases, plan.interfaces)
        plan.warnings.extend(plan.phase_errors)

    # ---- `cfg_values` 校验 ----
    # **必须在生成前校验，且必须报错而不是静默丢弃。**
    #
    # 三类错都会产出一个"能编译、能跑、errs=0"的 harness，而它配的寄存器
    # 值与调用方以为的不同 —— 典型假通过：
    #
    #   1. 端口名写错（`cfg_mod` vs `cfg_mode`）：值被静默忽略，该口退回
    #      `1'b1` 保活常量。用户以为配了 3，实际是 1。
    #   2. 值超出端口位宽：SystemVerilog 赋值**静默截断**（`h_cfg_mode <=
    #      8'd20` 给 4 位端口得到 4）。用户以为配了 20。
    #   3. 目标端口不是 DUT input：写它会造成多驱动或直接编译失败。
    _cfg_errs: List[str] = []
    _bind_by_port = {b.port: b for b in plan.bindings if b.port}
    for _cp, _cv in (plan.cfg_values or {}).items():
        _cp = str(_cp)
        # **点号路径**：`cfg.mode` 精确到 packed struct 端口的字段。
        # 旧实现只认端口名，于是 struct 端口只能整体驱动成一个整数 ——
        # LLM 无法单独配置 `.mode` / `.en`（审计二.2）。
        _dot = _cp.find(".")
        if _dot > 0:
            _b = _bind_by_port.get(_cp[:_dot])
            _fld = _cp[_dot + 1:]
            if _b is None:
                _cfg_errs.append(
                    f"cfg_values: port '{_cp[:_dot]}' (in '{_cp}') does not "
                    f"exist on module '{plan.module_name}'.")
                continue
            _flist = _b.struct_fields or []
            _fmeta = next((f for f in _flist if f.get("name") == _fld), None)
            if _fmeta is None:
                _cfg_errs.append(
                    f"cfg_values: field '{_fld}' does not exist in struct "
                    f"port '{_cp[:_dot]}'. Available fields: "
                    f"{[f.get('name') for f in _flist]}.")
                continue
            try:
                _iv = int(str(_cv), 0) if not isinstance(_cv, int) else int(_cv)
            except (TypeError, ValueError):
                _cfg_errs.append(
                    f"cfg_values: value {_cv!r} for '{_cp}' is not an "
                    f"integer.")
                continue
            if _iv < 0:
                _cfg_errs.append(
                    f"cfg_values: value {_iv} for '{_cp}' is negative.")
                continue
            _fw = int(_fmeta.get("width") or 1)
            if _fw > 1 and _iv >= (1 << _fw):
                _cfg_errs.append(
                    f"cfg_values: value {_iv} does not fit field "
                    f"'{_cp}' (width {_fw} bit, max {(1 << _fw) - 1}). "
                    f"SystemVerilog would SILENTLY TRUNCATE it.")
            continue
        _b = _bind_by_port.get(_cp)
        if _b is None:
            _cfg_errs.append(
                f"cfg_values: port '{_cp}' does not exist on module "
                f"'{plan.module_name}'. Known ports: "
                f"{sorted(_bind_by_port)[:12]}"
                f"{'...' if len(_bind_by_port) > 12 else ''}. A typo here "
                f"silently falls back to the 1'b1 keep-alive value, so the "
                f"register would hold 1 while you believe it holds {_cv!r}.")
            continue
        if _b.direction != "input":
            _cfg_errs.append(
                f"cfg_values: port '{_cp}' is a DUT {_b.direction} "
                f"('{_b.how}'), not an input - it cannot be driven by the "
                f"harness. Only DUT inputs accept configuration values.")
            continue
        try:
            _iv = int(str(_cv), 0) if not isinstance(_cv, int) else int(_cv)
        except (TypeError, ValueError):
            _cfg_errs.append(
                f"cfg_values: value {_cv!r} for port '{_cp}' is not an "
                f"integer (accepts int or a numeric string like '0x3').")
            continue
        if _iv < 0:
            _cfg_errs.append(
                f"cfg_values: value {_iv} for port '{_cp}' is negative; use "
                f"the port's unsigned encoding (e.g. two's complement).")
            continue
        if _b.width and _b.width > 1 and _iv >= (1 << _b.width):
            _cfg_errs.append(
                f"cfg_values: value {_iv} does not fit port '{_cp}' "
                f"(width {_b.width} bit, max {(_b.width and (1 << _b.width) - 1)}). "
                f"SystemVerilog would SILENTLY TRUNCATE the assignment, so the "
                f"register would hold {_iv % (1 << _b.width)}.")
    # ---- `cfg_seq` 校验 ----
    # 每步的 `set` 键同样必须是「存在且 input」的端口，且值合法。
    # 否则静默跳过 -> 那一步等于没配 -> harness 照常 errs=0，
    # 而调用方以为该模式被测过（假通过）。
    for _si, _st in enumerate(plan.cfg_seq or []):
        _sname = str(_st.get("name") or f"step_{_si}")
        _st_set = _st.get("set")
        if not isinstance(_st_set, dict):
            _cfg_errs.append(
                f"cfg_seq[{_si}] ('{_sname}'): 'set' must be an object of "
                f"{{port: value}} (or field path like 'cfg.mode').")
            continue
        if not _st_set:
            _cfg_errs.append(
                f"cfg_seq[{_si}] ('{_sname}'): 'set' is empty - the step would "
                f"do nothing but still consume hold_cycles.")
        for _cp, _cv in _st_set.items():
            _cp = str(_cp)
            _b = _bind_by_port.get(_cp)
            _fld = None
            if _b is None:
                _dot = _cp.find(".")
                if _dot > 0:
                    _b = _bind_by_port.get(_cp[:_dot])
                    _fld = _cp[_dot + 1:]
            if _b is None:
                _cfg_errs.append(
                    f"cfg_seq[{_si}] ('{_sname}'): port '{_cp}' does not exist "
                    f"on module '{plan.module_name}'.")
                continue
            if _b.direction != "input":
                _cfg_errs.append(
                    f"cfg_seq[{_si}] ('{_sname}'): port '{_cp}' is a DUT "
                    f"{_b.direction}, not an input.")
                continue
            try:
                _iv = int(str(_cv), 0) if not isinstance(_cv, int) else int(_cv)
            except (TypeError, ValueError):
                _cfg_errs.append(
                    f"cfg_seq[{_si}] ('{_sname}'): value {_cv!r} for "
                    f"'{_cp}' is not an integer.")
                continue
            _w = _b.width
            if _fld is not None:
                _fmeta = next((f for f in (_b.struct_fields or [])
                               if f.get("name") == _fld), None)
                if _fmeta is None:
                    _cfg_errs.append(
                        f"cfg_seq[{_si}] ('{_sname}'): field '{_fld}' does not "
                        f"exist in struct port '{_cp[:_cp.find('.')]}'.")
                    continue
                _w = int(_fmeta.get("width") or 1)
            if _iv < 0:
                _cfg_errs.append(
                    f"cfg_seq[{_si}] ('{_sname}'): value {_iv} for "
                    f"'{_cp}' is negative.")
                continue
            if _w > 1 and _iv >= (1 << _w):
                _cfg_errs.append(
                    f"cfg_seq[{_si}] ('{_sname}'): value {_iv} does not fit "
                    f"'{_cp}' (width {_w} bit, max {(1 << _w) - 1}); "
                    f"SystemVerilog would silently truncate it.")

    if _cfg_errs:
        plan.cfg_value_errors = list(_cfg_errs)
        plan.warnings.extend(_cfg_errs)

    return plan


def validate_phases(
    phases: Sequence[Dict[str, Any]],
    interfaces: Sequence[Dict[str, Any]],
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """校验声明式 `phases` 的语义，返回 `(errors, bindings)`。

    ## 为什么需要（用户审计第三部分 3.3 的延伸）

    `phases` 让调用方（LLM）声明"先配置寄存器 → 再并发灌流并响应 DUT 的读
    请求 → 最后读状态"，这是从"连通性烟雾"迈向"功能分段测试"的关键。
    但**声明本身可能错**，而错的方式都非常隐蔽 —— 生成物依然能编译、能跑、
    报 `errs=0`，只是它验证的东西和调用方以为的不一样。

    实测确认的三类错（都是静默的，0 诊断）：

    1. **阶段引用了不存在的接口名** → 该阶段匹配不到任何驱动，渲染成空阶段
       （只有一行注释），用户以为"配置阶段跑过了"。
    2. **同一接口被多个阶段引用** → 同一个 `drive_*` task 被调用多次。第二轮
       驱动会覆盖第一轮的结果（寄存器被重写、流被重灌），时序完全错乱。
    3. **阶段名重复** → 生成物里两个 `// Phase 0: config`，日志无法区分，
       出问题无法定位是哪个阶段。

    ## 校验口径

    * `interfaces` 里每一项必须能**唯一**匹配某个已建模接口的
      `iface_id` / `group` / `protocol`。匹配不到就报错（而不是静默跳过）。
    * 同一接口不能被两个阶段同时引用（会重复驱动）。
    * 阶段名不可重复。
    * 不在任何 phase 里的接口会被"剩余接口"分支兜底并发执行 —— 这是**设计
      行为**（不强迫调用方枚举全部），但要在 bindings 里如实标出来，让调用方
      知道"这些接口不在我声明的编排里"。

    返回的 `bindings` 每项形如：
        {"phase": "config", "interfaces": ["apb:default"],
         "unmatched": [], "drivers": ["drive_apb_default"]}
    """
    errors: List[str] = []
    bindings: List[Dict[str, Any]] = []
    if not phases:
        return errors, bindings

    # 建立"可匹配标识 -> iface_id"索引
    aliases: Dict[str, List[str]] = {}
    for i in interfaces:
        iid = str(i.get("iface_id") or "")
        if not iid:
            continue
        for key in (iid, str(i.get("group") or ""), str(i.get("protocol") or "")):
            if not key:
                continue
            aliases.setdefault(key, [])
            if iid not in aliases[key]:
                aliases[key].append(iid)

    claimed: Dict[str, int] = {}     # iface_id -> 首次出现的 phase 序号
    seen_names: Dict[str, int] = {}
    for idx, ph in enumerate(phases):
        pname = str((ph or {}).get("name") or f"phase_{idx}")
        if pname in seen_names:
            errors.append(
                f"phase name '{pname}' is used by both phase "
                f"#{seen_names[pname]} and #{idx}; generated code emits "
                f"`// Phase {idx}: {pname}` markers that become "
                f"indistinguishable in the log, so a failure cannot be "
                f"attributed to the right phase. Rename one of them.")
        else:
            seen_names[pname] = idx

        targets = [str(x) for x in ((ph or {}).get("interfaces") or [])]
        matched: List[str] = []
        unmatched: List[str] = []
        for t in targets:
            cands = aliases.get(t) or []
            if not cands:
                unmatched.append(t)
                continue
            if len(cands) > 1:
                errors.append(
                    f"phase '{pname}' target '{t}' is AMBIGUOUS: it matches "
                    f"{len(cands)} interfaces ({sorted(cands)}). The rendered "
                    f"phase would drive ALL of them, which is almost certainly "
                    f"not what you meant. Use the full `iface_id` instead.")
            for c in cands:
                if c not in matched:
                    matched.append(c)
        for t in unmatched:
            errors.append(
                f"phase '{pname}' references interface '{t}' which does not "
                f"exist in this DUT. Modelled interfaces are: "
                f"{sorted(set(i.get('iface_id') or '' for i in interfaces))}. "
                f"The phase would silently degenerate into a no-op (it renders "
                f"as a bare comment), so the config/check it was supposed to "
                f"perform never happens - and nothing in the output says so.")
        for iid in matched:
            if iid in claimed and claimed[iid] != idx:
                errors.append(
                    f"interface '{iid}' is driven by BOTH phase "
                    f"#{claimed[iid]} ('{phases[claimed[iid]].get('name')}') and "
                    f"phase #{idx} ('{pname}'). The generated harness would "
                    f"call the same drive_* task twice: the second round "
                    f"overwrites registers / re-injects the stream, so the "
                    f"timing is no longer what either phase intended.")
            else:
                claimed[iid] = idx
        bindings.append({
            "phase": pname,
            "phase_index": idx,
            "targets": targets,
            "interfaces": matched,
            "unmatched": unmatched,
        })

    # ---- 顺序语义陷阱：把"生产型"和"消费型"接口拆到两个 parallel 阶段 ----
    # 实测（我自己的验证就踩了）：把 AXIS 输入放 phase 1、把下游自定义输出
    # 放 phase 2（顺序执行），phase 2 开始时 tvalid 已被拉低，于是 out_valid
    # 恒为 0 —— 生成物**照常 errs=0**，但那不是"DUT 没实现"，而是编排把
    # 生产者与消费者串行化了。
    #
    # **只在"两个阶段都显式标了 parallel"时才报错**。理由：把"灌流"与"检查
    # 输出"分成顺序阶段是完全合理的用法（先跑完激励再收结果）。真正危险的
    # 只有一种形态：调用方把两个本该互相顶着的流接口拆到不同阶段、还都标了
    # parallel —— 那说明他以为它们在并发，实际在串行。
    #
    # 我第一版写成"任何顺序的流接口组合都报错"，把自己的合法用例
    # （stream 灌完再 check）也拦了 —— **过度校验和漏校验一样是缺陷**。
    _stream_like = {"axi4_stream", "handshake"}
    _kind_of: Dict[str, str] = {
        str(x.get("iface_id") or ""): str(x.get("protocol") or "")
        for x in interfaces}
    _seen_pairs: set = set()
    for _i, _a in enumerate(phases):
        if not bool((_a or {}).get("parallel", False)):
            continue
        for _j in range(_i + 1, len(phases)):
            _b = phases[_j]
            if not bool((_b or {}).get("parallel", False)):
                continue
            _ka: set = set()
            _kb: set = set()
            for _ai in [str(x) for x in ((_a or {}).get("interfaces") or [])]:
                for _iid in (aliases.get(_ai) or []):
                    _k = _kind_of.get(_iid, "")
                    if _k in _stream_like:
                        _ka.add(_k)
            for _bi in [str(x) for x in ((_b or {}).get("interfaces") or [])]:
                for _iid in (aliases.get(_bi) or []):
                    _k = _kind_of.get(_iid, "")
                    if _k in _stream_like:
                        _kb.add(_k)
            if not (_ka and _kb) or _ka == _kb:
                continue
            if (_i, _j) in _seen_pairs:
                continue          # 同一对阶段只报一次（内层循环会重复命中）
            _seen_pairs.add((_i, _j))
            errors.append(
                f"phase '#{_i} ({(_a or {}).get('name')})' drives a "
                f"streaming/valid-ready interface ({sorted(_ka)}) and "
                f"phase '#{_j} ({(_b or {}).get('name')})' drives another "
                f"({sorted(_kb)}), BOTH marked parallel but they run in "
                f"SEQUENCE. The first phase de-asserts its valid/ready when it "
                f"finishes, so the second sees an idle DUT - generated code "
                f"still reports errs=0, but observers read all-zero/x. If these "
                f"two must run against each other (producer feeding consumer), "
                f"put them in the SAME phase. If you intentionally want them "
                f"serialized (drive stream first, then check outputs), drop "
                f"parallel=true so the intent is explicit.")

    # 未分配接口：设计上会走"剩余接口"兜底分支，但要如实披露
    unassigned = [str(i.get("iface_id") or "") for i in interfaces
                  if str(i.get("iface_id") or "") and
                  str(i.get("iface_id") or "") not in claimed]
    if unassigned:
        bindings.append({
            "phase": "(remaining)",
            "phase_index": -1,
            "targets": [],
            "interfaces": unassigned,
            "unmatched": [],
            "note": ("these interfaces are not assigned to any declared phase "
                     "and will be driven CONCURRENTLY after the last phase "
                     "(the 'remaining interfaces' fallback). If they must run "
                     "before/after a specific phase, assign them explicitly."),
        })
    return errors, bindings


def _decl(row: PortBinding) -> str:
    """生成 DUT 端口连接的驱动侧信号声明。"""
    w = f" [{row.width - 1}:0]" if row.width > 1 else ""
    if row.struct_type:
        return f"  logic{w} h_{row.port};  // packed struct {row.struct_type} ({row.width}b)"
    return f"  logic{w} h_{row.port};"


def _iface_clock(iface: Dict[str, Any], plan: HarnessPlan) -> Optional[str]:
    """按 clock_domains 映射解析该接口所属的时钟端口；未知时回退到 plan.clocks[0]。"""
    valid_clks = {str(c["port"]) for c in plan.clocks if c.get("port")}
    if not valid_clks:
        return None
    votes: Dict[str, int] = {}
    rm = iface.get("role_map") or {}
    cands = [str(v) for v in rm.values() if v]
    if iface.get("kind") == "sv_interface" and iface.get("group"):
        cands.append(str(iface["group"]))
    for pn in cands:
        info = plan.clock_domains.get(pn)
        if not isinstance(info, dict):
            continue
        dom = str(info.get("domain") or "")
        if dom in valid_clks:
            votes[dom] = votes.get(dom, 0) + 1
    if votes:
        return max(votes.items(), key=lambda kv: kv[1])[0]
    return str(plan.clocks[0]["port"])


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


def _emit_cfg_seq_driver(plan: HarnessPlan, L: List[str], clk0: Optional[str]) -> None:
    """把 `cfg_seq` 生成成 `harness_run()` 里的**顶层顺序驱动 + 每步观测**。

    ## 为什么要提到顶层（而不是写在某个接口的 drive_* task 里）

    232 的回退根因：cfg_seq 原先写在 cfg 类接口的 drive task 里，而
    `ctrl_status` 这类接口的 sink（观测 out_data）在 `fork` 里**并发**采样、
    只采一次 —— cfg 驱动与 sink 互不感知，导致第二步之后的数据从未被观测。

    提到顶层后，时序变成：

        for each step:
            写配置口
            hold_cycles 个时钟          # 让 DUT 的组合逻辑收敛
            跑一轮观测任务（每个可观测输出各采一次）

    配置与观测在**同一个任务、同一个顺序流**里，天然对齐 —— 不再需要跨任务
    同步（232 尝试的 int 计数器方案卡在这里）。

    最后一步的值**保持到底**（与 `cfg_values` 语义一致）；fork 里的其它接口
    驱动照旧并发跑 —— 只有 cfg 口被 cfg_seq 接管。
    """
    steps = [x for x in (plan.cfg_seq or []) if x.get("set")]
    if not steps:
        return

    # 收集**可观测输出**。来源有两类：
    #   1. observe binding 里的输出（struct 端口按字段，普通输出按端口）
    #   2. **接口里的输出**（`how == "iface"`）—— 实测 `out_data`/`out_valid`
    #      属于 handshake 接口，不在 observe binding 里。旧实现只看 1，
    #      结果 `_obs` 为空、一个观测都不打印。
    _obs: List[Tuple[str, str, int]] = []      # (harness 信号, 字段名或 "", 宽)
    for b in plan.bindings:
        if b.direction != "output":
            continue
        if b.how == "observe":
            for _f in (b.struct_fields or []):
                _obs.append((b.port, str(_f.get("name")), int(_f.get("width") or 1)))
            if not (b.struct_fields or []):
                _obs.append((b.port, "", int(b.width or 1)))
    for i in plan.interfaces:
        rm = i.get("role_map") or {}
        for _role, _pn in rm.items():
            if _dir_of(plan, _pn) != "output":
                continue
            if _role in ("valid", "ready", "done", "busy"):
                # valid/ready/done 是握手信号，不是数据；单独看它们没意义
                continue
            _w = next((b.width for b in plan.bindings if b.port == _pn), 8)
            _obs.append((str(_pn), "", _w))

    _known_inputs = {b.port for b in plan.bindings
                     if b.direction == "input"}
    L.append("    // ---- cfg_seq: ordered configuration steps ----")
    L.append("    // Each step writes its values, lets the DUT settle for")
    L.append("    // hold_cycles clocks, then observes every output. This is")
    L.append("    // how a multi-mode design gets ALL its branches exercised")
    L.append("    // (cfg_values alone can only run one mode).")
    for _si, _st in enumerate(steps):
        _sname = str(_st.get("name") or f"step_{_si}")
        _hc = int(_st.get("hold_cycles") or 2)
        L.append(f"    // cfg_seq step {_si}: {_sname}")
        _wrote = False
        for _cp, _cv in (_st.get("set") or {}).items():
            _cp = str(_cp)
            # 键可以是端口名（`cfg_mode`）或点号路径（`cfg.en`）。
            # 点号路径落到**宿主端口**的整个打包向量：`cfg.en` -> `h_cfg`。
            # 位级精度由 struct 声明与字段切片覆盖（见 unmodeled 展开处）。
            _host = _cp.split(".")[0]
            if _host not in _known_inputs:
                continue
            L.append(f"    h_{_host} <= {str(_cv)};")
            _wrote = True
        if not _wrote:
            continue
        if clk0 and _hc > 0:
            L.append(f"    repeat ({_hc}) @(posedge {clk0});")
        # **每步观测**：跑一轮观测任务
        for _sig, _fld, _w in _obs:
            if _fld:
                L.append(
                    f'    $display("HARNESS_CFG_OBS step={_si} name={_sname} '
                    f'{_sig}.{_fld}=%0h", h_{_sig}[{_w - 1}:0]);')
            else:
                L.append(
                    f'    $display("HARNESS_CFG_OBS step={_si} name={_sname} '
                    f'{_sig}=%0h", h_{_sig});')
    L.append("    // ---- end cfg_seq ----")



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
    if plan.param_overrides:
        L.append(f"  {mod} #(")
        _pitems = [f"    .{k}({v})" for k, v in plan.param_overrides.items()]
        L.append(",\n".join(_pitems))
        L.append("  ) dut (")
    else:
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
    # **`checks` 与 `drives` 是两件事，必须分开计数。**
    #
    # 这是 changelog 220 在 cocotb 层发现的同一个缺陷在 SV 层的形态：
    # `checks` 被两种语义共用 ——
    #
    #   1. 「动作发生了」（驱动了地址、把数据推出去、配了寄存器）；
    #   2. 「核对到一个确定值」（sink 读到 valid+data）。
    #
    # 收尾判据 `checks == 0 && unverified > 0` 用的是语义 2，而历史上很多
    # 驱动分支为了"留下存活证据"也在打语义 1 的 `checks++`。两者混在一个
    # 计数里，一个只有配置口的 DUT 会报 `checks=1` 从而**绕过** UNVERIFIED
    # 失败 —— 假通过的侧门。
    #
    # 拆分后的口径：
    #   * `checks`  = 真正核对到的确定值数量（只有观测路径可以自增）；
    #   * `drives`  = 实际执行过的驱动动作数量（存活证据，不是验证证据）。
    L.append("  int drives = 0;")
    # **`checks` 只数"真的观测到确定值"的次数，`unverified` 数"跑了但结果
    # 是 X/Z"的次数。** 两者必须分开：合成一个数会让全 X 的运行看起来与
    # 全确定值的运行一样绿（实测 `out_valid=1 data=xxxxxxxx` 曾计成 check）。
    #
    # 报告口径：`checks=0 && unverified>0` 表示"激励跑了，但没有任何一个
    # 观测点是确定值" —— 这既不是通过也不是闲着，必须让调用方看见。
    L.append("  int unverified = 0;")
    # 若同一协议已有 SV interface 版本，跳过标准总线版本：否则两个接口都
    # 用 `{protocol}_{group}` 拼 task 名，生成两个同名 task -> 编译报
    #   'drive_apb_apb' has already been declared in this scope
    _svif_ports = {str(i.get("group") or "")
                   for i in plan.interfaces
                   if str(i.get("kind") or "") == "sv_interface"}
    _svif_protos = {str(i.get("protocol") or "")
                    for i in plan.interfaces
                    if str(i.get("kind") or "") == "sv_interface"}
    _emitted_tasks: List[Tuple[Dict[str, Any], str]] = []
    for iface in plan.interfaces:
        iface_id = str(iface["iface_id"])
        kind = str(iface.get("kind") or "")
        if kind == "standard" and iface.get("drive") in (None, "unsupported"):
            continue
        if kind == "partial":
            continue
        if kind == "standard" and (
            str(iface.get("sv_interface_port") or "") in _svif_ports
            or str(iface.get("protocol") or "") in _svif_protos
        ):
            continue          # 已由 sv_interface 版覆盖，避免重复 task 声明
        body = _drive_block(iface, plan)
        if body:
            L.append(f"  // {iface_id}")
            L.extend(body)
            L.append("")
            _m_task = re.search(r"task\s+automatic\s+(\w+)\s*\(", body[0])
            if _m_task:
                _emitted_tasks.append((iface, f"{_m_task.group(1)}();"))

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
            # **packed struct 端口按字段展开**，而不是一个扁平向量。
            #
            # 旧实现 `assign h_cfg = 3'b0;` 把 `.en`/`.mode` 揉成一个整数，
            # LLM 无法对单个字段下发配置 —— 它甚至不知道这个向量里哪几位
            # 对应 `.mode`。按 `lsb` 切片后：
            #
            #   assign h_cfg[0] = 1'b0;   // .en
            #   assign h_cfg[2:1] = 3'b0; // .mode
            #
            # 于是 `cfg_values = {"cfg.mode": 2}` 能精确命中，字段名与 RTL
            # 一致（审计二.2）。
            _sf = b.struct_fields or []
            if b.struct_type and _sf:
                _cv = plan.cfg_values or {}
                L.append(f"  // {b.port}: packed struct with "
                         f"{len(_sf)} field(s)")
                for _f in _sf:
                    _w = int(_f.get("width") or 1)
                    _l = int(_f.get("lsb") or 0)
                    _fname = str(_f.get("name"))
                    # 有点号路径就用调用方的值，否则保活 0
                    _path = f"{b.port}.{_fname}"
                    _val = _cv.get(_path)
                    if _val is not None:
                        _vs = str(_val)
                    elif _w == 1:
                        _vs = "1'b0"
                    else:
                        _vs = f"{_w}'b0"
                    if _w == 1:
                        L.append(f"  assign h_{b.port}[{_l}] = {_vs};  "
                                 f"// .{_fname}")
                    else:
                        L.append(
                            f"  assign h_{b.port}[{_l + _w - 1}:{_l}] = "
                            f"{_vs};  // .{_fname}")
            else:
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
    L.append("    if (checks == 0 && unverified > 0) begin")
    L.append(f'      $display("HARNESS_UNVERIFIED module={mod} checks=%0d unverified=%0d drives=%0d errs=%0d", checks, unverified, drives, errs);')
    L.append("      $fatal(1);")
    L.append("    end")
    L.append("    if (errs == 0) begin")
    L.append(f'      $display("HARNESS_DONE module={mod} checks=%0d unverified=%0d drives=%0d errs=%0d", checks, unverified, drives, errs);')
    L.append("      $finish;")
    L.append("    end else begin")
    L.append(f'      $display("HARNESS_FAIL module={mod} checks=%0d unverified=%0d drives=%0d errs=%0d", checks, unverified, drives, errs);')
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
    if plan.phases:
        _used: set = set()
        for _ph_idx, _ph in enumerate(plan.phases):
            _pname = str(_ph.get("name") or f"phase_{_ph_idx}")
            _targets = [str(x) for x in (_ph.get("interfaces") or [])]
            _par = bool(_ph.get("parallel", True))
            _wait_c = int(_ph.get("wait_cycles") or 0)
            _ph_calls: List[str] = []
            for _idx, (_ifc, _cname) in enumerate(_emitted_tasks):
                _iid = str(_ifc.get("iface_id") or "")
                _grp = str(_ifc.get("group") or "")
                _prt = str(_ifc.get("protocol") or "")
                if any(t in (_iid, _grp, _prt) for t in _targets):
                    _ph_calls.append(_cname)
                    _used.add(_idx)
            L.append(f"    // Phase {_ph_idx}: {_pname}")
            if len(_ph_calls) > 1 and _par:
                L.append("    fork")
                for c in _ph_calls:
                    L.append(f"      {c}")
                L.append("    join")
            else:
                for c in _ph_calls:
                    L.append(f"    {c}")
            if _wait_c > 0 and clk0:
                L.append(f"    repeat ({_wait_c}) @(posedge {clk0});")
        _rem = [_cname for _idx, (_, _cname) in enumerate(_emitted_tasks) if _idx not in _used]
        if _rem:
            L.append("    // Remaining interfaces not explicitly assigned to a phase")
            if len(_rem) > 1:
                L.append("    fork")
                for c in _rem:
                    L.append(f"      {c}")
                L.append("    join")
            else:
                L.append(f"    {_rem[0]}")
    else:
        _calls = [_cname for _, _cname in _emitted_tasks]
        if len(_calls) > 1:
            L.append("    fork")
            for c in _calls:
                L.append(f"      {c}")
            L.append("    join")
        else:
            for c in _calls:
                L.append(f"    {c}")
    # **`cfg_seq` 提升到 harness_run 顶层**（fork 之前顺序执行）。
    # 232 的回退根因：cfg_seq 原先写在 cfg 类接口的 drive task 里，而
    # ctrl_status 这类接口的 sink 在 fork 里并发采样、只采一次 —— 两者互不
    # 感知，第二步之后的数据从未被观测。提到顶层后配置与观测在同一个顺序
    # 流里，天然对齐。驱动赋值必须在 task **内**（`<=` 是过程赋值）。
    _emit_cfg_seq_driver(plan, L, clk0)
    L.append("  endtask")
    # **`cfg_seq` 提升到 harness_run 顶层**：上轮把 cfg_seq 写在某个接口的
    # drive_* task 里，而那个接口（ctrl_status）的 sink 在 fork 里并发采样、
    # 只采一次 —— 两者互不感知，导致第二步之后的数据从未被观测（changelog
    # 232 回退的根因）。提到顶层后：cfg_seq 顺序改配置，fork 在**每次改写
    # 之后**再跑一轮 sink 采样，配置与观测就对齐了。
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
    _txn_ifaces = [
        i for i in plan.interfaces
        if str(i.get("kind") or "") in ("standard", "generic", "sv_interface")
        and not (str(i.get("kind")) == "standard"
                 and i.get("drive") in (None, "unsupported"))
        and not (str(i.get("kind")) == "standard"
                 and (str(i.get("sv_interface_port") or "") in _svif_ports
                      or str(i.get("protocol") or "") in _svif_protos))
    ]
    for iface in _txn_ifaces:
        proto = str(iface.get("protocol") or "")
        group = str(iface.get("group") or "default")
        rm = iface.get("role_map") or {}
        iface_id = str(iface.get("iface_id") or f"{proto}:{group}")
        _dat = None
        for canon in ("tdata", "data", "pwdata", "wdata", "din",
                      "rdata", "prdata", "rdat", "dout"):
            if canon in rm:
                _dat = str(rm[canon])
                break
        _cond = _handshake_cond(iface, plan)
        _dat_sig = _harness_signal(plan, _dat)
        if not _cond:
            continue
        _mon_clk = _iface_clock(iface, plan) or (
            plan.clocks[0]["port"] if plan.clocks else "clk")
        L.append(f"  // monitor {iface_id} (clock: {_mon_clk})")
        L.append(f"  always @(posedge {_mon_clk}) begin")
        _esc = '\\"'
        if _dat_sig:
            L.append(f"    if ({_cond}) begin")
            L.append("      txn_seq++;")
            L.append('      $display("HARNESS_TXN {'
                     + _esc + 'iface' + _esc + ':' + _esc + f'{iface_id}' + _esc
                     + ',' + _esc + 'kind' + _esc + ':' + _esc + f'{proto}' + _esc
                     + ',' + _esc + 'group' + _esc + ':' + _esc + f'{group}' + _esc
                     + ',' + _esc + 'sig' + _esc + ':' + _esc + f'{_dat}' + _esc
                     + ',' + _esc + 'observed' + _esc + ':true'
                     + ',' + _esc + 'data' + _esc + ':' + _esc + '%0h' + _esc + ','
                     + _esc + 'edge' + _esc + ':%0d}", '
                     f'{_dat_sig}, txn_seq);')
            L.append("    end")
        else:
            L.append(f"    if ({_cond}) begin")
            L.append("      txn_seq++;")
            # **没有 data 角色的接口也必须标记出来。**
            #
            # 这类记录（例如只暴露 valid/ready 的握手）证明"发生了一次
            # 握手"，但没有携带任何可核对的数据。下游 `compare_transactions`
            # 若把它当普通事务，数量会对不上、报"传输数量不符" —— 而根因
            # 是调用方拿了不含数据的记录去比对（changelog 221 实测）。
            #
            # 显式加 `"observed": false` 而不是靠"缺少 data 字段"让调用方
            # 自己猜：字段缺失是隐式契约，改一次生成物就可能变。
            L.append('      $display("HARNESS_TXN {'
                     + _esc + 'iface' + _esc + ':' + _esc + f'{iface_id}' + _esc
                     + ',' + _esc + 'kind' + _esc + ':' + _esc + f'{proto}' + _esc
                     + ',' + _esc + 'group' + _esc + ':' + _esc + f'{group}' + _esc
                     + ',' + _esc + 'observed' + _esc + ':false'
                     + ',' + _esc + 'edge' + _esc + ':%0d}", txn_seq);')
            L.append("    end")
        L.append("  end")
        L.append("")

    if _tail_endmodule is not None:
        L.append(_tail_endmodule)
    src = "\n".join(L) + "\n"
    # **注意顺序**：`plan.warnings` 里后续还会追加内容（下面的"没有任何驱动"），
    # 所以 `extend` 必须在**所有** append 之后。第一版把 extend 写在前面，
    # 新追加的告警静默丢失 —— 而这条告警恰恰是用来解释 `checks=0` 的。
    plan.driven_iface_count = len(_emitted_tasks)
    # 一个驱动都没有时，**必须显式说出来**。否则 `checks=0` 会被读成
    # "工具漏计数"或"DUT 有问题"，而真相是"这个 DUT 的接口全都握不了手
    # （只有 partial_handshake）或没有可识别的驱动"。
    # 这类 DUT 在真实分段里并不罕见：切出来的边界可能只暴露单向 valid。
    if not _emitted_tasks and plan.interfaces:
        plan.warnings.append(
            f"NO interface driver was generated: none of the "
            f"{len(plan.interfaces)} modelled interface(s) is drivable "
            f"({[str(i.get('iface_id')) + ':' + str(i.get('kind')) for i in plan.interfaces]}). "
            f"The harness will elaborate and run, but it drives NOTHING - "
            f"checks=0 is expected here and does NOT indicate a tool bug. "
            f"Provide the missing handshake side (valid+ready) or drive the DUT "
            f"from a cocotb layer instead.")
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


def _handshake_cond(iface: Dict[str, Any], plan: HarnessPlan) -> Optional[str]:
    """构造事务监视器的完整握手触发条件（避免单信号 tvalid/pready 误触发）。"""
    proto = str(iface.get("protocol") or "")
    rm = iface.get("role_map") or {}

    def _hs(canon: str) -> Optional[str]:
        pn = rm.get(canon)
        return _harness_signal(plan, str(pn)) if pn else None

    def _and(canons: Sequence[str]) -> Optional[str]:
        sigs = [_hs(c) for c in canons]
        sigs = [s for s in sigs if s]
        if not sigs:
            return None
        return " && ".join(f"({s} === 1'b1)" for s in sigs)

    if proto == "axi4_stream":
        if _hs("tvalid") and _hs("tready"):
            return _and(("tvalid", "tready"))
        return _and(("tvalid",))
    if proto == "apb":
        cond = _and(("psel", "penable", "pready"))
        if cond:
            return cond
    if proto in ("axi4_lite", "axi4"):
        for pair in (("wvalid", "wready"), ("rvalid", "rready"),
                     ("awvalid", "awready"), ("bvalid", "bready")):
            if _hs(pair[0]) and _hs(pair[1]):
                return _and(pair)
    if proto == "wishbone":
        cond = _and(("wb_cyc", "wb_stb", "wb_ack"))
        if cond:
            return cond
    if proto == "ahb_lite":
        if _hs("hsel") and (_hs("hreadyout") or _hs("hready")):
            return _and(("hsel", "hreadyout" if _hs("hreadyout") else "hready"))
    if proto == "handshake":
        if _hs("valid") and _hs("ready"):
            return _and(("valid", "ready"))
        return _and(("valid",))
    for canon in ("tvalid", "valid", "pready", "ready", "ack", "wready",
                  "bvalid", "rvalid", "done"):
        s = _hs(canon)
        if s:
            return f"({s} === 1'b1)"
    return None


def _drive_block(iface: Dict[str, Any], plan: HarnessPlan) -> List[str]:
    """为一个接口生成驱动/响应 task（方向感知：支持 DUT=Slave 与 DUT=Master）。"""
    proto = str(iface.get("protocol") or "")
    group = str(iface.get("group") or "default")
    rm = iface.get("role_map") or {}
    safe = re.sub(r"\W", "_", f"{proto}_{group}")
    clk = _iface_clock(iface, plan)
    if iface.get("kind") == "generic":
        return _generic_drive_block(proto, group, safe, rm, plan, clk=clk)
    if proto == "axi4_stream":
        return _axis_drive_block(group, safe, rm, plan, clk=clk)

    def _sig(canon: str) -> Optional[str]:
        pn = rm.get(canon)
        if not pn:
            return None
        pn = str(pn)
        for b in plan.bindings:
            if b.how != "sv_interface":
                continue
            mem = (b.sv_interface or {}).get("members") or {}
            if canon in mem:
                return f"h_{b.port}_if.{mem[canon]}"
        return f"h_{pn}"

    # 方向检测：若请求信号是 DUT output（例如 m_axi_* / m_apb_*），DUT 是 Master，
    # harness 必须充当 Slave Responder，绝不能强驱 DUT output 造成多驱动冲突！
    req_canon = next(
        (c for c in ("psel", "awvalid", "arvalid", "wb_cyc", "hsel") if c in rm),
        None,
    )
    dut_is_master = bool(req_canon and _dir_of(plan, str(rm[req_canon])) == "output")
    if iface.get("kind") == "sv_interface" and "master" in str(iface.get("modport") or "").lower():
        dut_is_master = True

    if dut_is_master:
        lines = [
            f"  task automatic drive_{safe}();",
            "    // DUT is Bus Master: harness acts as a Slave Responder",
            "    // (drives ready/ack/rdata inputs only; never drives DUT outputs).",
        ]
        rdy = (_sig("pready") or _sig("awready") or _sig("arready")
               or _sig("wb_ack") or _sig("hready"))
        w_rdy = _sig("wready")
        b_vld = _sig("bvalid")
        r_vld = _sig("rvalid")
        r_dat = _sig("prdata") or _sig("rdata") or _sig("hrdata") or _sig("wb_dat_i")
        req_sig = _sig(req_canon) if req_canon else None
        if rdy:
            lines.append(f"    {rdy} <= 1'b1;")
        if w_rdy and w_rdy != rdy:
            lines.append(f"    {w_rdy} <= 1'b1;")
        if r_dat:
            lines.append(f"    {r_dat} <= '0;")
        if clk:
            lines.append("    for (int i = 0; i < 16; i++) begin")
            lines.append(f"      @(posedge {clk});")
            if req_sig:
                lines.append(f"      if ({req_sig} === 1'b1) begin")
                if b_vld:
                    lines.append(f"        {b_vld} <= 1'b1;")
                if r_vld:
                    lines.append(f"        {r_vld} <= 1'b1;")
                if r_dat:
                    lines.append(f"        {r_dat} <= {r_dat} + 32'h1;")
                # 推请求是「动作」，不是「核对」：这里没读 DUT 的任何
                # 输出（r_dat 由 DUT 驱动，不在此分支验证）。
                lines.append("        drives++;")
                lines.append("      end else begin")
                if b_vld:
                    lines.append(f"        {b_vld} <= 1'b0;")
                if r_vld:
                    lines.append(f"        {r_vld} <= 1'b0;")
                lines.append("      end")
            lines.append("    end")
        if b_vld:
            lines.append(f"    {b_vld} <= 1'b0;")
        if r_vld:
            lines.append(f"    {r_vld} <= 1'b0;")
        lines.append("  endtask")
        return lines

    lines = [f"  task automatic drive_{safe}();",
             "    // Minimal structural stimulus for a standard bus (DUT=Slave).",
             "    // NOT a protocol compliance sequence - it only makes the DUT",
             "    // see traffic so it does not sit idle."]
    addr = _sig("paddr") or _sig("awaddr") or _sig("araddr") or _sig("wb_adr")
    if addr:
        lines.append(f"    {addr} <= '0;")
    v = _sig("psel") or _sig("awvalid") or _sig("arvalid") or _sig("wb_cyc")
    if v:
        lines.append(f"    {v} <= 1'b1;")
    en = _sig("penable") or _sig("wvalid")
    if en:
        lines.append(f"    {en} <= 1'b1;")
    if clk:
        lines.append(f"    repeat (4) @(posedge {clk});")
    if v:
        lines.append(f"    {v} <= 1'b0;")
    if en:
        lines.append(f"    {en} <= 1'b0;")
    # **必须记一次检查**。这条标准总线从机路径早先没有 `checks++`，而
    # AXI-Stream / generic 各路径都有 —— 于是一个「APB + AXI-Stream」的 DUT
    # 跑出来是 `HARNESS_DONE checks=0 errs=0`：报告说零检查，看起来像
    # "什么都没验证"，而实际上总线驱动跑了。
    #
    # 更糟的是它掩盖了「这条驱动根本没执行」的情况：`checks` 是唯一的
    # 存活证据，恒为 0 就分不清「跑过但没计数」与「压根没跑」。
    # 与 changelog 194 的假通过同一口径：驱动过就必须留下可核对的痕迹。
    # 但「驱动过」记在 `drives` 而不是 `checks` —— 见上方两个计数器的分工。
    # `checks` 只留给真正读到确定值的观测路径，否则收尾判据会被绕过。
    if v or en:
        lines.append("    drives++;")
    else:
        lines.append("    // no address/enable signal resolved: nothing was driven,")
        lines.append("    // so intentionally no checks++ (the interface is idle).")
    lines.append("  endtask")
    return lines


def _axis_drive_block(group: str, safe: str, rm: Dict[str, Any],
                      plan: HarnessPlan, *,
                      clk: Optional[str] = None) -> List[str]:
    """AXI-Stream：方向感知驱动（DUT=Slave 时驱动 tvalid/tdata；DUT=Master 时当 Sink 驱动 tready）。"""
    tv = rm.get("tvalid")
    tr = rm.get("tready")
    td = rm.get("tdata")
    if not tv:
        return []
    clk = clk or (plan.clocks[0]["port"] if plan.clocks else None)
    tv_dir = _dir_of(plan, str(tv))
    tr_dir = _dir_of(plan, str(tr)) if tr else ""
    if tv_dir == "output":
        lines = [
            f"  task automatic drive_{safe}();",
            "    // DUT is AXI-Stream Master (tvalid is output): harness acts as Sink",
            "    // responder (drives tready only, never drives DUT outputs).",
        ]
        if tr and tr_dir == "input":
            lines.append(f"    h_{tr} <= 1'b1;")
        if clk:
            lines.append("    for (int i = 0; i < 16; i++) begin")
            lines.append(f"      @(posedge {clk});")
            lines.append(f"      if (h_{tv} === 1'b1) checks++;")
            lines.append("    end")
        if tr and tr_dir == "input":
            lines.append(f"    h_{tr} <= 1'b0;")
        lines.append("  endtask")
        return lines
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
    # 与标准总线从机路径同一个缺陷：AXI-Stream **source** 分支（DUT 收流）
    # 也没有 `checks++`，只有 sink 分支有。于是「APB + AXI-Stream 收流」的
    # DUT 报告 checks 偏少（APB 修好后是 1，而实际两条接口都驱动了）。
    # `drives` 是驱动是否执行的唯一存活证据，漏计会让报告失真。
    lines.append("    drives++;")
    lines.append("  endtask")
    return lines


def _generic_drive_block(kind: str, group: str, safe: str,
                         rm: Dict[str, Any], plan: HarnessPlan, *,
                         clk: Optional[str] = None) -> List[str]:
    """按通用接口类型生成驱动 task。"""
    clk = clk or (plan.clocks[0]["port"] if plan.clocks else None)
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
            elif clk:
                # **没有 ready（单向流）时必须自己给节拍**。
                #
                # 实测缺陷：`valid` 拉高与拉低之间没有等待任何时钟沿，于是
                # 同一个时间步里就完成了置位-清零 —— 在零延迟仿真语义下
                # `valid` 的**有效宽度为 0**，DUT 侧（以及并发的 sink 驱动）
                # 永远看不到它：
                #
                #     h_req_vld <= 1'b1;
                #     h_req_vld <= 1'b0;      <- 中间没有 @(posedge clk)
                #
                # 症状是 sink 侧报 `HARNESS_STREAM_VALID resp_vld=x`（采样时
                # DUT 输出还没被驱动过），看起来像 DUT 坏了，实际是激励没有
                # 被时钟采到。
                #
                # 单向流没有 ready 可等，正确的做法是**保持 valid 若干拍**
                # （固定吞吐），让对端至少能在一个时钟沿看到它。
                lines.append(f"    repeat (2) @(posedge {clk});")
                if d:
                    lines.append(f"    h_{d} <= h_{d} + 1'b1;")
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
                # **预热两拍而不是一拍**。实测：只等一拍时 DUT 的寄存器输出
                # 仍是 `x`（复位释放后 DUT 还没跑过完整的时钟沿），而下面的
                # `!h_valid` 对 `x` 求值为真 —— 循环**立刻退出**，于是打印
                # `vld=x`、什么都没观测到。
                #
                # 两拍的理由：第一拍让所有并发驱动完成首轮赋值，第二拍让 DUT
                # 的时序逻辑离开 `x` 状态。单向流场景下这尤其关键（源侧没有
                # ready 可等，只能靠拍数推进）。
                lines.append(f"    repeat (2) @(posedge {clk});")
            if clk and v:
                lines.append(f"    for (int i = 0; i < 64 && (h_{v} !== 1'b1); i++)")
                lines.append(f"      @(posedge {clk});")
                # 注意三元表达式要在**拼接完成之后**选，否则 else 分支拿到
                # 的是一个缺分号的串（实测生成 `... h_out_data)` 然后
                # `syntax error / Malformed statement`）。
                if d:
                    # **不要先无条件打印一行 VALID**。旧代码在这里先打
                    # `HARNESS_STREAM_VALID resp_vld=1 data=xxxxxxxx`，然后
                    # 才判断这是不是 X —— 两个 log 行自相矛盾（上一行说
                    # VALID、下一行说 UNINIT），读日志的人会先看到那句
                    # "VALID"。三态分支各自打印**自己那一种**结论。
                    # **三态报告，不能只有"通过/没通过"两态。**
                    #
                    #   1. `valid=0`  → 没有事务发生。此时 data 是什么都
                    #      无所谓（DUT 没有承诺它的值），**既不算 check
                    #      也不算 unverified** —— 把这算成"未验证"会让
                    #      一个正常的空闲接口永远挂着一个黄色告警。
                    #   2. `valid=1` 且 data 全 X → 事务发生了但数据没被
                    #      驱动。这才是 `unverified++`（真问题）。
                    #   3. `valid=1` 且 data 确定 → `checks++`（真验证）。
                    #
                    # 旧实现对 **2 和 3 都** `checks++`，于是
                    # `out_valid=1 data=xxxxxxxx` 报成 `checks=4 errs=0`
                    # —— 什么都没验证到却被报告成通过，比不检查更糟。
                    #
                    # X 判据用 XOR 归约（`^h_data`）：任一比特为 X/Z 即
                    # 结果为 X。不用 `!==` 逐位比较，因为位宽不定。
                    lines.append(f'    if (h_{v} !== 1\'b1)')
                    lines.append(f'      $display("HARNESS_STREAM_IDLE {v}=%0b", h_{v});')
                    lines.append(f'    else if ((^h_{d}) === 1\'bx) begin')
                    lines.append(f'      $display("HARNESS_STREAM_UNINIT {v}=%0b data=%0h", h_{v}, h_{d});')
                    lines.append("      unverified++;")
                    lines.append("    end")
                    lines.append("    else begin")
                    lines.append(
                        f'      $display("HARNESS_STREAM_VALID {v}=%0b data=%0h", '
                        f"h_{v}, h_{d});")
                    lines.append("      checks++;")
                    lines.append("    end")
                else:
                    # 无 data 的流同样三态：valid 不是 1（含 0 和 X）就是
                    # "本次没有事务"，不能印成 VALID。旧代码无条件印
                    # `HARNESS_STREAM_VALID pcpi_valid=0` —— 一行自称
                    # VALID 的日志里写着 0，自相矛盾。
                    lines.append(f"    if (h_{v} === 1'b1) begin")
                    lines.append(
                        f'      $display("HARNESS_STREAM_VALID {v}=%0b", h_{v});')
                    lines.append("      checks++;")
                    lines.append("    end")
                    lines.append("    else")
                    lines.append(
                        f'      $display("HARNESS_STREAM_IDLE {v}=%0b", h_{v});')
                lines.append("  endtask")
                return lines
        # 走到这里说明没有时钟可用（组合 DUT）：驱动只发生了一次"动作"，
        # 没有任何观测路径能读回确定值。
        lines.append("    drives++;")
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
        # **读完必须再等一拍再打印**。`h_en <= 1'b0` 只是把赋值排进 NBA
        # 区域，同一时间步内 `rd_q` 还没更新 —— 此刻打印会把**上一拍之前**
        # 的 `x` 当成"读到的数据"报出去。
        #
        # 注意这里**不伪造数据**：如果等了一拍仍是 `x`（例如 DUT 的存储体
        # 从未初始化，或地址本来就无数据），如实打印 `x` 是正确行为 —— 那
        # 正是使用者需要知道的"读到了未初始化存储"。把 `x` 改写成 0 会让
        # 一个真实的 check 变得永远通过，那才是假通过。
        if rd and clk:
            lines.append(f"    repeat (2) @(posedge {clk});")
            lines.append(f"    if ((^h_{rd}) === 1'bx)")
            lines.append(f'      $display("HARNESS_MEM_READ_UNINIT rdata=%0h", h_{rd});')
            lines.append("    else")
            lines.append(f'      $display("HARNESS_MEM_READ rdata=%0h", h_{rd});')
            lines.append(f"    if ((^h_{rd}) !== 1'bx) checks++;")
            lines.append("    else unverified++;")
            lines.append("  endtask")
            return lines
        if rd:
            lines.append(f"    $display(\"HARNESS_MEM_READ rdata=%0h\", h_{rd});")
        # 没有时钟或没有可读输出时，写存储体只是「动作」。
        lines.append("    drives++;")
    elif kind == "ctrl_status":
        st = rm.get("start")
        if _dir_of(plan, st) != "input":
            st = None        # DUT 的 output 不能被驱动
        done = rm.get("done")
        busy = rm.get("busy")
        lines.append("    // control/status: pulse start for one cycle, then wait")
        lines.append("    // for done (bounded wait - a missing done must not hang).")
        # **非动作类的 DUT input（配置字/边带）也必须驱动**。这条在 cocotb 层
        # （changelog 232 的 `_held_members`）已经修过，但 SV 层漏了同一逻辑 ——
        # 实测反例：`ctrl_status` 的 role_map 是
        #
        #     {start: start, done: done, cfg: cfg_mode}
        #
        # `cfg_mode` 既不是动作也不是状态，只驱 `start` 时它悬空成 `x`，于是
        # `assign out_valid = cfg_en && (cfg_mode != 0)` 恒为 `x` —— 症状出现
        # 在**别的接口**（handshake:out 打印 `out_valid=x`），根因在这里。
        #
        # 一般原则（与 cocotb 层同一句）：**被建模接口的每一个 DUT input 都
        # 必须被驱动**。协议角色表只决定"按哪种节拍驱动"，不决定"要不要驱动"。
        # **有 cfg_seq 时，cfg 口改由 harness_run 顶层的 cfg_seq 驱动**，
        # 这里不要再用保活常量覆盖它（否则 cfg_seq 的每一步都会被
        # `h_<port> <= 1'b1;` 顶掉 —— 实测 cfg_seq 因此完全失效，cfg_mode
        # 恒为 1）。
        _has_seq = bool(plan.cfg_seq or [])
        # 这条接口携带的全部 cfg 口（`cfg_ports` 由 227 加入，含 role_map
        # 装不下的额外 cfg 口）。
        # `cfg_mode` 这类"非动作 cfg 口"：它们既不是 st/done/busy，也一定是
        # input。有 cfg_seq 时把它们从 held 里排除，交由顶层 cfg_seq 驱动。
        # 判据用 `_is_cfg_port`（与 generic_iface 的命名前缀规则同源：
        # cfg_/conf_/config_/reg_），不依赖某个局部变量。
        from ..generic_iface import _is_cfg_port as _is_cfg_p
        _held = [str(pn) for pn in rm.values()
                 if pn and pn not in (st, done, busy)
                 and _dir_of(plan, str(pn)) == "input"
                 and not (_has_seq and _is_cfg_p(pn))]
        if _held:
            lines.append("    // non-action DUT inputs carried by this interface")
            lines.append("    // (configuration/sideband): drive and HOLD - leaving")
            lines.append("    // them at `x` poisons outputs on OTHER interfaces.")
            for _hp in _held:
                lines.append(f"    h_{_hp} <= 1'b1;")
        if st:
            lines.append(f"    h_{st} <= 1'b1;")
            if clk:
                lines.append(f"    @(posedge {clk});")
            lines.append(f"    h_{st} <= 1'b0;")
        obs = done or busy
        if clk and obs:
            lines.append(f"    for (int i = 0; i < 64 && (h_{obs} !== 1'b1); i++)")
            lines.append(f"      @(posedge {clk});")
            lines.append(f"    $display(\"HARNESS_CTRL_DONE {obs}=%0b\", h_{obs});")
            # 同 stream sink：`done=x` 不是"done 完成了"，不计入 checks。
            lines.append(f"    if (h_{obs} === 1'b1) checks++;")
            lines.append("    else begin")
            lines.append(f'      $display("HARNESS_CTRL_UNRESOLVED {obs}=%0b", h_{obs});')
            lines.append("      unverified++;")
            lines.append("    end")
        else:
            # 没有状态输出可读 → 这个接口**什么都没核对**。旧代码无条件
            # `checks++`，让一个只脉冲 `start` 的接口也算"验证过一次"，
            # 同样会绕过收尾的 `checks == 0 && unverified > 0` 判据。
            lines.append("    // no status output to observe: driving start is an")
            lines.append("    // action, so it counts in drives, not checks.")
            lines.append("    drives++;")
    elif kind == "cfg":
        # **配置口必须真的驱动**，不能只写一句注释。
        #
        # 旧实现认为"配置字只影响参数、结构激励无需触碰"。实测反例：
        #
        #     assign done      = cfg_en;
        #     assign out_valid = cfg_en && (cfg_mode != 0);
        #
        # `cfg_en` 不驱动就是 `x`，而 `x` 会顺着组合逻辑污染所有依赖配置的
        # 输出 —— 于是**其它接口**报 `done=x` / `out_valid=x`，症状指向那些
        # 接口，根因在这条被"注释处理"掉的配置口上。（changelog 232 在
        # cocotb 层修过同一形态；这里是 SV 层。）
        #
        # 驱动策略：所有 cfg 输入拉常量 1，并**保持**（配置在数据面运行期间
        # 必须持续有效，清掉会让下游看到"未使能"）。不去猜具体配置值 ——
        # 那属于 golden model 的职责，工具只保证"不是 x"。
        # `role_map` 只有一个 `cfg` 槽位；同一接口携带的**全部**配置口在
        # 接口字典的 `cfg_ports` 里（见 `plan_harness` 的说明）。两者合并
        # 并去重，保证一个组里的每个配置口都被驱动。
        # 注意 `group` 到这里已经被 `_drive_block` 归一化过：
        # 空 group 会被写成 `"default"`。所以比较时必须把接口那一侧也做
        # 同样的归一化，否则 `""` 与 `"default"` 永远不相等，多出来的
        # cfg 口依然拿不到（实测 `cfg_bypass` 就这样又被漏掉一次 ——
        # 这类"同一个值在两处用不同默认名"的坑在归一化边界最容易出现）。
        def _norm_group(g: Any) -> str:
            return str(g) if str(g or "") else "default"

        _extra_cfg: List[str] = []
        for _if in plan.interfaces:
            if (str(_if.get("protocol") or "") == "cfg"
                    and _norm_group(_if.get("group")) == _norm_group(group)):
                _extra_cfg.extend(str(x) for x in (_if.get("cfg_ports") or []))
        _cfg_ports: List[str] = []
        for _cand in list(rm.values()) + _extra_cfg:
            _cand = str(_cand or "")
            if (_cand and _dir_of(plan, _cand) == "input"
                    and _cand not in _cfg_ports):
                _cfg_ports.append(_cand)
        if _cfg_ports:
            # **调用方给了值就用值，没给才退回保活常量。**
            #
            # 保活常量（1'b1）只解决"端口悬空读成 x"，不解决"我要跑某种
            # 配置模式"。真实分段测试的主线是「先配寄存器 → 再灌数据流 →
            # 再读状态」，配置值必须是业务值；否则 `cfg_mode` 只有一种取值，
            # 多模式设计的其它分支永远测不到。
            # ---- 有序配置步骤（`cfg_seq`）优先 ----
            #
            # 一个 cfg 口要在**运行中途被改写**时，`cfg_values`（静态单值）
            # 表达不了 —— 它只能赋一次并保持到底。`cfg_seq` 让调用方声明
            # 多步：每步 `set` 若干值、`hold_cycles` 个时钟，多模式设计因此
            # 能**依次跑完所有分支**（而不是只测一个）。
            _seq = [x for x in (plan.cfg_seq or []) if x.get("set")]
            if _seq:
                lines.append("    // configuration sequence from caller (cfg_seq):")
                lines.append("    // each step writes its values, holds for")
                lines.append("    // hold_cycles clocks, then moves to the next.")
                _seq_ports: set = set()
                _seq_any_hold = False
                for _si, _st in enumerate(_seq):
                    _sname = str(_st.get("name") or f"step_{_si}")
                    _hc = int(_st.get("hold_cycles") or 2)
                    _seq_any_hold = _seq_any_hold or (_hc > 0)
                    lines.append(f"    // step {_si}: {_sname}")
                    for _cp, _cv in (_st.get("set") or {}).items():
                        if _cp not in _cfg_ports:
                            continue
                        _seq_ports.add(_cp)
                        lines.append(f"    h_{_cp} <= {_cv};")
                    if clk and _hc > 0:
                        lines.append(f"    repeat ({_hc}) @(posedge {clk});")
                # 序列里没碰到的口仍要保活（否则悬空成 x 污染下游）
                _seq_defaulted = [p for p in _cfg_ports if p not in _seq_ports]
                for _cp in _seq_defaulted:
                    lines.append(f"    h_{_cp} <= 1'b1;   // not in cfg_seq: keep-alive")
                if _seq_defaulted:
                    if clk:
                        lines.append(f"    repeat (2) @(posedge {clk});")
            else:
                _user_cfg = {k: v for k, v in (plan.cfg_values or {}).items()
                             if k in _cfg_ports}
                _defaulted = [p for p in _cfg_ports if p not in _user_cfg]
                if _user_cfg:
                    lines.append("    // configuration from caller (cfg_values): "
                                 "business values, maintained for the whole run.")
                    for _cp, _cv in _user_cfg.items():
                        lines.append(f"    h_{_cp} <= {_cv};")
                if _defaulted:
                    lines.append("    // configuration: unspecified cfg inputs are kept")
                    lines.append("    // active (1) so they never read as `x` and poison")
                    lines.append("    // outputs on OTHER interfaces.")
                    for _cp in _defaulted:
                        lines.append(f"    h_{_cp} <= 1'b1;")
            if clk:
                lines.append(f"    repeat (2) @(posedge {clk});")
            # **配置驱动是"动作"，不是"核对"** —— 不能计入 `checks`。
            #
            # `checks` 的语义已经收紧为"观测到确定值"（见上面三态流观测），
            # 配置口只驱动不读回任何东西，把它算进去会让
            # `checks=0 && unverified>0` 这条收尾判据失效：一个只有配置口
            # 的 DUT 会报 `checks=1` 从而绕过 UNVERIFIED 失败。
            # （cocotb 层同一问题见 changelog 220：分母把 `configured=`
            # 记录也算成了验证。）
            lines.append("    drives++;   // action, not a verified observation")
        else:
            lines.append("    // configuration: no DUT-side input resolved")
            lines.append("    // (values parameterize the datapath; supply them")
            lines.append("    // from your golden model's assumptions).")
    else:
        lines.append("    // (no structural driver for this interface kind)")
    lines.append("  endtask")
    return lines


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


def _strip_define_flag(flag: str) -> str:
    """把 `-DNAME=VALUE` / `-D"NAME=VALUE"` 还原成裸的 `NAME=VALUE`。

    ## 为什么不用 `lstrip("-D")`

    第一版写的是 `d.lstrip("-D")`，两处都错：

    1. `lstrip` 剥的是**字符集合**而不是前缀 —— `"-DATA_W"` 会变成 `"ATA_W"`
       （把 `A` 当成 `-`/`D` 之后的又一个待剥字符）。真实宏名以 D/ATA 开头
       时就静默改名。
    2. 给 define flag 加引号（堵 shell 注入）之后，`lstrip` 还会留下引号：
       `-D"WIDE"` -> `"WIDE"`（带引号），而下游 `--define WIDE` 需要裸名。

    这里按**前缀**剥 `-D`，再去掉包裹的双引号。
    """
    f = str(flag)
    # 顺序：先剥 `-D` 前缀（长度 2），**再**剥引号。反过来会先看到引号、
    # 剥不掉前缀，留下 `-DWIDE`。
    if f.startswith("+define+"):
        f = f[len("+define+"):]
    elif f.startswith("-D"):
        f = f[2:]
    if len(f) >= 2 and f.startswith('"') and f.endswith('"'):
        f = f[1:-1]
    return f


def _guess_project_root(rtl_path: Any) -> Any:
    """从 rtl_file 向上推断工程根目录（优先 .git，否则取父目录）。"""
    cur = rtl_path.resolve().parent
    for anc in [cur] + list(cur.parents)[:4]:
        if (anc / ".git").exists():
            return anc
    return cur


#: cfg 端口表的 HTML 模板。内联样式（不引外部 CSS）：这个文件会被单独打开/
#: 转发/归档，依赖外部资源会让它在离线环境或复制到别处后失去排版。
_CFG_HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{mod} 可配置寄存器表</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font: 14px/1.6 -apple-system, "Segoe UI", "Noto Sans SC", sans-serif;
          margin: 2rem auto; max-width: 1100px; padding: 0 1rem;
          color: #1f2328; background: #fff; }}
  @media (prefers-color-scheme: dark) {{
    body {{ color: #e6edf3; background: #0d1117; }}
    table {{ border-color: #30363d !important; }}
    th {{ background: #161b22 !important; }}
    tr:nth-child(even) td {{ background: #161b22 !important; }}
    .set {{ background: #1a3a24 !important; }}
    .default {{ color: #8b949e !important; }}
  }}
  h1 {{ font-size: 1.5rem; margin-bottom: .2rem; }}
  .sub {{ color: #656d76; margin-bottom: 1.5rem; }}
  table {{ border-collapse: collapse; width: 100%; margin: 1rem 0;
           border: 1px solid #d0d7de; }}
  th, td {{ border: 1px solid #d0d7de; padding: .45rem .7rem; text-align: left; }}
  th {{ background: #f6f8fa; font-weight: 600; }}
  tr:nth-child(even) td {{ background: #fafbfc; }}
  td.mono, th.mono {{ font-family: ui-monospace, "SFMono-Regular", Menlo, monospace; }}
  .set {{ background: #dafbe1 !important; font-weight: 600; }}
  .default {{ color: #656d76; font-style: italic; }}
  .badge {{ display: inline-block; padding: .05rem .45rem; border-radius: .6rem;
            font-size: .78rem; border: 1px solid currentColor; }}
  .warn {{ border-left: 3px solid #d29922; padding: .6rem .9rem; margin: 1rem 0;
           background: #fff8e6; }}
  @media (prefers-color-scheme: dark) {{ .warn {{ background: #2b2108; }} }}
  code {{ background: #eff1f3; padding: .1rem .3rem; border-radius: 3px; }}
  @media (prefers-color-scheme: dark) {{ code {{ background: #21262d; }} }}
</style>
</head>
<body>
<h1>{mod} · 可配置寄存器表</h1>
<div class="sub">
  由 <code>emit_harness</code> 生成。这些是 DUT 上的 <b>cfg 类输入端口</b>
  （按命名前缀 <code>cfg_*</code> / <code>conf_*</code> / <code>config_*</code>
  / <code>reg_*</code> 识别），不是带地址的总线寄存器。
  用 <code>cfg_values</code> 下发业务值；未指定的端口保持 <code>1'b1</code> 保活。
</div>
{warn}
<table>
<thead>
<tr>
  <th class="mono">端口</th>
  <th class="mono">位宽</th>
  <th class="mono">接口组</th>
  <th class="mono">本次取值</th>
  <th class="mono">取值来源</th>
  <th>说明</th>
</tr>
</thead>
<tbody>
{rows}
</tbody>
</table>
<h2 style="font-size:1.05rem;margin-top:2rem">怎么下发这些值</h2>
<p>用工具参数 <code>cfg_values</code>，键是<b>端口名</b>：</p>
<pre style="background:#f6f8fa;padding:.8rem;border-radius:6px;overflow-x:auto"><code>{example}</code></pre>
<p class="default" style="font-size:.88rem">
  未列出的端口会保持 <code>1'b1</code>：那是保活值（防止端口悬空读成
  <code>x</code> 污染下游），<b>不是</b>业务配置。值写错（端口名拼错、超出位宽）
  会让 <code>emit_harness</code> 以 <code>E109</code> 失败，而不是静默生成一份
  配置错误的 harness。
</p>
</body>
</html>
"""


_DOMAIN_HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{mod} 端口-时钟域映射表</title>
<style>
  body {{ font: 14px/1.6 -apple-system, "Segoe UI", "Noto Sans SC", sans-serif;
          margin: 2rem auto; max-width: 1100px; padding: 0 1rem; color: #1f2328; }}
  @media (prefers-color-scheme: dark) {{ body {{ color: #e6edf3; background: #0d1117; }} }}
  h1 {{ font-size: 1.5rem; margin-bottom: .2rem; }}
  .sub {{ color: #656d76; margin-bottom: 1.5rem; }}
  table {{ border-collapse: collapse; width: 100%; margin: 1rem 0;
           border: 1px solid #d0d7de; }}
  th, td {{ border: 1px solid #d0d7de; padding: .45rem .7rem; text-align: left; }}
  th {{ background: #f6f8fa; font-weight: 600; }}
  @media (prefers-color-scheme: dark) {{ th {{ background: #161b22; }} }}
  td.mono, th.mono {{ font-family: ui-monospace, Menlo, monospace; }}
  .dom {{ font-weight: 600; }}
  .badge {{ padding: .05rem .45rem; border-radius: .6rem; font-size: .78rem;
            border: 1px solid currentColor; }}
  .ev {{ font-size: .85rem; color: #656d76; }}
  code {{ background: #eff1f3; padding: .1rem .3rem; border-radius: 3px; }}
  @media (prefers-color-scheme: dark) {{ code {{ background: #21262d; }} }}
</style>
</head>
<body>
<h1>{mod} · 端口-时钟域映射表</h1>
<div class="sub">共 {n_ports} 个端口，归属 {n_domains} 个时钟域。由
<code>emit_harness</code> 从 <code>always</code> 块的敏感列表与复位条件反推。</div>
<table>
<thead><tr>
<th class="mono">端口</th><th>方向</th><th class="mono">时钟域</th>
<th>可信度</th><th>被谁门控</th><th>证据</th>
</tr></thead>
<tbody>
{rows}
</tbody>
</table>
</body>
</html>
"""


def render_domain_map_html(plan: HarnessPlan) -> str:
    """生成「端口 → 时钟/复位域」映射表的 HTML。

    ## 为什么需要（审计 P1）

    LLM 做接口分解时必须知道**每个端口归属哪个时钟域、哪些控制输入影响
    数据通路** —— 仅靠扁平端口列表容易漏掉使能条件或搞错时钟域。

    `extract_interfaces` 已经算出 `clock_domains`（每个端口 -> 域 +
    confidence + evidence + gated_by），但**只在 JSON 里**，人/LLM 要翻
    嵌套结构才能读。做成一张表（沿用 cfg 端口表的风格）让"哪个端口在哪个
    域、可信度多高"一眼扫完。

    ## low confidence 为什么也要显示

    `pclk` 自己的 domain 判据是 `low`（时钟端口不写在 always 块里，是从
    敏感列表反推的）。把 low 标出来比隐藏它更诚实 —— 使用者知道"这几个
    是推断的，其余是确证的"，而不是拿到一张看起来全部确证的表。
    """
    import html as _html

    cd = plan.clock_domains or {}
    doms: Dict[str, List[Dict[str, Any]]] = {}
    for b in plan.bindings:
        info = cd.get(b.port) or {}
        domain = str(info.get("domain") or "(unknown)")
        conf = str(info.get("confidence") or "none")
        doms.setdefault(domain, []).append({
            "port": b.port,
            "direction": b.direction,
            "confidence": conf,
            "evidence": str(info.get("evidence") or ""),
            "gated_by": [str(x) for x in (info.get("gated_by") or [])],
            "how": b.how,
        })

    _conf_color = {"high": "#3fb950", "low": "#d29922", "none": "#8b949e"}
    rows: List[str] = []
    for domain in sorted(doms):
        for e in doms[domain]:
            color = _conf_color.get(e["confidence"], "#8b949e")
            gated = ("、".join(f"<code>{_html.escape(g)}</code>"
                               for g in e["gated_by"]) or "—")
            rows.append(f"""<tr>
<td class="mono">{_html.escape(e['port'])}</td>
<td>{_html.escape(e['direction'])}</td>
<td><span class="dom">{_html.escape(domain)}</span></td>
<td><span class="badge" style="color:{color};border-color:{color}44">{e['confidence']}</span></td>
<td>{gated}</td>
<td class="ev">{_html.escape(e['evidence'])}</td>
</tr>""")

    n_ports = sum(len(v) for v in doms.values())
    return _DOMAIN_HTML_TMPL.format(
        mod=_html.escape(str(plan.module_name)),
        n_ports=n_ports,
        n_domains=len(doms),
        rows="\n".join(rows),
    )


def render_cfg_table_html(plan: HarnessPlan) -> str:
    """生成 cfg 端口表的 HTML（调用方可以直接打开/归档/转发）。

    ## 为什么需要这个文件

    `cfg_values` 是**按端口名**传的 dict。真实 DUT 有十几个 cfg 口时，调用方
    （尤其是 LLM）只能靠翻 `extract_interfaces` 的 JSON 去猜有哪些口、各多宽。
    猜错的代价很高：端口名拼错会静默退回 `1'b1` 保活（changelog 225 里
    `E109` 就是为了拦这个），而位宽猜错会被 SystemVerilog 静默截断。

    一张表把三件事一起说清：**有哪些 cfg 口、各多宽、这次取了什么值**。
    表格而不是 JSON，是因为"人核对配置"是视觉任务 —— 一眼扫过去就能发现
    "cfg_mode 我写的是 3，表里怎么是 1"。
    """
    import html as _html

    # 收集所有 cfg 接口里的 DUT input
    rows_html: List[str] = []
    cfg_ports: List[Dict[str, Any]] = []
    for iface in plan.interfaces:
        if str(iface.get("kind") or "") != "generic":
            continue
        if str(iface.get("protocol") or "") != "cfg":
            continue
        group = str(iface.get("group") or "(no prefix)")
        rm = iface.get("role_map") or {}
        # **同组全部 cfg 口**：`role_map` 只装得下一个（dict 单值），
        # 其余在 `cfg_ports` 里。只用 `rm.values()` 会让表格漏掉端口，
        # 而表格漏报比不生成更危险 —— 用户照着表核对，看不见的端口
        # 会一直保持保活值而他以为已经配好了。
        _port_names: List[str] = []
        for _cand in list(rm.values()) + list(iface.get("cfg_ports") or []):
            _cand = str(_cand or "")
            if _cand and _cand not in _port_names:
                _port_names.append(_cand)
        for port in _port_names:
            port = str(port or "")
            if not port or _dir_of(plan, port) != "input":
                continue
            width = 1
            for b in plan.bindings:
                if b.port == port:
                    width = max(1, int(b.width or 1))
                    break
            given = (plan.cfg_values or {}).get(port)
            cfg_ports.append({"port": port, "width": width, "group": group,
                              "value": given})

    for _cp in cfg_ports:
        _port = _cp["port"]
        _w = _cp["width"]
        if _cp["value"] is None:
            _val_cell = "<span class=\"default\">1'b1（保活，未指定）</span>"
            _src = "<span class=\"default\">默认</span>"
            _row_cls = ""
        else:
            _iv = _cp["value"]
            try:
                _hex = f"0x{int(_iv):X}"
            except (TypeError, ValueError):
                _hex = str(_iv)
            _val_cell = (f"<b>{_html.escape(str(_iv))}</b> "
                         f"<span class=\"mono\">({_html.escape(_hex)})</span>")
            _src = "<span class=\"badge\" style=\"color:#3fb950\">cfg_values</span>"
            _row_cls = " class=\"set\""
        _max = (1 << _w) - 1 if _w > 1 else 1
        rows_html.append(
            f"<tr{_row_cls}>"
            f"<td class=\"mono\"><b>{_html.escape(_port)}</b></td>"
            f"<td class=\"mono\">{_w} bit</td>"
            f"<td class=\"mono\">{_html.escape(_cp['group'])}</td>"
            f"<td class=\"mono\">{_val_cell}</td>"
            f"<td>{_src}</td>"
            f"<td>最大值 <code>{_max}</code></td>"
            f"</tr>")

    if not rows_html:
        rows_html.append(
            "<tr><td colspan=\"6\" class=\"default\">"
            "本模块没有识别到 cfg 类输入端口。</td></tr>")

    # 警告面板：只列"值得人注意"的部分，不把所有情况都堆上去
    warns: List[str] = []
    _n_set = sum(1 for c in cfg_ports if c["value"] is not None)
    if cfg_ports and not _n_set:
        warns.append(
            "本次<b>没有</b>指定任何 <code>cfg_values</code>：所有配置口都在用 "
            "保活常量 <code>1'b1</code>。这只能证明「端口不悬空」，"
            "<b>不代表</b> DUT 运行在你期望的配置模式下。"
            "多模式设计请显式传值。")
    _unk_present = [c for c in cfg_ports if c["value"] is None]
    if _n_set and _unk_present:
        warns.append(
            f"有 {len(_unk_present)} 个配置口未指定，保持保活值："
            + "、".join(f"<code>{_html.escape(c['port'])}</code>"
                        for c in _unk_present)
            + "。如果这些口影响数据通路，报告里的 checks 不能证明对应分支正确。")
    warn_html = ""
    if warns:
        warn_html = ("<div class=\"warn\">" + "<br><br>".join(warns) + "</div>")

    _example_vals = ", ".join(
        f"'{c['port']}': {c['value'] if c['value'] is not None else 1}"
        for c in cfg_ports[:4]) or "'cfg_mode': 3"
    example = (f"emit_harness(rtl_file=..., out_dir=...,\n"
               f"              cfg_values={{{_example_vals}}})")

    return _CFG_HTML_TMPL.format(
        mod=_html.escape(str(plan.module_name)),
        warn=warn_html,
        rows="\n".join(rows_html),
        example=_html.escape(example),
    )


def tool_emit_harness(
    rtl_file: str,
    out_dir: str,
    module_name: Optional[str] = None,
    backend: str = "iverilog",
    filelist: Optional[str] = None,
    include_deps: bool = True,
    stub_unresolved: bool = False,
    project_root: Optional[str] = None,
    param_overrides: Optional[Dict[str, Any]] = None,
    phases: Optional[List[Dict[str, Any]]] = None,
    cocotb: bool = False,
    cfg_values: Optional[Dict[str, Any]] = None,
    cfg_seq: Optional[List[Dict[str, Any]]] = None,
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
      * `cocotb=True` 时**额外**产出 cocotb Python 层（三件套：测试、
        启动脚本、事务日志模块），见 `emitters/cocotb_harness.py`。
        纯 SV harness 的激励写死在 SV 里，要加功能检查就得改 SV；cocotb 层
        让 LLM 只写高层 Python 激励与 golden model 比对。**生成零依赖**：
        没装 cocotb 也能生成并静态校验产物，只有真正运行才需要。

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
                                 filelist=filelist,
                                 param_overrides=param_overrides)
    if not ex.get("ok"):
        return err_result("emit_harness",
                          f"extract_interfaces failed: {ex.get('error')}")
    mods = (ex.get("data") or {}).get("modules") or []
    if not mods:
        return err_result("emit_harness",
                          f"no module found in {rtl_file}")
    mod = mods[0]
    mname = str(mod.get("module_name") or "dut")

    # **只把"模块真的声明过"的参数写进例化**。
    #
    # `extract_interfaces` 已在 `applied_param_overrides` 里剔除了未声明的
    # 参数名（并保留 `_unknown_param_overrides_` 回执）。这里必须用过滤后的
    # 结果，而不是调用方原始传入的 `param_overrides` —— 否则 `#(.NOSUCH(8))`
    # 会照抄进生成物，导致 harness **编译失败**：
    #
    #     tb_dut_harness.sv:37: error: parameter `NOSUCH` not found in `dut`
    #
    # 错误指向生成的文件，根因却是调用参数。优先用 extract 已算好的结果，
    # 显式传参只在没有 applied 信息时兜底（保持旧调用路径可用）。
    _applied = dict(mod.get("applied_param_overrides") or {})
    _unknown_params = [str(x) for x in (_applied.pop("_unknown_param_overrides_", []) or [])]
    if _applied or _unknown_params:
        _effective_overrides: Optional[Dict[str, Any]] = _applied
    else:
        _effective_overrides = param_overrides
    plan = plan_harness(mod, param_overrides=_effective_overrides, phases=phases,
                        cfg_values=cfg_values, cfg_seq=cfg_seq)
    if plan.cfg_value_errors:
        # **配置值有错必须整体失败**，不能"警告 + 照常生成"。生成物会拿
        # 保活常量（1'b1）继续跑，`errs=0` 看起来全绿，而寄存器里是你没
        # 期望的值 —— 这是最难排查的一类假通过（配置错了，但仿真通过了）。
        return err_result(
            "emit_harness",
            "cfg_values rejected: " + " | ".join(plan.cfg_value_errors),
            diagnostics=[{
                "severity": "ERROR", "code": "E109",
                "path": "cfg_values",
                "message": "; ".join(plan.cfg_value_errors),
            }],
        )
    notes: List[str] = []
    if _unknown_params:
        notes.append(
            f"parameter override(s) {_unknown_params} were NOT applied: the module "
            f"'{mname}' does not declare them. They are omitted from the DUT "
            f"instantiation `#(...)` - emitting them would make the generated "
            f"harness fail to elaborate (`parameter ... not found`). Declared "
            f"parameters: {sorted((mod.get('parameters') or {}))}.")

    # ---- phases 语义错误：显式拒绝，不生成"能跑但验证错东西"的 harness ----
    # 这是本模块一贯的口径（同零悬空自检、同 V120 的后端切换说明）：宁可
    # 显式失败，也不交付一个看起来成功、实际没验证调用方以为在验证的东西。
    if plan.phase_errors:
        return err_result(
            "emit_harness",
            f"invalid `phases` plan for {mname}: {len(plan.phase_errors)} "
            f"problem(s).\n  - " + "\n  - ".join(plan.phase_errors) +
            "\nRefusing to emit: a bad phase plan still compiles and still "
            "reports errs=0, so the harness would silently verify something "
            "other than what the plan describes.",
            data={"module_name": mname,
                  "phase_errors": list(plan.phase_errors),
                  "modelled_interfaces": sorted(
                      str(i.get("iface_id") or "")
                      for i in plan.interfaces if i.get("iface_id"))})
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

    # 运行脚本：补齐依赖闭包、include 目录、宏定义、vendor_stub 与 VHDL 混合语言检测
    rp = _P(rtl_file).resolve()
    script = _P(od / f"run_{mname}_harness.sh")
    _hdr_exts = {".vh", ".svh"}
    _vhdl_exts = {".vhd", ".vhdl"}
    deps: List[str] = []
    inc_dirs: List[str] = []
    defines_flags: List[str] = []
    stubbed_modules: List[str] = []
    vhdl_deps: List[str] = []

    if filelist:
        try:
            from ..project_context import ProjectContext
            ctx = ProjectContext.from_filelist(filelist)
            for fstr in ProjectContext.rtl_file_strs(ctx):
                fp = _P(fstr)
                if fp.suffix.lower() in _vhdl_exts:
                    vhdl_deps.append(str(fp))
                elif fp.suffix.lower() not in _hdr_exts:
                    deps.append(str(fp))
            for idir in (ctx.include_dirs or []):
                if str(idir) not in inc_dirs:
                    inc_dirs.append(str(idir))
            for _d in (ctx.defines or []):
                # **必须给 shell 加引号**。filelist 里的 `+define+` 是可控输入，
                # 而 define 值可以是任意文本。实测可执行的注入：
                #   +define+EVIL=$(touch /tmp/PWNED)
                # 生成 `-DEVIL=$(touch /tmp/PWNED)` 后被 bash 求值，真的创建了
                # 文件（已实测确认）。inc_dirs / 文件列表都加了引号，只有这里漏了。
                # 用双引号包住整个 flag：`-D"NAME=VALUE"` 对 iverilog/verilator
                # 等价于 `-DNAME=VALUE`，而 shell 不再解释 $() / 反引号 / 分号。
                _dv = str(_d).replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
                defines_flags.append(f'-D"{_dv}"')
        except Exception:      # noqa: BLE001 - filelist 坏不该阻断 harness
            pass

    if include_deps:
        try:
            from ..repo_indexer import tool_resolve_deps
            _proot = _P(project_root).resolve() if project_root else _guess_project_root(rp)
            _dep_res = tool_resolve_deps(
                target_module=mname,
                project_root=str(_proot),
                stub_unresolved=stub_unresolved,
                stub_dir=str(od / "stubs"),
            )
            if _dep_res.get("ok"):
                _dd = _dep_res.get("data") or {}
                for rel in (_dd.get("rtl_files") or []):
                    _fp = (_proot / rel).resolve() if not _P(rel).is_absolute() else _P(rel)
                    if not _fp.is_file():
                        continue
                    if _fp.suffix.lower() in _vhdl_exts:
                        if str(_fp) not in vhdl_deps:
                            vhdl_deps.append(str(_fp))
                    elif _fp.suffix.lower() not in _hdr_exts:
                        deps.append(str(_fp))
                for rel in (_dd.get("all_files") or []):
                    _fp = (_proot / rel).resolve() if not _P(rel).is_absolute() else _P(rel)
                    if _fp.is_file() and _fp.suffix.lower() in _vhdl_exts and str(_fp) not in vhdl_deps:
                        vhdl_deps.append(str(_fp))
                for rel in (_dd.get("header_files") or []):
                    _hp = (_proot / rel).resolve() if not _P(rel).is_absolute() else _P(rel)
                    _pdir = str(_hp.parent)
                    if _pdir not in inc_dirs:
                        inc_dirs.append(_pdir)
                for _sf in (_dd.get("stub_files") or []):
                    _sfp = _P(_sf).resolve()
                    if _sfp.is_file():
                        deps.append(str(_sfp))
                stubbed_modules = list(_dd.get("stubbed_modules") or [])
        except Exception:      # noqa: BLE001 - 依赖解析失败不阻断单文件 harness
            pass

    if vhdl_deps:
        notes.append(
            f"mixed-language dependency detected: {len(vhdl_deps)} VHDL file(s) "
            f"({[_P(v).name for v in vhdl_deps]}) are in the dependency closure. "
            f"Neither iverilog nor verilator compiles VHDL natively — consider "
            f"stub_unresolved=True or a mixed-language simulator (GHDL+Verilator / "
            f"VCS / Questa / Xcelium)."
        )

    # interface/package 定义文件排在 DUT 之前
    _svif_files: List[str] = []
    for _b in plan.bindings:
        if _b.how == "sv_interface":
            it = str((_b.sv_interface or {}).get("interface_type") or "")
            if it:
                _cand = rp.parent / f"{it}.sv"
                if _cand.is_file():
                    _svif_files.append(str(_cand.resolve()))
    # 去重并确保 DUT 文件存在且不重复
    _ordered_deps: List[str] = []
    for _d in (_svif_files + deps + [str(rp)]):
        if _d not in _ordered_deps:
            _ordered_deps.append(_d)
    _all_deps = " ".join(f'"{d}"' for d in _ordered_deps)
    # **iverilog 与 verilator 的 -I 语法不同，不能共用一份拼接**：
    #   iverilog : `-I "dir"`（分离参数，引号包住路径）—— 实测可用
    #   verilator: `-I<dir>`（**紧贴**，不允空格）—— 分离会被当作输入源文件，
    #              报 `%Error: Cannot find file containing module: .../inc`
    # 这个分歧造成的症状极具误导性：错误说"找不到包含模块的文件 .../inc"，
    # 看起来像 include 路径配错，实际是 -I 的写法不对。实测确认（同一份
    # filelist，iverilog 通路正常、verilator 通路必红）。
    _inc_flags = " ".join(f'-I "{d}"' for d in inc_dirs)
    _inc_flags_vlt = " ".join(f'-I"{d}"' for d in inc_dirs)
    # 兜底：即便上面的构造漏了，也不允许未加引号的 define 进脚本
    _def_flags = " ".join(
        f if f.startswith('-D"') else '-D"' + f[2:].replace('"', '\\"') + '"'
        for f in defines_flags)
    _extra_flags = " ".join(x for x in (_inc_flags, _def_flags) if x)
    _extra_flags_vlt = " ".join(x for x in (_inc_flags_vlt, _def_flags) if x)
    if backend == "verilator":
        _body = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            "VLT=\"${VERILATOR:-verilator}\"\n"
            f'OUT="$HERE/obj_{mname}"\n'
            'mkdir -p "$OUT"\n'
            f'VLT_ARGS=(-Wno-fatal -Wno-TIMESCALEMOD --top-module {top} '
            f'-Mdir "$OUT" --binary)\n'
            f'"$VLT" "${{VLT_ARGS[@]}}" {_extra_flags_vlt} {_all_deps} '
            f'"$HERE/{top}.sv"\n'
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
            f'"$IVL" -g2012 {_extra_flags} -o "$OUT/{top}.vvp" {_all_deps} "$HERE/{top}.sv"\n'
            f'"$VVP" "$OUT/{top}.vvp"\n'
        )
    script.write_text(_body, encoding="utf-8")
    import os as _os
    import stat as _stat
    _os.chmod(script, _os.stat(script).st_mode
              | _stat.S_IXUSR | _stat.S_IXGRP | _stat.S_IXOTH)

    # ---- cocotb Python 层（可选）----
    # 只在需要时才写：默认产出保持"纯 SV、零 Python 依赖"，因为多数调用方
    # 只想拿到一个能跑的 harness。要往上补高层协同激励/golden model 时才
    # 打开 —— 那时 SV 降级为纯容器，行为全在 Python。
    _cocotb_arts: Dict[str, Any] = {}
    if cocotb:
        from .cocotb_harness import emit_cocotb_artifacts
        try:
            _cocotb_arts = emit_cocotb_artifacts(
                plan, od,
                sources=_ordered_deps,
                includes=inc_dirs,
                defines=[_strip_define_flag(d) for d in defines_flags],
                # 含 SV interface 端口时必须 verilator（同 SV harness 的硬约束）
                simulator="verilator" if _has_svif else "icarus",
                sv_harness=str(tb_path),
            )
        except OSError as exc:      # 磁盘/权限问题不该吞掉已生成的 SV harness
            notes.append(
                f"cocotb layer requested but could not be written ({exc}). "
                f"The SV harness above is complete and runnable.")
        else:
            notes.append(
                "cocotb layer emitted: drive the DUT from Python "
                f"(cd {od} && python {_P(_cocotb_arts['cocotb_runner']).name}). "
                "Requires the `cocotb` package at RUN time only - generation "
                "itself has no cocotb dependency.")

    # ---- cfg 端口表 HTML ----
    # 与 harness 一起产出：调用方（尤其 LLM）改 cfg_values 时不用去翻
    # extract_interfaces 的 JSON 猜端口名与位宽。写失败不应让已生成的
    # harness 报废（同 cocotb 层的处理口径）。
    _cfg_html_path: Optional[str] = None
    try:
        _cfg_html_path = str(od / f"{mname}_cfg.html")
        (od / f"{mname}_cfg.html").write_text(
            render_cfg_table_html(plan), encoding="utf-8")
    except OSError as exc:
        notes.append(f"cfg table HTML could not be written ({exc}); "
                     f"the harness itself is complete.")

    # **端口-时钟域映射表**（审计 P1）：LLM 分解接口必须知道每个端口归属
    # 哪个时钟域、被谁门控 —— 只看扁平端口列表会漏使能条件或搞错时钟域。
    # 与 cfg 表同一套基础设施（写失败不拖垮 harness）。
    _dom_html_path: Optional[str] = None
    try:
        _dom_html_path = str(od / f"{mname}_domains.html")
        (od / f"{mname}_domains.html").write_text(
            render_domain_map_html(plan), encoding="utf-8")
    except OSError as exc:
        notes.append(f"domain map HTML could not be written ({exc}); "
                     f"the harness itself is complete.")

    _driven_iface_count = int(plan.driven_iface_count)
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
                          "sim_script": str(script),
                          **({"cfg_table": _cfg_html_path}
                             if _cfg_html_path else {}),
                          **({"domain_map": _dom_html_path}
                             if _dom_html_path else {}),
                          **({"cocotb": _cocotb_arts} if _cocotb_arts else {})},
            "interfaces": plan.interfaces,
            "unmodeled_ports": plan.unmodeled,
            "bindings": [b.as_dict() for b in plan.bindings],
            "clocks": plan.clocks,
            "resets": plan.resets,
            # 每个 phase 实际绑定到哪些接口/驱动。**空 phases 时为空列表**。
            # 目的是让调用方能核对"我声明的编排"与"实际跑的东西"是否一致 ——
            # 只看生成物里一行 `// Phase 0: config` 是不够的（它可能是空阶段）。
            "phase_bindings": plan.phase_bindings,
            "resolved_deps": _ordered_deps,
            "include_dirs": inc_dirs,
            "stubbed_modules": stubbed_modules,
            "vhdl_deps": vhdl_deps,
            "param_overrides": plan.param_overrides,
            # **本次到底驱动了几个接口**。0 表示"一个都没驱动"，此时
            # `checks` 必然为 0 —— 让调用方分得清"漏计"与"确实没驱动"。
            "driven_iface_count": int(plan.driven_iface_count),
            # 报告必须如实说明边界，否则 PASS 会被误读成功能正确
            "verifies": [
                "every DUT port is connected (zero dangling)",
                "all clock domains toggle (never tied off)",
                # **不能无条件声称"每个接口都收到激励"**。当没有接口被驱动
                # （只有 partial_handshake、或全部 drive=None）时，这句话与
                # `checks=0` 直接矛盾 —— 实测一个只含 partial_handshake 的 DUT
                # 跑出 `HARNESS_DONE checks=0 errs=0`，而 verifies 仍宣称
                # "each ... interface receives structural stimulus"。
                #
                # 报告自相矛盾比少写一句更糟：调用方会挑其中一句相信。所以按
                # 实际情况给出**条件化**的表述。
                ("each bus/generic interface receives structural stimulus"
                 if _driven_iface_count else
                 "NOTHING was driven: no interface had a usable driver "
                 "(all partial/unsupported), so checks=0 and no stimulus "
                 "reached the DUT"),
                "no multi-driver conflict (DUT outputs are read, not driven)",
                # 同一条"按实际情况表述"的规则：零驱动时**不会有任何传输**，
                # 此时声称"每次成功传输都被记录"是空话（实测 0 条 HARNESS_TXN）。
                # 前一句已经说了 NOTHING was driven，这里再补一句会让报告看起来
                # 像"记录了东西，只是没比对" —— 比不说更误导。
                # 措辞要跟 218/220 的新口径一致：**记录 ≠ 核对**。全 X 的
                # 观测也会产生 TXN 行（数据字段是 xx），但它不计入 checks。
                # 声称"每次成功传输都被记录"而不说"记录可能未验证"，会让
                # 读者把 TXN 行数当成功次数 —— 那是 218 修掉的那个假通过
                # 的读法。
                ("every successful transfer is recorded as a HARNESS_TXN JSON "
                 "line; count only lines whose payload is not `x` as verified "
                 "transfers (parse with parse_harness_transactions, compare "
                 "with compare_transactions)"
                 if _driven_iface_count else
                 "NO transaction is recorded either (nothing was driven, so no "
                 "handshake can succeed) - do not expect HARNESS_TXN lines"),
            ],
            "does_not_verify": [
                "data transformation correctness - the harness RECORDS "
                "transactions but has no reference model; compare them "
                "yourself against your golden model's expectation "
                "(compare_transactions(txns, expected) does the diff)",
                # 218/220 的分工：`checks` 只数核对到的确定值，`drives` 数执行
                # 过的驱动动作。一个 `checks>0` 的运行不覆盖没有观测路径的
                # 接口（例如只脉冲 start 的 ctrl_status、纯配置口）。
                "interfaces that were DRIVEN but have no observable output: "
                "they contribute to `drives`, not to `checks` - a run can be "
                "green while those interfaces were never checked",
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
def parse_harness_transactions(log_text: str, *,
                               observed_only: bool = True) -> List[Dict[str, Any]]:
    """从 harness 的 stdout 里解析出事务记录。

    ## `observed_only`：默认只返回**带数据**的观测事务

    生成物会打两类 `HARNESS_TXN` 行：

      * `"observed": true` + `"data": "<hex>"` —— 握手完成且读到了载荷；
      * `"observed": false`                 —— 握手完成了，但该接口没有数据
        角色（例如只暴露 valid/ready）。这类记录证明"发生了一次握手"，
        **却没有携带任何可核对的值**。

    旧实现把两者一起返回，调用方拿 `compare_transactions(txns, expected)`
    时数量必然对不上（实测 12 条记录里 6 条不含 data，比对报"传输数量
    不符" —— 根因是调用方把不含数据的记录当成了事务，而报告只字未提）。

    默认只返回观测事务，与 `checks` 的口径一致（"核对到的确定值"）。
    需要看全部握手事件时传 `observed_only=False`。
    """
    return _parse_txn_log(log_text, observed_only=observed_only)


def _parse_txn_log(log_text: str, *,
                   observed_only: bool = True) -> List[Dict[str, Any]]:
    """`parse_harness_transactions` 的实现体（保留旧文档字符串结构）。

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
            _dv = rec.get("data")
            if isinstance(_dv, str):
                _s = _dv.strip()
                rec["data_hex"] = _s.lower()
                if re.fullmatch(r"[0-9a-fA-F]+", _s):
                    rec["data"] = int(_s, 16)
                else:
                    rec["has_unknown"] = True
            # **`observed` 显式字段优先，缺失时退回"有没有 data"的推断**
            # （旧生成物没有这个字段，不能让它们突然全部消失）。
            _obs = rec.get("observed")
            if _obs is None:
                _obs = ("data" in rec)
            if observed_only and not _obs:
                continue
            rec["observed"] = bool(_obs)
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
    def _norm(val: Any) -> Any:
        if isinstance(val, str):
            _s = val.strip()
            if _s.lower().startswith("0x") and re.fullmatch(r"0[xX][0-9a-fA-F]+", _s):
                return int(_s, 16)
            if re.fullmatch(r"[0-9a-fA-F]+", _s) and any(c in "abcdefABCDEF" for c in _s):
                return int(_s, 16)
        return val

    # **空 keys / 全不存在的 keys 必须拒绝**，否则比对退化成"什么都不比"。
    #
    # `_sig()` 对缺失字段返回 None，于是 keys 里全是 `rec.get(k)` 取不到的名字
    # 时，每条记录都变成同一个 `(None, None, ...)` —— 任意两份事务列表都会
    # "完全相等"，`ok=True`。实测：
    #
    #     compare_transactions([{iface:a,data:1}, {iface:b,data:2}],
    #                          [{iface:z,data:99}, {iface:y,data:98}],
    #                          keys=())        -> ok=True, matched=2
    #     compare_transactions(..., keys=("nosuchfield",)) -> ok=True
    #
    # 这是最危险的一类假通过：调用方以为做了比对、工具也回了 ok，实际一个
    # 字段都没比。参考模型全错也会通过。
    #
    # 拒绝而不是"回退到默认 keys"：调用方显式传了 keys，说明它想比特定字段；
    # 那个字段不存在是**调用方的错误**，静默改判据会让它永远不知道自己的
    # 参考模型其实没被检查。
    _keys = tuple(str(k) for k in keys)
    if not _keys:
        result_empty: Dict[str, Any] = {
            "ok": False, "matched": 0,
            "total_expected": len(expected), "total_actual": len(actual),
            "first_mismatch": {
                "index": 0,
                "reason": ("keys is empty: nothing would be compared, so every "
                           "transaction pair would trivially match. Pass at least "
                           "one field name (default is ('iface', 'data'))."),
            },
            "keys": [],
        }
        return result_empty
    # **两边都没有事务时直接判等**：空序列 == 空序列，这是有效结论。
    # 此时字段存在性无从判断（一条记录都没有），不能因此报"字段不存在"——
    # 那会把合法的"两边都空"变成失败。
    if not actual and not expected:
        return {
            "ok": True, "matched": 0,
            "total_expected": 0, "total_actual": 0,
            "first_mismatch": None, "keys": list(_keys),
        }
    _present = {k for k in _keys
                if any(k in (r or {}) for r in list(actual) + list(expected))}
    _missing = [k for k in _keys if k not in _present]
    if _missing:
        return {
            "ok": False, "matched": 0,
            "total_expected": len(expected), "total_actual": len(actual),
            "first_mismatch": {
                "index": 0,
                "reason": (f"key(s) {_missing} appear in NO transaction on either "
                           f"side, so those fields cannot be compared. Available "
                           f"fields: "
                           f"{sorted({k for r in list(actual) + list(expected) for k in (r or {})})}. "
                           f"Refusing to report a pass on fields that do not exist."),
            },
            "keys": list(_keys),
        }

    # **含 X/Z 的载荷不能参与"相等"判定**：`x` 与 `x` 相等等于
    # "未定义 == 未定义"，一个什么都没核对到的比对会 `ok=True`
    # （实测 changelog 221：两边都是 `xxxxxxxx` 时返回 ok=True, matched=1）。
    #
    # 这与 218/220 同一条原则：**未定义不是值**。整条记录里只要有一个
    # X 载荷，就该报"实际侧无法比对"，而不是拿它去和参考模型配对。
    _x_idx = [i for i, r in enumerate(actual)
              if any(str((r or {}).get(k, "")).strip().lower().find("x") >= 0
                     or str((r or {}).get(k, "")).strip().lower().find("z") >= 0
                     for k in _keys if k == "data")]
    if _x_idx:
        return {
            "ok": False,
            "matched": 0,
            "total_expected": len(expected),
            "total_actual": len(actual),
            "first_mismatch": {
                "index": _x_idx[0],
                "reason": ("the actual transaction carries `x`/`z` in its payload, "
                           "so it has no defined value to compare. `x == x` is NOT "
                           "a match - it means the DUT drove nothing readable. "
                           "Fix the DUT/reset so the payload is defined, or "
                           "exclude those interfaces from this comparison."),
                "actual": dict(actual[_x_idx[0]] or {}),
            },
            "keys": list(_keys),
        }

    def _sig(rec: Dict[str, Any]) -> Tuple[Any, ...]:
        return tuple(_norm(rec.get(k)) if k == "data" else rec.get(k) for k in _keys)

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


def tool_compare_harness_transactions(
    actual_log: Optional[str] = None,
    actual_txns: Optional[List[Dict[str, Any]]] = None,
    expected_txns: Optional[List[Dict[str, Any]]] = None,
    keys: Optional[List[str]] = None,
    include_unobserved: bool = False,
) -> Dict[str, Any]:
    """MCP 工具入口：解析 HARNESS_TXN 仿真日志并与 golden model 期望事务比对。

    `include_unobserved` 默认为 False：只比对**带数据**的观测事务。生成物对
    没有 data 角色的接口也会打 `HARNESS_TXN`（仅证明握手发生），把它们混进
    比对会让数量不符、报"传输数量不符"而根因是记录语义不同
    （changelog 221）。需要看全部握手事件时置 True。
    """
    from ..core.types import err_result, ok_result

    if actual_txns is None and actual_log is None:
        return err_result(
            "compare_harness_transactions",
            "Provide either actual_log (raw simulation stdout) or actual_txns (parsed list).",
        )
    parsed = (list(actual_txns) if actual_txns is not None
              else parse_harness_transactions(actual_log or "",
                                              observed_only=not include_unobserved))
    if expected_txns is None:
        return ok_result(
            "compare_harness_transactions",
            {
                "parsed_count": len(parsed),
                "transactions": parsed,
                "compared": False,
                "include_unobserved": bool(include_unobserved),
            },
        )
    cmp_keys = tuple(keys) if keys else ("iface", "data")
    diff = compare_transactions(parsed, expected_txns, keys=cmp_keys)
    return ok_result(
        "compare_harness_transactions",
        {
            "parsed_count": len(parsed),
            "compared": True,
            **diff,
        },
    )

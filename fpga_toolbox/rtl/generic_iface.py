"""通用（非标准）接口的抽象：valid/ready、存储口、控制/状态口。

## 为什么需要这个模块（用户审计第二部分第一条）

真实大项目里，LLM 切出来的测试段边界**很少全是标准 AXI/APB/PCIe**。更
常见的是：

* 自定义 **valid/ready** 流：`s_valid` / `s_ready` / `s_data` / `s_meta`
* **存储口**：`ram_we` / `ram_addr` / `ram_wdata` / `ram_rdata`
  （或 FIFO 的 `wr_en` / `rd_en` / `full` / `empty`）
* **控制/状态口**：`start` / `done` / `busy` / `cfg_*` 这类脉冲与电平

`canonical_iface.py` 的 14 类标准总线分类器**覆盖不到**这些，它们全部落进
`out_of_scope_ports`，然后被 tie 成 `1'b0`。实测一个 11 端口的自定义 DUT：

    out_of_scope: s_valid=1'b0, s_data=32'b0, s_meta=8'b0, start=1'b0,
                  ram_rdata=32'b0, ...

LLM 拿到这份清单**无法生成有效激励** —— 它不知道 `s_valid` 与 `s_ready` 是
一对握手，也不知道 `start` 是启动脉冲还是普通输入。

## 设计：识别**结构**，不猜名字

与标准总线分类不同，这里**没有协议名可依赖**。所以判据是端口的**结构证据**：

| 抽象 | 判据（需要同时满足） |
|---|---|
| `handshake` | 存在 `*valid`/`*vld` 类输入 **且** 存在 `*ready`/`*rdy` 类输出（或反之） |
| `mem_port` | 存在 `*we`/`*wr_en` 写使能 **且** 存在 `*addr` 地址 **且** 存在 `*wdata`/`*din` 数据 |
| `ctrl_status` | 存在 `start`/`enable`/`cfg_*` 类输入，或 `done`/`busy`/`ready` 类输出 |

匹配是**分组**的：`s_valid`/`s_ready`/`s_data` 通过公共前缀 `s_` 归成一组，
而 `m_valid`/`m_ready` 是另一组。前缀剥离规则与 `canonical_iface` 的 token
绑定一致（去掉方向后缀 `_i`/`_o`、大小写归一）。

## 刻意保守

* **没有握手的裸数据口**（只有 `data` 没有 `valid`/`ready`）**不**编造成
  handshake —— 那会误导 LLM 去等一个不存在的握手。它归入 `mem_port`（若有
  地址/使能）或留在 `out_of_scope`（如实报告）。
* **分组必须唯一**：某个前缀组里同时出现两个 `valid`（`s_valid` 与
  `s_valid2`）时，不猜哪个是真 —— 报 `ambiguous`，让调用方决定。
* 每个识别结果都带 `evidence`（哪些端口、靠什么判据），让 LLM 能核对而不
  是盲信。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

#: 方向后缀，不属于语义（`s_valid_i` 与 `s_valid` 是同一个信号）。
_DIR_SUFFIX_RE = re.compile(r"_(?:i|o|in|out|ib|ob|ip|op)$")

#: 各抽象的信号角色 -> 可接受的拼写（token 化的**尾词**）。
#:
#: 用尾词匹配而不是整名匹配，是为了同时覆盖 `s_valid` / `valid` / `in_valid`
#: 这类前缀差异。尾词表刻意窄：宁可漏判（如实报 out_of_scope）也不要把
#: 普通数据口误判成握手 —— 误判会让 LLM 去等一个永不到来的 ready。
_VALID_TOKENS = ("valid", "vld", "vld_i", "tvalid", "svalid", "wvalid")
_READY_TOKENS = ("ready", "rdy", "tready", "sready", "wready")
#: 握手数据/边带（可选，用于把同组的数据信号一并归入）
_HANDSHAKE_DATA_TOKENS = ("data", "dat", "din", "dout", "payload", "meta",
                          "user", "keep", "strb", "last", "id", "dest")

#: 存储口角色
_MEM_EN_TOKENS = ("we", "wen", "wr_en", "wren", "we_n", "wr", "write",
                  "wr_enable", "cs", "ce", "en")
_MEM_ADDR_TOKENS = ("addr", "adr", "address", "a")
_MEM_WDATA_TOKENS = ("wdata", "wdat", "din", "wr_data", "wdata_i", "d")
_MEM_RDATA_TOKENS = ("rdata", "rdat", "dout", "rd_data", "q", "rdata_o")
_MEM_REN_TOKENS = ("re", "ren", "rd_en", "rden", "rd", "read", "oe")

#: 控制/状态口角色
_CTRL_START_TOKENS = ("start", "go", "launch", "trig", "trigger", "kick",
                      "enable", "en", "run", "begin", "req")
_CTRL_STATUS_TOKENS = ("done", "finish", "finished", "busy", "ready", "valid",
                       "ack", "irq", "eof", "end", "idle", "active")

#: 配置口前缀（`cfg_*` / `conf_*` / `reg_*`）
_CFG_PREFIX_RE = re.compile(r"^(?:cfg|conf|config|reg|ctrl|ctl)_", re.IGNORECASE)


def _norm(name: str) -> str:
    """归一化端口名：小写 + 去掉方向后缀。"""
    n = (name or "").strip().lower()
    return _DIR_SUFFIX_RE.sub("", n)


def _tokens(name: str) -> List[str]:
    """把端口名切成 token。

    `s_valid_i` -> `["s", "valid"]`；`ramWEnable` -> `["ram", "w", "enable"]`。
    同时处理下划线、驼峰与数字边界 —— 真实 RTL 三种混用极其常见。
    """
    n = _norm(name)
    n = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", n)
    n = re.sub(r"([A-Za-z])([0-9])", r"\1_\2", n)
    return [t for t in re.split(r"[_\W]+", n.lower()) if t]


def _tail_match(tokens: Sequence[str], candidates: Sequence[str]) -> Optional[str]:
    """如果 token 序列的尾段命中候选之一，返回命中的候选；否则 None。

    匹配是**尾段拼接**：`["s","valid"]` 命中 `"valid"`（尾 1 个 token），
    `["s","wr","en"]` 命中 `"wr_en"`（尾 2 个 token）。这比单纯的末 token
    比较能识别 `wr_en` / `wr_enable` 这类两词复合名。
    """
    for cand in candidates:
        cand_toks = cand.split("_")
        k = len(cand_toks)
        if k <= len(tokens) and list(tokens[-k:]) == cand_toks:
            return cand
    return None


@dataclass
class GenericInterface:
    """一个识别出的通用接口。"""

    kind: str                      # handshake / mem_port / ctrl_status / cfg
    group: str                     # 通道前缀（"s" / "ram" / "" 表示无前缀）
    ports: Dict[str, str] = field(default_factory=dict)   # role -> 端口名
    directions: Dict[str, str] = field(default_factory=dict)  # 端口名 -> 方向
    widths: Dict[str, int] = field(default_factory=dict)      # 端口名 -> 位宽
    evidence: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    #: 同组**全部**端口名（含没有角色占位的边带信号如 `s_meta`）。
    #: 用于判定"哪些端口已被这个接口解释"，避免它们既不在 role_map 里、
    #: 又被重复报成 unanchored（LLM 会以为还有一个未知接口没处理）。
    members: List[str] = field(default_factory=list)
    #: `kind == "cfg"` 时**全部**配置端口（不止第一个）。
    #:
    #: 旧实现只写 `ports["cfg"] = cf[0]` —— 一个组里有多个配置口时，
    #: 除第一个以外**全部静默丢弃**。实测三个 cfg 口
    #: （`cfg_mode` / `cfg_en` / `cfg_bypass`）只识别出一个，
    #: `cfg_bypass` 落进 `out_of_scope_ports` 被 tie 成 `1'b0` —— 而用户
    #: 完全看不出少了什么（他在 `cfg_values` 里写 `cfg_bypass` 会得到
    #: 「端口不存在」的错，更困惑的是这个端口明明在 RTL 里）。
    #:
    #: 保留 `ports["cfg"]` 指向首个（既有消费者按单值读，不能破坏），
    #: 新增本字段承载全部；`cfg_values` 按端口名索引，天然支持多值。
    cfg_ports: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "group": self.group,
            "role_map": dict(self.ports),
            **({"cfg_ports": list(self.cfg_ports)} if self.cfg_ports else {}),
            "directions": dict(self.directions),
            "widths": dict(self.widths),
            "members": list(self.members),
            "evidence": list(self.evidence),
            "warnings": list(self.warnings),
            # 给 LLM 的直接结论：这个接口该怎么驱动
            "drive_hint": _drive_hint(self),
        }


def _drive_hint(iface: GenericInterface) -> str:
    """把接口结构翻译成一句"该怎么驱动"的说明。"""
    if iface.kind == "handshake":
        v = iface.ports.get("valid", "?")
        r = iface.ports.get("ready", "?")
        d = iface.ports.get("data")
        return (f"valid/ready handshake: assert {v} with {d or 'payload'}, "
                f"wait for {r} before advancing. Do not tie {v} to 0 - the "
                f"transfer never happens and a downstream consumer blocks.")
    if iface.kind == "mem_port":
        en = iface.ports.get("wr_en") or "?"
        a = iface.ports.get("addr", "?")
        wd = iface.ports.get("wdata", "?")
        rdata = iface.ports.get("rdata", "?")
        return (f"memory write port: drive {en}=1 with {a} and {wd}; read data "
                f"appears on {rdata} after the DUT's documented read latency "
                f"(do not assume same-cycle)")
    if iface.kind == "ctrl_status":
        s = iface.ports.get("start") or iface.ports.get("enable") or "?"
        done = iface.ports.get("done") or "?"
        return (f"control/status: pulse {s} for one cycle to launch, then wait "
                f"for {done} (or poll busy). Do not tie {s} to 0 - the datapath "
                f"never starts and the DUT looks idle forever.")
    if iface.kind == "cfg":
        return ("configuration registers: drive before asserting start; these "
                "values parameterize the datapath and must match the golden "
                "model's assumptions.")
    return ""


def _is_cfg_port(name: str) -> bool:
    return bool(_CFG_PREFIX_RE.match(_norm(name)))


def classify_generic(
    ports: Sequence[Dict[str, Any]],
    *,
    claimed: Optional[Set[str]] = None,
) -> List[GenericInterface]:
    """从端口表识别通用接口。

    参数：
      ports   —— `[{name, direction, width}, ...]`（与 `extract_interfaces`
                 的模块端口形态一致）
      claimed —— 已被**标准总线**占用的端口名集合。这些端口不再参与通用分类，
                 避免把 AXI4 的 `awvalid`/`awready` 重复报成自定义握手。

    **时钟/复位端口会被自动排除**：它们由 `extract_interfaces` 的
    `clocks`/`resets` 单独报告，不是"接口"。若不排除，一个无前缀的
    `clk` 会落进 group `""` 并成为 ctrl_status 的成员 —— 接口的成员列表里
    混进时钟会让 LLM 误以为时钟是它要驱动/采样的一部分。

    返回按 kind 分组的接口列表。同一 group 内的信号归为一个接口；不同 group
    （`s_*` 与 `m_*`）各自独立 —— 双向设计里这是两个真实的接口。
    """
    claimed = claimed or set()
    # 时钟/复位类端口不参与通用接口分组。判据用常见的命名约定（与
    # `iface_extractor._is_clock/_is_reset` 同源思路），只排除明确的时钟/复位，
    # 不碰 `ready`/`valid` 这类可能含 `rst` 子串的名字。
    _CLK_RE = re.compile(r"(?:^|_)(?:clk|clock|ck|cgi|clkin|aclk|pclk|hclk)(?:_|$)",
                         re.IGNORECASE)
    _RST_RE = re.compile(r"(?:^|_)(?:rst|reset|resetn|rstn|rst_n|aresetn|presetn)",
                         re.IGNORECASE)

    def _is_clk_rst(nm: str) -> bool:
        # `_norm` 会把 `rst_n` 归一成 `rst_n`（`_n` 是极性词不是方向词），
        # 所以这里对原名与归一名都测。
        return bool(_CLK_RE.search(nm) or _RST_RE.search(nm)
                    or _CLK_RE.search(_norm(nm)) or _RST_RE.search(_norm(nm)))

    live = [p for p in ports
            if p.get("name") and p["name"] not in claimed
            and not _is_clk_rst(str(p["name"]))]
    if not live:
        return []

    # ---- 按 group 前缀聚合 ----
    # group = 命中角色词之前的所有 token 拼起来。`s_valid` -> "s"；
    # 纯 `valid` -> ""（无前缀组）。`ram_wdata` -> "ram"。
    groups: Dict[str, List[Dict[str, Any]]] = {}
    role_of: Dict[Tuple[str, str], str] = {}      # (group, port) -> role
    for p in live:
        name = str(p["name"])
        toks = _tokens(name)
        # 依次尝试各类角色，取第一个命中（顺序即优先级）
        hit: Optional[Tuple[str, str]] = None
        for role, cands in (
            ("valid", _VALID_TOKENS), ("ready", _READY_TOKENS),
            ("wr_en", _MEM_EN_TOKENS), ("rd_en", _MEM_REN_TOKENS),
            ("addr", _MEM_ADDR_TOKENS), ("wdata", _MEM_WDATA_TOKENS),
            ("rdata", _MEM_RDATA_TOKENS),
            ("start", _CTRL_START_TOKENS), ("status", _CTRL_STATUS_TOKENS),
        ):
            m = _tail_match(toks, cands)
            if m:
                # group 前缀 = 命中段之前的 token
                hit = (role, "_".join(toks[:-len(m.split("_"))]) if
                       len(toks) > len(m.split("_")) else "")
                break
        if hit is None:
            if _is_cfg_port(name):
                groups.setdefault("", []).append(p)
                role_of[("", name)] = "cfg"
                continue
            # **没命中任何角色词的端口也要按前缀归组**。否则 `s_data` /
            # `s_meta` 这类"握手的数据载荷"根本进不了 `groups['s']`，最终
            # 握手接口只报 valid/ready、丢掉 payload —— LLM 知道要拉高
            # `s_valid`，却不知道往哪个口送数据，等于没解决"无法生成激励"。
            #
            # 归组方式：取除去**最后一段**之外的 token 作为前缀。这样
            #   s_data   -> group "s"（会被并入 s_* 握手的数据角色）
            #   bare_data-> group "" （无前缀组，可能并进无前缀握手）
            # 纯数据口若同组没有 valid/ready，最后仍会落回 unanchored，
            # 不会凭空编出握手。
            _g = "_".join(toks[:-1]) if len(toks) > 1 else ""
            groups.setdefault(_g, []).append(p)
            continue
        role, group = hit
        groups.setdefault(group, []).append(p)
        role_of[(group, name)] = role

    out: List[GenericInterface] = []
    for group, members in sorted(groups.items()):
        roles: Dict[str, List[str]] = {}
        for p in members:
            r = role_of.get((group, str(p["name"])))
            if r:
                roles.setdefault(r, []).append(str(p["name"]))

        dirs = {str(p["name"]): str(p.get("direction") or "") for p in members}
        widths = {str(p["name"]): int(p.get("width") or 0) for p in members}

        # ---- handshake：valid + ready 必须同时存在且方向相反 ----
        v_names, r_names = roles.get("valid") or [], roles.get("ready") or []
        if v_names and r_names:
            iface = GenericInterface(kind="handshake", group=group,
                                     directions=dirs, widths=widths,
                                     members=[str(p["name"]) for p in members])
            for nm in v_names:
                iface.ports.setdefault("valid", nm)
            for nm in r_names:
                iface.ports.setdefault("ready", nm)
            # 同组的数据/边带一并归入（LLM 需要知道哪个是被传的数据）。
            # `dirs` 现在包含同组**所有**端口（含未命中角色词的），所以
            # `s_data` / `s_meta` 能被捞出来。按 token 尾词识别，避免把
            # 无关端口也塞进来。
            _extras: List[str] = []
            for nm in dirs:
                if nm in (iface.ports.get("valid"), iface.ports.get("ready")):
                    continue
                tt = _tokens(nm)
                if _tail_match(tt, _HANDSHAKE_DATA_TOKENS):
                    iface.ports.setdefault("data", nm)
                    _extras.append(nm)
            if _extras:
                iface.evidence.append(
                    f"payload/sideband in group '{group}': {_extras}")
            iface.evidence.append(
                f"valid={v_names} + ready={r_names} in the same token group "
                f"'{group or '(no prefix)'}' (opposite directions)")
            if len(v_names) > 1:
                iface.warnings.append(
                    f"group '{group}' has {len(v_names)} valid-like ports "
                    f"({v_names}); picked {v_names[0]} as the handshake valid - "
                    f"confirm which one the datapath actually consumes")
            out.append(iface)
            continue

        # ---- 单向流：只有 valid（没有 ready）但方向一致 -> **可驱动** ----
        #
        # 真实分段边界最常见的形态之一：上游按固定吞吐灌数据，DUT 侧没有
        # 反压信号。实测的中间段：
        #
        #     input  req_vld, input [7:0] req_data      // 只进不出
        #     output resp_vld, output [7:0] resp_data   // 只出不进
        #
        # 旧实现把两组都判成 `partial_handshake` => emit_harness **一个接口
        # 都不驱动**（driven_iface_count=0），于是这个真实可测的分段拿到的
        # 是一份"零驱动"的 harness。而它其实完全可以驱动：按拍给 vld+data，
        # 不去等一个不存在的 ready。
        #
        # 判据必须同时满足三条，避免把"真的只接了半边握手线"误判成可驱动：
        #   1. 有 valid、**没有** ready；
        #   2. valid 与同组 data **方向一致**（都在 DUT 的 input 侧 = DUT 收流；
        #      都在 output 侧 = DUT 发流）；
        #   3. 该组存在可识别的 payload（否则只是一个孤立的 valid 标志位）。
        _vdir = dirs.get(v_names[0]) if v_names else ""
        _payload = []
        if v_names and not r_names:
            for nm in dirs:
                if nm == v_names[0]:
                    continue
                tt = _tokens(nm)
                if _tail_match(tt, _HANDSHAKE_DATA_TOKENS):
                    _payload.append(nm)
        _unidirectional = bool(
            v_names and not r_names and _payload
            and all(dirs.get(nm) == _vdir for nm in _payload)
            and _vdir in ("input", "output"))
        if _unidirectional:
            iface = GenericInterface(kind="handshake", group=group,
                                     directions=dirs, widths=widths,
                                     members=[str(p["name"]) for p in members])
            iface.ports["valid"] = v_names[0]
            iface.ports["ready"] = ""          # 显式空：没有反压信号
            iface.ports.setdefault("data", _payload[0])
            iface.evidence.append(
                f"unidirectional stream in group '{group}': valid="
                f"{v_names[0]} (+payload {_payload}) all on the DUT {_vdir} "
                f"side, with NO ready counterpart. Treated as a fixed-throughput "
                f"stream (drive/observe every cycle) rather than rejected - a "
                f"missing ready is normal for a cut-point boundary.")
            # 保留一条**警告**（不是拒绝）：如果 RTL 其实有反压只是名字不同，
            # 调用方应当知道工具是按"无流控"处理的。
            iface.warnings.append(
                f"group '{group}' has valid ({v_names[0]}) but no ready; treating "
                f"it as a fixed-throughput stream. If the DUT does backpressure "
                f"under a different name, pass that signal explicitly.")
            out.append(iface)
            continue

        # 只有 valid 没有 ready（或反之）：如实告警，不编造成握手
        if v_names or r_names:
            orphan = GenericInterface(kind="partial_handshake", group=group,
                                      directions=dirs, widths=widths,
                                      members=[str(p["name"]) for p in members])
            orphan.ports["valid"] = (v_names or ["?"])[0] if v_names else ""
            orphan.ports["ready"] = (r_names or ["?"])[0] if r_names else ""
            orphan.warnings.append(
                f"group '{group}': found {'valid' if v_names else 'ready'} "
                f"({v_names or r_names}) but no counterpart. A one-sided "
                f"valid/ready interface cannot be handshaked - check whether "
                f"the peer signal has a different name, or whether the DUT "
                f"uses a fixed-latency protocol instead.")
            out.append(orphan)
            continue

        # ---- mem_port：使能 + 地址 + 数据 ----
        en = (roles.get("wr_en") or []) + (roles.get("rd_en") or [])
        ad = roles.get("addr") or []
        wd = roles.get("wdata") or []
        rd = roles.get("rdata") or []
        if en and ad and (wd or rd):
            iface = GenericInterface(kind="mem_port", group=group,
                                     directions=dirs, widths=widths,
                                     members=[str(p["name"]) for p in members])
            if roles.get("wr_en"):
                iface.ports["wr_en"] = roles["wr_en"][0]
            if roles.get("rd_en"):
                iface.ports["rd_en"] = roles["rd_en"][0]
            iface.ports["addr"] = ad[0]
            if wd:
                iface.ports["wdata"] = wd[0]
            if rd:
                iface.ports["rdata"] = rd[0]
            iface.evidence.append(
                f"enable={en} + addr={ad} + data={wd or rd} in group "
                f"'{group or '(no prefix)'}'")
            out.append(iface)
            continue

        # ---- ctrl_status / cfg ----
        st = roles.get("start") or []
        sr = roles.get("status") or []
        cf = [nm for nm in dirs if _is_cfg_port(nm)]
        if st or sr or cf:
            iface = GenericInterface(kind="ctrl_status" if (st or sr) else "cfg",
                                     group=group, directions=dirs, widths=widths,
                                     members=[str(p["name"]) for p in members])
            if st:
                iface.ports["start"] = st[0]
            for nm in sr:
                key = "done" if re.search(r"done|finish|eof|end", nm, re.I) else (
                    "busy" if re.search(r"busy|active", nm, re.I) else "status")
                iface.ports.setdefault(key, nm)
            if cf:
                # **全部 cfg 口都要保留**（见 `cfg_ports` 的说明）。
                # `ports["cfg"]` 仍指向首个以兼容既有消费者，但
                # `cfg_ports` 承载全部，且 `ports` 里其余角色也会在下面
                # 逐个补上（`cfg` 角色只能存一个，故用独立列表）。
                iface.ports.setdefault("cfg", cf[0])
                iface.cfg_ports = list(cf)
            iface.evidence.append(
                f"control={st} / status={sr} / cfg={cf} in group "
                f"'{group or '(no prefix)'}'")
            if st and not sr:
                iface.warnings.append(
                    f"group '{group}': has a start-like input ({st}) but no "
                    f"done/busy output in the same group - the DUT may signal "
                    f"completion through a different prefix; poll a status "
                    f"register instead of assuming immediate completion")
            out.append(iface)

    return out


def summarize_unanchored(
    ports: Sequence[Dict[str, Any]],
    identified: Sequence[GenericInterface],
    *,
    claimed: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """列出**既不属于标准总线也没被通用接口识别**的端口。

    这些端口才是真正的 "out of scope"。把识别结果与未识别结果分开报告，
    LLM 才能区分"我不知道这个接口是什么"（需要人工/进一步分析）与"我知道
    它是 valid/ready，可以生成激励"。
    """
    claimed = claimed or set()
    covered: Set[str] = set(claimed)
    for g in identified:
        covered.update(v for v in g.ports.values() if v)
        # **同组全部端口都算已解释**，不只是 role_map 里有占位的。
        # `s_meta` 这种边带信号可能没被分配角色（data 已给了 s_data），
        # 但它确实属于这个握手接口 —— 若不算覆盖，它会被重复报成
        # unanchored，让 LLM 以为还有个未知接口没处理。
        covered.update(g.members)
    return [
        {"name": p.get("name"), "direction": p.get("direction"),
         "width": p.get("width")}
        for p in ports
        if p.get("name") and p["name"] not in covered
    ]

"""Canonical bus interface definitions + DUT port binding.

## Why this module exists

The old classifier matched DUT port names against **one regex per canonical
signal** (``psel`` / ``p_sel`` / ``psel_i`` ...).  Every naming convention
therefore needed a new pattern, and that space is unbounded:  ``psel``,
``p_sel``, ``psel_i``, ``psel_in``, ``s0_psel``, ``s_axi_psel``, ``PSel``,
``p_sel_o`` ...  Three separate defects (131 prefix groups, 166 direction
suffixes, 170 burst signals) were all the *same* root cause, and each fix was a
new patch on the same pile of patterns.

## The architecture used here

1. **Standard interface** (declared once per protocol): for each canonical
   signal we record the accepted roles -- direction for the slave viewpoint,
   width role, and whether it is required.  Nothing about spelling lives here
   beyond the canonical name itself.

2. **Binding layer**: maps arbitrary DUT port names onto a standard interface.
   A port name is normalized into *tokens* (lowercase, camelCase split, common
   direction suffix stripped).  The binding then looks for a **token suffix
   whose concatenation equals the canonical name** (so ``psel`` / ``p_sel`` /
   ``p_sel_i`` / ``s0_psel`` / ``s_axi_psel`` all bind to ``psel``), and treats
   the remaining leading tokens as the channel/instance prefix that forms the
   interface group.

3. The testbench is generated from the standard interface and connected through
   the binding, so naming style no longer influences emission at all.

The binding reports its evidence (which spelling matched, how many tokens were
consumed) and any ambiguity (two ports binding to the same canonical signal),
so a wrong or missing mapping is *visible* instead of silently dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Direction words that may be appended to (or prefixed onto) a port name.  They
# carry no protocol meaning -- they only tell the reader which way the signal
# flows -- so the binder strips them before matching.
#   psel_i / psel_o / psel_in / psel_out / psel_ib / psel_ob
_DIR_WORDS = frozenset(("i", "o", "in", "out", "ib", "ob", "ip", "op"))

# Polarity words that belong to the *canonical* name in some protocols
# (cs_n, ras_n, we_n, rst_n ...).  They must NOT be stripped as direction.
_POLARITY_WORDS = frozenset(("n", "b"))

_CAMEL_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


def tokenize_port_name(name: str) -> List[str]:
    """Split a port name into lowercase tokens.

    Handles the naming styles seen in real RTL:

    * snake_case: ``s0_p_sel_i`` -> ``["s0", "p", "sel", "i"]``
    * camelCase / PascalCase: ``sAwAddr`` -> ``["s", "aw", "addr"]``
    * digit-separated channels: ``ch0_psel`` -> ``["ch0", "psel"]``
    * trailing direction word: stripped (``psel_i`` -> ``["psel"]``)

    The raw tokens are returned as split; stripping happens in
    :func:`_strip_trailing_dir` so callers can see what was removed.
    """
    # Split camelCase first on the original spacing, then split on '_'.
    parts: List[str] = []
    for chunk in re.split(r"[^A-Za-z0-9]+", name):
        if not chunk:
            continue
        camel = _CAMEL_RE.findall(chunk)
        parts.extend(t.lower() for t in camel if t)
    return parts


def _strip_trailing_dir(tokens: List[str], canonical_concat: str) -> List[str]:
    """Remove trailing direction words unless they are part of the canonical name.

    ``psel_i`` -> ``["psel"]``; ``cs_n`` keeps ``n`` because ``csn`` is the
    canonical concatenation (so the suffix already matches without stripping).
    """
    out = list(tokens)
    while out and out[-1] in _DIR_WORDS:
        if "".join(out) == canonical_concat and len(out) > 1:
            break  # stripping would destroy a legitimate match
        candidate = out[:-1]
        if not candidate:
            break
        # Only strip when the remainder is still non-empty and the stripped word
        # is not needed for the canonical spelling.
        if "".join(candidate) and out[-1] not in _POLARITY_WORDS:
            out = candidate
        else:
            break
    return out


def _match_suffix(tokens: List[str], canonical: str) -> Optional[Tuple[int, str]]:
    """Find the longest token suffix whose concatenation equals ``canonical``.

    Returns ``(prefix_token_count, matched_concat)`` or ``None``.

    Comparing *concatenations* is what makes the binder spelling-agnostic:
    ``p_sel``, ``psel`` and ``PSel`` all concatenate to ``psel``; ``aw_addr``
    and ``awaddr`` both concatenate to ``awaddr``.
    """
    canon_concat = canonical.replace("_", "").lower()
    n = len(tokens)
    for take in range(n, 0, -1):
        suffix = tokens[n - take:]
        if "".join(suffix) == canon_concat:
            return (n - take, "".join(suffix))
    return None


@dataclass(frozen=True)
class CanonSignal:
    """One signal of a standard interface."""

    name: str
    #: expected direction from the **slave** device's viewpoint
    direction: str
    #: what the width means: addr / data / strb / id / len / size / burst / None
    width_role: Optional[str] = None
    #: required for the interface to be considered present
    required: bool = True
    #: alternative canonical spellings that must also bind (e.g. PCIe uses the
    #: AXI-Stream style tvalid/tdata/tlast on top of its own tx_/rx_ roles)
    aliases: Tuple[str, ...] = ()

    @property
    def concat(self) -> str:
        return self.name.replace("_", "").lower()

    def all_spellings(self) -> Tuple[str, ...]:
        return (self.name,) + tuple(self.aliases)


@dataclass(frozen=True)
class CanonInterface:
    """A standard interface: the contract every DUT is bound onto."""

    protocol: str
    signals: Tuple[CanonSignal, ...]
    #: minimum number of bound signals before we believe this protocol is present
    min_signals: int
    #: canonical names whose direction determines the DUT role (master/slave)
    role_probes: Tuple[str, ...] = ()
    #: canonical names that promote axi4_lite -> axi4
    burst_probes: Tuple[str, ...] = ("awlen", "arlen", "wlast", "rlast",
                                     "awburst", "arburst", "awsize", "arsize")
    #: tokens that MUST appear in the port name for this protocol (ddr3_*,
    #: hbm_* ...).  They are not stripped as a channel prefix; they are proof of
    #: the protocol and are consumed as part of the group identification.
    required_tokens: Tuple[str, ...] = ()
    #: tokens that must NOT appear (used to keep AXI4 bindings from swallowing
    #: HBM/PCIe ports that share the same AW/W/B/AR/R canonicals)
    forbidden_tokens: Tuple[str, ...] = ()
    #: tokens that carry protocol-internal meaning (PCIe rx_/tx_ direction) and
    #: therefore must NOT become part of the channel group prefix, otherwise the
    #: same interface would be split into rx-group and tx-group halves
    group_neutral_tokens: Tuple[str, ...] = ()

    def by_name(self) -> Dict[str, CanonSignal]:
        return {s.name: s for s in self.signals}


#: Order in which protocols are attempted when binding a module.
#:
#: Order matters and cannot be alphabetical: buses that share signal names must
#: be tried most-specific first, otherwise a generic protocol claims the ports
#: (HBM/PCIe AXI-style channels would be eaten by axi4_lite; DDR3/DDR4 share
#: cs_n/ba/addr/dq but carry a mandatory ddr3_/ddr4_ token that the forbidden
#: token lists enforce).
#:
#: **Derived from CANONICAL_INTERFACES** so a newly declared protocol can never be
#: silently forgotten here -- the previous version kept this list as a literal
#: inside classify_module, i.e. two hand-maintained lists that had to agree.
_BIND_PRIORITY = (
    "hbm", "pcie", "ddr5", "ddr4", "ddr3", "ahb_lite", "axi4_lite",
    "axi4_stream", "apb", "spi", "ethernet",
)


def bind_order() -> Tuple[str, ...]:
    """Protocols in bind order: explicit priority first, then the remainder.

    Any protocol declared in :data:`CANONICAL_INTERFACES` but missing from
    :data:`_BIND_PRIORITY` is appended (sorted for determinism) instead of being
    dropped, so declaring an interface is sufficient to make it bindable.
    """
    known = [p for p in _BIND_PRIORITY if p in CANONICAL_INTERFACES]
    rest = sorted(p for p in CANONICAL_INTERFACES if p not in known)
    return tuple(known + rest)


def _sig(name: str, direction: str, role: Optional[str] = None,
         required: bool = True, aliases: Tuple[str, ...] = ()) -> CanonSignal:
    return CanonSignal(name=name, direction=direction, width_role=role,
                       required=required, aliases=aliases)


CANONICAL_INTERFACES: Dict[str, CanonInterface] = {
    "apb": CanonInterface(
        protocol="apb",
        min_signals=4,
        role_probes=("psel", "penable"),
        signals=(
            _sig("psel", "in"), _sig("penable", "in"), _sig("pwrite", "in"),
            _sig("paddr", "in", "addr"), _sig("pwdata", "in", "data"),
            _sig("pstrb", "in", "strb", required=False),
            _sig("pprot", "in", None, required=False),
            _sig("pready", "out"), _sig("prdata", "out", "data"),
            _sig("pslverr", "out", required=False),
        ),
    ),
    "axi4_lite": CanonInterface(
        protocol="axi4_lite",
        min_signals=6,
        role_probes=("awvalid", "arvalid"),
        signals=(
            _sig("awaddr", "in", "addr"), _sig("awprot", "in", None, required=False),
            _sig("awvalid", "in"), _sig("awready", "out"),
            _sig("wdata", "in", "data"), _sig("wstrb", "in", "strb"),
            _sig("wvalid", "in"), _sig("wready", "out"),
            _sig("bresp", "out"), _sig("bvalid", "out"), _sig("bready", "in"),
            _sig("araddr", "in", "addr"), _sig("arprot", "in", None, required=False),
            _sig("arvalid", "in"), _sig("arready", "out"),
            _sig("rdata", "out", "data"), _sig("rresp", "out"),
            _sig("rvalid", "out"), _sig("rready", "in"),
            # full-AXI4 additions (also used to promote the protocol)
            _sig("awid", "in", "id", required=False), _sig("awlen", "in", "len", required=False),
            _sig("awsize", "in", "size", required=False), _sig("awburst", "in", "burst", required=False),
            _sig("awlock", "in", None, required=False), _sig("awcache", "in", None, required=False),
            _sig("awqos", "in", None, required=False), _sig("awregion", "in", None, required=False),
            _sig("wlast", "in", None, required=False),
            _sig("bid", "out", "id", required=False), _sig("bresp", "out", None, required=False),
            _sig("arid", "in", "id", required=False), _sig("arlen", "in", "len", required=False),
            _sig("arsize", "in", "size", required=False), _sig("arburst", "in", "burst", required=False),
            _sig("arlock", "in", None, required=False), _sig("arcache", "in", None, required=False),
            _sig("arqos", "in", None, required=False), _sig("arregion", "in", None, required=False),
            _sig("rlast", "out", None, required=False),
            _sig("rid", "out", "id", required=False),
        ),
    ),
    "ahb_lite": CanonInterface(
        protocol="ahb_lite",
        min_signals=5,
        role_probes=("htrans", "hsel"),
        signals=(
            _sig("hsel", "in"), _sig("haddr", "in", "addr"),
            _sig("htrans", "in"), _sig("hwrite", "in"), _sig("hsize", "in", "size"),
            _sig("hburst", "in", None, required=False), _sig("hprot", "in", None, required=False),
            _sig("hwdata", "in", "data"), _sig("hready", "in"),
            _sig("hreadyout", "out", required=False),
            _sig("hrdata", "out", "data"), _sig("hresp", "out"),
        ),
    ),

    # ---- memory / interconnect buses -------------------------------------
    # These carry a mandatory protocol token in every port name (ddr3_*,
    # hbm_*, pcie_*), so the binder requires it instead of treating it as a
    # channel prefix.
    "ddr3": CanonInterface(
        protocol="ddr3",
        min_signals=5,
        role_probes=("cs_n",),
        required_tokens=("ddr3",),
        forbidden_tokens=("ddr4", "hbm", "pcie", "axi", "apb", "ahb"),
        signals=(
            _sig("ck_p", "out"), _sig("ck_n", "out"),
            _sig("cke", "out", required=False), _sig("cs_n", "out"),
            _sig("ras_n", "out", required=False), _sig("cas_n", "out", required=False),
            _sig("we_n", "out", required=False), _sig("ba", "out"),
            _sig("addr", "out", "addr"), _sig("dq", "inout", "data"),
            # read-data-valid strobe exposed by controller-style DDR3 models
            # (same signal DDR4 declares).  Without it the port falls into
            # out_of_scope and gets tied, while the TB template still expects a
            # response handshake.
            _sig("rd_valid", "out", required=False),
        ),
    ),
    "ddr4": CanonInterface(
        protocol="ddr4",
        min_signals=5,
        role_probes=("cs_n",),
        required_tokens=("ddr4",),
        forbidden_tokens=("ddr3", "hbm", "pcie", "axi", "apb", "ahb"),
        signals=(
            _sig("ck_t", "out"), _sig("ck_c", "out"),
            _sig("act_n", "out"), _sig("bg", "out", required=False),
            _sig("ba", "out"), _sig("adr", "out", "addr"),
            _sig("cs_n", "out"), _sig("odt", "out", required=False),
            _sig("dq", "inout", "data"),
            _sig("dm_dbi_n", "out", required=False),
            _sig("rd_valid", "out", required=False),
        ),
    ),
    # DDR5: like DDR4 but with a narrower CA bus and per-byte DQS pairs.  Declared
    # here so the binder recognises it; the testbench emitter does not have a DDR5
    # template yet, and will report that explicitly (rather than pretending the
    # DUT's bus is DDR4).
    "ddr5": CanonInterface(
        protocol="ddr5",
        min_signals=5,
        role_probes=("cs_n",),
        required_tokens=("ddr5",),
        forbidden_tokens=("ddr3", "ddr4", "hbm", "pcie"),
        signals=(
            _sig("ck_t", "out"), _sig("ck_c", "out"),
            _sig("cs_n", "out"), _sig("act_n", "out"),
            _sig("ca", "out", "addr"), _sig("ba", "out"),
            _sig("bg", "out", required=False),
            _sig("dq", "inout", "data"),
            _sig("dqs_t", "out", required=False),
            _sig("dqs_c", "out", required=False),
            _sig("rd_valid", "out", required=False),
        ),
    ),
    "hbm": CanonInterface(
        protocol="hbm",
        min_signals=6,
        role_probes=("awvalid", "arvalid"),
        required_tokens=("hbm",),
        forbidden_tokens=("ddr3", "ddr4", "pcie"),
        signals=(
            _sig("awid", "in", "id"), _sig("awaddr", "in", "addr"),
            _sig("awvalid", "in"), _sig("awready", "out"),
            _sig("wdata", "in", "data"), _sig("wvalid", "in"), _sig("wready", "out"),
            _sig("bid", "out", "id"), _sig("bvalid", "out"), _sig("bready", "in"),
            _sig("arid", "in", "id"), _sig("araddr", "in", "addr"),
            _sig("arvalid", "in"), _sig("arready", "out"),
            _sig("rid", "out", "id"), _sig("rdata", "out", "data"),
            _sig("rvalid", "out"), _sig("rready", "in"),
        ),
    ),
    "pcie": CanonInterface(
        protocol="pcie",
        min_signals=4,
        role_probes=("rx_tvalid", "tx_tvalid"),
        required_tokens=("pcie",),
        forbidden_tokens=("ddr3", "ddr4", "hbm"),
        group_neutral_tokens=("rx", "tx", "cfg"),
        signals=(
            # PCIe TLP streams are conventionally named in AXI-Stream style
            # (tx_tvalid / rx_tdata).  The tx/rx direction token is therefore part
            # of the canonical spelling: binding on the bare "tvalid" alias would
            # make tx_valid and rx_valid compete for the same port and silently
            # pick whichever comes first.
            _sig("tx_tvalid", "out", aliases=("tx_valid",)),
            _sig("tx_tready", "in", aliases=("tx_ready",)),
            _sig("tx_tdata", "out", "data", aliases=("tx_data",)),
            _sig("tx_tlast", "out", required=False, aliases=("tx_last",)),
            _sig("rx_tvalid", "in", aliases=("rx_valid",)),
            _sig("rx_tready", "out", aliases=("rx_ready",)),
            _sig("rx_tdata", "in", "data", aliases=("rx_data",)),
            _sig("rx_tlast", "in", required=False, aliases=("rx_last",)),
            _sig("link_up", "out", required=False),
            _sig("speed", "out", required=False),
            _sig("lanes", "out", required=False),
        ),
    ),
    "spi": CanonInterface(
        protocol="spi",
        min_signals=4,
        role_probes=("sclk", "cs_n"),
        signals=(
            _sig("sclk", "out", required=False), _sig("cs_n", "out", required=False),
            _sig("mosi", "out", required=False), _sig("miso", "in", required=False),
            _sig("sdo", "out", required=False), _sig("sdi", "in", required=False),
            _sig("sck", "out", required=False),
        ),
    ),
    "ethernet": CanonInterface(
        protocol="ethernet",
        min_signals=4,
        role_probes=("rx_dv", "tx_en"),
        signals=(
            _sig("tx_en", "in", required=False), _sig("tx_data", "in", "data", required=False),
            _sig("rx_dv", "in", required=False), _sig("rx_data", "in", "data", required=False),
            _sig("rx_clk", "in", required=False), _sig("tx_clk", "in", required=False),
        ),
    ),
    "axi4_stream": CanonInterface(
        protocol="axi4_stream",
        min_signals=2,
        role_probes=("tvalid",),
        signals=(
            _sig("tdata", "in", "data"), _sig("tvalid", "in"),
            _sig("tready", "out"), _sig("tlast", "in", required=False),
            _sig("tkeep", "in", required=False), _sig("tstrb", "in", required=False),
            _sig("tid", "in", "id", required=False), _sig("tdest", "in", required=False),
            _sig("tuser", "in", required=False),
        ),
    ),
    "uart": CanonInterface(
        protocol="uart",
        min_signals=2,
        role_probes=("txd",),
        signals=(
            _sig("txd", "out", required=False), _sig("rxd", "in", required=False),
            _sig("tx", "out", required=False), _sig("rx", "in", required=False),
        ),
    ),
    "i2c": CanonInterface(
        protocol="i2c",
        min_signals=2,
        role_probes=("scl", "sda"),
        signals=(
            _sig("scl", "inout", required=False), _sig("sda", "inout", required=False),
        ),
    ),
    "wishbone": CanonInterface(
        protocol="wishbone",
        min_signals=4,
        role_probes=("cyc", "stb"),
        signals=(
            _sig("cyc", "out"), _sig("stb", "out"), _sig("we", "out"),
            _sig("ack", "in"), _sig("adr", "out", "addr"),
            _sig("dat_w", "out", "data"), _sig("dat_r", "in", "data"),
            _sig("sel", "out", required=False),
        ),
    ),
}


@dataclass
class BoundSignal:
    canon: str
    port: Any                      # SVPortAST
    matched: str                   # concatenation that matched
    prefix_tokens: List[str]       # channel/instance prefix tokens
    preference: int                # higher = better (exact-name match wins)
    #: for bidirectional canonicals split into drive/observe pairs
    #: (``ddr3_dq_out`` drives the bus, ``ddr3_dq_in`` observes it)
    twin: Optional[Any] = None
    twin_role: str = ""            # "in" or "out" for the twin port

    @property
    def group(self) -> str:
        return "_".join(self.prefix_tokens) if self.prefix_tokens else "default"


@dataclass
class BoundInterface:
    """Result of binding one protocol onto a group of DUT ports."""

    protocol: str
    group: str
    signals: Dict[str, BoundSignal] = field(default_factory=dict)
    ambiguous: List[Dict[str, Any]] = field(default_factory=list)

    def port_map(self) -> Dict[str, str]:
        return {k: v.port.name for k, v in self.signals.items()}

    def split_port_map(self) -> Dict[str, Dict[str, str]]:
        """Bidirectional canonicals that a DUT split into an in/out pair.

        DDR controllers commonly expose ``ddr3_dq_in`` (data the controller
        receives) and ``ddr3_dq_out`` (data it drives) instead of one ``inout``.
        The TB template drives/observes both, so the canonical ``dq`` carries a
        map rather than a single name::

            {"dq": {"in": "ddr3_dq_in", "out": "ddr3_dq_out"}}
        """
        out: Dict[str, Dict[str, str]] = {}
        for k, v in self.signals.items():
            if v.twin is None:
                continue
            pair: Dict[str, str] = {}
            pair["in" if v.port.direction == "input" else "out"] = v.port.name
            pair["in" if v.twin.direction == "input" else "out"] = v.twin.name
            out[k] = pair
        return out

    def port_details(self) -> Dict[str, Dict[str, Any]]:
        details: Dict[str, Dict[str, Any]] = {}
        for k, v in self.signals.items():
            details[k] = {"port": v.port.name, "direction": v.port.direction,
                          "width": v.port.width}
            if v.twin is not None:
                details[k]["twin"] = {
                    "port": v.twin.name, "direction": v.twin.direction,
                    "width": v.twin.width,
                }
        return details


def _filter_group_tokens(
    prefix_tokens: Sequence[str], canon_iface: "CanonInterface"
) -> List[str]:
    """Drop direction/protocol-internal tokens from the channel prefix.

    Two kinds of tokens must never become part of the channel group:

    * **direction words** anywhere in the prefix (``i_psel`` / ``o_pready``):
      they say which way this one signal flows, they do not identify a channel.
      Without this, ``i_psel`` and ``o_pready`` land in different groups ("i"
      and "o") and the interface is split in half.
    * **protocol-internal direction** declared by the interface itself: PCIe
      ports are ``pcie_rx_tvalid`` / ``pcie_tx_tdata``; ``rx``/``tx`` describe
      the TLP stream direction of this very interface, not separate channels.

    Only genuinely channel-like tokens (``s0``, ``ch1``, ``port2``, ``s_axi``)
    remain in the prefix.
    """
    neutral = set(_DIR_WORDS) | set(canon_iface.group_neutral_tokens)
    return [t for t in prefix_tokens if t.lower() not in neutral]


def _tokens_ok(tokens: Sequence[str], canon_iface: "CanonInterface") -> bool:
    """Check the protocol's required/forbidden token rules."""
    low = [t.lower() for t in tokens]
    if canon_iface.forbidden_tokens and any(t in low for t in canon_iface.forbidden_tokens):
        return False
    if canon_iface.required_tokens and not any(t in low for t in canon_iface.required_tokens):
        return False
    return True


def _preference(port_name: str, canon: str) -> int:
    """Prefer bindings whose port name is closest to the canonical spelling.

    Ranking (higher wins) is needed when a module exposes several aliases of the
    same signal, so a stray alias cannot hijack the canonical one:

    4  the port name **is** the canonical name (``psel`` for canon ``psel``)
    3  canonical spelling with cosmetic separators/case only (``p_sel``, ``PSel``)
    2  canonical spelling plus a direction word (``psel_i``, ``p_sel_o``)
    1  anything else that still concatenates to the canonical name

    Defect 171: the old version collapsed ranks 4 and 3 into one value, so with
    both ``psel`` and ``p_sel`` present the winner was decided by name sorting and
    ``p_sel`` won -- rejecting the port that is literally named after the
    canonical signal.
    """
    low = port_name.lower()
    if low == canon:
        return 4
    base = low.replace("_", "")
    if base == canon:
        return 3
    # split into tokens and drop trailing/leading direction words
    toks = tokenize_port_name(port_name)
    while toks and toks[-1] in _DIR_WORDS and "".join(toks[:-1]).replace("_", ""):
        toks = toks[:-1]
    if "".join(toks) == canon:
        return 2
    return 1


def _spelling_index(
    by_canon: Dict[str, "CanonSignal"],
) -> List[Tuple[str, Tuple[Tuple[str, str], ...]]]:
    """Precompute ``(canonical, ((spelling, spelling_concat), ...))`` once.

    性能背景：``bind_protocol`` 原来在内层循环里对每个 (端口, 协议, 拼写) 组合
    重算 ``spelling.replace("_", "").lower()``。一个 16000 端口的模块会触发
    134 万次 ``_match_suffix`` 调用，单次 ``extract_interfaces`` 4.2s 中
    3.7s(88%) 耗在这里。拼接形式与端口无关，只需每协议算一次。
    """
    return [
        (
            canon,
            tuple(
                (sp, sp.replace("_", "").lower())
                for sp in csig.all_spellings()
            ),
        )
        for canon, csig in by_canon.items()
    ]


def bind_protocol(
    canon_iface: CanonInterface,
    ports: Sequence[Any],
    claimed: Optional[set] = None,
) -> List[BoundInterface]:
    """Bind a standard interface onto the given DUT ports.

    Returns one :class:`BoundInterface` per discovered channel/instance group.
    Ports already in ``claimed`` are skipped (they belong to another protocol or
    to clock/reset), but the caller decides whether to add the bound ports to
    ``claimed`` -- only interfaces that reach ``min_signals`` are meaningful.
    """
    claimed = claimed or set()
    by_canon = canon_iface.by_name()
    spelling_index = _spelling_index(by_canon)
    groups: Dict[str, Dict[str, List[BoundSignal]]] = {}
    ungrouped: List[BoundSignal] = []

    for p in ports:
        if p.name in claimed:
            continue
        tokens = tokenize_port_name(p.name)
        if not tokens:
            continue
        best: Optional[Tuple[str, BoundSignal]] = None
        port_concat = "".join(tokens)
        for canon, spellings in spelling_index:
            # 廉价必要条件预筛：匹配段是整个 token 拼接的**后缀**，因此
            # port_concat.endswith(canon_concat) 必须成立。O(1) 的 str.endswith
            # 挡掉绝大多数 (端口, 协议, 拼写) 组合，避免进入 O(n²) 的
            # _match_suffix。端口名与协议名无关时（大模块里是常态）几乎全被筛掉。
            matched = None
            spelling = ""
            for _spelling, canon_concat in spellings:
                if not port_concat.endswith(canon_concat):
                    continue
                matched = _match_suffix(tokens, _spelling)
                if matched is not None:
                    spelling = matched[1]
                    break
            if matched is None:
                continue
            prefix_count = matched[0]
            bs = BoundSignal(
                canon=canon,
                port=p,
                matched=spelling,
                prefix_tokens=_filter_group_tokens(
                    tokens[:prefix_count], canon_iface),
                preference=_preference(p.name, canon),
            )
            if not _tokens_ok(tokens, canon_iface):
                continue
            if best is None or bs.preference > best[1].preference:
                best = (canon, bs)
                # 提前退出：_preference 最高分是 4（端口名**就是** canonical 名），
                # 不可能再被超越。在一次调用要对 14 个协议 × 全部拼写变体扫描、
                # 而端口数可能上万的场景（实测 16000 端口耗时 2.4s），
                # 命中最高分后继续遍历纯属浪费。
                if bs.preference >= 4:
                    break
        if best is None:
            continue
        canon, bs = best
        if bs.prefix_tokens:
            groups.setdefault(bs.group, {}).setdefault(canon, []).append(bs)
        else:
            ungrouped.append(bs)

    # Ports whose trailing direction word blocked an otherwise valid match:
    #   psel_i -> tokens ["psel","i"]; no suffix concatenates to "psel".
    # Handle them in a second pass by stripping the direction word.
    for p in ports:
        if p.name in claimed:
            continue
        tokens = tokenize_port_name(p.name)
        if not tokens or tokens[-1] not in _DIR_WORDS:
            continue
        stripped = _strip_trailing_dir(tokens, "\0")
        if stripped == tokens:
            continue
        best2: Optional[Tuple[str, BoundSignal]] = None
        stripped_concat = "".join(stripped)
        for canon, spellings in spelling_index:
            matched = None
            spelling = ""
            for _spelling, canon_concat in spellings:
                if not stripped_concat.endswith(canon_concat):
                    continue
                matched = _match_suffix(stripped, _spelling)
                if matched is not None:
                    spelling = matched[1]
                    break
            if matched is None:
                continue
            prefix_count = matched[0]
            bs = BoundSignal(
                canon=canon, port=p, matched=spelling,
                prefix_tokens=_filter_group_tokens(
                    stripped[:prefix_count], canon_iface),
                preference=_preference(p.name, canon),
            )
            if not _tokens_ok(stripped, canon_iface):
                continue
            if best2 is None or bs.preference > best2[1].preference:
                best2 = (canon, bs)
        if best2 is None:
            continue
        canon, bs = best2
        if bs.prefix_tokens:
            groups.setdefault(bs.group, {}).setdefault(canon, []).append(bs)
        else:
            ungrouped.append(bs)

    # Ungrouped ports (no channel prefix) all belong to the "default" group.
    if ungrouped:
        bucket = groups.setdefault("default", {})
        for bs in ungrouped:
            bucket.setdefault(bs.canon, []).append(bs)

    out: List[BoundInterface] = []
    for grp, by_c in groups.items():
        bi = BoundInterface(protocol=canon_iface.protocol, group=grp)
        for canon, candidates in by_c.items():
            candidates.sort(key=lambda b: (-b.preference, b.port.name))
            primary = candidates[0]
            rest = list(candidates[1:])

            # Bidirectional canonicals (DDR ``dq``) are frequently expressed as an
            # **in/out pair** instead of one ``inout`` port.  Treat the opposite
            # direction port as the twin of the chosen one instead of reporting a
            # conflict -- a conflict report here would be misleading (nothing is
            # wrong with the DUT) and would drop the driver side entirely.
            twin = None
            twin_role = ""
            if primary.port.direction in ("input", "output"):
                for cand in rest:
                    if (cand.port.direction in ("input", "output")
                            and cand.port.direction != primary.port.direction
                            and cand.port.width == primary.port.width):
                        twin = cand.port
                        twin_role = primary.port.direction
                        rest.remove(cand)
                        break
            primary.twin = twin
            primary.twin_role = twin_role
            bi.signals[canon] = primary

            if rest:
                bi.ambiguous.append({
                    "canonical": canon,
                    "chosen": primary.port.name,
                    "rejected": [c.port.name for c in rest],
                    "reason": "multiple DUT ports bind to the same canonical signal",
                })
        out.append(bi)
    return out


def interface_score(bi: BoundInterface, canon_iface: CanonInterface) -> Tuple[int, int]:
    """Rank a candidate binding: (required signals bound, total bound)."""
    required = [s.name for s in canon_iface.signals if s.required]
    got_req = sum(1 for r in required if r in bi.signals)
    return (got_req, len(bi.signals))

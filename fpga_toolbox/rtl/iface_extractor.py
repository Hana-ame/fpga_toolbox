"""Tool 4: Extract AXI4-Lite, AXI4-Stream, APB, SV interface, clk/rst, and sideband ports from RTL AST."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

if __package__ in (None, ""):
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))
    __package__ = "fpga_toolbox.rtl"

from ..core.lexer import SVPortAST
from ..core.sv_parser import SVModuleAST, parse_sv_file
from ..core.types import REQUIRED_APB_SIGNALS, REQUIRED_AXIL_SIGNALS, err_result, ok_result
from .canonical_iface import (
    CANONICAL_INTERFACES,
    bind_order,
    bind_protocol,
    interface_score,
)
from .generic_iface import classify_generic, summarize_unanchored

_AXIL_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("awaddr",  re.compile(r"(?:^|_)aw_?addr$", re.I)),
    ("awprot",  re.compile(r"(?:^|_)aw_?prot$", re.I)),
    ("awvalid", re.compile(r"(?:^|_)aw_?(?:valid|vld)$", re.I)),
    ("awready", re.compile(r"(?:^|_)aw_?(?:ready|rdy)$", re.I)),
    ("wdata",   re.compile(r"(?:^|_)w_?data$", re.I)),
    ("wstrb",   re.compile(r"(?:^|_)w_?strb$", re.I)),
    ("wvalid",  re.compile(r"(?:^|_)w_?(?:valid|vld)$", re.I)),
    ("wready",  re.compile(r"(?:^|_)w_?(?:ready|rdy)$", re.I)),
    ("bresp",   re.compile(r"(?:^|_)b_?resp$", re.I)),
    ("bvalid",  re.compile(r"(?:^|_)b_?(?:valid|vld)$", re.I)),
    ("bready",  re.compile(r"(?:^|_)b_?(?:ready|rdy)$", re.I)),
    ("araddr",  re.compile(r"(?:^|_)ar_?addr$", re.I)),
    ("arprot",  re.compile(r"(?:^|_)ar_?prot$", re.I)),
    ("arvalid", re.compile(r"(?:^|_)ar_?(?:valid|vld)$", re.I)),
    ("arready", re.compile(r"(?:^|_)ar_?(?:ready|rdy)$", re.I)),
    ("rdata",   re.compile(r"(?:^|_)r_?data$", re.I)),
    ("rresp",   re.compile(r"(?:^|_)r_?resp$", re.I)),
    ("rvalid",  re.compile(r"(?:^|_)r_?(?:valid|vld)$", re.I)),
    ("rready",  re.compile(r"(?:^|_)r_?(?:ready|rdy)$", re.I)),
)

_AXI4_BURST_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = tuple(
    (s, re.compile(rf"(?:^|_){s}$", re.I))
    for s in ("awid", "awlen", "awsize", "awburst", "wlast", "bid", "arid", "arlen", "arsize", "arburst", "rid", "rlast")
)

_AXIS_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("tdata",  re.compile(r"(?:^|_)t_?data$", re.I)),
    ("tvalid", re.compile(r"(?:^|_)t_?(?:valid|vld)$", re.I)),
    ("tready", re.compile(r"(?:^|_)t_?(?:ready|rdy)$", re.I)),
    ("tlast",  re.compile(r"(?:^|_)t_?last$", re.I)),
    ("tkeep",  re.compile(r"(?:^|_)t_?keep$", re.I)),
)

# 方向后缀：`psel_i` / `pready_o` / `awaddr_in` / `rdata_out` / `din_i` 这类
# 命名在真实 RTL 里极常见。各 `_*_PATS` 都以 `(?:^|_)sig$` 形态匹配（信号名
# 必须在末尾），因此这些名字全部匹配不到 —— 一个标准 APB 从机用 `_i`/`_o`
# 后缀就会得到 0 个接口。匹配前先剥掉这一段。
_DIR_SUFFIX_RE = re.compile(r"_(?:i|o|in|out|ib|ob)$", re.I)

_APB_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("psel",    re.compile(r"(?:^|_)p_?sel\d*$", re.I)),
    ("penable", re.compile(r"(?:^|_)p_?enable$", re.I)),
    ("pwrite",  re.compile(r"(?:^|_)p_?write$", re.I)),
    ("paddr",   re.compile(r"(?:^|_)p_?addr$", re.I)),
    ("pwdata",  re.compile(r"(?:^|_)p_?wdata$", re.I)),
    ("pstrb",   re.compile(r"(?:^|_)p_?strb$", re.I)),
    ("pprot",   re.compile(r"(?:^|_)p_?prot$", re.I)),
    ("pready",  re.compile(r"(?:^|_)p_?ready$", re.I)),
    ("prdata",  re.compile(r"(?:^|_)p_?rdata$", re.I)),
    ("pslverr", re.compile(r"(?:^|_)p_?slverr$", re.I)),
)

_AHB_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("hsel",      re.compile(r"(?:^|_)h_?sel\d*$", re.I)),
    ("haddr",     re.compile(r"(?:^|_)h_?addr$", re.I)),
    ("htrans",    re.compile(r"(?:^|_)h_?trans$", re.I)),
    ("hwrite",    re.compile(r"(?:^|_)h_?write$", re.I)),
    ("hsize",     re.compile(r"(?:^|_)h_?size$", re.I)),
    ("hwdata",    re.compile(r"(?:^|_)h_?wdata$", re.I)),
    # `hready` 与 `hreadyout` 在 AHB-Lite 从机上是**两个不同端口**：HREADY 是
    # TB 驱动的输入、HREADYOUT 是从机驱动的输出。旧的单一模式
    # `h_?ready(?:out|in)?$` 会把两者都归到 canon `hready`，后遍历到的覆盖前者：
    # 实测同时存在时 port_map["hready"] = "HREADYOUT"，而真正的输入 HREADY 落进
    # out_of_scope_ports 并被 tie_off 到 1'b0 —— TB 端永远等不到 ready，仿真
    # 永久挂起。拆成两个 canon 后各归各位。
    ("hreadyout", re.compile(r"(?:^|_)h_?ready_?out$", re.I)),
    ("hready",    re.compile(r"(?:^|_)h_?ready(?:in)?$", re.I)),
    ("hrdata",    re.compile(r"(?:^|_)h_?rdata$", re.I)),
    ("hresp",     re.compile(r"(?:^|_)h_?resp$", re.I)),
)

_DDR3_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("ck_p",  re.compile(r"ddr3_ck_?p$", re.I)),
    ("ck_n",  re.compile(r"ddr3_ck_?n$", re.I)),
    ("cke",   re.compile(r"ddr3_cke$", re.I)),
    ("cs_n",  re.compile(r"ddr3_cs_?n$", re.I)),
    ("ras_n", re.compile(r"ddr3_ras_?n$", re.I)),
    ("cas_n", re.compile(r"ddr3_cas_?n$", re.I)),
    ("we_n",  re.compile(r"ddr3_we_?n$", re.I)),
    ("ba",    re.compile(r"ddr3_ba$", re.I)),
    ("addr",  re.compile(r"ddr3_addr$", re.I)),
    ("dq",    re.compile(r"ddr3_dq(?:_in|_out)?$", re.I)),
)

_DDR4_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("ck_t",     re.compile(r"ddr4_ck_?t$", re.I)),
    ("ck_c",     re.compile(r"ddr4_ck_?c$", re.I)),
    ("act_n",    re.compile(r"ddr4_act_?n$", re.I)),
    ("bg",       re.compile(r"ddr4_bg$", re.I)),
    ("ba",       re.compile(r"ddr4_ba$", re.I)),
    ("adr",      re.compile(r"ddr4_adr$", re.I)),
    ("cs_n",     re.compile(r"ddr4_cs_?n$", re.I)),
    ("odt",      re.compile(r"ddr4_odt$", re.I)),
    ("dq",       re.compile(r"ddr4_dq(?:_in|_out)?$", re.I)),
    ("dm_dbi_n", re.compile(r"ddr4_dm_?dbi_?n$", re.I)),
)

_HBM_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("awid",    re.compile(r"hbm_.*aw_?id$", re.I)),
    ("awaddr",  re.compile(r"hbm_.*aw_?addr$", re.I)),
    ("awvalid", re.compile(r"hbm_.*aw_?valid$", re.I)),
    ("awready", re.compile(r"hbm_.*aw_?ready$", re.I)),
    ("wdata",   re.compile(r"hbm_.*w_?data$", re.I)),
    ("wvalid",  re.compile(r"hbm_.*w_?valid$", re.I)),
    ("wready",  re.compile(r"hbm_.*w_?ready$", re.I)),
    ("bid",     re.compile(r"hbm_.*b_?id$", re.I)),
    ("bvalid",  re.compile(r"hbm_.*b_?valid$", re.I)),
    ("bready",  re.compile(r"hbm_.*b_?ready$", re.I)),
    ("arid",    re.compile(r"hbm_.*ar_?id$", re.I)),
    ("araddr",  re.compile(r"hbm_.*ar_?addr$", re.I)),
    ("arvalid", re.compile(r"hbm_.*ar_?valid$", re.I)),
    ("arready", re.compile(r"hbm_.*ar_?ready$", re.I)),
    ("rid",     re.compile(r"hbm_.*r_?id$", re.I)),
    ("rdata",   re.compile(r"hbm_.*r_?data$", re.I)),
    ("rvalid",  re.compile(r"hbm_.*r_?valid$", re.I)),
    ("rready",  re.compile(r"hbm_.*r_?ready$", re.I)),
)


_SPI_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("sclk", re.compile(r"(?:^|_)spi_?sclk$", re.I)),
    ("cs_n", re.compile(r"(?:^|_)spi_?(?:cs_n|ss_n)$", re.I)),
    ("mosi", re.compile(r"(?:^|_)spi_?mosi$", re.I)),
    ("miso", re.compile(r"(?:^|_)spi_?miso$", re.I)),
)

_ETH_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("tx_en",   re.compile(r"(?:^|_)(?:eth|gmii|rgmii)_tx_(?:en|valid|ctl)$", re.I)),
    ("tx_data", re.compile(r"(?:^|_)(?:eth|gmii|rgmii)_tx_?d(?:ata)?$", re.I)),
    ("rx_dv",   re.compile(r"(?:^|_)(?:eth|gmii|rgmii)_rx_(?:dv|valid|ctl)$", re.I)),
    ("rx_data", re.compile(r"(?:^|_)(?:eth|gmii|rgmii)_rx_?d(?:ata)?$", re.I)),
    ("link_up", re.compile(r"(?:^|_)eth_link_up$", re.I)),
    ("an_done", re.compile(r"(?:^|_)eth_an_done$", re.I)),
    ("an_fail", re.compile(r"(?:^|_)eth_an_fail$", re.I)),
)

_PCIE_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("tx_valid", re.compile(r"pcie_.*tx_?t?valid$", re.I)),
    ("tx_ready", re.compile(r"pcie_.*tx_?t?ready$", re.I)),
    ("tx_data",  re.compile(r"pcie_.*tx_?t?data$", re.I)),
    ("tx_last",  re.compile(r"pcie_.*tx_?t?last$", re.I)),
    ("rx_valid", re.compile(r"pcie_.*rx_?t?valid$", re.I)),
    ("rx_ready", re.compile(r"pcie_.*rx_?t?ready$", re.I)),
    ("rx_data",  re.compile(r"pcie_.*rx_?t?data$", re.I)),
    ("rx_last",  re.compile(r"pcie_.*rx_?t?last$", re.I)),
    ("link_up",  re.compile(r"pcie_.*link_?up$", re.I)),
    ("speed",    re.compile(r"pcie_.*(?:cfg_)?speed$", re.I)),
    ("lanes",    re.compile(r"pcie_.*(?:cfg_)?(?:width|lanes)$", re.I)),
)

_UART_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("txd", re.compile(r"(?:^|_)(?:uart_?)?txd?$", re.I)),
    ("rxd", re.compile(r"(?:^|_)(?:uart_?)?rxd?$", re.I)),
)

_I2C_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("scl", re.compile(r"(?:^|_)(?:i2c_?)?scl(?:_i|_o|_io)?$", re.I)),
    ("sda", re.compile(r"(?:^|_)(?:i2c_?)?sda(?:_i|_o|_io)?$", re.I)),
)

_WB_PATS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("cyc",   re.compile(r"(?:^|_)wb?_?cyc(?:_o|_i)?$", re.I)),
    ("stb",   re.compile(r"(?:^|_)wb?_?stb(?:_o|_i)?$", re.I)),
    ("we",    re.compile(r"(?:^|_)wb?_?we(?:_o|_i)?$", re.I)),
    ("ack",   re.compile(r"(?:^|_)wb?_?ack(?:_o|_i)?$", re.I)),
    ("adr",   re.compile(r"(?:^|_)wb?_?adr(?:_o|_i)?$", re.I)),
    ("dat_w", re.compile(r"(?:^|_)wb?_?dat(?:_o)?$", re.I)),
    ("dat_r", re.compile(r"(?:^|_)wb?_?dat(?:_i)?$", re.I)),
    ("sel",   re.compile(r"(?:^|_)wb?_?sel(?:_o|_i)?$", re.I)),
)

# Clock / reset naming. Anchored, so ``reset_done`` or ``clk_div2`` never match,
# while every common prefix style (``s_axi_aresetn``, ``i_rst_n``, ``core_clk``) does.
# 时钟名识别。旧正则 `^(?:[a-z0-9]+_)*(?:[ahps]?clk|clock)$` 要求时钟词出现在
# **末尾**，于是 `clk_extra`（第二时钟）、`clk2`、`clk_i`、`clk_in` 这些极常见
# 的命名全都识别不到：它们会落进 out_of_scope_ports 被 tie 到 1'b0，而
# `_is_clock()` 本该给这类端口加 "clock/reset-like port left out of scope"
# 警告 —— 识别不到就连警告都没有（实测 clk_extra 静默 tie-off，零诊断）。
# 多时钟设计里把第二个时钟 tie 到 0 是灾难性的，必须能识别并警告。
_CLK_RE = re.compile(
    r"^(?:[a-z0-9]+_)*"
    r"(?:[ahps]?clk|clock)"          # 时钟词
    # 可选后缀/序号，允许叠加两层：clk_i、clk2、clk_extra、clk_extra_i
    r"(?:_(?:in|i|o|extra|aux|2nd|b|p|n))*"
    r"(?:\d+)?"
    r"$",
    re.I,
)
# reset 名：除了 rst/reset 家族，还要认 power-on-reset 家族（por / poreset /
# power_on_reset / pon）。`por_n` 是工业界非常标准的 POR 端口名（实测仓库自带的
# soc_omni_bus_hub.sv 就用 `if (!por_n)`，且它是唯一复位），漏检的后果不是少报
# 一条 warning：emit_testbench 的每条协议都硬连复位脚，检测不到就直接拒绝生成
# 该 DUT 的 TB —— 一个 6 协议 DUT 因此 6 条路径全被挡掉。
# 复位名识别。与时钟（缺陷 164）同构：旧式样要求复位词出现在名称**末尾**
# （只允许一个 `_n`/`_b` 后缀），于是 `rst_extra`（第二复位域）、`rst2`、
# `rst_i`、`reset_extra`、`rst_async`、`rst_sync_i` 全都识别不到。这类端口会
# 落进 out_of_scope_ports 被 tie 到固定电平，而 `_is_reset()` 返回 False 时连
# "clock/reset-like port left out of scope" 警告都不会出现 —— 复位被拉死是
# 灾难性的（整块逻辑永不出复位态，仿真可能照样报 PASS）。
_RST_RE = re.compile(
    r"^(?:[a-z0-9]+_)*(?:[ahps]?reset|[ahps]?rst|nreset|nrst"
    r"|n?por|n?poreset|n?power_?on_?reset|n?pon)"
    # 极性后缀（_n/_b）在前，随后允许叠加的修附属后缀与序号：
    # rst_n / rst_i / rst_extra / rst_async / rst_sync_i / rst2 / rst_b
    #
    # **`rst_ni` 必须能识别**（真实 IP 压测发现，changelog/155）：
    # lowRISC Ibex 等主流 RISC-V 核用 `rst_ni` 命名复位端口
    # （n = active-low，i = input）。旧模式把 `_ni` 当成单个后缀，
    # 而 `_ni` 不在允许列表里 -> `_is_reset('rst_ni')` 返回 False ->
    # extract_interfaces 对 ibex_core 报告 `reset: None`。
    # 这类命名在低功耗/汽车 IP 里极其常见（`_ni`/`_no`/`_pi`/`_po`
    # 表示"极性 + 方向"两段叠加）。
    #
    # 修法：允许「极性字母 + 方向字母」的**两字母复合后缀**作为一个单元。
    # 只放宽到 n/b/a 与 i/o/in/out 的组合，不引入任意两字母后缀
    # （那会把 `rst_x` 之类误判成复位）。
    r"(?:_?[nb])?"
    r"(?:_(?:in|i|o|extra|aux|2nd|b|p|n|async|sync|a|hard|soft|"
    r"[nb][io]|[ap][io]))*"
    r"(?:\d+)?"
    r"$",
    re.I,
)


def _norm_prefix(raw: str) -> str:
    """把端口名前缀归一成「接口组名」。

    方向前缀 `i_` / `o_` / `in_` / `out_` 必须剥掉 —— 否则同一总线会被拆成
    两组：`i_psel` 组名 "i"、`o_pready` 组名 "o"，于是输出口全部落进
    out_of_scope_ports，识别出的接口只有一半信号（实测 i_psel/i_penable/...
    + o_pready/o_prdata/o_pslverr 的 APB：只认出 group="i" 的 6 个信号，
    3 个输出口被当成本总线之外的端口）。

    注意 `_norm_prefix` 已在调用点按「pat 匹配位置之前的子串」传入（见
    classify_module），所以这里只需要处理缀在组名首尾的方向词。
    """
    # 归一前先剥方向词：`i_psel` 的 _APB_PATS 是 `(?:^|_)psel`，于是
    # m.start() 落在下划线**之后**，传进来的 raw 就是裸 "i"（不含下划线）。
    # 因此这里要同时接受 `i` / `i_` / `in` / `in_` 等形态。
    norm = re.sub(r"^(?:in|out|i|o)(?:_|$)", "", raw.strip(), flags=re.I)
    return norm.strip("_").lower() or "default"


def _is_clock(name: str) -> bool:
    return bool(_CLK_RE.match(name))


def _is_reset(name: str) -> bool:
    return bool(_RST_RE.match(name))


def _reset_active_low(name: str) -> bool:
    n = name.lower()
    if re.search(r"(?:^|_)n(?:rst|reset)$", n):
        return True
    if n.endswith(("_n", "_b")):
        return True
    # 「极性 + 方向」复合后缀：`rst_ni` / `rst_no` / `rst_pi` / `rst_po`
    # （n/p = active-low/high，i/o = input/output）。低RISC Ibex 等主流 RISC-V
    # 核用 `rst_ni`，旧实现既认不出它是复位（见 _RST_RE 的注释），
    # 也不会判低有效。这里补上：末两字母若是 `[nb][io]`，看第一个字母定极性。
    if re.search(r"(?:^|_)[nb][io]$", n):
        return True
    # 后缀式低有效：`rst_n` / `resetb` / `aresetn`（`[ahps]?` 覆盖 aresetn/hresetn）。
    # 必须同时覆盖 POR 家族，否则 `por_n` 会被判成高有效。
    if re.match(r"^(?:[a-z0-9]+_)*[ahps]?(?:reset|rst|por|poreset|power_?on_?reset|pon)[nb]$", n):
        return True
    # 前缀式低有效（`nrst` / `npor` / `nporeset`，实测见于工业 RTL）。
    return bool(re.match(
        r"^(?:[a-z0-9]+_)*n(?:reset|rst|por|poreset|power_?on_?reset|pon)$", n))


def _infer_sv_iface_protocol(iface_type: str, port_name: str) -> str:
    probe = f"{iface_type} {port_name}".lower()
    if "axi" in probe and ("stream" in probe or "axis" in probe):
        return "axi4_stream"
    if "axi" in probe:
        return "axi4_lite"
    if "apb" in probe:
        return "apb"
    return "sv_interface"


def classify_module(mod: SVModuleAST,
                    iface_defs: Optional[Dict[str, Any]] = None,
                    struct_defs: Optional[Dict[str, Any]] = None
                    ) -> Dict[str, Any]:
    """把一个模块的端口分类成接口/时钟/复位/其它。

    ``iface_defs`` 是 ``{interface 类型名: IfaceDef}`` —— 提供时会把 SV
    interface 端口的**内部成员展开**成 ``port_map``（否则只标记为
    `unexpanded_sv_interfaces`）。见 `core/sv_iface_expand.py` 的说明。

    ``struct_defs`` 是 ``{struct 类型名: StructDef}`` —— 提供时会为
    packued-struct 类型的端口输出 ``struct_fields``（字段名 + 位宽），
    让 LLM 看到打包总线内部结构。
    """
    iface_defs = iface_defs or {}
    struct_defs = struct_defs or {}
    # **多时钟/多复位（真实工程缺陷）**：旧实现只认**第一个** clk 和第一个 rst
    # （`if clk is None`），其余时钟/复位落进 out_of_scope_ports 并被
    # `tie_off=1'b0`。大型 FPGA 子系统（配置面 pclk + 数据面 aclk + PHY
    # user_clk）接入后**直接死锁**：被 tie 的时钟永不翻转，依赖它的逻辑一直
    # 停在复位态。实测三时钟模块：clock=pclk，aclk 与 user_clk 都 tie 到 1'b0。
    #
    # 现在收集**全部**时钟与复位。向后兼容：`clock` / `reset` 仍返回第一个
    # （单域模块的既有消费者不受影响），另加 `clocks` / `resets` 列表。
    claimed = set()
    clocks: List[SVPortAST] = []
    resets: List[SVPortAST] = []
    # **协议候选信号优先**（实测回归）：SPI 的 `sclk`（serial clock）名字以
    # `clk` 结尾，会被 `_is_clock` 认成时钟域并被 `claimed` 抢走，导致随后
    # SPI 协议绑定失败 —— 真实 omnihub 参考设计里 `s_spi_sclk` 就是这样让
    # SPI 从 protocols 里消失的（实测）。
    #
    # 判据：如果某个端口名能被**任一**标准协议的 canonical 信号匹配上，
    # 就先不把它当时钟/复位（协议绑定用的是 token 后缀 + 方向 + 位宽多重
    # 证据，比单纯名字后缀可靠）。若最终没有协议真正绑定成功，也不会丢端口
    # —— 它仍在 `mod.ports` 里参与后续处理。
    _proto_candidate: Set[str] = set()
    for _proto, _ci in CANONICAL_INTERFACES.items():
        try:
            for _bi in bind_protocol(_ci, mod.ports, set()):
                # `BoundSignal.port` 可能是 SVPortAST 也可能是 str（不同绑定
                # 阶段），两种都要处理 —— 只取 str 会让候选集为空，排除逻辑
                # 静默失效（实测：改了但 s_spi_sclk 仍在 clocks 里）。
                for _v in _bi.signals.values():
                    _p = _v.port
                    _nm = _p if isinstance(_p, str) else getattr(_p, "name", "")
                    if _nm:
                        _proto_candidate.add(_nm)
        except Exception:            # noqa: BLE001 - 分类器不该因单个协议崩
            continue
    for p in mod.ports:
        if p.is_interface or p.direction != "input" or p.width != 1:
            continue
        if p.name in _proto_candidate:
            continue
        if _is_clock(p.name):
            clocks.append(p)
            claimed.add(p.name)
        elif _is_reset(p.name):
            resets.append(p)
            claimed.add(p.name)
    clk = clocks[0] if clocks else None
    rst = resets[0] if resets else None

    ifaces: List[Dict[str, Any]] = []
    # First classify explicit SystemVerilog interface/modport ports so they are never misclassified as 1-bit tie-offs.
    for p in mod.ports:
        if not p.is_interface:
            continue
        claimed.add(p.name)
        proto = _infer_sv_iface_protocol(p.interface_type, p.name)
        mp = p.modport.lower()
        role = "slave" if "slave" in mp or "slv" in mp else ("master" if "master" in mp or "mst" in mp else "unknown")
        # **展开 interface 内部成员**（真实工程关键能力）。
        #
        # 此前 `port_map` 恒为 {}，`unexpanded_sv_interfaces` 如实标记了限制
        # （不是静默），但 LLM/下游看不到 `awaddr`/`wdata`/`bresp` 这些字段，
        # 生成不了细粒度激励，`emit_testbench` 也只能拒绝生成。
        #
        # 有 interface 定义时按 modport 展开成 `{canonical: "s.awaddr"}`，
        # 与扁平端口的 port_map **同构** —— 下游不需要改就能按成员名接线。
        _pmap: Dict[str, str] = {}
        _member_meta: Dict[str, Dict[str, Any]] = {}
        _idef = (iface_defs or {}).get(p.interface_type)
        if _idef is not None:
            _mpname = p.modport or ""
            _members = _idef.member_map(_mpname)
            for _mname, _mem in _members.items():
                _pmap[_mname] = f"{p.name}.{_mname}"
                _member_meta[_mname] = {
                    "width_expr": _mem.width_expr,
                    "width": _mem.width,
                    "direction": _mem.direction,
                    "is_signed": _mem.is_signed,
                }
        ifaces.append({
            "protocol": proto,
            "group_prefix": p.name,
            "role": role,
            "addr_width": mod.parameters.get("AW"),
            "data_width": mod.parameters.get("DW"),
            "port_map": _pmap,
            "member_signals": _member_meta,
            "sv_interface": {"port": p.name, "interface_type": p.interface_type, "modport": p.modport},
            "missing_signals": [],
        })

    # ------------------------------------------------------------------
    # 标准接口 -> DUT 端口绑定
    #
    # 旧实现为每个协议维护一张「canonical 信号 -> 名字正则」表，并逐个
    # `pat.search(port)`。命名风格空间是无界的（psel / p_sel / psel_i /
    # s0_p_sel / s_axi_psel / PSel ...），每遇到一种就要打一条补丁 ——
    # 缺陷 131（方向前缀拆组）、166（方向后缀全失效）、170（burst 信号漏
    # 绑定）都是同一个病根的三次发作。
    #
    # 现在改为：标准接口在 canonical_iface 里**声明一次**（名称、方向、位宽
    # 语义、是否必需），绑定引擎把任意 DUT 端口名 token 化后按「token 后缀
    # 拼接 == canonical 名」匹配，剩余前导 token 作为通道/实例前缀分组。
    # TB 仍只面向 canonical 信号生成，再经 port_map 连到真实端口名。
    # ------------------------------------------------------------------
    # 顺序由 canonical_iface.bind_order() 派生：新增协议只改
    # CANONICAL_INTERFACES 一处即自动可绑定，不会出现「声明了但忘了接线」。
    _BIND_ORDER = bind_order()
    _REQ_FALLBACK: Dict[str, Tuple[str, ...]] = {
        "apb": REQUIRED_APB_SIGNALS,
        "axi4_lite": REQUIRED_AXIL_SIGNALS,
        "ahb_lite": ("hsel", "haddr", "htrans", "hwrite", "hwdata",
                     "hready", "hrdata", "hresp"),
        "ddr3": ("cs_n", "ba", "addr", "dq"),
        "ddr4": ("cs_n", "act_n", "bg", "ba", "adr", "dq"),
        "hbm": ("awaddr", "awvalid", "awready", "wdata", "wvalid", "wready",
                "araddr", "arvalid", "arready", "rdata", "rvalid", "rready"),
        "spi": ("sclk", "cs_n", "mosi", "miso"),
        "ethernet": ("tx_en", "tx_data", "rx_dv", "rx_data"),
        "pcie": ("tx_tvalid", "tx_tready", "tx_tdata",
                 "rx_tvalid", "rx_tready", "rx_tdata"),
        "axi4_stream": ("tdata", "tvalid", "tready"),
    }

    for proto in _BIND_ORDER:
        ci = CANONICAL_INTERFACES.get(proto)
        if ci is None:
            continue
        for bi in bind_protocol(ci, mod.ports, claimed):
            req_n, tot_n = interface_score(bi, ci)
            if tot_n < ci.min_signals:
                continue
            sigs = {k: v.port for k, v in bi.signals.items()}
            # 认同一个接口的判据：
            #   * 绑定信号数达到 min_signals（协议自身的最低特征数），且
            #   * 至少有一个「协议特征信号」绑上 —— 否则 AXI4 的 awaddr 之类
            #     可能在别的协议里凑够数量造成误认。
            # 注意不能用「required 信号的绑定数」，因为 SPI/ethernet 的
            # 全部信号在标准接口里都是可选（不同实现只暴露子集），
            # required 计数恒为 0 会把它们全部拒掉。
            req = _REQ_FALLBACK.get(proto) or tuple(
                s.name for s in ci.signals if s.required)
            # 特征信号命中数必须按 `req`（协议特征清单）统计，不能用
            # `interface_score` 的 required 计数 —— SPI/ethernet 的所有信号在
            # 标准接口里都标了 required=False（不同实现只暴露子集），于是
            # required 计数恒为 0，任何非空 `req` 都会把整个协议拒掉。
            if req and not any(x in sigs for x in req):
                continue
            claimed.update(v.port.name for v in bi.signals.values())
            # 双向拆分的「另一半」也属于这个接口：不加进 claimed 的话它会被
            # 当成 out_of_scope 再 tie 一次，与 TB 里的驱动/观察冲突。
            for _v in bi.signals.values():
                if _v.twin is not None:
                    claimed.add(_v.twin.name)

            aw_name = next((c for c in ("paddr", "awaddr", "araddr", "haddr",
                                        "addr", "adr") if c in sigs), None)
            dw_name = next((c for c in ("pwdata", "prdata", "wdata", "rdata",
                                        "hwdata", "hrdata", "dq",
                                        "tx_data", "rx_data", "tdata")
                            if c in sigs), None)
            aw_p = sigs.get(aw_name) if aw_name else None
            dw_p = sigs.get(dw_name) if dw_name else None
            probe = next((sigs[c] for c in ci.role_probes if c in sigs), None)
            role = ("slave" if probe is not None and probe.direction == "input"
                    else ("master" if probe is not None else "unknown"))
            eff_proto = proto
            if proto == "axi4_lite" and any(b in sigs for b in ci.burst_probes):
                eff_proto = "axi4"

            entry: Dict[str, Any] = {
                "protocol": eff_proto,
                "group_prefix": bi.group,
                "role": role,
                "addr_width": aw_p.width if aw_p else None,
                "data_width": dw_p.width if dw_p else None,
                "port_map": bi.port_map(),
                # 双向 canonical（DDR 的 dq）在真实 RTL 里常被拆成 in/out 两个
                # 端口，`port_map` 只能表达其中一个。`split_port_map` 给出
                # {canonical: {"in": 端口, "out": 端口}}，下游 TB 模板据此同时
                # 驱动写数据、观察读数据。
                "split_port_map": bi.split_port_map(),
                "port_details": bi.port_details(),
                "missing_signals": [x for x in req if x not in sigs],
                # 绑定证据：命名风格不再决定识别成功率，但调用方仍应能看到
                # 每个 canonical 信号被哪个真实端口、以什么拼写匹配上的。
                "binding": {
                    "matched": {k: v.matched for k, v in bi.signals.items()},
                    "ambiguous": bi.ambiguous,
                },
            }
            if bi.ambiguous:
                entry["binding"]["ambiguity_warning"] = (
                    "multiple DUT ports bind to the same canonical signal; "
                    "the highest-preference one was chosen - verify the binding"
                )
            if proto == "pcie":
                if "GEN" in mod.parameters:
                    entry["pcie_gen"] = mod.parameters["GEN"]
                if "LANES" in mod.parameters:
                    entry["pcie_lanes"] = mod.parameters["LANES"]
            ifaces.append(entry)

    oos = []
    for p in mod.ports:
        if p.name in claimed:
            continue
        if p.direction == "input":
            # width 可能为 0：typedef（enum/struct）或 interface 端口的位宽在
            # 纯文本解析下无法确定（实测 `input st_e state_in` 与
            # `input req_t req` 都是 width=0）。此时**不能**生成
            # f"{width}'b0" —— 那会产出非法字面量 `0'b0`（零位宽），下游
            # tb_emitter 直接把它写进 `.port(0'b0)`，生成物必然编译失败。
            # 位宽未知时用 '0（SV 的「全零、宽度由上下文决定」字面量）兜底，
            # 并由 diagnostics 提示调用方该端口位宽未解析。
            if p.width and p.width > 0:
                item = {"port": p.name, "dir": "input", "width": p.width,
                        "tie_off": f"{p.width}'b0"}
            else:
                item = {"port": p.name, "dir": "input", "width": p.width,
                        "tie_off": "'0",
                        "warning": f"width of port '{p.name}' could not be resolved "
                                   f"(typedef/interface type); tie_off uses unsized '0"}
            if _is_clock(p.name) or _is_reset(p.name):
                item["warning"] = "clock/reset-like port left out of scope; verify tie-off is intended"
            # 带上原始位宽表达式，便于 W015 指出到底是哪个表达式解析不了
            # （如 `W-1:0` 而 W 未定义），而不是只报一个空字符串。
            item["width_expr"] = getattr(p, "width_expr", "") or ""
            oos.append(item)
        else:
            oos.append({"port": p.name, "dir": p.direction, "width": p.width,
                        "observe_only": True,
                        "width_expr": getattr(p, "width_expr", "") or ""})
    # **协议绑定优先于时钟/复位归类**（实测回归）。
    #
    # `_is_clock` 按名字猜，而 SPI 的 `sclk`（串行时钟）与时钟域是两个概念：
    # 真实 omnihub 参考设计里 `s_spi_sclk` 是 **SPI 总线信号**，却因为名字以
    # `clk` 结尾被收进 `clocks`，导致 SPI 接口分类失败（实测 protocols 少一个）。
    #
    # 判据：已经被某个协议接口 `port_map` 绑定的端口，**不再当独立时钟域**。
    # 这是「更具体的证据优先」：协议绑定用了端口名 token 匹配 + 方向 + 位宽
    # 多重证据，比单纯的名字后缀可靠。
    _bound: Set[str] = set()
    for _i in ifaces:
        _bound.update((_i.get("port_map") or {}).values())
        # SV interface 端口本身也不是时钟（它是打包总线）
        _svp = (_i.get("sv_interface") or {}).get("port")
        if _svp:
            _bound.add(_svp)
    if _bound:
        clocks = [c for c in clocks if c.name not in _bound]
        resets = [r for r in resets if r.name not in _bound]
        clk = clocks[0] if clocks else None
        rst = resets[0] if resets else None

    # **struct packed 端口展开**：`input req_t req` 只给一行端口，LLM 看不到
    # `addr`/`len`/`valid`。真实工程用它打包总线（比 interface 更轻量）。
    # 契约/YAML 导出要走这些字段，所以单独列 `struct_fields`。
    _struct_ports: Dict[str, Any] = {}
    # builtin 解析器对 `types_pkg::req_t req` 这类**非内建类型**给出
    # width_expr='<error>'（它不认识 package 限定名）。所以还要按**端口名**
    # 去原始源码里找它的类型声明，否则 struct 端口永远展开不了（实测
    # `struct_ports` 恒为 {}）。这是"解析器能力边界"与"展开能力"的接线问题。
    _decl_types: Dict[str, str] = {}
    try:
        _src_for_types = Path(mod.file_path).read_text(encoding="utf-8",
                                                       errors="ignore")
        # module 名字之后的端口列表 `( ... )` 里找 `TypeName name`
        _hm = re.search(r"\bmodule\s+" + re.escape(mod.name) + r"\b", _src_for_types)
        if _hm:
            _after = _src_for_types[_hm.end():]
            _po = _after.find("(")
            _pc = _after.find(");", _po) if _po >= 0 else -1
            if _po >= 0 and _pc > _po:
                _plist = _after[_po + 1:_pc]
                # `[input|output|inout] [pkg::]TypeName [ranges] portname`
                for _dm in re.finditer(
                        r"(?:input|output|inout)\s+(?:logic\s+|wire\s+|reg\s+)?"
                        r"([A-Za-z_][A-Za-z0-9_$]*(?:::[A-Za-z_][A-Za-z0-9_$]*)?)"
                        r"\s*(?:\[[^\]]*\]\s*)?"
                        r"([A-Za-z_][A-Za-z0-9_$]*)", _plist):
                    _decl_types[_dm.group(2)] = _dm.group(1)
    except OSError:
        pass
    # **匿名 inline struct 端口**：`input struct packed { logic en; ... } cfg`
    # 没有 typedef 名，`parse_struct_typedefs()` 抓不到，`_decl_types` 也只
    # 会把它当成一个扁平向量。这里单独解析端口列表里的匿名结构体，
    # 按端口名建表，让字段层级进 `struct_ports`（审计二.2）。
    _anon_structs: Dict[str, Any] = {}
    try:
        from ..core.sv_iface_expand import parse_anonymous_struct_ports
        _anon_structs = parse_anonymous_struct_ports(_src_for_types)
    except Exception:      # noqa: BLE001 - 展开失败不该打死提取
        _anon_structs = {}
    for _p in mod.ports:
        _ty = (getattr(_p, "width_expr", "") or "").strip()
        if _ty in ("", "<error>", "logic", "wire", "reg", "bit"):
            _ty = _decl_types.get(_p.name, _ty)
        _tname = _ty.rsplit("::", 1)[-1].strip()
        _sd = struct_defs.get(_tname)
        if _sd is None:
            # 匿名 inline struct：按端口名取字段表
            _sd = _anon_structs.get(_p.name)
            if _sd is None:
                continue
            _struct_ports[_p.name] = {
                "struct_type": "(anonymous inline struct)",
                "direction": _p.direction,
                "fields": [
                    {"name": f.name, "width": f.width, "width_expr": f.width_expr}
                    for f in _sd.fields
                ],
                "total_width": sum(f.width for f in _sd.fields),
            }
            continue
        _struct_ports[_p.name] = {
            "struct_type": _ty,
            "direction": _p.direction,
            "fields": [
                {"name": f.name, "width": f.width, "width_expr": f.width_expr}
                for f in _sd.fields
            ],
            "total_width": sum(f.width for f in _sd.fields),
        }

    # ---- 通用（非标准）接口识别 ----
    # 标准总线已占用的端口不参与通用分类（否则 AXI4 的 awvalid/awready 会被
    # 重复报成自定义握手）。`_standard_claimed` 由上面 ifaces 的 port_map
    # 与 SV interface 端口聚合而成。
    _standard_claimed: Set[str] = set()
    for _i in ifaces:
        _standard_claimed.update(
            v for v in (_i.get("port_map") or {}).values() if v)
        _svp = (_i.get("sv_interface") or {}).get("port")
        if _svp:
            _standard_claimed.add(str(_svp))
    _ports_shape = [{"name": pp.name, "direction": str(pp.direction),
                     "width": int(pp.width)} for pp in mod.ports]
    _generic_ifaces = classify_generic(_ports_shape, claimed=_standard_claimed)
    _clock_domains = _clock_domain_map(mod, clocks)
    _unanchored = summarize_unanchored(
        _ports_shape, _generic_ifaces, claimed=_standard_claimed)

    return {
        "module_name": mod.name,
        "rtl_file": mod.file_path,
        "parser_backend": mod.parser_backend,
        "parameters": mod.parameters,
        "total_ports": len(mod.ports),
        # 向后兼容：单值字段仍给**第一个**时钟/复位（既有消费者依赖）。
        "clock": {"port": clk.name, "freq_mhz": 100.0} if clk else None,
        "reset": {"port": rst.name, "active_low": _reset_active_low(rst.name), "sync": True} if rst else None,
        # **全部**时钟/复位。下游（TB 生成、CDC 校验、多域激励）必须用这两个
        # 列表：只用单值字段会把多域模块当成单域，其余时钟被 tie 死。
        "clocks": [{"port": c.name, "freq_mhz": 100.0} for c in clocks],
        "clock_count": len(clocks),
        "resets": [{"port": r.name, "active_low": _reset_active_low(r.name),
                    "sync": True} for r in resets],
        "reset_count": len(resets),
        "multi_clock": len(clocks) > 1,
        "interfaces": ifaces,
        # interface 打包的总线端口（SV `interface` + modport）无法用扁平
        # port_map 表达：期望的 9/18 个信号在 interface 内部，DUT 顶层只有
        # `apb_if apb` 一个端口。旧实现照样报 protocol="apb" + port_map={} +
        # missing_signals=[]，**没有任何诊断**，调用方会以为抽到了可用接口；
        # 下游 emit_testbench 则报「DUT 缺少 psel->psel, ...」——把「端口是
        # interface 类型」误述成「DUT 漏了端口」，排查方向完全错。
        # 这里如实标记展开状态，并给出可定位的诊断。
        # **`interfaces_expandable` 一词两义，必须配一个能区分的字段**。
        #
        # 它的语义是"已识别接口的成员是否被展开出来了"。但 `ifaces` 为空时
        # 返回 True（没有接口 => 谈不上"没展开"，不算问题）。于是一个**根本
        # 没有接口**的模块与一个**接口已完整展开**的模块，都返回 True：
        #
        #     a.sv  无接口                     -> expandable=True
        #     b.sv  有 apb_if 但定义在别处     -> expandable=False
        #     c.sv  有 apb_if 且已展开         -> expandable=True   ← 与 a 同值
        #
        # 调用方据此判断"接口能不能用"就会把 a 与 c 混为一谈（实测确认）。
        # 保留旧字段不动（既有消费者/测试依赖它的值），另加 `interface_state`
        # 给出**三态**，让"没有接口"与"已展开"可以区分。
        "interfaces_expandable": any(bool(i.get("port_map")) for i in ifaces)
                                 if ifaces else True,
        "interface_state": (
            "none" if not ifaces
            else ("expanded" if any(bool(i.get("port_map")) for i in ifaces)
                  else "unexpanded")),
        "unexpanded_sv_interfaces": [
            {"port": i["sv_interface"]["port"],
             "interface_type": i["sv_interface"]["interface_type"],
             "modport": i["sv_interface"].get("modport") or "",
             "protocol": i["protocol"]}
            for i in ifaces
            if i.get("sv_interface") and not i.get("port_map")
        ],
        "struct_ports": _struct_ports,
        # ---- 通用（非标准）接口抽象 ----
        #
        # **为什么必须有这一节**（用户审计第二部分第一条）：真实大项目里
        # LLM 切出来的测试段边界很少全是标准 AXI/APB/PCIe，更多是自定义
        # valid/ready 流、SRAM/FIFO 读写口、start/done 控制口。
        # `canonical_iface.py` 的 14 类标准总线覆盖不到它们，于是全部落进
        # `out_of_scope_ports` 并被 tie 成 `1'b0` —— LLM 拿到这份清单
        # **无法生成有效激励**（实测 11 端口的自定义 DUT：s_valid=1'b0、
        # start=1'b0、ram_rdata=32'b0，全被 tie 死）。
        #
        # 这里用**结构证据**识别（而不是猜名字）：同 token 组内同时出现
        # valid 与 ready = 握手；有使能+地址+数据 = 存储口；有 start/done =
        # 控制口。每个结果都带 `evidence`（哪些端口、靠什么判据）与
        # `drive_hint`（该怎么驱动），让 LLM 能核对而不是盲信。
        "generic_interfaces": [g.as_dict() for g in _generic_ifaces],
        # 真正剩下没被任何抽象覆盖的端口（时钟/复位除外 —— 它们在上面
        # 的 clocks/resets 里单独报告）。把"已解释"与"未解释"分开报，
        # LLM 才能区分"我知道怎么驱动"与"这个口我不知道是什么"。
        "unanchored_ports": _unanchored,
        # **完整端口表**（名字 + 方向 + 位宽 + 位宽表达式）。
        #
        # 为什么必须单独给：下游（多端口 harness 生成、LLM 接线、位宽推算）
        # 需要**全部**端口的位宽，而既有字段都不完整：
        #   * `out_of_scope_ports` 只含未被协议绑定的端口 —— APB/AXI 绑过的
        #     端口不在里面，于是生成 harness 时 `paddr` 被当成 1 位；
        #   * `clock_domains` 只有名字、没有位宽；
        #   * `interfaces.port_map` 是 canonical->dut_port 映射，也不带位宽。
        # 用三个不完整来源拼凑是生成错误的温床，所以这里如实给全表。
        "ports": [
            {"name": pp.name, "direction": str(pp.direction),
             "width": int(pp.width),
             "width_expr": getattr(pp, "width_expr", "") or ""}
            for pp in mod.ports
        ],
        # ---- 端口 -> 时钟域映射 ----
        # LLM 做接口分解时，扁平端口列表不足以生成正确激励：它需要在
        # **正确的时钟沿**上驱动、在**正确的域**里采样，还要知道哪些口被
        # 使能信号门控（漏了使能条件，数据看起来驱动了但根本没被采样）。
        # 每个端口给 {domain, confidence, evidence, gated_by}；
        # 无据可依时显式给 "unknown" —— 归到错的域比报 unknown 更危险
        # （生成的激励看起来对、实际在错的域上驱动）。
        "clock_domains": _clock_domains,
        "out_of_scope_ports": oos,
    }


#: 时钟/复位端口名的判定（用于从"门控条件"里剔除它们）。
#: 与 `iface_extractor._is_clock/_is_reset` 同源思路，但这里只要够用即可。
_CLK_PORT_RE = re.compile(
    r"(?:^|_)(?:clk|clock|ck|aclk|pclk|hclk|clkin|clkout)(?:_|$)", re.IGNORECASE)
_RST_PORT_RE = re.compile(
    r"(?:^|_)(?:rst|reset|rstn|resetn|aresetn|presetn|hresetn)(?:_|$)",
    re.IGNORECASE)


def _clock_domain_map(mod: Any, clocks: List[Any]) -> Dict[str, Dict[str, Any]]:
    """把每个端口映射到它所属的时钟域。

    ## 为什么需要（用户审计第二部分第三条）

    LLM 做接口分解时，仅靠扁平端口列表容易：
      * 在生成激励时**漏掉使能条件**（不知道某个数据口只在 `en` 高时有效）；
      * **搞错时钟域**（把 `aclk` 域的输入按 `pclk` 采样，或在错误的沿上驱动）。

    所以需要回答三个问题：这个端口**属于哪个时钟域**、它是**输入还是输出**、
    以及它是否**被某个使能/有效信号门控**。

    ## 判据（按证据强度递减，全部来自 RTL 源码文本）

    1. **always 块归属**：`always_ff @(posedge aclk)` 里被赋值/读取的信号
       -> 属于 `aclk` 域。这是最硬的证据（寄存器实际在哪个域）。
    2. **端口名 token**：`aclk` 域常有 `a*` 前缀的配套信号（`adata`/`avalid`），
       但这个判据弱，只在 1 得不到结论时用，并降低 confidence。
    3. **无证据 -> `unknown`**：**不猜**。归到错误时钟域比报 unknown 更危险
       （生成的激励看起来对、实际在错的域上驱动）。

    返回值：`{端口名: {domain, confidence, evidence, gated_by}}`。
    `gated_by` 是该端口在 RTL 里与哪个使能/有效信号一起出现（同 always 块内
    的 if 条件里提到的信号），LLM 据此知道要不要额外驱动使能。
    """
    out: Dict[str, Dict[str, Any]] = {}
    src = ""
    try:
        src = Path(mod.file_path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        src = ""

    clk_names = [str(c.name) for c in clocks]
    port_names = [str(pp.name) for pp in mod.ports]

    if src and clk_names:
        # 逐个 always 块分析：定位块头里的时钟名，再看块体内出现哪些端口
        for m in re.finditer(r"always(?:_ff|_comb|_latch)?\s*@\s*\(([^)]*)\)",
                             src):
            header = m.group(1)
            # 块体：从 always 行到下一个 always/endmodule/同层 end
            tail = src[m.end():]
            _stop = re.search(r"\balways(?:_ff|_comb|_latch)?\b|\bendmodule\b", tail)
            block = tail[:_stop.start()] if _stop else tail[:4000]
            owner_clk = None
            for ck in clk_names:
                if re.search(rf"\b{re.escape(ck)}\b", header):
                    owner_clk = ck
                    break
            if owner_clk is None:
                continue          # 组合块不定义时钟域（由驱动它的寄存器域决定）
            # 块内出现的端口 -> 归入该时钟域
            # 门控信号：`if (...)` 条件里出现的端口
            gates: List[str] = []
            for gm in re.finditer(r"\bif\s*\(([^)]*)\)", block):
                for pn in port_names:
                    if re.search(rf"\b{re.escape(pn)}\b", gm.group(1)):
                        if pn not in gates:
                            gates.append(pn)
            for pn in port_names:
                if pn == owner_clk:
                    continue
                if not re.search(rf"\b{re.escape(pn)}\b", block):
                    continue
                # **复位/时钟本身不算"被门控"**。它们出现在 if 条件里是因为
                # 复位分支（`if (!resetn) ... else if (en) ...`），不是数据
                # 通路的使能。把它们列进 gated_by 会让 LLM 以为"要先释放
                # 复位才能采样这个信号"——虽然事实如此，但那是全局前提、
                # 不是这个端口特有的门控条件，混在一起会掩盖真正的使能信号。
                _is_rst_clk = bool(
                    _CLK_PORT_RE.search(pn) or _RST_PORT_RE.search(pn))
                _gates = [] if _is_rst_clk else [
                    g for g in gates
                    if g != pn and not _CLK_PORT_RE.search(g)
                    and not _RST_PORT_RE.search(g)
                ]
                prev = out.get(pn)
                if prev and prev.get("confidence") == "high":
                    # 多个块引用同一端口。**只有真正跨域才记 `also_in`**：
                    # 同一端口在同域的两个 always 块里出现是常态（例如
                    # `presetn` 在两个 pclk 块里），那不是 CDC 线索。
                    # 旧写法无条件追加当前块所属的域，导致 `also_in` 里出现
                    # 与主域相同的 `pclk` —— 看着像"跨域"，实际是同域，
                    # 会让调用方白白去排查一条不存在的 CDC 路径。
                    if owner_clk != prev.get("domain"):
                        prev.setdefault("also_in", [])
                        if owner_clk not in prev["also_in"]:
                            prev["also_in"].append(owner_clk)
                    # 合并门控条件（不同块可能由不同使能门控）
                    for g in _gates:
                        if g not in prev["gated_by"]:
                            prev["gated_by"].append(g)
                    continue
                out[pn] = {
                    "domain": owner_clk,
                    "confidence": "high",
                    "evidence": f"referenced inside `always @(... {owner_clk} ...)` block",
                    "gated_by": _gates,
                }

    # 令牌前缀推断（弱证据，仅对仍无结论的端口）
    for pn in port_names:
        if pn in out:
            continue
        toks = re.split(r"[_\W]+", pn.lower())
        for ck in clk_names:
            ck_toks = [t for t in re.split(r"[_\W]+", ck.lower()) if t]
            if not ck_toks:
                continue
            # 时钟名去掉 clk 词干后的前缀（`aclk` -> "a"，`pclk` -> "p"）
            stem = [t for t in ck_toks if t not in ("clk", "clock", "i", "o")]
            if not stem:
                continue
            if any(t in toks for t in stem):
                out[pn] = {
                    "domain": ck,
                    "confidence": "low",
                    "evidence": f"name token prefix matches clock '{ck}' "
                                f"(weak evidence - verify against the RTL)",
                    "gated_by": [],
                }
                break

    # 无证据的端口显式标 unknown，**不猜**
    for pn in port_names:
        if pn in out:
            continue
        out[pn] = {
            "domain": "unknown",
            "confidence": "none",
            "evidence": "no always-block reference and no clock-name token "
                        "match; refusing to guess a clock domain",
            "gated_by": [],
        }
    return out


def _apply_param_overrides(
    mod: SVModuleAST, param_overrides: Dict[str, Any]
) -> Tuple[SVModuleAST, Dict[str, Any]]:
    """Merge caller-supplied parameter overrides (e.g. from instantiation_params) and re-evaluate port widths."""
    from dataclasses import replace as _dc_replace

    from ..core.lexer import eval_int_expr
    applied: Dict[str, Any] = {}
    if not param_overrides:
        return mod, applied
    merged = dict(mod.parameters or {})
    # **未知参数名必须剔除**，不能原样进入 `applied`。
    #
    # `applied` 会被 `emit_harness` 直接用来生成 DUT 例化的 `#(.NAME(val))`。
    # 传入一个模块里不存在的参数名时，旧行为照抄进去，于是**生成物编译失败**：
    #
    #     tb_dut_harness.sv:37: error: parameter `NOSUCHPARAM` not found in `dut`
    #     2 error(s) during elaboration.
    #
    # 错误指向**生成的文件**，而根因在调用参数 —— 与本项目多次修过的那类
    # "错误信息指向别处"同型。而且此时 `applied_param_overrides` 回显里还
    # 写着这个名字，等于工具自己也认为它生效了。
    #
    # 只接受模块**声明过**的参数（`mod.parameters`）。真实场景里用户可能把
    # 父级例化的参数名（`_apply_param_overrides` 的典型来源）误用到子模块上，
    # 那种情况正是要挡住的。
    _declared = set(merged)
    _modname = str(getattr(mod, "name", "") or "")
    for k, v in param_overrides.items():
        # **支持 `父模块.参数名` 形式**：`index_repo` 输出的
        # `instantiation_params` 键是 `{子模块: [{instance, params}]}`，
        # 调用方把它摊平成 `sub.DW=32` 传进来时，键带模块名前缀。
        # 只认裸 `DW` 会把这种形式判成"未知"并剔除 —— 而它恰恰是
        # `instantiation_params` 的典型用法（审计二.3）。
        _k = str(k)
        if _k not in _declared and "." in _k:
            _owner, _pname = _k.split(".", 1)
            if _owner == _modname and _pname in _declared:
                _k = _pname
        # 未声明的参数：**在写入之前**就跳过（不进 merged、不进 applied，
        # 也就不进生成物的 #(...)）。判断必须在赋值前 —— 第一版写在赋值
        # 之后，`continue` 成了空操作，覆盖照样写进去了。
        if _k not in _declared:
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            iv = int(v)
            merged[_k] = iv
            applied[_k] = iv
        elif isinstance(v, str):
            ev = eval_int_expr(v, merged)
            if ev is not None:
                merged[_k] = ev
                applied[_k] = ev
            else:
                applied[_k] = v
    # 把"哪些名字没被接受"随返回值送出去。用保留键而不是改函数签名：返回值
    # 已被多处调用（且是 Tuple[mod, applied] 的稳定契约），改签名会波及调用方；
    # 保留键以 `_` 开头且不会与真实参数名冲突（SV 参数名不能以数字外的下划线
    # 开头也合法，但 `_unknown_` 这种双下划线形状在真实 RTL 里不会出现）。
    # 用**剥前缀后**的键判断"没被接受"：`sub.DW` 已映射到 `DW` 并生效，
    # 不能再把它算成未知（否则 applied 同时写着「DW=32 已生效」和
    # 「sub.DW 未知」，自相矛盾 —— 实测这个矛盾会误导调用方以为参数没应用）。
    def _resolved_key(k: str) -> str:
        if str(k) in _declared:
            return str(k)
        if "." in str(k):
            _owner, _pname = str(k).split(".", 1)
            if _owner == _modname and _pname in _declared:
                return _pname
        return str(k)

    _unknown = [str(k) for k in param_overrides
                if _resolved_key(str(k)) not in _declared]
    if _unknown:
        applied["_unknown_param_overrides_"] = _unknown

    # **slang 后端会丢失符号位宽表达式**：它把 `[DATA_W-1:0]` 直接求值成
    # `logic[7:0]`，于是 `width_expr` 里只剩字面量 —— 拿它去代入新的
    # `DATA_W=64` 当然无效（实测：`parameters` 更新了但端口宽度仍是 8）。
    # `builtin` 后端则正确保留 `[DATA_W-1:0]`。
    #
    # 修法：slang 后端下，从**原始 RTL 源码**按端口名补回符号表达式。
    # 只在"表达式里不含参数名"时才回源（含参数名说明已经是符号形式，无需补）。
    _src_expr: Dict[str, str] = {}
    if getattr(mod, "parser_backend", "") == "slang":
        try:
            _raw = Path(str(getattr(mod, "file_path", ""))).read_text(
                encoding="utf-8", errors="ignore")
            for _pm in re.finditer(
                r"\b(input|output|inout)\b[^,;)]*?\[([^\]]+)\]\s+(\w+)",
                    _raw):
                _src_expr[_pm.group(3)] = _pm.group(2)
        except OSError:
            _src_expr = {}
    _param_names = {str(k) for k in merged}

    new_ports: List[SVPortAST] = []
    for port in mod.ports:
        wexpr = (getattr(port, "width_expr", "") or "").strip()
        # 若当前表达式不含任何参数名，但源码里有符号表达式，用源码的
        _sx = _src_expr.get(port.name)
        if _sx and not any(re.search(rf"\b{re.escape(k)}\b", wexpr)
                           for k in _param_names):
            if any(re.search(rf"\b{re.escape(k)}\b", _sx)
                   for k in _param_names):
                wexpr = f"[{_sx}]"
        new_w = port.width
        if wexpr and wexpr not in ("<error>", "logic", "wire", "reg", "bit"):
            m_rng = re.match(r"^\[?\s*(.+?)\s*:\s*(.+?)\s*\]?$", wexpr)
            if m_rng:
                hi = eval_int_expr(m_rng.group(1), merged)
                lo = eval_int_expr(m_rng.group(2), merged)
                if hi is not None and lo is not None:
                    new_w = abs(hi - lo) + 1
            else:
                ev = eval_int_expr(wexpr, merged)
                if ev is not None and ev > 0:
                    new_w = ev
        new_ports.append(_dc_replace(port, width=new_w) if new_w != port.width else port)
    return _dc_replace(mod, parameters=merged, ports=tuple(new_ports) if isinstance(mod.ports, tuple) else new_ports), applied


def tool_extract_interfaces(
    rtl_file: str,
    module_name: Optional[str] = None,
    emit_draft_yaml: Optional[str] = None,
    staged_rtl_files: Optional[List[str]] = None,
    parser_backend: str = "auto",
    filelist: Optional[str] = None,
    param_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    p = Path(rtl_file)
    if not p.is_file():
        if not str(rtl_file or "").strip():
            return err_result(
                "extract_interfaces",
                "rtl_file is empty: provide the path to the RTL (.v/.sv) file.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": "rtl_file", "message": "rtl_file is empty."}],
            )
        return err_result(
            "extract_interfaces",
            f"RTL file not found: {rtl_file}",
            diagnostics=[{"severity": "ERROR", "code": "E010",
                          "path": rtl_file,
                          "message": "The RTL path does not exist or is not a file."}],
        )
    # `staged_rtl_files` 的语义是「与目标文件同批编译」，所以每个条目都必须是
    # 真实存在的**文件**。缺陷 161 前该参数只被写进返回值的 rtl_files 字段，
    # 从未传给解析器 —— 不存在的路径、目录都能通过，且对解析结果零影响。
    if staged_rtl_files:
        # 相对路径的解析基准（按顺序尝试，命中即用）：
        #   1. rtl_file 所在目录；
        #   2. rtl_file 的父目录（= project root 的常见布局，如
        #      `staged_rtl_files=["rtl/reg_slave.sv"]` 配 `rtl_file=proj/rtl/x.sv`）；
        #   3. 当前工作目录（测试/脚本常直接传 cwd 相对路径）。
        # 三种约定在真实调用里都出现过，只支持一种会把合法路径误判成「不存在」。
        _rtl_dir = p.resolve().parent
        _rroots = [_rtl_dir]
        if _rtl_dir.parent != _rtl_dir:
            _rroots.append(_rtl_dir.parent)
        _bad: List[str] = []
        _resolved_staged: List[str] = []
        for _s in staged_rtl_files:
            _sp = Path(_s)
            if not _sp.is_absolute():
                _hit = next((_r / _sp for _r in _rroots if (_r / _sp).is_file()), None)
                _sp = _hit if _hit is not None else _sp.resolve()
            if not _sp.is_file():
                _bad.append(f"{_s} ({'directory' if _sp.is_dir() else 'not found'})")
            else:
                _resolved_staged.append(str(_sp.resolve()))
        staged_rtl_files = _resolved_staged
        if _bad:
            return err_result(
                "extract_interfaces",
                "Invalid staged_rtl_files entries: "
                + ", ".join(_bad)
                + ". Each entry must be an existing RTL/header file compiled together "
                "with rtl_file (package or interface definitions imported by it).",
            )
    # 收集 slang 后端的回退原因：slang 装了却没生效时对调用方可见，
    # 而不是静默退回 builtin（否则「可选 slang AST 后端」就是虚报）。
    parse_diags: List[str] = []
    # **工程编译上下文**：真实 RTL 靠 `ifdef SIMULATION / `ifdef FPGA 切换端口
    # 与例化。缺宏时 AST 与真实综合/仿真形态**不一致**（端口数都可能不同）。
    # filelist 提供宏、include 顺序与同批编译文件；不存在时容错降级（告警可见）。
    _ctx = None
    _ctx_warnings: List[str] = []
    if filelist:
        from .project_context import ProjectContext
        _ctx, _ctx_warnings = ProjectContext.try_from_filelist(filelist)
    mods = parse_sv_file(
        p, backend=parser_backend, diagnostics=parse_diags,
        staged_rtl_files=staged_rtl_files, project_ctx=_ctx,
    )
    if not mods:
        return err_result("extract_interfaces", f"No modules found in {rtl_file}")
    selected = [m for m in mods if m.name == module_name] if module_name else mods
    if not selected:
        return err_result("extract_interfaces", f"Module '{module_name}' not found.")
    _applied_overrides: Dict[str, Dict[str, Any]] = {}
    if param_overrides:
        _new_sel: List[SVModuleAST] = []
        for _m in selected:
            _m2, _ov = _apply_param_overrides(_m, param_overrides)
            _new_sel.append(_m2)
            _applied_overrides[_m2.name] = _ov
        selected = _new_sel

    # **收集 interface 定义**：目标文件里可能直接定义 interface，也可能在
    # 同批编译文件（`staged_rtl_files` / filelist）里。两处都扫，按名去重。
    #
    # 为什么要多文件：真实工程把 interface 放在单独的 `*_if.sv` 里，DUT 文件
    # 只有 `axi_lite_if.slave s` 这一行。只扫目标文件等于永远展开不了。
    _iface_defs: Dict[str, Any] = {}
    _struct_defs: Dict[str, Any] = {}
    try:
        from ..core.sv_iface_expand import parse_interface
        _cands = [p] + [Path(x) for x in (staged_rtl_files or [])]
        if _ctx is not None:
            _cands.extend(Path(x) for x in (_ctx.rtl_file_strs() or []))
        # **自动发现同目录的 interface / package 定义文件**。
        #
        # 真实工程惯例是把 interface 放在独立的 `*_if.sv`，DUT 文件里只有
        # `apb_if.slave apb` 一行。若只扫目标文件 + 调用方显式给的文件，那么
        # 除非调用方**知道**要传 `staged_rtl_files`，interface 永远展不开：
        # 实测 `dut_svif.sv`（同目录有 `apb_if.sv`）不给 staged 时
        # `unexpanded_sv_interfaces` 报 apb_if、port_map 为空 —— 而用户什么
        # 都没做错，文件就在旁边。
        #
        # 只扫**目标文件所在目录**（不递归、不扫全仓）：这是"就近可选依赖"，
        # 与 C 编译器的当前目录 include 语义一致；扫全仓会让大工程的每次
        # extract_interfaces 都变得很贵，而且可能引入**不相干**的同名 interface。
        _auto: List[Path] = []
        try:
            _d = p.parent
            for _c in sorted(_d.glob("*.sv")) + sorted(_d.glob("*.v")):
                if _c.resolve() == p.resolve():
                    continue
                # 只收明确含 interface / package 定义的文件，避免把无关 RTL
                # 也读进来（虽然只是读文本，但会拖慢大目录）。
                try:
                    _head = _c.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if "interface" in _head or "package" in _head:
                    _auto.append(_c)
        except OSError:
            pass
        _cands.extend(_auto)
        _seen_src: set = set()
        for _cf in _cands:
            _key = str(_cf.resolve()) if _cf.exists() else str(_cf)
            if _key in _seen_src:
                continue
            _seen_src.add(_key)
            try:
                _txt = _cf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            # struct typedef 也从同一批文件收（package 里常见）
            if "struct" in _txt:
                from ..core.sv_iface_expand import parse_struct_typedefs
                try:
                    for _sname, _sdef in parse_struct_typedefs(_txt).items():
                        _struct_defs.setdefault(_sname, _sdef)
                except Exception as _exc:      # noqa: BLE001
                    # 尽力收集：扫描目录里可能混着非本 DUT 的 struct 定义或
                    # 残缺文件，单个文件解析失败不该阻断整个 interface 抽取。
                    # struct 字段缺失只会让 struct_ports 少一项，不会静默改变
                    # 其它端口的判定。**但要让降级可见**：append 进 parse_diags
                    # （会以 W013 透传到 diagnostics），而不是纯 pass 吞掉 ——
                    # 否则「struct 字段没展开」无从排查。
                    parse_diags.append(
                        f"struct typedef parse failed in "
                        f"{_cf.name}: {_exc}")
            if "interface" not in _txt:
                continue
            # 一个文件可能有多个 interface：逐个解析
            for _im in re.finditer(r"\binterface\s+([A-Za-z_][A-Za-z0-9_$]*)",
                                   _txt):
                _iname = _im.group(1)
                if _iname in _iface_defs:
                    continue
                _idef = parse_interface(_txt, _iname)
                if _idef is not None:
                    _iface_defs[_iname] = _idef
    except Exception as _exc:      # noqa: BLE001 - 展开失败不该打死提取
        parse_diags.append(f"interface expansion failed: {_exc}")

    extracted = [classify_module(m, _iface_defs, _struct_defs)
                 for m in selected]
    if _applied_overrides:
        for _em in extracted:
            _ov = _applied_overrides.get(_em["module_name"])
            if _ov:
                _em["applied_param_overrides"] = _ov
    data: Dict[str, Any] = {"rtl_file": str(p.resolve()), "modules": extracted}
    if _ctx is not None:
        # 把生效的编译上下文**回显**给调用方：宏有没有真的传进去、include 顺序
        # 是什么，都必须是可见的 —— 否则「我传了 filelist」变成一种信仰。
        data["project_context"] = _ctx.summary()

    diagnostics: List[Dict[str, Any]] = []
    # 把 slang 回退/解析诊断透传（W013），避免静默降级
    for pd in parse_diags:
        diagnostics.append({
            "severity": "WARNING",
            "code": "W013",
            "path": p.name,
            "message": f"Parser backend: {pd}",
        })
    for m in extracted:
        if m["clock"] is None:
            diagnostics.append({"severity": "WARNING", "code": "W010", "path": m["module_name"], "message": "No clock port detected; defaulting to aclk@100MHz."})
        if m["reset"] is None:
            diagnostics.append({"severity": "WARNING", "code": "W011", "path": m["module_name"], "message": "No reset port detected; defaulting to aresetn active-low."})
        # 位宽表达式无法求值的端口（典型 `logic [W-1:0]` 而 W 未定义）会被
        # 保守退化成 width=0（未知）。这必须**明确告知**调用方 —— 旧实现静默
        # 当成 1 bit，下游按 1 位生成 TB 驱动/采样，宽度全错且无任何提示。
        for op in m.get("out_of_scope_ports") or []:
            if isinstance(op, dict) and op.get("width") == 0:
                diagnostics.append({
                    "severity": "WARNING",
                    "code": "W015",
                    "path": f"{m['module_name']}.{op.get('port')}",
                    "message": (f"Port '{op.get('port')}' has an unresolvable width "
                                f"expression {op.get('width_expr') or '(empty)'!r} (parameter "
                                "undefined?); width reported as 0 (unknown) instead of "
                                "silently defaulting to 1 bit."),
                })
        for iface in m["interfaces"]:
            if "sv_interface" in iface and m.get("parser_backend") != "slang":
                diagnostics.append({
                    "severity": "WARNING",
                    "code": "W012",
                    "path": f"{m['module_name']}.{iface['sv_interface']['port']}",
                    "message": f"SV interface port '{iface['sv_interface']['interface_type']}.{iface['sv_interface']['modport']}' detected by builtin parser; install slang to expand member signals.",
                })

    if emit_draft_yaml:
        m0 = extracted[0]
        # AXI4-Full 也归到这里：契约的 boundary.axi4_lite 是各类 AXI 端口的
        # 统一出口，AXI4-Full 设备若被排除会得到空 axi4_lite 段。
        axil = next((i for i in m0["interfaces"] if i["protocol"] in ("axi4_lite", "axi4")), None)
        apb = next((i for i in m0["interfaces"] if i["protocol"] == "apb"), None)
        boundary: Dict[str, Any] = {
            "module_name": m0["module_name"],
            "rtl_files": staged_rtl_files or [m0["rtl_file"]],
            "parameters": m0["parameters"],
            "clock": m0["clock"] or {"port": "aclk", "freq_mhz": 100.0},
            "reset": m0["reset"] or {"port": "aresetn", "active_low": True, "sync": True},
            "out_of_scope_ports": m0["out_of_scope_ports"],
        }
        # 只在 RTL 真的存在 AXI 接口（或两种接口都没有，保持旧行为）时写
        # axi4_lite 段。纯 APB 设备若写入空的 axi4_lite.port_map，validator 会把
        # 空 dict 当成「有 AXI 边界」并报 17 条 E001，让合法的纯 APB 契约无法
        # 通过自家校验（回归 33）。
        # 只在**确实存在** AXI 接口时写 axi4_lite 段。旧条件 `axil or not apb`
        # 对「AXI 和 APB 都没有」也成立，于是纯 DDR3/HBM/PCIe 设备会被凭空塞进
        # 一个 `axi4_lite: {port_map: {}}` —— draft 谎报了一种不存在的总线，
        # 下游按它选模板就会用错协议。真正「什么接口都没识别到」的兜底段在下面
        # （仅当 interfaces 为空时）。
        if axil:
            boundary["axi4_lite"] = {
                "addr_width": axil["addr_width"] or 12,
                "data_width": axil["data_width"] or 32,
                "role": axil["role"] if axil["role"] != "unknown" else "slave",
                "port_map": axil["port_map"],
            }
        if apb:
            boundary["apb"] = {
                "addr_width": apb["addr_width"] or 8,
                "data_width": apb["data_width"] or 32,
                "role": apb["role"] if apb["role"] != "unknown" else "slave",
                "port_map": apb["port_map"],
            }
        # **其余协议也要写进 draft**。旧实现只导出 axi4_lite / apb：一个 DDR3
        # 控制器生成的 draft 里根本没有 ddr3 段，反而被塞了一个
        # `axi4_lite: {port_map: {}}`（因为 `axil or not apb` 分支对「两者都
        # 没有」也成立）—— 用这份 draft 继续走 emit_testbench 会拿错协议模板。
        # 这里把每个已识别接口按协议名写入，并带上绑定证据（含双向拆分的
        # in/out 对），让 draft 真实反映 RTL。
        _exported = {"axi4_lite", "axi4", "apb"}
        for _if in m0["interfaces"]:
            _proto = _if["protocol"]
            if _proto in _exported:
                continue
            # full AXI4 已归入 axi4_lite 段（契约层统一出口），不重复写
            if _proto == "axi4":
                continue
            seg: Dict[str, Any] = {
                "role": _if["role"] if _if.get("role") not in (None, "unknown") else "slave",
                "port_map": _if.get("port_map") or {},
            }
            if _if.get("addr_width"):
                seg["addr_width"] = _if["addr_width"]
            if _if.get("data_width"):
                seg["data_width"] = _if["data_width"]
            if _if.get("split_port_map"):
                seg["split_port_map"] = _if["split_port_map"]
            if _if.get("pcie_gen") is not None:
                seg["pcie_gen"] = _if["pcie_gen"]
            if _if.get("pcie_lanes") is not None:
                seg["pcie_lanes"] = _if["pcie_lanes"]
            if _if.get("missing_signals"):
                seg["missing_signals"] = _if["missing_signals"]
            boundary[_proto] = seg
            _exported.add(_proto)
        # 只有在确实没有任何受支持接口时，才保留旧的 axi4_lite 占位段（契约
        # 层需要它作为统一出口）；有其它协议时不再凭空造空 AXI 段。
        if not m0["interfaces"] and "axi4_lite" not in boundary:
            boundary["axi4_lite"] = {
                "addr_width": 12, "data_width": 32, "role": "slave", "port_map": {}}
        if m0.get("instance_hierarchy"):
            boundary["instance_hierarchy"] = m0["instance_hierarchy"]
        draft = {
            "boundary": boundary,
            "test_plan": {
                "protocol_rules": {"check_valid_stability": True, "check_reset_outputs": True, "max_resp_cycles": 16, "allow_unaligned_addr": False},
                "register_rules": [{"rule_id": "REG_001", "name": "CTRL_REG", "offset": 0, "reset_value": 0, "access": "RW", "write_mask": 0xFFFFFFFF, "read_mask": 0xFFFFFFFF}],
                "illegal_addr_rules": [{"rule_id": "ILL_001", "offset": 0xFC, "expected_resp": "SLVERR"}],
                "stress_profile": {"random_backpressure": True, "iterations": 32, "seed": 20261120},
            },
        }
        out_p = Path(emit_draft_yaml)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(yaml.safe_dump(draft, sort_keys=False, allow_unicode=True), encoding="utf-8")
        data["draft_yaml_path"] = str(out_p.resolve())

    return ok_result("extract_interfaces", data, diagnostics=diagnostics)


if __name__ == "__main__":
    import sys

    from ..cli import run_single_tool

    sys.exit(run_single_tool("extract_interfaces"))

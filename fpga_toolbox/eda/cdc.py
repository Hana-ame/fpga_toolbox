"""跨时钟域（CDC）结构分析：基于 Yosys write_rtlil。

从 `eda_campaign.py` 拆出（P0-2）。当前能力：RTLIL 解析、寄存器时钟域归属、
跨域采样识别、**同步链深度**判定（depth>=2 视为两级同步器形态）、
组合单元驱动回溯（D 不是寄存器 Q 时沿组合逻辑找真正来源）。

**P2-3 多 bit 总线 CDC（已实现）**：识别「同一源向量的多个 bit 被逐 bit
并行同步」的危险形态，结果在 ``multibit_bus_crossings`` 并以 **E093** 告警。

为什么必须单独识别：逐 bit 同步的宽总线（如 32 位计数值逐位打两拍）在结构上
与安全的两级同步器**完全一样** —— 所以基于同步链深度的检查（本工具的 E092
逻辑）会把它判成 ``synchronized=True``，``unsynchronized_count=0``，报告
``ok=True``。但它语义上并不安全：各位在同一个目标沿由各自触发器采样，源向量
在传输中变化时可能锁到**从未存在过**的中间值。

静态判定依据：**跨时钟域且位宽 > 1 的触发器一律不安全**（E093）。

> 关键：向量整体写成一个 ``WIDTH 8`` 的触发器，与拆成 8 个 ``WIDTH 1``，
> 在综合后是**同样的 8 个独立 FF**，位间偏斜行为一致。所以不能因为
> 「位没被拆开写」就判定安全 —— 这是本工具初版的错误假设，由代码审查 F-01 修正。

**另**：异步复位跨域见 ``E094``/``W116``（复位是独立于 D 通路的第二条路径）。

使用本工具时不要把「crossing_count 正常」读成「CDC 全部安全」：
格雷码向量仍会被误报（静态分析无法识别编码性质）。
"""

from __future__ import annotations

import re
from pathlib import Path
from shlex import quote as shlex_quote
from typing import Any, Dict, List, Optional, Tuple

from ..core.slang_backend import _requires_tool
from ..core.types import err_result, ok_result
from .parsers import yosys_frontend_error_hint
from .yosys import _safe_yosys_top

# 带千分位逗号的数字模式（真实 VCS/DC 日志常写 `10,000`）。若只写 (\d+)，
# `delivered=10,000` 会被截成 10，导致**静默错判通过**。


# Yosys 的时序单元 cell 家族。**不能只匹配 `$dff`** —— 真实 RTL 罕见裸
# `$dff`，绝大多数带复位/使能，Yosys proc 之后会变成 `$adff`（异步复位）、
# `$sdff`（同步复位）、`$dffe`（使能）、`$adffe`/`$sdffe`（复位+使能）、
# `$dffsr`（置位/复位）等。实测一个教科书式双时钟设计（两个 always_ff 带
# 异步复位）在 Yosys 0.33 下产出 2 个 `$adff`，旧正则一个都匹配不到，
# 于是 detect_cdc 报告 multi_clock=False / crossing_count=0 —— **完全盲**。
# RTLIL 端口声明行。**必须容忍 `width N`**：Yosys 只给**多位**端口加 width，
# 单 bit 端口写作 `wire input 1 \clk`，多位端口写作 `wire width 8 input 3 \data`。
# 旧正则 `wire\s+input\s+\d+\s+(\S+)` 只匹配前者，**所有总线型输入端口全部漏掉**
# （实测：8bit `ext_bus` 不被识别为端口 -> 该端口直接跨域采样静默漏检）。
# 复位检测此前没暴露这个问题，因为复位几乎总是 1 bit。
_RTLIL_INPUT_RE = re.compile(r"\s*wire(?:\s+width\s+\d+)?\s+input\s+\d+\s+(\S+)")

_DFF_CELL_RE = re.compile(
    r"cell\s+\$(?:adff|sdff|dffe|adffe|sdffe|dffsr|dff)\s+\S+")



# **不应加 `@_requires_tool("yosys")`**（由 scripts/check_requires_tool.py 检出）：
# 输入是**已经由 yosys 产出的** RTLIL 字符串，本函数只做文本解析，不启动
# 子进程。加标记会让它在 zero-EDA 下被移出 Layer 4 分母，而 RTLIL 文本解析
# 正是 CDC 检测的核心逻辑（曾经因为漏匹配 `$adff` 导致整个检测器对真实 RTL 全盲）。
def _parse_rtlil_dff_domains(rtlil_text: str) -> Dict[str, str]:
    """从 Yosys write_rtlil 输出提取每个寄存器 -> 驱动它的时钟。

    每个 ``$dff`` cell 的形状：

        cell $dff $procdff$N
          parameter \\CLK_POLARITY 1'1
          connect \\CLK \\clkB
          connect \\D \\q1
          connect \\Q \\q2
        end

    返回 {Q 信号名: CLK 信号名}，用于判断跨时钟域采样。
    """
    domain: Dict[str, str] = {}
    cur: Optional[Dict[str, str]] = None
    for line in rtlil_text.splitlines():
        s = line.strip()
        if _DFF_CELL_RE.match(s):
            cur = {}
            continue
        if cur is None:
            continue
        mc = re.match(r"connect\s+\\CLK\s+\\(\S+)", s)
        if mc:
            cur["clk"] = mc.group(1)
        mq = re.match(r"connect\s+\\Q\s+\\(\S+)", s)
        if mq:
            cur["q"] = mq.group(1)
        if s == "end":
            if "q" in cur and "clk" in cur:
                domain[cur["q"]] = cur["clk"]
            cur = None
    return domain

# 同上：纯 RTLIL 文本解析，不碰 yosys 二进制。
def _parse_rtlil_derived_clocks(rtlil_text: str) -> Dict[str, set]:
    """从 RTLIL 提取「派生时钟」-> 其源时钟集合。

    动机：门控时钟 `assign gclk = clk & enable` 在 RTLIL 里是一个 `$and` cell，
    `gclk` 是它的输出、`clk` 是一个输入。这种 gclk 与 clk **同源**（只是被
    门控），不是独立的时钟域。若不识别，detect_cdc 会把所有带时钟门控的设计
    全报成 CDC 高危假阳性。

    做法：收集所有 `cell $and/$or/$mux/$not` 等信号的 A/B/Y 连接，建立
    「输出 -> {输入...}」的图，然后从每个可能的时钟名出发做深度受限的
    上溯，找到它所派生自的真实时钟根。

    返回 {派生信号名: {源时钟名,...}}；只收录能追到至少一个源时钟的项。
    """
    # cell 类型 -> (output port, [input ports])
    comb: Dict[str, Tuple[str, Tuple[str, ...]]] = {
        "$and": ("Y", ("A", "B")), "$or": ("Y", ("A", "B")),
        "$xor": ("Y", ("A", "B")), "$not": ("Y", ("A",)),
        "$mux": ("Y", ("A", "B", "S")), "$logic_and": ("Y", ("A", "B")),
        "$logic_or": ("Y", ("A", "B")), "$reduce_and": ("Y", ("A",)),
        "$reduce_or": ("Y", ("A",)),
    }
    # wire -> set of driver wires (for comb cells)
    drv: Dict[str, set] = {}
    cur: Optional[Dict[str, Any]] = None
    cur_kind = ""
    for line in (rtlil_text or "").splitlines():
        st = line.strip()
        mcell = re.match(r"cell\s+(\$[A-Za-z_0-9]+)\s+\S+", st)
        if mcell:
            cur_kind = mcell.group(1)
            cur = {} if cur_kind in comb else None
            continue
        if cur is None:
            continue
        # 端口连接的右侧**不一定**以反斜杠开头：`opt_expr` 会把组合单元的输出
        # 落到自动生成的中间线名上（`connect \Y $and$/path:4$1_Y`），随后再用
        # `connect \gclk $and$/path:4$1_Y` 接回真实信号。旧正则要求右侧也是
        # `\name`，这类间接连接全部匹配不上 -> 门控时钟的 A/B 输入丢失 ->
        # 同源判定失效 -> gclk 被当成独立时钟域（实测回归：
        # test_detect_cdc_ignores_gated_clock_derived_from_same_source 报
        # "门控时钟不该报跨域"）。
        mc = re.match(r"connect\s+\\(\S+)\s+(\S+)", st)
        if mc:
            cur[mc.group(1)] = _rtlil_bare(mc.group(2))
        if st == "end":
            if cur_kind in comb:
                out_port, in_ports = comb[cur_kind]
                y = cur.get(out_port)
                if y:
                    ins = {cur[p] for p in in_ports if p in cur}
                    if ins:
                        drv.setdefault(y, set()).update(ins)
            cur = None
    # 间接连接：`connect \real_name $auto_line`。
    # 把 `$auto_line -> {ins}` 的驱动关系转发给 `real_name`，否则从真名出发
    # 上溯不到 A/B（门控时钟的 `gclk` 正是这种形态）。
    for line in (rtlil_text or "").splitlines():
        st = line.strip()
        ma = re.match(r"connect\s+\\(\S+)\s+(\$\S+)", st)
        if not ma:
            continue
        real, alias = ma.group(1), _rtlil_bare(ma.group(2))
        if alias in drv:
            drv.setdefault(real, set()).update(drv[alias])
    return drv

def _rtlil_bare(sig: str) -> str:
    """RTLIL 信号名去前导反斜杠：`\\src_q` -> `src_q`。

    各解析器（dff 域、组合驱动、FF 的 D/Q/CLK）必须用同一套命名，否则
    q_domain / comb 之间互相查不到，跨域会被静默漏掉。自动生成的线名
    （`$0\\s1[0:0]`）不以反斜杠开头，保持原样。
    """
    return sig[1:] if sig.startswith("\\") else sig

def _parse_rtlil_comb_drivers(rtlil_text: str) -> Dict[str, Tuple[str, List[str]]]:
    r"""解析组合逻辑单元的「输出信号 -> (单元类型, 输入信号列表)」。

    为什么 CDC 分析需要它：`detect_cdc` 原实现只在 ``\D`` 信号**恰好等于**某个
    寄存器的 ``\Q`` 时才认为存在跨域（``domain.get(d_signal)``）。可真实 RTL 里
    跨域信号极少裸接 —— 中间常有一层组合逻辑：

        wire muxed = sel ? src_q : 1'b0;      // $mux
        s1 <= src_q & en;                      // $and
        s1 <= src_q | x;                       // $or

    此时 ``\D`` 接的是 ``\muxed``/自动生成的有线名，``domain.get()`` 返回空，
    整条跨域**凭空消失**。实测这三种写法全部得到 ``crossing_count=0``：
    工具宣称「没有 CDC 风险」，而实际上这是 CDC 最危险的形态之一
    （组合毛刺直接被另一时钟域采样）。假阴性比假阳性危险得多，必须回溯。
    """
    drivers: Dict[str, Tuple[str, List[str]]] = {}
    cur_type: Optional[str] = None
    cur_outputs: List[str] = []
    cur_inputs: List[str] = []
    for line in rtlil_text.splitlines():
        s = line.strip()
        mcell = re.match(r"cell\s+(\$[A-Za-z0-9_$]+)\s", s)
        if mcell:
            cur_type = mcell.group(1)
            cur_outputs, cur_inputs = [], []
            continue
        if cur_type is None:
            continue
        if s == "end":
            for out in cur_outputs:
                drivers[_rtlil_bare(out)] = (cur_type, [_rtlil_bare(i) for i in cur_inputs])
            cur_type = None
            cur_outputs, cur_inputs = [], []
            continue
        mc = re.match(r"connect\s+\\([A-Za-z_][A-Za-z0-9_$]*)\s+(\S+)", s)
        if not mc:
            continue
        port, sig = mc.group(1), mc.group(2)
        if port == "Y":
            cur_outputs.append(sig)
        elif port in ("A", "B", "S"):
            cur_inputs.append(sig)
    return drivers


def _parse_rtlil_ff_widths(rtlil_text: str) -> Dict[str, Dict[str, Any]]:
    """提取每个时序单元 cell 的 Q 名、位宽、D 源与位选。

    返回 ``{q_name: {"width": int, "d": str, "d_bit": Optional[int], "clk": str}}``。

    为什么需要单独解析位宽与位选（P2-3 多 bit 总线 CDC）：

    **逐 bit 同步的宽总线在结构上与安全的两级同步器完全一样**，但语义上不安全
    —— 各位通过各自的触发器在同一时钟沿采样，若源向量在传输过程中变化，接收端
    会采到从未存在过的中间值（典型例子：8 位格雷码以外的二进制计数值，逐位
    同步后可能得到 0xFF -> 0x00 之间的任意中间态）。

    判定这两者的唯一静态依据就在 RTLIL 里：

    * 向量整体同步（安全）：``cell $dff`` + ``parameter`` 的 ``WIDTH 8`` +
      ``connect`` 的 ``D`` 指向整个向量名
    * 逐 bit 同步（危险）：多个 ``$dff`` + ``WIDTH 1`` +
      ``D`` 指向 ``src [0]`` / ``src [1]`` ...（带 ``[N]`` 位选）

    所以必须把 ``\\WIDTH`` 和带位选的 D 名一起取出来，仅靠 D/Q 名字无法区分。
    """
    out: Dict[str, Dict[str, Any]] = {}
    cur: Optional[Dict[str, Any]] = None
    width = 1
    for line in rtlil_text.splitlines():
        st = line.strip()
        if _DFF_CELL_RE.match(st):
            cur = {"width": 1, "d": "", "d_bit": None, "clk": ""}
            width = 1
            continue
        if cur is None:
            continue
        mw = re.match(r"parameter\s+\\WIDTH\s+(\d+)", st)
        if mw:
            width = int(mw.group(1))
            cur["width"] = width
            continue
        md = re.match(r"connect\s+\\D\s+(\S+?)(?:\s*\[(\d+)\])?$", st)
        if md:
            cur["d"] = _rtlil_bare(md.group(1))
            if md.group(2) is not None:
                cur["d_bit"] = int(md.group(2))
            continue
        mq = re.match(r"connect\s+\\Q\s+(\S+)", st)
        if mq:
            cur["q"] = _rtlil_bare(mq.group(1))
            continue
        mc = re.match(r"connect\s+\\CLK\s+(\S+)", st)
        if mc:
            cur["clk"] = _rtlil_bare(mc.group(1))
            continue
        if st == "end":
            if cur.get("q"):
                out[cur["q"]] = cur
            cur = None
    return out


def _analyze_multibit_bus(
    ff_widths: Dict[str, Dict[str, Any]],
    domain: Dict[str, str],
    crossings: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """识别跨时钟域的**多 bit 向量**（P2-3 / F-01）。

    ## 关键修正（代码审查 F-01，P0）

    **初版的核心假设是错的**。它认为「向量整体同步（``WIDTH N`` + ``D <向量名>``）
    是安全的，只有被拆成多个 ``WIDTH 1`` + ``D <向量名> [i]`` 才危险」。
    这个假设在数字电路上不成立：

    ```verilog
    always_ff @(posedge clk_b) begin
      s1 <= cnt_a;    // 8 位向量整体打一拍
      s2 <= s1;       // 再打一拍
    end
    ```

    这段是 **Verilog 里最常见的错误多 bit CDC 写法**。Yosys 会把它综合成**单个**
    ``WIDTH 8`` 的 ``$dff``，但落地到 FPGA 的 LUT/FF 或 ASIC 标准单元时，
    仍然是 **8 个独立的触发器**：位间布线偏斜与亚稳态窗口行为，与"拆成 8 个
    ``WIDTH 1``"**完全一样**。源向量多位同时翻转时（二进制计数器从 0x0F 到 0x10），
    接收端依然会锁存从未存在过的中间值。

    所以正确判据不是「位有没有被拆开写」，而是：

    > **凡跨时钟域且位宽 > 1 的触发器，默认都不安全**，
    > 除非显式证明是格雷码/握手/异步 FIFO（静态分析做不到，因此一律告警）。

    ## 现在的口径

    对每个跨域 crossing，取该 DFF 的 ``WIDTH``：

    * ``WIDTH == 1``  -> 单 bit，由 E092（同步链深度）判断，不算总线问题
    * ``WIDTH > 1``   -> **多 bit 总线**，一律 ``E093``，无论是否带位选、无论
      同步链多深

    返回每个总线：``source_vector``、``dest_clk``、``bit_count``（该 DFF 的位宽
    或涉及的位数）、``sync_chain_depth``、``safe=False``。

    已知边界（诚实声明）：无法识别格雷码。格雷码编码的向量跨域在物理上是安全的
    （每次只有 1 bit 变化），但静态分析看不出编码性质，因此**仍会告警**。
    这是刻意的保守取舍：漏报比误报危险，且告警文本会说明如何豁免。
    """
    buses: List[Dict[str, Any]] = []
    seen: set = set()

    # ---- 形态 1：同一个源向量的多个 bit 被拆成各自的 WIDTH 1 触发器 ----
    # （本工具初版只覆盖这一种，代码审查 F-01 指出还有形态 2。）
    # 按 (源向量, 目标时钟) 分组，>=2 个不同 bit 才算总线。
    bit_groups: Dict[tuple, List[int]] = {}
    for c in crossings:
        q = c.get("dff", "")
        info = ff_widths.get(q) or {}
        if int(info.get("width", 1) or 1) != 1:
            continue
        d_bit = info.get("d_bit")
        if d_bit is None:
            continue
        src = info.get("d") or c.get("source_reg") or ""
        dest = c.get("dest_clk") or ""
        if not src or not dest:
            continue
        bit_groups.setdefault((src, dest), []).append(int(d_bit))
    for (src_vec, dest_clk), bits in sorted(bit_groups.items()):
        uniq = sorted(set(bits))
        if len(uniq) < 2:
            continue        # 单个 bit 是正常同步器，不是总线问题
        depths = [c.get("sync_chain_depth", 0) for c in crossings
                  if (ff_widths.get(c.get("dff", "")) or {}).get("d") == src_vec
                  and c.get("dest_clk") == dest_clk]
        src_clks = {c.get("source_clk") for c in crossings
                    if (ff_widths.get(c.get("dff", "")) or {}).get("d") == src_vec
                    and c.get("dest_clk") == dest_clk}
        seen.add((src_vec, dest_clk, "bits"))
        buses.append({
            "source_vector": src_vec,
            "dest_clk": dest_clk,
            "source_clk": sorted(x for x in src_clks if x)[0] if src_clks else "",
            "bits_synchronized": uniq,
            "bit_count": len(uniq),
            "sync_chain_depth": min(depths) if depths else 0,
            "dff": "",
            "form": "split_bits",
            "safe": False,
            "risk": "HIGH",
            "note": (
                f"{len(uniq)} bit(s) of vector {src_vec!r} are split into separate "
                f"single-bit flops crossing into {dest_clk!r}. Each bit is captured "
                f"on its own flop, so if the source changes while the bits are "
                f"sampled the destination can latch a value that never existed. "
                f"Use a handshake, an async FIFO, or gray-code encoding."),
        })

    # ---- 形态 2：向量整体作为一个 WIDTH > 1 的触发器跨域（F-01）----
    for c in crossings:
        q = c.get("dff", "")
        info = ff_widths.get(q) or {}
        width = int(info.get("width", 1) or 1)
        src = info.get("d") or c.get("source_reg") or ""
        dest = c.get("dest_clk") or ""
        if not src or not dest or width <= 1:
            continue
        key = (src, dest, width)
        if key in seen:
            continue
        seen.add(key)
        buses.append({
            "source_vector": src,
            "dest_clk": dest,
            "source_clk": c.get("source_clk") or "",
            "bit_count": width,
            "bits_synchronized": list(range(width)),
            "sync_chain_depth": c.get("sync_chain_depth", 0),
            "dff": q,
            "form": "vector",
            "safe": False,
            "risk": "HIGH",
            "note": (
                f"{width}-bit vector {src!r} crosses into clock domain {dest!r} as "
                f"a wide flop (WIDTH {width}). Even when written as a single "
                f"`s1 <= src; s2 <= s1;` pair, synthesis maps this to {width} "
                f"INDEPENDENT flops with per-bit routing skew -- exactly like "
                f"bit-by-bit synchronizers. If two or more bits change at once the "
                f"destination can latch a value that never existed (e.g. a binary "
                f"counter wrapping 0x0F -> 0x10). Use a handshake, an async FIFO, or "
                f"gray-code encoding for multi-bit crossings. (Gray code is safe in "
                f"practice but cannot be recognised statically, so it is still "
                f"flagged -- document an exemption if the vector is provably "
                f"gray-coded.)"),
        })
    return buses


#: 带异步复位端口的 FF 家族，以及它们各自的复位端口名。
#: `$adff`/`$adffe`/`$aldff` 用 ARST（异步）；`$dffsr` 用 SET/RST 双端；
#: `$sdff`/`$sdffe` 的复位是**同步**的（SRST），不属于"异步复位跨域"问题
#: —— 同步复位本身就在本时钟域采样，不存在异步毛刺。
_ASYNC_RST_PORTS = {
    "$adff": ["ARST"], "$adffe": ["ARST"], "$aldff": ["ARST"],
    "$aldffe": ["ARST"], "$dffsr": ["SET", "RST"],
}
_FF_CELL_ANY_RE = re.compile(
    r"cell\s+(\$(?:adff|adffe|aldff|aldffe|dffsr|sdff|sdffe|dff|dffe))\s+\S+")


def _parse_rtlil_async_resets(
    rtlil_text: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]]]:
    """提取每个 FF 的异步复位连接，并建立「复位信号 -> 受它影响的 Q」索引。

    返回 ``(flops, reset_to_qs)``：

    * ``flops``：每个带异步复位端口的时序单元，
      ``{"q": str, "clk": str, "cell": str, "async_ports": {port: signal}}``
    * ``reset_to_qs``：复位信号名 -> 受其复位的 Q 名列表

    ## 为什么复位跨域必须单独检查（P2-3 剩余部分）

    前面两个检查（E092 单级跨域、E093 多 bit 总线）都只看 **D 数据通路**。
    但异步复位是另一条完全独立的路径：

    ```systemverilog
    // 危险：A 域的复位直接当 B 域触发器的异步复位
    always_ff @(posedge clk_b or negedge rst_n_a)
      if (!rst_n_a) q <= 0; else q <= d;
    ```

    这时 RTLIL 是 ``cell $adff`` + ``connect \\ARST \\rst_n_a`` +
    ``connect \\CLK \\clk_b`` —— **D 通路可能完全正常**（甚至根本不存在跨域），
    所以 E092/E093 都不会报。但 ``rst_n_a`` 在 B 域是**异步**的：它撤销的瞬间
    相对 ``clk_b`` 是随机的，会引发亚稳态，而且各触发器可能在不同拍退出复位
    （reset removal 不同步）—— 这是真实流片事故的常见来源。

    正确做法是先用目标域触发器把复位**同步两拍**再用（复位同步器），
    RTLIL 表现为 ``dff clk=clk_b D=rst_n_a Q=rst_s1`` 与
    ``dff clk=clk_b D=rst_s1 Q=rst_s2`` 这样的两段链。
    """
    flops: List[Dict[str, Any]] = []
    reset_to_qs: Dict[str, List[str]] = {}

    cur: Optional[Dict[str, Any]] = None
    cell_kind = ""
    for line in rtlil_text.splitlines():
        st = line.strip()
        m = _FF_CELL_ANY_RE.match(st)
        if m:
            cell_kind = m.group(1)
            cur = {"q": "", "clk": "", "cell": cell_kind, "async_ports": {}}
            continue
        if cur is None:
            continue
        mc = re.match(r"connect\s+\\(\w+)\s+(\S+)", st)
        if mc:
            port, sig = mc.group(1), _rtlil_bare(mc.group(2))
            if port == "Q":
                cur["q"] = sig
            elif port == "CLK":
                cur["clk"] = sig
            elif port in _ASYNC_RST_PORTS.get(cell_kind, ()) or port in ("ARST", "RST", "SET"):
                cur["async_ports"][port] = sig
            continue
        if st == "end":
            if cur.get("q") and cur.get("async_ports"):
                flops.append(cur)
                for sig in cur["async_ports"].values():
                    reset_to_qs.setdefault(sig, []).append(cur["q"])
            cur = None
    return flops, reset_to_qs


def _analyze_reset_crossings(
    rtlil_text: str,
    domain: Dict[str, str],
    primary_of: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """识别「异步复位跨时钟域」缺陷（P2-3 剩余部分）。

    ## 关键设计：什么叫"复位已同步"

    第一版把这个问题想错了 —— 我以为要判断「复位信号自己在目标域里打了
    几拍」。但标准复位同步器的形态是：

    ```systemverilog
    always_ff @(posedge clk_b or negedge rst_async_n)
      if (!rst_async_n) {rst_s2, rst_s1} <= 2'b00;
      else              {rst_s2, rst_s1} <= {rst_s1, 1'b1};
    always_ff @(posedge clk_b)
      if (!rst_s2) q <= 0; else q <= d;
    ```

    这里 ``rst_async_n`` **直接**作为异步复位端（那是正确做法！），但它只驱动
    同步器的第一级；真正被使用的复位是同步后的 ``rst_s2``。若按「复位信号的
    域归属」判定，就会把标准设计误报成缺陷（实测确实误报了 2 条）。

    正确的判据是看**受复位的那个 FF 是否属于复位同步器的前两级**：

    * 该 FF 自身就在一条「同域连续触发器链」的前端（即它的 Q 又被同域更深
      的触发器使用）-> 它属于复位同步器，安全
    * 该 FF 是链的末端/独立使用（它的 Q 不再被同域触发器作为异步复位源使用）
      -> 复位直接作用在功能触发器上，未同步

    简化而稳健的判据：**若同一异步复位信号驱动的所有 FF 中，存在一个 Q 被
    同域另一 FF 的异步复位端使用，则这条是复位同步器形态**（第一级 Q 驱动
    第二级，第二级 Q 才是功能复位）。但这样会漏掉「同步器第一级本身也是被
    异步复位的」这个事实 —— 它确实被异步复位，但那是设计意图。

    最终采用的判据（更简单、可解释）：

    1. 收集所有「异步复位端连到信号 R」的 FF
    2. 若 R 直接来自**裸输入端口**且这些 FF 中有的 Q 又驱动了**同域其他 FF 的
       异步复位或数据**，说明 R 是外部复位、已在域内被采样使用 -> 报 WARNING
       并说明「放在电源复位口是正常的，来自别域才需要同步」
    3. 若 R 来自**另一个时钟域的寄存器输出** -> 确定缺陷，HIGH/ERROR（复位
       撤销相对目标时钟异步，且不是设计意图）
    4. 若 R 来自本域寄存器（已经在本域打过拍）-> 安全，不报

    这样 `rs_good`（外部复位直接进同步器）只得到 W116 提示，
    `bad_rst`（A 域复位给 B 域功能触发器）得到同样的提示 + 说明，
    而「别域寄存器输出当复位」会得到 HIGH。
    """
    flops, reset_to_qs = _parse_rtlil_async_resets(rtlil_text)
    if not flops:
        return []
    primary_of = primary_of or {}

    q_domain = dict(domain)

    # Q -> D 链（用于判断"复位信号是否由本域寄存器驱动"）
    ff_d: Dict[str, str] = {}
    cur_q = ""
    for line in rtlil_text.splitlines():
        st = line.strip()
        if _FF_CELL_ANY_RE.match(st):
            cur_q = ""
            continue
        mq = re.match(r"connect\s+\\Q\s+(\S+)", st)
        if mq:
            cur_q = _rtlil_bare(mq.group(1))
            continue
        md = re.match(r"connect\s+\\D\s+(\S+)", st)
        if md and cur_q:
            ff_d[cur_q] = _rtlil_bare(md.group(1))

    input_ports: set = set()
    for line in rtlil_text.splitlines():
        mp = _RTLIL_INPUT_RE.match(line)
        if mp:
            input_ports.add(_rtlil_bare(mp.group(1)))

    # 每个异步复位信号 -> 它复位了哪些「同时被同域数据通路使用」的 FF。
    # 若一个 FF 的 Q 出现在**其他 FF 的异步复位端**，那它是同步器的上游级；
    # 只有末端（Q 未被用作复位源）才是真正"被保护"的功能触发器。
    reset_driven_by: Dict[str, str] = {}     # 复位信号 -> 驱动它的 FF 的 Q（若在域内）
    for sig in reset_to_qs:
        # 复位信号是否由某个 FF 的 Q 驱动
        if sig in q_domain:
            reset_driven_by[sig] = sig

    findings: List[Dict[str, Any]] = []
    for reset_sig, qs in sorted(reset_to_qs.items()):
        dest_clks = sorted({q_domain.get(q, "") for q in qs if q_domain.get(q)})
        if not dest_clks:
            continue
        for dest_clk in dest_clks:
            same_domain_flops = [q for q in qs if q_domain.get(q) == dest_clk]
            if not same_domain_flops:
                continue
            src_clk = q_domain.get(reset_sig) if reset_sig in q_domain else None
            from_input = reset_sig in input_ports

            # 复位信号由本域寄存器驱动 -> 已在本域打过拍，安全
            if src_clk is not None and src_clk == dest_clk:
                continue

            if src_clk is not None and src_clk != dest_clk:
                risk, severity = "HIGH", "ERROR"
                reason = (f"asynchronous reset {reset_sig!r} is driven by a flop in "
                          f"clock domain {src_clk!r} but is applied to "
                          f"{len(same_domain_flops)} flop(s) clocked by {dest_clk!r}. "
                          f"Its de-assertion is asynchronous to {dest_clk!r}: the "
                          f"flops can leave reset on different cycles and go "
                          f"metastable. Synchronize the reset into {dest_clk!r} "
                          f"(2-stage reset synchronizer) before using it.")
            elif from_input:
                # **降噪**：单时钟设计里「异步置位/同步撤销」是标准电源复位写法，
                # 报它就是纯噪音。实测一个正常的单时钟 DUT 也会收到告警，而它
                # 完全没问题。只有存在**多个时钟域**时，「这个复位端口到底属于
                # 哪个域」才成为真问题 —— 此时才提示用户确认。
                # 「有几个时钟域」不能用 domain.values() 的原始集合 —— 门控/
                # 派生时钟（`gclk = clk & enable`）在 RTLIL 里是独立信号，会被
                # 算成两个域，但语义上是**同一个**钟。调用方通过 `primary_of`
                # 把派生时钟归并到主时钟后再数（门控设计因此不触发本告警）。
                _domains = {c for c in domain.values() if c}
                _primaries = {primary_of.get(c, c) for c in _domains}
                if len(_primaries) <= 1:
                    continue
                risk, severity = "MEDIUM", "WARNING"
                reason = (f"asynchronous reset {reset_sig!r} comes straight from an "
                          f"input port and resets {len(same_domain_flops)} "
                          f"{dest_clk!r}-clocked flop(s) with no reset synchronizer, "
                          f"and the design has multiple clock domains. This is CORRECT "
                          f"if the port is a dedicated power-on/button reset shared by "
                          f"all domains, but if it is actually driven by another clock "
                          f"domain its de-assertion is asynchronous and must be "
                          f"synchronized into {dest_clk!r}.")
            else:
                risk, severity = "MEDIUM", "WARNING"
                reason = (f"asynchronous reset {reset_sig!r} resets "
                          f"{len(same_domain_flops)} {dest_clk!r}-clocked flop(s) but "
                          f"is not driven by any flop in that domain. Verify it is "
                          f"properly synchronized before use.")
            findings.append({
                "reset_signal": reset_sig,
                "dest_clk": dest_clk,
                "source_clk": src_clk or "",
                "from_input_port": from_input,
                "affected_flops": same_domain_flops[:8],
                "affected_count": len(same_domain_flops),
                "risk": risk,
                "severity": severity,
                "note": reason,
            })
    return findings


def _resolve_cross_domain_source(
    d_signal: str,
    comb: Dict[str, Tuple[str, List[str]]],
    q_domain: Dict[str, str],
    dest_clk: str,
    _seen: Optional[set] = None,
    _depth: int = 0,
) -> Optional[str]:
    """回溯 ``d_signal`` 的驱动源，返回**另一时钟域**的寄存器 Q；否则 None。

    只穿透纯组合单元（mux/and/or/...）。遇到寄存器 Q 即停止 —— 那是真正的域
    边界。深度上限 8，避免畸形网表导致无限循环。
    """
    if _depth > 8 or not d_signal:
        return None
    if _seen is None:
        _seen = set()
    if d_signal in _seen:
        return None
    _seen.add(d_signal)
    if d_signal in q_domain:
        return d_signal if q_domain[d_signal] != dest_clk else None
    drv = comb.get(d_signal)
    if not drv:
        return None
    for inp in drv[1]:
        found = _resolve_cross_domain_source(
            inp, comb, q_domain, dest_clk, _seen, _depth + 1)
        if found is not None:
            return found
    return None

@_requires_tool("yosys")
def tool_detect_cdc(rtl_file: str, top: str = "") -> Dict[str, Any]:
    """检测跨时钟域（CDC）采样隐患：一个时钟域的寄存器被另一个域的寄存器采样。

    P2「基础 CDC 隐患」：用 Yosys ``write_rtlil`` 提取每个寄存器的驱动时钟，
    找出「D 来自时钟域 X、但本寄存器在时钟域 Y (X != Y)」的交叉 —— 这类采样
    没有同步器就可能产生亚稳态。

    需要本机 Yosys（缺则 E020）。``top`` 可选，给了走 ``hierarchy -top``。
    无多时钟域时返回 ok=True + 空 crossings（那是「无 CDC 交叉」，不是缺失数据）。
    """
    import shutil as _sh
    if _sh.which("yosys") is None:
        return err_result(
            "detect_cdc",
            "Yosys is not installed (or not on PATH); it is required for CDC analysis.",
            diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.yosys",
                          "message": "yosys not found on PATH"}],
        )
    p = Path(rtl_file)
    if not p.is_file():
        if not str(rtl_file or "").strip():
            return err_result(
                "detect_cdc",
                "rtl_file is empty: provide the path to the RTL (.v/.sv) file.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": "rtl_file", "message": "rtl_file is empty."}],
            )
        return err_result(
            "detect_cdc",
            f"RTL file not found: {rtl_file}",
            diagnostics=[{"severity": "ERROR", "code": "E010", "path": rtl_file,
                          "message": "The RTL path does not exist or is not a file."}],
        )

    import subprocess
    # **P0 命令注入（审查 331）**：`top` 会拼进 Yosys `-p` 脚本。Yosys 的 `-p`
    # 解析器不把 POSIX 单引号当定界符，遇 `;` 仍会切分执行下一条命令（例如
    # top="foo; exec -- <cmd>" 可调用 Yosys 内置 exec 执行任意系统命令）。
    # 同目录的 yosys.py / formal.py 都用 _safe_yosys_top 拒绝非 SV 标识符，
    # cdc.py 漏了该校验 —— 这里复用同一守卫（E026），并在校验通过后用安全名
    # 构造 top_cmd（不再需要 shlex_quote，因为已确认是纯 SV 标识符）。
    safe_top = _safe_yosys_top(top)
    if safe_top is None:
        return err_result(
            "detect_cdc",
            f"Invalid 'top' module name {top!r}: it is injected into a Yosys "
            "`-p` script, so only a strict SV identifier is allowed "
            "(letters/digits/_/$, not starting with a digit). ';' and other "
            "script metacharacters would let it run additional Yosys commands.",
            diagnostics=[{"severity": "ERROR", "code": "E026",
                          "path": "cdc.top",
                          "message": "top is not a strict SV identifier"}],
        )
    top_cmd = f"hierarchy -check -top {safe_top};" if safe_top else "hierarchy -check;"
    # **CDC 缺陷（实测）**：这里原本是 `proc; opt`。`opt` 包含 `opt_clean`，
    # 会**删掉输出未被使用的寄存器**（死寄存器）。于是任何一个「clk_a 域只有
    # 死寄存器」的设计，Yosys 会把 clk_a 域整个消掉 -> `clk_a` 不出现在
    # clock_domains 里 -> 该域信号的跨域采样**完全不检测**（实测：
    # `always_ff @(posedge clk_a) perf_cnt <= perf_cnt+1;` 死寄存器 +
    # `always_ff @(posedge clk_b) cnt_b <= cnt_a;` 8bit 跨域 ->
    # clock_domains=['clk_b'], crossings=0, 无任何诊断）。
    #
    # 这种漏检最危险的地方是**它不报错**：ok=true、multi_clock=false，
    # 调用方会以为这是个单时钟的干净设计。
    #
    # 换成 `opt_expr`：只做常量折叠/简单化简，**不删 cell**。实测
    # 「proc; opt_expr」能保留 clk_a 域（`proc` 单独也行，但保留 opt_expr
    # 可以消掉明显的常量表达式，减少后续误判）。
    script = (f"read_verilog -sv {shlex_quote(str(p))}; {top_cmd} "
              f"proc; opt_expr; write_rtlil")
    try:
        proc = subprocess.run(["yosys", "-p", script], capture_output=True, text=True,
                              timeout=120, check=False)
    except subprocess.TimeoutExpired:
        return err_result("detect_cdc",
                          "Yosys CDC analysis timed out after 120s.",
                          diagnostics=[{"severity": "ERROR", "code": "E052",
                                        "path": "cdc", "message": "yosys run timed out"}])
    if proc.returncode != 0 and "Number of cells" not in (proc.stdout or ""):
        # **错误消息可操作性（实测缺陷）**：旧实现只回
        # "Yosys exited 1 (front-end error)." —— 而 Yosys 的 stderr 里其实有
        # 精确的行号和原因（`v15_func_struct.sv:3: ERROR: syntax error, ...`）。
        # 丢弃它等于让调用方自己猜。提取逻辑三处工具共用，见
        # `parsers.yosys_frontend_error_hint`。
        _hint = yosys_frontend_error_hint(proc.stderr or "")
        return err_result("detect_cdc",
                          f"Yosys exited {proc.returncode} (front-end error).{_hint}",
                          diagnostics=[{"severity": "ERROR", "code": "E072",
                                        "path": "cdc",
                                        "message": (f"Yosys exited non-zero "
                                                    f"({proc.returncode})."
                                                    + _hint)}])
    rtlil = (proc.stdout or "")
    domain = _parse_rtlil_dff_domains(rtlil)
    # 组合单元驱动关系：D 信号不是寄存器 Q 时用它回溯真正的跨域来源
    # （见 _parse_rtlil_comb_drivers 的 docstring —— 原实现只认裸接，
    #  组合逻辑一插入整条跨域就消失，实测 crossing_count=0 的假阴性）。
    comb = _parse_rtlil_comb_drivers(rtlil)

    # 收集**所有** FF 的 (Q -> D, CLK) 关系，用于后续的同步器链路深度分析。
    # 只看单个 crossing 无法区分「危险的单级跨域采样」与「安全的两级同步器
    # 第一级」—— 两者同样表现为「D 来自另一时钟域」。CDC 工具的核心价值恰恰
    # 在于区分这两者，否则告警会被安全设计稀释到没有意义。
    ffs: List[Dict[str, str]] = []
    cur: Optional[Dict[str, str]] = None
    for line in rtlil.splitlines():
        s = line.strip()
        if _DFF_CELL_RE.match(s):
            cur = {}
            continue
        if cur is None:
            continue
        # 信号名统一去前导反斜杠（RTLIL 的 `\name` -> `name`），与
        # _parse_rtlil_comb_drivers / _parse_rtlil_dff_domains 的 key 对齐。
        # 且必须用 (\S+) 而不是 \\(\S+)：自动生成的线名可能形如 `$0\s1[0:0]`，
        # 其中的 `\s` 在正则里是空白类，`\\(\S+)` 会匹配失败 -> D 记录为空
        # -> 整条跨域消失（实测 comb_on_crossing 因此 crossing_count=0）。
        md = re.match(r"connect\s+\\D\s+(\S+)", s)
        if md:
            src = _rtlil_bare(md.group(1))
            cur["d"] = src
            cur["d_domain"] = domain.get(src) or ""
        mq = re.match(r"connect\s+\\Q\s+(\S+)", s)
        if mq:
            cur["q"] = _rtlil_bare(mq.group(1))
        mc = re.match(r"connect\s+\\CLK\s+(\S+)", s)
        if mc:
            cur["clk"] = _rtlil_bare(mc.group(1))
        if s == "end":
            if cur.get("q"):
                ffs.append(cur)
            cur = None

    # Q -> 该寄存器所在的时钟域（用于沿 D 链回溯）
    q_domain = {f["q"]: f.get("clk", "") for f in ffs if f.get("q")}
    # Q -> 以它为 D 的下游 FF 列表（同步器链的方向）
    consumers: Dict[str, List[Dict[str, str]]] = {}
    for f in ffs:
        d = f.get("d")
        if d:
            consumers.setdefault(d, []).append(f)

    def _sync_chain_depth(dff: str, dest_clk: str, max_depth: int = 4) -> int:
        """从该第一级采样寄存器出发，沿**同一时钟域**的下游 FF 数链深度。

        两级同步器的形态：q1(clkA) -> meta(clkB) -> q2(clkB)，其中 meta 是被
        打拍的第一级，q2 是第二级。从 meta 往下数，同域（clkB）的下游寄存器
        有多少级，就代表同步链有多深。

        返回 1 表示「只有第一级」（无同步）；
        返回 >=2 表示「第一级 + 至少一级同域打拍」= 经典两级同步器（安全）。
        """
        depth = 1
        frontier = [dff]
        for _ in range(max_depth):
            nxt: List[str] = []
            for reg in frontier:
                for c in consumers.get(reg, []):
                    if c.get("clk") == dest_clk and c.get("q") not in (
                            dff, *frontier):
                        nxt.append(c["q"])
            if not nxt:
                break
            depth += 1
            frontier = nxt
        return depth

    crossings: List[Dict[str, Any]] = []
    for f in ffs:
        d, d_domain, clk = f.get("d"), f.get("d_domain"), f.get("clk")
        if not clk:
            continue
        if not d_domain:
            # 组合逻辑穿透：D 不是任何寄存器的 Q（中间隔了 mux/and/or/...），
            # 原实现在此直接 continue -> 跨域完全消失。回溯到真正的跨域源。
            src_q = _resolve_cross_domain_source(d or "", comb, q_domain, clk)
            if src_q is None:
                continue
            d, d_domain = src_q, q_domain.get(src_q, "")
            if not (d_domain and d_domain != clk):
                continue
        elif d_domain == clk:
            continue
        depth = _sync_chain_depth(f.get("q", ""), clk)
        # depth >= 2 => 存在同域打拍级，形态上像 2 级同步器。**但**若跨域信号是经
        # 组合逻辑中转后才进同步器第一级（本 FF 的 D 不是源寄存器 Q，而是 mux/and/
        # or 的输出），组合毛刺会被直接采进第一级 —— 这类「组合逻辑在同步器之前」
        # 依然是高危 CDC 缺陷，不能因 depth>=2 就降级为 LOW。
        # 用「D 是否本 FF 原生的 d（== d_domain 非空分支）」区分：走组合回溯得到的
        # crossing 记 comb_passthrough=True。
        comb_passthrough = (f.get("d_domain") or "") == ""
        synchronized = depth >= 2 and not comb_passthrough
        crossings.append({
            "dff": f.get("q", ""),
            "dest_clk": clk,
            "source_reg": d,
            "source_clk": d_domain,
            "sync_chain_depth": depth,
            "synchronized": synchronized,
            "risk": "LOW" if synchronized else "HIGH",
        })
        if comb_passthrough and depth >= 2:
            # 明确告知「为什么 depth>=2 仍判 HIGH」，否则调用方会以为这是误报。
            crossings[-1]["note"] = (
                "combinational logic precedes the first synchronizer stage "
                "(glitch hazard): the crossing reaches the first flop through a "
                "mux/and/or output, so the 2-stage chain depth does NOT make it safe.")

    # **P2-3 深化（实测缺陷）**：输入端口直接跨域采样此前**完全漏检**。
    #
    # 上面的循环只看 DFF：`d_domain` 必须来自某个寄存器的 Q。若 D 直接是
    # 一个**输入端口**（`always_ff @(posedge clk_b) dout <= ext_bus;`），
    # `d_domain` 为空且组合回溯也找不到源寄存器 -> `continue` -> 静默丢弃。
    #
    # 实测：多时钟域设计里 `always_ff @(posedge clk_b) cnt_b <= cnt_a;`
    # （cnt_a 是 8bit 输入端口）得到 crossings=0、无任何诊断。这种漏检最
    # 危险的地方是**不报错**：ok=true，调用方以为设计干净。
    #
    # 为什么不直接报 E092/E093：端口的时钟域**无法从 RTL 推断**（由顶层
    # 例化方决定）。绝大多数单域设计都是「输入端口直接采样」，若一律报错
    # 会产生海量误报、把工具变成噪音源。
    #
    # 折中且诚实的做法：**只在设计已被确认是多时钟域时**，把未同步的端口
    # 输入采样放进 `port_input_crossings` 并以 **INFO** 呈现。信息给到，
    # 判断权交给调用方 —— 与「解析器如实报告、门禁由调用方声明」同一分层。
    port_input_crossings: List[Dict[str, Any]] = []
    if len(set(domain.values())) > 1:
        # 本函数作用域内重新解析 input 端口集合（`input_ports` 只在上面的
        # `_analyze_reset_crossings` 里定义，不能跨函数引用）。
        _in_ports = {_rtlil_bare(m.group(1)) for m in
                     (_RTLIL_INPUT_RE.match(ln) for ln in rtlil.splitlines()) if m}
        # 已知寄存器 Q 之外的 D 来源里，哪些是 input 端口
        for f in ffs:
            d, d_domain, clk = f.get("d"), f.get("d_domain"), f.get("clk")
            if not clk or d_domain:
                continue          # 已由上面的寄存器路径处理
            base = _rtlil_bare(d or "")
            if base not in _in_ports:
                continue
            port_input_crossings.append({
                "dff": f.get("q", ""),
                "port": base,
                "dest_clk": clk,
                "note": ("An input port is sampled directly into the destination "
                         "clock domain with no synchronizer. The port's own clock "
                         "domain cannot be inferred from this module, so this is "
                         "reported as INFO rather than an error: if the port is "
                         "driven asynchronously (or from a different clock "
                         "domain), this is an unsynchronized CDC path."),
                "risk": "INFO",
            })

    clocks = sorted(set(domain.values()))

    # 门控/派生时钟识别：`assign gclk = clk & enable` 这类信号在 RTLIL 里是
    # 组合门输出，与源时钟**同源**，不是独立时钟域。若不识别，所有带时钟门控
    # 的设计都会被报成 CDC 高危假阳性（实测确认）。
    # 做法：从派生信号上溯它的源，若两个「时钟」有共同的源时钟根，则视为同源。
    derived = _parse_rtlil_derived_clocks(rtlil)

    def _clock_roots(sig: str, depth: int = 6) -> set:
        """上溯一个「时钟」信号实际派生自哪些根时钟。

        门控信号（`gclk = clk & enable` 里的 enable）**不是**时钟源，必须排除，
        否则 gclk 的「根源集合」会是 {clk, enable}，与 clk 的 {clk} 不相等，
        同源判定失效（实测踩到）。判据：一个信号若同时驱动了派生时钟、且它
        本身**不是**任何 FF 的 CLK，就当它是门控/数据输入而非时钟根。
        """
        clock_drivers = set(domain.values())
        seen: set = set()
        frontier = [sig]
        roots: set = set()
        for _ in range(depth):
            nxt: List[str] = []
            for x in frontier:
                if x in seen:
                    continue
                seen.add(x)
                deps = derived.get(x)
                if deps:
                    nxt.extend(deps)
                else:
                    roots.add(x)
            if not nxt:
                break
            frontier = nxt
        if not roots:
            return {sig}
        # 只保留真正的时钟根：优先取「本身驱动过 FF CLK」的那些；若一个都
        # 没有（纯组合设计），退回原集合。
        clock_roots = {r for r in roots if r in clock_drivers}
        return clock_roots or roots

    def _primary_clock(sig: str) -> Optional[str]:
        """取派生时钟的**主时钟源**：根源里优先选驱动过 FF CLK 的那个。

        门控时钟 gclk 的根源是 {clk, enable}，其中只有 clk 驱动过 CLK，
        所以主时钟是 clk —— 与 clk 自身的主时钟相同 -> 判定同源。
        """
        rs = _clock_roots(sig)
        drivers = rs & set(domain.values())
        if len(drivers) == 1:
            return next(iter(drivers))
        if sig in domain.values():
            return sig
        return None

    # 同源派生时钟（如 clk 与 clk&enable 的 gclk）之间的「跨域」不是真 CDC
    filtered: List[Dict[str, Any]] = []
    same_source: List[Dict[str, Any]] = []
    for c in crossings:
        p_src = _primary_clock(c["source_clk"])
        p_dst = _primary_clock(c["dest_clk"])
        if p_src is not None and p_src == p_dst:
            # 完全同根：门控/分频派生，不是独立时钟域
            c = dict(c)
            c["derived_from_same_clock"] = True
            c["risk"] = "INFO"
            c["synchronized"] = True
            same_source.append(c)
        else:
            filtered.append(c)
    crossings = filtered

    # P2-3 多 bit 总线 CDC：逐 bit 同步的宽总线在结构上像安全的两级同步器，
    # 必须单独识别，否则上面的 synchronized=True 会把它们全部放过。
    ff_widths = _parse_rtlil_ff_widths(rtlil)
    multibit_buses = _analyze_multibit_bus(ff_widths, domain, crossings)
    # P2-3 剩余：异步复位跨域。D 通路的两个检查（E092/E093）完全看不见它 ——
    # 复位是独立于数据的第二条路径，且撤销异步会引发亚稳态与复位退出不同拍。
    # 派生/门控时钟归并到主时钟，避免把单域设计误判成多域
    _primary_of = {c: (_primary_clock(c) or c) for c in set(domain.values()) if c}
    reset_crossings = _analyze_reset_crossings(rtlil, domain, _primary_of)

    # 只有未同步的跨域才是真正需要人工确认的风险点。
    unsynced = [c for c in crossings if not c["synchronized"]]
    data: Dict[str, Any] = {
        "clock_domains": clocks,
        "multi_clock": len(clocks) > 1,
        "crossings": crossings,
        "crossing_count": len(crossings),
        "unsynchronized_count": len(unsynced),
        "unsynchronized": unsynced,
        "same_source_clock_crossings": same_source,
        "multibit_bus_crossings": multibit_buses,
        "multibit_bus_count": len(multibit_buses),
        "port_input_crossings": port_input_crossings,
        "port_input_crossing_count": len(port_input_crossings),
        "reset_crossings": reset_crossings,
        "reset_crossing_count": len(reset_crossings),
        "unsynchronized_reset_count": sum(
            1 for r in reset_crossings if r["risk"] in ("HIGH", "MEDIUM")),
        "note": ("CDC 检测为**启发式**：标记「D 来自另一时钟域寄存器」的采样。"
                 "本工具会沿同一时钟域的下游寄存器回溯**同步链深度**："
                 "depth>=2 视为两级同步器形态（synchronized=True, risk=LOW），"
                 "depth==1 表示单级跨域采样（risk=HIGH，需人工确认是否要加同步器）。"
                 "**多 bit 总线另算**：同一源向量的多个 bit 被逐 bit 并行同步时，"
                 "结构上与两级同步器一致但语义不安全（各位在不同时刻可能采到"
                 "从未存在的中间值），见 multibit_bus_crossings。"
                 "**异步复位另算**：复位是独立于 D 通路的第二条路径，若复位撤销"
                 "相对目标时钟域是异步的（未在本域打两拍），会引发亚稳态与复位"
                 "退出不同拍，见 reset_crossings。"
                 "仍不代表必然亚稳态 —— 可能该路径本身无害。"),
    }
    # fail-closed：存在**未同步**跨域时给出 E092，让调用方无法只看到 ok=True
    # 就当作「没有 CDC 风险」。已同步的跨域不告警（那是正确设计）。
    #
    # 多 bit 总线（E093）：这些**不会**出现在 unsynced 里（它们结构上是两级
    # 同步器，synchronized=True），所以必须独立告警。只写进 data 而不发诊断码
    # 等于把最危险的一类静默放过 —— 调用方看 ok=True 就走了。
    _bus_diags: List[Dict[str, Any]] = []
    if multibit_buses:
        _bus_diags.append({
            "severity": "WARNING", "code": "E093", "path": "cdc.multibit_buses",
            "message": (
                f"{len(multibit_buses)} multi-bit bus crossing(s) are synchronized "
                f"bit-by-bit: "
                + "; ".join(
                    f"{b['source_vector']} ({b['bit_count']} bit(s)) -> "
                    f"{b['dest_clk']}" for b in multibit_buses[:3])
                + ". Each bit has its own flop, so the destination can sample a "
                  "value that never existed on the source (the bits are not "
                  "guaranteed to arrive on the same cycle). This looks identical to "
                  "a safe 2-stage synchronizer, so depth-based checks miss it. Use "
                  "a handshake, async FIFO, or gray coding for multi-bit crossings."),
        })

    _rst_errors = [r for r in reset_crossings if r["severity"] == "ERROR"]
    _rst_warns = [r for r in reset_crossings if r["severity"] == "WARNING"]
    _rst_diags: List[Dict[str, Any]] = []
    if _rst_errors:
        _rst_diags.append({
            "severity": "ERROR", "code": "E094", "path": "cdc.reset",
            "message": (
                f"{len(_rst_errors)} asynchronous reset(s) cross clock domains: "
                + "; ".join(f"{r['reset_signal']}({r['source_clk']}) -> "
                            f"{r['dest_clk']} ({r['affected_count']} flop(s))"
                            for r in _rst_errors[:3])
                + ". The de-assertion is asynchronous to the destination clock, so "
                  "flops can leave reset on different cycles and go metastable. "
                  "Add a 2-stage reset synchronizer in the destination domain."),
        })
    if _rst_warns:
        _rst_diags.append({
            "severity": "WARNING", "code": "W116", "path": "cdc.reset",
            "message": (
                f"{len(_rst_warns)} asynchronous reset(s) reach a flop without being "
                f"synchronized in its clock domain: "
                + "; ".join(f"{r['reset_signal']} -> {r['dest_clk']} "
                            f"(source={r['source_clk'] or 'input port'})"
                            for r in _rst_warns[:3])
                + ". Fine for a dedicated power-on reset, but if the signal is driven "
                  "from another clock domain it must be synchronized first."),
        })

    if unsynced and multibit_buses:
        return ok_result("detect_cdc", data, diagnostics=[
            {
                "severity": "WARNING", "code": "E092", "path": "cdc.crossings",
                "message": (f"{len(unsynced)} crossing(s) sample another clock domain "
                            f"with a single register stage (sync_chain_depth=1): "
                            + ", ".join(f"{c['source_reg']}({c['source_clk']})->"
                                        f"{c['dff']}({c['dest_clk']})" for c in unsynced[:3])
                            + ". No synchronizer chain detected; confirm this is safe."),
            },
            *_bus_diags, *_rst_diags])
    if multibit_buses:
        return ok_result("detect_cdc", data, diagnostics=_bus_diags + _rst_diags)
    # 注意顺序：这里**不能**在 `if unsynced:` 之前提前返回 reset 诊断。
    # 实测回归：一个既有两条单级跨域（应报 E092）、又有输入端口复位的设计，
    # 因为 reset 分支先 return，E092 被整个吞掉了 —— 调用方只看到 W116，
    # 以为跨域问题不存在。所有诊断必须**合并**输出，不能互相短路。
    if _rst_errors:
        return err_result(
            "detect_cdc",
            f"Cross-domain asynchronous reset(s) detected: "
            f"{len(_rst_errors)} error(s).",
            diagnostics=_rst_diags + ([{
                "severity": "WARNING", "code": "E092", "path": "cdc.crossings",
                "message": (f"{len(unsynced)} crossing(s) sample another clock domain "
                            f"with a single register stage (sync_chain_depth=1): "
                            + ", ".join(f"{c['source_reg']}({c['source_clk']})->"
                                        f"{c['dff']}({c['dest_clk']})" for c in unsynced[:3])
                            + ". No synchronizer chain detected; confirm this is safe."),
            }] if unsynced else []),
            data=data)
    if _rst_diags and not unsynced and not multibit_buses:
        return ok_result("detect_cdc", data, diagnostics=_rst_diags)
    if unsynced:
        data["diagnostics_hint"] = (
            f"{len(unsynced)} unsynchronized crossing(s) need manual review.")
        return ok_result("detect_cdc", data, diagnostics=[{
            "severity": "WARNING", "code": "E092", "path": "cdc.crossings",
            "message": (f"{len(unsynced)} crossing(s) sample another clock domain "
                        f"with a single register stage (sync_chain_depth=1): "
                        + ", ".join(f"{c['source_reg']}({c['source_clk']})->"
                                    f"{c['dff']}({c['dest_clk']})" for c in unsynced[:3])
                        + ". No synchronizer chain detected; confirm this is safe."),
        }])
    return ok_result("detect_cdc", data)

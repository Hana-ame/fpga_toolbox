"""多协议 TB 编排：生成前校验 → 选模板 → 后处理 → 落盘 + 运行脚本。

原 ``protocol_tb_emitter.py`` 的编排层（``emit_protocol_testbench``）与脚本生成器。
协议模板本体已拆到同包的 ``apb.py`` / ``axi4.py`` / ... —— 本模块只负责：

  1. 模块与接口选择（多模块文件、多接口 DUT）
  2. 生成前三道闸门（端口存在性、方向、可选信号）
  3. 派发到对应协议模板
  4. 后处理（复位极性、波形注入、`.*` 展开）
  5. 落盘 SV TB + Verilator 运行脚本

波形注入 / lint_off / 运行脚本生成都在这里，因为它们对所有协议一致。
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..core.types import err_result, ok_result
from ..iface_extractor import tool_extract_interfaces
from ..vhdl_parser import VHDL_EXTS
from .ahb_lite import _emit_ahb_tb
from .apb import _emit_apb_tb
from .axi4 import _emit_axi4_tb
from .axi4_stream import _emit_axi4_stream_tb
from .common import (
    SUPPORTED_MULTI_PROTOCOLS,
    _missing_tb_ports,
    _wrong_dir_ports,
)
from .ddr import _emit_ddr3_tb, _emit_ddr4_tb, _emit_ddr5_tb
from .ethernet import _emit_ethernet_tb
from .hbm import _emit_hbm_tb
from .i2c import _emit_i2c_tb
from .pcie import _emit_pcie_tb
from .postprocess import (
    _emit_icarus_script,
    _emit_run_script,
    add_extra_clocks,
    add_lint_off,
    add_waveform_dump,
)
from .spi import _emit_spi_tb
from .uart import _emit_uart_tb
from .wishbone import _emit_wishbone_tb


def _guess_project_root(rtl_path: Path) -> Path:
    """从某个 RTL 文件反推**工程根**，而不是直接用它所在目录。

    真实工程的目录布局几乎总是"源码分门别类放"，而不是所有文件同目录：

        proj/                  <- 真正的 project_root
          rtl/apb_wrap.sv      <- 用户传进来的 rtl_file
          inc/defs.svh
          pkg/cfg_pkg.sv

    把 `rtl/apb_wrap.sv` 的 parent（`rtl/`）当 project_root，索引就看不到
    `inc/` 和 `pkg/`：头文件全报 `W101 not found`，`closure_is_complete`
    变 False（**误报**），生成的脚本也拿不到 `+incdir+`。实测同一仓库，
    project_root 给 `proj/` 是 `complete=True`，给 `rtl/` 就 `False`。

    探测策略（保守，按证据强度递减）：
      1. 从 rtl 文件所在目录**逐级向上**找包含已知工程标志的目录：
         `.git` / `rtl` 与 `inc` 并存 / `*.f` filelist / `Makefile` /
         `*.qsf` / `*.xpr` / `CMakeLists.txt`；
      2. 找到一个就停（**最近的**那个，避免一路爬到 `/`）；
      3. 什么都没找到就用 `rtl_path.parent`（与旧行为一致，不会更糟）。

    为什么不能简单"爬到最顶"：用户可能把 DUT 放在一个深层子目录里，而
    上层有好几级无关目录。取最近的标志目录是更可靠的判断。
    """
    start = rtl_path.parent.resolve()
    markers = (".git", "Makefile", "makefile", "CMakeLists.txt")

    def _has_marker(d: Path) -> bool:
        for _m in markers:
            if (d / _m).exists():
                return True
        # rtl/ 与 inc/（或 include/）并存 = 典型工程根
        _subs = {c.name.lower() for c in d.iterdir() if c.is_dir()} \
            if d.is_dir() else set()
        if any(k in _subs for k in ("rtl", "src", "hdl")) and \
                any(k in _subs for k in ("inc", "include")):
            return True
        # Vivado/Quartus 工程文件、filelist
        try:
            for _c in d.iterdir():
                _sfx = _c.suffix.lower()
                if _sfx in (".f", ".qsf", ".xpr", ".gise", ".tcl") or \
                        _c.name.lower().endswith((".qpf", ".qsf", ".xpr")):
                    return True
        except OSError:
            return False
        return False

    d = start
    # 最多向上 6 级：足够覆盖 `proj/rtl/sub/dut/`，又不会爬到文件系统根
    for _ in range(6):
        if _has_marker(d):
            return d
        if d.parent == d:
            break
        d = d.parent
    return start


def _clock_half_period_ns(port_name: str) -> float:
    """给多时钟域的**附加**时钟挑一个半周期（ns），让各域频率不同。

    单协议模板的主时钟固定在 10ns 周期（`always #5`，100MHz）。多时钟域
    设计的意义就在于频率各异，所以附加时钟绝不能也写 #5——那样两个域在
    仿真里完全同步，跨域握手变成同拍完成，等于把真实风险掩盖掉。真实的
    CDC/异步 FIFO 缺陷恰恰只在**频率不同、相位漂移**时才暴露。

    策略（确定性、可复现，不引入随机）：
      1. 名字里带明确频率线索的按线索走：`*_200m` / `*_100mhz` → 对应半周期
         （支持小数：200MHz 的半周期是 2.5ns，`timescale 1ns/1ps` 下合法）；
      2. 常见的慢速域命名按语义给：`jtag`/`cfg`/`slow` 用慢时钟（半周期大）；
         高频前缀 `gt`/`serdes`/`pcie`/`ddr` 用快时钟；
      3. 兜底：按端口名稳定散列到一组互质档位（3/4/6/7/8/11/13），
         保证同一份 RTL 每次生成结果一致（可复现性），而不同端口大概率
         拿到不同档位。
    """
    import zlib

    _n = port_name.lower()
    # 1) 显式频率：`..._200m`、`...200mhz`、`..._50_mhz`
    #
    # 半周期必须是**浮点**：200MHz 的真实半周期是 2.5ns，取整成 2ns 实际
    # 生成的是 250MHz —— 名不副实，用户按 200MHz 算的时序预算全部错位。
    # `timescale 1ns/1ps` 允许 `#2.5`，所以直接保留小数即可（实测
    # iverilog/verilator 都接受）。
    m = re.search(r"(\d{2,4})\s*m(?:hz)?\b", _n)
    if m:
        try:
            _mhz = int(m.group(1))
            if 1 <= _mhz <= 4000:
                return max(0.5, 1000.0 / (2.0 * _mhz))
        except ValueError:
            pass
    # 2) 语义线索。**顺序很重要**：`gt_refclk` 里的 "ref" 不是"慢速参考时钟"，
    # 而是高速收发器的参考时钟（100~300MHz）。旧顺序先匹配 "ref" 慢速组，
    # 把 gt_refclk 判成 15.6MHz —— 比主时钟还慢 6 倍，与真实设计完全相反。
    # 所以**高速线索优先**于慢速线索。
    if any(k in _n for k in ("gt", "serdes", "pcie", "ddr", "hbm", "fast", "hs")):
        return 2.0
    if any(k in _n for k in ("jtag", "cfg", "conf", "slow", "32k", "xtal")):
        return 32.0
    # 3) 稳定散列到互质档位
    _levels = (3.0, 4.0, 6.0, 7.0, 8.0, 11.0, 13.0)
    return _levels[zlib.crc32(_n.encode("utf-8")) % len(_levels)]


def emit_protocol_testbench(
    rtl_file: str,
    out_dir: str,
    protocol: Optional[str] = None,
    backend: str = "verilator",
    filelist: Optional[str] = None,
    staged_rtl_files: Optional[List[str]] = None,
    include_deps: bool = True,
) -> Dict[str, Any]:
    """Emit a self-checking SV testbench + Verilator runner from RTL AST for any supported bus protocol.

    **多文件依赖（真实工程）**：生成的 ``run.sh`` 曾只把**单个** DUT 文件传给
    仿真器。真实项目里几乎没有单文件子模块 —— DUT 只要例化了子模块或
    ``import`` package，脚本就必然编译失败（``%Error: Cannot find file
    containing module ...``），而 emit 仍报 ``ok=True``。

    现在按以下优先级组装编译文件集：

    1. ``filelist``（`.f`）：给宏、include 顺序与**权威**文件列表
       （见 `ProjectContext`）；
    2. ``staged_rtl_files``：调用方显式给的额外文件；
    3. ``include_deps=True``（默认）：用 `resolve_deps` 自动求依赖闭包 ——
       这是"单文件入参也能生成可编译脚本"的关键，否则每个调用方都得自己
       先算闭包。

    所有宏/include 也一并写进脚本（缺宏会让 ``ifdef`` 分支与真实形态不符）。
    """
    rp = Path(rtl_file).resolve()
    if not rp.is_file():
        return err_result("emit_testbench", f"RTL file not found: {rtl_file}")

    # backend 只支持 verilator / iverilog（cocotb 由 run_sim 检测 Makefile，emit 不产它）。
    if backend not in ("verilator", "iverilog"):
        return err_result(
            "emit_testbench",
            f"backend must be 'verilator' or 'iverilog', got {backend!r}.",
            diagnostics=[{"severity": "ERROR", "code": "E024", "path": "backend",
                          "message": f"Unsupported emit backend {backend!r}."}],
        )

    ex = tool_extract_interfaces(str(rp))
    if not ex.get("ok"):
        return err_result("emit_testbench", f"Interface extraction failed for {rtl_file}: {ex.get('error')}")
    mods = (ex.get("data") or {}).get("modules") or []
    if not mods:
        return err_result("emit_testbench", f"No modules found in {rtl_file}.")

    # 模块选择：一个文件里可以有多个 module（helper/package wrapper/顶层），
    # 旧实现固定取 mods[0]——若第一个是 helper，就会报 "Protocol 'apb' not found
    # in helper" 而拒绝一个完全合法的文件。正确做法是在所有模块里挑**含目标
    # 协议接口**的那个（auto 时挑第一个含任一支持协议的）。
    want = None if (not protocol or protocol == "auto") else protocol
    m = None
    chosen = None
    if want is not None:
        # 显式指定协议：直接找含该协议接口的模块（原逻辑）。
        for cand in mods:
            for i in (cand.get("interfaces") or []):
                if i.get("protocol") == want:
                    m, chosen = cand, i
                    break
            if m is not None:
                break
    else:
        # auto 模式：**优先选 role=slave 的接口**。
        #
        # 所有 TB 模板都是 slave 视角（TB 驱动请求侧、等 DUT 响应）。桥接 DUT
        # 同时暴露一个 slave 侧和一个 master 侧；旧实现按文件里接口的出现顺序
        # 取第一个命中的，可能选中 master 侧 —— 而模板期望的是 slave 方向，
        # 于是报「DUT port direction(s) disagree」把一个完全合法的桥接 DUT 拒掉
        # （实测 SPI→APB 桥：auto 选中 apb master 侧 → 方向不符被拒；而同一
        # DUT 传 protocol='spi' 反而能识别出 slave 侧）。
        #
        # 正确做法：auto 时先在所有模块里找 role=slave 的接口，找不到才退回
        # 「任意命中」。这样桥接 DUT 的 slave 侧稳定入选，进而走桥接分支生成
        # 联合 TB。
        for role_pref in ("slave", None):
            for cand in mods:
                for i in (cand.get("interfaces") or []):
                    if i.get("protocol") not in SUPPORTED_MULTI_PROTOCOLS:
                        continue
                    if role_pref is not None and i.get("role") != role_pref:
                        continue
                    m, chosen = cand, i
                    break
                if m is not None:
                    break
            if m is not None:
                break
    if m is None or chosen is None:
        found = {cand.get("module_name"): [i.get("protocol") for i in (cand.get("interfaces") or [])] for cand in mods}
        # 「识别到了协议」与「有对应 TB 模板」是两件事。分类器能认出 11 种协议，
        # emitter 只有 SUPPORTED_MULTI_PROTOCOLS 这 8 种模板。旧错误信息对两者
        # 一律说「not found」，于是 `axi4_lite` 的 DUT 会得到
        # 「No supported multi-bus interface found ... modules: {m: ['axi4_lite']}」
        # —— 用户会以为分类器没认出来，而实际是 分类器认出了、模板不支持。
        detected = sorted({p for protos in found.values() for p in protos if p})
        no_template = [p for p in detected if p not in SUPPORTED_MULTI_PROTOCOLS]
        if want is None and detected and no_template:
            # AXI4-Lite 是个特例：它**有**完整的生成模板，但走的是另一条路径
            # （contract-driven：需要 spec_path，且不能同时传 protocol）。
            # 只说「no template for axi4_lite」会把用户引到错误方向 —— 他会以为
            # 工具不支持 AXI4-Lite，而实际只需换个调用方式。实测：一个完整
            # AXI4-Lite DUT 用 auto / protocol="axi4" / protocol="axi4_lite"
            # 三种写法全被拒，而只传 spec_path（契约路径）能正常生成 6 个产物。
            _axil_hint = ""
            if any(p in ("axi4_lite", "axi4") for p in no_template):
                _axil_hint = (
                    " NOTE: AXI4-Lite IS supported, but through the CONTRACT-driven path, "
                    "not this protocol-driven one: call emit_testbench with spec_path=<a "
                    "contract YAML containing boundary.axi4_lite> and do NOT pass "
                    "`protocol` (generate that contract with "
                    "`extract_interfaces(emit_draft_yaml=...)`). Also note the spelling: "
                    "the classifier reports 'axi4_lite' while this protocol-driven path "
                    "spells it 'axi4' -- they are different parameters, not aliases.")
            return err_result(
                "emit_testbench",
                f"Cannot emit a testbench for {rp.name}: the RTL's bus protocol(s) "
                f"{no_template} were detected but this emitter has no testbench template "
                f"for them. Supported protocols: {list(SUPPORTED_MULTI_PROTOCOLS)}. "
                f"Detected per module: {found}.{_axil_hint}",
                data={"detected_protocols": detected,
                      "unsupported_protocols": no_template,
                      "supported_protocols": list(SUPPORTED_MULTI_PROTOCOLS)},
            )
        if want is not None and want in detected:
            return err_result(
                "emit_testbench",
                f"Protocol {want!r} was detected in {rp.name} but this emitter has no "
                f"testbench template for it. Supported protocols: "
                f"{list(SUPPORTED_MULTI_PROTOCOLS)}. Detected per module: {found}.",
                data={"detected_protocols": detected,
                      "unsupported_protocols": [want],
                      "supported_protocols": list(SUPPORTED_MULTI_PROTOCOLS)},
            )
        # 走到这里说明「既没有匹配 want 的模块，也没有 want 在检测集里」。
        # 旧文案 `Protocol 'axi4' not found in any module (modules: {...})`
        # 只说了没找到，不直接指出「这个 DUT 其实是 axi4_lite」——用户的第一
        # 反应会是「分类器没认出我的总线」，而实际是自己传错了协议名 / DUT
        # 版本与预期不同。把检测到的协议集合写进错误信息。
        if want is not None and detected:
            # 典型触发：AXI4-Lite DUT 上写 protocol="axi4"。分类器报的是
            # 'axi4_lite'，而 protocol 路径的拼写是 'axi4'，两者不是别名 ——
            # 而且 AXI4-Lite 本体只能走契约路径。不点明的话用户只会反复试拼写。
            _hint = ""
            if "axi4_lite" in detected and want in ("axi4", "axi4_lite"):
                _hint = (
                    " NOTE: the classifier names this bus 'axi4_lite' while this "
                    "protocol-driven parameter spells AXI4-Lite as 'axi4'; they are "
                    "NOT interchangeable, and AXI4-Lite emission goes through the "
                    "CONTRACT path -- pass spec_path (from "
                    "extract_interfaces(emit_draft_yaml=...)) and omit `protocol`.")
            return err_result(
                "emit_testbench",
                f"Protocol {want!r} was requested but {rp.name} does not contain it. "
                f"Detected bus protocol(s): {detected}. "
                f"(Supported protocols: {list(SUPPORTED_MULTI_PROTOCOLS)}.) "
                f"Detected per module: {found}.{_hint}",
                data={"requested_protocol": want,
                      "detected_protocols": detected,
                      "supported_protocols": list(SUPPORTED_MULTI_PROTOCOLS)},
            )
        return err_result(
            "emit_testbench",
            f"{'Protocol ' + repr(want) + ' not found' if want else 'No supported multi-bus interface found'} "
            f"in any module of {rp.name} (modules: {found}).",
        )
    mod_name = str(m.get("module_name") or rp.stem)

    # **多接口 DUT**：一个模块可能同时暴露多个同/异协议总线端口（如两个 APB
    # 从机 s0_*/s1_*）。模板只能驱动其中一个 —— 但旧实现静默只取第一个，
    # 其余接口的端口既不连接也不 tie-off：实测双 APB DUT 生成的 TB 里
    # `s1_*` 一个都不出现，s1 侧的输入悬空、行为未定义，而工具报 ok=True。
    # 这里把「未被覆盖的接口」显式报出来（W056），让调用方知道这份 TB
    # 只验证了 DUT 的一部分。
    # 多模块文件里可能有**多个**都匹配目标协议的模块（如两个不同地址宽度的
    # APB 从机）。旧实现静默取文件顺序里的第一个，用户在返回体里只能看到
    # module_name，如果没细看就无法察觉「测的不是我以为的那个模块」。
    # 这里把其它候选列出来（W057），让选择是显式的。
    _other_modules = []
    for _cand in mods:
        if _cand is m:
            continue
        for x in (_cand.get("interfaces") or []):
            if want is None:
                _ok_proto = x.get("protocol") in SUPPORTED_MULTI_PROTOCOLS
            else:
                _ok_proto = x.get("protocol") == want
            if _ok_proto:
                _other_modules.append({
                    "module_name": _cand.get("module_name"),
                    "protocol": x.get("protocol"),
                    "group_prefix": x.get("group_prefix"),
                })
                break
    _all_ifaces = [x for x in (m.get("interfaces") or []) if x is not chosen]
    _uncovered = [
        {"protocol": x.get("protocol"), "group_prefix": x.get("group_prefix"),
         "signal_count": len(x.get("port_map") or {})}
        for x in _all_ifaces
        if x.get("protocol") in SUPPORTED_MULTI_PROTOCOLS
        or (x.get("port_map") or {})
    ]
    # 时钟/复位必须从 RTL 真实推断出来，不能回退到 "clk"/"rst_n" 这类猜的名字：
    # DUT 没有 reset 端口时（extract_interfaces 会报 W011 并给 reset=None），
    # 旧实现仍硬连 `.rst_n(rst_n)`，得到 `%Error-PINNOTFOUND: Pin not found:
    # 'rst_n'` —— 编译失败但工具报 ok=True。
    # **多时钟域必须显式拒绝，不能只驱动第一个时钟。**
    #
    # 旧行为：`clock` 只给第一个检测到的时钟，其余时钟在 extract_interfaces
    # 里被 tie 到 1'b0。多域模块生成的 TB 会**死锁**（被 tie 的时钟永不翻转），
    # 而工具报 ok=True —— 用户拿到一个"能生成但永远跑不通"的 TB，且没有任何
    # 提示（实测三时钟模块）。
    #
    # 现在收集了全部时钟（`clocks`）。**单协议模板只驱动一个时钟**，所以多域
    # DUT 必须额外接线；否则其余时钟域被 tie 死、DUT 永不离开复位——一份
    # "能生成但永远跑不通"的 TB（实测三时钟模块，旧实现还报 ok=True）。
    #
    # 演进过程（用户审计第 4 条：单时钟/单复位假设锁死多域模块）：
    #   1) 最初：静默只驱动第一个时钟，其余 tie 0 —— 死锁且无提示（最坏）；
    #   2) 后来：直接拒绝生成，给出 3 条建议 —— 不再骗人，但用户拿不到 TB；
    #   3) 现在：**真的生成**。模板仍在主时钟域跑完整激励（测试语义零回归），
    #      其余时钟域由 add_extra_clocks 真实驱动：时钟按各自周期翻转、复位
    #      与主复位同步释放。用户拿到的是能编译、能跑完、其余域不悬空的 TB。
    #
    # 各域频率不同才是多时钟域的意义所在，所以额外时钟的半周期**按名字
    # 启发式分配**（有明确后缀的用后缀，否则用互质的几档），绝不三份都用 #5
    # —— 同频多时钟在仿真里等于同步域，掩盖真实的跨域时序问题。
    _clocks = [c.get("port") for c in (m.get("clocks") or []) if c.get("port")]
    _resets = [r.get("port") for r in (m.get("resets") or []) if r.get("port")]
    _extra_clocks: List[Tuple[str, float]] = []
    _extra_resets: List[Tuple[str, bool]] = []
    _multi_clock_notes: List[str] = []
    # 主复位 = 模板将要驱动的那个（下面 rst_port 选的也是它）。
    # 这里提前取出来，用于从"额外复位"里剔除它自己。
    _primary_reset = (m.get("reset") or {}).get("port")
    if len(_clocks) > 1:
        _extra_clocks = [(c, _clock_half_period_ns(c))
                         for c in _clocks[1:]]
        # **必须排除主复位**：`_resets` 是全部复位，而主复位已由模板驱动，
        # 若不剔除会得到两行 `presetn = 1;`（实测生成 TB 里重复释放）。
        # 额外复位要携带**各自极性**：混合极性 DUT（`presetn` active-low +
        # `user_rst` active-high）里，统一按 active-low 处理会把后者钉在复位。
        _resets_meta = m.get("resets") or []
        _extra_resets = [
            (r.get("port"), bool(r.get("active_low", True)))
            for r in _resets_meta
            if r.get("port") and r.get("port") != _primary_reset
        ]
    clk_port = (m.get("clock") or {}).get("port")
    rst_port = (m.get("reset") or {}).get("port")
    if not clk_port:
        return err_result(
            "emit_testbench",
            f"Cannot emit a '{protocol or 'auto'}' testbench for {mod_name}: no clock "
            "port detected in the RTL (the template must drive a clock). "
            "Add a clock port (clk/aclk/hclk/...) or wire it explicitly.",
        )
    if not rst_port:
        return err_result(
            "emit_testbench",
            f"Cannot emit a '{protocol or 'auto'}' testbench for {mod_name}: no reset "
            "port detected in the RTL. The generated template hard-wires a reset pin, "
            "so a fabricated name would not compile (PINNOTFOUND). "
            "Add a reset port (rst/rst_n/aresetn/hresetn/...) or drive the DUT without one.",
        )
    clk = str(clk_port)
    rst = str(rst_port)
    proto = str(chosen["protocol"])

    # 生成前校验 TB 模板硬连的端口在 DUT 上确实存在，避免产出无法编译的 TB
    # 却仍报 ok=True（Verilator PINNOTFOUND 才是最终判据，但那已经太晚）。
    # extract_interfaces 的模块数据不含 ports 字段（只有 total_ports），所以
    # 端口名与方向都要从 RTL 直接解析一次拿到（缺端口校验与方向校验都需要）。
    from ..core.sv_parser import parse_sv_file as _psf

    rtl_ports: List[str] = []
    rtl_dir: Dict[str, str] = {}
    rtl_widths: Dict[str, int] = {}
    rtl_params: Dict[str, int] = {}
    for _m in _psf(rp):
        if _m.name == mod_name:
            rtl_ports = [p.name for p in _m.ports]
            rtl_dir = {p.name: str(p.direction) for p in _m.ports}
            rtl_widths = {p.name: int(p.width) for p in _m.ports}
            rtl_params = dict(_m.parameters or {})
            break

    # ---- 桥接识别（提前到缺端口/方向校验之前）----
    # 桥接 DUT 同时暴露 slave 侧和 master 侧。单协议模板的方向表是 **slave
    # 视角**（TB 驱动请求侧），而桥接的 slave 侧方向恰好相反（如 SPI 从机的
    # sclk 是 input 而非 output）—— 若先跑单协议方向校验，桥接 DUT 会被误判
    # 「DUT port direction disagree」而拒掉，根本到不了桥接分支（实测 SPI→APB
    # 桥复现）。所以这里先识别桥接结构；桥接路径会跳过下面的单协议校验。
    _is_bridge = False
    _bridge_info = None
    _explicit = protocol and str(protocol) not in ("auto", "")
    if not _explicit:
        from .bridge import classify_bridge
        _bridge_info = classify_bridge(m.get("interfaces") or [])
        _is_bridge = _bridge_info is not None

    _skip_single_proto_gates = _is_bridge

    missing_ports = [] if _skip_single_proto_gates else _missing_tb_ports(proto, chosen, rtl_ports)
    if missing_ports:
        # 若总线端口是用 SV `interface` 打包的，各个平铺信号本来就不在 DUT
        # 顶层 —— 报「DUT 缺少 psel->psel, ...」会把排查方向完全带偏。
        # 这种情况如实说明成因。
        _sv_if = chosen.get("sv_interface") if isinstance(chosen, dict) else None
        _if_type = (_sv_if or {}).get("interface_type") or ""
        # **判据是「端口是 SV interface 类型」，与是否展开无关**。
        #
        # 旧条件还要求 `not port_map`（未展开）。changelog/171 让 interface
        # 成员可以**展开**后，port_map 非空 -> 跳过这条专门报错 -> 落到下面的
        # 「DUT is missing port(s) psel->apb.psel ...」—— 这正是缺陷 140 要消灭
        # 的误导：把「端口是 interface 类型」误述成「DUT 漏了端口」。
        # 展开只是让**调用方**看到字段，不代表扁平模板能驱动 interface 端口。
        if _sv_if:
            return err_result(
                "emit_testbench",
                f"Cannot emit a '{proto}' testbench for {mod_name}: the '{proto}' bus is "
                f"declared as an SV interface port '{_sv_if.get('port')}' of type "
                f"'{_if_type}'"
                + (f" (modport {_sv_if['modport']})" if _sv_if.get("modport") else "")
                + ". The interface's signals live inside the interface, so they cannot "
                f"be driven as flat DUT ports; the template would need the individual "
                f"signals ({', '.join(missing_ports)}). "
                # **必须给出可行的替代路径**。旧文案只说"要么改 RTL、要么自己写
                # TB" —— 而本仓库的 `emit_harness` **已经完整支持** SV interface
                # 端口（实例化 interface、按 modport 方向驱动成员、必要时自动
                # 切 verilator 后端）。实测同一个 DUT：`emit_testbench` 拒绝，
                # `emit_harness` 生成并跑通（3 条 HARNESS_TXN，errs=0）。
                # 不指明这条路，用户会以为只能去改 RTL —— 那是把已有能力藏起来。
                "USE `emit_harness` INSTEAD: it instantiates the interface, drives "
                "the members according to the modport direction, and switches to "
                "the verilator backend automatically (Icarus cannot parse modport "
                "port declarations). Verified end-to-end on this exact shape. "
                "Alternatively flatten the bus into plain ports in the RTL, or "
                "instantiate the interface in your own testbench and bind it to "
                "the DUT."
                + (f" NOTE: the interface members ARE expanded in extract_interfaces "
                   f"({len(chosen.get('port_map') or {})} member signals under "
                   f"'{_sv_if.get('port')}.<name>'), so you can generate the flat "
                   f"signal list from there."
                   if chosen.get("port_map") else ""),
                data={"protocol": proto, "sv_interface": _sv_if,
                      "unexpanded_signal_count": len(missing_ports),
                      "expanded_member_count": len(chosen.get("port_map") or {}),
                      "port_map": chosen.get("port_map") or {}},
            )
        return err_result(
            "emit_testbench",
            f"Cannot emit a '{proto}' testbench for {mod_name}: DUT is missing port(s) "
            f"{', '.join(missing_ports)} that the generated template drives. "
            f"Detected RTL ports: {sorted(rtl_ports)}",
        )

    # 方向校验：方向不匹配不会编译失败，但会在运行期永久挂起（TB 等不到响应），
    # 比编译失败更隐蔽——所以必须在生成前拦住。
    # 桥接 TB 自己处理两侧的方向（联合 TB 的 TB 在上游当 master、下游当 slave），
    # 不适用单协议的方向表 —— 桥接路径已在上面跳过了缺端口校验，这里同样跳过。
    wrong_dir = [] if _skip_single_proto_gates else _wrong_dir_ports(proto, chosen, rtl_dir)
    if wrong_dir:
        # 方向不符最常见的原因是**角色反了**：所有模板都假定 DUT 是「从设备」，
        # 而分类器的 role 字段已经知道 DUT 是 master。旧错误只列端口方向，
        # 用户会以为 RTL 写错了方向，实际是「主设备不能配从设备模板」。
        _role = str(chosen.get("role") or "")
        if _role == "master":
            # 各协议里 TB 扮演的**对端角色**并不相同：总线类（APB/AXI/AHB/DDR）
            # 是 slave，SPI 是从设备，Ethernet 是链路对端（对端 MAC/PHY），
            # DDR5 是 DRAM。旧文案一律说 "acts as a bus slave"，对 SPI/Ethernet
            # 会误导用户去找一个不存在的"从设备"。按协议给准确措辞。
            _peer = {
                "spi": "SPI slave (peripheral such as flash/sensor)",
                "ethernet": "link partner (peer MAC/PHY)",
                "ddr5": "DRAM device",
                "ddr3": "DRAM device",
                "ddr4": "DRAM device",
                "hbm": "HBM stack",
            }.get(proto, "bus slave")
            return err_result(
                "emit_testbench",
                f"Cannot emit a '{proto}' testbench for {mod_name}: the DUT was "
                f"classified as a {proto} **master**, but the generated testbench "
                f"acts as the **{_peer}** (it drives the response side and waits "
                f"for the DUT's requests). Port directions therefore disagree: "
                f"{'; '.join(wrong_dir)}. Write a master-side testbench manually, or "
                f"run emit_testbench on the peer device this master talks to.",
                data={"protocol": proto, "role": _role,
                      "testbench_role": _peer,
                      "direction_mismatches": wrong_dir},
            )
        return err_result(
            "emit_testbench",
            f"Cannot emit a '{proto}' testbench for {mod_name}: DUT port direction(s) "
            f"disagree with the template: {'; '.join(wrong_dir)}. "
            "A direction mismatch does not fail to compile but hangs the simulation "
            "(the testbench waits forever for a response)."
            + (f" (Detected role: {_role}.)" if _role else ""),
            data={"protocol": proto, "role": _role,
                  "direction_mismatches": wrong_dir},
        )

    # 同 tb_emitter：空 out_dir 会写进 cwd 并报成功，必须显式拒绝。
    if not str(out_dir).strip():
        return err_result(
            "emit_testbench",
            "out_dir is required: refusing to write the generated testbench into "
            "the current working directory. Pass an explicit output directory.",
        )
    od = Path(out_dir).resolve()
    od.mkdir(parents=True, exist_ok=True)

    pcie_suites: List[str] = []
    pcie_matrix = False

    # ---- 桥接 DUT：走双边联合 TB ----
    # 桥接 DUT（AXI4→APB 等）同时暴露一个 slave 侧和一个 master 侧。单协议
    # 模板只驱动一侧、另一侧 tie-off，等于完全没验证桥接逻辑本身。这里先尝试
    # 识别桥接结构；识别到且组合已支持就改用联合 TB。
    # 注意：只有在调用方**没有显式指定** protocol，或指定的正是上游侧时才走桥接
    # —— 用户显式要 `protocol=apb` 时通常是想看下游侧，尊重其选择。
    # （桥接识别已在上面提前做过：_bridge_info / _is_bridge / _skip_single_proto_gates）
    if not _explicit and _bridge_info is not None:
        from .bridge import SUPPORTED_BRIDGES, emit_bridge

        _up_p, _dn_p, _up_i, _dn_i = _bridge_info
        try:
            tb_src = emit_bridge(mod_name, clk, rst, _up_p, _dn_p, _up_i, _dn_i)
        except ValueError as exc:
            # 识别到桥接但组合暂无联合模板：如实说明，**不**静默退化成
            # 单侧 TB（那会让用户以为桥接被验证过）。
            return err_result(
                "emit_testbench",
                f"Cannot emit a joint testbench for bridge {mod_name} "
                f"({_up_p} -> {_dn_p}): {exc}",
                data={"module_name": mod_name, "bridge": {"upstream": _up_p,
                                                          "downstream": _dn_p},
                      "supported_bridges": [
                          f"{a}->{b}" for (a, b) in sorted(SUPPORTED_BRIDGES)],
                      "hint": "pass protocol='<side>' to emit a single-sided TB"},
            )
    else:
        tb_src = None

    if tb_src is not None:
        # 桥接 TB 已生成：跳过单协议派发，但保留后处理（复位极性/落盘/脚本）
        pass
    elif proto == "apb":
        tb_src = _emit_apb_tb(mod_name, clk, rst, chosen)
    elif proto == "axi4":
        tb_src = _emit_axi4_tb(mod_name, clk, rst, chosen)
    elif proto == "axi4_stream":
        tb_src = _emit_axi4_stream_tb(mod_name, clk, rst, chosen)
    elif proto == "ahb_lite":
        tb_src = _emit_ahb_tb(mod_name, clk, rst, chosen)
    elif proto == "ddr3":
        tb_src = _emit_ddr3_tb(mod_name, clk, rst, chosen)
    elif proto == "ddr4":
        tb_src = _emit_ddr4_tb(mod_name, clk, rst, chosen)
    elif proto == "ddr5":
        tb_src = _emit_ddr5_tb(mod_name, clk, rst, chosen)
    elif proto == "spi":
        tb_src = _emit_spi_tb(mod_name, clk, rst, chosen)
    elif proto == "uart":
        tb_src = _emit_uart_tb(mod_name, clk, rst, chosen)
    elif proto == "i2c":
        tb_src = _emit_i2c_tb(mod_name, clk, rst, chosen)
    elif proto == "wishbone":
        tb_src = _emit_wishbone_tb(mod_name, clk, rst, chosen)
    elif proto == "ethernet":
        tb_src = _emit_ethernet_tb(mod_name, clk, rst, chosen)
    elif proto == "hbm":
        tb_src = _emit_hbm_tb(mod_name, clk, rst, chosen)
    elif proto == "pcie":
        tb_src, pcie_suites, pcie_matrix = _emit_pcie_tb(
            mod_name, clk, rst, chosen,
            dut_params=rtl_params, port_widths=rtl_widths,
        )
    else:
        return err_result(
            "emit_testbench",
            f"Unsupported protocol: {proto}. This emitter has no testbench template "
            f"for it. Supported protocols: {list(SUPPORTED_MULTI_PROTOCOLS)}.",
            data={"unsupported_protocols": [proto],
                  "supported_protocols": list(SUPPORTED_MULTI_PROTOCOLS)},
        )

    # 复位极性：active-low 的模板形态是「声明 `, rst = 0` + 释放时 `rst = 1;`」。
    # active-high 时必须反过来。
    #
    # 这里**不再只靠**两处字符串 replace：模板缩进/写法一变（比如声明行不再是
    # `, {rst} = 0`、initial 里不再是 4 空格缩进），replace 会静默匹配不到，
    # 生成的 TB 就带着反相的复位跑下去 —— 仿真不报错，只是 DUT 永远停在复位
    # （或永远不复位），表现为莫名其妙的 FAIL/超时。因此改成：
    #   1) 先用正则按「语义」改写（容忍任意缩进/空格）；
    #   2) 改写后断言确实改到了（否则这条证据链就是断的），改不到就返回错误，
    #      绝不静默生成一份极性不可信的 TB。
    rst_active_low = bool((m.get("reset") or {}).get("active_low", True))
    if not rst_active_low:
        _before = tb_src
        # 声明处：`, rst = 0` -> `, rst = 1`（允许任意空白）
        tb_src, _n1 = re.subn(
            rf"(,\s*{re.escape(rst)}\s*=\s*)0\b", r"\g<1>1", tb_src, count=1)
        # 释放处：行首缩进 + `rst = 1;` -> `rst = 0;`
        tb_src, _n2 = re.subn(
            rf"^([ \t]*){re.escape(rst)}\s*=\s*1\s*;",
            lambda mm: f"{mm.group(1)}{rst} = 0;", tb_src, count=1, flags=re.M)
        if _n1 == 0 or _n2 == 0:
            return err_result(
                "emit_testbench",
                f"Cannot honour active-high reset '{rst}' for module {mod_name}: the "
                f"'{proto}' template's reset declaration/release no longer matches the "
                "expected shape, so the generated testbench would drive the reset with "
                "the wrong polarity (simulation would hang or never leave reset). "
                "Refusing to emit an unverified artifact.",
                data={"protocol": proto, "reset": rst, "matched_decl": _n1,
                      "matched_release": _n2, "template_changed": tb_src != _before},
            )

    # 给生成的 TB 插入 PINMISSING lint_off：DUT 常有 TB 不关心的额外端口
    # （调试/测试/scan 模式），`.*` 通配覆盖不到，Verilator 会报 PINMISSING
    # 并以 "Exiting due to N warning(s)" 阻断构建，而工具已报 ok=True。
    # top_module 必须与模板里**实际声明的 module 名**一致，否则 Verilator
    # --top-module 直接报 "not found in design"。桥接 TB 的 module 名是
    # `tb_<mod>_bridge`（不按单协议 proto 命名），所以这里要分支。
    top_module = f"tb_{mod_name}_bridge" if _is_bridge else f"tb_{mod_name}_{proto}"
    tb_path = od / f"{top_module}.sv"
    # 脚本名与 TB 名保持同一套 tag：桥接 TB 是 `_bridge`，单协议是 `_<proto>`。
    _tag = "bridge" if _is_bridge else proto
    sim_path = od / f"run_{mod_name}_{_tag}.sh"

    # **绝不能覆盖用户的输入文件**：当 out_dir 恰好是 rtl_file 所在目录、且
    # 用户文件与某个产物同名时（例如用户把上一次生成的 tb_*.sv 改名后当 RTL
    # 传回来），旧实现直接 write_text 覆盖 —— 实测用户 RTL 内容消失、工具报
    # ok=True。这是毁数据。两个产物都要在写之前核对。
    _rtl_resolved = rp.resolve()
    for _out in (tb_path, sim_path):
        if _out.resolve() == _rtl_resolved:
            return err_result(
                "emit_testbench",
                f"Refusing to emit: generated artifact {_out.name!r} would overwrite "
                f"the input RTL file {rp.name!r} (out_dir is the RTL's own directory "
                "and the names collide). Choose a different out_dir or rename the "
                "input file.",
                data={"protocol": proto, "colliding_artifact": _out.name,
                      "rtl_file": str(_rtl_resolved)},
            )
    # ---- 多时钟域：把其余时钟/复位真实接上（不 tie-off、不拒绝）----
    # 顺序必须在 add_waveform_dump / add_lint_off **之前**：
    #   * add_extra_clocks 往 DUT 例化体里加 `.aclk(aclk)` 连接，而
    #     add_lint_off 会改 module 头部 pragma 区、dump 会往 initial 里插；
    #     先把端口连接改完，后面两步的锚点匹配更稳；
    #   * 更重要的是 add_extra_clocks 失败时要能干净地回退成"拒绝生成"，
    #     不能让已经注入的 dump/lint_off 残留在半成品上。
    if _extra_clocks or _extra_resets:
        tb_src, _mc_notes = add_extra_clocks(
            tb_src, _extra_clocks, _extra_resets, rst)
        _multi_clock_notes.extend(_mc_notes)
        # 任何一条 SKIPPED 说明都意味着多时钟接线**没做完整**。此时若照常
        # 落盘，用户拿到的 TB 会声明了时钟却没接（或没翻转）——比直接拒绝
        # 更危险：它看起来"生成了"。所以整体降级为显式失败，并说明原因。
        _skipped = [n for n in _mc_notes if "SKIPPED" in n]
        if _skipped:
            return err_result(
                "emit_testbench",
                f"Cannot emit a multi-clock '{proto}' testbench for {mod_name}: "
                f"{len(_clocks)} clock domains detected ({', '.join(_clocks)}) but the "
                f"'{{proto}}' template's shape prevented wiring the extra clocks: "
                + "; ".join(_skipped)
                + ". Refusing to emit a testbench that declares but never connects "
                  "those clocks - it would generate, compile, and then hang or "
                  "silently leave those domains unverified.",
                data={"clock_ports": _clocks, "reset_ports": _resets,
                      "multi_clock": True, "clock_notes": _mc_notes},
            )

    # 先注入波形 dump，再套 lint_off：dump 要落在 initial 块内，
    # 而 lint_off 改的是 module 头部之后的 pragma 区，两者互不干扰。
    tb_with_dump = add_waveform_dump(tb_src, top_module)
    tb_path.write_text(add_lint_off(tb_with_dump), encoding="utf-8")

    # ---- 组装编译文件集（依赖闭包 + 宏 + include）----------------------
    # 这一步是「生成的脚本能不能真的跑起来」的关键。旧实现只传 rp（单个
    # DUT 文件），DUT 例化子模块时脚本必然编译失败。
    _extra_files: List[str] = []
    _compile_args: List[str] = []
    _ctx_warnings: List[str] = []

    # 1) filelist：宏 / include 顺序 / 权威文件列表
    if filelist:
        from ..project_context import ProjectContext
        _ctx, _w = ProjectContext.try_from_filelist(filelist)
        _ctx_warnings.extend(_w)
        if _ctx is not None:
            _extra_files.extend(_ctx.rtl_file_strs())
            # verilator 用 +define+ / +incdir+ 形式（与 -D/-I 不同）
            _compile_args = _ctx.verilator_args()

    # 2) 调用方显式给的额外文件
    for _st in (staged_rtl_files or []):
        _sp = Path(_st)
        if _sp.is_file():
            _extra_files.append(str(_sp.resolve()))

    # 3) 自动求依赖闭包（默认开）：让"单文件入参"也能生成可编译脚本。
    #    用 top 模块名求闭包；失败只告警不阻断（DUT 可能真的是单文件）。
    if include_deps:
        try:
            from ..registry import call_tool as _ct
            # **project_root 不能想当然地取 `rp.parent`**。真实工程几乎都是
            # `rtl/` + `inc/` + `pkg/` 并列的布局：
            #
            #     proj/
            #       rtl/apb_wrap.sv      <- DUT
            #       inc/defs.svh         <- 被 `include
            #       pkg/cfg_pkg.sv
            #
            # DUT 在 `rtl/` 下，而头文件在兄弟目录 `inc/`。把 project_root
            # 定成 `rtl/`，索引就看不到 `inc/` -> 头文件全部 W101 not found
            # -> `closure_is_complete=False`（**误报**），生成脚本也缺
            # `+incdir+`。实测：同一个仓库，project_root 给 proj/ 是
            # complete=True，给 rtl/ 就变 False 且 all_files 只剩 3 个 .sv。
            _proj_root = _guess_project_root(rp)
            _dm = _ct("resolve_deps", {
                "target_module": mod_name,
                "project_root": str(_proj_root),
            })
            if _dm.get("ok"):
                _dd = _dm.get("data") or {}
                # **路径必须绝对化**：`resolve_deps` 返回的是**相对 project_root**
                # 的路径（`apb_sub.sv`）。生成的 run.sh 用 `HERE="$(dirname $0)"`
                # 定位自己，相对路径会相对**脚本目录**解析 —— 而脚本在
                # `out_dir/` 下，project_root 通常是它的父目录，于是
                # `apb_sub.sv` 找不到（`%Error: Cannot find file`）。
                # 实测：不加绝对化时脚本里出现裸 `apb_sub.sv`。
                # **project_root 必须与上面传给 resolve_deps 的保持一致**，
                # 否则相对路径会被拼错。实测踩过：传 project_root=proj/ 得到
                # 相对路径 `rtl/apb_wrap.sv`，若这里仍用 `rp.parent`（=rtl/）
                # 去拼，会得到 `proj/rtl/rtl/apb_wrap.sv` —— 三重路径，
                # 编译报 Cannot find file。必须以 resolve_deps 回显的
                # project_root 为准（它是相对路径的基准）。
                _proot = Path(_dd.get("project_root") or _proj_root)
                for _f in (_dd.get("all_files") or []):
                    _fp = Path(_f)
                    _extra_files.append(str(_fp if _fp.is_absolute()
                                            else (_proot / _fp).resolve()))
                if not _dd.get("closure_is_complete", True):
                    _ctx_warnings.append(
                        f"dependency closure is INCOMPLETE for {mod_name}; the "
                        f"generated script may fail to elaborate. Run "
                        f"resolve_deps for details (look for W101/W102/W118).")
        except Exception as _exc:          # noqa: BLE001 - 闭包失败不该阻断 emit
            _ctx_warnings.append(f"dependency closure resolution failed: {_exc}")

    # 去重 + 排除 DUT 自身（避免 verilator 重复模块）
    _self = str(rp)
    _seen_f: set = set()
    _extra_files = [f for f in _extra_files
                    if f and f != _self and not (f in _seen_f or _seen_f.add(f))]

    # ---- include 目录（`+incdir+` / `-I`）----
    # **头文件不能当编译单元传**（`.svh` 里没有 module，iverilog 会说
    # "No top level modules"），必须通过 include 搜索路径找。真实工程把
    # 头文件放在 `inc/` 或 `include/` 子目录，而 DUT 里写的是 `` `include
    # "defs.svh" ``（裸 basename），**编译期找不到** —— 实测：
    #   /proj/rtl/leaf_mem.sv:2: Include file defs.svh not found
    # 所以要把这些头文件所在目录加成搜索路径，并从编译文件列表里剔掉
    # （否则 iverilog 把它们当源码处理）。
    _inc_dirs: List[str] = []
    _hdrs_as_files = [f for f in _extra_files
                      if Path(f).suffix.lower() in (".vh", ".svh", ".h", ".svh")]
    for _h in _hdrs_as_files:
        _d = str(Path(_h).parent)
        if _d not in _inc_dirs:
            _inc_dirs.append(_d)
    if _hdrs_as_files:
        _extra_files = [f for f in _extra_files if f not in _hdrs_as_files]
    # 调用方显式给的 +incdir+ 也要保留（filelist 里的 -I 已进 _compile_args）
    if _inc_dirs:
        _compile_args = list(_compile_args) + [f"+incdir+{d}" for d in _inc_dirs]

    # ---- 混合语言：Verilator 不支持 VHDL（真实硬约束）----
    # 依赖闭包里出现 `.vhd` 就说明 DUT 例化了 VHDL 实体（厂商 IP 常见）。
    # **Verilator 完全不支持 VHDL**（实测 5.020：`%Error-UNSUPPORTED:
    # ... reserved word not implemented: 'library'`），而 Icarus 的 `-g2012`
    # 可以正常编译混合语言设计（实测 `iverilog -g2012 tb.sv top.sv foo.vhd`
    # 编译通过、`vvp` 跑出正确结果）。
    #
    # 旧行为：照旧生成 verilator 脚本 -> 用户执行时立刻报 `Unsupported:
    # ... 'library'`，而工具报 ok=True。**必须在生成期就换后端并说明**，
    # 不能产出一份注定编译失败、却看起来"生成成功"的脚本。
    _vhdl_extra = [f for f in _extra_files if Path(f).suffix.lower() in VHDL_EXTS]
    if _vhdl_extra and backend != "iverilog":
        _names = ", ".join(Path(f).name for f in _vhdl_extra[:4])
        _ctx_warnings.append(
            f"dependency closure contains VHDL source(s) ({_names}); switching "
            f"the generated run script from verilator to iverilog because "
            f"Verilator cannot parse VHDL (`Unsupported: ... 'library'`), "
            f"while Icarus compiles mixed Verilog+VHDL with -g2012. Install "
            f"iverilog to run the emitted script."
        )
        backend = "iverilog"

    # 按后端选运行脚本生成器：iverilog 走 -g2012（协议模板是 SystemVerilog，
    # Icarus 默认 Verilog-2005 解析会报 "Net data type requires SystemVerilog"），
    # 其余走 Verilator。
    sim_src = (
        _emit_icarus_script(proto, mod_name, rp, tb_path,
                            pcie_suites=pcie_suites, pcie_matrix=pcie_matrix,
                            extra_rtl_files=_extra_files,
                            compile_args=_compile_args)
        if backend == "iverilog" else
        _emit_run_script(proto, mod_name, rp, tb_path, pcie_suites=pcie_suites,
                         pcie_matrix=pcie_matrix,
                         extra_rtl_files=_extra_files,
                         compile_args=_compile_args)
    )
    sim_path.write_text(sim_src, encoding="utf-8")
    os.chmod(sim_path, os.stat(sim_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    suites = pcie_suites if proto == "pcie" else [proto]
    _diags: List[Dict[str, Any]] = []
    for _om in _other_modules:
        _diags.append({
            "severity": "WARNING",
            "code": "W057",
            "path": f"module[{_om.get('module_name')}]",
            "message": (
                f"{rp.name} contains another module '{_om.get('module_name')}' with a "
                f"'{_om.get('protocol')}' interface too, but this testbench targets "
                f"'{mod_name}' (the first match in file order). Generate a separate "
                "testbench per module if you meant that one."
            ),
        })
    for _u in _uncovered:
        _g = _u.get("group_prefix") or "default"
        _diags.append({
            "severity": "WARNING",
            "code": "W056",
            "path": f"interface[{_g}]",
            "message": (
                f"the DUT also exposes a '{_u.get('protocol')}' interface (group "
                f"'{_g}', {_u.get('signal_count')} signal(s)) that this testbench does "
                "not drive or check. Its ports are left unconnected, so that part of "
                "the DUT is not verified - and in some tools unconnected multi-bus DUT "
                "ports can even break elaboration (the emitted TB sets lint_off "
                "PINMISSING for the same reason). Generate a separate testbench for it "
                "(split the DUT, or wrap each interface in its own module)."
            ),
        })
    return ok_result(
        "emit_testbench",
        {
            "module_name": mod_name,
            "protocol": proto,
            "clock": clk,
            "reset": rst,
            "suites": suites,
            "artifacts": {
                "sv_testbench": str(tb_path),
                "sim_script": str(sim_path),
            },
            "uncovered_interfaces": _uncovered,
            "other_candidate_modules": _other_modules,
            # 多时钟域接线说明必须回传：调用方要能知道"这份 TB 到底驱动了
            # 哪几个时钟域、各是什么频率、额外复位按什么极性释放"。旧实现
            # 把 add_extra_clocks 的 notes 收集了却没放进返回体（实测 keys
            # 里没有 multi_clock_notes），用户无从判断多域是否真的被接上。
            # `_ctx_warnings` 里是编译上下文相关的告警（filelist 解析、
            # 闭包不完整、VHDL 后端切换、……）。**必须回传**：这些都不是
            # 致命错误（ok=True），但调用方不知道就可能在"生成成功"的
            # 假象下拿到一份跑不起来的脚本。旧实现收集了却从不放进返回体
            # （与 multi_clock_notes 完全同型的缺陷，两处一起补）。
            "warnings": list(_ctx_warnings),
            "multi_clock": len(_clocks) > 1,
            "clock_ports": _clocks,
            "reset_ports": _resets,
            "multi_clock_notes": _multi_clock_notes,
            # **验证边界必须显式声明**。这份单协议 TB 验证的是**协议合规**
            # （不死锁、握手守恒、拍数守恒、位宽/边界），**不验证数据变换的
            # 正确性** —— 实测一个 `m_axis_tdata <= s_axis_tdata + 1`（握手
            # 完全合规、数据错值）的设计，这份 TB 照样报 `PASS: 5 beats
            # accepted`。不写清这条，调用方拿到那个绿 PASS 会误以为"整个模块
            # 都对"。数据正确性要靠 golden model 比对（`trace_replay` 录制
            # 回放 + `compare_harness_transactions`），那份能力不在这里。
            "verifies": [
                "protocol compliance: no handshake deadlock (VALID held without "
                "READY)",
                "handshake & beat accounting (beats accepted / dropped)",
                "payload stability (tdata stable while VALID && !READY)",
                "boundary fields (TKEEP / TLAST where the protocol has them)",
            ],
            "does_not_verify": [
                "data transformation correctness: this TB checks the interface "
                "handshake, not whether the DUT computes the right output values. "
                "A design with a correct handshake but wrong datapath (e.g. "
                "m_axis_tdata = s_axis_tdata + 1) will still report PASS here. "
                "Use a golden model (trace_replay capture/replay + "
                "compare_harness_transactions) to check data correctness.",
            ],
        },
        diagnostics=_diags,
    )

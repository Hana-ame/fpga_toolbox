"""cocotb Python 层：让 LLM 只写高层 Python 激励与 golden model 比对。

## 为什么需要这一层（用户审计第四部分 P0 原文）

> 改自动生成一个多时钟、多接口、零悬空的顶层 Wrapper + **Cocotb Harness**……
> 让 LLM 只需写高层 Python 协同激励和 Golden Model 比对逻辑。

`emitters/multi_port.py` 的纯 SV harness（changelog 179/180）解决了"零悬空"和
"结构激励"，但它的激励是**写死在 SV 里**的。要加一个功能检查就得改 SV 源码
—— 那是错的层级：协同激励、随机约束、golden model 比对全都更适合 Python。

所以这一层的定位是**把 SV 降级成纯 DUT 容器**（本模块甚至不需要容器：
cocotb 直接把 DUT 当 toplevel，Python 按端口名读写），全部行为在 Python：

    dut.s0_axis_tvalid.value = 1
    await RisingEdge(dut.pclk)
    assert int(dut.m_data.value) == expected

## 三个生成物

| 文件 | 职责 | 依赖 |
|---|---|---|
| `harness_txn.py` | 事务日志（纯 Python，`record`/`transactions`） | **无** |
| `test_<mod>_cocotb.py` | cocotb 测试：时钟/复位/各接口 driver + 录制 | `cocotb` |
| `run_<mod>_cocotb.py` | 启动脚本（`cocotb_tools.runner`，cocotb 1.x/2.x 兼容） | `cocotb` |

**生成过程本身零依赖**：本模块只产生文本，不 import cocotb。因此没有装
cocotb 的机器（包括本仓库的 CI）也能生成并静态校验全部产物；只有真正
`python run_..._cocotb.py` 时才需要 cocotb。

## 为什么事务日志单独成一个模块

`compare_transactions()`（`multi_port.py`）按 `{"iface","data"}` 比对。若把
`record()` 写进 cocotb 测试文件，那么"事务记录格式与 Scoreboard 兼容"这件事
就只能在装了 cocotb 的机器上验证。拆成纯 Python 模块后，**零 EDA 的 CI 也能
真的 import 它、真的 record 两条、真的喂给 `compare_transactions()`** ——
接口契约成为可执行的事实，而不是注释里的承诺。

## 刻意不做的事

* **不依赖 `cocotbext-axi` 等第三方 BFM**。那些包在本仓库 CI 里没有装，
  生成物若依赖它们，"产物是否可用"就无法在 CI 里验证。所以 driver 全部是
  手写的原始引脚操作（valid/ready 逐拍握手），只用 cocotb 本体。
* **不做功能验证**。生成的测试只跑结构 liveness（与 SV harness 同口径），
  每个接口函数末尾留 `# TODO(golden)`，让"没写参考模型"在代码里显式可见。
* **不假装支持 SV interface 端口**。cocotb 能否访问 `dut.<port>.<member>`
  取决于仿真器的层次展平；生成物会**尝试**并在失败时明确告警，而不是静默
  跳过（静默跳过会让"PASS"变成假的）。
"""

from __future__ import annotations

import os
import re
import stat
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .multi_port import HarnessPlan, _dut_facing_request_members, _iface_clock

#: 标准总线上"响应侧"的角色候选，按优先级排列。
#:
#: 用于决定 driver 等哪个信号表示"这一拍完成了"。取第一个在接口里真实存在
#: 的角色，而不是写死 per-protocol 状态机 —— 真实工程里 `hready` / `hreadyout`、
#: `wb_ack` / `wb_ack_o` 这类命名差异太常见，写死会漏。
_RESPONSE_READY_CANONS = (
    "pready", "tready", "wready", "awready", "arready",
    "bvalid", "rvalid", "hready", "hreadyout", "wb_ack", "ack", "ready",
)

#: 响应侧的数据角色候选（DUT 产出、harness 采样）。
_RESPONSE_DATA_CANONS = (
    "prdata", "rdata", "tdata", "data", "rdat", "dout", "wdata", "pwdata",
)

#: 通用接口（非标准总线）的驱动语义。
#:
#: 键是 `generic_iface.classify_generic()` 给出的 kind；值是
#: `(请求侧角色, 是否等握手, 采样角色)`。标准总线走
#: `_dut_facing_request_members()` 的协议表，不在这里。
#:
#: 第二个元素**不是**"ready 信号名"而是"这个接口是否真有握手" —— 这个区分
#: 是踩出来的：`ctrl_status` 的 `done` 是**完成状态位**，不是流控信号。
#: 第一版把它当 ready 去 `_wait_high(dut, 'done')`，于是：
#:
#:   * DUT 的 `done` 依赖 `cfg_en`，而 `cfg` 接口没被驱动（`x`）；
#:   * `x` 永远等不到高电平 -> 判定"握手停滞" -> 测试 FAIL，
#:     报 "handshake never completed on: ctrl_status:default"。
#:
#: 症状指向 ctrl_status，根因在 cfg —— 一个无流控的控制口被当成流控口。
#: 真实协议里 `start` 之后确实要等 `done`，但那是**有界等待后报告**，
#: 不是"没等到就判失败"。
_GENERIC_SPEC: Dict[str, Tuple[Sequence[str], bool, Optional[str]]] = {
    "handshake": (("valid",), True, "data"),
    "mem_port": (("wr_en", "rd_en", "addr", "wdata"), False, "rdata"),
    # `done`/`busy` 是状态位，没有流控语义 —— 有界等待后如实报告即可。
    "ctrl_status": (("start",), False, None),
    # 纯配置口：完全没有请求/响应概念，只驱动它的输入并采样输出。
    "cfg": ((), False, None),
}


def _san(text: Any) -> str:
    """把接口标识洗成合法的 Python 标识符片段。"""
    return re.sub(r"\W", "_", str(text))


def _doc_safe(text: Any) -> str:
    """把任意文本变成可安全嵌入**生成文件的 docstring**的形式。

    ## 为什么必须转义反斜杠

    生成的 docstring 里会写源文件路径。Windows 上是
    `D:\\a\\fpga_toolbox\\...\\tb_combo_harness.sv`，而 `\\U` 在 Python
    字符串字面量里是 unicode 转义的起始 —— 生成物一**被解析**就报

        SyntaxError: (unicode error) 'unicodeescape' codec can't decode bytes
        in position 124-125: truncated \\UXXXXXXXX escape

    这条只会在 Windows 的 CI 上红，Linux 全绿（路径里没有反斜杠）。而且症状
    指向生成物的第 1 行 docstring，很难联想到"路径没转义"。

    修法：反斜杠翻倍，并把换行压成空格（docstring 第一行不能断）。

    文件名/目录名里可以**合法**出现连续三个双引号（实测 Linux 上
    mkdir 一个名为 a + 三个双引号 + b 的目录会成功），而本函数的结果会被
    塞进生成文件的三引号 docstring 里。于是：

        out_dir 以三个双引号结尾 -> 生成物是
            <三引号>cocotb harness ... /a<三引号>b/tb_x.sv
        ->  SyntaxError: unterminated triple-quoted string literal


    更糟的是**注入可执行语句**：路径里带 ``\"\"\"`` + 换行 + ``import os``
    就能提前闭合 docstring、写入任意代码。`rtl_file` / `out_dir` 都是调用方
    可控的外部输入，属于"生成器把用户输入当代码写出去"。

    修法：三引号/单双引号/反斜杠/换行全部转义或压平。只压平反斜杠和换行
    是不够的 —— 第一版就只做了那两件。
    """
    out = str(text)
    out = out.replace("\\", "\\\\")
    out = out.replace("\n", " ").replace("\r", " ")
    # 顺序很重要：先处理三引号，再把剩余的单双引号转义。否则 `"""` 会先被
    # 拆成 `\"\"\"` 的三个独立引号，虽然结果同样安全，但可读性更差。
    out = out.replace('"""', '\\"\\"\\"')
    out = out.replace("'''", "\\'\\'\\'")
    out = out.replace('"', '\\"')
    out = out.replace("'", "\\'")
    return out


def _width_of(plan: HarnessPlan, port: Optional[str]) -> int:
    """查端口位宽（1-bit 控制信号与多 bit 载荷要区别对待）。"""
    if not port:
        return 0
    for b in plan.bindings:
        if b.port == port:
            return int(b.width or 0)
    return 0


def _role(iface: Dict[str, Any], canon: str) -> Optional[str]:
    """取 canonical 角色对应的真实信号名（不存在则 None）。"""
    pn = (iface.get("role_map") or {}).get(canon)
    return str(pn) if pn else None


def _modelled_interfaces(plan: HarnessPlan) -> List[Dict[str, Any]]:
    """列出这一层真正能驱动的接口。

    过滤规则与 SV 侧 `render_harness()` 一致，理由是同一个：没有实现驱动的
    协议如果也生成 driver，会产出一个"看起来在驱动、实际没协议语义"的函数，
    比不生成更糟。`partial`（只有 valid 或只有 ready）也不驱动 —— 握不了手。
    """
    out: List[Dict[str, Any]] = []
    for i in plan.interfaces or []:
        kind = str(i.get("kind") or "")
        if kind == "partial":
            continue
        if kind == "standard":
            if i.get("drive") in (None, "unsupported"):
                continue
        elif kind not in ("generic", "sv_interface"):
            continue
        out.append(i)
    return out


def _is_dut_master(iface: Dict[str, Any], plan: HarnessPlan) -> bool:
    """判断该接口的 DUT 是 Master（此时 Python 必须当 Responder）。

    判据与 SV 侧 `_drive_block()` 相同：请求侧信号若在 DUT 上是 **output**，
    DUT 就是 Master。方向判反了的后果很严重 —— 驱一个 DUT output 会形成多驱动
    冲突（X 或编译期错误），而不是"驱动没生效"这种温和失败。
    """
    if str(iface.get("kind") or "") == "sv_interface":
        return "master" in str(iface.get("modport") or "").lower()
    proto = str(iface.get("protocol") or "")
    rm = iface.get("role_map") or {}
    if iface.get("kind") == "generic":
        spec = _GENERIC_SPEC.get(proto)
        first = spec[0][0] if spec and spec[0] else None
        canon = first
    else:
        req = _dut_facing_request_members(proto, rm)
        canon = next((c for c in ("psel", "awvalid", "arvalid", "wb_cyc", "hsel",
                                  "tvalid", "valid", "start", "wr_en")
                      if c in req), None)
    if not canon:
        return False
    pn = rm.get(canon)
    if not pn:
        return False
    for b in plan.bindings:
        if b.port == str(pn):
            return b.direction == "output"
    return False


def _dir_of(plan: HarnessPlan, port: Optional[str]) -> str:
    """端口在 DUT 上的方向（`input`/`output`/`inout`/空）。"""
    if not port:
        return ""
    for b in plan.bindings:
        if b.port == str(port):
            return str(b.direction or "")
    return ""


def _request_members(iface: Dict[str, Any], plan: HarnessPlan) -> List[str]:
    """该接口里 **Python 必须驱动** 的成员（真实信号名）。

    ## 关键过滤：协议角色表 ≠ 可驱动集合

    协议表（`_dut_facing_request_members`）给的是"harness 站在 DUT 对端时
    需要关心的请求侧角色"，它**故意包含**了 `tready`/`pready` 这类由对端
    回给 DUT 的信号 —— SV harness 同时当 source 和 sink，两侧都要动。

    Python 层不是这样：它只驱 DUT 的 **input**。实测过不按方向过滤的后果：

        ctrl = ('s_tvalid', 's_tready')   # s_tready 是 DUT 的 OUTPUT !

    生成物会去驱 DUT 的输出。在 cocotb 里这通常表现为值完全不生效（DUT 每拍
    重新赋值覆盖），表面看是"驱动没作用"，实际是多驱动冲突 —— 比直接报错
    更难排查。所以这里以 **DUT 方向**为唯一权威，协议表只用来定"哪些成员
    属于这个接口"。

    方向未知（空字符串）时保守归入可驱动：宁可多驱一个本来该读的信号，
    也不要漏驱一个输入 —— 漏驱的输入悬空成 `x`，会把整个 DUT 变成 x 传播器。
    """
    rm = iface.get("role_map") or {}
    proto = str(iface.get("protocol") or "")
    kind = str(iface.get("kind") or "")
    if kind == "generic" and proto == "cfg":
        # 纯配置口没有"请求侧角色"可言 —— 它的全部输入都是配置字。
        # 不驱它们的话 DUT 的 cfg_* 输入是 `x`，而 `x` 会顺着组合逻辑污染
        # 每一个依赖配置的输出（实测：`cfg_en` 为 x -> `done` 为 x ->
        # `out_valid` 为 x），症状是"其它接口莫名其妙停滞"。
        return [str(pn) for pn in rm.values()
                if pn and _dir_of(plan, str(pn)) != "output"]
    if kind == "generic":
        spec = _GENERIC_SPEC.get(proto)
        canons = spec[0] if spec else ()
    else:
        canons = tuple(_dut_facing_request_members(proto, rm))
    out: List[str] = []
    for c in canons:
        pn = _role(iface, c)
        if not pn or pn in out:
            continue
        if _dir_of(plan, pn) == "output":
            continue          # DUT 自己驱动它，Python 只能读
        out.append(pn)
    return out


def _held_members(iface: Dict[str, Any], plan: HarnessPlan,
                  request: Sequence[str]) -> List[str]:
    """该接口里属于 DUT input、但**不在**协议动作序列里的成员（需保持驱动）。

    ## 为什么必须有这一层

    一个接口的 `role_map` 不止有协议动作信号，还常有配置字。实测形态：

        ctrl_status: {start: start, done: done, cfg: cfg_mode}

    `start` 是动作、`done` 是状态，而 `cfg_mode` 是**配置字**。只驱动协议
    动作（`start`）的话 `cfg_mode` 悬空成 `x`，于是任何依赖它的输出都变成
    `x`：

        assign out_valid = cfg_en && (cfg_mode != 4'd0);   // -> x

    `x` 在 cocotb 里被 `_get` 读成 0，于是握手接口一次事务都观测不到 ——
    症状是"handshake:out 停滞"，根因在 `ctrl_status` 的一个配置字上。

    一般原则：**被建模接口的每一个 DUT input 都必须被驱动**。协议角色表
    只决定"哪些信号按哪一种节拍驱动"，不决定"要不要驱动"。
    """
    rm = iface.get("role_map") or {}
    out: List[str] = []
    for pn in rm.values():
        name = str(pn)
        if not name or name in out or name in request:
            continue
        if _dir_of(plan, name) == "input":
            out.append(name)
    return out


#: 所有可能表示"发起一次传输"的 canonical 角色（跨协议并集）。
_VALID_CANONS = (
    "psel", "awvalid", "arvalid", "tvalid", "wvalid", "hsel", "wb_cyc",
    "wb_stb", "valid", "start", "wr_en", "rd_en", "en", "req",
)

#: 所有可能表示"载荷"的 canonical 角色（跨协议并集，响应侧优先）。
_ALL_DATA_CANONS = _RESPONSE_DATA_CANONS + (
    "pwdata", "wdata", "haddr", "hwrite", "paddr", "pwrite", "addr",
    "wb_adr", "wb_we", "wb_dat_w", "awaddr", "araddr", "awlen", "arlen",
)


def _driven_members(iface: Dict[str, Any], plan: HarnessPlan) -> List[str]:
    """该接口里 **DUT 是 input、因此 Python 必须驱动** 的成员。

    这是方向权威版本的"请求侧"。与 `_request_members()` 的差别在于它**不**
    参考协议角色表 —— 用在 DUT=Master 的场景：此时协议表里的"请求侧"
    （`tvalid`/`tdata`）全是 DUT 的 output，Python 一个都不能驱。
    """
    rm = iface.get("role_map") or {}
    out: List[str] = []
    for pn in rm.values():
        name = str(pn)
        if name and name not in out and _dir_of(plan, name) == "input":
            out.append(name)
    return out


def _observed_members(iface: Dict[str, Any], plan: HarnessPlan) -> List[str]:
    """该接口里 **DUT 是 output、Python 只能读** 的成员。"""
    rm = iface.get("role_map") or {}
    out: List[str] = []
    for pn in rm.values():
        name = str(pn)
        if name and name not in out and _dir_of(plan, name) == "output":
            out.append(name)
    return out


def _pick(iface: Dict[str, Any], candidates: Sequence[str],
          pool: Sequence[str]) -> Optional[str]:
    """在 `candidates` 里按优先级挑一个**真实信号名**，且必须属于 `pool`。"""
    for canon in candidates:
        pn = _role(iface, canon)
        if pn and pn in pool:
            return pn
    return None


def _has_handshake(iface: Dict[str, Any]) -> bool:
    """该接口是否真有流控握手（`valid`/`ready` 那种），而不是状态位。

    generic 接口里只有 `handshake` 类有流控；`mem_port` 是固定时序读写、
    `ctrl_status` 的 `done`/`busy` 是状态位、`cfg` 根本没响应侧。把状态位
    当握手去等会产出"停滞"假失败（实测：`done` 依赖未驱动的 `cfg_en`）。
    标准总线一律有握手。
    """
    if str(iface.get("kind") or "") != "generic":
        return True
    spec = _GENERIC_SPEC.get(str(iface.get("protocol") or ""))
    return bool(spec and spec[1])


def _ready_signal(iface: Dict[str, Any], request: Sequence[str],
                  plan: HarnessPlan) -> Optional[str]:
    """这一层该等的"这一拍完成"信号（必须是 DUT 驱动的信号）。

    generic 接口只在 `_has_handshake()` 为真时有意义；否则返回 None，
    调用方走"固定拍数"分支。
    """
    kind = str(iface.get("kind") or "")
    if kind == "generic":
        if not _has_handshake(iface):
            return None
        rm = iface.get("role_map") or {}
        pn = str(rm.get("ready") or "") or None
        return pn if pn and pn not in request and _dir_of(plan, pn) != "input" else None
    for canon in _RESPONSE_READY_CANONS:
        pn = _role(iface, canon)
        if pn and pn not in request and _dir_of(plan, pn) != "input":
            return pn
    return None


def _sample_signal(iface: Dict[str, Any],
                   plan: HarnessPlan) -> Optional[str]:
    """这一层该采样的数据信号（优先 DUT 驱动的那个）。"""
    kind = str(iface.get("kind") or "")
    if kind == "generic":
        spec = _GENERIC_SPEC.get(str(iface.get("protocol") or ""))
        canon = spec[2] if spec else None
        return _role(iface, canon) if canon else None
    fallback: Optional[str] = None
    for canon in _RESPONSE_DATA_CANONS:
        pn = _role(iface, canon)
        if not pn:
            continue
        if _dir_of(plan, pn) == "output":
            return pn            # DUT 产出它 -> 这才是真正要采的
        fallback = fallback or pn
    return fallback


def _driver_name(iface: Dict[str, Any]) -> str:
    """driver 协程名：`drive_<proto>_<group>` / `respond_<proto>_<group>`。"""
    proto = _san(iface.get("protocol") or "bus")
    group = _san(iface.get("group") or "default")
    prefix = "respond" if iface.get("_dut_master") else "drive"
    return f"{prefix}_{proto}_{group}"


# ---------------------------------------------------------------------------
# 生成物 1：纯 Python 事务日志（零依赖，CI 可直接 import 校验）
# ---------------------------------------------------------------------------
_TXN_MODULE = '''"""Transaction log for the generated cocotb harness.

Pure Python on purpose: no cocotb import, so this file can be imported and
unit-tested anywhere - including CI machines that do not have cocotb installed.

The dict shape matches the `HARNESS_TXN` JSON lines produced by the SystemVerilog
harness, which means transactions recorded here can be compared with

    from fpga_toolbox.emitters.multi_port import compare_transactions
    compare_transactions(transactions(), expected_from_your_golden_model)

without any conversion step.
"""

from __future__ import annotations

_TXNS: list = []


def record(iface: str, **fields):
    """Append one observed transfer and return it.

    `iface` is the interface id (`apb:default`, `axi4_stream:s0_axis`, ...).
    `data` is the sampled payload; keep the key name `data` so the existing
    scoreboard comparator works on it directly.
    """
    rec = {"iface": iface, "edge": len(_TXNS)}
    rec.update(fields)
    _TXNS.append(rec)
    return rec


def transactions() -> list:
    """Return a copy of every transfer observed so far."""
    return list(_TXNS)


def reset_transactions() -> None:
    """Clear the log (call this if you re-run stimulus inside one test)."""
    _TXNS.clear()


def summary() -> dict:
    """Per-interface transfer counts - handy as a liveness assertion."""
    out: dict = {}
    for rec in _TXNS:
        key = str(rec.get("iface"))
        out[key] = out.get(key, 0) + 1
    return out
'''


def render_txn_module() -> str:
    """生成 `harness_txn.py` 源码（纯文本，不 import cocotb）。"""
    return _TXN_MODULE


# ---------------------------------------------------------------------------
# 生成物 2：cocotb 测试
# ---------------------------------------------------------------------------
_TEST_PRELUDE = '''"""cocotb harness for `{module}` - generated by fpga_toolbox emit_harness.

WHY THIS FILE EXISTS
    The SystemVerilog harness ({sv_harness}) ties every DUT port so the design
    elaborates with zero dangling nets, but its stimulus is hard-coded SV.
    Collaborative stimulus, random constraints and golden-model comparison
    belong in Python, so this file keeps the RTL untouched (cocotb drives the
    DUT module directly - no wrapper needed) and does everything from here.

HOW TO USE
    1. `python {runner}` runs the structural liveness test as-is.
    2. Replace each `# TODO(golden)` block with your reference model. Use
       `record()` for what the DUT produced and assert against your model.
    3. `compare_transactions(transactions(), expected)` diffs the log against
       your model's expectation (same helper the SV harness uses).

NOTE
    Only the `cocotb` package is required. The drivers below wiggle raw pins on
    purpose: pulling in `cocotbext-axi` would make this file unusable on any
    machine where that package is absent, and there would be no way to prove in
    CI that the generated artifact actually works.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cocotb  # noqa: E402
from cocotb.clock import Clock  # noqa: E402
from cocotb.triggers import RisingEdge, Timer  # noqa: E402

from harness_txn import record, reset_transactions, transactions  # noqa: E402

#: Interfaces this layer could NOT drive (empty is the normal case). If an entry
#: is here, the DUT port is NOT exercised by this test - do not read a green run
#: as covering it.
NOT_DRIVEN: list = []

#: Interfaces whose handshake never completed. This list exists because of a real
#: false pass measured while building this generator: a DUT with `ready` stuck at
#: 0 produced a recorded "transfer" on every attempt (the driver logged what it
#: drove, not what completed) and the test went GREEN. A stalled interface is a
#: failure - it means the DUT never accepted the stimulus.
STALLED: list = []

#: Transfers where the DUT asserted the handshake but the payload read back as
#: `x`/`z`. THIS LIST EXISTS BECAUSE OF A MEASURED FALSE PASS (changelog 219).
#:
#: `_get()` tolerates `x`/`z` by returning a default (0) so that one undriven
#: port cannot crash a whole run - that is the right call for *control* signals,
#: but it is the WRONG call for *payload*: recording `data=_get(...)` turns
#: "the DUT drove nothing" into "the DUT drove 0" and the run goes green. The
#: same scenario on the SV side reports HARNESS_STREAM_UNINIT + unverified and
#: exits non-zero, so the two layers used to disagree about what counts as a
#: passing run.
#:
#: Semantics are deliberately distinct from STALLED:
#:   * STALLED    - the handshake never completed (no transfer happened).
#:   * UNVERIFIED - the handshake DID complete but the payload is undefined, so
#:                  the transfer was real but its data proves nothing.
#: Both are failures; separating them tells the user which one happened.
UNVERIFIED: list = []


# ---------------------------------------------------------------------------
# signal helpers
#
# Every access goes through these on purpose. A DUT port can legitimately be
# absent (the interface detector may have paired a role the RTL spells
# differently) and an undriven signal reads as `x`, which `int()` rejects with
# ValueError. Letting that raise out of a driver turns a modelling mismatch into
# an unreadable traceback; returning a default keeps the run alive long enough
# to report which interface failed.
# ---------------------------------------------------------------------------
def _sig(dut, name):
    if not name:
        return None
    try:
        return getattr(dut, name)
    except AttributeError:
        return None


def _set(dut, name, value) -> bool:
    """Drive a signal; returns False when the port does not exist."""
    s = _sig(dut, name)
    if s is None:
        return False
    try:
        s.value = value
    except (TypeError, ValueError):
        return False
    return True


def _get(dut, name, default: int = 0) -> int:
    """Read a signal as int, tolerating `x`/`z` and missing ports."""
    s = _sig(dut, name)
    if s is None:
        return default
    try:
        return int(s.value)
    except (TypeError, ValueError):
        return default


def _get_opt(dut, name):
    """读信号，`x`/`z`/缺端口返回 None（而不是 0）。

    与 `_get()` 的区别是**语义**，不是容错程度：`_get()` 的默认值适合控制
    信号（不可知就当作"没有"），但**载荷不能用默认值** —— 把 `x` 记成 0
    会让"什么都没驱动"变成"驱动了 0"，那正是 changelog 219 修掉的假通过。
    """
    s = _sig(dut, name)
    if s is None:
        return None
    try:
        return int(s.value)
    except (TypeError, ValueError):
        return None


async def _settle(ns: int = 1) -> None:
    """Advance time without a clock (combinational DUTs have no edge to wait on)."""
    try:
        trigger = Timer(ns, unit="ns")      # cocotb >= 2.0
    except TypeError:
        trigger = Timer(ns, units="ns")     # cocotb 1.x
    await trigger


def _clock(sig, period_ns: int):
    """Build a `Clock` across cocotb versions.

    cocotb 2.x renamed the keyword from `units` to `unit` (the old one is
    deprecated but warned-about). Building it through one helper keeps the
    generated file usable on both, instead of pinning the user's cocotb version.
    """
    try:
        return Clock(sig, period_ns, unit="ns")          # cocotb >= 2.0
    except TypeError:
        return Clock(sig, period_ns, units="ns")         # cocotb 1.x


async def _wait_high(dut, name, clk, cycles: int = 64) -> bool:
    """Wait (bounded) until a signal is high.

    The bound is not optional: an interface this layer misunderstood would
    otherwise hang the regression instead of failing it. 64 cycles is enough for
    the structural stimulus used here and small enough that a stall is obvious.
    """
    s = _sig(dut, name)
    if s is None:
        return False
    for _ in range(cycles):
        await RisingEdge(_sig(dut, clk))
        if _get(dut, name, 0):
            return True
    return False


async def _tick(dut, clk, n: int = 1) -> None:
    for _ in range(n):
        await RisingEdge(_sig(dut, clk))


# ---------------------------------------------------------------------------
# clock / reset plumbing
# ---------------------------------------------------------------------------
'''

_TEST_MAIN = '''

# ---------------------------------------------------------------------------
# main test
# ---------------------------------------------------------------------------
@cocotb.test()
async def structural_liveness(dut):
    """Drive every modelled interface once and check the DUT stays responsive.

    Structural only: it proves the DUT receives stimulus, does not hang, and
    that its outputs are readable. It does NOT prove the data transformation is
    correct - see the `# TODO(golden)` markers.
    """
    reset_transactions()
    STALLED.clear()
    NOT_DRIVEN.clear()
    tie_off_unmodeled(dut)
@@START_CLOCKS@@
    await release_resets(dut)
@@SPAWN@@
    seen = transactions()
    for iface, count in sorted(summary_counts().items()):
        dut._log.info("interface %s: %d transfer(s)", iface, count)
    if NOT_DRIVEN:
        dut._log.warning(
            "NOT driven by this cocotb layer: %s - a green run does not cover "
            "those interfaces", ", ".join(NOT_DRIVEN))
    # A stalled interface is a FAILURE, not a note: the DUT never accepted the
    # stimulus, so anything "recorded" for it would be fabricated.
    # **载荷为 x 的 transfer 不算验证**（changelog 219）。旧实现的 `_get()`
    # 把 x 容错成 0 并照常 `record()`，于是一个 `out_data=xxxxxxxx` 的 DUT
    # 报出 "4 transfer(s)" 并 PASS —— 什么都没核对到却报绿。
    #
    # ## 判据与 SV 层必须一字不差
    #
    # SV 层的规则是 `checks == 0 && unverified > 0` 才 `$fatal` —— 也就是
    # **只有"整轮一个确定值都没核对到"才算失败**；部分接口的载荷未定义只
    # 追加告警。本层若改成"任何一个 x 都失败"，同一份 DUT 会在 SV 层通过、
    # 在 cocotb 层失败，使用者不知道信哪个。（实测：`gen_dut` 有四个接口，
    # 其中 `mem_port` 的存储体确实未初始化 → 载荷真 x，但 `cfg`/`ctrl_status`
    # 的核对是真的，SV 层判 DONE + unverified=1。）
    #
    # 所以这里用 `len(transactions())`（确定值 transfer 数）当分母：
    #   * 0 个确定值 + 有 x  → 失败（整轮什么都没验证到）；
    #   * 有确定值 + 有 x    → 告警，继续（部分覆盖，报告里写得清）。
    #
    # 这段排在 STALLED 之前：一个"握手到了但载荷是 x"的接口若先撞上
    # STALLED，错误信息会写成 "handshake never completed" —— **归因错误**，
    # 排错时会去查 ready 为什么不拉高，而实际该查的是数据通路。
    # **分母必须是"核对了确定值的记录数"，不是"记录总数"。**
    #
    # `transactions()` 里除了数据观测，还有 `configured=...`（配置口）和
    # `completed=...`（状态位）两类记录 —— 它们证明"某个动作执行了"，但
    # **不含任何被核对的数据**。用总数当分母，`UNVERIFIED` 永远被稀释成
    # "有确定值"，于是"整轮什么都没核对到"也 PASS（实测：`done=x` 的
    # DUT 只产生一条 `completed=False` 记录，随即被判通过）。
    #
    # 因此只数带 `data` 字段的记录。
    def _verified_count():
        return sum(1 for r in transactions()
                   if "data" in r and r.get("data") is not None)
    _verified_n = _verified_count()
    if UNVERIFIED and not _verified_n:
        raise AssertionError(
            "handshake asserted but the payload read back as x/z on: "
            + ", ".join(sorted(set(UNVERIFIED)))
            + ". Nothing was verified: no transfer produced a defined payload, "
              "so this run proves nothing about the datapath.")
    if UNVERIFIED:
        # 措辞覆盖两种成因：载荷未定义（stream）与状态位未定义（ctrl_status）。
        # 写死 "payload" 会把 `done=x` 的情形描述错，读者会去找数据信号。
        dut._log.warning(
            "read back as x/z on %s - those observations are NOT counted as "
            "verification (the handshake/status did respond, so this is not a "
            "stall)", ", ".join(sorted(set(UNVERIFIED))))
    assert not STALLED, (
        "handshake never completed on: " + ", ".join(sorted(set(STALLED)))
        + ". The DUT did not accept the stimulus (ready/ack stayed low), so "
          "this run verified nothing on those interfaces.")
    assert seen, (
        "no transactions observed: no interface driver matched a DUT port. "
        "Check the interface detection or use the SV harness, which does not "
        "depend on simulator hierarchy access.")


def summary_counts():
    """Per-interface transfer counts from the shared transaction log."""
    counts = {}
    for rec in transactions():
        key = str(rec.get("iface"))
        counts[key] = counts.get(key, 0) + 1
    return counts
'''


def _clock_lines(plan: HarnessPlan) -> List[str]:
    """每个时钟域一段 `start_<clk>()`，各域**不同频**（与 SV 侧同策略）。

    同频会让跨域握手退化成同拍完成，把真实 CDC 问题掩盖掉。周期基数 10ns，
    第 i 个域取 10*(i+1)ns。
    """
    out: List[str] = []
    for _idx, c in enumerate(plan.clocks or []):
        ck = str(c.get("port") or "")
        if not ck:
            continue
        out.append(f"    start_{ck}(dut)")
    return out


def _driver_lines(iface: Dict[str, Any], plan: HarnessPlan) -> List[str]:
    """为一个接口生成 driver/responder 协程。

    两种形态（方向决定，不能混）：

    * `drive_*`   —— DUT 是从机/接收方：Python 驱动请求侧，等响应侧。
    * `respond_*` —— DUT 是主机/发送方：Python 只驱动响应侧（ready/ack），
      采样请求。**绝不能反过来驱 DUT 的 output**，那会形成多驱动。
    """
    proto = str(iface.get("protocol") or "")
    iface_id = str(iface.get("iface_id") or f"{proto}:default")
    clk = _iface_clock(iface, plan) or (
        str(plan.clocks[0]["port"]) if plan.clocks else "clk")
    name = _driver_name(iface)
    master = bool(iface.get("_dut_master"))
    req = _request_members(iface, plan)
    L: List[str] = [
        "",
        "",
        f"async def {name}(dut, beats: int = 4) -> None:",
        f'    """Structural stimulus for `{iface_id}` '
        f'({"DUT is the master, this side responds" if master else "DUT is the slave/consumer"}).',
        "",
        f"    Clock domain: `{clk}`.",
        '    """',
    ]

    if master:
        # DUT 是主机：Python 只驱 DUT 的 **input**（ready/ack 类），
        # 请求侧（valid/data）全是 DUT 的 output，只读不写。
        #
        # 实测过的反例：直接用协议表的"请求侧"当可驱动集合，
        # `tvalid`/`tdata` 都是 DUT output，生成物会去写它们；而 `m_tready`
        # 是 DUT 的 input，反而被当成 valid 去"等它变高" —— 于是握手条件
        # 反过来，一次传输都观测不到，测试报"no transactions observed"。
        # 症状看起来像接口没识别出来，根因是方向没当权威。
        driven = _driven_members(iface, plan)
        observed = _observed_members(iface, plan)
        ready = _pick(iface, _RESPONSE_READY_CANONS, driven)
        valid = _pick(iface, _VALID_CANONS, observed)
        data = _pick(iface, _ALL_DATA_CANONS, observed)
        L.append(f"    ready = {ready!r}")
        L.append(f"    valid = {valid!r}")
        L.append(f"    data = {data!r}")
        L.append(f"    clk = {clk!r}")
        L.append("    if ready:")
        L.append("        _set(dut, ready, 1)   # always accept, structural liveness")
        L.append("    seen = 0")
        L.append("    # Bounded: a mis-mapped interface must fail the test, not hang it.")
        L.append("    for _ in range(beats * 64):")
        L.append("        await RisingEdge(_sig(dut, clk))")
        L.append("        if _get(dut, valid, 0):")
        # 控制信号与载荷**分开取**：valid 用 `_get`（不可知当没有），载荷用
        # `_get_opt`（不可知即"未验证"）。混用会把 `data=x` 记成 `data=0`，
        # 正是 changelog 219 在 SV 层修掉、而本层仍在犯的假通过。
        # **没有 data 角色的接口不检查载荷。** `data` 为 `None` 表示
        # role_map 里根本没有数据信号（例如只暴露 valid/ready 的握手），
        # 此时 `_get_opt(dut, None)` 返回 None —— 若把它当作"载荷是 x"，
        # 每一个无数据接口都会被永久判成 UNVERIFIED。这与 SV 层一致：
        # 那边 `if d:` 分支才做 X 检查，否则只核对 valid。
        L.append("            _d = _get_opt(dut, data) if data else True")
        L.append("            if _d is None:")
        # **不要在这里 `break`**：`seen` 若保持 0，收尾会先撞上 STALLED 并
        # 报"handshake never completed"—— 归因错误（握手其实完成了，坏的
        # 是载荷）。继续扫描、只登记 UNVERIFIED。
        L.append("                UNVERIFIED.append(" + repr(iface_id) + ")")
        L.append("                seen += 1   # transfer DID occur (valid was high)")
        L.append("            else:")
        L.append("                record(" + repr(iface_id) + ", data=_d,")
        L.append("                       side='dut_request')")
        L.append("                seen += 1")
        L.append("            if seen >= beats:")
        L.append("                break")
        L.append("    if ready:")
        L.append("        _set(dut, ready, 0)")
        L.append("    if not seen:")
        L.append("        # No request seen is reported, NOT raised: with several")
        L.append("        # concurrent drivers one silent interface must not hide the")
        L.append("        # transactions the others did produce.")
        L.append("        STALLED.append(" + repr(iface_id) + ")")
        L.append("    # TODO(golden): compare the requests above against your model's")
        L.append("    # expected transaction stream instead of only counting them.")
        return L

    if not req:
        # 请求侧一个都没识别出来：如实登记，不生成假装能驱动的函数。
        L.append("    # No request-side role resolved for this interface.")
        L.append(f"    NOT_DRIVEN.append({iface_id!r} + ' (no request members)')")
        L.append("    # TODO(golden): drive this interface manually - the detector")
        L.append("    # could not map its ports to a known protocol role.")
        return L

    # ---- ctrl_status：脉冲 start，然后**有界**等 done/busy 并如实报告 ----
    # `done`/`busy` 是状态位而非流控信号：等不到只报告，不能判失败
    # （见 `_has_handshake` 的说明）。这与 SV harness 的 HARNESS_CTRL_DONE 同义。
    if str(iface.get("kind") or "") == "generic" and proto == "ctrl_status":
        status = _role(iface, "done") or _role(iface, "busy")
        held = _held_members(iface, plan, req)
        L.append(f"    ctrl = {tuple(req)!r}")
        L.append(f"    held = {tuple(held)!r}")
        L.append(f"    status = {status!r}")
        L.append(f"    clk = {clk!r}")
        L.append("    # Configuration words carried by this interface must be")
        L.append("    # driven too: leaving them at `x` poisons every output that")
        L.append("    # depends on them (measured: an undriven cfg_mode made an")
        L.append("    # unrelated handshake interface look stalled).")
        L.append("    for i, nm in enumerate(held):")
        L.append("        _set(dut, nm, 1)")
        L.append("    for nm in ctrl:")
        L.append("        _set(dut, nm, 1)")
        L.append("    await _tick(dut, clk)")
        L.append("    for nm in ctrl:")
        L.append("        _set(dut, nm, 0)")
        L.append("    completed = False")
        # 状态位同样用 `_get_opt`：`done=x` 不是"done 没完成"，而是"是否完成
        # 未定义"。用 `_get`（x→0）会把这两种情形合并，SV 层已经分开
        # （`HARNESS_CTRL_UNRESOLVED` + `unverified++`），本层必须一致。
        L.append("    status_x = False")
        L.append("    if status:")
        L.append("        for _ in range(64):")
        L.append("            await _tick(dut, clk)")
        L.append("            _s = _get_opt(dut, status)")
        L.append("            if _s is None:")
        L.append("                status_x = True")
        L.append("                break")
        L.append("            if _s:")
        L.append("                completed = True")
        L.append("                break")
        L.append("    record(" + repr(iface_id) + ", completed=completed)")
        L.append("    if status_x:")
        L.append(f"        UNVERIFIED.append({iface_id!r} + ' (status)' )")
        L.append(f"        dut._log.warning('%s: {status} read back as x/z - "
                 f"whether it completed is UNKNOWN, not \"no\"', {iface_id!r})")
        L.append("    elif status and not completed:")
        L.append("        # Reported, NOT failed: the status bit may legitimately")
        L.append("        # need a configuration this structural harness does not set.")
        L.append(f"        dut._log.warning('%s: {status} did not assert within 64 "
                 f"cycles', {iface_id!r})")
        L.append("    # TODO(golden): assert the completion time and any status")
        L.append("    # outputs your reference model specifies.")
        return L

    # ---- cfg：纯配置口，把输入打上非零值并保持 ----
    # 保持而不是打完就清：配置字在整个数据面运行期间都要有效，清掉会让
    # 后续依赖配置的接口看到"未使能"。
    if str(iface.get("kind") or "") == "generic" and proto == "cfg":
        # **调用方给了 cfg_values 就用它**，否则退回按位置猜的保活值。
        #
        # 旧的 `1 if i == 0 else (i & 1)` 是纯占位（只保证不等于 x），
        # 与 SV 层一致地存在同一个缺口：多模式设计永远只跑到一种配置。
        # 两侧必须用同一个值源，否则同一份 DUT 在 SV 层与 cocotb 层跑的是
        # 不同配置 —— 那是比"都没配"更糟的层间不一致（见 changelog 219）。
        _cfg_vals = {str(k): int(v) for k, v in
                     (getattr(plan, "cfg_values", {}) or {}).items()
                     if isinstance(v, (int, str))
                     and str(v).lstrip("-").isdigit()}
        # **`req` 只有一个 cfg 口**（`role_map` 单值），同接口的其余配置口在
        # `cfg_ports` 里 —— 与 SV 层同一缺口，两层都要补齐，否则 SV 层驱了
        # 三个口而 cocotb 层只驱一个（层间不一致，见 changelog 219/227）。
        _all_cfg_ports: List[str] = []
        for _cand in list(req) + list(iface.get("cfg_ports") or []):
            _cand = str(_cand or "")
            if _cand and _cand not in _all_cfg_ports:
                _all_cfg_ports.append(_cand)
        _mine = {nm: _cfg_vals[nm] for nm in _all_cfg_ports if nm in _cfg_vals}
        if _mine:
            L.append(f"    cfg_values = {_mine!r}")
            L.append("    # Values come from the caller's cfg_values: this is a")
            L.append("    # real configuration, not a keep-alive placeholder.")
            L.append("    for nm, val in cfg_values.items():")
            L.append("        _set(dut, nm, val)")
            _rest = [nm for nm in _all_cfg_ports if nm not in _mine]
            if _rest:
                L.append(f"    for nm in {tuple(_rest)!r}:")
                L.append("        _set(dut, nm, 1)   # keep-alive for unset cfg inputs")
        else:
            L.append(f"    cfg_ports = {tuple(_all_cfg_ports)!r}")
            L.append("    for i, nm in enumerate(cfg_ports):")
            L.append("        _set(dut, nm, 1 if i == 0 else (i & 1))")
        L.append(f"    await _tick(dut, {clk!r}, 2)")
        L.append("    # NOTE: values are held, not pulsed - a configuration that")
        L.append("    # disappears mid-run makes downstream interfaces look disabled.")
        L.append(f"    record({iface_id!r}, configured=list({tuple(_all_cfg_ports)!r}))")
        L.append("    # TODO(golden): assert the datapath this configuration enables.")
        return L

    # 请求侧：1-bit 当控制信号（置 1 表示发起），多 bit 打递增载荷。
    ctrl = [p for p in req if _width_of(plan, p) <= 1]
    payload = [p for p in req if _width_of(plan, p) > 1]
    # 非动作类的 DUT input（配置字/边带）也必须驱动，见 `_held_members`。
    held = _held_members(iface, plan, req)
    ready = _ready_signal(iface, req, plan)
    # 采样信号**必须**是 DUT 的 output 或方向未知 —— 采一个 Python 自己刚
    # 写进去的 input 会永远对得上，制造假通过。优先挑 DUT 实际驱动的那个。
    observed = _observed_members(iface, plan)
    sample = (_pick(iface, _RESPONSE_DATA_CANONS + _ALL_DATA_CANONS, observed)
              or _sample_signal(iface, plan))
    L.append(f"    ctrl = {tuple(ctrl)!r}")
    L.append(f"    payload = {tuple(payload)!r}")
    L.append(f"    held = {tuple(held)!r}")
    L.append(f"    ready = {ready!r}")
    L.append(f"    sample = {sample!r}")
    L.append(f"    clk = {clk!r}")
    L.append("    if not ctrl and not payload:")
    L.append("        return")
    L.append("    # Non-action DUT inputs (configuration/sideband) are held high for")
    L.append("    # the whole run: leaving them at `x` silently poisons downstream")
    L.append("    # logic, and `x` reads as 0 in Python so the symptom appears on a")
    L.append("    # DIFFERENT interface than the undriven one.")
    L.append("    for nm in held:")
    L.append("        _set(dut, nm, 1)")
    L.append("    for i in range(beats):")
    L.append("        for nm in ctrl:")
    L.append("            _set(dut, nm, 1)")
    L.append("        for nm in payload:")
    L.append("            _set(dut, nm, i + 1)")
    L.append("        if ready:")
    L.append("            if not await _wait_high(dut, ready, clk):")
    L.append("                # The DUT never accepted the beat. Recording it anyway")
    L.append("                # would be a FALSE PASS (measured: a DUT with ready")
    L.append("                # stuck low reported 4 transfers and went green).")
    L.append("                # Record nothing; surface the stall and stop driving.")
    L.append(f"                STALLED.append({iface_id!r})")
    L.append("                for nm in ctrl:")
    L.append("                    _set(dut, nm, 0)")
    L.append("                break")
    L.append("        else:")
    L.append("            await _tick(dut, clk, 2)   # no flow control on this interface")
    # 同 DUT-as-master 分支：没有 sample 角色就没有载荷可核。
    L.append("        _d = _get_opt(dut, sample) if sample else True")
    L.append("        if _d is None:")
    L.append("            UNVERIFIED.append(" + repr(iface_id) + ")")
    L.append("            for nm in ctrl:")
    L.append("                _set(dut, nm, 0)")
    L.append("            continue")
    L.append("        record(" + repr(iface_id) + ", data=_d)")
    L.append("        for nm in ctrl:")
    L.append("            _set(dut, nm, 0)")
    L.append("        await _tick(dut, clk)")
    L.append("    # TODO(golden): assert the sampled `data` sequence equals what")
    L.append("    # your reference model predicts for the payloads driven above.")
    return L


def _interface_doc_rows(plan: HarnessPlan) -> List[str]:
    """生成文件头里的接口清单（让读者不用翻 bindings 就知道覆盖了什么）。"""
    rows: List[str] = []
    for i in _modelled_interfaces(plan):
        rows.append(f"#   - {i.get('iface_id')} "
                    f"(kind={i.get('kind')}, protocol={i.get('protocol')})")
    return rows or ["#   (none modelled - see NOT_DRIVEN at runtime)"]


def render_cocotb_test(plan: HarnessPlan, *, sv_harness: str = "",
                       runner: str = "") -> str:
    """生成 cocotb 测试文件源码。

    产物是**纯文本**：本函数不 import cocotb，也不检查它是否安装。这样
    "生成"与"运行"彻底解耦 —— CI 没有 cocotb 也能验证生成器本身。
    """
    out: List[str] = [
        _TEST_PRELUDE.format(
            module=_doc_safe(plan.module_name),
            # 路径可能含反斜杠（Windows）——必须转义后再嵌进生成的 docstring
            sv_harness=_doc_safe(sv_harness
                                 or f"tb_{plan.module_name}_harness.sv"),
            runner=_doc_safe(runner or f"run_{plan.module_name}_cocotb.py"),
        ),
        "",
        "# " + "-" * 73,
        "# INTERFACES MODELLED BY THIS HARNESS",
        "# " + "-" * 73,
        "#",
    ]
    out.extend(_interface_doc_rows(plan))
    out.append("")

    # ---- 时钟 ----
    clocks = [str(c.get("port")) for c in (plan.clocks or []) if c.get("port")]
    for idx, ck in enumerate(clocks):
        period = 10 * (idx + 1)
        out.extend([
            "",
            f"def start_{ck}(dut, period_ns: int = {period}) -> None:",
            f'    """Start the `{ck}` clock ({period} ns -> '
            f'{round(1000.0 / period, 1)} MHz)."""',
            f'    cocotb.start_soon(_clock(_sig(dut, "{ck}"), period_ns).start())',
        ])
    if not clocks:
        out.extend(["", "# (no clock port detected in the RTL)"])

    # ---- 复位 ----
    out.extend(["", "", "async def release_resets(dut, cycles: int = 4) -> None:",
                '    """Assert every reset, wait, then release (polarity aware).',
                "",
                "    Resetting for 4 clocks and releasing matters: a DUT whose",
                "    internal state starts as `x` never recovers without a reset, and",
                "    the failure then looks like a broken driver rather than a",
                "    missing reset.",
                '    """'])
    resets = [r for r in (plan.resets or []) if r.get("port")]
    for r in resets:
        pn = str(r.get("port"))
        alow = bool(r.get("active_low", True))
        out.append(f'    _set(dut, "{pn}", {0 if alow else 1})  '
                   f"# assert ({'active-low' if alow else 'active-high'})")
    if clocks:
        out.append("    await _tick(dut, " + repr(clocks[0]) + ", cycles)")
    else:
        out.append("    # combinational DUT: nothing to clock, only settle")
        out.append("    await _settle()")
    for r in resets:
        pn = str(r.get("port"))
        alow = bool(r.get("active_low", True))
        out.append(f'    _set(dut, "{pn}", {1 if alow else 0})  # release')
    # **释复位后必须等每一个时钟域，不能只等第一个。**
    #
    # 实测反例（`axis_master`，一个 aclk 域 + 一个 pclk 域，两个复位分别属于
    # 各自域）：旧代码只 `await _tick(clocks[0])`，于是 pclk 域在 presetn
    # 还没来得及被采到时就开始了第一次采样 —— 读到的是复位值 `x`，而 DUT
    # 完全正常。症状会被归到"载荷未驱动"（本层新加的 UNVERIFIED），实际
    # 根因是**复位释放与时钟域不匹配**。
    #
    # 顺带说明为什么这里不是"多等一拍"就够：哪个域先跑取决于 cocotb 的
    # 调度与周期比，只等一个域相当于赌它的周期最短，换一个周期比就复发。
    if len(clocks) > 1:
        for ck in clocks:
            out.append("    await _tick(dut, " + repr(ck) + ", 2)")
    elif clocks:
        out.append("    await _tick(dut, " + repr(clocks[0]) + ", 2)")

    # ---- 未建模端口兜底 ----
    out.extend(["", "", "def tie_off_unmodeled(dut) -> None:",
                '    """Drive ports belonging to no modelled interface to 0.',
                "",
                "    Not cosmetic: a dangling input reads `x`, and an `x` on a mux",
                "    select propagates `x` into every output - the DUT then looks",
                "    dead even though the drivers are fine. Tying them to their",
                "    inactive value keeps the failure attributable to the interface",
                "    that is actually wrong.",
                '    """'])
    unmodeled_inputs = [str(u.get("name")) for u in (plan.unmodeled or [])
                        if str(u.get("name")) and str(u.get("direction") or "") == "input"]
    if unmodeled_inputs:
        out.append(f"    for nm in {tuple(unmodeled_inputs)!r}:")
        out.append("        _set(dut, nm, 0)")
    else:
        out.append("    return")

    # ---- 接口 driver ----
    driven: List[str] = []
    ifaces = _modelled_interfaces(plan)
    for iface in ifaces:
        impl = dict(iface)
        impl["_dut_master"] = _is_dut_master(iface, plan)
        out.extend(_driver_lines(impl, plan))
        driven.append(_driver_name(impl))

    # ---- main ----
    spawn: List[str] = []
    if len(driven) > 1:
        spawn.append("    # All drivers run CONCURRENTLY, mirroring the SV harness'")
        spawn.append("    # fork/join. Sequential awaits would make a consumer sample")
        spawn.append("    # after the producer already finished - it then reads all-x")
        spawn.append("    # and looks like a broken DUT.")
        for nm in driven:
            spawn.append(f"    cocotb.start_soon({nm}(dut))")
        if clocks:
            spawn.append("    await _tick(dut, " + repr(clocks[0]) + ", 120)")
    else:
        for nm in driven:
            spawn.append(f"    await {nm}(dut)")
    # 用 replace 而不是 `str.format`：模板正文里有 dict 字面量 `{}`，
    # format 会把它们当成位置参数占位符（实测 IndexError: Replacement index
    # 0 out of range）。占位符取不可能出现在生成代码里的形式。
    main = (_TEST_MAIN
            .replace("@@START_CLOCKS@@", "\n".join(_clock_lines(plan)))
            .replace("@@SPAWN@@", "\n".join(spawn)))
    return "\n".join(out) + main


# ---------------------------------------------------------------------------
# 生成物 3：启动脚本
# ---------------------------------------------------------------------------
def render_cocotb_runner(
    plan: HarnessPlan,
    *,
    sources: Sequence[str],
    includes: Sequence[str] = (),
    defines: Sequence[str] = (),
    simulator: str = "icarus",
) -> str:
    """生成 cocotb 启动脚本源码。

    用 `cocotb_tools.runner`（cocotb ≥ 2.0）而不是 `cocotb-config --makefiles`
    + make：makefile 路径依赖外部 `cocotb-config` 可执行文件是否在 PATH 上
    （实测：装了 cocotb 但 `cocotb-config` 不在非交互 shell 的 PATH 上时，
    `include $(shell cocotb-config --makefiles)/Makefile.sim` 直接报
    "No rule to make target"）。Python runner 是同一份安装里的模块，没有这个
    失效模式；并且自带 1.x 回退（`cocotb.runner`）。
    """
    srcs = [str(s) for s in sources if str(s).strip()]
    # 模板里两处插了 module 名，其中**第一处是 docstring 正文** —— 必须过
    # `_doc_safe()`，否则模块名含三引号时生成物直接语法非法（实测
    # `m"""x` 产出 `"""Run ... for \`m"""x\`.` 当场 unterminated）。
    # 第二处在注释里，但同样过一遍保持一致。
    _m_safe = _doc_safe(plan.module_name)
    text = f'''"""Run the generated cocotb harness for `{_m_safe}`.

    python run_{_m_safe}_cocotb.py

Requires the `cocotb` package (and a simulator: icarus by default).
Set SIM=verilator to use Verilator, WAVES=1 to dump a waveform.
"""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET

# NOTE: cocotb is imported INSIDE `_get_runner()` on purpose. A module-level
# import would make this file impossible to import at all without cocotb, which
# in turn makes `check_results()` untestable on machines that do not have it -
# including this project's CI. The exit-code logic is the part most worth
# testing (it is what stops a failing simulation from looking like a pass), so
# it must be reachable without the simulator stack.

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = {plan.module_name!r}
SOURCES = {srcs!r}
INCLUDES = {[str(i) for i in includes]!r}
DEFINES = {[str(d) for d in defines]!r}

#: Where `runner.test()` writes the JUnit report when not told otherwise.
DEFAULT_RESULTS = os.path.join(HERE, "results.xml")


def build_define(macro: str):
    """`NAME=VALUE` -> `(NAME, VALUE)`; a bare name becomes `1`."""
    name, _, value = str(macro).partition("=")
    return name, (value if value else "1")


def _get_runner(simulator: str):
    """Import and construct the cocotb runner (cocotb 2.x, else 1.x).

    Deferred on purpose - see the note next to the imports.
    """
    try:                                    # cocotb >= 2.0
        from cocotb_tools.runner import get_runner
    except ImportError:                     # cocotb 1.x
        from cocotb.runner import get_runner
    return get_runner(simulator)


def main() -> int:
    sim = os.environ.get("SIM") or {simulator!r}
    waves = bool(os.environ.get("WAVES"))
    runner = _get_runner(sim)
    common = dict(
        includes=INCLUDES,
        defines=dict(build_define(d) for d in DEFINES),
        hdl_toplevel=TOP,
        build_dir=os.path.join(HERE, "sim_build_cocotb"),
        timescale=("1ns", "1ps"),
    )
    # cocotb 2.x renamed `verilog_sources` to `sources` and warns on the old
    # name; 1.x only knows the old one. Try the modern spelling first and fall
    # back, so the artifact is not pinned to one cocotb major version. Passing
    # both is not an option - 2.x rejects `verilog_sources` as deprecated while
    # 1.x rejects `sources` as unexpected.
    try:
        runner.build(sources=SOURCES, always=True, **common)
    except TypeError:
        runner.build(verilog_sources=SOURCES, always=True, **common)
    results = runner.test(
        hdl_toplevel=TOP,
        test_module="test_" + TOP + "_cocotb",
        test_dir=HERE,
        build_dir=os.path.join(HERE, "sim_build_cocotb"),
        waves=waves,
    )
    return check_results(results)


def check_results(results_path) -> int:
    """Return a non-zero exit code when any cocotb testcase failed.

    WHY THIS FUNCTION EXISTS
        `cocotb_tools.runner.Runner.test()` only turns failing testcases into a
        non-zero exit status **under pytest** (see its `pytest_current_test`
        branch). Run directly - `python run_..._cocotb.py` - and it simply
        returns the results path; a failing test still exits 0.

        Measured while building this generator: a DUT with `ready` stuck at 0
        printed `TESTS=1 PASS=0 FAIL=1` and the runner exited 0. For CI, which
        only looks at the exit code, that is a perfect false pass: the
        simulation ran, cocotb reported, the process succeeded.

        So parse the JUnit XML here. An unreadable or empty report also fails -
        "cannot confirm it passed" is not "it passed".
    """
    path = str(results_path or DEFAULT_RESULTS)
    try:
        root = ET.parse(path).getroot()
    except OSError as exc:
        print("ERROR: cannot read cocotb results %s: %s" % (path, exc),
              file=sys.stderr)
        return 2
    except ET.ParseError as exc:
        print("ERROR: malformed cocotb results %s: %s" % (path, exc),
              file=sys.stderr)
        return 2
    total = 0
    failed = 0
    for case in root.iter("testcase"):
        total += 1
        bad = None
        for child in case:
            if child.tag in ("failure", "error"):
                bad = child
                break
        if bad is not None:
            failed += 1
            msg = (bad.get("message") or bad.text or "").strip()
            first = msg.splitlines()[0] if msg else ""
            print("FAILED: %s: %s" % (case.get("name"), first), file=sys.stderr)
    print("cocotb results: %d testcase(s), %d failure(s)" % (total, failed))
    if total == 0:
        print("ERROR: results file contains no testcase - nothing was verified",
              file=sys.stderr)
        return 2
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
'''
    return text


# ---------------------------------------------------------------------------
# 落盘
# ---------------------------------------------------------------------------
def emit_cocotb_artifacts(
    plan: HarnessPlan,
    out_dir: Any,
    *,
    sources: Sequence[str],
    includes: Sequence[str] = (),
    defines: Sequence[str] = (),
    simulator: str = "icarus",
    sv_harness: str = "",
) -> Dict[str, Any]:
    """把三个 cocotb 产物写到 `out_dir`，返回路径与说明。

    只写文本，不校验 cocotb 是否安装 —— 有 cocotb 用 cocotb，没有就当作
    "生成了一份待运行的脚本"，这是本层的设计口径（生成零依赖）。
    """
    from pathlib import Path

    od = Path(out_dir).resolve()
    od.mkdir(parents=True, exist_ok=True)
    test_name = f"test_{plan.module_name}_cocotb.py"
    runner_name = f"run_{plan.module_name}_cocotb.py"
    txn_path = od / "harness_txn.py"
    test_path = od / test_name
    runner_path = od / runner_name
    txn_path.write_text(render_txn_module(), encoding="utf-8")
    test_path.write_text(
        render_cocotb_test(plan, sv_harness=sv_harness, runner=runner_name),
        encoding="utf-8")
    runner_path.write_text(
        render_cocotb_runner(plan, sources=sources, includes=includes,
                             defines=defines, simulator=simulator),
        encoding="utf-8")
    for p in (runner_path,):
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return {
        "cocotb_test": str(test_path),
        "cocotb_runner": str(runner_path),
        "txn_module": str(txn_path),
        "drivers": [_driver_name(dict(i, _dut_master=_is_dut_master(i, plan)))
                    for i in _modelled_interfaces(plan)],
        "requires": ["cocotb"],
        "run": f"cd {od} && python {runner_name}",
    }

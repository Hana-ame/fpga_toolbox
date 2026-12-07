"""厂商原语 / 加密 IP 的端口级黑盒 Stub 生成。

## 为什么需要它

真实 FPGA 工程的 RTL 大量例化**仓库里没有定义**的模块：

* Xilinx 原语：`MMCME2_BASE`、`XPM_FIFO_SYNC`、`IBUFDS`、`BUFG`、`GTYE4_CHANNEL`
* Intel 原语：`altera_pll`、`altera_syncram`、`ALTDDIO_OUT`
* 加密 IP（`.v` 被 vendor 工具处理成空壳或二进制）
* 尚未 clone 的子模块

分段测试必须能编译这些例化，否则沙箱里 `%Error: Cannot find file containing
module` 直接失败。`resolve_deps` 目前只报 W102 然后停在那里 —— 对"知道有问题"
有用，对"能跑起来"没用。

## 做法

从**例化处**反推端口，生成一个空壳模块：

```verilog
top.sv 里:
    MMCME2_BASE #(.CLKIN1_PERIOD(10.0)) u_mmcm (
      .CLKIN1(clk), .CLKOUT0(clk_100m), .LOCKED(locked));

生成:
    module MMCME2_BASE (CLKIN1, CLKOUT0, LOCKED);
      parameter CLKIN1_PERIOD = 0;
      input  CLKIN1;
      output CLKOUT0;
      output LOCKED;
    endmodule
```

方向由**连接表达式**推断：
* 连接到 `output` 端口或 wire 被本模块驱动 → 原语的 output
* 连接到一个纯输入端口 → 原语的 input
* 无法判定 → 用 `inout` 并记录告警（宁可 inout 也不瞎猜 input/output）

位宽同理：从连接的信号位宽推断，推不出就给 1 bit 并告警。

## 生成物的诚实性

stub **不是真实行为**。它让设计能**编译**（`elaborate` 通过），但仿真语义是
空的：原语输出会是 X/0。所以：

1. 每个 stub 文件带 `// STUB` 头部注释，写明真实模块名与来源文件；
2. 工具返回里明确列出 `stubbed_modules`，调用方必须知道这是桩；
3. 默认**不**生成（`stub_unresolved=True` 才生成），避免静默把缺陷藏起来。

## 限制（写清楚而不是假装没有）

* 只处理**具名端口连接**（`.port(sig)`）。位置连接 `.` 或 `.*` 无法可靠推断。
* 参数只保留名字与默认值（不解析真实语义）。
* 不能用于需要**功能正确性**的测试 —— 只能用于"让其余部分能编译/跑通"。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

#: 生成的 stub 文件头。**必须显眼**，否则后来者会把桩当成真实实现。
STUB_BANNER = """// ============================================================
// AUTO-GENERATED STUB — NOT A REAL IMPLEMENTATION
// ============================================================
// Module '{module}' is instantiated by {source} but is not defined in this
// repository (vendor primitive / encrypted IP / missing submodule).
//
// This stub exists so the rest of the design can ELABORATE and COMPILE in a
// sandbox. Its behavior is EMPTY: outputs will be undriven (X in simulation,
// tied off in synthesis). Do NOT use it to validate functional correctness.
//
// Ports and directions were inferred from the instantiation site; widths are
// best-effort. Replace this file with the real implementation (or point the
// simulator at the vendor library) before trusting any simulation result.
// ============================================================
"""

#: VHDL entity 有声明时用的 banner。
#:
#: **必须与 STUB_BANNER 分开**。同一个文本套到两种来源上会写出**假话**：
#: 从 VHDL entity 生成的桩，端口方向与位宽来自 `entity ... port (...)` 这个
#: **权威声明**，不是"从例化处猜的"；而且那个 entity 明明**就在仓库里**
#: （`fifo_ctrl.vhd`），说它 "not defined in this repository" 会误导用户去
#: 补一个不存在的文件。这类"技术上生成了、文字上撒谎"的产物比不生成更坏。
STUB_BANNER_BEHAVIORAL = """// ============================================================
// AUTO-GENERATED BEHAVIORAL STUB ({kind}) — NOT REAL VENDOR SILICON
// ============================================================
// Module '{module}' is instantiated by {source}.
// This behavioral stub provides minimal functional liveness ({kind}) so
// downstream logic does not deadlock on locked=0 / empty=1 / X propagation.
// It is NOT cycle-accurate vendor IP; replace before sign-off.
// ============================================================
"""

STUB_BANNER_FROM_VHDL = """// ============================================================
// AUTO-GENERATED STUB — NOT A REAL IMPLEMENTATION
// ============================================================
// Module '{module}' IS defined in this repository as a VHDL entity
// ({source}). This stub replaces that entity with an empty black box.
//
// Why you might want this: the VHDL source may be encrypted (needs a vendor
// simulator license), or the flow may be Verilog-only (Verilator cannot parse
// VHDL). The stub lets the rest of the design ELABORATE.
//
// Port names, DIRECTIONS and widths come from the `entity ... port (...)`
// declaration itself — they are authoritative, NOT inferred from the
// instantiation site. Behavior is still EMPTY: outputs are tied to 0.
// Do NOT use it to validate functional correctness.
// ============================================================
"""


@dataclass
class StubPort:
    name: str
    direction: str          # "input" | "output" | "inout"
    width: int = 1
    #: 推断依据（写进 stub 注释，便于人工复核）
    reason: str = ""


@dataclass
class StubModule:
    name: str
    ports: List[StubPort] = field(default_factory=list)
    parameters: List[str] = field(default_factory=list)
    #: 例化它的源文件（相对路径）
    source: str = ""
    #: 端口信息的来源：
    #:   "instantiation" —— 从例化处反推（厂商原语/加密 IP，源码完全不在仓库）
    #:   "vhdl_entity"   —— VHDL entity 声明（方向/位宽是权威事实）
    #: 决定渲染哪一份 banner。两种来源的说法**不能混用**：反推的要说
    #: "inferred from the instantiation site"，entity 的要说"authoritative"，
    #: 否则产物里的注释就是假话。
    provenance: str = "instantiation"
    warnings: List[str] = field(default_factory=list)

    def detect_primitive_kind(self) -> Optional[str]:
        """识别常见原语类别（pll / fifo / bram），用于可选行为桩生成。"""
        nl = self.name.lower()
        if any(k in nl for k in ("mmcm", "pll", "clk_wiz", "clocking")):
            return "pll"
        if "fifo" in nl:
            return "fifo"
        if any(k in nl for k in ("bram", "blk_mem", "ram", "rom")):
            return "bram"
        return None

    def to_verilog(self, *, behavioral: bool = False) -> str:
        """渲染成可编译的模块；behavioral=True 时对常见原语（PLL/FIFO/BRAM）生成最小行为桩。"""
        kind = self.detect_primitive_kind() if behavioral else None
        if kind:
            body: List[str] = [STUB_BANNER_BEHAVIORAL.format(
                kind=kind.upper(), module=self.name, source=self.source)]
        else:
            _banner = (STUB_BANNER_FROM_VHDL if self.provenance == "vhdl_entity"
                       else STUB_BANNER)
            body = [_banner.format(module=self.name, source=self.source)]
        port_names = ", ".join(p.name for p in self.ports)
        body.append(f"module {self.name} ({port_names});")
        for prm in self.parameters:
            body.append(f"  parameter {prm} = 0;")
        if self.parameters:
            body.append("")
        for p in self.ports:
            rng = f" [{p.width - 1}:0]" if p.width > 1 else ""
            body.append(f"  {p.direction}{rng} {p.name};  // {p.reason}")

        driven: Set[str] = set()
        if kind == "pll":
            clkin = next((p.name for p in self.ports
                          if p.direction == "input" and "clk" in p.name.lower()), None)
            body.append("")
            body.append("  // Behavioral PLL/MMCM stub: forward clock & assert locked")
            for p in self.ports:
                if p.direction != "output":
                    continue
                pl = p.name.lower()
                if "lock" in pl:
                    body.append(f"  assign {p.name} = 1'b1;")
                    driven.add(p.name)
                elif ("clk" in pl or pl.startswith("c0")) and clkin:
                    body.append(f"  assign {p.name} = {clkin};")
                    driven.add(p.name)
        elif kind == "fifo":
            clk = next((p.name for p in self.ports
                        if p.direction == "input" and "clk" in p.name.lower()), None)
            wr = next((p.name for p in self.ports
                       if p.direction == "input" and ("wr" in p.name.lower() or "push" in p.name.lower())), None)
            rd = next((p.name for p in self.ports
                       if p.direction == "input" and ("rd" in p.name.lower() or "pop" in p.name.lower())), None)
            din = next((p for p in self.ports
                        if p.direction == "input" and any(k in p.name.lower() for k in ("din", "wdata", "data_in"))), None)
            dout = next((p for p in self.ports
                         if p.direction == "output" and any(k in p.name.lower() for k in ("dout", "rdata", "data_out"))), None)
            full = next((p.name for p in self.ports if p.direction == "output" and "full" in p.name.lower()), None)
            empty = next((p.name for p in self.ports if p.direction == "output" and "empty" in p.name.lower()), None)
            if clk and din and dout:
                dw = max(din.width, dout.width, 1)
                body.append("")
                body.append("  // Behavioral 16-entry ring-buffer FIFO stub")
                body.append(f"  reg [{dw - 1}:0] _mem [0:15];")
                body.append("  reg [4:0] _wptr = 0, _rptr = 0;")
                body.append(f"  reg [{dw - 1}:0] _dout_r = '0;")
                body.append(f"  always @(posedge {clk}) begin")
                if wr:
                    body.append(f"    if ({wr} && (_wptr - _rptr < 16)) begin _mem[_wptr[3:0]] <= {din.name}; _wptr <= _wptr + 1; end")
                if rd:
                    body.append(f"    if ({rd} && (_wptr != _rptr)) begin _dout_r <= _mem[_rptr[3:0]]; _rptr <= _rptr + 1; end")
                body.append("  end")
                body.append(f"  assign {dout.name} = _dout_r;")
                driven.add(dout.name)
                if full:
                    body.append(f"  assign {full} = ((_wptr - _rptr) == 5'd16);")
                    driven.add(full)
                if empty:
                    body.append(f"  assign {empty} = (_wptr == _rptr);")
                    driven.add(empty)
        elif kind == "bram":
            clk = next((p.name for p in self.ports
                        if p.direction == "input" and "clk" in p.name.lower()), None)
            we = next((p.name for p in self.ports
                       if p.direction == "input" and ("we" in p.name.lower() or "wr" in p.name.lower())), None)
            addr = next((p for p in self.ports
                         if p.direction == "input" and "addr" in p.name.lower()), None)
            din = next((p for p in self.ports
                        if p.direction == "input" and any(k in p.name.lower() for k in ("din", "dina", "wdata"))), None)
            dout = next((p for p in self.ports
                         if p.direction == "output" and any(k in p.name.lower() for k in ("dout", "douta", "rdata"))), None)
            if clk and addr and dout:
                dw = max(dout.width, din.width if din else 1, 1)
                body.append("")
                body.append("  // Behavioral 256-entry synchronous BRAM stub")
                body.append(f"  reg [{dw - 1}:0] _mem [0:255];")
                body.append(f"  reg [{dw - 1}:0] _dout_r = '0;")
                body.append(f"  always @(posedge {clk}) begin")
                if we and din:
                    body.append(f"    if ({we}) _mem[{addr.name}[7:0]] <= {din.name};")
                body.append(f"    _dout_r <= _mem[{addr.name}[7:0]];")
                body.append("  end")
                body.append(f"  assign {dout.name} = _dout_r;")
                driven.add(dout.name)

        outputs = [p for p in self.ports
                   if p.direction == "output" and p.name not in driven and (p.width > 1 or kind is not None)]
        if outputs:
            body.append("")
            body.append("  // Stub drives 0 so X does not propagate through the design.")
            body.append("  assign {" + ", ".join(p.name for p in outputs) + "} = '0;")
        body.append("endmodule")
        return "\n".join(body) + "\n"


#: 例化语句：`Module #(...) inst (...);` 或 `Module inst (...);`
#: 只匹配**具名端口**（.port(expr)）——位置连接与 `.*` 无法可靠推断方向。
_INST_RE = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_$]*)\s*"           # module name
    r"(?:#\s*\((?P<params>[^;]*?)\)\s*)?"        # optional #(...)
    r"([A-Za-z_][A-Za-z0-9_$]*)\s*"              # instance name
    r"\((?P<conns>[^;]*)\)\s*;",                 # connections
    re.DOTALL)

#: 具名端口连接 `.name(expr)`；`.*` 与空 `.name()` 单独处理。
_NAMED_CONN_RE = re.compile(r"\.\s*([A-Za-z_][A-Za-z0-9_$]*)\s*\(([^()]*)\)")


def _strip_comments_and_strings(src: str) -> str:
    """去掉注释与字符串字面量，避免在它们里面匹配到"例化"。

    与 `constraint_lint._strip_comments` 同源问题：`// MMCME2_BASE u_x(...)`
    在注释里不该被当成真实例化。
    """
    out: List[str] = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch == '"':
            i += 1
            while i < n:
                if src[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if src[i] == '"':
                    i += 1
                    break
                i += 1
            out.append('""')
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_params(params_src: str) -> List[str]:
    """从 `#(.A(1), .B(2))` 里取出参数名列表（不解析值）。"""
    if not params_src:
        return []
    out: List[str] = []
    for m in _NAMED_CONN_RE.finditer(params_src):
        out.append(m.group(1))
    return out


def infer_signal_usage(body: str) -> Dict[str, str]:
    """分析一个模块体内每个内部信号的「朝向」，用于反推原语端口方向。

    返回 ``{signal: "sink" | "source"}``：

    * ``"sink"``   —— 该信号在别处被**消费**（assign 右侧、if 条件、别的例化
      的输入），所以它必须由某个驱动者产生 -> 连接它的原语端口是 **output**。
    * ``"source"`` —— 该信号在别处被**驱动**（assign 左侧、always 的目标），
      所以它已有驱动源 -> 连接它的原语端口是 **input**。

    **同时出现两种用法时结论是 ``"sink"``**（保守）：既有驱动者又有消费者
    说明它是普通中间信号，原语可能只是消费者 —— 但若原语也是驱动者就会有
    多驱动冲突。取 sink 会让原语驱动它（更可能是有意的原语输出场景），
    并在冲突时由 elaboration 报出来，而不是静默错向。

    为什么不做得更精确：这是**启发式**，目的是让桩能编译、方向大概率对。
    真正的方向必须来自 vendor 库的模块定义 —— 桩永远只是权宜。
    """
    # 去注释/字符串，避免 `// assign x = 1` 被当成真实赋值
    code = _strip_comments_and_strings(body)
    driven: Set[str] = set()      # assign 左侧 / always 目标
    consumed: Set[str] = set()    # assign 右侧 / 条件

    # assign <lhs> = <rhs>;
    for m in re.finditer(r"\bassign\s+([^;=]+?)\s*=\s*([^;]*);", code):
        lhs, rhs = m.group(1), m.group(2)
        for name in _idents(lhs):
            driven.add(name)
        for name in _idents(rhs):
            consumed.add(name)

    # always_ff / always_comb / always @(...) begin <target> <= ...
    for m in re.finditer(r"\balways(?:_ff|_comb|_latch)?\b[^;{]*", code):
        seg = m.group(0)
        # 敏感列表里的信号被消费（作为时钟/条件）
        sm = re.search(r"@\s*\(([^)]*)\)", seg)
        if sm:
            for name in _idents(sm.group(1)):
                consumed.add(name)
    # 非阻塞/阻塞赋值：目标是 driven，**右侧是 consumed**。
    # 旧实现只收目标，于是 `always_ff @(posedge clk) q <= d;` 里的 `d` 完全
    # 没被记录 —— 而 `d` 正是"数据流进本模块"的关键证据（实测：这条用例里
    # `d` 缺失，方向推断因此少了一个判据）。
    for m in re.finditer(
            r"([A-Za-z_][A-Za-z0-9_$]*)\s*(?:\[[^\]]*\])?\s*<=([^;]*);", code):
        driven.add(m.group(1))
        for name in _idents(m.group(2)):
            consumed.add(name)
    # 阻塞赋值 `x = y;`（always 块内）。只匹配**行首/语句边界**的形态，
    # 避免把 `assign` 里的 `=`（已单独处理）或比较运算误判。
    # 语句边界：行首 / `;` / `{` / `}`，以及 `begin` / `end` 之后
    # （`always_comb begin y = a & b; end` 里 `=` 前面是 begin，实测漏判）。
    for m in re.finditer(
            r"(?:^|[;{}]|\bbegin\b|\bend\b)\s*"
            r"([A-Za-z_][A-Za-z0-9_$]*)\s*(?:\[[^\]]*\])?\s*=(?!=)([^;]*);",
            code, re.M):
        driven.add(m.group(1))
        for name in _idents(m.group(2)):
            consumed.add(name)
    for m in re.finditer(r"\bif\s*\(([^)]*)\)", code):
        for name in _idents(m.group(1)):
            consumed.add(name)
    for m in re.finditer(r"\bcase\s*\(([^)]*)\)", code):
        for name in _idents(m.group(1)):
            consumed.add(name)

    out: Dict[str, str] = {}
    for name in driven | consumed:
        # 同时被驱动与被消费时取 **source**：该信号已有驱动源，原语更可能是
        # 消费者（input）。这比取 sink 安全 —— sink 会让原语也去驱动它，
        # 一旦真实情况相反就是多驱动冲突。
        out[name] = "source" if name in driven else "sink"
    return out


#: 数字字面量里的基数后缀/十六进制段（`8'hFF` 的 `hFF`、`16'b1010` 的 `b1010`）。
#: 必须先剥掉，否则 `8'h00` 会被 `[A-Za-z_]\w*` 扫出 `h00` 当成信号名。
_NUM_LITERAL_RE = re.compile(
    r"\b\d*'\s*[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+"
    r"|\b\d+\s*'\s*[sS]?[bBoOdDhH]?\s*[0-9a-fA-FxXzZ_?]+")


def _idents(expr: str) -> List[str]:
    """从表达式里取标识符（先剥数字字面量，再跳过 Verilog 关键字）。"""
    cleaned = _NUM_LITERAL_RE.sub(" ", expr or "")
    return [t for t in re.findall(r"[A-Za-z_][A-Za-z0-9_$]*", cleaned)
            if t not in _VERILOG_KEYWORDS]


#: 表达式里常见的关键字/类型名，不该算成信号。
_VERILOG_KEYWORDS = frozenset({
    "assign", "always", "always_ff", "always_comb", "always_latch", "begin",
    "end", "if", "else", "case", "casez", "casex", "endcase", "default",
    "posedge", "negedge", "or", "and", "not", "logic", "wire", "reg", "bit",
    "input", "output", "inout", "module", "endmodule", "parameter",
    "localparam", "generate", "endgenerate", "for", "while", "repeat",
    "initial", "final", "signed", "unsigned", "int", "integer", "byte",
    "typedef", "struct", "packed", "enum", "function", "endfunction",
    "task", "endtask", "return", "unique", "priority", "genvar",
})


def infer_stubs(
    sources: Dict[str, str],
    unresolved: Dict[str, List[str]],
    *,
    widths: Optional[Dict[str, Dict[str, int]]] = None,
    module_dirs: Optional[Dict[str, Set[str]]] = None,
    module_outputs: Optional[Dict[str, Set[str]]] = None,
    module_usage: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, StubModule]:
    """从例化处反推 stub 定义。

    参数：
      sources   —— {相对路径: 源码文本}
      unresolved —— {父模块: [未定义子模块名, ...]}（`index_repo` 的输出）
      widths    —— {父模块: {信号名: 位宽}}，用于把 `.CLKOUT0(clk_100m)` 的
                  `clk_100m` 解析成位宽。缺省则全部按 1 bit 并告警。
      module_dirs —— {父模块: {该模块的 **input** 端口名}}：连接目标是父
                  模块的 input 端口时，原语该端口是 **input**。
      module_outputs —— {父模块: {该模块的 **output** 端口名}}：连接目标是
                  父模块的 output 端口时，原语该端口是 **output**。

    返回 {子模块名: StubModule}。同一个未定义模块被多处例化时，端口取**并集**
    （任何一处出现过的端口都要有，否则那处例化编译失败）。
    """
    widths = widths or {}
    module_dirs = module_dirs or {}
    module_outputs = module_outputs or {}
    module_usage = module_usage or {}
    # 展平：模块 -> 它例化的未定义子模块集合（反查用）
    parent_of: Dict[str, List[str]] = {}
    for parent, kids in unresolved.items():
        for k in kids:
            parent_of.setdefault(k, []).append(parent)

    stubs: Dict[str, StubModule] = {}
    for child, parents in parent_of.items():
        stub = StubModule(name=child, source=parents[0])
        seen_ports: Dict[str, StubPort] = {}
        params_seen: List[str] = []

        for parent in parents:
            src = ""
            for _rel, txt in sources.items():
                # 找到声明该父模块的文件
                if re.search(r"\bmodule\s+" + re.escape(parent) + r"\b", txt):
                    src = txt
                    break
            if not src:
                continue
            cleaned = _strip_comments_and_strings(src)
            for m in _INST_RE.finditer(cleaned):
                mod_name = m.group(1)
                if mod_name != child:
                    continue
                conns = m.group("conns") or ""
                for prm in _parse_params(m.group("params") or ""):
                    if prm not in params_seen:
                        params_seen.append(prm)
                parent_widths = widths.get(parent, {})
                parent_inputs = module_dirs.get(parent, set())
                parent_outputs = module_outputs.get(parent, set())
                parent_usage = module_usage.get(parent, {})
                for cm in _NAMED_CONN_RE.finditer(conns):
                    port = cm.group(1)
                    expr = cm.group(2).strip()
                    if port in seen_ports:
                        continue
                    direction, reason, width = _infer_direction(
                        expr, parent_inputs, parent_widths, parent_outputs,
                        parent_usage)
                    seen_ports[port] = StubPort(port, direction, width, reason)

        stub.ports = [seen_ports[k] for k in sorted(seen_ports)]
        stub.parameters = params_seen
        if not stub.ports:
            stub.warnings.append(
                f"no named port connections found for '{child}'; stub will have "
                f"an empty port list and may not elaborate. Positional (`.`) or "
                f"wildcard (`.*`) connections cannot be inferred.")
        for p in stub.ports:
            if p.direction == "inout":
                stub.warnings.append(
                    f"port '{p.name}' direction could not be determined; using "
                    f"inout (safe for compile, but verify before simulation).")
        stubs[child] = stub
    return stubs


def _infer_direction(
    expr: str,
    parent_inputs: Set[str],
    parent_widths: Dict[str, int],
    parent_outputs: Optional[Set[str]] = None,
    parent_usage: Optional[Dict[str, str]] = None,
) -> Tuple[str, str, int]:
    """从连接表达式推断原语端口的方向与位宽。

    判据（按可靠性排序）：

    1. 连接到一个**本模块的 input 端口** -> 原语该端口是 **input**。
       数据方向是：外部 -> 父模块 input 端口 -> 原语端口。父模块的 input
       端口由**外部**驱动，它把那根线上的值送进原语，所以原语侧收数据。
       （第一版写反成 output，实测 `MMCME2_BASE` 的 `CLKIN1` 被标成 output，
       生成出来的桩在 elaboration 时因方向冲突报错。）
    2. 连接到**本模块的 output 端口** -> 原语该端口是 **output**
       （原语产出数据，父模块再把它送出）。
    3. 连接常量（`1'b0`、数字）-> 原语该端口是 **input**
       （常量不可能是原语的输出目标）。
    4. 其它（内部 wire）-> **inout** + 告警。
       宁可 inout 也不瞎猜：猜错 input/output 会让 elaboration 失败或让
       驱动冲突，而 inout 总能编译过。
    """
    e = expr.strip()
    if not e:
        # `.port()` 空连接：Verilog 语义是"不连接"，但 stub 必须有端口才
        # 能编译，按 inout 处理并说明。
        return "inout", "empty connection (`.port()`); direction unknown", 1

    # 常量：数字字面量 / 1'b0 之类
    if re.match(r"^(\d+'[bhd]\s*[0-9a-fA-FxXzZ_]+|'[bhd]\s*[0-9a-fA-FxXzZ_]+|\d+)$", e):
        return "input", f"connected to constant {e[:20]!r}", 1

    base_m = re.match(r"^([A-Za-z_][A-Za-z0-9_$]*)", e)
    base = base_m.group(1) if base_m else ""
    w = parent_widths.get(base, 1)

    # 父模块的 **input 端口**：外部驱动 -> 送进原语 => 原语侧是 input。
    if base and base in parent_inputs:
        return "input", f"parent input port '{base}' feeds this port", w
    # 父模块的 **output 端口**：原语产出 -> 父模块送出 => 原语侧是 output。
    if base and base in (parent_outputs or set()):
        return "output", f"drives parent output port '{base}'", w
    if e.startswith("{"):
        return "inout", "connected to a concatenation; direction unknown", w

    # **内部信号的用法反推方向**（显著减少 inout 比例）。
    # 若该信号在父模块里被当作「被驱动的东西」（assign/always 的左侧、
    # always 的敏感列表、另一个例化的输入），说明它是 wire 且由**本原语**
    # 驱动 -> 原语该端口是 output。
    # 若被当作「源」（assign 右侧、if 条件、另一个例化的输出目标），
    # 说明数据流向原语 -> input。
    if base:
        use = (parent_usage or {}).get(base)
        if use == "sink":
            return "output", (
                f"internal signal '{base}' is only consumed elsewhere "
                f"(assign RHS / condition), so this primitive drives it"), w
        if use == "source":
            return "input", (
                f"internal signal '{base}' is assigned elsewhere "
                f"(assign LHS / always target), so it feeds this primitive"), w

    return "inout", (
        f"connected to internal signal '{base or e[:20]}'; direction cannot be "
        f"determined from the instantiation alone"), w


def stubs_from_vhdl_entities(
    entities: List[Dict[str, Any]],
) -> Dict[str, StubModule]:
    """用 VHDL entity **声明**直接生成黑盒桩（比从例化处反推更可靠）。

    ## 为什么这条路径比反推好

    `infer_stubs` 是**从例化处反推**端口方向：`.clk(clk)` 里 `clk` 是父模块的
    input -> 猜原语的 `clk` 也是 input。这套启发式对厂商原语（源码完全没有）
    是唯一办法，但它**会猜错**：

      * 父模块里 `sig` 是 inout —— 反推出来是 inout，而真实 IP 可能是 output；
      * 端口名与父模块信号名无关（`.CLKOUT0(clk_100m)` 猜得到方向，但猜不到
        它其实是 `output` 的时钟，而非 `input`）；
      * 位宽只能从连接信号的声明猜，信号是拼接/常量时完全猜不出。

    而 **VHDL entity 声明是权威事实**：`dout : out std_logic_vector(31 downto 0)`
    直接给出方向和位宽，不需要猜。所以只要 entity 在仓库里（闭包已能找到它），
    就应该走这条路径，而不是退化成反推。

    ## 什么时候用

    调用方在 `resolve_deps(stub_unresolved=True)` 里发现某个"未定义"模块
    其实是 VHDL entity 时（`index_repo` 的 `vhdl_entities` 里有它），应该用它
    的声明生成桩。注意：**VHDL entity 在仓库里就不算未定义**，所以严格来说
    这条路径用于两种情况：
      1. 用户要求"只留一个空壳"（不想把整个 VHDL 源码带进沙箱 —— 加密 IP
         常见：源码是加密的，仿真器需要厂商 license）；
      2. VHDL 文件因为工具链限制不参与编译（例如必须用 Verilator 的流程）。

    返回 {entity 名: StubModule}，与 `render_stub_files` 的输入完全兼容。
    """
    out: Dict[str, StubModule] = {}
    for ent in entities or []:
        name = ent.get("entity_name") or ""
        if not name or not re.match(r"^[A-Za-z_][A-Za-z0-9_$]*$", name):
            continue
        stub = StubModule(name=name, source=ent.get("file") or "",
                          provenance="vhdl_entity")
        for prt in ent.get("ports") or []:
            pname = prt.get("name") or ""
            if not pname or not re.match(r"^[A-Za-z_][A-Za-z0-9_$]*$", pname):
                continue
            stub.ports.append(StubPort(
                name=pname,
                direction=prt.get("direction") or "input",
                width=int(prt.get("width") or 0),
            ))
        # 位宽未知的端口要告警：0 会渲染成 `'0`（SV 无尺寸字面量），
        # 能编译但位宽由上下文决定 —— 若上下文也给不出，编译器会报错。
        _unknown = [p.name for p in stub.ports if p.width <= 0]
        if _unknown:
            stub.warnings.append(
                f"VHDL entity '{name}': width unknown for port(s) "
                f"{_unknown} (generic has no default or type is not a plain "
                f"vector); stub renders them as unsized `'0`")
        if not ent.get("has_architecture", True):
            stub.warnings.append(
                f"VHDL entity '{name}' has no architecture in the repo; "
                f"the stub is the only implementation available")
        out[name] = stub
    return out


def render_stub_files(stubs: Dict[str, StubModule]) -> Dict[str, str]:
    """{文件名: 内容}。一个模块一个文件，便于调用方按需拷贝。"""
    return {f"{name}_stub.sv": stub.to_verilog() for name, stub in stubs.items()}

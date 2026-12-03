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
from typing import Dict, List, Optional, Set, Tuple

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
    warnings: List[str] = field(default_factory=list)

    def to_verilog(self) -> str:
        """渲染成可编译的空壳模块。"""
        body: List[str] = [STUB_BANNER.format(module=self.name, source=self.source)]
        port_names = ", ".join(p.name for p in self.ports)
        body.append(f"module {self.name} ({port_names});")
        for prm in self.parameters:
            body.append(f"  parameter {prm} = 0;")
        if self.parameters:
            body.append("")
        for p in self.ports:
            rng = f" [{p.width - 1}:0]" if p.width > 1 else ""
            body.append(f"  {p.direction}{rng} {p.name};  // {p.reason}")
        # output 显式驱动 0：避免 SIM 里 X 传播放大成"到处都是 X"的噪声，
        # 同时让"这个桩没有真实行为"一眼可见（全 0 比 X 更容易识别为桩）。
        outputs = [p for p in self.ports if p.direction == "output" and p.width > 1]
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


def _signal_width(name: str, widths: Dict[str, int]) -> Optional[int]:
    """查某个信号名的位宽（支持 `bus[3:0]` 与 `bus` 两种写法）。"""
    base = name.strip()
    # 位选/部分选择：`bus[3:0]` / `bus[0]` —— 取基础名再查
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_$]*)", base)
    if m:
        base = m.group(1)
    return widths.get(base)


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
            for rel, txt in sources.items():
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


def render_stub_files(stubs: Dict[str, StubModule]) -> Dict[str, str]:
    """{文件名: 内容}。一个模块一个文件，便于调用方按需拷贝。"""
    return {f"{name}_stub.sv": stub.to_verilog() for name, stub in stubs.items()}

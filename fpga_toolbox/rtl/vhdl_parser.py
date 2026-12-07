"""VHDL entity 的最小可靠解析：只为「依赖闭包」与「厂商黑盒」服务。

## 为什么需要这个模块（用户审计第 3 条）

真实 FPGA 工程里，IP 常以 **VHDL** 交付（Xilinx/Intel 的老 IP、第三方
编码器、军工件）。而本工具链此前**完全忽略 `.vhd`**：

* `RTL_EXTS = {".v", ".sv", ".vh", ".svh"}` —— 扫描时 `.vhd` 直接被跳过，
  `total_rtl_files` 只数 Verilog，用户以为仓库里只有 1 个文件；
* Verilog 顶层例化 VHDL entity 时，dependency closure 报
  `W102 Instantiation of module 'fifo_ctrl' has no definition in this repo`，
  `closure_is_complete=False`。**但那个 entity 就在 `fifo_ctrl.vhd` 里**，
  是完整合法的依赖。用户被引向"去补一个不存在的文件"这条错路。

## 设计边界（刻意保守）

这不是一个完整的 VHDL 前端，只做**依赖闭包需要的那点事**：

1. `entity <name> is ... end entity;` —— 拿到 entity 名，让闭包认得它；
2. `generic (...)` / `port (...)` —— 拿到名字、方向、位宽，供
   `vendor_stub.infer_stubs` 生成**端口形状正确**的黑盒桩；
3. `architecture <arch> of <entity>` —— 确认 entity 真的被实现了（只有
   entity 没有 architecture 的话，仿真时会报 "no architecture"）。

**不做的**：signal 赋值、process、component 例化、package/function、
generic map 的实际值求值。解析不出来就**明确降级**（返回空 port 列表 +
`warnings`），绝不猜 —— 猜错的端口方向会让生成的桩与真实 IP 冲突。

## 位宽解析的坑

VHDL 位宽写法与 Verilog 完全不同，且**依赖 generic 值**：

    port (din : in std_logic_vector(WIDTH-1 downto 0));
    generic (WIDTH : integer := 32);

这里 `WIDTH-1 downto 0` 的真实宽度是 32，但文本里只有 `WIDTH`。所以：
1. 先收集 `generic` 的默认值（`WIDTH : integer := 32`）；
2. 解析 `port` 时用这些默认值代入 `resolve_width` 的表达式求值；
3. 求不出（generic 无默认值 / 表达式含函数调用）就返回 0（未知位宽），
   由调用方用 SV 的 `'0` 兜底 —— 这与 `extract_interfaces` 对
   typedef 端口位宽未知时的处理口径一致。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..core.lexer import eval_int_expr

#: 我们会扫描的 VHDL 扩展名。`.vho` 是综合后网表（仍是 VHDL 语法），
#: `.vht`/`.vhdl` 也常见。全部按小写比较。
VHDL_EXTS = {".vhd", ".vhdl", ".vho", ".vht"}

#: `entity <name> is`（允许 `entity work.foo is`、`entity foo is`）
_ENTITY_RE = re.compile(
    r"\bentity\s+(?:\w+\.)?(\w+)\s+is\b", re.IGNORECASE)

#: `end entity` / `end foo;` / `end;` —— 用于截取 entity 体的结束位置
_END_ENTITY_RE = re.compile(r"\bend\s+(?:entity\b\s*)?(?:\w+\s*)?;", re.IGNORECASE)

#: `architecture <arch> of <entity> is`，用于确认有实现
_ARCH_RE = re.compile(
    r"\barchitecture\s+(\w+)\s+of\s+(\w+)\s+is\b", re.IGNORECASE)

#: `generic (...)` / `port (...)` 的起始
_GENERIC_RE = re.compile(r"\bgeneric\s*\(", re.IGNORECASE)
_PORT_RE = re.compile(r"\bport\s*\(", re.IGNORECASE)

#: VHDL 端口方向
_DIR_MAP = {
    "in": "input",
    "out": "output",
    "inout": "inout",
    "buffer": "output",
    "linkage": "inout",
}


@dataclass
class VhdlPort:
    """一个 VHDL 端口。`width=0` 表示无法静态确定（由调用方兜底）。"""

    name: str
    direction: str          # input / output / inout
    vhdl_type: str          # 原始类型文本，如 "std_logic_vector(WIDTH-1 downto 0)"
    width: int = 0          # 0 = 未知

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "direction": self.direction,
                "vhdl_type": self.vhdl_type, "width": self.width}


@dataclass
class VhdlEntity:
    """一个 VHDL entity 的解析结果。"""

    name: str
    file: str = ""
    generics: Dict[str, Any] = field(default_factory=dict)
    ports: List[VhdlPort] = field(default_factory=list)
    architectures: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def has_architecture(self) -> bool:
        """只有 entity 没有 architecture 时，仿真会报 "no architecture"。"""
        return bool(self.architectures)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "entity_name": self.name,
            "file": self.file,
            "generics": dict(self.generics),
            "ports": [p.as_dict() for p in self.ports],
            "architectures": list(self.architectures),
            "has_architecture": self.has_architecture,
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# 括号内文本提取（VHDL 的 generic/port 括号可以含嵌套括号与换行）
# ---------------------------------------------------------------------------
def _balanced_paren(text: str, open_idx: int) -> Tuple[str, int]:
    """从 `text[open_idx]`（必须是 `(`）起取出**配对**的括号内文本。

    返回 (括号内文本, 右括号之后的下标)。未配对时返回 ("", len(text))。

    不能简单用 `text.index(")")`：位宽表达式常带嵌套括号，如
    `std_logic_vector((WIDTH/8)-1 downto 0)`，第一个 `)` 不是 port 表的
    结束。VHDL 注释 `-- ...` 里的括号也要跳过，否则会被当成结构括号。
    """
    if open_idx >= len(text) or text[open_idx] != "(":
        return "", len(text)
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        # 行注释：跳到行尾（VHDL 只有 `--`，没有块注释）
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1:i], i + 1
        i += 1
    return "", n


def _strip_vhdl_comments(text: str) -> str:
    """去掉 `--` 到行尾的注释，保留换行（便于按行定位）。

    必须去注释，否则注释掉的旧端口（`-- port (old : in std_logic);`）
    会被当成真实端口 —— 真实工程里这种"注释掉的端口"极其常见。
    """
    out_lines: List[str] = []
    for line in text.splitlines():
        idx = line.find("--")
        out_lines.append(line if idx < 0 else line[:idx])
    return "\n".join(out_lines)


# ---------------------------------------------------------------------------
# 位宽解析
# ---------------------------------------------------------------------------
def vhdl_type_width(vhdl_type: str, generics: Dict[str, Any]) -> int:
    """把 VHDL 类型文本换算成位宽；无法确定时返回 0。

    支持的形态（覆盖真实工程的绝大多数写法）：

    | VHDL 类型 | 位宽 |
    |---|---|
    | `std_logic` / `bit` / `std_ulogic` | 1 |
    | `std_logic_vector(7 downto 0)` | 8 |
    | `std_logic_vector(WIDTH-1 downto 0)` + `generic(WIDTH:=32)` | 32 |
    | `std_logic_vector(width-1 downto 0)`（**小写**，VHDL 不区分大小写） | 32 |
    | `unsigned(...)` / `signed(...)` | 同 vector |
    | `integer` | 32（VHDL integer 至少 32 位，仿真器实现如此） |
    | `std_logic_vector(0 to 7)` | 8（ascending range 也要认） |

    求不出就返回 0 —— **不猜**。猜错的位宽会生成端口形状错误的黑盒桩，
    在例化处报位宽不匹配，比"未知位宽"更难排查。
    """
    t = (vhdl_type or "").strip().lower()
    if not t:
        return 0

    # 标量类型
    if t in {"std_logic", "std_ulogic", "bit", "std_logic_vector_scalar"}:
        return 1
    if t in {"integer", "natural", "positive"}:
        # VHDL integer 的仿真实现至少 32 位（IEEE 1076 规定范围下界）
        return 32

    # vector 族：取括号内的 range
    m = re.search(r"(?:std_logic_vector|std_ulogic_vector|unsigned|signed|bit_vector)"
                  r"\s*\((.*)\)\s*$", t, re.DOTALL)
    if not m:
        return 0
    rng = m.group(1).strip()

    # `a downto b` 或 `a to b`
    rm = re.match(r"(.+?)\s+(downto|to)\s+(.+)$", rng, re.DOTALL)
    if not rm:
        # `std_logic_vector(31 downto 0)` 之外的形态（如只写 WIDTH 表示
        # 0..WIDTH-1？不，VHDL 不允许）——无法确定
        return 0
    hi_expr, _kind, lo_expr = rm.group(1).strip(), rm.group(2), rm.group(3).strip()
    hi = _eval_vhdl_int(hi_expr, generics)
    lo = _eval_vhdl_int(lo_expr, generics)
    if hi is None or lo is None:
        return 0
    width = abs(hi - lo) + 1
    return width if 0 < width <= 65536 else 0


#: 表达式求值白名单：只允许数字、已知 generic 名、`+ - * / ( )` 与空格
_VHDL_EXPR_OK_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$|^[0-9A-Za-z_+\-*/() \t]+$")


def _eval_vhdl_int(expr: str, generics: Dict[str, Any]) -> Optional[int]:
    """把 VHDL 整型表达式求值。求不出返回 None（**绝不猜**）。

    安全口径与 `sv_iface_expand.resolve_width` 一致：白名单算术 + 空内建
    求值。VHDL 表达式里允许 `WIDTH-1`、`(WIDTH/8)-1`、字面量 `31`，不允许
    任何属性/函数调用（`foo'length`、`to_integer(...)`）—— 那些求不出就
    返回 None，由调用方用未知位宽兜底。
    """
    e = (expr or "").strip()
    if not e:
        return None
    # 去掉 VHDL 的类型限定/属性后缀，这些不是纯算术（求不出）
    if "'" in e or "." in e:
        return None
    if not _VHDL_EXPR_OK_RE.match(e):
        return None
    # 标识符全部替换成实际 generic 值；有任何一个未知就放弃
    def _sub(mo: re.Match) -> str:
        word = mo.group(0)
        if word.isdigit():
            return word
        # 同样按**小写**查（VHDL 不区分大小写；见 _parse_generics 的说明）
        key = word.lower()
        if key not in generics:
            raise ValueError(word)
        val = generics[key]
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError(word)
        return str(val)

    try:
        py = re.sub(r"[A-Za-z_][A-Za-z0-9_]*|\d+", _sub, e)
    except ValueError:
        return None
    # **用 lexer 的 AST 走查求值器，不再用 eval**。旧实现白名单字符集含 `*`，
    # 于是 `**` 能通过 —— 对抗性或畸形的范围表达式 `(9**9**9 downto 0)` 会让
    # `eval` 挂死进程并耗尽内存（CPU/内存 DoS）。`eval_int_expr` 走 `ast.parse`
    # + 白名单 BinOp（`_SAFE_BINOPS` **不含 Pow**），`9**9**9` 直接返回 None，
    # 零风险。标识符已全部替换成 generic 值，故 params 传空 dict。
    val = eval_int_expr(py, {})
    if val is None:
        return None
    if isinstance(val, float):
        return int(val) if val == int(val) else None
    if isinstance(val, int):
        return val
    return None


# ---------------------------------------------------------------------------
# generic 解析
# ---------------------------------------------------------------------------
def _parse_generics(body: str) -> Dict[str, Any]:
    """解析 `generic (...)` 体里的 `NAME : integer := 32` 默认值。

    只收**有字面量默认值**的整型 generic。没有默认值或默认值是表达式的
    一律跳过（后续位宽求值会因此返回 None，由未知位宽兜底）。
    """
    out: Dict[str, Any] = {}
    # 按 `;` 分段（generic 表以分号分隔），但跳过括号内的分号
    for part in _split_top_level(body):
        m = re.match(
            r"\s*(\w+)\s*:\s*(?:integer|natural|positive|std_logic_vector)?"
            r"\s*(?:\([^)]*\))?\s*:?=\s*([0-9]+)\s*$", part.strip(), re.IGNORECASE)
        if m:
            # **VHDL 标识符不区分大小写**：`generic (WIDTH : integer := 32)`
            # 与 `din : in std_logic_vector(width-1 downto 0)` 指的是**同一个**
            # generic。若按大小写敏感存键，端口位宽求值必然查不到 -> 一律
            # 降级成"未知位宽"（实测：`din`/`dout` 明明有 generic 默认值，
            # 却都解析成 width=0）。所以统一用小写键。
            out[m.group(1).lower()] = int(m.group(2))
    return out


def _split_top_level(body: str) -> List[str]:
    """按顶层 `;` 切分（括号/注释内的分号不算）。"""
    parts: List[str] = []
    depth = 0
    cur: List[str] = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch == "-" and i + 1 < n and body[i + 1] == "-":
            j = body.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == ";" and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur))
    return parts


# ---------------------------------------------------------------------------
# port 解析
# ---------------------------------------------------------------------------
def _parse_ports(body: str, generics: Dict[str, Any]) -> List[VhdlPort]:
    """解析 `port (...)` 体。

    VHDL 允许一行声明多个同类型端口：

        port (
          clk, rst_n : in  std_logic;
          din        : in  std_logic_vector(31 downto 0);
          dout       : out std_logic_vector(31 downto 0)
        );

    `clk, rst_n` 是**两个**端口。把逗号左边当成一个名字会漏掉一个，
    生成的桩就会缺端口 -> 例化处 PINNOTFOUND。
    """
    ports: List[VhdlPort] = []
    for part in _split_top_level(body):
        stmt = part.strip()
        if not stmt:
            continue
        m = re.match(r"(.+?)\s*:\s*(\w+)\s+(.+)$", stmt, re.DOTALL)
        if not m:
            continue
        names_raw, dir_raw, type_raw = m.group(1), m.group(2).lower(), m.group(3).strip()
        direction = _DIR_MAP.get(dir_raw)
        if direction is None:
            # 未知方向（`signal` 混进来等）：跳过并留给调用方去告警
            continue
        width = vhdl_type_width(type_raw, generics)
        for nm in names_raw.split(","):
            name = nm.strip()
            if not name or not re.match(r"^\w+$", name):
                continue
            ports.append(VhdlPort(name=name, direction=direction,
                                  vhdl_type=type_raw, width=width))
    return ports


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def parse_vhdl_file(path: Any) -> List[VhdlEntity]:
    """解析一个 VHDL 文件里**所有** entity（一个文件可以有多条）。

    这是模块级入口，与 `parse_sv_file` 对称：调用方不必关心内部细节。
    解析失败（文件读不了 / 语法完全不是 VHDL）返回空列表，**不抛异常**
    —— 索引整个仓库时不该因为一个坏文件而整体失败。
    """
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    try:
        return parse_vhdl_text(raw, file=str(p))
    except Exception:  # noqa: BLE001 - 解析器绝不能让索引崩掉
        return []


def parse_vhdl_text(text: str, file: str = "") -> List[VhdlEntity]:
    """从 VHDL 源码文本解析全部 entity。

    实现走的是「按 entity 边界切块」而不是完整语法分析：找到每个
    `entity <name> is`，再截到对应的 `end ...;`，块内单独找 generic/port。
    这样天然支持一个文件里多个 entity 的写法（旧的 IP 代码常见）。
    """
    src = _strip_vhdl_comments(text)

    # 先收集所有 architecture 名，用于给 entity 标注"有没有实现"
    arch_by_entity: Dict[str, List[str]] = {}
    for m in _ARCH_RE.finditer(src):
        arch_by_entity.setdefault(m.group(2), []).append(m.group(1))

    out: List[VhdlEntity] = []
    for m in _ENTITY_RE.finditer(src):
        name = m.group(1)
        # 截取 entity 体：从 `is` 之后到 `end entity`（或到文件尾）
        body_start = m.end()
        em = _END_ENTITY_RE.search(src, body_start)
        body = src[body_start:em.end()] if em else src[body_start:]

        ent = VhdlEntity(name=name, file=file)
        ent.architectures = arch_by_entity.get(name, [])

        gm = _GENERIC_RE.search(body)
        if gm:
            gbody, _g_end = _balanced_paren(body, gm.end() - 1)
            ent.generics = _parse_generics(gbody)

        pm = _PORT_RE.search(body)
        if pm:
            pbody, _p_end = _balanced_paren(body, pm.end() - 1)
            ent.ports = _parse_ports(pbody, ent.generics)
            if not ent.ports and pbody.strip():
                ent.warnings.append(
                    f"entity '{name}': `port (...)` 存在但一个端口都没解析出来"
                    f"（VHDL 写法超出最小解析器能力）；生成的桩会缺端口")
        elif "port" in body.lower():
            # 有 port 关键字但没有括号：可能是 `port(...)` 跨行断裂
            ent.warnings.append(
                f"entity '{name}': 检测到 port 关键字但无法定位端口表括号")

        if not ent.architectures:
            ent.warnings.append(
                f"entity '{name}' 只有声明没有 architecture："
                f"真实的 VHDL 实现缺失，仿真会报 'no architecture'")
        out.append(ent)
    return out


def vhdl_ports_as_verilog(ent: VhdlEntity) -> List[Dict[str, Any]]:
    """把 VHDL entity 端口转成与 `parse_sv_file` 对齐的形状。

    供 `vendor_stub.infer_stubs` 直接消费（它期望的端口形态是
    `{name, direction, width}`）。位宽未知时给 0，与 SV 解析器的口径一致。
    """
    return [{"name": p.name, "direction": p.direction, "width": p.width}
            for p in ent.ports]

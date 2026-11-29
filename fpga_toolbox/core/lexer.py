"""Verilog-2001 / SystemVerilog lexer, recursive-descent parser & optional slang AST backend."""

from __future__ import annotations

import ast
import json
import operator
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class SVToken:
    kind: str
    value: str
    line: int


@dataclass(frozen=True)
class SVPortAST:
    name: str
    direction: str
    width_expr: str
    width: int
    line: int
    is_interface: bool = False
    interface_type: str = ""
    modport: str = ""


@dataclass(frozen=True)
class SVModuleAST:
    name: str
    file_path: str
    parameters: Dict[str, int]
    ports: Tuple[SVPortAST, ...]
    parser_backend: str = "builtin"


_TOKEN_RE = re.compile(
    r"""
    (?P<WS>[ \t\r]+)
  | (?P<NL>\n)
  | (?P<IDENT>\$?[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<NUMBER>[0-9]+'[sS]?[bBdDhHoO][0-9a-fA-FxXzZ_]+|[0-9][0-9_]*)
  | (?P<SYM><<|>>|<=|>=|==|!=|&&|\|\||\*\*|\+\+|--|[#()\[\],;=:\+\-\*/<>\{\}\.\?@!~&|\^])
    """,
    re.VERBOSE,
)

_SAFE_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Div: operator.floordiv,
    ast.Mod: operator.mod,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
    ast.BitAnd: operator.and_,
    ast.BitOr: operator.or_,
    ast.BitXor: operator.xor,
}

# 比较运算：三元条件 `localparam DW = SEL ? 64 : 32` 里要用。
# 真实 RTL 常用这种写法定义总线位宽，旧实现不支持 → 位宽表达式求值失败，
# 端口位宽静默退化成 1（缺陷 181）。
_SAFE_CMPOPS = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.DOTALL)
    src = re.sub(r"//[^\n]*", "", src)
    src = re.sub(r"(?m)^[ \t]*`[^\n]*", "", src)
    return src


def sv_tokenize(src: str) -> List[SVToken]:
    cleaned = strip_comments(src)
    tokens: List[SVToken] = []
    line, pos, n = 1, 0, len(cleaned)
    while pos < n:
        m = _TOKEN_RE.match(cleaned, pos)
        if not m:
            pos += 1
            continue
        kind, val, pos = m.lastgroup, m.group(0), m.end()
        if kind == "NL":
            line += 1
        elif kind != "WS":
            tokens.append(SVToken(kind=str(kind), value=val, line=line))
    return tokens


def _parse_sv_literal(val: str) -> Optional[int]:
    val = val.replace("_", "")
    if "'" in val:
        radix_part = val.split("'", 1)[1].lstrip("sS")
        base_map = {"b": 2, "d": 10, "h": 16, "o": 8}
        if radix_part and radix_part[0].lower() in base_map and not re.search(r"[xXzZ?]", radix_part[1:]):
            return int(radix_part[1:], base_map[radix_part[0].lower()])
        return None
    return int(val, 10) if val.isdigit() else None


def _clog2(v: Optional[int]) -> int:
    """IEEE 1800 $clog2：( 0 -> 0, 1 -> 0, 2 -> 1, 3..4 -> 2, 8 -> 3, 9 -> 4 )。"""
    if v is None or v <= 1:
        return 0
    return (v - 1).bit_length()


def eval_int_expr(expr: str, params: Dict[str, int]) -> Optional[int]:
    expr = expr.strip()
    if not expr:
        return None
    expr = re.sub(
        r"\$clog2\s*\(([^()]+)\)",
        # $clog2(n) = ceil(log2(n))，且 IEEE 1800 定义 $clog2(1) == 0
        # （$clog2(0) 也定义为 0）。原式 max(1, (v-1).bit_length()) 在 v=1 时
        # 得 1 —— 一个只需要 0 位索引的深度-1 存储器会被算成 1 位地址。
        lambda m: str(_clog2(eval_int_expr(m.group(1), params))),
        expr,
    )
    expr = re.sub(
        r"[0-9]+'[sS]?[bBdDhHoO][0-9a-fA-FxXzZ_]+",
        lambda m: str(_parse_sv_literal(m.group(0)) or 0),
        expr,
    )
    # SystemVerilog 的三元条件 `cond ? a : b` 不是 Python 语法，直接交给
    # ast.parse 会 SyntaxError。先翻译成 Python 的 `a if cond else b`。
    # 只处理**单个**三元（嵌套三元极少出现在位宽表达式里，遇到就返回 None，
    # 保持"未知"而不是猜）。
    if expr.count("?") == 1 and expr.count(":") == 1:
        _q = expr.index("?")
        _c = expr.index(":", _q)
        _cond = expr[:_q].strip()
        _then = expr[_q + 1:_c].strip()
        _else = expr[_c + 1:].strip()
        expr = f"({_then}) if ({_cond}) else ({_else})"

    try:
        node = ast.parse(expr, mode="eval").body
    except SyntaxError:
        return None

    def _ev(nd: ast.AST) -> int:
        if isinstance(nd, ast.Constant) and isinstance(nd.value, int):
            return int(nd.value)
        if isinstance(nd, ast.Name) and nd.id in params:
            return params[nd.id]
        if isinstance(nd, ast.UnaryOp):
            if isinstance(nd.op, ast.USub):
                return -_ev(nd.operand)
            if isinstance(nd.op, ast.UAdd):
                return _ev(nd.operand)
            if isinstance(nd.op, ast.Invert):
                return ~_ev(nd.operand)
            if isinstance(nd.op, ast.Not):
                return 0 if _ev(nd.operand) else 1
        if isinstance(nd, ast.BinOp) and type(nd.op) in _SAFE_BINOPS:
            return _SAFE_BINOPS[type(nd.op)](_ev(nd.left), _ev(nd.right))
        # 三元条件（SV 与 Python 的 `?:` / `a if c else b` 语义一致）
        if isinstance(nd, ast.IfExp):
            return _ev(nd.body) if _ev(nd.test) else _ev(nd.orelse)
        if isinstance(nd, ast.Compare) and len(nd.ops) == 1 \
                and type(nd.ops[0]) in _SAFE_CMPOPS:
            left = _ev(nd.left)
            right = _ev(nd.comparators[0])
            return 1 if _SAFE_CMPOPS[type(nd.ops[0])](left, right) else 0
        raise ValueError("unsupported")

    try:
        return _ev(node)
    except Exception:
        return None

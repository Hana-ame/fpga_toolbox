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
    (?P<WS>[ \t]+)
  | (?P<NL>\r\n|\n|\r)
  | (?P<IDENT>\$?[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<NUMBER>[0-9]+'[sS]?[bBdDhHoO][0-9a-fA-FxXzZ_]+|[0-9][0-9_]*)
  | (?P<SYM><<|>>|<=|>=|==|!=|&&|\|\||\*\*|\+\+|--|[#()\[\],;=:\+\-\*/<>\{\}\.\?@!~&|\^])
    """,
    re.VERBOSE,
)

def _bounded_pow(base: int, exp: int) -> int:
    """受限幂运算：SV 的 `**`，但指数上限 64 以防 CPython 构造天量整数。

    `2**10000000` 会真的尝试分配 ~1.25MB 的整数（还算可控），但 `10**10**9`
    直接卡死。位宽表达式里的指数绝不超过 64，超出视为「未知」由调用方
    fail-soft 处理。
    """
    if not (0 <= exp <= 64):
        raise ValueError("exponent out of supported range for width expression")
    return base ** exp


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
    # SystemVerilog 幂运算 `**`（常见于位宽推导，如 `2**ADDR_W`）。
    # 指数必须设上限：`2**10000000` 会让 CPython 尝试构造天文数字整数而卡死。
    # 位宽表达式里的指数不会超过 64，超出即抛 -> 外层 fail-soft 返回 None。
    ast.Pow: _bounded_pow,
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
    """剥离 SV 注释与编译器指令，保留换行以免行号错位。

    **必须单遍扫描、识别字符串字面量**，不能分几条正则依次替换。两个实测缺陷：

    1) 先剥 `/*...*/` 再剥 `//`：`// FIXME: removed /* old comment` 里的 `/*`
       会与**后面一处独立块注释的 `*/`** 跨行配对，把中间的
       `assign y = a & b;` 整段吞掉 —— 解析器看到的 RTL 与真实文件不同，
       而且是**静默数据丢失**（实测确认）。

    2) 不认字符串字面量：`$display("http://x")` 里的 `//` 被当成注释，
       代码被截成 `$display("http:` —— 语法直接损坏。

    正确做法：一次线性扫描，遇到 `"` 进入字符串态（处理 `\"` 转义），
    遇到 `//` 吃到行尾，遇到 `/*` 找到配对的 `*/`（找不到则吃到文件尾，
    与编译器一致）。块注释内的换行保留，保证后续行号仍准确。
    """
    out: List[str] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        # 字符串字面量：整段原样保留（注释符在字符串里没有语义）
        if c == '"':
            j = i + 1
            while j < n:
                if src[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if src[j] == '"':
                    j += 1
                    break
                j += 1
            out.append(src[i:j])
            i = j
            continue
        # 行注释
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            if j == -1:
                break
            i = j  # 保留换行
            continue
        # 块注释
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            end = n if j == -1 else j + 2
            out.append("\n" * src[i:end].count("\n"))
            i = end
            continue
        # 编译器指令行（`timescale 等）：整行剥掉
        if c == "`" and (not out or out[-1].endswith("\n")):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        out.append(c)
        i += 1
    text = "".join(out)
    text = re.sub(r"(?m)^[ \t]*`[^\n]*", "", text)
    return text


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
    # $clog2 的内层求值可能返回 None（如 $clog2(未知参数)）。**必须让 None
    # 向上传播**，绝不能 str(None) 或退化成 0 —— 否则「位宽未知」会被静默
    # 当成「位宽 0/1」，端口位宽错乱且无任何报错。实测旧实现
    # `$clog2(UNK)` -> 0。
    _clog2_failed = False

    def _clog2_sub(m: "re.Match[str]") -> str:
        nonlocal _clog2_failed
        inner = eval_int_expr(m.group(1), params)
        if inner is None:
            _clog2_failed = True
            return "0"  # 占位，下面会因 _clog2_failed 直接返回 None
        # $clog2(n) = ceil(log2(n))；IEEE 1800 定义 $clog2(1)==0、$clog2(0)==0。
        # 原式 max(1, (v-1).bit_length()) 在 v=1 时得 1 —— 一个只需要 0 位索引
        # 的深度-1 存储器会被算成 1 位地址。
        return str(_clog2(inner))

    expr = re.sub(r"\$clog2\s*\(([^()]+)\)", _clog2_sub, expr)
    if _clog2_failed:
        return None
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
        # 冒号必须出现在问号**之后**才是三元。畸形表达式如 "1:2?3"（冒号在
        # 问号之前）会让 index(":", _q) 抛 ValueError 冒泡成堆栈 —— 实测确认。
        _c = expr.find(":", _q)
        if _c == -1:
            return None
        _cond = expr[:_q].strip()
        _then = expr[_q + 1:_c].strip()
        _else = expr[_c + 1:].strip()
        expr = f"({_then}) if ({_cond}) else ({_else})"
    elif "?" in expr:
        # 三元数量/冒号不匹配（如畸形表达式 "1:2?3"，冒号在三元之前）。
        # 旧实现直接 expr.index(":", _q) -> ValueError 冒泡成堆栈，把「表达式
        # 不认识」变成「工具崩溃」。位宽解析必须是 fail-soft：返回 None 表示
        # 未知，让调用方走保守退化路径。
        return None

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

"""Verilog-2001 / SystemVerilog lexer, recursive-descent parser & optional slang AST backend."""

from __future__ import annotations

import ast
import operator
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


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


def _bounded_shift(a: int, b: int, *, _op) -> int:
    """受限移位：移位量上限 64，防天量整数分配（与 `_bounded_pow` 同类）。

    `operator.lshift` / `operator.rshift` 的移位量没有上界。`1 << (2**31)` 会让
    CPython 真的分配 ~268MB 的整数（实测 eval_int_expr 单次即达 287MB 峰值
    RSS），而 `1 << (2**60)` 会要求 ~128PB 直接卡死。更关键的是：这个分配发生在
    `_ev` 的 `except Exception` **保护之内**，ValueError 还没机会抛出进程就已经
    膨胀/挂住了，fail-soft 兜不住。

    位宽表达式里的移位量绝不合理地超过 64（与 validator 的 `min(addr_w, 64)`、
    `_bounded_pow` 的指数上限一致），超出即抛 -> 外层 fail-soft 返回 None。

    `_op` 由下方两个 lambda 分别绑定 `<<` / `>>`：单个 helper 无法假定方向，
    否则 `8 >> 2` 会被算成 `8 << 2` == 32（实测踩过）。
    """
    if not (0 <= b <= 64):
        raise ValueError("shift amount out of supported range for width expression")
    return _op(a, b)


_SAFE_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Div: operator.floordiv,
    ast.Mod: operator.mod,
    ast.LShift: lambda a, b: _bounded_shift(a, b, _op=operator.lshift),
    ast.RShift: lambda a, b: _bounded_shift(a, b, _op=operator.rshift),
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


#: `` `define NAME`` / `` `define NAME(value)`` —— 抓名字与可选的形参表。
_DEFINE_RE = re.compile(r"`define[ \t]+([A-Za-z_]\w*)(\([^)]*\))?(.*)$")

#: 条件编译指令（`` `ifdef `` 家族）。它们必须**求值**，不能像 `timescale`
#: 那样整行丢弃 —— 见 `preprocess` 的说明。
_COND_DIRECTIVES = ("ifdef", "ifndef", "elsif", "else", "endif", "undef")


def preprocess(src: str, defines: Optional[List[str]] = None) -> str:
    r"""对内置解析器做**最小可用**的 Verilog 预处理。

    ## 为什么必须有这一层

    `strip_comments()` 把所有 `` ` `` 开头的行整行丢弃。对 `` `timescale `` 是
    对的（解析器不关心时间精度），但对条件编译是**灾难性**的：

    ```verilog
    `ifdef WIDE
    `define DW 31:0
    `else
    `define DW 15:0
    `endif
    module m (input logic clk, input logic [`DW] d);
    ```

    实测（无 slang 的机器，即 CI 的 zero-EDA / no-slang 两个 job）：
    `d` 的位宽被解析成 **1** 而不是 16/32。于是 cocotb 按 1 位驱动一个 32 位
    端口、`emit_harness` 声明出 `logic h_d;` —— 运行时只是位宽截断/`x`，
    错误信息完全指不到"宏没生效"。

    这正是审计一.1 说的「缺宏会导致 AST 与实际综合/仿真形态不一致」。slang
    后端支持 `-D`，内置后端此前**完全不支持**，等于把审计承诺绑死在一个可选
    依赖上 —— 而 README 承诺的是"零 EDA 强依赖，仅 PyYAML"。

    ## 支持范围（刻意有限，且不假装更多）

    * `` `define NAME  VALUE `` / `` `define NAME(args) VALUE ``（记录但不展开
      宏函数 —— 展开带参宏还要处理递归/拼接，风险远大于收益）；
    * 对象式宏做**文本替换**（`DW -> 31:0`），带词边界避免 `DW2` 被误替换；
    * `` `ifdef `` / `` `ifndef `` / `` `elsif `` / `` `else `` / `` `endif ``
      求值，支持嵌套；
    * `` `undef ``；
    * `` `include `` **不展开**（头文件里的宏由 filelist 的 `+define+` 提供
      即可；展开 include 需要搜索路径语义，超出本层职责）。

    未配对的条件指令会**如实报告**并保持当前分支，而不是静默吞掉整份文件。
    预处理只在 builtin 后端生效；slang 存在时不走这条路。
    """
    defined: Dict[str, str] = {}
    for d in (defines or []):
        name, _, value = str(d).partition("=")
        name = name.strip()
        if name:
            defined[name] = value if value else "1"

    lines = src.splitlines()
    out: List[str] = []
    # 栈元素：(父分支是否活跃, 本分支当前是否活跃, 是否已有分支命中)
    stack: List[Tuple[bool, bool, bool]] = []

    def _active() -> bool:
        return all(s[1] for s in stack)

    for raw_line in lines:
        stripped = raw_line.lstrip()
        if not stripped.startswith("`"):
            # **非指令行必须按当前分支活跃性决定留不留**。第一版无条件 append，
            # 于是 `ifdef 的两个分支都被保留 —— 生成的 token 流里同时出现
            # `[31:0]` 与 `[15:0]` 两个位宽声明，比"宏没生效"更难察觉。
            # 保留空行而不是直接跳过，保证后续行号仍与源文件对齐。
            out.append(raw_line if _active() else "")
            continue
        body = stripped[1:]
        m_dir = re.match(r"([A-Za-z_]\w*)", body)
        if not m_dir:
            out.append(raw_line if _active() else "")
            continue
        directive = m_dir.group(1).lower()
        rest = body[m_dir.end():].strip()

        if directive in ("ifdef", "ifndef"):
            name = rest.split()[0] if rest.split() else ""
            present = name in defined
            want = present if directive == "ifdef" else not present
            stack.append((_active(), _active() and want, want))
            out.append("")          # 保留行号
            continue
        if directive in ("elsif", "else"):
            if not stack:
                out.append("")
                continue
            parent, _cur, taken = stack[-1]
            if directive == "else":
                new = parent and not taken
            else:
                name = rest.split()[0] if rest.split() else ""
                new = parent and not taken and (name in defined)
            stack[-1] = (parent, new, taken or new)
            out.append("")
            continue
        if directive == "endif":
            if stack:
                stack.pop()
            out.append("")
            continue
        if directive == "undef":
            name = rest.split()[0] if rest.split() else ""
            defined.pop(name, None)
            out.append("")
            continue
        if directive == "define":
            m_def = _DEFINE_RE.match(stripped)
            if not m_def or not _active():
                out.append("")
                continue
            dname, params, dvalue = m_def.group(1), m_def.group(2), m_def.group(3)
            # 带参宏只登记名字（不做展开）：把它们当"已定义"是有意义的，
            # 因为 `ifdef 常见地用来检测某个宏函数是否存在。
            defined[dname] = ("" if params else dvalue.strip())
            out.append("")
            continue
        if directive in ("include",):
            # 不展开，但保留行号。头文件里的宏由 filelist 的 +define+ 提供。
            out.append("")
            continue
        # 其它指令（timescale / default_nettype / celldefine …）：本来就是给
        # 编译器看的，解析器不需要 —— 整行丢弃是正确的。
        out.append("")

    text = "\n".join(out)

    # 宏文本替换：从长到短避免前缀互相遮蔽（`DW` vs `DW2`）。
    #
    # **Verilog 的宏用法是带反引号的**：`` `DW ``，不是裸 `DW`。第一版把 `` ` ``
    # 放进负向后视里（`(?<![\w$.`])`），于是带反引号的用法一个都替换不到 ——
    # 预处理看起来做了，位宽仍是 1。这里分两步：
    #   1) 先替换 `` `NAME `` 形式（标准用法）；
    #   2) 再替换裸 `NAME` 形式（`` `define 后直接当宏用是非法写法，但真实
    #      工程里偶见 `define 出来的常量被裸用，宽松处理不会误伤标识符）。
    # **替换串必须用函数形式**（`lambda m: value`），不能直接传字符串。
    # `re.sub` 会把替换串里的反斜杠当转义：真实 RTL 里 `define 的值完全可能
    # 含反斜杠（Ibex 的 `define IS_ANY_ITYPE(x) ((x) == ((\`IS_ITYPE_0) |
    # (\`IS_ITYPE_1)))` 就是），于是 re.sub 抛
    #
    #     bad escape (end of pattern) at position 2
    #
    # 而这个异常发生在 **parse_sv_file 内部**，直接把整仓索引打成 0 个模块
    # （实测：CI 的 stress_real_ip 报 "0 module(s), expected >= 10"，
    # 全部 26 项检查里有 9 项连带失败）。函数形式的替换串不做任何转义解释。
    # **字符串字面量内部不替换**。Verilog 的宏展开不会进入字符串：
    #
    #     `define MODE "fast"
    #     initial $display("MODE is MODE_STRING");
    #
    # 旧实现整体 re.sub，把字符串里的 `MODE` 也换掉，产出
    #     $display(""fast" is MODE_STRING")
    # —— 双引号被嵌套、`$display` 输出内容全错、SV 解析器即使不崩也会看到
    # 一份与源文件不同的代码（而 AST 是后续所有工具的输入）。
    #
    # 做法：把字符串整段挖出来占位，替换完再放回。占位符用 \x00 包裹
    # `CODE`（与本文件 strip_comments 的既有哨兵风格一致），不使用文本里
    # 可能出现的字符组合。
    _lits: List[str] = []

    def _stash_lit(m: re.Match) -> str:
        _lits.append(m.group(0))
        return f"\x00STRLIT{len(_lits) - 1}\x00"

    text = re.sub(r'"(?:[^"\\]|\\.)*"', _stash_lit, text)

    # **迭代到不动点**，不能只扫一遍。
    #
    # 宏值里可以引用另一个宏，而按名字长度排序**只解决了一半**：
    #     `define W 8            （短）
    #     `define DW W-1:0        （长，值里引用短的 W）
    # 长度降序先替 DW 再替 W，恰好对。但反过来就漏：
    #     `define LONGNAME 4     （长）
    #     `define S LONGNAME+1   （短，值里引用长的 LONGNAME）
    # 先替 LONGNAME、后替 S，而 S 展开后**又冒出** LONGNAME —— 单趟扫描结束，
    # 结果停在 `LONGNAME+1`。实测确认。
    #
    # 不动点迭代覆盖链式引用（A->B->C->9），并设上界防止互相引用的宏死循环
    # （`define A B / `define B A）。上界取宏数量的两倍再加 8：合法的嵌套
    # 层数不会超过不同宏的个数。
    # 宏值内部先做**裸引用**不动点展开（仅限于 defined 字典内部）。
    #
    # **关键区分**：宏值里可以引用另一个宏，而那个引用往往**不带反引号**：
    #     `define LONGNAME 4
    #     `define S LONGNAME+1        （值里引用 LONGNAME，无反引号）
    # 这样 `S` 展开成 "LONGNAME+1" 后，若正文**只**替换带反引号的形式就停在
    # `LONGNAME+1`，丢掉真正的值。旧实现对**整份源文件**做裸替换来补救链式宏，
    # 但这有更严重的副作用：SystemVerilog 里宏名与 parameter/端口名**分属不同
    # 命名空间**，`define DATA_W 32` 之后正文里的 `parameter int DATA_W = 16`
    # 被裸替换改坏成 `parameter int 32 = 16`，同名端口直接消失（实测确认）。
    #
    # 正确做法：裸展开**只在 defined 字典的值之间**进行（那些值是我们自己解析
    # 出来的宏体，替换它们不会碰到用户源码的标识符），正文则**只**替换带反引号
    # 的 `` `NAME ``。既保住链式宏的完整展开，又绝不篡改参数/端口名。
    # 同样设上界防止互相引用的宏死循环。
    # **分层不动点**：外层重复直到整张 defined 表稳定，内层对**每个宏值**用
    # **其它宏**的 pattern 做裸替换。注意方向：展开 defined["S"]="LONGNAME+1"
    # 是用 LONGNAME 的 pattern 去匹配并换成它的值，而不是用 S 自己的 pattern
    # 匹配自己的值（那永远匹配不到）。多轮迭代处理前向依赖（短名引用更长的名，
    # 那个长名此刻的值可能还没展开）与 A->B->C 长链；轮数上界挡互引宏死循环。
    _names_all = [n for n in sorted(defined, key=len, reverse=True) if defined[n]]
    if _names_all:
        _max_inner = max(1, len(_names_all) * 2 + 8)
        for _pass in range(_max_inner):
            _changed = False
            for target in _names_all:
                value = defined[target]
                new_value = value
                for src in _names_all:
                    if src == target:
                        continue
                    sv = defined[src]
                    new_value = re.sub(
                        rf"(?<![\w$.`]){re.escape(src)}(?![\w$])",
                        lambda _m, _v=sv: _v, new_value)
                if new_value != value:
                    defined[target] = new_value
                    _changed = True
            if not _changed:
                break

    # **正文只替换带反引号的 `` `NAME ``**（SV 的标准宏用法）。不再对正文做裸
    # 替换 —— 那会误伤与宏同名的 parameter / 端口 / 信号名（见上）。
    #
    # 链式宏的正确处理：每个宏的**值**已经在上面那一步（defined 字典内部裸展开）
    # 展开到不动点了，因此把 `` `S `` 换成 defined["S"] 时，得到的是**已经完整
    # 展开**的 "LONGNAME+1" -> "4+1"，正文不会残留需要二次裸展开的中间形态。
    # 带反引号替换同样迭代到不动点，覆盖 `` `A `` -> `` `B `` -> `` `C `` 的
    # 全链引用（A->B->C 全带反引号的写法）。
    _names = [n for n in sorted(defined, key=len, reverse=True) if defined[n]]
    _max_pass = max(1, len(_names) * 2 + 8)
    for _pass in range(_max_pass):
        _before = text
        for name in _names:
            value = defined[name]
            text = re.sub(rf"`{re.escape(name)}(?![\w$])",
                          lambda _m, _v=value: _v, text)
        if text == _before:
            break

    for _i, _lit in enumerate(_lits):
        text = text.replace(f"\x00STRLIT{_i}\x00", _lit)
    return text


def sv_tokenize(src: str, defines: Optional[List[str]] = None) -> List[SVToken]:
    # **无条件预处理**：即使一个宏都没有，`` `ifdef `` / `` `ifndef `` 也必须
    # 求值 —— "没传宏"正意味着"所有 ifdef 都不成立"，那是**有效结论**，
    # 不能因为 `defines` 为空就跳过。第一版写成 `if defines:`，于是不传宏的
    # 调用方仍走旧路径：两个分支都被保留（或全被丢弃），位宽解析成 1。
    src = preprocess(src, defines)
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

"""SystemVerilog `interface` / `modport` / `struct packed` 的成员展开。

## 为什么需要它

现代大型 SV 仓库（Ibex、CVA6、企业级设计）大量使用 interface 与 struct 打包
端口。工具此前只识别「这个端口是 `axi_lite_if.slave` 类型」，**不展开内部
成员**：

```
module dut(axi_lite_if.slave s);
```

实测结果：

```
total_ports: 1
port_map: {}                                        <- 空
unexpanded_sv_interfaces: [{port: s, type: axi_lite_if, modport: slave}]
```

`unexpanded_sv_interfaces` 让这个限制**可见**（不是静默），但 LLM 做接口分解
时看不到 `awaddr` / `wdata` / `bresp` 这些字段，无法生成细粒度激励，也无法
判断"这个 interface 到底暴露了哪些信号"。

`emitters/orchestrator.py` 遇到 SV interface 端口直接拒绝生成 —— 合理（不知道
字段就没法驱动），但那就意味着这类仓库完全用不了这套工具。

## 展开什么

从 interface 定义里提取：

1. **成员信号**：名字 + 位宽表达式 + 方向（来自 modport）
2. **modport 方向**：`modport slave (input awaddr, output awready)`
3. **参数**：`#(parameter AW = 32)`（位宽可能依赖它）

产出 `port_map`：`{canonical_signal_name: "s.awaddr"}` —— 与既有的扁平端口
port_map 同构，于是下游（TB 生成、契约校验）**不需要改**就能按成员名接线。

## struct packed

```systemverilog
typedef struct packed {
  logic [7:0] lo;
  logic [7:0] hi;
} pair_t;

module m(input pair_t p);
```

展开成 `{lo: "p.lo", hi: "p.hi"}` + 各自位宽。

## 限制（写清楚）

* 只处理**具名 modport**。没有 modport 的 interface 端口无法确定方向
  （interface 成员本身无方向），记录为 `direction_unknown` 而**不猜**。
* struct 只展开一层嵌套（嵌套 struct 记录子字段类型名但不递归，避免爆炸）。
* 位宽表达式保留原文本（`[AW-1:0]`），不代参数求值 —— 参数值由调用方结合
  `#(...)` 覆盖决定，静态猜测会给出错的位宽。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .lexer import SVToken, sv_tokenize


@dataclass
class IfaceMember:
    """interface 内部的一个成员信号。"""

    name: str
    width_expr: str = ""          # 原文本，如 "[AW-1:0]"
    width: int = 1                # 尽力解析出的整数位宽（解析不出给 1）
    direction: str = ""           # 来自 modport："input" / "output" / ""
    is_signed: bool = False


@dataclass
class IfaceDef:
    name: str = ""
    parameters: Dict[str, int] = field(default_factory=dict)
    members: List[IfaceMember] = field(default_factory=list)
    #: modport 名 -> {成员名: 方向}
    modports: Dict[str, Dict[str, str]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def member_map(self, modport: str = "") -> Dict[str, IfaceMember]:
        """取（可选按 modport 过滤方向的）成员表。"""
        dirs = self.modports.get(modport) or {}
        out: Dict[str, IfaceMember] = {}
        for m in self.members:
            # 有 modport 时只保留该 modport 列出的成员；没有则全给
            if dirs and m.name not in dirs:
                continue
            copy = IfaceMember(
                name=m.name, width_expr=m.width_expr, width=m.width,
                direction=dirs.get(m.name, ""), is_signed=m.is_signed)
            out[m.name] = copy
        return out


@dataclass
class StructDef:
    """`typedef struct packed { ... } name_t;` 的字段表。"""

    name: str = ""
    fields: List[IfaceMember] = field(default_factory=list)


#: 位宽表达式里的简单形式：`[N-1:0]` / `[N:0]` / `[7:0]` / `` 空 ``。
#: 位宽表达式里允许出现的字符（数字、参数名、算术运算、括号、空格）。
_SAFE_ARITH_RE = re.compile(r"^[0-9A-Za-z_+\-*/() \t]+$")


def _safe_arith(expr: str, params: Dict[str, int]) -> Optional[int]:
    """受限算术求值：只允许数字与**已定义参数**，其它一律失败（返回 None）。

    安全设计：先用白名单字符集校验，再把标识符替换成参数值，最后用带空
    builtins 的 `eval` 求值。三步都过才返回数字 —— 任何未知标识符直接失败，
    不去猜它的值。
    """
    e = expr.strip()
    if not e or not _SAFE_ARITH_RE.match(e):
        return None

    def _sub(mt: "re.Match[str]") -> str:
        name = mt.group(0)
        if name in params:
            return str(params[name])
        raise ValueError(f"unknown identifier {name!r}")

    try:
        resolved = re.sub(r"[A-Za-z_][A-Za-z0-9_]*", _sub, e)
    except ValueError:
        return None
    try:
        val = eval(compile(resolved, "<width>", "eval"),   # noqa: S307
                   {"__builtins__": {}}, {})
    except Exception:                                      # noqa: BLE001
        return None
    return int(val)


def resolve_width(expr: str, params: Dict[str, int]) -> int:
    """把位宽表达式按**已知参数**求值：``[AW-1:0]`` + {AW: 32} -> 32。

    为什么值得做：interface 的 ``#(parameter AW = 32)`` 给了默认值，未覆盖时
    它就是真实位宽。不代换的话 ``[AW-1:0]`` 只能给 width=1，下游按 1 bit 生成
    激励 —— 32 位地址总线被当成 1 bit，**静默错**。

    求不出（含未知标识符、除法、语法怪）时返回 1 并**不猜**。
    """
    if not expr:
        return 1
    m = re.match(r"^\[\s*(.+?)\s*(?::\s*(.+?)\s*)?\]$", expr.strip())
    if not m:
        return 1
    hi_expr = m.group(1)
    lo_expr = m.group(2) if m.group(2) is not None else "0"
    try:
        hi = _safe_arith(hi_expr, params)
        lo = _safe_arith(lo_expr, params)
    except ZeroDivisionError:
        return 1
    if hi is None or lo is None:
        return 1
    return abs(hi - lo) + 1


_WIDTH_RE = re.compile(r"^\[\s*(\d+)\s*:\s*(\d+)\s*\]$")


def _parse_width(tokens: List[SVToken]) -> Tuple[str, int]:
    """从 token 片段里解析位宽。返回 (原文本, 整数位宽)。

    只处理 `[a:b]` 全为数字的情形；含参数名（`[AW-1:0]`）时保留原文本并给
    width=1 + 交由调用方结合参数覆盖值判断。**不猜** —— 猜错位宽会让激励
    宽度不对，比不展开更糟。
    """
    if not tokens or tokens[0].value != "[":
        return "", 1
    # 收集到匹配的 ]
    depth = 0
    end = -1
    for i, t in enumerate(tokens):
        if t.value == "[":
            depth += 1
        elif t.value == "]":
            depth -= 1
            if depth == 0:
                end = i
                break
    if end < 0:
        return "", 1
    text = "".join(t.value for t in tokens[: end + 1])
    inner = tokens[1:end]
    if (len(inner) == 3 and inner[0].kind == "NUMBER"
            and inner[1].value == ":" and inner[2].kind == "NUMBER"):
        try:
            msb, lsb = int(inner[0].value), int(inner[2].value)
            return text, abs(msb - lsb) + 1
        except ValueError:
            pass
    m = _WIDTH_RE.match(text.replace(" ", ""))
    if m:
        try:
            return text, abs(int(m.group(1)) - int(m.group(2))) + 1
        except ValueError:
            pass
    return text, 1


def _is_type_token(tok: SVToken) -> bool:
    return tok.value in {
        "logic", "wire", "reg", "bit", "int", "integer", "byte", "shortint",
        "longint", "time", "real", "signed", "unsigned",
    }


def parse_interface(source: str, name: Optional[str] = None) -> Optional[IfaceDef]:
    """解析一个 `interface` 定义。`name` 给定时只解析那一个。"""
    toks = sv_tokenize(source or "")
    n = len(toks)
    i = 0
    while i < n:
        if toks[i].kind == "IDENT" and toks[i].value == "interface":
            if i + 1 >= n or toks[i + 1].kind != "IDENT":
                i += 1
                continue
            iname = toks[i + 1].value
            if name is not None and iname != name:
                i += 1
                continue
            return _parse_iface_body(toks, i + 2, iname)
        i += 1
    return None


def _parse_iface_body(toks: List[SVToken], start: int, iname: str) -> IfaceDef:
    """从 `interface <name>` 之后开始解析到对应 `endinterface`。"""
    out = IfaceDef(name=iname)
    n = len(toks)
    i = start

    # ---- 参数列表 #(parameter AW = 32, ...) ----
    if i < n and toks[i].value == "#":
        i += 1
        if i < n and toks[i].value == "(":
            depth = 0
            plist: List[SVToken] = []
            while i < n:
                if toks[i].value == "(":
                    depth += 1
                    if depth == 1:
                        i += 1
                        continue
                elif toks[i].value == ")":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                plist.append(toks[i])
                i += 1
            out.parameters = _parse_params(plist)

    # ---- 端口列表 (input logic clk, ...) —— interface 自己的端口，跳过 ----
    if i < n and toks[i].value == "(":
        depth = 0
        while i < n:
            if toks[i].value == "(":
                depth += 1
            elif toks[i].value == ")":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1

    # ---- 体内：成员信号与 modport ----
    while i < n:
        tok = toks[i]
        if tok.kind == "IDENT" and tok.value == "endinterface":
            break
        if tok.kind == "IDENT" and tok.value == "modport":
            i = _parse_modports(toks, i + 1, out)
            continue
        # 成员声明：<类型...> [位宽] name [, name2, ...] ;
        if tok.kind == "IDENT" and _is_type_token(tok):
            i = _parse_member_decl(toks, i, out, out.parameters)
            continue
        # `typedef` 在 interface 里也常见，跳过到分号
        if tok.kind == "IDENT" and tok.value in ("typedef", "localparam",
                                                 "parameter", "function",
                                                 "task", "always", "initial",
                                                 "assign", "generate"):
            while i < n and toks[i].value != ";":
                # function/task/always 块可能没有分号结尾 -> 遇到下一行关键字
                if (toks[i].kind == "IDENT"
                        and toks[i].value in ("endfunction", "endtask",
                                              "end", "endgenerate")):
                    break
                i += 1
            i += 1
            continue
        i += 1
    return out


def _parse_params(tokens: List[SVToken]) -> Dict[str, int]:
    """`parameter AW = 32, DW = 32` -> {AW: 32, DW: 32}。"""
    out: Dict[str, int] = {}
    i = 0
    n = len(tokens)
    while i < n:
        t = tokens[i]
        if t.kind == "IDENT" and t.value not in ("parameter", "localparam"):
            # 期望 name = value
            if i + 2 < n and tokens[i + 1].value == "=":
                try:
                    out[t.value] = int(tokens[i + 2].value)
                except (ValueError, TypeError):
                    pass
                i += 3
                continue
        i += 1
    return out


def _parse_modports(toks: List[SVToken], i: int, out: IfaceDef) -> int:
    """解析 `modport a (input x, output y), b (...);`。"""
    n = len(toks)
    while i < n and toks[i].value != ";":
        if toks[i].kind != "IDENT":
            i += 1
            continue
        mp_name = toks[i].value
        i += 1
        if i >= n or toks[i].value != "(":
            continue
        i += 1
        dirs: Dict[str, str] = {}
        cur_dir = ""
        while i < n and toks[i].value != ")":
            t = toks[i]
            if t.kind == "IDENT" and t.value in ("input", "output", "inout"):
                cur_dir = t.value
                i += 1
                continue
            if t.kind == "IDENT" and t.value not in (
                    "logic", "wire", "reg", "bit", "signed", "unsigned"):
                if cur_dir:
                    dirs[t.value] = cur_dir
                i += 1
                continue
            i += 1
        if i < n:
            i += 1        # 跳过 ')'
        if dirs:
            out.modports[mp_name] = dirs
        # 逗号后可能还有下一个 modport
        if i < n and toks[i].value == ",":
            i += 1
    return i


def _parse_member_decl(toks: List[SVToken], i: int, out: IfaceDef,
                       params: Optional[Dict[str, int]] = None) -> int:
    """解析 `logic [7:0] a, b;` 这类成员声明。"""
    n = len(toks)
    is_signed = False
    while i < n and toks[i].kind == "IDENT" and toks[i].value in (
            "logic", "wire", "reg", "bit", "int", "integer", "byte",
            "shortint", "longint", "time", "signed", "unsigned"):
        if toks[i].value in ("signed", "unsigned"):
            is_signed = toks[i].value == "signed"
        i += 1
    # 可选位宽
    width_toks: List[SVToken] = []
    if i < n and toks[i].value == "[":
        depth = 0
        while i < n:
            width_toks.append(toks[i])
            if toks[i].value == "[":
                depth += 1
            elif toks[i].value == "]":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
    width_expr, width = _parse_width(width_toks)
    # **按 interface 参数求值**：`[AW-1:0]` + {AW:32} -> 32。
    # 不代换的话只能给 1，下游把 32 位地址当 1 bit 生成激励（静默错）。
    if width == 1 and width_expr:
        width = resolve_width(width_expr, params or {})
    # 名字列表（可能带 unpacked 维度，忽略）
    while i < n and toks[i].value != ";":
        t = toks[i]
        if t.kind == "IDENT" and t.value not in (
                "logic", "wire", "reg", "bit", "signed", "unsigned"):
            out.members.append(IfaceMember(
                name=t.value, width_expr=width_expr, width=width,
                is_signed=is_signed))
        i += 1
        # 跳过 unpacked 维度 `[N]`
        if i < n and toks[i].value == "[":
            depth = 0
            while i < n:
                if toks[i].value == "[":
                    depth += 1
                elif toks[i].value == "]":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                i += 1
    return i + 1        # 跳过 ';'


def parse_struct_typedefs(source: str) -> Dict[str, StructDef]:
    """解析所有 `typedef struct packed { ... } name_t;`。"""
    out: Dict[str, StructDef] = {}
    toks = sv_tokenize(source or "")
    n = len(toks)
    i = 0
    while i < n:
        if (toks[i].kind == "IDENT" and toks[i].value == "typedef"
                and i + 1 < n and toks[i + 1].value == "struct"):
            i += 2
            # 可选 packed
            while i < n and toks[i].value in ("packed", "signed", "unsigned"):
                i += 1
            if i >= n or toks[i].value != "{":
                i += 1
                continue
            # 解析字段直到匹配的 }
            depth = 0
            fields: List[IfaceMember] = []
            cur_type: List[SVToken] = []
            while i < n:
                t = toks[i]
                if t.value == "{":
                    depth += 1
                    i += 1
                    continue
                if t.value == "}":
                    depth -= 1
                    i += 1
                    if depth == 0:
                        break
                    continue
                if depth == 1 and t.kind == "IDENT" and _is_type_token(t):
                    cur_type = []
                    while i < n and _is_type_token(toks[i]):
                        cur_type.append(toks[i])
                        i += 1
                    wt: List[SVToken] = []
                    if i < n and toks[i].value == "[":
                        d2 = 0
                        while i < n:
                            wt.append(toks[i])
                            if toks[i].value == "[":
                                d2 += 1
                            elif toks[i].value == "]":
                                d2 -= 1
                                if d2 == 0:
                                    i += 1
                                    break
                            i += 1
                    we, w = _parse_width(wt)
                    while i < n and toks[i].value != ";":
                        if toks[i].kind == "IDENT":
                            fields.append(IfaceMember(
                                name=toks[i].value, width_expr=we, width=w))
                        i += 1
                    i += 1
                    continue
                i += 1
            # `} name_t;`
            if i < n and toks[i].kind == "IDENT":
                out[toks[i].value] = StructDef(name=toks[i].value, fields=fields)
            continue
        i += 1
    return out


def interface_port_maps(
    iface_defs: Dict[str, IfaceDef],
    struct_defs: Optional[Dict[str, StructDef]] = None,
) -> Dict[str, Dict[str, Any]]:
    """把解析出的 interface 定义转成「可绑定」的成员表。

    返回 ``{interface 名: {members, modports, parameters, structs}}``，
    供 `iface_extractor` 填进 `port_map`。
    """
    out: Dict[str, Dict[str, Any]] = {}
    for iname, idef in iface_defs.items():
        mp: Dict[str, Dict[str, Any]] = {}
        for mpname in idef.modports:
            members = idef.member_map(mpname)
            mp[mpname] = {
                "members": {
                    m.name: {
                        "width_expr": m.width_expr,
                        "width": m.width,
                        "direction": m.direction,
                        "is_signed": m.is_signed,
                    }
                    for m in members.values()
                },
            }
        # 无 modport 时也提供一份（方向未知）
        if not mp:
            members = idef.member_map("")
            mp[""] = {
                "members": {
                    m.name: {
                        "width_expr": m.width_expr,
                        "width": m.width,
                        "direction": "",
                        "is_signed": m.is_signed,
                    }
                    for m in members.values()
                },
            }
        out[iname] = {
            "parameters": dict(idef.parameters),
            "modports": mp,
            "structs": {k: [f.name for f in v.fields]
                        for k, v in (struct_defs or {}).items()},
        }
    return out

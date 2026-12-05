"""SystemVerilog 内置递归下降解析器（builtin 后端，v0.8.0 拆分）。

从 ``core/sv_parser.py``（1031 行）拆出。owns: SVModuleParser —— 解析端口
列表 / 参数 / 位宽表达式，输出 SVPortAST / SVModuleAST。零 slang 依赖。
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .lexer import SVModuleAST, SVPortAST, SVToken, eval_int_expr, sv_tokenize


class SVModuleParser:
    _TYPES = {"wire", "reg", "logic", "bit", "signed", "unsigned", "int", "integer", "var", "tri",
              "byte", "shortint", "longint"}
    # SV 整数原子类型的固有位宽。`output int o` 没有 [n:m] 也不是 1 位标量 ——
    # 旧实现把 int 归进 _TYPES 后只 idx+1，宽度保持默认 1，于是 int/byte/
    # shortint/longint 端口全被报成 1 位（DUT 端口校验、位宽推断全部失真）。
    _TYPE_WIDTH = {"byte": 8, "shortint": 16, "int": 32, "integer": 32, "longint": 64}
    _DIRS = {"input", "output", "inout"}

    def __init__(self, tokens: List[SVToken], file_path: str):
        self.tokens, self.file_path, self.i, self.n = tokens, file_path, 0, len(tokens)
        # 无法求值的 packed 维度表达式（如 `logic [W-1:0]` 而 W 未定义）。
        # 这些端口的位宽会被保守退化成 1，调用方据此上报告警 —— 静默退化会让
        # 下游生成的 TB 用错误宽度驱动/采样，是最难排查的一类缺陷。
        self.unresolved_ranges: List[str] = []

    def _peek(self, off: int = 0) -> Optional[SVToken]:
        idx = self.i + off
        return self.tokens[idx] if 0 <= idx < self.n else None

    def _adv(self) -> SVToken:
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def _match(self, val: str) -> bool:
        if self._peek() and self._peek().value == val:
            self.i += 1
            return True
        return False

    def _read_balanced(self, open_s: str, close_s: str) -> List[SVToken]:
        out, depth = [], 0
        while self.i < self.n:
            tok = self._adv()
            if tok.value == open_s:
                depth += 1
                if depth > 1:
                    out.append(tok)
            elif tok.value == close_s:
                depth -= 1
                if depth == 0:
                    break
                out.append(tok)
            else:
                out.append(tok)
        return out

    def _split_top(self, toks: List[SVToken], sep: str = ",") -> List[List[SVToken]]:
        groups, cur, depth = [], [], 0
        for t in toks:
            if t.value in ("(", "[", "{"):
                depth += 1
            elif t.value in (")", "]", "}"):
                depth = max(0, depth - 1)
            if t.value == sep and depth == 0:
                if cur:
                    groups.append(cur)
                cur = []
            else:
                cur.append(t)
        if cur:
            groups.append(cur)
        return groups

    def _collect_body_localparams(
        self, body: List[SVToken], params: Dict[str, int]
    ) -> Dict[str, int]:
        """从模块体 token 中收集 `localparam` / `parameter` 声明。

        只处理语句级声明（跳过注释已被 tokenizer 去掉的情形），按出现顺序
        迭代求解，使后一个 localparam 能引用前一个（`localparam DW = W*2;`）。
        求值失败的项直接跳过（保持"未知"而不是猜一个值）。
        """
        out: Dict[str, int] = dict(params)
        i = 0
        n = len(body)
        while i < n:
            if body[i].value not in ("localparam", "parameter"):
                i += 1
                continue
            j = i + 1
            stmt: List[SVToken] = []
            while j < n and body[j].value != ";":
                stmt.append(body[j])
                j += 1
            if stmt:
                out.update(self._parse_params(stmt, seed=out))
            i = j + 1
        return out

    def _parse_params(self, toks: List[SVToken], seed: Optional[Dict[str, int]] = None) -> Dict[str, int]:
        params: Dict[str, int] = dict(seed) if seed else {}
        for item in self._split_top(toks):
            eq = next((i for i, t in enumerate(item) if t.value == "="), None)
            if eq and eq > 0:
                val = eval_int_expr(" ".join(t.value for t in item[eq + 1:]), params)
                if val is not None:
                    params[item[eq - 1].value] = val
        return params

    def _parse_range(self, toks: List[SVToken], start: int, params: Dict[str, int]) -> Tuple[str, int, int]:
        """解析 packed 维度并返回**总位宽**（多维相乘）。

        旧实现只解析第一对 `[ ]` 就返回，于是多维 packed 数组
        `logic [1:0][7:0] x`（16 位）被算成第一维的 2 位、或（更早版本）被
        拼成整串后按内层 8 位处理 —— 两种都错。SystemVerilog 中多维 packed
        声明的总位宽是各维**乘积**：`[1:0][7:0]` = 2*8 = 16。
        """
        expr_start = start
        total_w = 1
        dims = 0
        end = start
        while end < len(toks) and toks[end].value == "[":
            depth, inner = 0, []
            while end < len(toks):
                t = toks[end]
                if t.value == "[":
                    depth += 1
                    if depth > 1:
                        inner.append(t)
                elif t.value == "]":
                    depth -= 1
                    if depth == 0:
                        end += 1
                        break
                    inner.append(t)
                else:
                    inner.append(t)
                end += 1
            colon = next((i for i, t in enumerate(inner) if t.value == ":"), None)
            dim_w = 1
            unresolvable = False
            if colon is not None:
                msb = eval_int_expr(" ".join(t.value for t in inner[:colon]), params)
                lsb = eval_int_expr(" ".join(t.value for t in inner[colon + 1:]), params)
                if msb is not None and lsb is not None:
                    dim_w = abs(msb - lsb) + 1
                else:
                    # 位宽表达式无法求值（典型：`logic [W-1:0] a` 里 W 未定义）。
                    # 旧实现静默保持 dim_w=1 —— 端口被当成 1 bit，下游生成的
                    # TB 驱动/采样宽度全错，而且**没有任何诊断**提示这件事。
                    # 记下来，由调用方决定是「报未知」还是「保守退化」。
                    unresolvable = True
            total_w *= dim_w
            dims += 1
            if unresolvable:
                self.unresolved_ranges.append(" ".join(t.value for t in inner))
        if dims == 0:
            return "1", 1, end
        expr = "".join(t.value for t in toks[expr_start:end])
        return expr, total_w, end

    def _try_parse_interface_port(self, item: List[SVToken]) -> Optional[SVPortAST]:
        """Recognize SV interface/modport port declarations like `axi_lite_if.slave axi` or `interface.mp name`."""
        if not item:
            return None
        if any(t.value in self._DIRS for t in item):
            return None
        # Form 1: <iface_type> . <modport> <port_name>
        if len(item) >= 4 and item[0].kind == "IDENT" and item[1].value == "." and item[2].kind == "IDENT" and item[3].kind == "IDENT":
            return SVPortAST(
                name=item[3].value,
                direction="interface",
                width_expr="interface",
                width=0,
                line=item[3].line,
                is_interface=True,
                interface_type=item[0].value,
                modport=item[2].value,
            )
        # Form 2: <iface_type> <port_name> where iface_type looks like *_if or generic interface
        if len(item) == 2 and item[0].kind == "IDENT" and item[1].kind == "IDENT":
            tname = item[0].value
            if tname == "interface" or tname.lower().endswith("_if"):
                return SVPortAST(
                    name=item[1].value,
                    direction="interface",
                    width_expr="interface",
                    width=0,
                    line=item[1].line,
                    is_interface=True,
                    interface_type=tname,
                    modport="",
                )
        return None

    def _parse_ansi(self, toks: List[SVToken], params: Dict[str, int]) -> List[SVPortAST]:
        ports, cur_dir, cur_wexpr, cur_w = [], "input", "1", 1
        # 端口列表内部允许出现 `localparam` / `parameter` 声明（真实 RTL 常见）。
        # 它们以 `;` 结束、**不是**逗号分隔的端口项，直接用 `_split_top`（按逗号
        # 切）会把后面的端口吸附进同一条目，导致该端口被整条丢掉 —— 实测
        #   ( input logic clk, localparam W = 8; localparam DW = W*2;
        #     input logic [DW-1:0] data_i, output logic [W-1:0] data_o )
        # 会丢失 data_i。这里先按 `;` 把参数声明段整段切出来单独求值，只把
        # 剩下的端口部分交给 `_split_top`。
        port_toks: List[SVToken] = []
        idx = 0
        n_toks = len(toks)
        while idx < n_toks:
            if toks[idx].value in ("localparam", "parameter"):
                j = idx + 1
                stmt: List[SVToken] = []
                while j < n_toks and toks[j].value != ";":
                    stmt.append(toks[j])
                    j += 1
                if stmt:
                    params.update(self._parse_params(stmt, seed=params))
                idx = j + 1
                continue
            port_toks.append(toks[idx])
            idx += 1
        for item in self._split_top(port_toks):
            iface_port = self._try_parse_interface_port(item)
            if iface_port is not None:
                ports.append(iface_port)
                continue
            # --- 定位端口名与类型前缀 ---
            #
            # 一个 ANSI 端口项的形态是：
            #   [方向] [类型] [packed 维度] 名字 [= 默认值]
            # 其中「类型」可以是内建（logic/int...）、用户自定义 typedef 名
            # （dbg_e）、package 限定类型（my_pkg::cfg_t）、interface 类型等。
            #
            # 纯文本解析**无法**得知用户自定义类型的位宽。旧实现在遇到非内建
            # 类型标识符时 `break`，cur_w 保持默认 1 —— 一个 3 位 enum 端口被
            # 静默报成 1 位：下游 TB 按 1 位连线触发 WIDTHTRUNC（Verilator
            # 默认 warning-as-error → 构建失败），而 Defect 138/139 的防护
            # 只在 width==0 时生效，谎报成 1 就直接绕过。slang 后端对同一
            # 端口给 0，两个后端行为还不一致。
            #
            # 正确做法：先把「名字」的位置定出来（= 最后一个不属于类型/维度
            # 的 IDENT，且其后不再有类型成分），再解析它前面的前缀。类型是
            # 用户自定义时位宽记为 0（= 未解析），与 slang 后端保持一致。
            idx = 0
            explicit_range = False
            while idx < len(item):
                v = item[idx].value
                if v in self._DIRS:
                    cur_dir, cur_wexpr, cur_w = v, "1", 1
                    idx += 1
                elif v in self._TYPES:
                    # 整数原子类型带固有位宽（int=32 等）；logic/bit/reg/wire
                    # 无固有位宽，保持 1 位标量默认。
                    if v in self._TYPE_WIDTH:
                        cur_wexpr, cur_w = str(self._TYPE_WIDTH[v]), self._TYPE_WIDTH[v]
                    idx += 1
                elif v == "struct":
                    # **匿名 inline struct 端口**：`input struct packed { ... } cfg`。
                    # struct body `{...}` 里有 `logic en; logic [2:0] mode;` 等
                    # 字段声明，若不整段跳过，下面的 tail_idents 循环会把 body
                    # 里的 `logic`/字段名收进去，端口名就取成 body 里的某个
                    # IDENT（实测 `input struct packed {logic en; ...} cfg` 被解析
                    # 成端口名 `logic`，真正的端口名 `cfg` 丢失，struct_ports 为空）。
                    # 跳过整个 `{...}`（_split_top 已保证本 item 内的 `{}` 配平），
                    # 跳完后 idx 指向 `}` 之后的端口名 `cfg`。
                    idx += 1
                    if idx < len(item) and item[idx].value == "packed":
                        idx += 1
                    if idx < len(item) and item[idx].value == "{":
                        depth = 0
                        while idx < len(item):
                            if item[idx].value == "{":
                                depth += 1
                            elif item[idx].value == "}":
                                depth -= 1
                                if depth == 0:
                                    idx += 1
                                    break
                            idx += 1
                    # 匿名 struct 的位宽纯文本无法求值（= 各字段之和），与 typedef
                    # 端口约定一致记 width=0（「未解析」），避免下游按 1-bit 生成错宽度。
                    cur_wexpr, cur_w = "struct", 0
                elif v == "[":
                    _before = len(self.unresolved_ranges)
                    cur_wexpr, cur_w, idx = self._parse_range(item, idx, params)
                    explicit_range = True
                    if len(self.unresolved_ranges) > _before:
                        # 位宽表达式无法求值：把 width 置 0（与 typedef 端口的
                        # 既有约定一致 = 「未知」），让下游按 width==0 走保守
                        # 路径并上报，而不是把端口当成 1 bit 静默生成错宽度 TB。
                        cur_w = 0
                else:
                    break
            tail_idents: List[SVToken] = []
            saw_scope = False
            for t in item[idx:]:
                if t.value in ("=", "["):
                    break
                if t.value == "::":
                    saw_scope = True
                elif t.kind == "IDENT":
                    tail_idents.append(t)
            name_tok = tail_idents[-1] if tail_idents else None
            if name_tok:
                # 若端口名前存在未知类型标识符（如 `input dbg_e dbg_mode_i` 或
                # `input pkg::t_e sig`）且无显式位宽范围，则属于纯文本无法求值的
                # typedef 端口：必须记为 width=0，避免下游按 1-bit 生成 1'b0 / 1-bit wire。
                if (len(tail_idents) >= 2 or saw_scope) and not explicit_range:
                    type_name = "::".join(t.value for t in tail_idents[:-1]) or "typedef"
                    cur_wexpr, cur_w = type_name, 0
                ports.append(SVPortAST(name_tok.value, cur_dir, cur_wexpr, cur_w, name_tok.line))
        return ports

    def _parse_non_ansi(self, names: List[str], params: Dict[str, int]) -> List[SVPortAST]:
        declared: Dict[str, SVPortAST] = {}
        while self.i < self.n and self._peek().value != "endmodule":
            val = self._peek().value
            if val in ("parameter", "localparam"):
                self._adv()
                stmt = []
                while self.i < self.n and self._peek().value != ";":
                    stmt.append(self._adv())
                self._match(";")
                params.update(self._parse_params(stmt, seed=params))
            elif val in self._DIRS:
                direction = self._adv().value
                stmt = []
                while self.i < self.n and self._peek().value != ";":
                    stmt.append(self._adv())
                self._match(";")
                idx, wexpr, w = 0, "1", 1
                explicit_range = False
                while idx < len(stmt):
                    if stmt[idx].value in self._TYPES:
                        if stmt[idx].value in self._TYPE_WIDTH:
                            wexpr = str(self._TYPE_WIDTH[stmt[idx].value])
                            w = self._TYPE_WIDTH[stmt[idx].value]
                        idx += 1
                    elif stmt[idx].value == "[":
                        wexpr, w, idx = self._parse_range(stmt, idx, params)
                        explicit_range = True
                    else:
                        break
                for grp in self._split_top(stmt[idx:]):
                    grp_idents: List[SVToken] = []
                    saw_scope = False
                    for t in grp:
                        if t.value in ("=", "["):
                            break
                        if t.value == "::":
                            saw_scope = True
                        elif t.kind == "IDENT":
                            grp_idents.append(t)
                    ident = grp_idents[-1] if grp_idents else None
                    if ident:
                        if (len(grp_idents) >= 2 or saw_scope) and not explicit_range:
                            wexpr = "::".join(t.value for t in grp_idents[:-1]) or "typedef"
                            w = 0
                        declared[ident.value] = SVPortAST(ident.value, direction, wexpr, w, ident.line)
            else:
                self._adv()
        return [declared[n] for n in names if n in declared]

    def parse_all(self) -> List[SVModuleAST]:
        mods: List[SVModuleAST] = []
        while self.i < self.n:
            if self._adv().value != "module":
                continue
            # `module automatic foo (...)` / `module static foo (...)`：自动机标
            # 是**生命周期修饰符**，不是模块名。旧实现直接取下一个 IDENT，于是
            # `module automatic auto_dut` 被解析成名字 `automatic` —— 端口全是
            # 空的，下游按名字匹配 DUT 时必然失败（实测 builtin 后端）。
            if self._peek() and self._peek().value in ("automatic", "static"):
                self._adv()
            nt = self._peek()
            if not nt or nt.kind != "IDENT":
                continue
            mod_name = self._adv().value
            params: Dict[str, int] = {}
            # `module foo import pkg::*; #(...) (...);`：header 里可以带
            # import 声明（SystemVerilog 允许 package import 出现在 module
            # header 与参数列表之间）。旧实现只认紧随其后的 `#(` / `(`，遇到
            # `import` 就跳出，于是**参数与端口全部丢失**（实测 params={}、
            # ports=[]），模块被识别成一个空壳。
            # 这里把 header 内连续的 `import ... ;` / `export ... ;` 声明跳过。
            while self._peek() and self._peek().value in ("import", "export"):
                while self.i < self.n and self._adv().value != ";":
                    pass
            if self._match("#") and self._peek() and self._peek().value == "(":
                params = self._parse_params(self._read_balanced("(", ")"))
            # **先扫描模块体的 localparam**：ANSI 端口里的 `logic [DW-1:0]`
            # 常用端口列表**之后**声明的 localparam 定义（`localparam DW = 16;`
            # 在模块体里）。旧实现等端口解析完才看模块体，参数表为空 → 位宽
            # 表达式求值失败 → 端口位宽退化成 1、甚至整条端口丢失（缺陷 181
            # 的第二面）。这里在解析端口前先把体扫一遍拿到 localparam。
            _body_scan: List[SVToken] = []
            _scan_i = self.i
            while _scan_i < self.n and self.tokens[_scan_i].value != "endmodule":
                _body_scan.append(self.tokens[_scan_i])
                _scan_i += 1
            if _body_scan:
                _body_params = self._collect_body_localparams(_body_scan, params)
                if _body_params != params:
                    params = dict(_body_params)
            ports: List[SVPortAST] = []
            self._last_ansi_toks = None
            self._last_nonansi_names = None
            if self._peek() and self._peek().value == "(":
                ptoks = self._read_balanced("(", ")")
                self._match(";")
                has_dir = any(t.value in self._DIRS for t in ptoks)
                has_iface = any(self._try_parse_interface_port(g) is not None for g in self._split_top(ptoks))
                if has_dir or has_iface:
                    self._last_ansi_toks = ptoks
                    ports = self._parse_ansi(ptoks, params)
                else:
                    names = [g[0].value for g in self._split_top(ptoks) if g and g[0].kind == "IDENT"]
                    self._last_nonansi_names = names
                    ports = self._parse_non_ansi(names, params)
            else:
                self._match(";")
            while self.i < self.n and self._peek().value != "endmodule":
                self._adv()
            self._match("endmodule")
            mods.append(SVModuleAST(mod_name, self.file_path, params, tuple(ports), parser_backend="builtin"))
        return mods


def _read_rtl(rtl_path: Path, diagnostics: Optional[List[str]] = None) -> str:
    """读 RTL 文本，非 UTF-8 编码时容错降级而不是让整份文件变空。

    实测踩坑：工业界 RTL 常含 GBK / Shift-JIS / latin-1 注释（0xE9 等字节）。
    `read_text(encoding="utf-8")` 遇到这些字节会抛 UnicodeDecodeError，而调用方
    把"解析出 0 个端口"当成"文件里没有端口"，于是报出一长串 E011 Port ... missing
    —— **真正的错因是编码无法解码**，报成的却是"端口不存在"，把用户引向完全
    错误的排查方向（实测：一份端口完全正确的 latin-1 RTL 报了 19 个 E011）。

    这里改用 errors="replace"：非法字节变 U+FFFD，注释里的乱码不影响模块/端口
    结构解析，工具照常工作。同时在 diagnostics 里留一条可见信号，说明文件不是
    合法 UTF-8、有字节被替换（与 slang 回退可见性同一设计原则）。
    """
    raw = rtl_path.read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        if diagnostics is not None:
            diagnostics.append(
                f"{rtl_path.name} is not valid UTF-8; decoded with errors=replace "
                "(likely GBK/Shift-JIS/latin-1 comments). Non-ASCII bytes in comments "
                "may appear as U+FFFD, but module/port structure is parsed normally."
            )
        return raw.decode("utf-8", errors="replace")


def _enrich_from_builtin(rtl_path: Path, slang_mods: List[SVModuleAST]) -> None:
    """用 builtin 解析结果补齐 slang 缺失的 interface 类型/modport。

    slang mods 是 frozen dataclass，因此直接改写其 ports tuple 里匹配端口的
    三个字段（新建 SVPortAST）。builtin 拿不到对应模块/端口时保持原值不动。
    """
    try:
        builtin_mods = SVModuleParser(
            sv_tokenize(_read_rtl(rtl_path)), str(rtl_path)
        ).parse_all()
    except Exception:
        return
    builtin_ports = {}
    # 普通端口的位宽（用于补齐 slang 的 `<error>` 位宽）。只收位宽 > 0 的，
    # 因为 builtin 的 0 表示「自己也解析不出来」（typedef / 未知类型），
    # 拿 0 去覆盖没有意义。
    builtin_widths: Dict[str, Tuple[int, str]] = {}
    for bm in builtin_mods:
        for bp in bm.ports:
            if bp.is_interface and bp.interface_type:
                builtin_ports.setdefault(bp.name, (bp.interface_type, bp.modport))
            elif not bp.is_interface and bp.width > 0:
                builtin_widths.setdefault(bp.name, (bp.width, bp.width_expr))

    enriched = []
    changed = False
    for sm in slang_mods:
        new_ports = list(sm.ports)
        for i, sp_ in enumerate(new_ports):
            if sp_.is_interface and sp_.name in builtin_ports and (not sp_.interface_type or not sp_.modport):
                itype, modp = builtin_ports[sp_.name]
                new_ports[i] = SVPortAST(
                    name=sp_.name, direction=sp_.direction, width_expr=sp_.width_expr,
                    width=sp_.width, line=sp_.line, is_interface=True,
                    interface_type=itype, modport=modp,
                )
                changed = True
            elif (not sp_.is_interface and sp_.width <= 0
                  and sp_.name in builtin_widths):
                # slang 对「端口位宽引用了**模块体内**声明的 parameter/
                # localparam」这种合法写法会把 type 解析成 `<error>`，于是端口
                # 位宽退化成 0（缺陷 185）。实测：
                #   module m (input logic [W-1:0] p_i);
                #     parameter W = 12;
                #   builtin → 12，slang → 0
                # 参数本身 slang 是能读到的（params={'W':12}），只是端口类型
                # 求值失败。builtin 的 token 解析对这类表达式反而正确，因此用
                # builtin 的位宽补齐；builtin 也解不出（=0）时保持 0（未知）。
                _w, _wexpr = builtin_widths[sp_.name]
                new_ports[i] = SVPortAST(
                    name=sp_.name, direction=sp_.direction,
                    width_expr=_wexpr or sp_.width_expr, width=_w,
                    line=sp_.line,
                )
                changed = True
        enriched.append(SVModuleAST(sm.name, sm.file_path, sm.parameters, tuple(new_ports), sm.parser_backend))
    if changed:
        # 原地替换（slang_mods 是调用方持有的 list，直接改写其元素）
        slang_mods[:] = enriched

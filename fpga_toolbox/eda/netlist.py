"""PrimeTime 网表清理（黑盒单元 -> 常量赋值）+ 成对基线复现性校验。

从 `eda_campaign.py` 拆出（P0-2）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..core.types import err_result, ok_result

# 带千分位逗号的数字模式（真实 VCS/DC 日志常写 `10,000`）。若只写 (\d+)，
# `delivered=10,000` 会被截成 10，导致**静默错判通过**。
_NUM = r"\d[\d,]*"


def verify_paired_baseline_reproducibility(run_a: Dict[str, Any], run_b: Dict[str, Any]) -> Dict[str, Any]:
    """Verify bit-exact reproducibility between two baseline DC runs (§2.4 & §8.1)."""
    # 两个指标都必须**有值且相等**才算 bit-exact。旧实现只要求
    # leaf_cell_count 非 None，于是 total_cell_area 双方缺失时 `None == None`
    # 会判为「逐位一致」，bit_exact=True——用小样本证明核心结论，属假通过
    # （文档 §2.4 / §8.1 要求用 Leaf Cell Count **与**总面积共同证明）。
    ca, cb = run_a.get("leaf_cell_count"), run_b.get("leaf_cell_count")
    aa, ab = run_a.get("total_cell_area"), run_b.get("total_cell_area")
    exact_cells = ca is not None and cb is not None and ca == cb
    exact_area = aa is not None and ab is not None and aa == ab
    ok = exact_cells and exact_area
    data = {
        "bit_exact": ok,
        "leaf_cell_count_a": run_a.get("leaf_cell_count"),
        "leaf_cell_count_b": run_b.get("leaf_cell_count"),
        "total_cell_area_a": run_a.get("total_cell_area"),
        "total_cell_area_b": run_b.get("total_cell_area"),
    }
    return ok_result("verify_paired_baseline", data) if ok else err_result(
        "verify_paired_baseline", "Paired baseline runs are not bit-exact identical."
    ) | {"data": data}


def _flatten_nets(expr: str) -> List[str]:
    """Flatten a Verilog port connection (including concatenations `{a, b}`) into scalar net names.

    注意：**保留位选择**（`.o_data({q_a[1], q_a[0]})` -> `['q_a[1]', 'q_a[0]']`，
    而不是合并成 `q_a`）。因为下游要求「逐根插入标量 assign」，对 `{q_a[1], q_a[0]}`
    这种拼接，展开成两条标量 assign 才能精确覆盖被 blackbox 驱动的位；若合并成
    `assign q_a = 1'b0;` 会用 1 位去驱动多位向量，反而引入位宽不匹配。
    """
    cleaned = expr.strip()
    if cleaned.startswith("{") and cleaned.endswith("}"):
        cleaned = cleaned[1:-1]
    nets: List[str] = []
    for part in cleaned.split(","):
        tok = part.strip()
        if not tok or tok.startswith("1'b") or tok.startswith("0") or tok.isdigit():
            continue
        if tok not in nets:
            nets.append(tok)
    return nets

def clean_netlist_for_pt(
    verilog_text: str,
    blackbox_modules: Sequence[str] = ("RDBUS", "CLKCROSSBUS", "CLKCROSSDFF"),
    # 输出端口识别：只认 `o_` 前缀会漏掉大量真实命名（`dout` / `vout` /
    # `q` / `out` / `data_out` / `valid_o` ...）。漏判的后果是：黑盒实例被删掉
    # 后，它驱动的网络**没有任何 assign**，成为悬空 wire —— 实测
    # `RDBUS #(.WIDTH(4)) u1 (.dout(d), .vout(valid))` 清理后
    # `verilator -Wall` 报 4 条 UNDRIVEN，而 PrimeTime link_design 恰恰拒绝
    # 未驱动网络，等于把工具想解决的问题换了个形式留下。
    # 这里扩充到常见的输出命名族；仍只做前缀/后缀匹配（保守），不猜数据流向。
    output_port_prefixes: Sequence[str] = (
        "o_", "out_", "out", "dout", "q_", "q", "data_out", "rd_", "rdata",
    ),
    output_port_suffixes: Sequence[str] = ("_o", "_out", "_dout", "_q", "out", "dout", "valid"),
) -> Tuple[str, Dict[str, Any]]:
    """Clean unresolved parameterized blackbox instances before PrimeTime link_design (§3.1).

    Removes instances of ``blackbox_modules`` inside each ``module ... endmodule`` block
    and emits scalar ``assign <net> = 1'b0;`` statements right before ``endmodule``
    (PrimeTime rejects concatenated ``assign {a,b} = 0;``).
    """
    bb_alt = "|".join(re.escape(m) for m in blackbox_modules)
    # 实例匹配必须容忍嵌套括号：
    #   1) 参数化覆盖 `RDBUS #(.WIDTH(8)) u_x (...)` —— 旧实现用 `\((.*?)\)`
    #      非贪婪，遇到 `#(` 里的第一个 `)` 就截断，导致这类实例完全匹配不到
    #      （removed_instances 恒为 0）。而这恰恰是本文档要解决的
    #      「参数化 RDBUS 位宽不一致」主场景。
    #   2) 端口值可含嵌套（`{a, b}` / `o[3:0]` / 嵌套调用）。
    # 用显式结构：可选 `#(...)` + 实例名 + 配平端口括号，两层都允许嵌套。
    _nested = r"(?:[^()]|\((?:[^()]|\([^()]*\))*\))*"
    inst_re = re.compile(
        # 不能锚定行首 `^[ \t]*`：DC 导出的网表常把整个模块压成一行
        # （`module t(o); output o; RDBUS #(.W) u (...); endmodule`），此时实例
        # 前面是 `; ` 而不是行首，锚定行首会完全匹配不到（实测 removed=0）。
        # 用 `(?<![\w.$])` 保证只在标识符边界起匹配，不误伤 `my_RDBUS_x` 之类。
        rf"(?<![\w.$])(?:{bb_alt})\b"
        rf"(?:\s*#\s*\(\s*{_nested}\s*\))?"
        rf"\s+(?:\\\S+|[A-Za-z0-9_\$]+)\s*\(\s*({_nested}\s*)\)\s*;",
        re.M | re.S,
    )
    port_re = re.compile(r"\.([A-Za-z0-9_]+)\s*\((" + _nested + r")\)")
    # `endmodule` 可能出现在注释或字符串里。旧的 `.*?endmodule` 会在注释中的
    # endmodule 上提前截断，导致该块之后的实例（如紧随注释的 RDBUS）落在块外
    # 而永不被清理（实测 removed_instances=0，网表原样输出）。
    # 用「模块体原子」逐 token 前进：注释/字符串整体跳过，只有真正的
    # endmodule 才结束匹配。
    # `endmodule` 可能出现在注释或字符串里。旧的 `.*?endmodule` 会在注释中的
    # endmodule 上提前截断，使该块之后的实例（如紧随注释的 RDBUS）落在块外而
    # 永不被清理（实测 removed_instances=0，网表原样输出）。
    # 逐个 token 前进：注释/字符串整体跳过，只有真正的 endmodule 才结束匹配。
    _SKIP = r'''/\*.*?\*/|//[^\n]*|"(?:[^"\\]|\\.)*"'''
    mod_re = re.compile(
        r"module\s+[A-Za-z0-9_\$](?:" + _SKIP + r"|(?!\bendmodule\b)[\s\S])*?\bendmodule\b",
        re.S,
    )
    # 注意：_clean_module 用 m.group(1) 取整块，因此上面整段必须是一个捕获组。
    # 但 `_SKIP` 里已含非捕获组，这里用外层括号包住整个模式。
    mod_re = re.compile(
        "(" + mod_re.pattern + ")",
        re.S,
    )

    removed_instances = 0
    tied_nets_total: List[str] = []

    def _clean_module(m: re.Match[str]) -> str:
        nonlocal removed_instances
        block = m.group(1)
        mod_ties: List[str] = []

        # 先解析本模块**真正的 output 端口名**，作为 tie-off 的权威判据。
        # 只靠端口前缀/后缀猜方向会把输入端口误判成输出：实测黑盒端口名
        # `.valid(in_valid)` 命中后缀 "valid"，于是产出
        # `assign in_valid = 1'b0;` —— 把**上游驱动的输入**短接到 0，
        # 是严重的功能性破坏（PrimeTime link_design 虽能过，但网表已错）。
        # 声明形式覆盖 ANSI / 非 ANSI / `output reg` / `output wire` 及带位宽。
        _out_ports: set = set()

        def _collect_dir_ports(kw: str) -> set:
            """收集 `output ...;` / `input ...;` 声明里的端口名。

            要同时支持两种写法：
              * ANSI：`module t(input logic clk, output logic y);` —— 声明在
                模块头的括号里，以逗号分隔、方向词重复出现。
              * 非 ANSI：`module t(clk, y); input clk; output y;` —— 声明是
                模块体内独立的 `;` 结尾语句。

            做法：**先提取模块头**（`module ... (...)` 括号内），按逗号切段并
            记录每段的方向词；再从模块体（头之后）用语句级正则找声明。
            不能对整块用 `\b{kw}\b[^;)]*[;)]` —— 模块头本身含 `)`，会在
            第一个 `)` 处截断而完全匹配不到（实测）。
            """
            names: set = set()
            mods = r"(?:reg|wire|logic|bit|signed|unsigned|var|tri|integer|int)"

            def _take(seg: str, want: str) -> None:
                if not re.search(rf"\b{want}\b", seg):
                    return
                b = re.sub(r"\[[^\[\]]*\]", " ", seg)
                b = re.sub(rf"\b{mods}\b", " ", b)
                b = re.sub(rf"\b{want}\b", " ", b)
                # 去掉语句结尾的 `;` 与包裹的括号：非 ANSI 的
                # `input clk;` 处理完是 " clk;"，尾分号会让标识符正则失配。
                b = b.replace(";", " ")
                for tok in b.split(","):
                    nm = tok.strip().strip("()").split("=")[0].strip()
                    if re.match(r"^[A-Za-z_][A-Za-z0-9_\$]*\Z", nm):
                        names.add(nm)

            # ANSI：模块头括号内按逗号切段
            _hm = re.search(r"\bmodule\b\s*[A-Za-z0-9_\$]*\s*\(([^;]*?)\)\s*;", block, re.S)
            if _hm:
                for _seg in _hm.group(1).split(","):
                    _take(_seg, kw)
            # 非 ANSI：模块体里独立的声明语句（去掉模块头后再找，避免混淆）
            _body = block[_hm.end():] if _hm else block
            for _pm in re.finditer(rf"\b{kw}\b[^;]*;", _body):
                _take(_pm.group(0), kw)
            return names

        _out_ports = _collect_dir_ports("output")
        # **输入端口**集合：黑盒连接到的输入端口由外部驱动，绝不能 tie 到 0
        # （会与上游驱动形成冲突）。但内部 wire（既非 input 也非 output 端口）
        # 一旦黑盒被删就成悬空网络，**必须** tie —— 这正是 PrimeTime
        # link_design 拒绝未驱动网络的场景。
        _in_ports = _collect_dir_ports("input")

        def _strip_inst(im: re.Match[str]) -> str:
            nonlocal removed_instances
            removed_instances += 1
            body = im.group(1)
            for pm in port_re.finditer(body):
                pname, conn = pm.group(1), pm.group(2)
                nets = _flatten_nets(conn)
                # **必须按「连接到的网线名」判方向，不是黑盒端口名**。
                # 黑盒端口（.valid / .q / .dout）与模块端口（in_valid / out_q）
                # 是两套命名，拿 pname 去比对模块 output 名单永远不命中。
                # 权威判据：网线名属于模块的 output 声明 -> 这个连接需要 tie。
                if _out_ports or _in_ports:
                    for net in nets:
                        # 位选（o[3:0]）只保留基名
                        base = net.split("[")[0].strip()
                        if not re.match(r"^[A-Za-z_][A-Za-z0-9_\$]*\Z", base):
                            continue  # 常量/表达式，不是可 tie 的网络名
                        # 输入端口由外部驱动 -> 绝不 tie；其余（output 端口 +
                        # 内部 wire）在黑盒删除后都需要 tie。
                        if base in _in_ports:
                            continue
                        if net not in mod_ties:
                            mod_ties.append(net)
                else:
                    # 无方向声明可依据时退回端口名启发式（保守）
                    _is_out = (
                        any(pname.startswith(pref) for pref in output_port_prefixes)
                        or any(pname.endswith(suf) for suf in output_port_suffixes)
                    )
                    if _is_out:
                        for net in nets:
                            if net not in mod_ties:
                                mod_ties.append(net)
            # 显式补一个换行再返回。实例行尾常带 `// comment`，它不在被掩掉的
            # 范围内（_SKIP 掩的是注释内容，但实例正则只吃掉 `...;`，注释仍留在
            # 原位）。若这里不补换行，产出的标记行会与那条注释拼在一起：
            #   // [fpga_toolbox:pt_clean] ... // trailing comment
            # 虽然仍是合法注释，但语义混乱、且掩盖了「实例已删除」这一信息。
            return ("// [fpga_toolbox:pt_clean] removed unresolved "
                    "parameterized blackbox instance\n")

        # **必须先掩掉注释与字符串再匹配实例**：旧实现直接在原文上跑
        # inst_re，于是注释里的 `// BUFX2 u_comment (...)` 也会被当成真实实例
        # 删除 —— 实测用户的注释行被替换成 pt_clean 注释（内容丢失），
        # 且一条注释行 + 两个实例产生 3 条替换注释（第一个 `// //` 还叠加了）。
        # 用等长占位把注释/字符串替换成哨兵字符，匹配完后原样还原，既不影响
        # 偏移也不误伤。
        _mask_store: List[str] = []
        def _mask(mm: re.Match[str]) -> str:
            _mask_store.append(mm.group(0))
            # 用不可能出现在实例正则里的同长度占位（\x00 填充）
            return "\x00" * len(mm.group(0))
        _masked = re.sub(_SKIP, _mask, block, flags=re.S)
        _stripped = inst_re.sub(_strip_inst, _masked)
        # 还原被掩掉的注释/字符串（长度一致，按顺序回填）
        def _unmask(mm: re.Match[str]) -> str:
            if not _mask_store:
                return mm.group(0)
            return _mask_store.pop(0)
        new_block = re.sub(r"\x00+", _unmask, _stripped)
        if mod_ties:
            # 只保留**尚未被驱动**的网络。原网表里可能已经存在
            # `assign o = 1'b0;`（用户手写的 tie-off，或上一个黑盒的兜底），
            # 再插一条就会形成**多驱动** —— PrimeTime `link_design` 对同一网络
            # 多个连续赋值会报错，而清理黑盒本就是为了让 link_design 通过。
            # 实测：源文件已有 `assign o = 1'b0;` 时，清理后输出两条
            # `assign o = 1'b0;`（重复驱动）。
            _existing_drivers = set()
            for _dm in re.finditer(
                    r"\bassign\s+([A-Za-z_][A-Za-z0-9_\$]*)\s*=", new_block):
                _existing_drivers.add(_dm.group(1))
            mod_ties = [n for n in mod_ties if n not in _existing_drivers]
        if mod_ties:
            tied_nets_total.extend(mod_ties)
            assigns = "\n".join(f"  assign {net} = 1'b0;" for net in mod_ties)
            # 只能在**真正的** endmodule 前插入 assign。旧实现用
            # re.sub(r"\bendmodule\b", ...) 会命中注释里的 endmodule，把
            # assign 语句插进注释中间，产出语法错误的网表（实测
            # `// mentions   assign o = 1'b0;\nendmodule but ...`）。
            # 这里定位块内最后一个被注释/字符串包住的 endmodule 之后的位置。
            real_end = None
            scan_re = re.compile(
                _SKIP + r"|\bendmodule\b",
                re.S,
            )
            for mm in scan_re.finditer(new_block):
                if mm.group(0) == "endmodule":
                    real_end = mm.start()
            if real_end is not None:
                new_block = new_block[:real_end] + assigns + "\n" + new_block[real_end:]
        return new_block

    cleaned = mod_re.sub(_clean_module, verilog_text)
    return cleaned, {
        "removed_instances": removed_instances,
        "tied_off_nets_count": len(tied_nets_total),
        "tied_off_nets": tied_nets_total,
        "blackbox_modules": list(blackbox_modules),
    }


# host / tag / 文件名允许的字符。生成的脚本会被 scp 到远端执行，参数若含
# shell 元字符就能注入任意命令（实测 host='x"; touch /tmp/PWNED; "' 会真的
# 执行 touch）。这里做白名单校验，从源头挡住注入。
# 注意必须用 `\Z` 而不是 `$`：Python 的 `$` 也匹配「末尾换行符之前」的位置，
# 于是 `tag='t\n'` 能通过校验，插入脚本后变成
#   TAG="t
#   "
# —— 换行把字符串字面量截断，后续内容成为独立 shell 命令（实测 host='h\n'
# 生成 HOST="host1 后接换行）。这是可用的命令注入绕道，四个白名单全部改成 \Z。
_HOST_RE = re.compile(r"^[A-Za-z0-9_.@:\[\]-]+\Z")
_TAG_RE = re.compile(r"^[A-Za-z0-9_.-]+\Z")
# remote_work_dir 允许目录分隔符（~/work、/tmp/foo），但绝不允许 shell 元字符：
# 它会被原文插进**远端执行**的脚本里（use_dev_shm=False 路径的
# `mkdir -p {remote_work_dir}/{tag}`）。漏校验它会让 host/tag/script 三道白名单
# 形同虚设 —— 攻击面从另一条参数绕进来。
_REMOTE_WORK_DIR_RE = re.compile(r"^[A-Za-z0-9_./~\-]+\Z")

def tool_clean_pt_netlist(
    in_verilog: str,
    out_verilog: str,
    blackbox_modules: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Tool wrapper: clean unresolved blackboxes from a DC Verilog netlist for PrimeTime."""
    inp = Path(in_verilog)
    if not inp.is_file():
        # 空字符串是"没给"，不是"路径不存在"。旧实现报 `Netlist not found: `
        # （冒号后跟空串），调用方看不出是自己漏传了参数还是路径写错。
        # registry 只校验"参数存在"，不校验空值 —— 空值语义由工具自己负责。
        if not str(in_verilog or "").strip():
            return err_result(
                "clean_pt_netlist",
                "in_verilog is empty: provide the gate-level netlist text or a "
                "path to it (in_verilog / in_verilog_path).",
                diagnostics=[{"severity": "ERROR", "code": "E008", "path": "in_verilog",
                              "message": "in_verilog is empty."}],
            )
        return err_result(
            "clean_pt_netlist",
            f"Netlist file not found: {in_verilog}",
            diagnostics=[{"severity": "ERROR", "code": "E008", "path": in_verilog,
                          "message": "The netlist path does not exist or is not a file."}],
        )
    # 与 sv_parser.py / validator.py 一致：DC 导出的网表注释里可能有
    # GBK/Shift-JIS/latin-1 字节，裸 read_text(utf-8) 会抛 UnicodeDecodeError
    # 带堆栈冒泡（"which byte" 之类信息全无）。errors="replace" 只影响注释文本，
    # 模块/实例结构照常解析。
    cleaned, stats = clean_netlist_for_pt(
        inp.read_text(encoding="utf-8", errors="replace"),
        blackbox_modules=tuple(blackbox_modules) if blackbox_modules else ("RDBUS", "CLKCROSSBUS", "CLKCROSSDFF"),
    )
    outp = Path(out_verilog)
    outp.parent.mkdir(parents=True, exist_ok=True)
    outp.write_text(cleaned, encoding="utf-8")
    stats["out_verilog"] = str(outp.resolve())

    # 产物自检：清理后输出里不应再出现黑盒模块的**实例**。若仍有残留，
    # 说明输入里那些实例的写法没被正则覆盖（如缺少分号、语法不完整、黑盒名
    # 出现在无法识别的构造里）。旧实现此时仍返回 ok=True + removed_instances=0，
    # 用户以为清理完了，实际 PrimeTime 仍会 link 失败——不仅要清理，还要
    # 证明清理生效。
    bb_names = blackbox_modules or ["RDBUS", "CLKCROSSBUS", "CLKCROSSDFF"]
    # 检测残留前先剥掉注释与字符串：黑盒名可能只出现在注释里（如
    # `// RDBUS is used elsewhere`），那不是实例，不能误报成未清理。
    _no_comment = re.sub(r"/\*.*?\*/|//[^\n]*|\"(?:[^\"\\]|\\.)*\"", " ", cleaned, flags=re.S)
    residual = []
    for name in bb_names:
        # 只认「实例化」形态：模块名后跟参数块 `#(` 或实例标识符
        # 实例名可能是 Verilog 转义标识符（`\u_bb/0 (...)`），也可能以 $
        # 开头；`\b` 在 `\` 之后不成立，旧正则漏掉转义实例名导致的残留。
        if re.search(rf"(?<![A-Za-z0-9_$]){re.escape(name)}\s*(?:#\s*\(|[A-Za-z_$\\])",
                     _no_comment):
            residual.append(name)
    if residual:
        return err_result(
            "clean_pt_netlist",
            f"Blackbox instance(s) still present in the cleaned netlist: {residual}. "
            "Their instantiation syntax was not matched (missing semicolon / truncated "
            "statement / unsupported construct). PrimeTime would still fail link_design.",
            diagnostics=[{
                "severity": "ERROR",
                "code": "E051",
                "path": "pt.netlist",
                "message": f"Unremoved blackbox instance(s) {residual}; netlist is not PT-clean.",
            }],
            data=stats,
        )
    return ok_result("clean_pt_netlist", stats)


# ---------------------------------------------------------------------------
# Agent 控制面：把 VCS/UVM 与 DC/PT 的分析能力注册成原子工具
#
# 背景：`parse_uvm_log` / `parse_dc_pt_qor` / `aggregate_seed_medians` /
# `generate_remote_run_script` 早已实现，但只有 `clean_pt_netlist` 注册进了
# registry —— 外部 Agent 通过 MCP 只能看到网表清理，拿不到 VCS/DC/PT 的日志
# 解析能力。没有商业 EDA 许可证的机器同样需要这些解析工具（日志是别人跑出来
# 的），所以它们必须能在**零 EDA** 环境下工作：输入是文本/文件路径，不是
# 真去调 vcs/dc_shell/pt_shell。
# ---------------------------------------------------------------------------

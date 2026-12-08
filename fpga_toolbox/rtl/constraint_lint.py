"""Tool 27: Static anti-silent-pass linter for XDC/SDC timing constraint files.

**为什么需要这个工具**（这是本工具存在的全部理由）：

约束文件是最典型的「静默通过」重灾区。一个 `create_clock -period 10
[get_ports {clk}]` 里的端口名拼错一个字母，Vivado / DC 的典型行为是：

    WARNING: [Vivado 12-584] No ports matched 'clk_x'. (constraint.xdc:3)

然后**继续正常跑完**，时序报告里没有时钟、所有路径都是 unconstrained、
WNS = 0.000 / TNS = 0.000 —— 报告看起来完美，实际上一个时钟都没约束。
同理 ``set_input_delay -clock clk99`` 引用了不存在的时钟、或者整个文件
忘了写 `create_clock`，工具链依然「成功」。

所以本工具不复述 Tcl 语法错误（那类错误本来就有人报），只查**语法合法
但语义空转**的写法 —— 约束看起来生效了、实际没生效。

检查项：
  * E100 `create_clock` 的对象在 RTL 端口里不存在（拼写错误 → 无时钟）
  * E101 `-period` 缺失 / 非数值 / <= 0（非法周期 → 该时钟被忽略）
  * E102 约束引用了从未创建的时钟名（`-clock`/`-source` 的时钟拼错）
  * E103 同一对象被多次 `create_clock`（后者静默覆盖前者）
  * E104 `create_generated_clock` 缺 `-source`（无法推导，通常被忽略）
  * W110 文件里没有任何 `create_clock`（全部路径 unconstrained）
  * W111 `set_false_path` 用了 `all_clocks`/`all_registers` 两端通配
  * W112 用了 `-datapath_only` 但没有相应的时钟组/false path
  * E105 整个被扫描集合里没有任何 `create_clock`（全部路径 unconstrained）
  * W113 目录模式下没找到任何 `.xdc`/`.sdc` 文件（「没检查」≠「检查通过」）
  * W114 RTL 里有没被任何 `create_clock` 覆盖的时钟端口
  * W115 `set_input_delay`/`set_output_delay` 缺 `-clock`（延迟不挂任何时钟域）

设计取舍：只做**纯文本 + 端口列表**两层，不调综合工具。因为约束文件的问题
在综合前就确定，等到综合再发现已经把「无约束」当成「时序收敛」了。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

if __package__ in (None, ""):
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))
    __package__ = "fpga_toolbox.rtl"

from ..core.types import err_result, ok_result

#: 支持的约束文件扩展名。XDC 是 Vivado 方言（Tcl 超集），SDC 是 DC/PT/
#: Genus 通用方言。两者在这几个命令上语法一致，共用一套解析。
_CONSTRAINT_SUFFIXES = (".xdc", ".sdc", ".tcl")

# Tcl 注释：`#` 到行尾。注意不能简单 split("#")，`[get_ports {a#b}]` 里的
# `#` 虽然合法但极罕见，这里按「行首可选空白后的 #」保守剥离，避免误伤。
_COMMENT_RE = re.compile(r"(?:^|(?<=\s));?\s*#.*$")

# 行尾续行符 `\`：XDC 常把一条命令拆成多行。
_LINE_SPLIT_RE = re.compile(r"\n\s*")

# `[get_ports {...}]` / `[get_ports name]` / `[get_pins {...}]` / `[get_clocks x]`
_GET_RE = re.compile(
    r"\[\s*get_(ports?|pins?|clocks?|cells?|nets?)\s+([^\]]*?)\s*\]",
    re.IGNORECASE)
# `-period 10.0` / `-period {10}` ；只要数值部分
_CMD_TOKEN_RE = re.compile(r"-{1,2}([A-Za-z_][A-Za-z0-9_]*)\b", re.IGNORECASE)

#: 需要连续数值参数的开关：``-period`` 后面必须是正数。
_NUMERIC_SWITCHES = {"period", "max", "min", "divide_by", "multiply_by", "edgeshift"}


def _strip_comments(text: str) -> str:
    """去掉 Tcl 注释，但保留字符串/花括号里的 `#`。"""
    out: List[str] = []
    for raw in text.splitlines():
        line = raw
        # 逐字符扫描，跟踪 {} 与 "" 深度，只在两者都为 0 时把 `#` 当注释
        depth = 0
        in_str = False
        cut = len(line)
        # **代码审查 F-03（P0）**：旧实现在反斜杠处 `continue` 后，下一轮循环
        # 会**重新检查被转义的字符** —— `\"` 里的 `"` 仍会被当成字符串边界，
        # `\#` 里的 `#` 仍会被当成注释起点。必须跳过下一个字符。
        # 用 while 循环显式推进索引。
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "\\" and i + 1 < len(line):
                i += 2          # 跳过被转义的字符
                continue
            if in_str:
                if ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth = max(0, depth - 1)
            elif ch == "#" and depth == 0:
                cut = i
                break
            i += 1
        out.append(line[:cut])
    return "\n".join(out)


def _join_continuations(text: str) -> List[str]:
    """把 ``\\`` 续行的 Tcl 命令合成单行，返回命令列表（按 `;` 与换行切分）。"""
    # 先合并反斜杠续行
    merged = re.sub(r"\\\s*\n\s*", " ", text)
    cmds: List[str] = []
    for chunk in re.split(r";|\n", merged):
        line = chunk.strip()
        if line:
            cmds.append(line)
    return cmds


def _objects_of(cmd: str, kind: str) -> List[str]:
    """提取 ``[get_<kind> {...}]`` 里的对象名列表（去引号/花括号）。"""
    names: List[str] = []
    for m in _GET_RE.finditer(cmd):
        if m.group(1).lower().rstrip("s") != kind.lower():
            continue
        body = m.group(2).strip()
        # get_ports -of_objects ... 这类嵌套简单跳过（无法静态解析）
        if body.startswith("-"):
            continue
        body = body.strip("{}").strip('"')
        for tok in re.split(r"[\s{}]+", body):
            tok = tok.strip().strip("{}\"'")
            if tok:
                names.append(tok)
    return names


def _switch_value(cmd: str, switch: str) -> Optional[str]:
    """取 ``-switch value`` 的值；value 可以是花括号/引号包裹的。"""
    m = re.search(rf"-{switch}\s+(\S+)", cmd, re.IGNORECASE)
    if not m:
        return None
    return m.group(1).strip("{}").strip('"')


def _all_switches(cmd: str) -> Set[str]:
    return {m.group(1).lower() for m in _CMD_TOKEN_RE.finditer(cmd)}


def _command_name(cmd: str) -> str:
    """取命令首个 token（跳过 ``set_property`` 之类的前缀参数）。"""
    m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)", cmd)
    return m.group(1).lower() if m else ""


def _rtl_port_names(rtl_file: Path) -> Optional[Set[str]]:
    """解析 RTL 顶层端口名。返回 None 表示解析失败（调用方应跳过跨校验）。"""
    try:
        from ..core.sv_parser import parse_sv_file
        mods = parse_sv_file(rtl_file, backend="builtin")
    except Exception:  # noqa: BLE001 —— 解析失败不应让 lint 崩溃
        return None
    if not mods:
        return None
    # 取端口最多的模块当顶层（无层次信息时这是最稳的启发式）
    top = max(mods, key=lambda m: len(getattr(m, "ports", []) or []))
    names = {p.name for p in (getattr(top, "ports", []) or [])}
    return names or None


def _rtl_clock_names(rtl_file: Path) -> Set[str]:
    """从 RTL 里猜哪些端口是时钟：出现在 ``always @(posedge X)`` 的端口名。"""
    try:
        text = rtl_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return set()
    names: Set[str] = set()
    # **代码审查 F-03（P0）**：旧实现把 `always_ff @(posedge clk or negedge rst_n)`
    # 里的 `rst_n` 也当成时钟端口（因为它出现在 negedge 后面）—— 这是标准 RTL
    # 写法，于是带异步复位的设计全部误报 `W114: clock port(s) ['clk','rst_n']`。
    # 判据：只有出现在 **posedge** 后面的才是时钟；negedge 通常是异步复位。
    # （negedge 也可能是时钟下降沿，但那种情况会同时有 posedge 或显式 clk 命名，
    #  下面的命名启发式能补上。）
    for m in re.finditer(r"\bposedge\s+([A-Za-z_][A-Za-z0-9_]*)", text):
        names.add(m.group(1))
    # 也认 `input logic clk` / `input wire aclk` 这类显式声明
    ports = _rtl_port_names(rtl_file) or set()
    for p in ports:
        low = p.lower()
        if (low.startswith(("clk", "clock")) or low.endswith(("clk", "clock"))
                or low in {"clk", "aclk", "pclk", "sclk", "hclk", "fclk"}):
            names.add(p)
    # 再排除看起来像复位的（`rst*` / `*_n` / `reset*`），双保险：
    # 万一 RTL 里写成 `negedge` 之外的形态混进了时钟集合。
    names = {n for n in names
             if not re.match(r"^(?:.*_)?(?:rst|reset|arst|nrst|por)(?:_|$)", n.lower())
             and not n.lower().endswith(("_n", "_b"))}
    # 只保留**真实端口**：内部信号不该让 W114 报"时钟端口未被约束"
    if ports:
        names &= ports
    return names


def scan_constraint_file(
    path: Path,
    rtl_ports: Optional[Set[str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """扫描单个约束文件，返回 (findings, stats)。"""
    findings: List[Dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        findings.append({
            "severity": "ERROR", "code": "E100", "path": str(path),
            "message": f"cannot read constraint file: {exc}",
        })
        return findings, {"constraint_file": str(path), "command_count": 0}

    cmds = _join_continuations(_strip_comments(text))
    stats: Dict[str, Any] = {
        "constraint_file": str(path),
        "command_count": len(cmds),
        "create_clock_count": 0,
        "created_clocks": [],
        "referenced_clocks": [],
        "clock_groups": 0,
        "false_paths": 0,
    }

    created: Dict[str, Dict[str, Any]] = {}      # clock name -> info
    created_objects: Dict[str, int] = {}          # target object -> create_clock 次数
    referenced: List[Tuple[str, int, str]] = []   # (clock name, line_no, cmd)
    has_clock_groups = False
    has_false_path = False
    datapath_only_cmds: List[str] = []

    for cmd in cmds:
        name = _command_name(cmd)
        sw = _all_switches(cmd)

        if name == "create_clock":
            stats["create_clock_count"] += 1
            period = _switch_value(cmd, "period")
            # -period 缺失/非法：该时钟会被工具忽略（Vivado: 报 error 但继续）
            if period is None:
                findings.append({
                    "severity": "ERROR", "code": "E101", "path": str(path),
                    "message": "create_clock without -period; the clock is ignored "
                               "and every path through it stays unconstrained.",
                })
            else:
                # **实测误报（约束变体探测）**：真实工程的 `-period` 极少是字面量，
                # 几乎都写成 Tcl 变量或表达式：
                #   set PERIOD 10.0
                #   create_clock -period $PERIOD -name c [get_ports clk]
                #   create_clock -period [expr 1e9/$FREQ] ...
                # 旧实现直接 `float(period)`，对这类写法抛 ValueError -> 报
                # E101「不是正数」。**这是误报**：Tcl 求值后它是合法正数，
                # 工具却把一份完全正确的约束判成错误。误报比漏报更伤 ——
                # 它会让用户学会忽略这个工具的 E101。
                #
                # 修法：只在能**确定**是非法数值时报错。
                #   * 字面量能转 float   -> 按数值判定（<=0 报）
                #   * 看起来是 Tcl 求值  -> 无法静态判定，跳过（不是「通过」，
                #     是「不在本工具的判定范围内」）
                #   * 其它（如 "abc"）   -> 仍报错（那是真的写错了）
                _p_raw = period.strip("{}").strip()
                # `$name` / `[expr ...]` 这类**明显**的 Tcl 求值：无需额外证据。
                _is_tcl_expr = (
                    _p_raw.startswith("$") or _p_raw.startswith("[")
                    or _p_raw.startswith("(") or "[" in _p_raw
                )
                # 裸标识符（如 `-period PERIOD`）只有在**本文件确实用 set 声明过**
                # 时才当变量。否则 `-period abc` 会被误当成变量放过 —— 那是真的
                # 写错了，必须继续报 E101。判据收窄到有证据，而不是「长得像标识
                # 符就放行」。
                if not _is_tcl_expr and re.match(
                        r"^[A-Za-z_][A-Za-z0-9_]*$", _p_raw):
                    if re.search(r"(?m)^\s*set\s+" + re.escape(_p_raw) + r"\s",
                                 text):
                        _is_tcl_expr = True
                try:
                    pv = float(_p_raw)
                    if pv <= 0:
                        raise ValueError
                except ValueError:
                    if _is_tcl_expr:
                        # Tcl 变量/表达式：静态不可判定，不计入错误（也记录统计
                        # 供调用方知道「有 n 个周期未被静态验证」）。
                        stats["periods_not_statically_checked"] = (
                            stats.get("periods_not_statically_checked", 0) + 1)
                        period = None
                    else:
                        findings.append({
                            "severity": "ERROR", "code": "E101", "path": str(path),
                            "message": (f"create_clock -period {period!r} is not a "
                                        f"positive number; the clock is ignored."),
                        })
            ports = _objects_of(cmd, "port")
            pins = _objects_of(cmd, "pin")
            targets = ports + pins
            # 端口存在性校验：拼错端口名时 Vivado 只 warning，报告照常出
            if rtl_ports is not None and ports:
                for p in ports:
                    if p not in rtl_ports:
                        findings.append({
                            "severity": "ERROR", "code": "E100", "path": str(path),
                            "message": (f"create_clock targets port {p!r} which does not "
                                        f"exist in the RTL top-level port list "
                                        f"(closest: {_closest(p, rtl_ports)}). "
                                        f"Vivado/DC only warn and continue, leaving "
                                        f"the design effectively unconstrained."),
                        })
            clk_name = _switch_value(cmd, "name") or (targets[0] if targets else f"clk_{len(created)}")
            if clk_name in created:
                findings.append({
                    "severity": "ERROR", "code": "E103", "path": str(path),
                    "message": (f"duplicate create_clock for {clk_name!r}; the later "
                                f"definition silently overrides the earlier one."),
                })
            # **实测缺陷（约束变体探测）**：E103 旧实现只查「时钟**名**是否重复」，
            # 漏掉了更常见的一类：**同一端口被两个不同名时钟约束**
            #
            #   create_clock -period 10 -name sys_clk  [get_ports clk]
            #   create_clock -period 20 -name sys_clk2 [get_ports clk]   <- 静默覆盖
            #
            # Vivado/DC 对这种写法只警告，后一条覆盖前一条 —— 设计实际跑在 20ns
            # 而不是工程师以为的 10ns，时序报告却"干净"。实测旧实现
            # `x07_dup_clock` 得到 codes=[]（完全静默）。
            #
            # 判据用「目标对象」而非「时钟名」：同端口重复才是 VMware 意义上的
            # 覆盖；不同端口用同名时钟（少见但合法）由上面的 name 分支管。
            _dup_targets = [t for t in targets if t in created_objects]
            if _dup_targets and clk_name not in created:
                _prev_names = [n for n, v in created.items()
                               if any(t in (v.get("targets") or []) for t in _dup_targets)]
                findings.append({
                    "severity": "ERROR", "code": "E103", "path": str(path),
                    "message": (f"duplicate create_clock on target(s) {_dup_targets}; "
                                f"already constrained by "
                                f"{_prev_names or '(an earlier create_clock)'}. "
                                f"The later definition silently overrides the earlier "
                                f"one, so the design runs at a different frequency than "
                                f"intended while the timing report still looks clean."),
                })
            created[clk_name] = {"period": period, "targets": targets}
            for t in targets:
                created_objects[t] = created_objects.get(t, 0) + 1
            stats["created_clocks"].append(clk_name)
            # 记录**目标端口**：W114 问的是「RTL 的时钟端口有没有被约束」，
            # 而不是「有没有一个同时钟名的 -name」。标准写法
            #   create_clock -period 10 -name sys_clk [get_ports clk]
            # 里时钟名是 sys_clk、端口是 clk，只看 created_clocks 会误判 clk 未覆盖
            # （代码审查 F-03，实测 `W114: clock port(s) ['clk']`）。
            stats.setdefault("clock_target_ports", [])
            stats["clock_target_ports"].extend(targets)

        elif name == "create_generated_clock":
            if "-source" not in cmd:
                findings.append({
                    "severity": "ERROR", "code": "E104", "path": str(path),
                    "message": ("create_generated_clock without -source; the generated "
                                "clock cannot be derived and is typically ignored."),
                })
            clk_name = _switch_value(cmd, "name")
            if clk_name:
                created[clk_name] = {"period": None, "generated": True}
                stats["created_clocks"].append(clk_name)
            src = _switch_value(cmd, "source")
            # **代码审查 F-03（P0）**：`-source` 的值常写成 `[get_pins u/Q]`，
            # `_switch_value` 只看第一个 token，于是把字面量 `[get_pins` 塞进
            # referenced -> 误报 `E102: references clock '[get_pins'`（实测复现）。
            # 过滤所有以 `[` 开头的值（那是 Tcl 命令，不是时钟名）。
            if src and not src.strip().startswith("["):
                referenced.append((src.strip("{}"), 0, cmd))
            # `[get_clocks ...]` 展开的对象是时钟名；get_pins/get_ports 不是
            for obj in _objects_of(cmd, "clock"):
                referenced.append((obj, 0, cmd))

        elif name in ("set_false_path", "set_clock_groups"):
            if name == "set_false_path":
                has_false_path = True
                stats["false_paths"] += 1
                _check_broad_false_path(cmd, path, findings)
            else:
                has_clock_groups = True
                stats["clock_groups"] += 1

        elif name in ("set_input_delay", "set_output_delay"):
            # 不带 -clock 的 io delay 不会挂到任何时钟域上
            if "clock" not in sw and "reference_pin" not in sw:
                findings.append({
                    "severity": "WARNING", "code": "W115", "path": str(path),
                    "message": (f"{name} without -clock/-reference_pin; the delay is "
                                f"not associated with any clock and has no effect."),
                })

        # **代码审查 F-03（P0）**：`_all_switches()` 返回的是**去掉前导 `-`**
        # 的开关名，旧代码写成 `if "-datapath_only" in sw` 恒为假 -> W112 是死代码
        # （实测带 `-datapath_only` 的 XDC 零告警）。
        if "datapath_only" in sw:
            datapath_only_cmds.append(cmd)

        # 所有命令里出现过的 -clock / -source 都要登记，稍后对账
        for switch in ("clock", "source"):
            val = _switch_value(cmd, switch)
            if val and not val.startswith("["):
                referenced.append((val.strip("{}"), 0, cmd))
        for obj in _objects_of(cmd, "clock"):
            referenced.append((obj, 0, cmd))

    # --- E102：引用了从未创建的时钟名 ---
    # create_clock 的 -name 就是时钟名；目标对象名也可作为隐式时钟名。
    valid_clock_names = set(created) | set(created_objects)
    for ref, _ln, _cmd in referenced:
        ref_norm = ref.strip("{}").strip()
        if not ref_norm:
            continue
        # `[get_clocks ...]` 已展开成对象名；跳过 all_clocks 之类集合
        if ref_norm.lower().startswith("all_"):
            continue
        if ref_norm not in valid_clock_names:
            findings.append({
                "severity": "ERROR", "code": "E102", "path": str(path),
                "message": (f"constraint references clock {ref_norm!r} which was never "
                            f"created by create_clock/create_generated_clock "
                            f"(known: {sorted(valid_clock_names)[:6]}). "
                            f"The constraint is silently dropped."),
            })

    # --- W110：整个文件没有 create_clock ---
    if stats["create_clock_count"] == 0:
        findings.append({
            "severity": "WARNING", "code": "W110", "path": str(path),
            "message": ("no create_clock in this constraint file; every path is "
                        "unconstrained and a 'clean' timing report means nothing."),
        })

    # --- W112：-datapath_only 掩码 CDC 却没声明时钟组 ---
    if datapath_only_cmds and not (has_clock_groups or has_false_path):
        findings.append({
            "severity": "WARNING", "code": "W112", "path": str(path),
            "message": ("set_max_delay -datapath_only used without any set_clock_groups "
                        "or set_false_path; cross-domain paths are masked rather than "
                        "declared asynchronous."),
        })

    stats["referenced_clocks"] = sorted({r for r, _, _ in referenced})
    return findings, stats


def _closest(word: str, candidates: Set[str]) -> str:
    """给拼写错误一个最接近的候选（简单的编辑距离）。"""
    best, best_d = "", 10 ** 9

    def _d(a: str, b: str) -> int:
        if abs(len(a) - len(b)) > 3:
            return 10 ** 8
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            cur = [i]
            for j, cb in enumerate(b, 1):
                cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                               prev[j - 1] + (ca != cb)))
            prev = cur
        return prev[-1]

    for c in candidates:
        d = _d(word.lower(), c.lower())
        if d < best_d:
            best, best_d = c, d
    return best if best_d <= 3 else "no close match"


def _check_broad_false_path(cmd: str, path: Path, findings: List[Dict[str, Any]]) -> None:
    """检测两端通配的 false path —— 把整块设计时序全放过。"""
    low = cmd.lower().replace(" ", "")
    broad_from = any(t in low for t in ("[all_clocks]", "[all_registers]", "[get_clocks*]",
                                        "all_registers", "all_clocks"))
    if low.count("all_clocks") >= 2 or low.count("all_registers") >= 2:
        findings.append({
            "severity": "WARNING", "code": "W111", "path": str(path),
            "message": ("set_false_path with all_clocks/all_registers on both sides "
                        "waives essentially the entire design's timing; use "
                        "set_clock_groups or a specific -from/-to instead."),
        })
    elif broad_from and "-to" in low:
        findings.append({
            "severity": "WARNING", "code": "W111", "path": str(path),
            "message": ("set_false_path uses a wildcard collection "
                        "(all_clocks/all_registers); verify this is intentional."),
        })


def _collect_constraint_files(target: Path) -> List[Path]:
    if target.is_file():
        return [target]
    files: List[Path] = []
    for f in sorted(target.rglob("*")):
        if not f.is_file():
            continue
        if "__pycache__" in f.parts or ".git" in f.parts:
            continue
        if f.suffix.lower() in _CONSTRAINT_SUFFIXES:
            files.append(f)
    return files


def tool_lint_constraints(
    constraint_path: str,
    rtl_file: Optional[str] = None,
    strict: bool = False,
) -> Dict[str, Any]:
    """Static anti-silent-pass lint for XDC/SDC timing constraint files.

    Args:
        constraint_path: 单个 .xdc/.sdc 文件，或包含约束文件的目录（递归）。
        rtl_file: 可选 RTL 顶层文件；给出后启用 E100（端口存在性跨校验），
            这是本工具最有价值的一项 —— 拼错端口名是「约束全空转」最常见原因。
        strict: 为 True 时 warning 也导致 ``ok=False``。
    """
    p = Path(constraint_path)
    if not p.exists():
        return err_result("lint_constraints", f"Constraint path not found: {constraint_path}")

    rtl_ports: Optional[Set[str]] = None
    rtl_clocks: Set[str] = set()
    if rtl_file:
        rp = Path(rtl_file)
        if not rp.is_file():
            return err_result("lint_constraints", f"RTL file not found: {rtl_file}")
        rtl_ports = _rtl_port_names(rp)
        rtl_clocks = _rtl_clock_names(rp)
        if rtl_ports is None:
            return err_result("lint_constraints",
                              f"cannot parse RTL ports from {rtl_file}; the E100 "
                              f"port-existence cross-check would be meaningless, "
                              f"refusing to report a clean result.")

    files = _collect_constraint_files(p)
    findings: List[Dict[str, Any]] = []
    per_file: List[Dict[str, Any]] = []
    for f in files:
        f_findings, f_stats = scan_constraint_file(f, rtl_ports)
        findings.extend(f_findings)
        per_file.append(f_stats)

    scanned_anything = bool(files)
    if not scanned_anything:
        findings.append({
            "severity": "WARNING",
            "code": "W113",
            "path": str(p.resolve()),
            "message": ("no constraint file (*.xdc/*.sdc/*.tcl) found under the "
                        "target path; nothing was checked. Pass the file path "
                        "directly to lint it."),
        })

    # E105（fail-closed）：**整个被扫描集合**一个 create_clock 都没有。
    # 单文件 W110 只是 warning —— 把一个设计的约束拆到多个 xdc 里是合法写法，
    # 单个文件没有 create_clock 很正常。但如果调用方给的全部约束文件加起来
    # 都没有任何时钟约束，那每一条路径都是 unconstrained：
    #   * set_input_delay -clock ... 全部引用不存在的时钟
    #   * 时序报告 WNS/TNS = 0.000，看起来完美
    # 这时必须 fail-closed，否则本工具就退化成「复述语法错误」的摆设。
    _total_clocks = sum(s.get("create_clock_count", 0) for s in per_file)
    if scanned_anything and _total_clocks == 0:
        findings.append({
            "severity": "ERROR", "code": "E105",
            "path": str(p.resolve()),
            "message": (f"none of the {len(files)} scanned constraint file(s) "
                        f"contains a create_clock; every timing path is "
                        f"unconstrained and any 'clean' timing report is "
                        f"meaningless. If clocks are defined in another file, "
                        f"pass the directory or that file instead."),
        })

    # W114：RTL 里有没被任何 create_clock 覆盖的时钟端口 —— 只在有 RTL 时做，
    # 避免纯文本模式下瞎猜。
    if rtl_clocks:
        all_created = [c for s in per_file for c in s.get("created_clocks", [])]
        # `create_clock` 的**目标端口**也算已覆盖（见上方 stats 注释）
        all_targets = [c for s in per_file
                       for c in (s.get("clock_target_ports") or [])]
        _referenced = set(sum([s.get("referenced_clocks", []) for s in per_file], []))
        uncovered = sorted(c for c in rtl_clocks
                           if c not in all_created and c not in all_targets
                           and c not in _referenced)
        if uncovered:
            findings.append({
                "severity": "WARNING", "code": "W114",
                "path": str(p.resolve()),
                "message": (f"clock port(s) {uncovered} found in RTL but no "
                            f"create_clock constrains them; their paths are "
                            f"unconstrained."),
            })

    # 去重：同一命令里的 `-clock x` 与 `[get_clocks x]` 会各登记一次同一个
    # 时钟名，实测 references 一个不存在的时钟会报两条完全相同的 E102。
    _seen: Set[Tuple[str, str]] = set()
    _uniq: List[Dict[str, Any]] = []
    for _f in findings:
        _k = (_f["code"], _f["message"])
        if _k not in _seen:
            _seen.add(_k)
            _uniq.append(_f)
    findings = _uniq

    errors = [x for x in findings if x["severity"] == "ERROR"]
    warnings = [x for x in findings if x["severity"] == "WARNING"]
    clean = not errors and (not strict or not warnings) and scanned_anything

    data = {
        "target_path": str(p.resolve()),
        "rtl_file": str(Path(rtl_file).resolve()) if rtl_file else None,
        "rtl_ports_checked": len(rtl_ports) if rtl_ports else 0,
        "scanned_constraint_files": len(files),
        "scanned_anything": scanned_anything,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "clean": clean,
        "total_create_clock_count": _total_clocks,
        "files": per_file,
        "findings": findings,
    }

    if not clean:
        return err_result(
            "lint_constraints",
            f"Constraint lint failed with {len(errors)} error(s) and "
            f"{len(warnings)} warning(s).",
            data=data,
            diagnostics=findings,
        )
    return ok_result("lint_constraints", data, diagnostics=warnings)


if __name__ == "__main__":
    import sys

    from ..cli import run_single_tool

    raise SystemExit(run_single_tool("lint_constraints", sys.argv[1:]))

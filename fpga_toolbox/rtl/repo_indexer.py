"""Tools 1 & 2: Syntax-aware RTL repo indexing and BFS transitive dependency resolution."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

if __package__ in (None, ""):
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))
    __package__ = "fpga_toolbox.rtl"

from ..core.sv_parser import SVModuleAST, parse_sv_file, slang_instantiation_targets, sv_tokenize
from ..core.types import err_result, ok_result
from .vhdl_parser import VHDL_EXTS, parse_vhdl_file

RTL_EXTS = {".v", ".sv", ".vh", ".svh"}

#: 索引时**默认跳过**的目录名。
#:
#: ## 为什么必须剪枝（实测）
#:
#: 旧实现是 `root.rglob("*")`，而且**调了两次**（Verilog 一次、VHDL 一次），
#: 各自完整遍历整棵树。真实大项目里 `build/` / `obj_dir/` / `.git/` 的体积
#: 远超源码：
#:
#:     500 个 rtl/*.sv + 20000 个 build/*.v + 3000 个 .git/objects/*
#:     -> index_repo 跑 **10 分钟仍未结束**
#:
#: 原因不只是"多读文件"：`build/` 里的 `obj_*.v` 会被当成 RTL，每个都走
#: `read_text` + `parse_sv_file`（正则 + AST 构建）。这属于审计原文点名的
#: 「大规模索引开销」，也是真实项目里最常见的"工具一跑就卡死"场景。
#:
#: 剪枝比"扫完再过滤"快一个数量级：`os.walk` 遇到命中目录直接不进去，
#: 连 `stat` 都不发生。
_DEFAULT_IGNORE_DIRS = frozenset({
    ".git", ".svn", ".hg",
    "build", "build_dir", "obj_dir", "obj", "out",
    "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "venv", ".venv", "env", ".tox",
    "target", "dist", ".cache",
})


def _walk_source_files(root: Path, ignore_dirs: Optional[Set[str]] = None,
                       pruned_out: Optional[List[str]] = None) -> List[Path]:
    """遍历 `root` 下的**源码文件**，剪掉构建/版本控制/缓存目录。

    一次遍历同时返回所有后缀（Verilog 与 VHDL），旧实现为两类后缀各跑一次
    `rglob`，等于把整棵树遍历两遍。

    剪枝判据用**目录名**而不是路径前缀：真实工程里 `ip_a/build` 与
    `ip_b/build` 都要跳过，而写成路径前缀就得枚举所有可能的前缀组合。
    """
    import os as _os

    ignored = _DEFAULT_IGNORE_DIRS if ignore_dirs is None else set(ignore_dirs)
    found: List[Path] = []
    for dirpath, dirnames, filenames in _os.walk(root):
        # 原地修改 dirnames 才是"剪枝"：os.walk 不会再进入这些子目录。
        _pruned = [d for d in dirnames if d in ignored]
        if _pruned and pruned_out is not None:
            for _pd in _pruned:
                pruned_out.append(str(Path(dirpath) / _pd))
        dirnames[:] = [d for d in dirnames if d not in ignored
                       and not d.startswith(".fpga_toolbox")]
        _dp = Path(dirpath)
        for fn in filenames:
            _sfx = Path(fn).suffix.lower()
            if _sfx in RTL_EXTS or _sfx in VHDL_EXTS:
                found.append(_dp / fn)
    return found
# **VHDL 也必须扫**（用户审计第 3 条：VHDL 无法打桩）。真实 FPGA 工程里 IP
# 常以 VHDL 交付，而旧实现只认 Verilog —— 一个 `fifo_ctrl.vhd` 里的 entity
# 被 Verilog 顶层例化时，闭包报 `W102 has no definition in this repo`，
# 把用户引向"去补一个不存在的文件"这条错路（那个 entity 明明就在仓库里）。
#
# 扩展名集合由 `vhdl_parser.VHDL_EXTS` 提供（**唯一定义处**），这里不重复
# 定义：两处各写一份迟早漂移，而漂移的表现是"某些 VHDL 文件悄悄不被扫"，
# 属于最难发现的一类缺陷。RTL_EXTS 保持纯 Verilog 语义不变，因为两者解析器
# 完全不同（`parse_sv_file` 会把 .vhd 当 Verilog 解析并得到垃圾结果）。
HDR_EXTS = {".vh", ".svh"}
_INC_RE = re.compile(r'^\s*`include\s+"([^"]+)"', re.MULTILINE)
# package 定义与 import：SV `import cfg_pkg::*;` 是**编译单元间**的依赖，与
# `include 不同——package 通常在自己的文件里，必须作为独立编译单元一起编译。
# 旧实现完全不索引 package，于是 `resolve_deps` 的 rtl_files/all_files 里少了
# pkg.sv：实测拿这份清单去 Verilator 编译报
# `%Error: user.sv:2:10: Import package not found: 'cfg_pkg'`，而工具报
# closure_is_complete=true / ok=true。
_PKG_DEF_RE = re.compile(r"^\s*package\s+(?:automatic\s+|static\s+)?([A-Za-z_]\w*)", re.MULTILINE)
_PKG_IMPORT_RE = re.compile(r"\bimport\s+([A-Za-z_]\w*)\s*::")
_IFACE_DEF_RE = re.compile(r"\binterface\s+(?:automatic\s+|static\s+)?([A-Za-z_]\w*)")

_NON_INST = {
    "module", "endmodule", "if", "else", "for", "while", "case", "begin", "end",
    "always", "always_ff", "always_comb", "assign", "function", "task", "generate",
    "assert", "property", "input", "output", "inout", "wire", "reg", "logic",
}


def _find_instantiations(src: str, known: Set[str], self_name: str) -> List[str]:
    toks, found, i = sv_tokenize(src), [], 0
    n = len(toks)
    while i < n:
        t = toks[i]
        if t.kind == "IDENT" and t.value in known and t.value != self_name and t.value not in _NON_INST:
            j = i + 1
            if j < n and toks[j].value == "#":
                j += 1
                if j < n and toks[j].value == "(":
                    depth = 0
                    while j < n:
                        depth += 1 if toks[j].value == "(" else (-1 if toks[j].value == ")" else 0)
                        j += 1
                        if depth == 0:
                            break
            if j + 1 < n and toks[j].kind == "IDENT" and toks[j + 1].value == "(":
                if t.value not in found:
                    found.append(t.value)
        i += 1
    return found


def _parse_param_override(block: str) -> Dict[str, Any]:
    """解析例化处的 `#(.NAME(value), ...)` 参数覆盖。

    返回 `{参数名: 值}`，值是 int（能解析成常量）或 str（原样保留表达式）。
    解析不出的名字**保留原文**而不是丢弃 —— "用了某个宏/包常量"这件事本身
    就是有用信息（调用方至少知道该参数被覆盖了）。

    ## 为什么需要这个（用户审计第二部分第三条）

    同一个子模块在不同父模块里可能以**不同参数**例化：

        child #(.DATA_W(64), .CH_NUM(4)) u_big (...);   // 64 位 / 4 通道
        child #(.DATA_W(32), .CH_NUM(1)) u_small (...); // 32 位 / 1 通道

    而 `index_repo` 的 `parameters` 字段只记录模块声明处的**默认值**
    （`DATA_W=8`）。LLM 做接口分解时若按默认值算位宽，就会把 64 位的数据
    通路当成 8 位 —— 生成的激励位宽全错，而所有中间步骤都报成功。

    这是"扁平端口列表"之外的另一条信息缺失：**同一个模块名在不同上下文里
    是不同的硬件**。
    """
    out: Dict[str, Any] = {}
    if not block or not block.strip():
        return out
    # 按顶层逗号切分（括号内的逗号不算 —— 表达式里可能有函数调用）
    parts: List[str] = []
    depth = 0
    cur: List[str] = []
    for ch in block:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    if cur:
        parts.append("".join(cur))

    for part in parts:
        piece = part.strip()
        if not piece:
            continue
        m = re.match(r"^\.?\s*([A-Za-z_]\w*)\s*\(\s*(.*?)\s*\)\s*$", piece, re.DOTALL)
        if m:
            name, val = m.group(1), m.group(2).strip()
        else:
            # 位置式 `#(64, 4)` —— 没有名字，只能按顺序记，调用方无从对应。
            # 不猜顺序（真实模块的参数顺序要看声明），返回空并让调用方知道
            # 这个实例的参数无法归属。
            return {"__positional__": True}
        if not name:
            continue
        # 常量求值：纯数字或带引号的 SV 字面量
        try:
            out[name] = int(val, 0)
        except (TypeError, ValueError):
            out[name] = val
    return out


def _find_instantiation_params(body: str, known: Set[str],
                               self_name: str) -> Dict[str, List[Dict[str, Any]]]:
    """从模块体里提取 `{子模块: [{instance, params}, ...]}`。

    与 `_find_instantiations` 用同一套 token 扫描，但保留**每个实例**的
    参数覆盖。同一个子模块被多次例化时返回多个条目 —— 这正是需要的信息
    （不同实例可能有不同参数）。
    """
    toks = sv_tokenize(body)
    result: Dict[str, List[Dict[str, Any]]] = {}
    i, n = 0, len(toks)
    while i < n:
        t = toks[i]
        if not (t.kind == "IDENT" and t.value in known
                and t.value != self_name and t.value not in _NON_INST):
            i += 1
            continue
        mod_name = t.value
        j = i + 1
        params: Dict[str, Any] = {}
        if j < n and toks[j].value == "#":
            j += 1
            if j < n and toks[j].value == "(":
                depth = 0
                start_tok = j
                while j < n:
                    depth += 1 if toks[j].value == "(" else (
                        -1 if toks[j].value == ")" else 0)
                    j += 1
                    if depth == 0:
                        break
                block = " ".join(str(x.value) for x in toks[start_tok + 1:j - 1])
                params = _parse_param_override(block)
        # 实例名：`Module inst (` 里的 inst
        if j + 1 < n and toks[j].kind == "IDENT" and toks[j + 1].value == "(":
            inst_name = str(toks[j].value)
            result.setdefault(mod_name, []).append(
                {"instance": inst_name, "params": params})
        i = j + 1 if j > i else i + 1
    return result


def _module_body(name: str, src: str) -> str:
    """提取指定 module 自身的定义体源码（从 `module <name>` 到配对的 `endmodule`）。

    背景（真实踩坑）：有些仓库用 `include` 把多个子模块拼进一个翻译单元
    （如 Single_Cycle_Top.v include 了 PC/ALU/寄存器堆等全部子模块）。此时
    若把整个文件源交给例化扫描，文件里每一个模块都会继承该文件的全部例化
    （叶子模块 ALU/Register_File 被误标成例化了 PC/存储器——那些其实是
    顶层 Single_Cycle_Top 的例化）。

    用 token 的行号定位 module 声明与配对 endmodule，只返回该模块自身
    定义体的源码。找不到时回退到整个文件源（保持旧行为）。
    """
    toks = sv_tokenize(src)
    start = None
    end_line = None
    for k, t in enumerate(toks):
        if start is None:
            if t.kind == "IDENT" and t.value == "module" and k + 1 < len(toks) \
                    and toks[k + 1].kind == "IDENT" and toks[k + 1].value == name:
                start = t.line
        else:
            if t.kind == "IDENT" and t.value == "endmodule":
                end_line = t.line
                break
    if start is None:
        # 该 module 在本文件的原始文本里没有 module 声明 —— 它是通过
        # `include 从别的文件展开进来的（slang 展开后误归到本文件）。
        # 返回空串（不归属任何例化），而不是回退到整个文件源。
        return ""
    # endmodule 找不到（罕见）时取到文件末尾
    lines = src.splitlines()
    end_idx = end_line if end_line is not None else len(lines)
    return "\n".join(lines[start - 1:end_idx])


def _build_index_context(
    filelist: Optional[str],
    defines: Optional[List[str]],
    inc_dirs: Optional[List[str]],
) -> Tuple[Any, List[str]]:
    """合并 filelist + 显式 defines/inc_dirs 为 ProjectContext。"""
    if not filelist and not defines and not inc_dirs:
        return None, []
    from .project_context import ProjectContext
    ctx: Optional[ProjectContext] = None
    warns: List[str] = []
    if filelist:
        ctx, warns = ProjectContext.try_from_filelist(filelist)
    if ctx is None:
        ctx = ProjectContext()
    for d in (defines or []):
        ds = str(d).strip()
        if ds and ds not in ctx.defines:
            ctx.defines.append(ds)
    for inc in (inc_dirs or []):
        ip = Path(inc).resolve()
        if ip not in ctx.include_dirs:
            ctx.include_dirs.append(ip)
    return ctx, warns


def _compute_repo_fingerprint(
    root: Path,
    rtl_files: List[Path],
    vhdl_files: List[Path],
    ctx_sig: Dict[str, Any],
) -> Dict[str, Any]:
    """计算仓库文件指纹（relpath -> [mtime_ns, size, sha256_16]）与上下文签名。"""
    files_fp: Dict[str, List[Any]] = {}
    for fp in rtl_files + vhdl_files:
        try:
            st = fp.stat()
            h = hashlib.sha256(fp.read_bytes()).hexdigest()[:16]
            files_fp[fp.relative_to(root).as_posix()] = [st.st_mtime_ns, st.st_size, h]
        except OSError:
            continue
    return {"version": 1, "context": ctx_sig, "files": files_fp}


def tool_index_repo(
    project_root: str,
    filelist: Optional[str] = None,
    defines: Optional[List[str]] = None,
    inc_dirs: Optional[List[str]] = None,
    use_cache: bool = False,
    cache_path: Optional[str] = None,
    ignore_dirs: Optional[List[str]] = None,
) -> Dict[str, Any]:
    root = Path(project_root)
    if not root.is_dir():
        return err_result("index_repo", f"Directory not found: {project_root}")

    _ctx, _ctx_warnings = _build_index_context(filelist, defines, inc_dirs)
    _ctx_sig = {
        "filelist": str(Path(filelist).resolve()) if filelist else None,
        "defines": list(_ctx.defines) if _ctx else [],
        "inc_dirs": [str(d) for d in _ctx.include_dirs] if _ctx else [],
    }

    # Verilog/SV 与 VHDL 分开收集：两者解析器完全不同，混在一个列表里会让
    # `parse_sv_file` 去解析 .vhd（得到垃圾 AST）或反过来。`rtl_files` 保持
    # 纯 Verilog 语义（下游大量代码依赖它），VHDL 单独一份。
    # 一次遍历 + 剪枝（见 `_walk_source_files` 的实测数据）。
    #
    # `ignore_dirs` 让调用方**覆盖**默认剪枝集合：
    #   * 不传  -> 用 `_DEFAULT_IGNORE_DIRS`（真实工程的常规形态）；
    #   * 传 []  -> **不剪枝**，扫描全部（布局反常的工程，例如真把 RTL 放在
    #               `build/` 里，或需要索引测试夹具）；
    #   * 传列表 -> 用该列表替换默认集合。
    # 被剪掉的目录会作为 `pruned_dirs` 回执，让调用方知道"索引少了东西"从而
    # 能判断是不是剪错了 —— 静默丢文件比慢更危险。
    _pruned_dirs: List[str] = []
    _ignore: Optional[Set[str]]
    if ignore_dirs is None:
        _ignore = None                       # None -> 用默认集合
    else:
        _ignore = set(ignore_dirs)           # [] -> 空集合 -> 不剪枝
    if _ignore is not None and not _ignore:
        # 显式空列表 = 关闭剪枝。`_walk_source_files` 用 `{}` 也表示"不剪枝"，
        # 但为了语义清晰这里直接传空集合。
        _all_src = _walk_source_files(root, ignore_dirs=set(),
                                      pruned_out=_pruned_dirs)
    else:
        _all_src = _walk_source_files(root, ignore_dirs=_ignore,
                                      pruned_out=_pruned_dirs)
    rtl_files = sorted(p for p in _all_src if p.suffix.lower() in RTL_EXTS)
    vhdl_files = sorted(p for p in _all_src if p.suffix.lower() in VHDL_EXTS)

    _cache_file = Path(cache_path) if cache_path else (root / ".fpga_toolbox_index_cache.json")
    _fingerprint: Optional[Dict[str, Any]] = None
    if use_cache:
        _fingerprint = _compute_repo_fingerprint(root, rtl_files, vhdl_files, _ctx_sig)
        if _cache_file.is_file():
            try:
                _cached = json.loads(_cache_file.read_text(encoding="utf-8"))
                if _cached.get("fingerprint") == _fingerprint and isinstance(_cached.get("data"), dict):
                    _cdata = dict(_cached["data"])
                    _cdata["cache_hit"] = True
                    _cdata["cache_path"] = str(_cache_file.resolve())
                    return ok_result("index_repo", _cdata, diagnostics=list(_cached.get("diagnostics") or []))
            except Exception:      # noqa: BLE001 - 损坏的缓存静默重建
                pass

    sources: Dict[Path, str] = {}
    parsed: List[Tuple[Path, SVModuleAST]] = []
    for fpath in rtl_files:
        sources[fpath] = fpath.read_text(encoding="utf-8", errors="ignore")
        if fpath.suffix.lower() in {".v", ".sv"}:
            parsed.extend((fpath, m) for m in parse_sv_file(fpath, project_ctx=_ctx))

    # ---- VHDL entity 索引（用户审计第 3 条）----
    # 只解析 entity 的**名字与端口**，不建完整 AST：依赖闭包只需要"这个
    # 名字有定义"，厂商黑盒桩只需要"端口形状"。每个 entity 记下定义文件
    # 与解析告警，供 resolve_deps / 调用方判断。
    vhdl_entities: List[Any] = []
    vhdl_warnings: List[str] = []
    for fpath in vhdl_files:
        try:
            _ents = parse_vhdl_file(fpath)
        except Exception as _exc:      # noqa: BLE001 - 单文件坏了不该让索引崩
            vhdl_warnings.append(f"{fpath.name}: VHDL parse failed ({_exc})")
            continue
        for _e in _ents:
            _e.file = str(fpath.relative_to(root).as_posix())
            vhdl_entities.append(_e)
            vhdl_warnings.extend(f"{_e.file}: {w}" for w in _e.warnings)

    known = {m.name for _, m in parsed}
    # VHDL entity 名必须算「已定义」，否则 Verilog 顶层例化 VHDL IP 时
    # 闭包会报假的 "has no definition in this repo"。VHDL 不区分大小写，
    # 但这里 Verilog 例化处是大小写敏感的，所以**两种都收**：
    # 原名 + 小写名，避免 `FIFO_CTRL` 例化 `fifo_ctrl` 被漏判。
    _vhdl_names: Set[str] = set()
    for _e in vhdl_entities:
        _vhdl_names.add(_e.name)
        _vhdl_names.add(_e.name.lower())
    known |= _vhdl_names
    # SV interface 类型名也要算「已定义」：`axi_lite_if slave;` 在 slang CST 里
    # 同样是 HierarchyInstantiation 节点，若不排除会被误报成缺失模块（靶场实测
    # 45 条 W102 里绝大多数是 apb_if / axi_lite_if 这类 interface 声明）。
    iface_defined: Set[str] = set()
    for fpath in rtl_files:
        if fpath.suffix.lower() not in {".v", ".sv", ".vh", ".svh"}:
            continue
        iface_defined.update(_IFACE_DEF_RE.findall(sources[fpath]))
    # **真实工程（实测缺陷）**：这里原本是 `{p.name: relpath}` —— 以 **basename**
    # 为键。真实大项目里多个子 IP 目录常有同名 header（`ip_a/defs.svh` 与
    # `ip_b/defs.svh`），后者**静默覆盖**前者，`ip_a` 的定义在索引里消失。
    # 实测：两个同名 `defs.svh` -> headers 只剩 1 条。
    #
    # 现在按**相对路径**建索引（不丢文件），另给一份 `header_basenames`
    # 便利索引（basename -> [相对路径...]，**列表**保留全部同名文件）。
    # `resolve_deps` 里按 include 字符串匹配时两者都用得上：
    #   带前缀的 include（`inc/defs.svh`）-> 命中 headers 的相对路径
    #   裸 basename（`defs.svh`）        -> 命中 header_basenames，多命中则告警
    headers = {p.relative_to(root).as_posix(): p.relative_to(root).as_posix()
               for p in rtl_files if p.suffix.lower() in {".vh", ".svh"}}
    header_basenames: Dict[str, List[str]] = {}
    for _rel in headers:
        header_basenames.setdefault(Path(_rel).name, []).append(_rel)
    # package 索引：定义文件（相对路径）与「谁 import 了哪个 package」。
    # 参见 _PKG_DEF_RE 处的说明：package 是独立编译单元，必须一起编译。
    package_files: Dict[str, str] = {}
    package_imports: Dict[str, List[str]] = {}
    for _p in rtl_files:
        _src = sources[_p]
        for _pkg in _PKG_DEF_RE.findall(_src):
            package_files.setdefault(_pkg, _p.relative_to(root).as_posix())
        _imps = _PKG_IMPORT_RE.findall(_src)
        if _imps:
            package_imports[_p.relative_to(root).as_posix()] = sorted(set(_imps))
    # header 之间也会互相 `include（`include "b.svh" 里再 `include "a.svh"）。
    # 旧实现只索引「文件名 -> 路径」，没有任何 header 级的 include 关系，于是
    # resolve_deps 只能拿到模块直接 include 的头文件，**传递依赖全丢**：
    # 实测 top.sv -> c.svh -> b.svh -> a.svh 只返回 header_files=["inc/c.svh"]，
    # 调用方 copy_sandbox 照着复制，沙箱里缺 b.svh/a.svh，Verilator 直接
    # `%Error: inc/c.svh:1:10: Cannot find include file: 'b.svh'`，而工具全程
    # ok=True。这里按 header 的仓库相对路径记录它自己的 include 列表，供
    # resolve_deps 做传递闭包。
    # `.sv` 文件也可能被 `include（`include "defs.sv" 里放 helper module 是老项目
    # 常见写法）。这类文件不能同时作为**编译单元**参与构建，否则其中定义的
    # module 会被看到两次：实测 resolve_deps 把 defs.sv 和 top.sv 都列进
    # rtl_files，Verilator 报 `%Error: Exiting due to 1 warning(s)`
    # （MODDUP: Duplicate declaration of module）。旧实现完全不区分「被 include
    # 的源文件」与「独立编译单元」。
    # 这里收集所有被任何文件 `include 的相对路径，rtl_files 里剔除它们；
    # they still appear in all_files (sandbox 需要复制它们)。
    included_files: Set[str] = set()
    _all_inc_targets: List[str] = []
    for _p in rtl_files:
        _all_inc_targets.extend(_INC_RE.findall(sources[_p]))
    _by_name: Dict[str, List[str]] = {}
    for _p in rtl_files:
        _by_name.setdefault(_p.name, []).append(_p.relative_to(root).as_posix())
    _rel_to_path = {q.relative_to(root).as_posix(): q for q in rtl_files}
    # 无法解析的 include：大小写不匹配是最典型的成因，且是**跨平台陷阱** ——
    # `include "defs.svh"` 在 Windows/macOS（大小写不敏感文件系统）能解析，
    # 在 Linux（大小写敏感）解析不了。旧实现静默 skip，于是 resolve_deps 报
    # closure_is_complete=False 却**零诊断**，用户完全不知道原因（实测）。
    unresolved_includes: List[Dict[str, Any]] = []
    # 小写名 -> 真实文件名的映射，用于区分「完全找不到」与「只有大小写不同」
    _lower_names: Dict[str, str] = {}
    for _p in rtl_files:
        _lower_names.setdefault(_p.name.lower(), _p.name)
    for _inc in _all_inc_targets:
        _bn = _inc.replace("\\", "/").rsplit("/", 1)[-1]
        _hit = _rel_to_path.get(_inc) or (_rel_to_path.get(_by_name[_bn][0]) if _bn in _by_name else None)
        if _hit is None:
            _real = _lower_names.get(_bn.lower())
            unresolved_includes.append({
                "requested": _inc,
                "basename": _bn,
                "case_mismatch_of": _real if (_real and _real != _bn) else None,
            })
            continue
        # 只有「非 header 扩展名的源文件被 include」才算异常用法；
        # .vh/.svh 天生就是 header，已经由 header_files 表达。
        if _hit.suffix.lower() not in HDR_EXTS:
            included_files.add(_hit.relative_to(root).as_posix())
    header_includes: Dict[str, List[str]] = {}
    for p in rtl_files:
        if p.suffix.lower() not in {".vh", ".svh"}:
            continue
        rel = p.relative_to(root).as_posix()
        header_includes[rel] = list(dict.fromkeys(_INC_RE.findall(sources[p])))

    # 归属修正：`include 会把子模块展开进顶层文件，导致同一模块出现在多个文件
    # 的解析结果里（如 datapath 同时出现在 datapath.v 和 include 它的
    # top_proc.v）。modules 字典按名去重时「排序靠后的文件覆盖前面的」，会把
    # datapath 错标成 top_proc.v。正确归属应是**原始文本里真正声明
    # `module <name>`** 的文件（_module_body 在该文件能定位到自身定义体）。
    owner: Dict[str, Path] = {}
    # `_module_body` 每次调用都要 sv_tokenize 整份源码。旧实现是
    # `for fpath: for mname in <全部模块名>` —— 即 O(文件数 × 模块数) 次重新
    # tokenize 整个仓库；一个 200 模块 / 100 文件的项目要 tokenize 两万次。
    # 改成每个文件只 tokenize 一次、直接取出它**原始文本里声明**的模块名集合。
    defined_here: Dict[Path, Set[str]] = {}
    for fpath in rtl_files:
        if fpath.suffix.lower() not in {".v", ".sv"}:
            continue
        local: Set[str] = set()
        toks = sv_tokenize(sources[fpath])
        for k, t in enumerate(toks):
            if (t.kind == "IDENT" and t.value == "module" and k + 1 < len(toks)
                    and toks[k + 1].kind == "IDENT"):
                local.add(toks[k + 1].value)
        defined_here[fpath] = local
        for mname in local:
            owner.setdefault(mname, fpath)

    # 未知例化检测：token 启发式只能认出仓库内**已定义**的模块（value in known），
    # 例化一个仓库外的模块（厂商 IP / 加密 IP / 未克隆子模块）会被静默丢弃，
    # 依赖闭包看起来完整、沙箱静默缺文件。放宽启发式又会让 `function int foo(`
    # 之类全误报（实测 106 条噪声）。因此用 slang CST 的 HierarchyInstantiation
    # 精确拿例化目标；slang 不可用时返回 None，退回旧行为且不报未知（宁缺勿噪）。
    cst_cache: Dict[str, Optional[List[str]]] = {}
    unresolved: Dict[str, List[str]] = {}
    modules = {}
    for fp, m in parsed:
        # 只处理「本文件原始文本里真正声明了该 module」的解析结果。
        # `include 让 slang 把子模块展开进顶层文件，于是同一模块会出现两次：
        # (datapath.v, datapath) 和 (top.v, datapath)。旧实现两个都处理，后者
        # 用 top.v 的源码算 instantiated_modules / includes，把 top 的例化与
        # include 结果**覆盖**到 datapath 上（实测 datapath 被错标成
        # includes=["datapath.v"]，而它自己并没有 include 任何东西）。
        # 归属由 owner 决定；不属于本文件的解析结果直接跳过。
        if owner.get(m.name, fp) != fp:
            continue
        if fp not in cst_cache:
            cst_cache[fp] = slang_instantiation_targets(fp)
        cst_targets = cst_cache[fp]
        # _module_body 返回该 module 自身的定义体；对归属正确的文件不会是空串
        # （owner 就是用「_module_body 非空」判定的），但仍保留回退以免空串
        # 让实例化成静默丢失。
        body = _module_body(m.name, sources[fp]) or sources[fp]
        # **CST 结果是权威的，必须优先于启发式**。
        #
        # 启发式（`_find_instantiations`）在 `ifdef 上是瞎的：它把**所有分支**
        # 里出现的模块名都算成例化。实测一个 `ifdef USE_FAST_PATH 的设计：
        #   inc/mode.svh 里 `define USE_FAST_PATH
        #   top 里 ifdef 分支例化 fast_unit，else 分支例化 slow_unit
        # 启发式给出 ['fast_unit', 'slow_unit'] —— 而真实设计**只**例化
        # fast_unit。后果是依赖闭包把 slow_unit 也拖进来：多编译一个无关文件
        # 还是轻的；若两个分支的模块名在仓库里指向不同实现，闭包会包含**错**
        # 的那份，或因为 else 分支引用了已被删除的模块而报假 W102。
        #
        # 旧实现只在 `cst_targets is None` 时才用 CST（即仅用它找未知模块），
        # 有 CST 时仍把启发式结果原样写进 instantiated_modules —— 等于白白
        # 丢掉了 slang 已经算出的正确结论。
        #
        # 新口径：
        #   * CST 可用 -> 直接采用（顺序保留 CST 顺序），只保留仓库内已知的
        #     名字（未知的进 unresolved_instantiations，两条线不重复）；
        #   * CST 不可用（无 slang / 解析失败）-> 退回启发式，行为不变。
        if cst_targets is not None:
            # `instantiated_modules` 的**契约**是"仓库内已知的例化目标"
            # （既有测试 test_regression.py::test_unknown_instantiations_reported
            # 明确断言 `== ["leaf"]`，未知的 vendor_ip 只出现在
            # unresolved_instantiations）。所以这里必须过滤掉未知名字，
            # 不能把 CST 的完整列表直接塞进来。
            insts = [t for t in dict.fromkeys(cst_targets)
                     if t in known and t not in iface_defined]
        else:
            insts = _find_instantiations(body, known, m.name)
        unknown: List[str] = []
        if cst_targets is not None:
            unknown = [
                t for t in cst_targets
                if t not in known and t not in iface_defined and t not in _NON_INST
            ]
        # 例化处的**参数覆盖**（每个实例一份）。与 `parameters`（模块声明
        # 处的默认值）互补：同一个子模块在不同父模块里可能是不同硬件
        # （`DATA_W=64` vs `DATA_W=8`），只看默认值会把位宽算错。
        _inst_params = _find_instantiation_params(body, known, m.name)
        modules[m.name] = {
            "name": m.name,
            "file_path": owner.get(m.name, fp).relative_to(root).as_posix(),
            "port_count": len(m.ports),
            "parameters": m.parameters,
            "instantiated_modules": insts,
            # `{子模块: [{instance, params}, ...]}` —— 子模块**在这个父模块里**
            # 的实际参数。调用方（LLM 分解 / 位宽推算）应优先用它而不是
            # 子模块自己声明的默认值。
            "instantiation_params": _inst_params,
            "unresolved_instantiations": unknown,
            # 归属已按 owner 收敛到「真正定义该 module 的文件」，所以这里的
            # sources[fp] 就是该模块自己的文件，include 不会串味。
            "includes": list(dict.fromkeys(_INC_RE.findall(sources[fp]))),
            "package_imports": package_imports.get(owner.get(m.name, fp).relative_to(root).as_posix(), []),
        }
        if unknown:
            unresolved[m.name] = unknown
    # ---- 重复定义检测 (W058) ----
    # 同一个 module 被**多个文件**各自定义时，索引按文件顺序取第一个当作归属，
    # 其余定义静默消失。但 resolve_deps 会把两个文件都放进 rtl_files，一起交给
    # 编译器就是 `Duplicate declaration of module`（Verilator 默认
    # warning-as-error → 构建失败）。真实成因很常见：目录里残留旧版本文件、
    # `_bak`/`_old` 备份、或从别处拷来的同名模块。
    # 注意排除「include 展开」造成的假重名：被 include 的源文件里的模块会同时
    # 出现在自己文件和 includer 的解析结果里，但 owner 归属只认真正声明处，
    # 这里用「文件是否真的在原文里声明了该 module」过滤。
    dup_defs: Dict[str, List[str]] = {}
    for mname in modules:
        defs: List[str] = []
        for fp in rtl_files:
            src_txt = sources[fp]
            if not re.search(rf"\bmodule\s+{re.escape(mname)}\b", src_txt):
                continue
            rel = fp.relative_to(root).as_posix()
            # 被 include 的文件不是独立编译单元（缺陷 133），不算重复定义
            if rel in included_files:
                continue
            defs.append(rel)
        if len(defs) > 1:
            dup_defs[mname] = sorted(defs)

    diags = [
        {
            "severity": "WARNING",
            "code": "W058",
            "path": mname,
            "message": (
                f"Module '{mname}' is defined in {len(files)} files ({', '.join(files)}). "
                "The index uses the first one, but compiling them together fails with "
                "'Duplicate declaration of module'. Remove the stale/backup copy."
            ),
        }
        for mname, files in sorted(dup_defs.items())
    ]
    # 无法解析的 include 必须给诊断。大小写不匹配尤其重要：在 Windows/macOS
    # （大小写不敏感文件系统）同一份代码能编译，到 Linux 就失败 —— 这是最常见的
    # 跨平台陷阱，而旧实现让它静默表现为「依赖闭包不完整、零诊断」。
    for _u in unresolved_includes:
        _cm = _u.get("case_mismatch_of")
        if _cm:
            diags.append({
                "severity": "WARNING", "code": "W017",
                "path": _u["requested"],
                "message": (f"`include {_u['requested']!r} resolves only on "
                            f"case-INSENSITIVE filesystems: the repo actually has "
                            f"'{_cm}'. This builds on Windows/macOS but FAILS on "
                            "Linux, and the dependency closure will be incomplete."),
            })
        else:
            diags.append({
                "severity": "WARNING", "code": "W101",
                "path": _u["requested"],
                "message": (f"`include {_u['requested']!r} was not found in this "
                            "repo; the dependency closure may be incomplete."),
            })

    diags += [
        {
            "severity": "WARNING",
            "code": "W102",
            "path": mod,
            "message": (
                f"Instantiation of module '{child}' has no definition in this repo; "
                "the dependency closure will not cover it (vendor/encrypted IP?)."
            ),
        }
        for mod, children in sorted(unresolved.items())
        for child in children
    ]
    # 一次索引结束就清掉 slang AST 缓存：批量解析期间命中缓存是收益来源，
    # 跨工具调用复用没有收益且会持有陈旧树（同一进程里文件可能已被改写，
    # 典型场景是 CI 里连续跑多个用例）。
    try:
        from ..core.slang_backend import clear_slang_ast_cache as _clear_ast
        _clear_ast()
    except Exception:            # noqa: BLE001 - 清缓存失败不该影响索引结果
        pass

    for _cw in _ctx_warnings:
        diags.append({"severity": "WARNING", "code": "W101", "path": str(filelist or project_root), "message": _cw})

    # ---- 空索引必须可见（不能"看起来成功"）----
    # 目录存在、但不是 RTL 工程（例如把 `src/` 写成了 `src/hdl/`、或指到了
    # 一个只有脚本的目录）时，旧行为返回 `ok=True` + `modules={}` + **零诊断**。
    # 调用方（尤其 LLM）看到 ok 就会继续往下走，把"路径指错"当成"这个仓库
    # 确实没有模块"，随后 resolve_deps 报 "Module 'x' not found. Available: []"
    # —— 错误暴露在**两步之后**，且指向的是模块名而不是路径。
    #
    # 分两种情形给不同提示，因为排查方向完全不同：
    #   * 一个 RTL 文件都没找到 -> 极可能是路径指错；
    #   * 找到 RTL 却解析出 0 个模块 -> 文件可能是纯宏/注释/加密 IP，
    #     或全部被 `ifdef 挡掉（缺 -D）。
    if not rtl_files:
        diags.append({
            "severity": "WARNING", "code": "W101",
            "path": str(root.resolve()),
            "message": (
                f"No RTL/SystemVerilog files found under {root}. The index is "
                f"empty, so every later lookup (resolve_deps / extract_interfaces) "
                f"will fail with 'module not found'. Check that project_root points "
                f"at the actual HDL root."),
        })
    elif not modules and not vhdl_entities:
        diags.append({
            "severity": "WARNING", "code": "W101",
            "path": str(root.resolve()),
            "message": (
                f"{len(rtl_files)} RTL file(s) were scanned but 0 modules were "
                f"parsed. Typical causes: the files contain only macros/comments, "
                f"the modules are inside `ifdef blocks that need -D defines "
                f"(pass a filelist or defines), or they are encrypted/vendor IP."),
        })

    _result_data: Dict[str, Any] = {
        "project_root": str(root.resolve()),
        "total_rtl_files": len(rtl_files),
        "total_vhdl_files": len(vhdl_files),
        "vhdl_entities": [e.as_dict() for e in vhdl_entities],
        "vhdl_warnings": vhdl_warnings,
        "headers": headers,
        "header_basenames": header_basenames,
        "header_includes": header_includes,
        "included_files": sorted(included_files),
        "packages": package_files,
        "modules": modules,
        "unresolved_instantiations": unresolved,
        "unresolved_includes": unresolved_includes,
        # **被剪掉的目录必须回执**：静默丢文件比慢更危险。调用方看到这个
        # 列表就能判断"是不是剪错了"（例如真把 RTL 放在 build/ 里），
        # 从而改用 `ignore_dirs=[]` 关闭剪枝。
        "pruned_dirs": sorted(set(_pruned_dirs)),
        "pruned_dir_count": len(set(_pruned_dirs)),
    }
    if _ctx is not None:
        _result_data["project_context"] = _ctx.summary()
    if use_cache and _fingerprint is not None:
        _result_data["cache_hit"] = False
        _result_data["cache_path"] = str(_cache_file.resolve())
        try:
            _cache_file.parent.mkdir(parents=True, exist_ok=True)
            _cache_file.write_text(
                json.dumps({"fingerprint": _fingerprint, "data": _result_data, "diagnostics": diags}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass
    return ok_result("index_repo", _result_data, diagnostics=diags)


def _resolve_include(
    inc: str,
    hdrs: Dict[str, str],
    header_basenames: Optional[Dict[str, List[str]]] = None,
) -> Optional[str]:
    """把 ``include 字符串解析成 header 的仓库相对路径；找不到返回 None。

    `headers` 现在按**仓库相对路径**索引（`inc/defs.svh` -> `inc/defs.svh`），
    因为真实大项目里多个子 IP 目录常有同名 header：

        ip_a/defs.svh      `define WIDTH 8
        ip_b/defs.svh      `define WIDTH 16

    旧实现以 **basename** 为键，后者静默覆盖前者 —— `ip_a` 的定义在索引里
    彻底消失（实测）。改成相对路径索引后不再丢文件。

    解析顺序（越具体越优先）：
      1. ``inc`` 本身就是相对路径键            -> 精确命中
      2. ``inc`` 以某键**结尾**（``inc/defs.svh`` 命中 ``rtl/inc/defs.svh``）-> 唯一命中则用
      3. 退回 basename 索引（``defs.svh`` -> [``ip_a/defs.svh``, ``ip_b/defs.svh``]）
         - **唯一命中** -> 用
         - **多个同名** -> 返回 None 并把歧义留给调用方报 W101/W118
           （猜一个会让闭包带上错误的 header，比缺失更危险）
    """
    norm = inc.replace("\\", "/").lstrip("./")
    # 1) 精确命中
    if norm in hdrs:
        return hdrs[norm]
    if inc in hdrs:
        return hdrs[inc]
    # 2) 后缀匹配：`inc/defs.svh` 命中 `rtl/inc/defs.svh`
    suffix_hits = [rel for rel in hdrs if rel == norm or rel.endswith("/" + norm)]
    if len(suffix_hits) == 1:
        return hdrs[suffix_hits[0]]
    if len(suffix_hits) > 1:
        return None          # 歧义：留给调用方报出来
    # 3) basename 索引
    basename = norm.rsplit("/", 1)[-1]
    if header_basenames is not None:
        cands = header_basenames.get(basename) or []
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            return None      # 同名多份，无法裁决
    # 兼容：headers 恰好按 basename 键入的旧形态（外部传入的 repo_index）
    if basename in hdrs:
        return hdrs[basename]
    return None


def _collect_header(
    inc: str,
    hdrs: Dict[str, str],
    hdr_includes: Dict[str, List[str]],
    hdr_set: set,
    missing_inc: List[str],
    seen_hdr: set,
    header_basenames: Optional[Dict[str, List[str]]] = None,
) -> None:
    """收集一个 `include 及其**传递**依赖的 header。

    `include 是文本包含，header 内部还可以再 `include 别的 header
    （``defs.svh`` 里 include ``base.svh`` 是常见写法）。旧实现只收集模块
    直接 include 的那一层，传递依赖全部丢失：调用方（copy_sandbox）照
    ``all_files`` 复制，沙箱里缺被间接引用的 header，编译报
    ``Cannot find include file``，而工具仍返回 ok=True。

    这里做深度优先展开：每解析出一个 header 就把它加入清单，并继续展开它
    自己的 include 列表。``seen_hdr`` 按 header 的 relative path 去重，
    循环 include（a 包含 b、b 又包含 a）不会死循环。
    """
    stack = [inc]
    while stack:
        cur = stack.pop()
        resolved = _resolve_include(cur, hdrs, header_basenames)
        if resolved is None:
            missing_inc.append(cur)
            continue
        if resolved in seen_hdr:
            continue
        seen_hdr.add(resolved)
        hdr_set.add(resolved)
        stack.extend(hdr_includes.get(resolved) or [])


def _stub_rel_set(stub_files: List[str], project_root: Optional[str]) -> Set[str]:
    """把桩文件路径转成仓库相对路径；转不动时保留绝对路径。

    为什么不能直接用 `Path.relative_to`：Windows 上临时目录可能同时以长名与
    8.3 短名（`RUNNER~1`）出现，两者指向同一目录但字符串不同，
    `relative_to` 会抛 `ValueError: ... is not in the subpath of ...`（CI
    windows job 实测）。绝对路径虽然不够整洁，但**可用** —— 调用方按它拷贝
    沙箱同样能拿到文件。宁可输出不漂亮，也不让整个调用失败。
    """
    out: Set[str] = set()
    if not stub_files:
        return out
    root = Path(project_root) if project_root else None
    for x in stub_files:
        px = Path(x)
        if root is not None:
            try:
                out.add(px.relative_to(root).as_posix())
                continue
            except ValueError:
                pass
        out.add(px.as_posix())
    return out


def tool_resolve_deps(
    target_module: str,
    repo_index: Optional[Dict[str, Any]] = None,
    project_root: Optional[str] = None,
    stub_unresolved: bool = False,
    stub_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """解开目标的依赖闭包。

    **厂商原语 / 加密 IP 的 Stub（``stub_unresolved=True``）**：真实 FPGA 工程
    大量例化仓库里没有定义的模块（`MMCME2_BASE`、`xpm_fifo_sync`、`IBUFDS`、
    加密 IP、未 clone 的子模块）。旧行为只报 W102 就停在那里 —— 对"知道有问题"
    有用，对"能跑起来"没用：沙箱里 `%error: Cannot find file containing module`
    直接编译失败。

    开了之后从**例化处**反推端口（方向/位宽），生成端口级空壳模块文件，并把
    它们的路径追加进 ``all_files``，于是「拿这份清单去 copy_sandbox 就能编译」。

    **默认关闭**：桩不是真实行为，静默生成会让「编译通过」掩盖「功能缺失」。
    开了之后 ``stubbed_modules`` 会明确列出桩化了哪些模块。
    """
    if repo_index is None:
        if not project_root:
            return err_result("resolve_deps", "Provide 'repo_index' or 'project_root'.")
        idx = tool_index_repo(project_root)
        if not idx["ok"]:
            return err_result("resolve_deps", idx["error"] or "Indexing failed.")
        repo_index = idx["data"]

    mods, hdrs = repo_index.get("modules", {}), repo_index.get("headers", {})
    hdr_basenames = repo_index.get("header_basenames") or {}
    hdr_includes = repo_index.get("header_includes") or {}
    incl_targets = set(repo_index.get("included_files") or [])
    if target_module not in mods:
        return err_result("resolve_deps", f"Module '{target_module}' not found. Available: {sorted(mods)}")

    closure, seen, edges = [], set(), []
    rtl_set, hdr_set, missing_inc = set(), set(), []
    seen_hdr: set = set()
    q = deque([target_module])
    while q:
        cur = q.popleft()
        if cur in seen:
            continue
        seen.add(cur)
        closure.append(cur)
        info = mods[cur]
        rtl_set.add(info["file_path"])
        for inc in info.get("includes", []):
            # 带路径前缀的 include（inc/defs.svh）也要按 basename 解析到 headers，
            # 否则真实存在的 header 被误报 W101 并漏出 staged 清单（缺陷 102）。
            _collect_header(inc, hdrs, hdr_includes, hdr_set, missing_inc,
                            seen_hdr, repo_index.get("header_basenames"))
        for child in info.get("instantiated_modules", []):
            edges.append({"from": cur, "to": child})
            if child not in seen and child in mods:
                q.append(child)

    # 无法解析的 header：区分「大小写不匹配」与「真不存在」。
    # 大小写不匹配是跨平台陷阱 —— Windows/macOS 能编译、Linux 失败，而旧实现
    # 只报一句 "Header 'x' not found"，用户完全看不出问题在哪。
    _hdr_lower = {h.lower(): h for h in hdrs}
    diags = []
    # **同名 header 歧义**：`include "defs.svh" 而仓库里有多个 `defs.svh` 时，
    # 闭包无法确定该带哪一个。猜一个会带**错的** header（比缺失更危险：编译
    # 能过但宏值不同），所以这里显式报 W118 并把它算进 missing —— 调用方看到
    # 「闭包不完整」而不是一份静默错误的文件清单。
    _ambiguous: List[Tuple[str, List[str]]] = []
    for _inc in sorted(set(missing_inc)):
        _bn = _inc.replace("\\", "/").rsplit("/", 1)[-1]
        _cands = hdr_basenames.get(_bn) or []
        if len(_cands) > 1:
            _ambiguous.append((_inc, sorted(_cands)))
    for _inc, _cands in _ambiguous:
        diags.append({
            "severity": "WARNING", "code": "W118", "path": _inc,
            "message": (f"Header {_inc!r} is AMBIGUOUS: {len(_cands)} files share "
                        f"that name ({', '.join(_cands[:6])}). The dependency "
                        f"closure cannot pick one without guessing, and guessing "
                        f"would compile against a different macro set than "
                        f"intended. Add the full relative path to the `include "
                        f"directive (or fix the -I order) to disambiguate."),
        })
    for _inc in sorted(set(missing_inc)):
        _bn = _inc.replace("\\", "/").rsplit("/", 1)[-1]
        _real = _hdr_lower.get(_bn.lower())
        if any(_inc == a[0] for a in _ambiguous):
            continue          # 已由 W118 报出，不再重复报 W101
        if _real and _real != _bn:
            diags.append({
                "severity": "WARNING", "code": "W017", "path": _inc,
                "message": (f"Header {_inc!r} resolves only on case-INSENSITIVE "
                            f"filesystems: the repo actually has {_real!r}. This "
                            "builds on Windows/macOS but FAILS on Linux."),
            })
        else:
            diags.append({
                "severity": "WARNING", "code": "W101", "path": _inc,
                "message": f"Header {_inc!r} not found.",
            })
    # 透传未知例化：闭包里某个模块例化了仓库外模块时，依赖闭包并不完整
    # （少那些模块的 rtl_files）。只在 index_repo 报 W102 不够——调用方常把
    # repo_index 直接喂给 resolve_deps 拿文件清单去 copy_sandbox，若这里不透传，
    # 它仍然会得到一份「看起来完整」的文件列表。只报闭包内模块的，避免噪声。
    unresolved_in_closure: Dict[str, List[str]] = {}
    for mname in closure:
        kids = mods.get(mname, {}).get("unresolved_instantiations") or []
        if kids:
            unresolved_in_closure[mname] = list(kids)
            for child in kids:
                diags.append({
                    "severity": "WARNING",
                    "code": "W102",
                    "path": mname,
                    "message": (
                        f"Instantiation of module '{child}' has no definition in this repo; "
                        "the dependency closure does not cover it (vendor/encrypted IP?)."
                    ),
                })
    # 语义：rtl_files = 闭包模块的归属文件，**去掉那些已经被闭包内其它
    # 编译单元 include 展开的**。
    #
    # 为什么不是简单地「去掉所有 included_files」：
    # - 目标是 dupinc_top（top.sv include defs.sv，defs.sv 定义 helper_mod，
    #   top 例化 helper_mod）：编译 top.sv 时 include 已把 helper_mod 展开，
    #   再把 defs.sv 当编译单元 → MODDUP 硬失败。所以 defs.sv 应剔除。
    # - 目标是 dup_mod（它只定义在 real.sv 里，而 real.sv 被 wrapper include）：
    #   闭包内**没有**其它编译单元会展开它（wrapper 不在闭包里），剔除会让
    #   rtl_files 变成空列表，调用方拿空清单编译必然失败。此时必须保留。
    #
    # 判据：rtl_files = 闭包归属文件 - (被 include 的文件 ∩ 被其它闭包归属
    # 文件 include 的文件)。
    _closure_files = {mods[_m]["file_path"] for _m in closure if _m in mods}
    # `include 目标既可能是 header（.vh/.svh，在 hdrs 里），也可能是被 include
    # 的源文件（`include "defs.sv"），后者不在 hdrs 里。这里用同一条
    # 「先按相对路径、再按 basename」规则，把两类都解析出来。
    _all_rel = set(incl_targets) | {_p for _p in hdrs.values()}
    _inc_by_closure: Set[str] = set()
    for _m in closure:
        _info = mods.get(_m) or {}
        _owner = _info.get("file_path")
        for _inc in _info.get("includes") or []:
            _resolved = _resolve_include(_inc, hdrs)
            if _resolved is None:
                _bn = _inc.replace("\\", "/").rsplit("/", 1)[-1]
                for _cand in _all_rel:
                    if _cand == _inc or _cand.rsplit("/", 1)[-1] == _bn:
                        _resolved = _cand
                        break
            if _resolved and _resolved != _owner:
                _inc_by_closure.add(_resolved)
    # package 依赖：闭包内任何模块 `import pkg::` 时，定义该 package 的文件
    # 必须一起进 rtl_files/all_files，否则编译报 Import package not found。
    # package 之间也可能互相 import（package 里 import 另一个 package 合法），
    # 因此这里做简单闭包展开。
    _pkg_defs = repo_index.get("packages") or {}
    _pkg_imps = {}
    for _m, _info in mods.items():
        _pi = _info.get("package_imports") or []
        if _pi:
            _pkg_imps[_info.get("file_path")] = _pi
    _pkg_files: Set[str] = set()
    _pkg_todo: List[str] = []
    for _m in closure:
        _info = mods.get(_m) or {}
        for _pkg in _info.get("package_imports") or []:
            _pf = _pkg_defs.get(_pkg)
            if _pf and _pf not in _pkg_files:
                _pkg_files.add(_pf)
                _pkg_todo.append(_pf)
    while _pkg_todo:
        _pf = _pkg_todo.pop()
        for _pkg in _pkg_imps.get(_pf, []):
            _pf2 = _pkg_defs.get(_pkg)
            if _pf2 and _pf2 not in _pkg_files:
                _pkg_files.add(_pf2)
                _pkg_todo.append(_pf2)
    rtl_set |= _pkg_files

    # ---- VHDL entity 的归属文件（用户审计第 3 条）----
    # 闭包里某个 Verilog 模块例化了一个**定义在 .vhd 里**的 entity 时，那个
    # .vhd 必须进 all_files，否则调用方拿这份"看起来完整"的清单去编译，
    # 仍然报 `Cannot find file containing module 'fifo_ctrl'`。
    #
    # 这一步只在"闭包内确实例化了该 entity"时才加文件 —— 不能把仓库里所有
    # VHDL 文件都塞进去：大工程里 VHDL IP 可能几十个，全带上会让构建时间
    # 爆炸，且其中多数与本次编译无关。
    _vhdl_defs: Dict[str, str] = {}
    for _e in (repo_index.get("vhdl_entities") or []):
        _en = _e.get("entity_name")
        _ef = _e.get("file")
        if _en and _ef:
            _vhdl_defs[_en] = _ef
            _vhdl_defs.setdefault(_en.lower(), _ef)
    for _m in closure:
        for _child in (mods.get(_m, {}) or {}).get("instantiated_modules") or []:
            _vf = _vhdl_defs.get(_child) or _vhdl_defs.get(_child.lower())
            if _vf:
                rtl_set.add(_vf)

    # ---- 厂商原语 / 加密 IP 的 Stub ----
    stub_files_generated: List[str] = []
    stubbed_modules: List[str] = []
    stub_warnings: List[str] = []
    if stub_unresolved and unresolved_in_closure:
        try:
            from ..core.sv_parser import parse_sv_file as _psf
            from .vendor_stub import infer_signal_usage, infer_stubs, render_stub_files

            # 收集闭包内模块的源码与端口信息（方向/位宽推断需要）
            _sources: Dict[str, str] = {}
            _widths: Dict[str, Dict[str, int]] = {}
            _inputs: Dict[str, Set[str]] = {}
            _outputs: Dict[str, Set[str]] = {}
            _usage: Dict[str, Dict[str, str]] = {}
            _root = Path(project_root) if project_root else None
            if _root is not None:
                for _mname in closure:
                    _finfo = mods.get(_mname) or {}
                    _rel = _finfo.get("file_path") or ""
                    _fp = (_root / _rel) if _rel else None
                    if _fp is None or not _fp.is_file():
                        continue
                    _txt = _fp.read_text(encoding="utf-8", errors="ignore")
                    _sources[_rel] = _txt
                    # 用解析器拿端口方向与位宽（比正则可靠）
                    _wmap: Dict[str, int] = {}
                    _ins: Set[str] = set()
                    _outs: Set[str] = set()
                    try:
                        for _pm in _psf(_fp):
                            if _pm.name != _mname:
                                continue
                            for _pt in _pm.ports:
                                _wmap[_pt.name] = _pt.width or 1
                                if _pt.direction == "input":
                                    _ins.add(_pt.name)
                                elif _pt.direction == "output":
                                    _outs.add(_pt.name)
                    except Exception:      # noqa: BLE001
                        # 尽力补全端口方向/位宽（用于 stub 生成与驱动）。这是
                        # **辅助信息**：失败时 _widths/_ins/_outs 留空，下游
                        # 按缺省宽度处理，不影响模块发现与依赖闭包等主结论。
                        # 单个子模块文件解析失败不该阻断整个闭包构建。
                        pass
                    _widths[_mname] = _wmap
                    _inputs[_mname] = _ins
                    _outputs[_mname] = _outs
                    _usage[_mname] = infer_signal_usage(_txt)

            _stubs = infer_stubs(_sources, unresolved_in_closure,
                                 widths=_widths, module_dirs=_inputs,
                                 module_outputs=_outputs, module_usage=_usage)
            for _sn, _sv in _stubs.items():
                stub_warnings.extend(f"{_sn}: {w}" for w in _sv.warnings)

            # 写到 stub_dir（默认写进项目根的 .fpga_toolbox_stubs/，避免污染 RTL）
            _outdir = Path(stub_dir) if stub_dir else (
                (_root / ".fpga_toolbox_stubs") if _root is not None
                else Path(tempfile.mkdtemp(prefix="ftb_stubs_")))
            _outdir.mkdir(parents=True, exist_ok=True)
            for _fn, _content in render_stub_files(_stubs).items():
                _dst = _outdir / _fn
                _dst.write_text(_content, encoding="utf-8")
                stub_files_generated.append(str(_dst.resolve()))
            stubbed_modules = sorted(_stubs)
        except Exception as _exc:      # noqa: BLE001 - 桩生成失败不该打死闭包
            stub_warnings.append(f"stub generation failed: {_exc}")

    return ok_result("resolve_deps", {
        "target_module": target_module,
        "target_file": mods[target_module]["file_path"],
        "dependency_closure": closure,
        "dependency_edges": edges,
        "unresolved_instantiations": unresolved_in_closure,
        # **完整性判据必须含 header**：旧实现只看「有没有未解析的实例化」，
        # 于是缺 header（W101）或有同名歧义（W118）时依然报 complete=True ——
        # 调用方拿这份「看起来完整」的清单去 copy_sandbox，沙箱里缺 header
        # 或带错宏，编译失败却看不出是闭包的问题。实测：两个同名 defs.svh +
        # `include "defs.svh" -> W118 + closure_is_complete=True（自相矛盾）。
        "closure_is_complete": (not unresolved_in_closure
                                and not missing_inc),
        # **`closure_is_complete=False` 有两种完全不同的原因**，而布尔值本身
        # 分不出来：缺模块（vendor IP / 加密 IP / 未克隆子模块）与缺口文件
        # （`include 找不到或同名歧义）。
        #
        # 两者对调用方的行动完全不同：
        #   * 缺模块 -> 生成黑盒 stub、或挂载厂商仿真库；
        #   * 缺口文件 -> 修 include 路径、补 -I 顺序、或写完整相对路径消歧义。
        # 只给一个 `False` 会让调用方（尤其 LLM）去猜，而猜错方向的代价是
        # 折腾一轮才发现"原来不是这个问题"。
        #
        # 之前只能靠解析诊断码（W101/W102/W118）反推，这里给出**结构化**原因，
        # 顺序对应"先修哪个"：header 缺失会让模块解析本身失真，所以排前面。
        "closure_incomplete_reasons": (
            (["missing_include"] if missing_inc else [])
            + (["unresolved_instantiation"] if unresolved_in_closure else [])),
        # 被 include 进来的「源文件型 header」（如 `include "defs.sv"）通常不能
        # 作为独立编译单元，否则重复定义 module。但**例外**：当闭包里某个模块
        # 的定义文件本身就是被 include 的那个文件时（目标是 `dup_mod`，它只
        # 定义在 `real.sv` 里，而 `real.sv` 恰好被 wrapper include），把它剔除
        # 会让 rtl_files 变成**空列表** —— 调用方拿空清单去编译必然失败。
        # 因此只剔除「不属于任何闭包模块定义文件」的 include 目标。
        "rtl_files": sorted(rtl_set - (_inc_by_closure & _closure_files)),
        "header_files": sorted(hdr_set),
        # 桩文件也进 all_files：调用方拿这份清单去 copy_sandbox 就能编译。
        #
        # `relative_to` 在 Windows 上可能失败：临时目录会同时以长名与 8.3
        # 短名（`RUNNER~1`）出现，`Path(x).is_relative_to(root)` 对同一目录的
        # 两种写法返回 False（CI windows job 实测 ValueError）。所以这里用
        # try/except 兜底，失败时退回**绝对路径**（仍可用，只是不够整洁）。
        "all_files": sorted(rtl_set | hdr_set | _stub_rel_set(
            stub_files_generated, project_root)),
        "stubbed_modules": stubbed_modules,
        "stub_files": stub_files_generated,
        "stub_warnings": stub_warnings,
    }, diagnostics=diags)


if __name__ == "__main__":
    import sys

    from ..cli import run_single_tool

    # 传了 --target-module 走依赖闭包，否则只建索引
    pick = "resolve_deps" if any(a.startswith("--target-module") or a.startswith("--target_module") for a in sys.argv[1:]) else "index_repo"
    sys.exit(run_single_tool(pick))

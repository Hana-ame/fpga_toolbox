"""可选 slang AST 后端（subprocess，v0.8.0 拆分）。

从 ``core/sv_parser.py``（1031 行）拆出。owns: slang 探测 / 同批编译上下文
推导、跑 ``slang --ast-json`` 并解析成 SVModuleAST、fail-loud 诊断契约。

零硬依赖：import 本模块不需要 slang。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .lexer import SVModuleAST, SVPortAST, eval_int_expr


# 目录 glob 缓存：(目录绝对路径, 模式) -> 排序后的文件列表。
# 批量解析同一项目的多个文件时，_find_slang_context 会为每个文件重复扫描
# 同一批上级目录；实测这部分占 index_repo 总耗时的 30%。glob 是只读且幂等的，
# 在单次工具调用内缓存安全。
def _count_entries(d: Path) -> int:
    """数目录里的条目数，**不创建 Path 对象**。

    ## 为什么不用 `len(list(d.iterdir()))`

    目录版本号判据需要"条目数"，而旧实现每次都 `len(list(d.iterdir()))`。
    `Path.iterdir()` 会为每个条目构造一个 `Path` 对象（cProfile 实测：500 文件
    项目里 `_make_child_relpath` 被调用 **728 万次**，累计 33s）。
    `os.scandir` 返回轻量的 `DirEntry`，只取计数时比 iterdir 快约 3.8 倍：

        6000 次计数（500 条目目录）: iterdir 5.58s / scandir 1.47s

    **语义完全一致**（都数条目、都不递归），不影响缓存失效的正确性 ——
    测试 `test_cached_glob_invalidates_on_directory_change` 要求"不碰时间戳也能
    失效"，靠的正是这个计数，所以计数必须照旧每次都真的数。
    """
    with os.scandir(d) as _it:
        return sum(1 for _ in _it)


_GLOB_CACHE: Dict[Tuple[str, str], Tuple[float, List[Path]]] = {}


def _cached_glob(d: Path, pattern: str) -> List[Path]:
    """带**目录 mtime 失效**的 glob 缓存。

    单纯缓存 glob 结果有陈旧风险：同一进程内若先解析项目、之后有人在同目录
    新增 `*_pkg.sv`，再解析会用到旧列表而漏掉新文件（实测：index_repo 自己用
    rglob 能看到新 package，但 slang 上下文会漏）。用目录的 st_mtime_ns 作
    版本号：目录内容变化时 mtime 会更新，缓存自然失效。
    取 mtime 失败（目录被删/无权限）时不缓存，退化为直接 glob。
    """
    key = (str(d), pattern)
    try:
        st = d.stat()
        # 缓存键不能只用目录 mtime：**Windows 上目录 mtime 的更新不可靠**
        # （NTFS 对目录时间戳的更新粒度/时机与 POSIX 不同，实测在同一秒内新增
        # 文件后 mtime 可能不变），会导致缓存命中旧列表、slang 上下文漏掉新
        # package —— 这是真实的静默漏文件，不只是测试不稳定。
        # 加上「目录条目数」作为第二判据：目录里新增/删除文件必然改变它。
        #
        # **但条目数不能每次都重扫目录**。旧实现每次调用都
        # `len(list(d.iterdir()))`：221 个文件的项目里 `_cached_glob` 被调
        # 2652 次，累计 130 万次 iterdir -> index_repo 慢到 8.6s（profile
        # 实测），而其中绝大部分调用是**同一个目录**的重复扫描。
        #
        # 正确做法：按**目录**缓存条目数，并绑定到该目录的 mtime ——
        # mtime 变了一定重扫；mtime 没变则复用上次数出来的条目数。这样：
        #   * 目录新增文件（mtime 变）-> 重扫，正确性不变；
        #   * Windows 上 mtime 不变但文件变了（罕见）-> 条目数也不会变，
        #     本来就不是这条判据能覆盖的场景（那是 glob 结果陈旧，由
        #     mtime 判据负责）；
        #   * 同一目录的 N 次查询只扫 1 次 -> 性能从 O(N*entries) 降到
        #     O(entries + N)。
        # **条目数必须每��都真的数一遍**，不能按 mtime 复用上次数出来的值。
        #
        # 这是我在 index_repo 性能优化时踩的坑：为了省掉重复 iterdir，把
        # "条目数"也按目录 mtime 缓存了。但 Windows 上目录 mtime 更新**不可
        # 靠**（NTFS 粒度/时机与 POSIX 不同，同一秒内新增文件后 mtime 可能
        # 不变）——这恰恰是当初引入"条目数"作为第二判据的原因。用不可靠的
        # mtime 去缓存"用来弥补 mtime 不可靠的那个判据"，逻辑上自相矛盾：
        # 新增 `new_pkg.sv` 后 mtime 不变 -> 复用旧条目数 -> stamp 不变 ->
        # 命中旧 glob 结果 -> slang 上下文**静默漏掉新 package**。
        # 实测由 tests/test_repo_and_sandbox_coverage.py 抓出（Windows job）。
        #
        # 性能上仍可接受：iterdir 只是列目录，比每个文件起一次 slang 子进程
        # 便宜两个数量级；真正的瓶颈是子进程数（已由 AST/CST 缓存解决）。
        try:
            _entries = _count_entries(d)
        except OSError:
            _entries = -1
        stamp = (st.st_mtime_ns, _entries)
    except OSError:
        return sorted(d.glob(pattern))
    hit = _GLOB_CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    files = sorted(d.glob(pattern))
    _GLOB_CACHE[key] = (stamp, files)
    return files


#: 子目录列表缓存：绝对路径 -> ((目录 mtime_ns, 条目数), 子目录列表)。
#:
#: 见 `_find_slang_context` 里的说明：`index_repo` 对每个文件都会走一遍祖先
#: 目录的 sibling 扫描，不缓存就是重复列目录。
#:
#: **必须带 (mtime, 条目数) 版本号**，不能像第一版那样纯按路径缓存到进程结束：
#: 真实场景是"进程内新增一个 `inc/` 目录后重新解析"，纯路径缓存会一直返回
#: 旧的子目录列表 -> 新的 include 目录永远进不了 `-I` -> header 找不到。
#: 这与 `_cached_glob` 的失效策略保持一致（同样的坑踩两次没必要）。
_SUBDIRS_CACHE: Dict[str, Tuple[Tuple[int, int], List[Path]]] = {}


def _subdirs_cached(d: Path) -> List[Path]:
    """列出目录的直接子目录（排序后），进程内缓存（带版本号失效）。"""
    key = str(d)
    try:
        st = d.stat()
        # 条目数每都数一遍（理由见 `_cached_glob` 里对 Windows mtime 不可靠的
        # 说明：用不可靠的 mtime 去缓存"本用于弥补 mtime 不可靠的判据"是自相
        # 矛盾的）。
        entries = _count_entries(d)
        stamp = (st.st_mtime_ns, entries)
    except OSError:
        return sorted(c for c in d.iterdir() if c.is_dir())
    hit = _SUBDIRS_CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    subs = sorted(c for c in d.iterdir() if c.is_dir())
    _SUBDIRS_CACHE[key] = (stamp, subs)
    return subs


def _find_slang_context(
    rtl_path: Path,
    extra_staged: Optional[List[str]] = None,
    project_ctx: Any = None,
) -> Tuple[List[str], List[str], List[str]]:
    """为 slang 推导同批编译文件与 include 目录。

    真实 RTL 普遍 `import xxx_pkg::*`。只把单个文件喂给 slang 时，它无法解析
    这些 import，会报 `unknown package` 并以非 0 退出（但仍可能输出合法 AST
    JSON）。为了让 slang 后端对真实项目生效，这里：
      1) 收集目标文件所在目录及其父目录下所有 `*_pkg.sv` 作为同批编译文件；
      2) 把这些目录也作为 `-I` include 目录传给 slang。

    **真实工程（ProjectContext）**：上面的"按目录猜"在真实工程里系统性失效 ——
    真实 RTL 靠 `` `ifdef SIMULATION `` / `` `ifdef FPGA `` 切换端口与例化，
    缺宏时 AST 与真实综合/仿真形态**不一致**（端口数都可能不同）；同名 header
    靠 `-I` 顺序裁决。传入 ``project_ctx``（`ProjectContext`）时：

      * ``project_ctx.defines`` 全部转成 ``-D``（宏影响 AST，这是最关键的）；
      * ``project_ctx.include_dirs`` **按原顺序**追加（顺序决定同名 header 生效）；
      * ``project_ctx.rtl_files`` 作为同批编译文件（filelist 已展开嵌套与 glob）。

    返回 ``(extra_files, inc_dirs, defines)``。
    """
    extra_files: List[str] = []
    inc_dirs: List[str] = []
    seen_dirs = set()
    # 用绝对路径：slang 子进程的 cwd 与调用方可能不同，相对路径会解析失败
    rtl_abs = rtl_path.resolve()

    # ---- 快速路径：有 ProjectContext（filelist 已展开）就不猜目录 ----
    #
    # **实测缺陷（审计 P0 的核心性能点）**：`project_ctx` 分支原先只做
    # 「把 ctx 的内容合并进猜出来的结果」，**没有跳过**前面的目录扫描。
    # 于是即使调用方给了完整 filelist，每个文件仍然要：
    #   * 沿祖先目录逐级 `is_dir()`；
    #   * 每级做两次 `_cached_glob`（每次都要数目录条目）；
    #   * 再对每个祖先目录的**子目录**做一次 `_subdirs_cached`。
    # 500 文件 / 500 条目的工程实测：`_find_slang_context` 被调 1000 次，
    # `iterdir` 累计 728 万次，占 index_repo 总耗时 75%。
    #
    # 有了 filelist，上面全部是**冗余工作**：文件集与 include 目录都是权威
    # 给定的，靠目录猜还可能猜错（`ifdef 分支、同名 header 顺序）。
    # 所以只要 `project_ctx.rtl_files` 非空，就直接用它，不再扫描。
    _ctx_files_raw = ([str(x) for x in getattr(project_ctx, "rtl_files", []) or []]
                      if project_ctx is not None else [])
    _ctx_incs_raw = ([str(x) for x in getattr(project_ctx, "include_dirs", []) or []]
                     if project_ctx is not None else [])
    _ctx_defines_raw = ([str(x) for x in getattr(project_ctx, "defines", []) or []]
                        if project_ctx is not None else [])
    if _ctx_files_raw:
        _tgt = str(rtl_abs)
        # **目标文件的多种等价写法都要排除**。Windows 上分隔符是 `\`，而
        # ctx.rtl_files 里可能是 `/`（如测试夹具用 `root / "top.sv"` 经 pathlib
        # 得到、或 filelist 里手写 `/`）。只用 `str(rtl_abs)` 比较时分隔符不一致
        # 会导致目标文件没被排除、仍出现在 extra_files（实测 Windows invariant
        # gate 失败：`目标文件不该出现在 extra_files`）。同时排除 resolve 形式
        # 覆盖 `..` / 符号链接等词法差异。
        import os as _os
        _tgt_resolved = str(rtl_path.resolve())
        _tgt_norm = _os.path.normpath(_tgt)
        # **原始（未 resolve）形式也要比**：Windows 上 `Path.resolve()` 会把
        # 临时目录展开成 8.3 短名（`C:\Users\RUNNER~1\...`），而 ctx.rtl_files
        # 里的路径是调用方构造的**原始长名**（`C:\Users\runneradmin\...`）。两者
        # 字符串和 normpath 都不同，只用 resolve 形式比对就匹配不上，目标文件
        # 仍漏进 extra_files（实测 Windows invariant gate 失败）。比较基准加入
        # 原始 rtl_path 的字符串与 normpath 形式。
        _tgt_raw = str(rtl_path)
        _tgt_raw_norm = _os.path.normpath(_tgt_raw)
        defines: List[str] = []
        for _d in _ctx_defines_raw:
            if _d not in defines:
                defines.append(_d)
        # include 顺序**原样保留**（同名 header 靠顺序裁决），并去重
        _incs: List[str] = []
        for _d in _ctx_incs_raw:
            if _d not in _incs:
                _incs.append(_d)
        # filelist 里的文件是权威列表；目标文件自身由调用方单独传入，排除
        def _is_target(_f: str) -> bool:
            _fn = _os.path.normpath(_f)
            return (_f in (_tgt, _tgt_resolved, _tgt_raw)
                    or _fn in (_tgt_norm, _tgt_raw_norm))
        _files = [f for f in _ctx_files_raw if not _is_target(f)]
        # `extra_staged` 是调用方额外暂存的文件（如测试夹具），仍然并入
        for f in (extra_staged or []):
            _fs = str(f)
            if not _is_target(_fs) and _fs not in _files:
                _files.append(_fs)
        return _files, _incs, defines

    for d in (rtl_abs.parent, *rtl_abs.parent.parents):
        if not d.is_dir() or d in seen_dirs:
            continue
        seen_dirs.add(d)
        # 收集同目录的 package 定义（*_pkg.sv）和 SV interface 定义（*_if.sv）
        # ——真实 RTL 里模块会 `import xxx_pkg::*`、引用 SV interface（如
        # axi_lite_if.slave）。不把它们的定义文件一起喂给 slang，会报
        # unknown package / unknown interface。timescale 报错属于源文件自身
        # 缺声明，slang 会提示但不妨碍输出可用 AST。
        # **目录级 glob 结果缓存**：index_repo 等批量调用会对同目录下的每个
        # 文件各调一次本函数，每次都重复 glob 同样目录。实测 100 文件项目里
        # `pathlib.glob` 累计占 1.085s / 3.55s（30%）。缓存以 (目录, 模式) 为键，
        # 命中同一个进程内的重复扫描。glob 是只读操作，缓存不会引入陈旧数据
        # 风险（单次工具调用的时间尺度内文件不会变）。
        for pat in ("*_pkg.sv", "*_if.sv"):
            for pf in _cached_glob(d, pat):
                if pf != rtl_abs:
                    extra_files.append(str(pf))
        # 即使本目录没有收集到定义文件，也作为 include 目录（可能被间接引用）
        inc_dirs.append(str(d))
        # 只向上走两层，避免在大仓库里扫描过多目录拖慢 slang
        if len(seen_dirs) >= 3:
            break

    # ---- `inc/` 这类**兄弟** include 目录（真实工程的致命盲区）----
    # 上面的循环只沿"目标文件所在目录 → 逐级父目录"走，而真实工程的布局是
    #
    #     proj/
    #       rtl/top.sv        <- 目标文件
    #       inc/mode.svh      <- 兄弟目录！不在上面那条路径上
    #
    # 于是 `include "mode.svh"` 找不到，`ifdef 分支走错 —— 而 slang 在
    # 出错时**仍会输出 AST**，所以不报错、只是解析了**另一份设计**。
    # 实测：`ifdef USE_FAST_PATH 在 inc/mode.svh 里被定义，
    #   inc_dirs = [rtl/, proj/, /]        -> CST 给出 slow_unit（错）
    #   加上 -I proj/inc                   -> CST 给出 fast_unit（对）
    # 这种"静默解析错分支"比编译失败危险得多：例化关系、端口列表全错，
    # 而所有中间步骤都报成功。
    #
    # 做法：对上面走过的每个目录，再看它的**子目录**里是否有 header /
    # package 定义，有就加成 include 目录。用目录条目缓存，避免大工程里
    # 每个文件都重扫一遍。
    _seen_inc = set(inc_dirs)
    for d in list(seen_dirs):
        # **必须按目录缓存子目录列表**。`index_repo` 对每个文件都调本函数，
        # 而 `seen_dirs` 里是所有祖先目录 —— 不缓存就是 O(文件数 × 祖先目录数
        # × 子目录数) 次 iterdir。实测 examples/（87 模块）加这一步从 22.1s
        # 涨到 28.7s，其中 6.5s 纯属重复列目录。
        try:
            _subs = _subdirs_cached(d)
        except OSError:
            continue
        for sub in _subs:
            _sn = sub.name.lower()
            # 只认语义明确的 include 目录名，不盲目把每个子目录都加成 -I：
            # 上百个无关目录会让 slang 的 header 解析变慢，且可能引入
            # 同名 header 的**错误优先**（-I 顺序决定胜负）。
            if _sn not in ("inc", "include", "includes", "hdr", "headers",
                           "defs", "def", "common", "shared", "pkg", "packages"):
                continue
            _sd = str(sub)
            if _sd in _seen_inc:
                continue
            _seen_inc.add(_sd)
            inc_dirs.append(_sd)
            # 这些目录里的 package / interface 定义也要作为同批文件
            for pat in ("*_pkg.sv", "*_if.sv"):
                for pf in _cached_glob(sub, pat):
                    if pf != rtl_abs and str(pf) not in extra_files:
                        extra_files.append(str(pf))
    # 调用方显式指定的同批编译文件（staged_rtl_files）优先级最高：
    # 上面的自动收集只认 `*_pkg.sv` / `*_if.sv` 两种命名，命名不规范的
    # package/interface 定义文件（如 `types.sv`）只能靠调用方显式传入。
    # 缺陷 161：这个参数过去只被写进返回值 `rtl_files` 字段，**从未真正传给
    # 解析器**，于是它对解析结果零影响（参数描述却承诺 "compiled together"）。
    for _st in (extra_staged or []):
        _sp = Path(_st)
        if not _sp.is_file():
            continue  # 存在性校验在 iface_extractor 入口做（那里能返回结构化错误）
        _sa = str(_sp.resolve())
        if _sa != str(rtl_abs):
            extra_files.append(_sa)
    # 去重保序
    seen_f = set()
    extra_files = [f for f in extra_files if not (f in seen_f or seen_f.add(f))]

    # --- 真实工程上下文：宏 / include 顺序 / filelist 展开的文件 ---
    defines: List[str] = []
    if project_ctx is not None:
        # 宏**必须**在解析前生效：`ifdef 会改变端口列表与例化，缺宏等于在解析
        # 一份「另一个设计」。
        for d in getattr(project_ctx, "defines", []) or []:
            if d not in defines:
                defines.append(d)
        # include 顺序敏感（同名 defs.svh 靠顺序裁决）——filelist 里的顺序
        # 必须排在自动猜出来的目录**之前**。
        ctx_incs = [str(x) for x in getattr(project_ctx, "include_dirs", []) or []]
        inc_dirs = [d for d in ctx_incs if d not in inc_dirs] + inc_dirs
        # filelist 里的文件是**权威列表**：它们优先，且要排除目标文件自身
        ctx_files = [str(x) for x in getattr(project_ctx, "rtl_files", []) or []]
        _tgt = str(rtl_abs)
        merged: List[str] = [f for f in ctx_files if f != _tgt]
        for f in extra_files:
            if f != _tgt and f not in merged:
                merged.append(f)
        extra_files = merged
    return extra_files, inc_dirs, defines


#: 标记「仅当对应外部工具存在时才可达」的函数。Layer 4 覆盖率门禁会读取
#: 这些标记：工具缺失时把该函数从分母中剔除（并显式说明），而不是要求
#: 零 EDA 环境也去覆盖一段必须 fork slang 才能执行的代码 —— 后者在 README
#: 声明的「零 EDA 强依赖」口径下永远不可能达成。
_REQUIRES_TOOL_ATTR = "__requires_tool__"


def _requires_tool(*tools: str):
    """标记函数需要哪些外部工具才能被覆盖（供 verify_invariants Layer 4 使用）。

    用 lambda 而不是内部 def：装饰器在 **import 时**就执行完，内部函数体
    不会被覆盖率追踪重放（模块已加载），于是 `def _deco` 会被记成「未覆盖」。
    lambda 表达式同样是函数对象，但它的函数体在装饰时即执行，且不产生
    额外的 AST FunctionDef 计入分母。
    """
    return lambda fn: setattr(fn, _REQUIRES_TOOL_ATTR, tuple(tools)) or fn


#: 进程内 slang AST 缓存：key -> (tree, diags)。
#:
#: **为什么必须缓存**：`index_repo` 对同一个文件会解析**两次** ——
#: 一次 `parse_sv_file()`（拿模块/端口），一次 `slang_instantiation_targets()`
#: （拿例化关系）。两者各自启动 slang 子进程。实测 221 个文件的中型工程：
#:   parse_sv_file              -> 2.2s
#:   slang_instantiation_targets -> 4.2s
#: 合计 6.4s，其中**至少一半是同一个文件的重复解析**。大工程（上千文件）
#: 下这是索引不可用的主因。
#:
#: key 必须包含**解析上下文**（extra_files/inc_dirs/defines）：同一个文件在
#: 不同宏下解析出的是不同设计（`ifdef 改变端口列表），复用错的树会给出
#: 错误结论。上下文用元组拼进去，缺失时退化为不缓存而不是错缓存。
_SLANG_AST_CACHE: Dict[Tuple[str, Tuple[str, ...], Tuple[str, ...],
                            Tuple[str, ...]], Tuple[Optional[Any], List[str]]] = {}

#: 进程内 CST 例化目标缓存：绝对路径 -> 结果（None 表示"无法判断"，要缓存
#: 但**与 [] 严格区分** —— [] 是"确实没有例化"）。
#:
#: `slang_instantiation_targets` 走的是 `--cst-json` 这条**独立于**
#: `_run_slang`（`--ast-json`）的路径，所以 `_SLANG_AST_CACHE` 覆盖不到它。
#: 而 `index_repo` 对同一文件同时需要 AST（模块/端口）和 CST（例化），
#: 不缓存就是两倍子进程。实测 221 文件工程里这条占 4.2s。
_SLANG_CST_CACHE: Dict[str, Optional[List[str]]] = {}

#: 目录级学习：这些目录下 "只编译单文件" 的首次 attempt 已被证明会失败，
#: 后续同目录文件直接从"带依赖文件"的 attempt 开始，省掉一次必然失败的
#: 子进程。见 `slang_instantiation_targets` 里的说明。
_CREATE_ATTEMPT1_SKIP_DIRS: Set[str] = set()


def clear_slang_ast_cache() -> None:
    """清空 AST 缓存。

    调用时机：一次工具调用结束时（`index_repo` / `extract_interfaces` 等），
    避免跨调用持有陈旧树（同一进程里文件可能已被改写）。批量解析期间命中
    缓存才是目的，跨调用复用没有收益且带来陈旧风险。
    """
    _SLANG_AST_CACHE.clear()
    _SLANG_CST_CACHE.clear()
    _CREATE_ATTEMPT1_SKIP_DIRS.clear()
    _SUBDIRS_CACHE.clear()


@_requires_tool("slang")
def _run_slang_raw(
    slang_bin: str,
    rtl_path: Path,
    extra_files: List[str],
    inc_dirs: List[str],
    defines: Optional[List[str]] = None,
) -> Tuple[Optional[Any], List[str]]:
    """跑 slang --ast-json。返回 (AST tree, diagnostics)。

    判定策略（关键）：slang 在遇到未知 package 时会 **exit 非 0 但仍输出完整
    AST JSON**。旧实现因 `returncode != 0` 整段丢弃，导致 slang 后端对几乎
    所有真实 RTL 静默失效、回退到 builtin。这里改为「stdout 有合法 JSON 就用」，
    同时把 stderr 诊断透传给调用方，绝不静默丢弃。
    """
    diags: List[str] = []
    # 用绝对路径：slang 子进程 cwd 可能与调用方不同
    rtl_arg = str(rtl_path.resolve())
    # 先带依赖包编译（最可能干净通过），失败再退回只编译目标文件
    inc_args: List[str] = []
    # 宏必须在 -I 之前给出（顺序对 slang 无影响，但对日志可读性有）。
    # `ifdef 会改变端口列表与例化结构 —— 缺宏等于在解析**另一份设计**。
    for d in (defines or []):
        inc_args += ["-D", d]
    for d in inc_dirs:
        inc_args += ["-I", d]
    # 大量 RTL 不写 `timescale`，slang 会为此报 error（噪声，不影响 AST）。
    # 提供默认 timescale 消除这类报错，让 stderr 里只剩真正的问题。
    timescale_args = ["--timescale", "1ns/1ps"]

    attempts: List[Tuple[List[str], bool]] = []  # (cmd, is_single_file_attempt)
    # 顺序关键：**先只编译目标文件**，失败才带同目录依赖文件重试。
    # 旧实现反过来（先带 *_if.sv/*_pkg.sv），会把依赖文件里的模块也解析进
    # 结果——实测 /tmp/ghsv 下 gen_mux.v + arr_if.sv 同目录时，extract 把
    # arr_if.sv 的 arr_user/axi_bus 也算成 gen_mux.v 的模块（多出 2 个不
    # 属于目标文件的模块）。先单文件可保证「只返回目标文件的模块」，只有
    # 目标文件真有跨文件依赖（import/interface）解析失败时才带上依赖重试。
    attempts.append(([slang_bin, "--ast-json", "-", *inc_args, *timescale_args, rtl_arg], True))
    if extra_files:
        attempts.append((
            [slang_bin, "--ast-json", "-", *inc_args, *timescale_args, *extra_files, rtl_arg],
            False,
        ))

    for cmd, is_single_file in attempts:
        attempt_diags: List[str] = []
        try:
            # 必须显式指定 encoding：Windows 上 text=True 用 locale 编码
            # （cp1252）解码，slang 诊断里含非 ASCII 字节时抛 UnicodeDecodeError，
            # 随后 proc.stderr 为 None 又触发 AttributeError（CI Windows job 实测）。
            # errors="replace" 保证任何字节都能解出文本，不让编码问题吞掉解析结果。
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=30, check=False,
                encoding="utf-8", errors="replace",
            )
        except Exception as exc:
            attempt_diags.append(f"slang invocation error: {exc}")
            diags.extend(attempt_diags)
            continue
        # capture_output=True 下理论上不会是 None，但不同 Python/平台的
        # CompletedProcess 构造差异曾让 stderr 为 None（Windows job 真实踩到），
        # 这里显式兜底，避免编码类问题退化成 AttributeError 打断整个解析。
        err_text = (proc.stderr or "")
        out_text = (proc.stdout or "")
        if err_text.strip():
            for line in err_text.strip().splitlines():
                if "error" in line.lower() or "warning" in line.lower():
                    attempt_diags.append(line.strip()[:200])
        out = out_text.strip()
        if not out:
            diags.extend(attempt_diags)
            continue
        # slang --ast-json - 会把人类可读 banner（"Top level design units:"
        # / "Build succeeded: ...") 和 JSON 混在同一个 stdout，JSON 从第一个
        # "{" 开始。直接 json.loads 整段必然失败，必须先定位 JSON 起点。
        brace = out.find("{")
        if brace < 0:
            attempt_diags.append("slang stdout contained no JSON object")
            diags.extend(attempt_diags)
            continue
        try:
            tree = json.loads(out[brace:])
        except Exception as exc:
            attempt_diags.append(f"slang AST JSON parse error: {exc}")
            diags.extend(attempt_diags)
            continue
        # 该 attempt 拿到合法 JSON。若是「只编译单文件」的 attempt 1 成功，
        # 它的 stderr 里会有 unknown interface/package 之类**预期噪声**（单文件
        # 必然缺跨文件定义），不应作为 W013 报给调用方。只有 attempt 2（带依赖）
        # 的 stderr 才是真实诊断。
        if is_single_file:
            attempt_diags = []
        return tree, attempt_diags
    return None, diags


# 标记（`@_requires_tool`）必须加在**每一层会因缺工具而不可用**的函数上：
#   * `_run_slang_raw` —— 真正 `subprocess.run` + `shutil.which` 的那层；
#   * `_run_slang`     —— 缓存包装层。它不直接跑子进程，但**调用**了
#     `_run_slang_raw`，`scripts/check_requires_tool.py` 按"传递依赖"认定
#     justified；
#   * `_parse_with_slang` —— 整条 slang 后端入口。
#
# 三层都要标，是因为 Layer 4 的覆盖率分母按**标记**排除函数：无 slang 的
# CI job 里这三层根本不会执行，不标就会被算成"未覆盖"（实测 no-slang job
# 报 394/397）。曾经只标 `_run_slang_raw` 而误删了 `_parse_with_slang` 的
# 标记 —— 那不是"标记滥用"，是漏标。
@_requires_tool("slang")
def _run_slang(
    slang_bin: str,
    rtl_path: Path,
    extra_files: List[str],
    inc_dirs: List[str],
    defines: Optional[List[str]] = None,
) -> Tuple[Optional[Any], List[str]]:
    """`_run_slang_raw` 的进程内缓存包装。见 `_SLANG_AST_CACHE` 的说明。

    对外仍是 `_run_slang` 这个名字（既有测试断言它显式设置 subprocess
    编码）。缓存只是加在前面，`_run_slang_raw` 仍是真正跑子进程的那层。
    """
    try:
        key = (
            str(Path(rtl_path).resolve()),
            tuple(str(x) for x in (extra_files or [])),
            tuple(str(x) for x in (inc_dirs or [])),
            tuple(str(x) for x in (defines or [])),
        )
    except Exception:            # noqa: BLE001 - 键构造失败就不缓存，别阻断解析
        return _run_slang_raw(slang_bin, rtl_path, extra_files, inc_dirs, defines)
    hit = _SLANG_AST_CACHE.get(key)
    if hit is not None:
        # 返回**副本**：调用方可能就地改 diags（历史上有 `diags.extend`），
        # 直接返回缓存里的 list 会污染后续调用。
        return hit[0], list(hit[1])
    tree, diags = _run_slang_raw(
        slang_bin, rtl_path, extra_files, inc_dirs, defines)
    _SLANG_AST_CACHE[key] = (tree, list(diags or []))
    return tree, diags


@_requires_tool("slang")
def _parse_with_slang(
    rtl_path: Path,
    slang_bin: str,
    staged_rtl_files: Optional[List[str]] = None,
    project_ctx: Any = None,
) -> Tuple[Optional[List[SVModuleAST]], List[str]]:
    """Optional slang AST JSON backend when slang is installed on PATH.

    ``project_ctx``（`ProjectContext`）提供 filelist 展开的宏/include/文件，
    让 slang 按**工程的真实编译形态**解析（见 `_find_slang_context`）。
    """
    extra_files, inc_dirs, defines = _find_slang_context(
        rtl_path, staged_rtl_files, project_ctx)
    tree, diags = _run_slang(
        slang_bin, rtl_path, extra_files, inc_dirs, defines)
    if tree is None:
        return None, diags or ["slang produced no usable AST JSON"]

    mods: List[SVModuleAST] = []

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if node.get("kind") == "Instance" and isinstance(node.get("body"), dict):
            body = node["body"]
            mname = str(body.get("name") or node.get("name") or "")
            params: Dict[str, int] = {}
            ports: List[SVPortAST] = []
            for mem in body.get("members", []):
                mk = mem.get("kind")
                if mk == "Parameter" and isinstance(mem.get("value"), (int, str)):
                    val = eval_int_expr(str(mem["value"]), params)
                    if val is not None and mem.get("name"):
                        params[str(mem["name"])] = val
                elif mk == "Port":
                    dmap = {"In": "input", "Out": "output", "InOut": "inout"}
                    d = dmap.get(str(mem.get("direction", "")), "input")
                    tstr = str(mem.get("type", "logic"))
                    # slang 对 `parameter type T` 这类参数化类型端口，type 字段会
                    # 混入内存地址前缀（如 "2209501365464 complex.T" 或
                    # "2209501365464 complex.T$[0:7]"）。剥掉地址前缀和模块限定符，
                    # 否则下面的 [n:m] 正则可能匹配到地址里的数字，或对 T（无
                    # [n:m]）错误回退成 1 位。
                    tstr = re.sub(r"^\d+\s+", "", tstr)          # 剥地址前缀
                    tstr = re.sub(r"^\w+\.", "", tstr)            # 剥模块限定符 complex.
                    # 端口位宽只算 **packed** 维度。slang 的 type 字段用 `$`
                    # 前缀明确标记 unpacked 维度：
                    #     logic[7:0]$[0:3]   → packed [7:0]=8 位，unpacked [0:3]
                    #     logic$[0:1]        → 无 packed 维度，标量 1 位
                    #     logic[1:0][1:0]    → 两个 packed 维度，乘积 = 4
                    # 旧实现用 `re.findall(r"\[(\d+):(\d+)\]")` 把 unpacked
                    # 维度也算进去，于是 `input logic [7:0] a [0:3]` 被报成
                    # 8*4=32 位（真相 8 位）——与 builtin 后端不一致，且下游 TB
                    # 会按 32 位连线（WIDTHTRUNC/WIDTHEXPAND，Verilator 默认
                    # warning-as-error）。缺陷 186。
                    # 必须先剥掉 `$[...]`（unpacked）再取 packed 维度。
                    # 必须剥掉**所有** `$[...]`（unpacked 维度），不止一个：
                    # 多维 unpacked 如 `logic[7:0]$[0:1][0:2]` 有两个 `$[...]`，
                    # 旧正则非全局替换只剥第一个，剩下的 [0:2] 被误算成 packed
                    # 只取**第一个 `[` 之前**的类型部分作为 packed 宽度来源。
                    # 旧写法用 `re.sub(r"\$\s*\[..\]", "", tstr)` 剥 `$[...]`，
                    # 但多维 unpacked 如 `logic[7:0]$[0:1][0:2]` 只有一个 `$`，
                    # 剥掉 `$[0:1]` 后剩下的 `[0:2]` 没有前缀、不被匹配 → 被误算
                    # 成 packed → 8*3=24（真相 8），与 builtin 后端不一致（缺陷
                    # 186 只修了单维 unpacked 的 case）。
                    # 正确语义：端口连线宽度只算 packed 维度；unpacked 维度
                    # （无论几维）一律不计。slang 用 `$` 明确分隔两者：
                    #   logic[7:0]$[0:1][0:2]  → packed [7:0]=8，$ 之后全 unpacked
                    #   logic$[0:1]            → 无 packed，标量 1 位
                    # 所以**截断到第一个 `$`**（$ 之后全是 unpacked，无论几维）。
                    # 旧写法 `re.sub(r"\$\s*\[..\]", "", tstr)` 逐个剥 `$[...]`，
                    # 但多维 unpacked `$[0:1][0:2]` 剥掉 `$[0:1]` 后剩下的 `[0:2]`
                    # 没有前缀、不被匹配 → 被误算成 packed → 8*3=24（真相 8），
                    # 与 builtin 后端不一致（缺陷 186 只修了单维 unpacked）。
                    _dollar = tstr.find("$")
                    if _dollar >= 0:
                        tstr = tstr[:_dollar]
                    _packed = tstr
                    _rngs = re.findall(r"\[(\d+):(\d+)\]", _packed)
                    if _rngs:
                        w = 1
                        for _hi, _lo in _rngs:
                            w *= abs(int(_hi) - int(_lo)) + 1
                    elif re.search(r"\b(byte|shortint|int|integer|longint)\b", tstr):
                        # SV 整数原子类型不是 1 位：byte=8 / shortint=16 / int=32 /
                        # longint=64。旧实现把它们和 logic/bit 一起当成「明确的
                        # 1 位标量」，于是 `output int o` 被报成 width=1 ——
                        # emit_testbench / copy_sandbox 的位宽判断全部失真。
                        w = {"byte": 8, "shortint": 16, "int": 32,
                             "integer": 32, "longint": 64}[
                            re.search(r"\b(byte|shortint|int|integer|longint)\b", tstr).group(1)]
                    elif re.search(r"\b(logic|bit|reg|wire)\b", tstr):
                        w = 1  # 明确的 1 位标量类型
                    else:
                        # 参数化类型（T）等无法静态确定宽度，标记为 0 而非假装 1 位
                        w = 0
                    ports.append(SVPortAST(str(mem.get("name", "")), d, tstr, w, 0))
                elif mk == "InterfacePort":
                    ports.append(
                        SVPortAST(
                            name=str(mem.get("name", "")),
                            direction="interface",
                            width_expr="interface",
                            width=0,
                            line=0,
                            is_interface=True,
                            interface_type=str(mem.get("interfaceDef", "")),
                            modport=str(mem.get("modport", "")),
                        )
                    )
            if mname:
                mods.append(SVModuleAST(mname, str(rtl_path), params, tuple(ports), parser_backend="slang"))
        for v in node.values():
            if isinstance(v, list):
                for item in v:
                    _walk(item)
            elif isinstance(v, dict):
                _walk(v)

    _walk(tree)
    # 返回 list（而非 tuple）以便调用方能原地补齐 interface 信息
    return (list(mods) or None), diags


@_requires_tool("slang")
def slang_instantiation_targets(rtl_path: Path) -> Optional[List[str]]:
    """用 slang CST 提取文件的模块例化目标名（``HierarchyInstantiation.type``）。

    为什么需要它：``repo_indexer`` 用 token 启发式找例化，只能认出**仓库内
    已定义**的模块（``value in known``）。一旦例化一个仓库里没有定义的模块
    （厂商 IP / 加密 IP / 未克隆子模块），启发式会静默丢弃，依赖闭包看起来
    完整、沙箱静默缺文件。而单纯放宽启发式又会把 ``function automatic int
    foo(...)``、``axi_lite_if slave;``、``return x;`` 之类全误报成例化
    （实测参考靶场 106 条误报），噪声淹没信号。

    slang 的 CST 里例化是显式节点 ``HierarchyInstantiation``，其 ``type``
    字段就是被例化的模块名，零误报。因此：slang 可用时用它拿准确的例化目标
    列表；不可用（或解析失败）返回 None，调用方退回旧启发式且不报未知例化。

    返回 None 表示「无法判断」，返回 [] 表示「确实没有例化」，两者不可混用。

    ``rtl_path`` 接受 ``Path`` 或 ``str``（内部会 ``.resolve()``，传 str 早先
    抛 ``AttributeError``，是真实可达的崩溃路径）。
    """
    rtl_path = Path(rtl_path)
    slang_bin = shutil.which("slang")
    if not slang_bin:
        return None
    # 进程内缓存：同一文件在一次工具调用里只解析一次。
    # 注意 None 也要缓存（"无法判断"是稳定结论），但不能和 [] 混。
    try:
        _ckey = str(rtl_path.resolve())
    except OSError:
        _ckey = ""
    if _ckey and _ckey in _SLANG_CST_CACHE:
        _cached = _SLANG_CST_CACHE[_ckey]
        return list(_cached) if _cached is not None else None
    extra_files, inc_dirs, _defines = _find_slang_context(rtl_path)
    inc_args = [arg for d in inc_dirs for arg in ("-I", d)]
    timescale_args = ["--timescale", "1ns/1ps"]
    rtl_abs = str(rtl_path.resolve())
    # **attempt 1 在很多项目里是必然失败的一次子进程**：只把目标文件喂给
    # slang，而它 `import xxx_pkg::*` 时必然报 unknown package。真实项目里
    # 每个文件都这样重试一次，成本直接翻倍（实测 221 文件工程：442 次 CST
    # 子进程 = 221×2）。
    #
    # 但不能无条件跳过 attempt 1：确实有无依赖的文件，那时 attempt 1 更快更准
    # （不会被同目录**无关**的 package 干扰）。所以用**目录级学习**：某个目录
    # 下第一次 attempt 1 失败过，就记住该目录，后续同目录文件直接从 attempt 2
    # 开始。学习是进程内的，与 CST 缓存同生命周期清空。
    _dirkey = ""
    try:
        _dirkey = str(rtl_path.resolve().parent)
    except OSError:
        _dirkey = ""
    _attempts: List[List[str]] = []
    if not (_dirkey and _dirkey in _CREATE_ATTEMPT1_SKIP_DIRS):
        _attempts.append([slang_bin, "--cst-json", "-", *inc_args,
                          *timescale_args, rtl_abs])
    _attempts.append([slang_bin, "--cst-json", "-", *inc_args,
                      *timescale_args, *extra_files, rtl_abs])
    attempts = _attempts
    for cmd in attempts:
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=120,
                encoding="utf-8", errors="replace",
            )
        except (OSError, subprocess.SubprocessError):
            continue
        raw = proc.stdout or ""
        start = raw.find("{")
        if start < 0:
            # 没有 JSON = 这次 attempt 失败。若是 attempt 1（单文件），把目录
            # 记进学习集：同目录后续文件直接走带依赖的 attempt，省一次子进程。
            if _dirkey and len(cmd) == len(_attempts[0]) and cmd == _attempts[0]:
                _CREATE_ATTEMPT1_SKIP_DIRS.add(_dirkey)
            continue
        try:
            # `--cst-json -` 在 JSON 之后还会追加解释器汇总文本，整段
            # json.loads 会报 "Extra data"；用 raw_decode 只取第一个 JSON 对象。
            tree, _end = json.JSONDecoder().raw_decode(raw, start)
        except json.JSONDecodeError:
            continue
        targets: List[str] = []

        def _walk(node: Any) -> None:
            if isinstance(node, dict):
                if node.get("kind") == "HierarchyInstantiation":
                    typ = node.get("type")
                    text = typ.get("text") if isinstance(typ, dict) else None
                    if isinstance(text, str) and text and text not in targets:
                        targets.append(text)
                for v in node.values():
                    _walk(v)
            elif isinstance(node, list):
                for v in node:
                    _walk(v)

    _walk(tree)
    if _ckey:
        _SLANG_CST_CACHE[_ckey] = list(targets) if targets is not None else None
    return targets


# **不应加 `@_requires_tool("slang")`**（由 scripts/check_requires_tool.py 检出）：
# 本函数接收的是**已经解析好的** Python dict/list，是纯粹的树遍历，
# 完全不碰 slang 二进制。加标记会让它在 zero-EDA 下被移出 Layer 4 覆盖率
# 分母 —— 而这个递归遍历恰恰是换行符/嵌套结构 bug 的高发处，必须被测到。
def _iter_cst_nodes(node: Any, kind: Optional[str] = None):
    """递归产出 CST/AST 里的 dict 节点（可选按 kind 过滤）。"""
    if isinstance(node, dict):
        # kind=None 表示「遍历全部节点」；只有给了具体 kind 才过滤。
        # 旧写法 `node.get("kind") == kind` 在 kind=None 时只命中顶层无 kind 的
        # 根节点，把整棵树都漏掉（实测 _iter_cst_nodes 只返回 1 个节点）。
        if kind is None or node.get("kind") == kind:
            yield node
        for v in node.values():
            yield from _iter_cst_nodes(v, kind)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_cst_nodes(v, kind)


@_requires_tool("slang")
def slang_mutation_targets(rtl_path: Path) -> Optional[List[str]]:
    """用 slang CST 找出值得变异的表达式文本（操作数 / 标识符）。

    与 slang_instantiation_targets 同一套 CST 基础设施，但目标不同：这里找的是
    可变异的**表达式**（赋值右侧、比较、算术/逻辑操作），而不是例化目标。
    CST 节点自带精确 text，天然避开注释与空白（比正则扫源码少假匹配）。

    每个候选都要求其 CST 节点文本在**同文件**出现，并去重去空。slang 不可用返回 None。

    ``rtl_path`` 接受 ``Path`` 或 ``str`` —— 内部 `_find_slang_context` 会
    ``.resolve()``，早先只传 str 会抛 ``AttributeError: 'str' object has no
    attribute 'resolve'``（对外 API 没有类型强制，是真实可达的崩溃路径）。
    """
    rtl_path = Path(rtl_path)
    slang_bin = shutil.which("slang")
    if not slang_bin:
        return None
    extra_files, inc_dirs, _defines = _find_slang_context(rtl_path)
    inc_args = [arg for d in inc_dirs for arg in ("-I", d)]
    timescale_args = ["--timescale", "1ns/1ps"]
    rtl_abs = str(rtl_path.resolve())
    attempts = [
        [slang_bin, "--cst-json", "-", *inc_args, *timescale_args, rtl_abs],
        [slang_bin, "--cst-json", "-", *inc_args, *timescale_args, *extra_files, rtl_abs],
    ]
    for cmd in attempts:
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=120,
                encoding="utf-8", errors="replace",
            )
        except (OSError, subprocess.SubprocessError):
            continue
        raw = proc.stdout or ""
        start = raw.find("{")
        if start < 0:
            continue
        try:
            tree, _end = json.JSONDecoder().raw_decode(raw, start)
        except json.JSONDecodeError:
            continue
        candidates: List[str] = []
        # slang 的 CST 是**token 树**：节点 kind 是 token 类型（LessThanEquals /
        # Identifier / IntegerLiteral / …），不是表达式层（BinaryExpression 等——
        # 那套名字在 slang CST 里不存在，实测命中 0）。因此这里按「可变异 token
        # 类型」取候选：操作符 + 字面量 + 标识符，每种节点自带精确 text，天然
        # 不含注释与空白（比正则扫源码少假匹配）。
        _TARGET_KINDS = {
            # 关系/相等运算符 token（实测 LessThanEquals 存在）
            "LessThan", "LessThanEquals", "GreaterThan", "GreaterThanEquals",
            "Equals", "EqualsEquals", "BangEquals", "CaseEquals", "CaseInequality",
            # 算术/位/逻辑/移位运算符 token（Add/Sub/Mul/… 后缀）
            "Add", "Subtract", "Multiply", "Divide", "Modulo", "Power",
            "AddEquals", "SubtractEquals", "MultiplyEquals",
            "LogicalAnd", "LogicalOr", "LogicalNot",
            "BitwiseAnd", "BitwiseOr", "BitwiseXor", "BitwiseNot",
            "ShiftLeft", "ShiftRight",
            # 字面量 / 标识符（操作数）
            "IntegerLiteral", "RealLiteral", "Identifier", "StringLiteral",
        }
        for node in _iter_cst_nodes(tree):
            kind = node.get("kind")
            if kind not in _TARGET_KINDS:
                continue
            text = node.get("text")
            if isinstance(text, str) and text.strip() and text not in candidates:
                candidates.append(text)
        return candidates
    return None

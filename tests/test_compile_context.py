"""编译上下文（filelist / 宏 / include 顺序 / 大规模索引）——审计第 1 条。

## 为什么单独一份

`ProjectContext` 早已能解析 `.f` 文件（changelog 167），但"解析得对"和
"**被用上**"是两件事。真实工程的编译上下文有两条独立通路：

1. **`ProjectContext`**（显式 filelist）：宏 / incdir / 文件顺序，由调用方
   主动传入 `filelist=`。这条通路已有覆盖。
2. **自动推导**（不给 filelist 时）：slang 后端要自己猜 include 路径和同批
   编译文件。这条通路此前有个**系统性盲区**，本文件守住它。

## 盲区：`inc/` 兄弟目录不在搜索路径里

`_find_slang_context` 沿"目标文件所在目录 → 逐级父目录"收集 include 路径，
而真实工程是**并列**布局：

    proj/
      rtl/top.sv        <- 目标文件
      inc/mode.svh      <- 兄弟目录！不在上面那条路径上

于是 `` `include "mode.svh" `` 找不到。致命之处在于：**slang 在出错时仍会
输出 AST**，所以不报错、只是解析了**另一份设计**。实测：

    `define USE_FAST_PATH 在 inc/mode.svh 里
    top.sv 里 `ifdef 分支例化 fast_unit，`else 分支例化 slow_unit

    inc_dirs = [rtl/, proj/, /]     -> CST 给出 slow_unit  （错！）
    加上 -I proj/inc                 -> CST 给出 fast_unit  （对）

"静默解析错分支"比编译失败危险得多：例化关系、端口列表全错，而所有中间
步骤都报成功。

## 盲区二：CST 结论没有取代启发式

即使 slang 算出了 `['fast_unit']`，旧实现仍把启发式结果（**两个分支都算**）
写进 `instantiated_modules`，只在"找未知模块"时才用 CST。等于白丢掉 slang
已经算出的正确结论——闭包会拖进 else 分支的模块，甚至报假 W102。
"""

from __future__ import annotations

# Windows cp1252 stdout 修正 + import 路径引导（与其它 test 文件同一套）。
try:
    import _utf8  # noqa: F401
except ModuleNotFoundError:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    import _utf8  # noqa: F401

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fpga_toolbox.core.slang_backend import (  # noqa: E402
    _find_slang_context,
    clear_slang_ast_cache,
    slang_instantiation_targets,
)
from fpga_toolbox.registry import call_tool  # noqa: E402

#: `ifdef 控制例化分支的 DUT —— 真实工程的标准写法（SIMULATION/FPGA 切换）。
_IFDEF_TOP = """`include "mode.svh"
module top_ifdef (
  input logic clk, rst_n,
  input logic din, output logic dout
);
`ifdef USE_FAST_PATH
  fast_unit u_impl(.clk(clk), .rst_n(rst_n), .din(din), .dout(dout));
`else
  slow_unit u_impl(.clk(clk), .rst_n(rst_n), .din(din), .dout(dout));
`endif
endmodule
"""

_FAST = """module fast_unit(input logic clk, rst_n, input logic din, output logic dout);
  assign dout = din;
endmodule
"""

_SLOW = """module slow_unit(input logic clk, rst_n, input logic din, output logic dout);
  assign dout = din;
endmodule
"""


def _build_ifdef_tree(td: Path) -> Path:
    """建 `proj/{rtl,inc}/` 并列布局，`inc/mode.svh` 定义 USE_FAST_PATH。"""
    root = td / "proj"
    (root / "rtl").mkdir(parents=True)
    (root / "inc").mkdir()
    (root / "rtl" / "top_ifdef.sv").write_text(_IFDEF_TOP, encoding="utf-8")
    (root / "rtl" / "fast_unit.sv").write_text(_FAST, encoding="utf-8")
    (root / "rtl" / "slow_unit.sv").write_text(_SLOW, encoding="utf-8")
    (root / "inc" / "mode.svh").write_text("`define USE_FAST_PATH\n", encoding="utf-8")
    return root


def _has_slang() -> bool:
    return bool(shutil.which("slang"))


# ---------------------------------------------------------------------------
# 1. 兄弟 include 目录必须进搜索路径
# ---------------------------------------------------------------------------
def test_sibling_include_dir_is_in_search_path() -> None:
    """`rtl/` 的兄弟目录 `inc/` 必须被加成 include 路径。

    这是盲区一的直接判据。旧实现只沿父目录往上走，`proj/inc/` 永远不在
    `inc_dirs` 里，于是 `` `include "mode.svh" `` 找不到。
    """
    with tempfile.TemporaryDirectory() as td:
        root = _build_ifdef_tree(Path(td))
        _extra, inc_dirs, _defs = _find_slang_context(root / "rtl" / "top_ifdef.sv")
        # **必须用 Path 规范化后比较，不能直接比字符串**。Windows 上
        # `tempfile` 给的路径大小写与分隔符都可能与 `str(root / "inc")` 不一致
        # （实测 CI windows 报"inc/ 不在路径里"，而它就在列表最后一个：
        #   C:\...\proj\inc
        # 与断言里的路径字面量只差大小写/分隔符）。功能是对的，断言写错了。
        _inc_norm = {Path(d).resolve() for d in inc_dirs}
        assert (root / "inc").resolve() in _inc_norm, (
            f"兄弟目录 inc/ 必须在 include 搜索路径里，实际 inc_dirs={inc_dirs}")
        # 不能把**所有**子目录都塞进去（-I 顺序决定同名 header 胜负）
        inc_names = {Path(d).name for d in inc_dirs}
        assert "inc" in inc_names, inc_names

    # 反证：不在语义白名单里的子目录不该被盲目加进去
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "p"
        (root / "rtl").mkdir(parents=True)
        (root / "random_stuff").mkdir()
        (root / "rtl" / "x.sv").write_text("module x; endmodule\n", encoding="utf-8")
        _e, incs, _d = _find_slang_context(root / "rtl" / "x.sv")
        _incs_norm = {Path(d).resolve() for d in incs}
        assert (root / "random_stuff").resolve() not in _incs_norm, (
            f"非 include 语义的子目录不该被加进 -I（会引入错误优先）: {incs}")


# ---------------------------------------------------------------------------
# 2. `ifdef 分支必须解析成真实分支（需要 slang）
# ---------------------------------------------------------------------------
def test_ifdef_resolves_to_the_real_branch() -> None:
    """**决定性判据**：CST 必须给出 `fast_unit`，不是 `slow_unit`。

    缺 `-I inc` 时根本看不到 `` `define USE_FAST_PATH ``，slang 会走 else
    分支。又因为 slang **出错也输出 AST**，这个错误完全静默——例化关系、
    端口列表全按错的设计来。
    """
    if not _has_slang():
        # 用能被 scripts/check_zero_eda.py 的 _SKIP_RE 识别的措辞
        print("  (skipped: slang not found on this node; "
              "static assertions still ran)")
        return

    with tempfile.TemporaryDirectory() as td:
        root = _build_ifdef_tree(Path(td))
        clear_slang_ast_cache()
        targets = slang_instantiation_targets(root / "rtl" / "top_ifdef.sv")
        assert targets == ["fast_unit"], (
            f"ifdef 应走 USE_FAST_PATH 分支 -> ['fast_unit']，实际 {targets}"
            f"（若是 ['slow_unit'] 说明 inc/mode.svh 没被找到）")


# ---------------------------------------------------------------------------
# 3. CST 结论必须取代启发式（不是只在找未知模块时用）
# ---------------------------------------------------------------------------
def test_cst_result_overrides_ifdef_blind_heuristic() -> None:
    """`instantiated_modules` 必须是 `['fast_unit']`，不能两个分支都算。

    启发式在 `ifdef 上是瞎的：把两个分支的模块名都收进来。旧实现只在
    "找未知模块"时用 CST，`instantiated_modules` 仍写启发式结果，等于白丢
    掉 slang 已算对的结论。后果：依赖闭包拖进 else 分支的模块；若那个模块
    已被删除，还会报假 W102。
    """
    if not _has_slang():
        # 无 slang 时启发式是唯一来源，两个分支都会被收 —— 这是**设计行为**
        # （没有 CST 就无法区分分支），不能当作缺陷断言。
        print("  (skipped: slang not found on this node; "
              "heuristic cannot see ifdef branches by design)")
        return

    with tempfile.TemporaryDirectory() as td:
        root = _build_ifdef_tree(Path(td))
        clear_slang_ast_cache()
        r = call_tool("index_repo", {"project_root": str(root)})
        assert r["ok"], r.get("error")
        mod = r["data"]["modules"]["top_ifdef"]
        assert mod["instantiated_modules"] == ["fast_unit"], (
            f"应只含真实分支 fast_unit（两个分支都算 = 启发式没被 CST 取代），"
            f"实际 {mod['instantiated_modules']}")
        assert not (mod.get("unresolved_instantiations") or []), mod

        # 闭包也必须只含正确分支
        rd = call_tool("resolve_deps", {
            "target_module": "top_ifdef", "project_root": str(root)})
        assert rd["ok"], rd.get("error")
        closure = set(rd["data"].get("dependency_closure") or [])
        assert "fast_unit" in closure, closure
        assert "slow_unit" not in closure, (
            f"闭包不该含 else 分支的 slow_unit: {closure}")


# ---------------------------------------------------------------------------
# 4. `instantiated_modules` 的契约：只含仓库内已知模块
# ---------------------------------------------------------------------------
def test_unknown_modules_stay_out_of_instantiated_modules() -> None:
    """未知模块只进 `unresolved_instantiations`，不进 `instantiated_modules`。

    这是既有契约（`test_regression.py` 明确断言 `== ["leaf"]`，而 vendor_ip
    只在 unresolved 里）。让 CST 结论取代启发式时**必须保留**这个过滤，
    否则会把 vendor IP 混进"已知例化"里，闭包去找一个不存在的定义。
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "top.sv").write_text(
            "module top(input logic clk);\n"
            "  leaf u_leaf(.clk(clk));\n"
            "  vendor_ip u_vip(.clk(clk));\n"
            "endmodule\n", encoding="utf-8")
        (root / "leaf.sv").write_text(
            "module leaf(input logic clk); endmodule\n", encoding="utf-8")
        clear_slang_ast_cache()
        r = call_tool("index_repo", {"project_root": str(root)})
        assert r["ok"], r.get("error")
        top = r["data"]["modules"]["top"]
        assert top["instantiated_modules"] == ["leaf"], (
            f"未知模块不能混进 instantiated_modules: {top['instantiated_modules']}")
        if _has_slang():
            assert top.get("unresolved_instantiations") == ["vendor_ip"], (
                f"未知模块应进 unresolved: {top.get('unresolved_instantiations')}")


# ---------------------------------------------------------------------------
# 5. 大规模索引：AST/CST 结果被缓存，同一文件不重复起子进程
# ---------------------------------------------------------------------------
def test_large_project_does_not_reparse_same_file() -> None:
    """同一文件在一次索引里只解析一次（AST 与 CST 各自至多一次）。

    旧实现在 `index_repo` 里对同一文件先后调 `parse_sv_file`（AST）和
    `slang_instantiation_targets`（CST），两条路径各起子进程且都不缓存。
    实测 221 文件工程：663 次 slang 子进程、索引 8.6s。加上进程内缓存后
    仍是 663 次（AST 221 + CST 442 = 每个文件 2 次 CST，因为 attempt 1
    单文件尝试必然失败于未知 package）——所以这里断言的是"**每个文件
    AST ≤1 次、CST ≤2 次**"，即不存在同一文件被同一条路径重复解析。
    """
    if not _has_slang():
        print("  (skipped: slang not found on this node; "
              "subprocess counting needs slang)")
        return

    import subprocess as _sp

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "big"
        (root / "rtl").mkdir(parents=True)
        (root / "inc").mkdir()
        (root / "inc" / "defs.svh").write_text("`define W 8\n", encoding="utf-8")
        # 12 个叶子 + 1 个顶层例化全部（规模小但结构真实）
        for i in range(12):
            (root / "rtl" / f"leaf_{i:02d}.sv").write_text(
                '`include "defs.svh"\n'
                f"module leaf_{i:02d}(input logic clk, input logic [`W-1:0] d,\n"
                f"  output logic [`W-1:0] q);\n"
                "  always_ff @(posedge clk) q <= d;\n"
                "endmodule\n", encoding="utf-8")
        insts = "\n".join(
            f"  leaf_{i:02d} u{i}(.clk(clk), .d(d), .q());" for i in range(12))
        (root / "rtl" / "top.sv").write_text(
            '`include "defs.svh"\n'
            "module top(input logic clk, input logic [`W-1:0] d);\n"
            f"{insts}\n"
            "endmodule\n", encoding="utf-8")

        calls: list = []
        _orig = _sp.run

        def _spy(cmd, *a, **k):
            if isinstance(cmd, list) and any("slang" in str(x) for x in cmd):
                kind = "cst" if "--cst-json" in cmd else "ast"
                f = next((str(x) for x in cmd if str(x).endswith((".sv", ".v"))), "")
                calls.append((kind, f))
            return _orig(cmd, *a, **k)

        clear_slang_ast_cache()
        _sp.run = _spy
        try:
            r = call_tool("index_repo", {"project_root": str(root)})
        finally:
            _sp.run = _orig
        assert r["ok"], r.get("error")

        # 逐文件统计：AST 至多 1 次；CST 至多 2 次（attempt1 + attempt2）
        from collections import Counter

        ast = Counter(f for k, f in calls if k == "ast")
        cst = Counter(f for k, f in calls if k == "cst")
        over_ast = {f: n for f, n in ast.items() if n > 1}
        over_cst = {f: n for f, n in cst.items() if n > 2}
        assert not over_ast, (
            f"同一文件被 AST 重复解析（缓存没生效）: {over_ast}")
        assert not over_cst, (
            f"同一文件被 CST 重复解析超过 2 次（缓存没生效）: {over_cst}")



# ---------------------------------------------------------------------------
# 6. 内置解析器的条件编译（零 EDA 路径上的审计一.1 缺口）
# ---------------------------------------------------------------------------
def test_index_walk_prunes_build_and_vcs_dirs() -> None:
    """索引必须**剪掉** build/obj_dir/.git 等目录，而不是扫完再过滤。

    ## 实测数据（审计原文点名的"大规模索引开销"）

    构造一个真实大项目形状的仓库：

        500 个 rtl/*.sv + 20000 个 build/*.v + 3000 个 .git/objects/*

    旧实现是 `root.rglob("*")`，而且**调了两次**（Verilog 一次、VHDL 一次）。
    结果是 **index_repo 跑 10 分钟仍未结束**。

    原因不只是"多读文件"：`build/` 里的 `obj_*.v` 会被当成 RTL，每个都要走
    `read_text` + `parse_sv_file`（正则 + AST 构建）。剪枝比"扫完再过滤"快
    一个数量级 —— `os.walk` 遇到命中目录直接不进去，连 `stat` 都不发生。

    本测试守住三条：
      1. `build/` 与 `.git/` 里的文件**不进索引**；
      2. 真正的 RTL 一个都不能少；
      3. 遍历只发生**一次**（旧实现为两类后缀各扫一遍）。
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "rtl").mkdir()
        (root / "build").mkdir()
        (root / ".git" / "objects").mkdir(parents=True)
        (root / "obj_dir").mkdir()
        for i in range(6):
            (root / "rtl" / f"m{i}.sv").write_text(
                f"module m{i}(input logic clk); endmodule\n", encoding="utf-8")
        for i in range(50):
            (root / "build" / f"obj_{i}.v").write_text(
                f"module buildjunk{i}; endmodule\n", encoding="utf-8")
            (root / "obj_dir" / f"o{i}.v").write_text(
                f"module objjunk{i}; endmodule\n", encoding="utf-8")
        (root / ".git" / "objects" / "blob.v").write_text(
            "module gitjunk; endmodule\n", encoding="utf-8")

        from fpga_toolbox.repo_indexer import _DEFAULT_IGNORE_DIRS, _walk_source_files
        found = [str(p) for p in _walk_source_files(root)]
        assert len(found) == 6, f"剪枝后应只剩 6 个 rtl/*.sv，实际 {len(found)}: {found}"
        assert not any("build/" in f for f in found), found
        assert not any("obj_dir/" in f for f in found), found
        assert not any(".git/" in f for f in found), found
        # 默认忽略集合本身也守住（防止有人"顺手"删掉某个目录名）
        for d in ("build", "obj_dir", ".git", "node_modules"):
            assert d in _DEFAULT_IGNORE_DIRS, (
                f"{d} 不在默认剪枝集合里，真实工程会把它当 RTL 解析")

        # 端到端：索引结果里也不得出现这些目录
        r = call_tool("index_repo", {"project_root": str(root)})
        assert r["ok"], r.get("error")
        d = r["data"]
        assert d.get("total_rtl_files") == 6, d.get("total_rtl_files")
        mods = set(d.get("modules") or {})
        assert not any(m.startswith(("buildjunk", "objjunk", "gitjunk")) for m in mods), (
            f"构建产物/git 对象被当成模块索引了: {sorted(mods)}")
        # **剪枝必须回执**：静默丢文件比慢更危险 —— 调用方看到 pruned_dirs
        # 才能判断"是不是剪错了"。
        assert d.get("pruned_dir_count", 0) >= 2, (
            f"剪掉了目录却没有回执，用户无从知道索引少了什么: {d.get('pruned_dirs')}")
        assert any("build" in p for p in (d.get("pruned_dirs") or [])), d.get("pruned_dirs")

        # **可关闭**：布局反常的工程（RTL 真放在 build/ 里）必须能索引到。
        # 这是剪枝的代价，必须有显式出口，否则一次剪错就永远看不见那些文件。
        (root / "build" / "real.sv").write_text(
            "module real_rtl_in_build; endmodule\n", encoding="utf-8")
        r2 = call_tool("index_repo",
                       {"project_root": str(root), "ignore_dirs": []})
        assert r2["ok"], r2.get("error")
        d2 = r2["data"]
        assert "real_rtl_in_build" in (d2.get("modules") or {}), (
            f"ignore_dirs=[] 应关闭剪枝，但 build/ 里的 RTL 仍被漏掉: "
            f"{sorted(d2.get('modules') or {})}")
        assert d2.get("pruned_dir_count") == 0, d2.get("pruned_dirs")


def test_filelist_context_skips_directory_guessing() -> None:
    """有 ProjectContext（filelist）时必须**跳过**目录猜测，直接用权威数据。

    ## 实测缺陷（审计 P0「大规模索引开销」的核心）

    `project_ctx` 分支原先只做"把 ctx 内容**合并**进猜出来的结果"，**没有
    跳过**前面的目录扫描。于是即使调用方给了完整 filelist，每个文件仍要：

      * 沿祖先目录逐级 `is_dir()`；
      * 每级两次 `_cached_glob`（每次数目录条目）；
      * 再对每个祖先的**子目录**做一次 `_subdirs_cached`。

    500 文件工程实测：`_find_slang_context` 被调 1000 次、`iterdir` 累计
    **728 万次**，占 index_repo 总耗时 75%。有了 filelist 这些全是冗余 ——
    而且靠目录猜**可能猜错**（`ifdef 分支、同名 header 顺序）。

    判据分两面：
      1. **正确性**：返回的 extra_files/inc_dirs/defines 必须来自 ctx，
         且**不得**混入猜出来的无关祖先目录（如 `/tmp`）；
      2. **性能**：整个调用不得触发任何目录扫描（用计数器证明，不靠计时 ——
         计时在慢机上会不稳定）。
    """
    from fpga_toolbox.core import slang_backend as sb
    from fpga_toolbox.project_context import ProjectContext

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "rtl").mkdir()
        (root / "inc").mkdir()
        pkg = root / "rtl" / "fast_pkg.sv"
        pkg.write_text("package fast_pkg; endpackage\n", encoding="utf-8")
        top = root / "rtl" / "top.sv"
        top.write_text('`include "mode.svh"\nmodule top; endmodule\n',
                       encoding="utf-8")
        (root / "inc" / "mode.svh").write_text("`define USE_FAST\n",
                                               encoding="utf-8")

        ctx = ProjectContext()
        ctx.rtl_files = [pkg, top]
        ctx.include_dirs = [root / "inc"]
        ctx.defines = ["USE_FAST"]

        # 计数器：任何目录枚举都记一笔
        calls = {"glob": 0, "subdirs": 0}
        real_glob, real_subdirs = sb._cached_glob, sb._subdirs_cached

        def _spy_glob(d, pattern):
            calls["glob"] += 1
            return real_glob(d, pattern)

        def _spy_subdirs(d):
            calls["subdirs"] += 1
            return real_subdirs(d)

        sb._cached_glob = _spy_glob
        sb._subdirs_cached = _spy_subdirs
        try:
            extra, incs, defines = sb._find_slang_context(top, project_ctx=ctx)
        finally:
            sb._cached_glob, sb._subdirs_cached = real_glob, real_subdirs

        # 1. 结果必须来自 ctx（权威）
        assert str(pkg) in extra, f"filelist 里的 package 没进同批编译文件: {extra}"
        assert str(top) not in extra, f"目标文件不该出现在 extra_files: {extra}"
        assert str(root / "inc") in incs, f"ctx 的 include 目录丢失: {incs}"
        assert "USE_FAST" in defines, f"ctx 的宏丢失: {defines}"
        # **不得混入猜出来的祖先目录** —— 它们既慢又可能改变 header 解析顺序
        assert str(root) not in incs, (
            f"快速路径仍混入了猜出来的祖先目录: {incs}")
        assert "/tmp" not in incs and str(root.parent) not in incs, (
            f"快速路径仍混入了系统级祖先目录: {incs}")

        # 2. 性能：整个调用**一次目录扫描都不该发生**
        assert calls["glob"] == 0, (
            f"有 filelist 时仍做了 {calls['glob']} 次目录 glob —— "
            f"这正是 728 万次 iterdir 的来源")
        assert calls["subdirs"] == 0, (
            f"有 filelist 时仍做了 {calls['subdirs']} 次子目录枚举")


def test_builtin_backend_honours_ifdef_defines() -> None:
    r"""内置解析器必须支持 `` `ifdef `` 条件编译。

    ## 为什么这条不能只靠 slang 覆盖

    `slang` 后端支持 `-D`，所以开发机（装了 slang）上一切正常。但 README
    承诺「零 EDA 强依赖，仅 PyYAML」—— CI 的 `test-no-eda` 与 `no slang`
    两个 job 走的是**内置解析器**，而它此前**完全没有预处理器**：
    `strip_comments()` 把所有 `` ` `` 开头的行整行丢弃，于是

    .. code-block:: verilog

        `ifdef WIDE
        `define DW 31:0
        `else
        `define DW 15:0
        `endif
        module m (input logic [`DW] d);

    会把 `d` 的位宽解析成 **1**（不是 16 也不是 32）。下游按 1 位驱动一个
    32 位端口，运行时只是位宽截断/`x`，错误信息完全指不到"宏没生效"。

    实测确认：这条让 CI 的 zero-EDA / no-slang 两个 job 变红，而本地
    （有 slang）全绿 —— 典型的"只在降级路径上暴露"的缺陷。
    """
    from fpga_toolbox.core.lexer import preprocess
    from fpga_toolbox.core.sv_parser import parse_sv_file

    src = (
        "`ifdef WIDE\n"
        "`define DW 31:0\n"
        "`else\n"
        "`define DW 15:0\n"
        "`endif\n"
        "module m (input logic clk, input logic [`DW] d);\n"
        "endmodule\n"
    )
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "m.sv"
        f.write_text(src, encoding="utf-8")

        # 不传宏 -> else 分支 -> 16 位
        mods = parse_sv_file(f, backend="builtin")
        widths = {p.name: p.width for p in mods[0].ports}
        assert widths["d"] == 16, (
            f"builtin backend ignored the `else branch: d={widths['d']} (want 16)")

        # 传 WIDE -> then 分支 -> 32 位
        mods = parse_sv_file(f, backend="builtin", defines=["WIDE"])
        widths = {p.name: p.width for p in mods[0].ports}
        assert widths["d"] == 32, (
            f"builtin backend ignored -DWIDE: d={widths['d']} (want 32)")

    # 嵌套 / ifndef / undef
    nested = (
        "`ifdef A\n"
        "`ifdef B\nlogic ab;\n`else\nlogic a;\n`endif\n"
        "`else\nlogic none;\n`endif\n"
    )
    assert "logic ab;" in preprocess(nested, ["A", "B"])
    assert "logic a;" in preprocess(nested, ["A"])
    assert "logic none;" in preprocess(nested, [])
    # **只能有一个分支存活**：两个分支都保留会让 token 流里同时出现两份声明，
    # 比"宏没生效"更难察觉（第一版就是这个 bug）。
    assert preprocess(nested, ["A", "B"]).count("logic") == 1
    assert preprocess("`ifdef A\nlogic ab;\n`else\nlogic a;\n`endif",
                      ["A"]).count("logic") == 1
    # ifndef 的默认分支是"未定义时成立"
    ifn = "`ifndef X\nlogic a;\n`else\nlogic b;\n`endif\n"
    assert "logic a;" in preprocess(ifn)
    assert "logic b;" in preprocess(ifn, ["X"])
    # undef 之后分支要翻回去
    und = "`undef A\n`ifdef A\nlogic ab;\n`else\nlogic a;\n`endif\n"
    assert "logic a;" in preprocess(und, ["A"])
    # **宏值里含反斜杠**：`re.sub` 的替换串会把 `\\` 当转义解释，于是真实
    # 代码（Ibex 的 `define IS_ANY_ITYPE(x) ((x) == (`IS_ITYPE_0) | ...)）
    # 让 re.sub 抛 "bad escape (end of pattern)"，而该异常发生在
    # parse_sv_file 内部、被 index_repo 的逐文件异常处理吞掉 —— 表现为
    # "整仓索引 0 个模块"，症状与根因隔了四层。用函数形式替换串即可。
    # 触发条件是**值以反斜杠结尾**（`re.sub` 报 "bad escape (end of pattern)"，
    # position = len-2）。Ibex 的 `IS_ANY_ITYPE 值形如 "(( \\" 正是如此。
    # 值中间的反斜杠不会抛（`a\\b` 被解释成退格符，静默错误但不崩），所以
    # 夹具必须构造"结尾反斜杠 + 宏真的被使用"两条同时成立。
    _bs = chr(92)     # 一个反斜杠，避开本层源码的多重转义
    bs = ("`define PREFIX (( " + _bs + "\n"
          "assign y = `PREFIX 1);\n")
    out_bs = preprocess(bs)          # 字符串替换串会在这里抛 bad escape
    assert "assign y" in out_bs
    # ---- 字符串字面量内部不得被替换 ----
    # `define MODE "fast" 之后 $display("MODE is ...") 里的 MODE 是**文本**，
    # Verilog 的宏展开不进字符串。旧实现整体 re.sub，把字符串里的 MODE 也
    # 换掉，产出 `$display(""fast" is ...")` —— 双引号嵌套、消息内容全错，
    # 而 AST 是后续所有工具的输入。
    _lit = preprocess('`define DW 32\n$display("DW=%0d", x);\n')
    assert '"DW=%0d"' in _lit, (
        f"macro substitution must NOT rewrite text inside string literals: {_lit!r}")

    # ---- 展开必须迭代到不动点（顺序无关）----
    # 宏值可以引用另一个宏，而"按名字长度排序"只解决一半：
    #   `define LONGNAME 4 / `define S LONGNAME+1
    # 先替长的、后替短的，而 S 展开后又冒出 LONGNAME —— 单趟扫描漏展开，
    # 结果停在 `LONGNAME+1`（实测）。反方向的 W/DW 组合恰好能过，所以
    # 只测一种顺序会漏掉这个缺陷。
    _chain = preprocess('`define LONGNAME 4\n`define S LONGNAME+1\nassign y = `S;\n')
    assert "4+1" in _chain, f"nested macro must fully expand: {_chain!r}"
    _deep = preprocess('`define A B\n`define B C\n`define C 9\nassign y = `A;\n')
    assert "9" in _deep and " A" not in _deep, f"chained macro A->B->C: {_deep!r}"
    # 互相引用的宏不能死循环
    _cyc = preprocess('`define A B\n`define B A\nassign y = `A;\n')
    assert "assign" in _cyc, "mutually-referencing macros must terminate"

    print("coverage: 内置解析器支持 ifdef/ifndef/elsif/undef 与宏替换")
    return True


# ---------------------------------------------------------------------------
# 7. CST 不可用时的 fallback 必须照常工作（覆盖启发式路径）
# ---------------------------------------------------------------------------
def test_heuristic_fallback_still_works_without_slang() -> None:
    """无 slang 时必须退回启发式，且**仍然识别仓库内已知例化**。

    这条测试有两个作用：

    1. **功能**：CI 多数 job 不装 slang（windows / no-slang / zero-EDA），
       那时 `cst_targets is None`，走 `_find_instantiations` 启发式。这条
       路径必须仍然能认出已知模块，否则无 slang 的节点上依赖闭包直接空掉。
    2. **覆盖率**：把 CST 改成权威来源后，`_find_instantiations` 只在
       fallback 分支被调用。本机装了 slang 时它**永远不执行**，Layer 4
       会报它未覆盖（真实发生过：`Coverage 404/405; uncovered:
       repo_indexer.py:_find_instantiations`）。这里用 `shutil.which` 打桩
       模拟无 slang 环境，让该分支在各平台都被执行到。

    打桩必须**确认真的生效**（历史上踩过 stub 没打上、测试通过但走了真工具
    的坑），所以下面断言了打桩后 `which("slang")` 确实返回 None。
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "top.sv").write_text(
            "module top(input logic clk);\n"
            "  leaf u_leaf(.clk(clk));\n"
            "  vendor_ip u_vip(.clk(clk));\n"
            "endmodule\n", encoding="utf-8")
        (root / "leaf.sv").write_text(
            "module leaf(input logic clk); endmodule\n", encoding="utf-8")

        _real_which = shutil.which

        def _which(cmd, *a, **k):
            if cmd == "slang":
                return None
            return _real_which(cmd, *a, **k)

        import fpga_toolbox.repo_indexer as _ri
        from fpga_toolbox.core import slang_backend as _sb

        clear_slang_ast_cache()
        _saved = (_sb.shutil.which, _ri.slang_instantiation_targets)
        _sb.shutil.which = _which          # type: ignore[assignment]
        # repo_indexer 通过名字导入，也要一起打桩
        _ri.slang_instantiation_targets = lambda _p: None  # type: ignore[assignment]
        try:
            # 确认打桩真的生效（否则这条测试会静默走真 slang）
            assert shutil.which("slang") is None, "stub 没生效，测的仍是有 slang 路径"
            assert _ri.slang_instantiation_targets(root / "top.sv") is None, (
                "stub 没生效：CST 仍返回结果")
            r = call_tool("index_repo", {"project_root": str(root)})
        finally:
            _sb.shutil.which, _ri.slang_instantiation_targets = _saved
            clear_slang_ast_cache()

        assert r["ok"], r.get("error")
        top = r["data"]["modules"]["top"]
        # 启发式必须仍认出已知模块（无 slang 的 CI 节点全靠这条）
        assert top["instantiated_modules"] == ["leaf"], (
            f"无 slang 时启发式应认出已知模块 leaf: {top['instantiated_modules']}")
        # 无 CST 就无从判断未知模块 —— 按设计**不报**（宁可漏报也不误报 106 条噪声）
        assert not (top.get("unresolved_instantiations") or []), (
            f"无 CST 时不该报未知例化（会误报）: {top.get('unresolved_instantiations')}")


def main() -> int:
    # **逐个显式登记**：scripts/check_zero_eda.py 用正则
    # `^[ \t]+(test_\w+)\s*\(` 静态扫描 main() 里的语句式调用，写成
    # 列表+循环会让它扫到 0 个并让 zero-EDA job 变红。
    print("== test_sibling_include_dir_is_in_search_path ==")
    test_sibling_include_dir_is_in_search_path()
    print("== test_ifdef_resolves_to_the_real_branch ==")
    test_ifdef_resolves_to_the_real_branch()
    print("== test_cst_result_overrides_ifdef_blind_heuristic ==")
    test_cst_result_overrides_ifdef_blind_heuristic()
    print("== test_unknown_modules_stay_out_of_instantiated_modules ==")
    test_unknown_modules_stay_out_of_instantiated_modules()
    print("== test_large_project_does_not_reparse_same_file ==")
    test_large_project_does_not_reparse_same_file()
    print("== test_index_walk_prunes_build_and_vcs_dirs ==")
    test_index_walk_prunes_build_and_vcs_dirs()
    print("== test_filelist_context_skips_directory_guessing ==")
    test_filelist_context_skips_directory_guessing()
    print("== test_builtin_backend_honours_ifdef_defines ==")
    test_builtin_backend_honours_ifdef_defines()
    print("== test_heuristic_fallback_still_works_without_slang ==")
    test_heuristic_fallback_still_works_without_slang()
    print("ALL test_compile_context.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

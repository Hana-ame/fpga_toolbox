#!/usr/bin/env python3
"""Six-Layer Invariant & Intent-Drift Enforcement Gate for fpga_toolbox.

Structurally blocks logical regressions and spec-to-code intent drift before commit, merge, or release:
  Layer 1 — Registry <-> Python Signature <-> Schema Bijection
  Layer 2 — Zero Silent False-Pass Adversarial Matrix (audit_harness + 5 live bug-guard probes)
  Layer 3 — Static Hygiene (ruff + compileall)
  Layer 4 — 100% Function Coverage Floor across fpga_toolbox/ (in --full mode)
  Layer 5 — Intent-Drift & Documentation Sync (registry tools in USER_MANUAL, build_docs_html --check, links)
  Layer 6 — Hardware RTL & TB Integrity (slang parse on all 18 DUTs + lint_tb 0 errors/warnings)

Usage:
  python3 scripts/verify_invariants.py --fast   # Pre-commit gate (~5s)
  python3 scripts/verify_invariants.py --full   # Full CI / release gate (includes 100% coverage trace)
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import inspect
import io
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import trace
from pathlib import Path
from typing import Callable, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.core.sv_parser import parse_sv_file  # noqa: E402
from fpga_toolbox.eda_campaign import clean_netlist_for_pt, parse_dc_pt_qor, parse_uvm_log  # noqa: E402
from fpga_toolbox.iface_extractor import tool_extract_interfaces  # noqa: E402
from fpga_toolbox.protocol_tb_emitter import emit_protocol_testbench  # noqa: E402
from fpga_toolbox.registry import TOOL_REGISTRY  # noqa: E402
from fpga_toolbox.self_auditor import tool_audit_harness  # noqa: E402
from fpga_toolbox.tb_linter import tool_lint_tb  # noqa: E402


def _check_layer1_bijection() -> Tuple[bool, str]:
    """Every registered tool's schema properties MUST match its Python function signature 1-to-1."""
    errors: List[str] = []
    for name, entry in TOOL_REGISTRY.items():
        fn = entry["fn"]
        schema = entry["inputSchema"]
        props = set(schema.get("properties", {}).keys())
        req = set(schema.get("required", []))
        sig = inspect.signature(fn)
        # 传输层参数（``_`` 开头，如 run_mutation._progress）**故意**不进 inputSchema
        # —— 它是 MCP server / 内部调用方注入的进度回调，不是用户可见参数。这里
        # 排除它们，否则 bijection 会把「有进度回调」误判成 schema↔签名不一致。
        fn_params = {p for p in sig.parameters.keys() if not p.startswith("_")}
        if props != fn_params:
            errors.append(f"{name}: schema props {sorted(props)} != fn params {sorted(fn_params)}")
        if not req.issubset(props):
            errors.append(f"{name}: required {sorted(req - props)} missing from properties")
    if errors:
        return False, "; ".join(errors)
    return True, f"{len(TOOL_REGISTRY)}/{len(TOOL_REGISTRY)} tools satisfy exact schema<->signature bijection"


def _check_layer2_adversarial_invariants() -> Tuple[bool, str]:
    """Run the 19-check fault-injection audit_harness + 5 mathematical anti-false-pass probes."""
    ah = tool_audit_harness(str(ROOT))
    if not ah["ok"]:
        return False, f"audit_harness failed: {ah.get('error')}"

    # Probe A: multi-group QoR with 1 violating group MUST NOT be timing_clean
    qor = parse_dc_pt_qor(
        "Timing Path Group 'a'\nCritical Path Slack: 0.00\nTotal Negative Slack: 0.00\nNo. of Violating Paths: 0\n"
        "Timing Path Group 'b'\nCritical Path Slack: -0.10\nTotal Negative Slack: -1.0\nNo. of Violating Paths: 2\n"
    )
    if qor["data"]["timing_clean"] is not False or qor["data"]["wns"] != -0.10:
        return False, "Probe A failed: multi-group QoR false-pass detected"

    # Probe B: truncated UVM log MUST fail with E050
    uvm = parse_uvm_log("Chronologic VCS...\n", expected_frames=1000)
    if uvm["ok"] or not any(d["code"] == "E050" for d in uvm["diagnostics"]):
        return False, "Probe B failed: truncated UVM log not rejected with E050"

    # Probe C: Verilog escaped identifier blackbox MUST be stripped
    cleaned, stats = clean_netlist_for_pt("module m(output q);\n  RDBUS \\u/0 (.o_d(q));\nendmodule\n")
    if stats["removed_instances"] != 1 or "assign q = 1'b0;" not in cleaned:
        return False, "Probe C failed: escaped Verilog blackbox not cleaned"

    # Probe D: non-ANSI dependent localparam MUST preserve exact width
    with tempfile.TemporaryDirectory() as td:
        lp = Path(td) / "na.sv"
        lp.write_text("module na(clk, d); parameter W=8; localparam H=W-1; input clk; input [H:0] d; endmodule\n", encoding="utf-8")
        mods = parse_sv_file(lp, backend="builtin")
        if {p.name: p.width for p in mods[0].ports}.get("d") != 8:
            return False, "Probe D failed: non-ANSI dependent localparam width collapsed"

        # Probe E: active-high reset MUST assert 1 then release 0 in emitted TB
        apb = Path(td) / "hi.sv"
        apb.write_text(
            "module hi(input logic pclk, input logic reset, input logic psel, input logic penable, "
            "input logic pwrite, input logic [15:0] paddr, input logic [31:0] pwdata, input logic [3:0] pstrb, "
            "output logic pready, output logic [31:0] prdata, output logic pslverr); endmodule\n",
            encoding="utf-8",
        )
        em = emit_protocol_testbench(str(apb), str(Path(td) / "out"), protocol="apb")
        tb_txt = Path(em["data"]["artifacts"]["sv_testbench"]).read_text(encoding="utf-8")
        if ", reset = 1;" not in tb_txt or "    reset = 0;" not in tb_txt:
            return False, "Probe E failed: active-high reset polarity inverted"

    return True, f"audit_harness {ah['data']['passed']}/{ah['data']['total']} + 5/5 anti-false-pass probes passed"


def _check_layer3_static_hygiene() -> Tuple[bool, str]:
    # ruff 可选：未安装时降级为"compileall-only"，而不是抛 FileNotFoundError
    # 带完整堆栈崩溃（实测：裸环境无 ruff 时整个门禁崩溃，用户只看到
    # FileNotFoundError: 'ruff'，不知道该装 ruff 还是可跳过）。
    # compileall 仍独立验证全部语法，所以语法卫生不因 ruff 缺失而失去保障。
    try:
        r_ruff = subprocess.run(
            ["ruff", "check", "fpga_toolbox", "tests", "scripts"],
            cwd=ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
    except FileNotFoundError:
        r_comp = subprocess.run(
            [sys.executable, "-m", "compileall", "-q", "fpga_toolbox", "tests", "scripts"],
            cwd=ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        if r_comp.returncode != 0:
            return False, f"compileall failed: {r_comp.stderr}"
        return True, (
            "ruff not installed — syntax verified via compileall only "
            "(install ruff for full lint: pip install ruff)"
        )
    if r_ruff.returncode != 0:
        return False, f"ruff failed:\n{r_ruff.stdout}\n{r_ruff.stderr}"
    r_comp = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", "fpga_toolbox", "tests", "scripts"],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if r_comp.returncode != 0:
        return False, f"compileall failed: {r_comp.stderr}"
    return True, "ruff 0 errors + compileall clean"



def _iter_functions_with_tool_requirements(tree: ast.AST):
    """遍历**全部**函数（含嵌套/类方法），产出 (node, 所需工具元组)。

    实现要点：嵌套函数（如 slang 解析器里的 `_walk`）自身没有装饰器，但只有
    外层被调用时才可能执行，因此继承最近一层带标记祖先的工具需求。

    必须先建立 parent 映射再用 `ast.walk` 全量遍历 —— 早先手写递归只下探
    FunctionDef/AsyncFunctionDef，会漏掉类方法等节点（实测分母从 172 掉到
    143，把 29 个函数静默排除出覆盖率统计，等于放宽了门禁）。
    """
    parent: dict = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node

    def _coverage_exempt(fn: ast.AST) -> bool:
        """该函数是否被标为「覆盖率不可达」（shim 的 CLI 胶水）。

        域重组的兼容 shim（``fpga_toolbox/<模块>.py``）提供一个 ``_cli()`` 供
        ``python fpga_toolbox/<模块>.py`` 直接运行；它末尾调 ``install_alias()``
        把 ``sys.modules[旧名]`` 换成实现模块对象本身 —— 但这发生在 ``def _cli``
        **之前**，于是 ``_cli`` 在别名后的模块里**根本没被绑定**（进程内
        ``hasattr(shim, "_cli") is False``），只有把它当脚本跑（子进程）才可达。
        Layer 4 的 ``trace`` 只统计进程内执行，故 ``_cli`` 永远算「未覆盖」——
        这是**结构性不可达**，不是真缺口。

        与 Layer 5 豁免 forwarding stub、Layer 4 已豁免 ``_requires_tool``（缺
        EDA 时的函数）同一类：给这类胶水函数标 ``@_coverage_exempt``，从分母剔除，
        并在门禁输出里列明，保持可见而非静默放宽。
        """
        for dec in getattr(fn, "decorator_list", []):
            if isinstance(dec, ast.Name) and dec.id == "_coverage_exempt":
                return True
        return False

    def _tools_of(fn: ast.AST) -> tuple:
        for dec in getattr(fn, "decorator_list", []):
            if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Name)
                    and dec.func.id in ("_requires_tool", "requires_tool")):
                return tuple(
                    a.value for a in dec.args
                    if isinstance(a, ast.Constant) and isinstance(a.value, str))
        return ()

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name.startswith("_requires_tool"):
            continue
        # 先看**自身**装饰器（`@_requires_tool("slang")` 直接标在被标记函数上），
        # 再看最近一个带工具需求的祖先函数（嵌套的 `_walk` 继承外层的需求）。
        needs: tuple = _tools_of(node)
        cur = parent.get(node)
        while not needs and cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inherited = _tools_of(cur)
                if inherited:
                    needs = inherited
                    break
            cur = parent.get(cur)
        yield node, needs, _coverage_exempt(node)


def _check_layer4_function_coverage() -> Tuple[bool, str]:
    pkg_root = (ROOT / "fpga_toolbox").resolve()
    py_files = sorted(pkg_root.rglob("*.py"))
    tracer = trace.Trace(count=True, trace=False)

    def _run_suites() -> None:
        buf = io.StringIO()
        # trace.Trace / runfunc 只跟踪**当前线程**。任何在后台线程里执行的代码
        # （典型：MCP Streamable HTTP 的 serve_http 起 ThreadingHTTPServer，
        # _send_json/do_POST/do_GET 全在 server 线程里跑）都不会被计数，
        # 于是这些函数被永久误判为「未覆盖」——门禁报的是假阴性，不是真缺口。
        # threading.settrace 让新起的线程也套上同一个 globaltrace。
        threading.settrace(tracer.globaltrace)
        try:
            with contextlib.redirect_stdout(buf):
                for tf in sorted((ROOT / "tests").glob("test_*.py")):
                    try:
                        runpy.run_path(str(tf), run_name="__main__")
                    except SystemExit as e:
                        if e.code not in (0, None):
                            raise RuntimeError(f"{tf.name} exited with {e.code}") from e
        finally:
            threading.settrace(None)

    tracer.runfunc(_run_suites)
    hits_by_file = {}
    for (fname, lineno), cnt in tracer.results().counts.items():
        if cnt > 0:
            try:
                hits_by_file.setdefault(Path(fname).resolve(), set()).add(lineno)
            except OSError:
                continue

    total, covered, uncovered, skipped = 0, 0, [], []
    # 行级覆盖率（**补充口径**，不是替代）：函数级只要求「函数体命中任意一行」，
    # 一个 157 行的 emitter 只要被调用一次就算 100% —— 即使它生成的 TB 每条
    # check 都失败。实测全仓函数级 = 100% 而行级只有 ~88%，中间 12% 的代码行
    # 从未执行过。行级数字让这块盲区**可见**，但不设为硬门禁：很多行是
    # 平台分支（Windows / 缺 EDA / 异常路径），在本机必然跑不到，强行要求会
    # 制造大批假红。因此只在输出里报告，低于阈值时追加一行提示。
    line_total = 0
    line_covered = 0
    worst_lines: List[Tuple[float, str]] = []
    for pf in py_files:
        tree = ast.parse(pf.read_text(encoding="utf-8"))
        hits = hits_by_file.get(pf, set())
        # 读取「需要外部工具才能覆盖」的标记：函数体第一行是
        # `@_requires_tool("slang")` 装饰器。工具不可用时这些函数从分母剔除，
        # 否则零 EDA 环境（README 声明支持的口径）永久无法通过本层。
        for node, needs, cov_exempt in _iter_functions_with_tool_requirements(tree):
            if cov_exempt:
                # shim 的 _cli 胶水：进程内不可达（见 _coverage_exempt docstring），
                # 从分母剔除但列明，保持可见而非静默放宽。
                skipped.append(f"{pf.name}:{node.name}(coverage-unreachable shim glue)")
                continue
            if needs and not all(shutil.which(t) for t in needs):
                skipped.append(f"{pf.name}:{node.name}(needs {','.join(needs)})")
                continue
            total += 1
            if any(ln in hits for ln in range(node.lineno + 1, (node.end_lineno or node.lineno) + 1)):
                covered += 1
            else:
                uncovered.append(f"{pf.name}:{node.name}")
            # 行级：只统计该函数**自身作用域内**的语句行（不含嵌套函数定义，
            # 它们各自作为独立函数统计），避免重复计入。
            stmt_lines = {
                n.lineno for n in ast.walk(node)
                if isinstance(n, ast.stmt)
                and not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            if stmt_lines:
                hit_n = len(stmt_lines & hits)
                line_total += len(stmt_lines)
                line_covered += hit_n
                ratio = hit_n / len(stmt_lines)
                worst_lines.append((ratio, f"{pf.name}:{node.name} ({hit_n}/{len(stmt_lines)})"))
    if uncovered:
        return False, f"Coverage {covered}/{total}; uncovered: {', '.join(uncovered[:8])}"
    note = ""
    if skipped:
        note = (f"; {len(skipped)} tool-gated function(s) excluded because their EDA "
                f"binary is absent: {', '.join(skipped[:4])}")
    line_pct = round(100.0 * line_covered / line_total, 1) if line_total else 0.0
    worst_lines.sort()
    low_note = ""
    if line_pct < 95.0:
        low_note = ("; lowest line-level: "
                    + ", ".join(w[1] for w in worst_lines[:3])
                    + " (line-level coverage is reported, not gated: platform/exception "
                      "branches are unreachable here by design)")
    return True, (f"100.0% function coverage ({covered}/{total} functions across "
                  f"{len(py_files)} modules); line-level {line_pct}% "
                  f"({line_covered}/{line_total} statements){note}{low_note}")


def _check_changelog_numbering() -> Tuple[bool, str]:
    """changelog/ 的数字前缀必须唯一（转发文件除外）。

    真实问题：`changelog/` 曾有 `10-pure-apb-draft.md` 与
    `10-synopsys-vcs-dc-pt-campaign-integration.md` 两个 10 号（来自不同分支
    各自独立编号后合入），之后又出现 `130-pure-apb-draft.md`。人工审查才会
    发现，而 144 个文件靠人眼盯不现实 —— 所以做成门禁。

    豁免：标题以「已迁移」开头的**转发文件**。它们是刻意保留的，目的是让已
    发布文档里的旧链接不 404；它们不参与编号唯一性。
    """
    import re as _re
    from collections import defaultdict

    d = ROOT / "changelog"
    if not d.is_dir():
        return True, "no changelog/ directory"
    by_num: Dict[str, List[str]] = defaultdict(list)
    for f in sorted(d.glob("*.md")):
        m = _re.match(r"^(\d+)-", f.name)
        if not m:
            continue
        try:
            head = f.read_text(encoding="utf-8", errors="ignore")[:200]
        except OSError:
            continue
        # 转发文件：标题里明确写了「已迁移」
        first_line = head.strip().splitlines()[0] if head.strip() else ""
        if "已迁移" in first_line:
            continue
        by_num[m.group(1)].append(f.name)
    dupes = {k: v for k, v in by_num.items() if len(v) > 1}
    if dupes:
        detail = "; ".join(f"#{k}: {v}" for k, v in sorted(dupes.items()))
        return False, f"changelog/ has duplicate numeric prefixes -> {detail}"
    return True, (f"changelog/ numbering unique across {len(by_num)} entries "
                  f"(forwarding stubs exempt)")


def _check_layer5_intent_and_docs() -> Tuple[bool, str]:
    # 0. 文档里的「N 个原子工具」必须等于 len(TOOL_REGISTRY)。
    # 这条是本项目真实的漂移：README/FEATURES 长期写「18 个原子工具」而注册表
    # 实际有 26 个。人手工维护的数字必然漂移，所以把它变成门禁而不是靠自觉。
    # 同时扫两种写法：
    #   * 行内「N 个原子工具」（README 正文、FEATURES 架构图）
    #   * 标题「## N 个原子工具一览」（README 的小节标题）
    _actual = len(TOOL_REGISTRY)
    _drift = []
    for _doc in (ROOT / "README.md", ROOT / "docs" / "FEATURES.md",
                 ROOT / "docs" / "USER_MANUAL.md"):
        if not _doc.is_file():
            continue
        _txt = _doc.read_text(encoding="utf-8", errors="ignore")
        for _m in re.finditer(r"(\d+)\s*个原子工具", _txt):
            if int(_m.group(1)) != _actual:
                _line = _txt[:_m.start()].count("\n") + 1
                _drift.append(f"{_doc.name}:{_line} claims "
                              f"{_m.group(1)} atomic tools, TOOL_REGISTRY has {_actual}")
    if _drift:
        return False, ("documented tool COUNT drifted from TOOL_REGISTRY: "
                       + "; ".join(_drift[:4]))
    # 1. Every registered tool MUST be documented in docs/USER_MANUAL.md
    manual_p = ROOT / "docs" / "USER_MANUAL.md"
    if not manual_p.is_file():
        return False, "docs/USER_MANUAL.md missing"
    manual_txt = manual_p.read_text(encoding="utf-8")
    missing_docs = [t for t in TOOL_REGISTRY if t not in manual_txt]
    if missing_docs:
        return False, f"Tools missing from docs/USER_MANUAL.md: {missing_docs}"

    # 1b. 工具表格里的**参数名**必须与 schema 一致。
    # 只检查「工具名出现在文档里」太弱：实测文档表格写着
    #   resolve_deps      -> --top-module      （实际是 --target-module）
    #   extract_interfaces-> --backend         （实际是 --parser-backend）
    # 用户照文档调用直接被 argparse 拒绝，而门禁全绿。
    # 修法：从 Markdown 表格行提取 `--xxx` 参数名，与 inputSchema.properties 对账。
    _doc_param_mismatch = []
    for _ln in manual_txt.splitlines():
        if not _ln.startswith("|") or "`" not in _ln:
            continue
        _m = re.match(r"\|\s*(\d+)\s*\|\s*`([a-z_0-9]+)`\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", _ln)
        if not _m:
            continue
        _tool, _argstr = _m.group(2), _m.group(3)
        if _tool not in TOOL_REGISTRY:
            continue
        _claimed = {c.replace("-", "_") for c in re.findall(r"--([a-z0-9-]+)", _argstr)}
        _actual = set((TOOL_REGISTRY[_tool].get("inputSchema") or {}).get("properties") or {})
        _extra = _claimed - _actual
        if _extra:
            _doc_param_mismatch.append(f"{_tool}: {sorted(_extra)}")
    if _doc_param_mismatch:
        return False, ("docs/USER_MANUAL.md table declares parameter(s) the tool does "
                       f"not accept: {'; '.join(_doc_param_mismatch[:5])}")

    # 2. Docs HTML derivation sync
    # 显式 UTF-8：build_docs_html.py 的输出含中文（「已生成」「自检通过」），
    # Windows 上 text=True 用 cp1252 解码会抛
    # UnicodeDecodeError: 'charmap' codec can't decode byte 0x90
    # —— CI Windows job 实测崩在这里，表现为「Layer 5 失败」而真实原因是编码。
    r_doc = subprocess.run(
        [sys.executable, "docs/build_docs_html.py", "--check"],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    if r_doc.returncode != 0:
        return False, f"build_docs_html.py --check failed: {r_doc.stdout} {r_doc.stderr}"

    # 2b. changelog 索引一致性 + 顶层 CHANGELOG.md 摘要同步。
    #     历史上出现过两个 `10-*.md` 撞号、`01`–`03` 长期是反引号而非链接、
    #     新增条目忘记登记 INDEX 等漂移。这些靠人工 review 不可靠（评审 184
    #     也是人工翻出来的），改为门禁自动校验。
    r_cl = subprocess.run(
        [sys.executable, "scripts/sync_changelog_index.py", "--check"],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if r_cl.returncode != 0:
        return False, (
            "changelog 索引/摘要校验失败（运行 python3 scripts/sync_changelog_index.py --write 修复）：\n"
            + (r_cl.stdout or "") + (r_cl.stderr or "")
        )

    # 3. No broken relative links in README.md and docs/USER_MANUAL.md
    for mf in (ROOT / "README.md", manual_p):
        t = mf.read_text(encoding="utf-8")
        for m in re.finditer(r"\[[^\]]+\]\(([^)#]+)\)", t):
            tgt = m.group(1).strip()
            if tgt.startswith(("http://", "https://", "mailto:")):
                continue
            if not (mf.parent / tgt).resolve().exists():
                return False, f"Broken link in {mf.name}: {tgt}"
    # 4. 诊断码文档覆盖（D13）：新增一个诊断码却忘了写进 docs/FEATURES.md 时，
    #    本地 --fast 过去查不出来，只有 CI 的 docs_check.py 才报错 —— 一次真实
    #    踩坑：新增 W052/W053 后本地全绿、CI 四个 test job 全红。把这条前移到
    #    本地门禁，代价很低（纯文本扫描），收益是"文档漏登记"当场可见。
    # 与 CI 的 examples/axi_apb_ref/axi/docs_check.py（D13）保持同一口径：
    # 「声明的码」取包内的**字符串字面量** `"E0xx"`/`"W0xx"`，文档侧扫
    # README + 全部 docs/*.md。不要用宽松的 \b 匹配（那会把注释里提到的码
    # 也算成"声明"，且会误把 E003–E009 这类只在 ranges 里出现的码判成缺失）。
    doc_files = [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md"))
    doc_src = "\n".join(f.read_text(encoding="utf-8", errors="ignore")
                        for f in doc_files if f.is_file())
    declared = set()
    for p_ in sorted((ROOT / "fpga_toolbox").rglob("*.py")):
        declared.update(re.findall(r'"([EW]\d{3})"',
                                   p_.read_text(encoding="utf-8", errors="ignore")))
    doc_codes = set(re.findall(r"([EW]\d{3})", doc_src))

    # 范围概括（如 "E000–E015"）的**正确用法**：README 用它做概览，不该因此
    # 要求每个码都在 README 里单独出现。所以先把区间展开、视作"已在文档中出现"。
    ranged: set = set()
    for m in re.finditer(r"([EW]\d{3})\s*[-–—]\s*([EW]\d{3})", doc_src):
        lo, hi = m.group(1), m.group(2)
        if lo[0] == hi[0]:
            for n in range(int(lo[1:]), int(hi[1:]) + 1):
                ranged.add(f"{lo[0]}{n:03d}")

    # **但范围概览不能替代码表条目**（真实缺陷，见 changelog/157）。
    # 旧实现把区间直接并进 `doc_codes`，等价于「只要 README 写了
    # `E000–E015`，区间里每个码都算已登记」——于是 E003/E004/E005/E006
    # 在 FEATURES 的码表里**从来没有独立行**，却因为落在区间内而被永久豁免。
    # MCP 的 `resources/read` 只解析码表表格行，用户/Agent 因此拿不到这 4 个
    # 码的含义。
    #
    # 现在的口径：
    #   * 必须出现在文档某处  -> 由 ranged ∪ doc_codes 覆盖（范围概览可以满足）
    #   * 必须在**码表**有独立行 -> 由 features_table_codes 覆盖（范围概览不能满足）
    documented_anywhere = doc_codes | ranged
    undocumented = sorted(c for c in declared if c not in documented_anywhere)
    if undocumented:
        return False, (f"{len(undocumented)} diagnostic code(s) used in the package "
                       f"but not documented in docs/FEATURES.md or README.md: "
                       f"{undocumented}")
    # 只对**主功能手册**要求表格行（README 是概览，允许只写区间）
    _features_txt = (ROOT / "docs" / "FEATURES.md").read_text(encoding="utf-8",
                                                             errors="ignore")
    features_table_codes = set(
        re.findall(r"^\|\s*`([EW]\d{3})`", _features_txt, re.MULTILINE))
    no_row = sorted(c for c in declared if c not in features_table_codes)
    if no_row:
        return False, (
            f"{len(no_row)} diagnostic code(s) appear in range summaries or prose "
            f"but have no row in the docs/FEATURES.md code table: {no_row}. "
            f"MCP resources/read parses that table, so these codes are invisible "
            f"to agents. A range like `E000-E015` in README does NOT substitute "
            f"for per-code table rows (that is exactly how E003-E006 stayed "
            f"undocumented).")

    # 5. 版本号与工具总数一致性门禁（P0 治理项）：README/USER_MANUAL/FEATURES 的
    #    标题口径会随发布漂移（实测 README 停在 v0.11.0、USER_MANUAL 停在 v0.7.0+，
    #    工具总数散见 17/18 个工具，而实际是 v0.16.0 / 20 个工具）。逐个口径与
    #    __version__ / len(TOOL_REGISTRY) 对账，把"文档漏改版本号"变成门禁失败。
    ver_file = ROOT / "fpga_toolbox" / "__init__.py"
    m_ver = re.search(r'__version__\s*=\s*"([^"]+)"', ver_file.read_text(encoding="utf-8"))
    if not m_ver:
        return False, "cannot parse __version__ in fpga_toolbox/__init__.py"
    actual_version = m_ver.group(1)
    n_tools = len(TOOL_REGISTRY)

    ver_files = {
        "README.md": ROOT / "README.md",
        "docs/USER_MANUAL.md": ROOT / "docs" / "USER_MANUAL.md",
        "docs/FEATURES.md": ROOT / "docs" / "FEATURES.md",
    }
    for label, p_ in ver_files.items():
        if not p_.is_file():
            continue
        txt_ = p_.read_text(encoding="utf-8", errors="ignore")
        # 只看「标题口径」的版本声明：以 v 开头的版本号（CHANGELOG 里 v0.7.x 的历史
        # 记录不是声明，扫全篇会把合法历史记录误判成漂移）。USER_MANUAL 用 "v0.7.0+"
        # 的 + 后缀表示「及以上」，规范化掉再比。
        for m_ in re.finditer(r"v(\d+\.\d+\.\d+)\+?", txt_):
            if m_.group(1) != actual_version:
                return False, (f"{label} headline claims version v{m_.group(1)} but package "
                               f"__version__ is {actual_version} (stale doc version)")
        for m_ in re.finditer(r"(\d+)\s*(?:个工具|个注册原子工具|tools)\b", txt_):
            claimed = int(m_.group(1))
            if claimed != n_tools:
                return False, (f"{label} claims {claimed} tools but TOOL_REGISTRY has "
                               f"{n_tools} (stale doc tool count)")

    # 6. pyproject.toml 版本与 __version__ 对账（P0 治理项）：上面对账只覆盖了
    #    三份 Markdown 文档，漏掉 pyproject.toml。若只改 __init__.__version__
    #    忘了 pyproject.toml（或反之），打包/发布版本会与包内 __version__ 不一致，
    #    而 README/USER_MANUAL 恰好同步时这道分叉查不出来。实测本会话踩过：
    #    pyproject 停在 0.16.15 而 __version__ 已是 0.16.15 之外（或反之）无人发现。
    pyproject_p = ROOT / "pyproject.toml"
    if pyproject_p.is_file():
        m_pp = re.search(r'^version\s*=\s*"([^"]+)"',
                         pyproject_p.read_text(encoding="utf-8"), re.MULTILINE)
        if not m_pp:
            return False, "cannot parse version in pyproject.toml"
        if m_pp.group(1) != actual_version:
            return False, (f"pyproject.toml version {m_pp.group(1)} != package "
                           f"__version__ {actual_version} (stale release version)")

    # 6b. 包内 FEATURES.md 快照必须与 docs/FEATURES.md 一致（代码审查 F-05）。
    # 这个漂移在 CI 里全程绿灯：`_data/FEATURES.md` 是随 wheel 发布的诊断码
    # 事实源，曾长期停在 26 工具的旧版（67 码），而 docs 已到 86 码，
    # MCP 客户端因此静默丢失 19 个错误码定义（E093/E094/E095/E100–E108 等）。
    # 两者的唯一职责就是"内容相同"，不一致必然是忘记同步。
    _pkg_features = ROOT / "fpga_toolbox" / "_data" / "FEATURES.md"
    _doc_features = ROOT / "docs" / "FEATURES.md"
    if _pkg_features.is_file() and _doc_features.is_file():
        if _pkg_features.read_text(encoding="utf-8", errors="ignore") != \
                _doc_features.read_text(encoding="utf-8", errors="ignore"):
            return False, (
                "fpga_toolbox/_data/FEATURES.md (the snapshot shipped inside the "
                "wheel and read by mcp_resources.diagnostic_codes) differs from "
                "docs/FEATURES.md. MCP clients would silently see a stale "
                "diagnostic-code table. Copy docs/FEATURES.md over the snapshot.")

    # 7. changelog/ 数字前缀唯一性（转发文件豁免）
    cl_ok, cl_detail = _check_changelog_numbering()
    if not cl_ok:
        return False, cl_detail

    return True, (f"version {actual_version} + {n_tools} tools consistent across "
                  f"pyproject.toml + README/USER_MANUAL/FEATURES + "
                  f"{len(TOOL_REGISTRY)} tools documented + "
                  f"HTML docs in sync + 0 broken links + {len(declared)} diagnostic codes documented"
                  f" + {cl_detail}")


def _check_layer6_rtl_and_tb_integrity() -> Tuple[bool, str]:
    ref = ROOT / "examples" / "multi_bus_ref"
    duts = sorted(p for p in ref.rglob("*.sv") if not p.name.startswith("tb_"))
    for sv in duts:
        r = tool_extract_interfaces(str(sv))
        if not r["ok"]:
            return False, f"extract_interfaces failed on {sv.name}: {r.get('error')}"
    subdirs = [ref, ref / "complex_datapath", ref / "soc_fabric", ref / "full_conversion_suite", ref / "omni_hub"]
    for sub in subdirs:
        if not sub.is_dir():
            continue
        lr = tool_lint_tb(str(sub))
        if not lr["ok"] or lr["data"]["warning_count"] > 0:
            return False, f"lint_tb failed on {sub.name}: e={lr['data']['error_count']} w={lr['data']['warning_count']}"
    return True, f"{len(duts)}/{len(duts)} DUTs parsed cleanly + 5/5 TB dirs lint_tb 0 errors / 0 warnings"


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 强制成 UTF-8。

    Windows 上控制台默认用 locale 编码（cp1252），而本脚本的输出里含 em dash
    「—」与中文说明。CI 的 Windows job 实测直接崩：

        UnicodeEncodeError: 'charmap' codec can't encode characters in position 52-53

    崩在「打印 Layer 3 结果」这一步，导致后续 Layer 4 根本没跑 —— 表现为
    「门禁在某层失败」，而真实原因是**输出编码**，排查方向会被完全带偏。
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main() -> int:
    _force_utf8_stdio()
    ap = argparse.ArgumentParser(description="fpga_toolbox six-layer invariant & intent-drift gate")
    ap.add_argument("--fast", action="store_true", help="Skip full coverage trace (pre-commit mode)")
    ap.add_argument("--full", action="store_true", help="Run all 6 layers including 100% function coverage trace")
    args = ap.parse_args()

    layers: List[Tuple[str, Callable[[], Tuple[bool, str]]]] = [
        ("Layer 1: Schema<->Signature Bijection", _check_layer1_bijection),
        ("Layer 2: Adversarial Anti-False-Pass Matrix", _check_layer2_adversarial_invariants),
        ("Layer 3: Static Hygiene (ruff + compileall)", _check_layer3_static_hygiene),
        ("Layer 5: Intent-Drift & Docs Sync", _check_layer5_intent_and_docs),
        ("Layer 6: RTL AST & TB Lint Integrity", _check_layer6_rtl_and_tb_integrity),
    ]
    if args.full or not args.fast:
        layers.insert(3, ("Layer 4: 100% Function Coverage Floor", _check_layer4_function_coverage))

    failed = 0
    for label, fn in layers:
        ok, detail = fn()
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {label}: {detail}")
        if not ok:
            failed += 1
    if failed:
        print(f"\nINVARIANT GATE FAILED ({failed} layer(s) violated)")
        return 1
    print(f"\nALL {len(layers)} INVARIANT LAYERS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

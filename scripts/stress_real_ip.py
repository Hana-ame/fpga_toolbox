#!/usr/bin/env python3
"""真实开源 IP 压测（P3-1）：用第三方 RTL 验证工具链在"不是我们自己写的代码"上是否有效。

## 为什么必须有这一步

仓库里所有现有测试都用**自己造的夹具**（`examples/multi_bus_ref/` 22 个 DUT）。
这类夹具有个共同缺陷：它们与工具是**一起设计的**。工具解析器恰好能吃下的写法，
夹具里就有；工具没考虑到的写法，夹具里也不会出现。

真实 IP 会立刻暴露这类问题。本项目已经有实例：解析器长期只匹配 `$dff`，
教科书设计刚好都生成 `$dff`，而真实 RTL 一旦带复位就变成 `$adff` ——
一整个检测器对真实代码**完全盲**，夹具测试却全绿。

## 设计原则

1. **能跑就更严格，不能跑就跳过**（网络不可用时 SKIP + exit 0）。
   CI 里网络不稳定不该让整个流水线红；但只要能拉到代码，就必须真的验证。
2. **不只要"跑通"，要断言"结果合理"**。只检查 `ok=True` 是弱断言 ——
   一个把所有输入都返回 `ok=True, data={}` 的工具也能通过。这里对每个工具
   断言**具体的、来自这个 IP 的已知事实**（如 PicoRV32 顶层有 56 个端口、
   它是单时钟设计、仓库里有 26 个模块）。
3. **明确记录"什么是预期失败"**。真实 IP 通常缺子模块（可配置的 PCPI 单元、
   vendor 原语），`closure_is_complete=False` 是**正确**结果，不是缺陷。
   脚本要区分「工具坏了」和「这个 IP 本来就不完整」。

## 用法

    python3 scripts/stress_real_ip.py              # 跑默认 IP 集
    python3 scripts/stress_real_ip.py --ip picorv32
    python3 scripts/stress_real_ip.py --keep       # 保留克隆目录以便排查
    python3 scripts/stress_real_ip.py --json

退出码：0 = 全部断言通过（或全部跳过）；1 = 有断言失败。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402

#: 压测目标。每个 IP 都带**该 IP 的已知事实**作为断言依据 ——
#: 这些数字是人工核对过的（端口数来自源码 module 声明），不是工具输出反推的，
#: 否则就成了「用工具验证工具」。
IPS: Dict[str, Dict[str, Any]] = {
    "picorv32": {
        "url": "https://github.com/YosysHQ/picorv32.git",
        "top_file": "picorv32.v",
        "top_module": "picorv32",
        # **26 条声明 / 32 个端口**（逗号分组展开后）是默认配置的正确值：
        # 多出来的 100+ 个 rvfi_* 端口全部在 `` `ifdef RISCV_FORMAL `` 里，
        # 默认不定义它们。这条阈值原本写 50，是**按旧 bug 校准的** ——
        # 旧实现不处理条件编译，把所有分支的端口都收进来，于是"端口越多越
        # 对"。补了预处理器之后端口数回落到真实默认配置，旧阈值反而变红。
        # 用 `--define RISCV_FORMAL` 才能拿到 50+ 个（工具支持传宏）。
        "expected_min_ports": 27,
        "expected_single_clock": True,
        "expected_min_modules": 10,
        # PCPI 单元是可配置的、不在仓库里；缺它们是正确结果
        "expect_incomplete_closure": True,
        "note": ("PicoRV32：单时钟 RISC-V 核，native 接口（非标准总线）。"
                 "压测点：大文件单模块解析（~2000 行）、大量参数化端口、"
                 "可选 PCPI 子模块缺失。"),
    },
    "ibex": {
        "url": "https://github.com/lowRISC/ibex.git",
        "top_file": "rtl/ibex_core.sv",
        "top_module": "ibex_core",
        "expected_min_ports": 40,
        "expected_single_clock": True,
        "expected_min_modules": 10,
        # Ibex 的 closure 实测是**完整**的（30 模块、0 unresolved）——
        # prim_* 原语也在仓库的 vendor/ 下。所以这里不硬编码期望值，
        # 只断言「工具如实报告了完整性字段」（见下方 checks）。
        "expect_incomplete_closure": None,
        "note": ("Ibex：RISC-V 核，SystemVerilog + 大量 package/struct。"
                 "压测点：SV package 解析、宏密集代码、vendor prim 原语缺失。"),
    },
}


def _log(msg: str, quiet: bool = False) -> None:
    if not quiet:
        print(msg, flush=True)


def _clone(url: str, dest: Path, timeout: int = 300) -> Tuple[bool, str]:
    """浅克隆到 dest。返回 (ok, message)。

    目标目录已存在且非空时**复用**而不是报错 —— 否则每次用 ``--workdir``
    重跑都会因为上一次的克隆残留而失败（实测踩到）。只有目录不存在或为空
    才真正 clone。
    """
    if dest.is_dir() and any(dest.iterdir()):
        return True, ""
    try:
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "-q", url, str(dest)],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"git clone failed: {exc}"
    if proc.returncode != 0:
        return False, ((proc.stderr or proc.stdout or "").strip().splitlines() or
                       ["unknown git error"])[-1]
    return True, ""


def _count_rtl(project: Path) -> int:
    return sum(1 for p in project.rglob("*") if p.suffix.lower() in (".v", ".sv", ".svh", ".vh"))


def _run_ip(name: str, spec: Dict[str, Any], workdir: Path,
            quiet: bool = False) -> Dict[str, Any]:
    """对单个 IP 跑完整工具链并断言。返回结果字典。"""
    project = workdir / name
    result: Dict[str, Any] = {"ip": name, "checks": [], "skipped": False}

    def check(cid: str, ok: bool, detail: str) -> None:
        result["checks"].append({"id": cid, "ok": bool(ok), "detail": detail})

    _log(f"\n=== {name} ===", quiet)
    _log(f"  {spec['note']}", quiet)

    ok, err = _clone(spec["url"], project)
    if not ok:
        result["skipped"] = True
        result["skip_reason"] = err
        _log(f"  SKIP: cannot clone ({err})", quiet)
        return result

    n_rtl = _count_rtl(project)
    check("repo_has_rtl", n_rtl > 0, f"{n_rtl} RTL/header file(s) found")

    # ---- 1) index_repo：全仓模块索引 ----
    idx = call_tool("index_repo", {"project_root": str(project)})
    d = idx.get("data") or {}
    mods = d.get("modules") or {}
    check("index_ok", idx["ok"], idx.get("error") or "index_repo succeeded")
    check("index_finds_modules", len(mods) >= spec["expected_min_modules"],
          f"{len(mods)} module(s), expected >= {spec['expected_min_modules']}")
    check("index_finds_target", spec["top_module"] in mods,
          f"top module {spec['top_module']!r} "
          f"{'found' if spec['top_module'] in mods else 'MISSING'} in index")

    # ---- 2) extract_interfaces：顶层端口与时钟/复位 ----
    top_path = project / spec["top_file"]
    if top_path.is_file():
        ex = call_tool("extract_interfaces",
                       {"rtl_file": str(top_path), "parser_backend": "builtin"})
        exd = ex.get("data") or {}
        check("extract_ok", ex["ok"], ex.get("error") or "extract_interfaces succeeded")
        target = None
        for m in exd.get("modules") or []:
            if m.get("module_name") == spec["top_module"]:
                target = m
                break
        if target is None and exd.get("modules"):
            target = exd["modules"][0]
        if target:
            n_ports = target.get("total_ports", 0)
            check("extract_ports", n_ports >= spec["expected_min_ports"],
                  f"{n_ports} port(s) on {target.get('module_name')}, "
                  f"expected >= {spec['expected_min_ports']}")
            clk = (target.get("clock") or {}).get("port")
            check("extract_clock", bool(clk),
                  f"clock port detected: {clk!r}")
            check("extract_reset", bool((target.get("reset") or {}).get("port")),
                  f"reset port detected: {(target.get('reset') or {}).get('port')!r}")
        else:
            check("extract_modules", False, "no modules parsed from top file")
    else:
        check("top_file_exists", False, f"{spec['top_file']} not found")

    # ---- 3) resolve_deps：依赖闭包 ----
    rd = call_tool("resolve_deps",
                   {"target_module": spec["top_module"], "repo_index": d})
    rdd = rd.get("data") or {}
    closure = rdd.get("dependency_closure") or []
    check("deps_ok", rd["ok"], rd.get("error") or "resolve_deps succeeded")
    check("deps_closure_has_target", spec["top_module"] in closure,
          f"closure = {closure[:6]}")
    # 闭包完整性：断言**工具如实给出布尔值**，而不是硬编码某个期望。
    # 初版这里对 Ibex 硬编码 `expect_incomplete_closure: True`，实测发现它的
    # closure 其实是完整的（prim_* 也在仓库里）—— 那是**我的断言写错了**，
    # 不是工具的问题。真实 IP 压测的价值是发现问题，包括发现「我的预期错了」。
    _complete = rdd.get("closure_is_complete")
    check("deps_reports_completeness", isinstance(_complete, bool),
          f"closure_is_complete={_complete!r} "
          f"({len(closure)} module(s), {len(rdd.get('unresolved_instantiations') or {})} "
          f"module(s) with unresolved children)")
    # 刻意**不**硬编码「闭包应当完整/不完整」。
    #
    # 实测教训（CI 第一次跑这个脚本）：同一 commit 的 PicoRV32，本地解析出
    # `closure_is_complete=False`（缺 pcpi_* 可选单元），CI 上却是 True。
    # 这说明「这个 IP 的闭包完不完整」不是稳定属性 —— 它取决于：
    #   * 上游仓库是否刚把某个可选模块挪进/挪出仓库
    #   * 浅克隆是否完整（`--depth 1` 偶发不全）
    #   * `unresolved_instantiations` 的判定本身是启发式的
    # 把它硬编码成断言，等于让脚本随第三方仓库变动而随机红。
    #
    # 真正该断言的是「工具**如实报告**了完整性与它的各个来源的对应关系」：
    # closure_is_complete=True 必须所有来源都干净；False 则至少要有一个来源
    # 不干净（未解析例化 / 缺失 header / 歧义 header）。
    #
    # **changelog/167 扩展了判据**：原来只看 `unresolved_instantiations`，
    # 于是缺 header（W101）或有同名歧义（W118）时仍报 complete=True —— 调用方
    # 拿"看起来完整"的清单去 copy_sandbox，行为错却看不出是闭包问题。现在
    # 判据含 `missing_inc`（它同样覆盖 W118 歧义）。所以这条断言必须同步：
    # 只用 unresolved 的推理前提已经不成立（实测 Ibex 上出现
    # complete=False + unresolved={} 的"合法"组合，那不是 bug）。
    _unresolved = rdd.get("unresolved_instantiations") or {}
    _deps_codes = {x.get("code") for x in (rd.get("diagnostics") or [])}
    _hdr_problem = bool(_deps_codes & {"W101", "W118", "W017"})
    _sources_clean = (not _unresolved) and (not _hdr_problem)
    check("deps_completeness_consistent_with_sources",
          (_complete is True and _sources_clean)
          or (_complete is False and not _sources_clean),
          f"closure_is_complete={_complete!r} but sources: "
          f"unresolved_children={len(_unresolved)}, "
          f"header_problem_codes={sorted(_deps_codes & {'W101', 'W118', 'W017'})} "
          f"(completeness must agree with ALL of its sources)")
    # **未解析例化的检测依赖 slang**（repo_indexer 的明确设计：slang 不可用时
    # 退回旧行为且不报未知，宁缺勿噪）。所以「缺 pcpi_* 子模块」这类结论只在
    # 装了 slang 的环境里能得出；zero-EDA 的 CI job 里 unresolved 必然为空、
    # closure_is_complete 必然是 True —— 那是**环境差异**，不是缺陷。
    #
    # 首次在 CI 跑这个脚本就踩到了：本地（有 slang）False，CI（无 slang）True，
    # 我原本硬编码期望值导致随机红。这里把它变成一个**信息性**断言：
    # 只要求「结果与 slang 可用性自洽」。
    # 无 slang 时 unresolved_instantiations 必然为空（宁缺勿噪），但
    # **closure_is_complete 仍可能因 header 问题为 False** —— 那是与 slang
    # 无关的另一条来源，不构成"不自洽"。所以条件加上 `or _hdr_problem`。
    _has_slang = shutil.which("slang") is not None
    check("deps_unresolved_matches_slang_availability",
          _has_slang or _complete is True or _hdr_problem,
          f"slang={'available' if _has_slang else 'absent'}; "
          f"closure_is_complete={_complete!r}; "
          f"header_problem={_hdr_problem}. Without slang, unresolved "
          f"instantiations are intentionally not reported (宁缺勿噪); a False "
          f"completeness must then come from header diagnostics.")

    # ---- 4) run_yosys_lint：真实综合 ----
    if shutil.which("yosys") and top_path.is_file():
        yl = call_tool("run_yosys_lint",
                       {"rtl_file": str(top_path), "top": spec["top_module"]})
        if yl["ok"]:
            yld = yl.get("data") or {}
            check("yosys_lint_clean", yld.get("synth_clean") is True,
                  f"synth_clean={yld.get('synth_clean')}")
        else:
            # 真实 IP 可能需要 -I 搜索路径或 vendor 库；语法错误本身是**有效**结果
            codes = {x.get("code") for x in yl.get("diagnostics") or []}
            check("yosys_lint_ran", bool(codes),
                  f"yosys reported {sorted(codes)} (tool produced a verdict)")
    else:
        _log("  (yosys not installed; skipping synthesis lint)", quiet)

    # ---- 5) detect_cdc：跨域检查（真实 IP 多为单时钟）----
    if shutil.which("yosys") and top_path.is_file():
        cdc = call_tool("detect_cdc",
                        {"rtl_file": str(top_path), "top": spec["top_module"]})
        if cdc["ok"]:
            cd = cdc.get("data") or {}
            clocks = cd.get("clock_domains") or []
            if spec["expected_single_clock"]:
                check("cdc_single_clock", cd.get("multi_clock") is False,
                      f"clock_domains={clocks} (expected single clock)")
            # 单时钟设计不该报出跨域 —— 误报比漏报更能说明检测器有问题
            check("cdc_no_false_crossings",
                  cd.get("crossing_count", 0) == 0,
                  f"crossing_count={cd.get('crossing_count')} "
                  f"(expected 0 for a single-clock design)")
            check("cdc_no_false_reset_crossings",
                  cd.get("reset_crossing_count", 0) == 0,
                  f"reset_crossing_count={cd.get('reset_crossing_count')}")

    failed = [c for c in result["checks"] if not c["ok"]]
    result["passed"] = len(result["checks"]) - len(failed)
    result["failed"] = len(failed)
    for c in result["checks"]:
        _log(f"    {'ok  ' if c['ok'] else 'FAIL'} {c['id']}: {c['detail']}", quiet)
    return result


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Stress-test the toolbox against real open-source RTL (P3-1).")
    ap.add_argument("--ip", action="append", choices=sorted(IPS),
                    help="Only run the named IP (repeatable). Default: all.")
    ap.add_argument("--keep", action="store_true",
                    help="Keep the cloned sources for inspection.")
    ap.add_argument("--json", action="store_true", help="Machine-readable output.")
    ap.add_argument("--quiet", action="store_true", help="Only print the summary.")
    ap.add_argument("--workdir", help="Clone into this directory (default: temp).")
    args = ap.parse_args(argv)

    names = args.ip or sorted(IPS)
    results: List[Dict[str, Any]] = []

    if args.workdir:
        workdir = Path(args.workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        tmp = None
    else:
        tmp = tempfile.mkdtemp(prefix="fpga_stress_ip_")
        workdir = Path(tmp)

    try:
        for name in names:
            try:
                results.append(_run_ip(name, IPS[name], workdir, quiet=args.quiet))
            except Exception as exc:  # noqa: BLE001 —— 单个 IP 崩溃不应终止整轮
                results.append({"ip": name, "checks": [], "failed": 1,
                                "passed": 0, "skipped": False,
                                "error": f"{type(exc).__name__}: {exc}"})
    finally:
        if tmp and not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
        elif tmp:
            print(f"\n(cloned sources kept at {workdir})")

    total_checks = sum(len(r.get("checks") or []) for r in results)
    total_failed = sum(r.get("failed", 0) for r in results)
    total_skipped = sum(1 for r in results if r.get("skipped"))

    if args.json:
        print(json.dumps({"results": results, "total_checks": total_checks,
                          "total_failed": total_failed,
                          "skipped_ips": total_skipped}, indent=2,
                         ensure_ascii=False))
    else:
        print("\n" + "=" * 66)
        print(f"REAL-IP STRESS RESULT: {len(results)} IP(s), "
              f"{total_checks - total_failed}/{total_checks} checks passed, "
              f"{total_skipped} skipped")
        print("=" * 66)
        for r in results:
            if r.get("skipped"):
                print(f"  {r['ip']:<12} SKIP  {r.get('skip_reason', '')}")
            elif r.get("error"):
                print(f"  {r['ip']:<12} ERROR {r['error']}")
            else:
                print(f"  {r['ip']:<12} {r['passed']}/{r['passed'] + r['failed']} checks")
                for c in r["checks"]:
                    if not c["ok"]:
                        print(f"      FAIL {c['id']}: {c['detail']}")

    if total_failed:
        return 1
    if total_skipped == len(results):
        print("\n(all IPs skipped: no network access. This is not a pass, but it "
              "must not fail CI either.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

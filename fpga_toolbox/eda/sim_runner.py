"""Tool 10: Verilator + slang simulation runner with stdbuf log retention and suite identity checks."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))
    __package__ = "fpga_toolbox.eda"

from ..core.types import err_result, ok_result
from .eda_env import probe_eda_env

# 套件**结束汇总行**：`PASS: <suite> ...` / `FAIL: <suite> ...`。
# 生成器（sim.sh / protocol_tb_emitter）在每个套件 $finish 之前必定打印恰好一条。
_SUITE_SUMMARY_RE = re.compile(r"^\s*(PASS|FAIL)\s*:", re.MULTILINE)


def verify_suite_identities(log_text: str, expected_suites: List[str]) -> Dict[str, Any]:
    """逐套件核对身份与完成度（不只是「日志里出现过 PASS」）。

    背景（真实踩坑，两处都是静默假通过）：
      1. 旧实现「任意行匹配 \bPASS\b 就判该套件 PASS」。一个套件打印了
         `[CHECK] id=C1 | status=PASS` 之后、在 `$finish` 之前崩溃（断言挂 /
         段错误 / 超时被杀），仍被判成 PASS —— 而它根本没跑完。
      2. 完成度只看「日志里 PASS/FAIL 汇总行的**总数** >= 启动的套件数」。
         若 A 打了两条 PASS: 而 B 一条都没有（B 崩了），总数仍然够，B 被放行。
         实测：A 重复打印 + B 崩溃 → overall_status=PASS。

    正确口径：每个**启动过**的套件都必须有自己的结束汇总行，且该行必须是
    `PASS:`；崩溃的套件只有 STARTED / 无汇总行 → 判 FAIL。
    """
    results: Dict[str, str] = {}
    summaries: Dict[str, str] = {}
    # 收到过**套件级** `FAIL:` 汇总行的套件。只有这些套件禁止被后续 PASS
    # 汇总行翻案；`[CHECK] status=FAIL` 明细不进入此集合。
    summary_failed: set = set()
    current: Optional[str] = None
    # 真实 sim.sh 打印的 header 是 `== sim: <name> (top=<top>) ==`，套件名后可能
    # 带 (top=...) / (WAIT=...) 等参数。旧正则要求套件名后紧跟 `==`，对真实日志
    # 永远匹配不到 → 把所有套件误判为 missing，「逐套件身份核对」这个反静默
    # 通过护栏对真实日志从不生效（实测踩过）。
    hdr_re = re.compile(r"==\s*sim:\s*([A-Za-z0-9_-]+)")
    for line in log_text.splitlines():
        m_hdr = hdr_re.search(line)
        if m_hdr:
            current = m_hdr.group(1)
            # 同名 suite **重跑**时必须重置状态：旧实现用 `setdefault`（只在
            # 缺失时写入），于是「第一次 PASS、第二次被截断/无任何输出」会沿用
            # 第一次的 PASS 与 summaries，判 all_verified=True（实测）。
            # 一个被截断的重跑不该算通过。这里改成每次遇到 suite 头都重置为
            # STARTED，并丢弃该 suite 之前的汇总行记录（后续必须以它自己的
            # 汇总行重新证明通过）。
            results[current] = "STARTED"
            summaries.pop(current, None)
            summary_failed.discard(current)
            continue
        if current:
            # 该套件自己的结束汇总行：以该行开头、且套件名匹配（或首词不是套件名
            # 的通用汇总 `PASS: all N checks passed` 也认，见下）。
            #
            # **必须先在 FAIL 关键词之前判汇总行**：生成的 TB 会打印逐事务
            # `[CHECK] id=... | status=FAIL | exp=... | got=...` 明细行，
            # 里面含 `FAIL` 字样。旧实现把 FAIL 关键词检查放在前面，于是
            # 「某条 JSON/CHECK 明细失败 + 套件汇总打印 PASS:」会直接把套件判
            # FAIL —— 实测 `[CHECK] id=C1 | status=FAIL` + `PASS: apb all 8
            # checks passed` 得到 observed={'apb':'FAIL'} 而
            # summaries={'apb':'PASS'}，两者自相矛盾。
            m_sum = _SUITE_SUMMARY_RE.match(line)
            if m_sum:
                verdict = m_sum.group(1)
                summaries.setdefault(current, verdict)
                # 套件级汇总行才是最终裁决。规则：**套件级 FAIL 是粘性的** ——
                # 先出现 `FAIL: <suite> ...` 再出现 `PASS: <suite> ...` 时，
                # 后面的 PASS 不能翻案（实测旧实现会翻，日志里写着 FAIL 却
                # 报 all_verified=True，是静默通过）。
                # 但要注意与「[CHECK] 明细 status=FAIL + 汇总 PASS」区分：
                # 后者是逐事务明细，汇总行权威性更高，应判 PASS（缺陷 154/155
                # 的既定口径，见 test_check_lines_and_suite_summary_precedence）。
                # 两者差别就在「这一行本身是不是汇总行」—— 这里正是汇总行分支，
                # 所以只需处理汇总行之间的粘性。
                # 关键区分：**套件级汇总行**的 FAIL 才是粘性的；
                # `[CHECK] status=FAIL` 这类明细行进的是下面的通用 FAIL 分支，
                # 不算「套件级否决」，因此汇总 PASS 仍可覆盖它（缺陷 154/155）。
                if verdict == "FAIL":
                    summary_failed.add(current)
                    results[current] = "FAIL"
                elif current not in summary_failed:
                    results[current] = "PASS"
                continue
            # 明确的失败信号（崩溃/断言痕迹，或套件级 FAIL 行）。CHECK 明细里
            # 的 status=FAIL 也走这里 —— 在**没有**汇总行时它仍是失败证据。
            if re.search(r"\bFAIL\b|\$fatal|ERROR:|Assertion failed|Segmentation fault",
                         line, re.IGNORECASE):
                if results.get(current) != "PASS" or current not in summaries:
                    results[current] = "FAIL"
    # 启动过但没有**自己的**结束汇总行 => 中途崩溃，判 FAIL。
    # 旧实现只转换 `status == "PASS"`，而**从未打印汇总行**的套件状态是
    # "STARTED"，它被漏掉了：实测「apb 打印 PASS，axi4 只打印 header 就崩溃」
    # 得到 observed={'apb':'PASS','axi4':'STARTED'}、failed=[]、
    # all_verified=true —— 一个崩溃的套件没让终局判负（缺陷 191）。
    # 三态都要覆盖：PASS（曾判过通过）、STARTED（一条汇总都没有）、以及
    # 其它非 FAIL 状态（保守一律转 FAIL）。
    for name, status in list(results.items()):
        if status != "FAIL" and name not in summaries:
            results[name] = "FAIL"
    missing = [s for s in expected_suites if s not in results]
    # failed 必须包含**实际观察到的** FAIL，而不只是预期里的：
    # 旧实现 `failed = [s for s in expected_suites ...]`，调用方不传
    # expected_suites 时恒为 []，于是「apb PASS + axi4 崩溃」得到
    # failed=[]、all_verified=true —— 一个真实崩溃被报告成核对通过
    # （缺陷 191）。这里把观察到的 FAIL 一并纳入（保序去重）。
    failed: List[str] = [s for s in expected_suites
                         if results.get(s) != "PASS" and s not in missing]
    for _n, _st in results.items():
        if _st == "FAIL" and _n not in failed and _n not in missing:
            failed.append(_n)
    return {
        "expected": expected_suites,
        "observed": results,
        "summaries": summaries,
        "missing": missing,
        "failed": failed,
        # all_verified：「没有缺失、没有失败」—— 现在 failed 也覆盖实际观察到
        # 的 FAIL，因此无预期套件时若日志里有套件崩溃，这里会正确地变 False。
        # 没有任何观察结果时仍为 True（自审计 A6 依赖：不能对「无预期且无观察」
        # 假报警），「是否真的观察过」由 observed_any 单独表达。
        "all_verified": not missing and not failed,
        # 但 `all_verified=True` + `observed={}` 会被误读成「核对通过」，实际
        # 是什么都没核对（`expected_suites` 为空且日志里也没有任何 suite 头）。
        # 单独给出「是否真的观察到套件」的布尔，调用方据此区分两者。
        "observed_any": bool(results),
        "verified_any": bool(results) and not missing and not failed,
    }


def _collect_waveforms(dirs: List[Path]) -> List[Dict[str, Any]]:
    """扫描给定目录下的波形文件（VCD / FST / LXT2 / WLF / SHM）。

    波形是仿真最直接的证据：断言挂了但没人知道周期号时，只能靠波形回溯。
    但"有波形"不能只凭 TB 里写了 `$dumpvars` —— Verilator 在没有 `--trace`
    时只打一条 `-Info: $dumpvar ignored, as Verilated without --trace`，
    仿真照常 exit 0 并报 PASS，波形文件根本不存在（实测复现）。
    所以必须**在文件系统上确认产物存在且非空**。
    """
    pats = {".vcd": "VCD", ".fst": "FST", ".lxt2": "LXT2", ".wlf": "WLF", ".shm": "SHM"}
    found: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file():
                continue
            kind = pats.get(p.suffix.lower())
            if not kind:
                continue
            key = str(p.resolve())
            if key in seen:
                continue
            seen.add(key)
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            found.append({
                "path": str(p),
                "kind": kind,
                "size_bytes": size,
                "empty": size == 0,
            })
    return found


def _collect_logs(dirs: List[Path], exclude: set[str]) -> List[Dict[str, Any]]:
    """收集完整日志文件（.log / .txt / .rpt），排除已作为波形处理的文件。

    去重是必需的：调用方传的目录列表常出现重叠（脚本所在目录与 log_dir 相同、
    或一个目录是另一个的父目录），旧实现逐个 `rglob` 直接 append，于是同一个
    文件被记录多次 —— 实测 `run_sim(sim_script=<dir>/s.sh, log_dir=<同目录>)`
    返回两条完全相同的 `log_files` 条目（缺陷 193）。按 **realpath** 去重
    （符号链接/相对路径写法不同但指向同一文件时也要合并）。
    """
    found: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file():
                continue
            key = str(p.resolve())
            if key in exclude or key in seen:
                continue
            if p.suffix.lower() not in (".log", ".txt", ".rpt"):
                continue
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            seen.add(key)
            found.append({"path": str(p), "size_bytes": size, "empty": size == 0})
    return found


def _fst_available(verilator_bin: str) -> tuple[bool, str]:
    """探测 --trace-fst 是否真的能构建（FST 需要 lz4 的**开发头文件**）。

    真实踩坑：本机 Verilator 5.054 自建时装了 liblz4 运行时（liblz4.so.1），
    但没有 lz4.h，于是 `--trace-fst` 在链接阶段 fatal error: lz4.h: No such
    file。更糟的是如果 obj_* 里已有 VCD 二进制，脚本会**复用它**，产出一个
    名为 .fst、内容其实是 VCD 的假文件——只检查扩展名完全看不出问题。

    这里做一个极小规模的编译探测，把「不支持」变成显式错误，而不是静默
    降级或产出假格式文件。
    """
    import subprocess as _sp

    probe_src = (
        'module probe; initial begin $dumpfile("a.fst"); $dumpvars(0, probe); $finish; end\n'
        "endmodule\n"
    )
    with tempfile.TemporaryDirectory(prefix="fst_probe_") as td:
        sv = Path(td) / "probe.sv"
        sv.write_text(probe_src, encoding="utf-8")
        try:
            proc = _sp.run(
                [verilator_bin, "--binary", "--trace-fst", "-j", "1", "-Wno-fatal",
                 "--top-module", "probe", str(sv), "-o", "sim", "-Mdir", str(Path(td) / "obj")],
                capture_output=True, text=True, timeout=180, check=False,
                encoding="utf-8", errors="replace",
            )
        except (OSError, _sp.TimeoutExpired) as exc:
            return False, f"could not probe --trace-fst: {exc}"
        if proc.returncode != 0:
            blob = (proc.stdout or "") + (proc.stderr or "")
            if "lz4" in blob.lower():
                return False, (
                    "verilator --trace-fst needs the lz4 development headers (lz4.h) "
                    "at build time. Install liblz4-dev / lz4-devel, or use waveform_format='vcd'."
                )
            first = next((ln.strip() for ln in blob.splitlines() if ln.strip()), "unknown error")
            return False, f"verilator --trace-fst build failed: {first[:200]}"
    return True, ""


def tool_run_sim(
    sim_script: str,
    suite: str = "all",
    expected_suites: Optional[List[str]] = None,
    timeout_sec: int = 300,
    seed: Optional[int] = None,
    wait_cycles: Optional[int] = None,
    require_slang: bool = False,
    log_dir: Optional[str] = None,
    waveform: bool = False,
    waveform_format: str = "vcd",
    require_waveform: bool = False,
    backend: str = "auto",
) -> Dict[str, Any]:
    # MCP / CLI 调用方常把数字参数序列化成字符串（JSON number → str），
    # schema 虽声明 integer，但 call_tool 不做类型强制。若直接把 str 传给
    # subprocess.run(timeout=...)，其内部 `timeout - (now - start)` 会报
    # `unsupported operand type(s) for +: 'float' and 'str'`（实测踩过）。
    # 这里在边界显式转换并给出可读错误，而不是让 TypeError 冒泡。
    try:
        timeout_sec = int(timeout_sec)
    except (TypeError, ValueError):
        return err_result("run_sim", f"timeout_sec must be an integer, got {timeout_sec!r}")
    for _name, _val in (("seed", seed), ("wait_cycles", wait_cycles)):
        if _val is not None:
            try:
                int(_val)
            except (TypeError, ValueError):
                return err_result("run_sim", f"{_name} must be an integer, got {_val!r}")
    seed = int(seed) if seed is not None else None
    wait_cycles = int(wait_cycles) if wait_cycles is not None else None

    # 波形格式白名单（避免把非法值透传到 verilator CLI 而得到晦涩报错）
    waveform_format = (waveform_format or "vcd").lower().strip()
    if waveform_format not in ("vcd", "fst"):
        return err_result(
            "run_sim",
            f"waveform_format must be 'vcd' or 'fst', got {waveform_format!r}",
            diagnostics=[{"severity": "ERROR", "code": "E024", "path": "waveform_format",
                          "message": f"Unsupported waveform format {waveform_format!r}."}],
        )
    # require_waveform 而没有 waveform 是自相矛盾的组合：要求「必须有波形」
    # 却不让脚本开启 --trace，必然什么也抓不到。旧实现直接放行、返回 ok=True
    # （还会把上一次运行遗留的波形文件误当成这次的证据）——典型的静默通过。
    if require_waveform and not waveform:
        return err_result(
            "run_sim",
            "require_waveform=true needs waveform=true: without --trace verilator "
            "silently ignores $dumpvars, so no waveform can ever be produced.",
            diagnostics=[{"severity": "ERROR", "code": "E024", "path": "require_waveform",
                          "message": "require_waveform=true requires waveform=true."}],
        )

    # ---- 后端分发 ----
    # 此前 run_sim 硬绑 Verilator：`probe_eda_env()` 检查 verilator 版本，不满足
    # 就整个拒绝。于是 emit_testbench 契约路径产出的 **cocotb Makefile** 永远
    # 跑不通（它甚至不是 shell 脚本），iverilog 用户也被一刀切挡在门外。
    # 现在按 backend 分发校验与执行方式：
    #   auto      —— 依据入口形态判断（Makefile→cocotb，*.sh 里出现 iverilog→
    #                iverilog，其余按 verilator）
    #   verilator —— 驱动协议路径生成的 run_*.sh（需要 verilator）
    #   cocotb    —— 驱动 `make` + cocotb Makefile（需要 cocotb / sim 构建器）
    #   iverilog  —— 驱动 iverilog + vvp（零商业/半商业依赖，最轻量）
    backend = (backend or "auto").lower().strip()
    if backend not in ("auto", "verilator", "cocotb", "iverilog"):
        return err_result(
            "run_sim",
            f"backend must be 'auto', 'verilator', 'cocotb' or 'iverilog', got {backend!r}",
            diagnostics=[{"severity": "ERROR", "code": "E024", "path": "backend",
                          "message": f"Unsupported simulation backend {backend!r}."}],
        )

    script_p = Path(sim_script)
    if not script_p.is_file():
        # 同理：空字符串 = 没给，不是"路径不存在"。空消息会让调用方困惑。
        if not str(sim_script or "").strip():
            return err_result(
                "run_sim",
                "sim_script is empty: provide the path to the simulation entry "
                "script (e.g. run_<mod>_<proto>.sh).",
                diagnostics=[{"severity": "ERROR", "code": "E009", "path": "sim_script",
                              "message": "sim_script is empty."}],
            )
        return err_result(
            "run_sim",
            f"Simulation entry script not found: {sim_script}",
            diagnostics=[{"severity": "ERROR", "code": "E009", "path": sim_script,
                          "message": "The script path does not exist or is not a file."}],
        )

    is_makefile = (script_p.suffix.lower() in (".mk",)
                   or script_p.name in ("Makefile", "makefile", "GNUmakefile"))
    if backend == "auto":
        # Makefile 只能是 cocotb 路径（协议路径产出的是 run_*.sh）
        backend = "cocotb" if is_makefile else "verilator"

    # 入口形态与后端不匹配时**必须当场拒绝**：把 Makefile 交给
    # `bash Makefile` 会得到 127 "command not found"（旧实现就是这样误导用户
    # 去查 bash 而不是 make），把 shell 脚本交给 make 会报 "No targets"。
    # 这类错误信息完全没有指向真实原因，所以在分发阶段就拦住。
    if is_makefile and backend in ("verilator", "iverilog"):
        return err_result(
            "run_sim",
            f"{script_p.name} is a Makefile, which the '{backend}' backend cannot "
            f"execute (it runs `bash <script>`). Use backend='cocotb' for cocotb "
            "Makefiles (it runs `make -C <dir> SIM=verilator`), or point run_sim at "
            "the generated run_*.sh shell script for the protocol-testbench path.",
            data={"script": str(script_p.resolve()), "detected": "makefile",
                  "backend": backend},
        )
    if (not is_makefile) and backend == "cocotb":
        return err_result(
            "run_sim",
            f"backend='cocotb' expects a cocotb Makefile, but {script_p.name} is "
            "not one. Point run_sim at the Makefile produced by "
            "`emit_testbench --spec-path`, or use backend='verilator' for the "
            "run_*.sh scripts.",
            data={"script": str(script_p.resolve()), "detected": "script",
                  "backend": backend},
        )

    # **suite 白名单（E017）必须在 env 探测之前**：这是纯字符串校验，不依赖任何
    # 外部工具。若放在 cocotb 分支深处（env 探测之后），zero-EDA / 无 cocotb 的
    # 环境（CI 的 zero-EDA job）会先因缺 make/cocotb 报 E020 而返回，**永远到不了
    # E017** —— 诊断码成了死代码（CI 的 check_diag_coverage 抓到 E017 从未被测试
    # 触发）。注入面本身（TESTS=<suite> 的 $(shell ...)）无论装不装 EDA 都必须挡，
    # 故尽早校验。
    if backend == "cocotb" and suite and suite not in ("all", "") \
            and not re.fullmatch(r"[A-Za-z0-9_.,-]+", suite):
        return err_result(
            "run_sim",
            f"Invalid suite name for the cocotb backend: {suite!r}. "
            "suite is passed to GNU make as a TESTS=<suite> variable "
            "assignment, where '$(shell ...)' would execute arbitrary "
            "commands; only [A-Za-z0-9_.,-] are allowed.",
            diagnostics=[{"severity": "ERROR", "code": "E017",
                          "path": "suite",
                          "message": "suite contains characters not "
                                     "allowed for a make variable value"}],
        )

    # 契约路径（emit_testbench --spec-path）产出的是 **Makefile**，不是可执行
    env_info = probe_eda_env()

    # 后端能力校验：只检查**该后端真正需要**的东西。
    # 旧实现无条件要求 Verilator >= 5.040，导致
    #   * cocotb Makefile 永远跑不了（它甚至不是 shell 脚本）；
    #   * iverilog 用户虽然装了 iverilog，仍被 Verilator 版本门槛拦住。
    # 每个后端给出各自的 E020 诊断，而不是一律报「Verilator requirement unmet」。
    if backend == "verilator" and not env_info["verilator"]["meets_min_version"]:
        return err_result(
            "run_sim",
            f"Verilator requirement unmet: {env_info['verilator']['message']}",
            diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.verilator", "message": env_info["verilator"]["message"]}],
        )
    if backend == "cocotb":
        missing = [t for t in ("make",) if shutil.which(t) is None]
        try:
            import cocotb  # noqa: F401
        except ImportError:
            missing.append("cocotb (python package)")
        # 生成的契约测试台 `from cocotbext.axi import ...` 还依赖 cocotbext-axi。
        # 只查 cocotb 本体不够：缺 cocotbext 时 make 能起 cocotb、跑到 Python
        # import 阶段才抛 ModuleNotFoundError: No module named 'cocotbext'，
        # 而 run_sim 只把它归类成笼统的 E022「Makefile is not buildable」——
        # 归因错误，用户不知道该装哪个包。这里提前显式检查（与 tb_emitter 生成
        # 的 Makefile 内的同款检查保持一致，两处都要能给出可操作的 pip 命令）。
        if "cocotb (python package)" not in missing:
            try:
                import cocotbext.axi  # noqa: F401
            except ImportError:
                missing.append("cocotbext-axi (python package)")
        if missing:
            # 安装命令必须与实际缺失的包对应：旧文案固定写 `pip install cocotb`，
            # 而缺的若是 cocotbext-axi，用户照着装了 cocotb 仍然失败。
            _pkgs = []
            if "cocotb (python package)" in missing:
                _pkgs.append("cocotb")
            if "cocotbext-axi (python package)" in missing:
                _pkgs.append("cocotbext-axi")
            _pip_hint = (
                f"Install with `pip install {' '.join(_pkgs)}`"
                if _pkgs else "Install the missing tools above")
            return err_result(
                "run_sim",
                "cocotb backend requires: " + ", ".join(missing) + ". "
                f"{_pip_hint} and make sure `make` is on PATH. "
                "This is a cocotb Makefile - run it with make, e.g. "
                "`make -C <dir> SIM=verilator`; "
                "run_sim does exactly that for you once the toolchain is present. "
                "To capture a waveform add VERILATOR_TRACE=1 (the generated Makefile "
                "already sets COCOTB_PLUSARGS=+WAVE).",
                diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.cocotb",
                              "message": "cocotb toolchain missing: " + ", ".join(missing)}],
            )
    if backend == "iverilog":
        missing = [t for t in ("iverilog", "vvp") if shutil.which(t) is None]
        if missing:
            return err_result(
                "run_sim",
                "iverilog backend requires: " + ", ".join(missing) + " on PATH.",
                diagnostics=[{"severity": "ERROR", "code": "E020", "path": "eda_env.iverilog",
                              "message": "iverilog toolchain missing: " + ", ".join(missing)}],
            )

    if require_slang and not env_info["slang"]["available"]:
        return err_result(
            "run_sim",
            "slang is required (require_slang=true) but not found on PATH.",
            diagnostics=[{"severity": "ERROR", "code": "E021", "path": "eda_env.slang", "message": "slang binary not found."}],
        )

    # FST 需要 lz4 开发头文件；不支持时必须显式报错，不能静默降级成 VCD
    # （那会产出「后缀 .fst、内容是 VCD」的假文件）。
    # 只有 verilator 直接以 `--trace-fst` 驱动时才需要这个探测；cocotb 由
    # Makefile 自己处理波形，iverilog 根本不产 FST。
    if waveform and waveform_format == "fst" and backend == "verilator":
        fst_ok, fst_msg = _fst_available(str(env_info["verilator"]["path"]))
        if not fst_ok:
            return err_result(
                "run_sim",
                f"waveform_format='fst' is not usable in this environment: {fst_msg}",
                diagnostics=[{"severity": "ERROR", "code": "E025", "path": "waveform_format",
                              "message": fst_msg}],
            )

    cmd: List[str] = []
    if env_info["stdbuf"]["available"]:
        cmd.extend(["stdbuf", "-oL", "-eL"])
    if backend == "cocotb":
        # cocotb 的标准入口是 Makefile（emit_testbench 契约路径产出）。
        # 关键：Makefile 里 `SIM ?= icarus` 之类的默认值会让「以为在跑
        # verilator、实际跑 icarus」，所以显式传 SIM=verilator 且允许调用方
        # 通过 sim_env 覆盖（见下方 run_env 里的 COCOTB_* 变量）。
        # 自定义 Makefile 名：make 默认只认 Makefile/makefile/GNUmakefile，
        # 传非默认名（如 cocotb.mk）必须显式 -f，否则被静默忽略、跑到默认目标。
        _mk_args = ["make", "-C", str(script_p.parent)]
        if script_p.name not in ("Makefile", "makefile", "GNUmakefile"):
            _mk_args.extend(["-f", script_p.name])
        _mk_args.append("SIM=verilator")
        if suite and suite not in ("all", ""):
            # cocotb 用 TESTS / MODULE 选择用例，不是位置参数。suite 的白名单
            # 校验已在上面（env 探测之前）完成 —— 这里 suite 必已合法，直接拼。
            # **GNU Make 变量注入面**：TESTS=<suite> 是命令行递归变量赋值，值里的
            # `$(shell ...)` 会在 make 展开时执行任意命令（实测
            # TESTS='$(shell echo PWNED)' 真的跑了 echo），故只放行
            # [A-Za-z0-9_.,-]（校验见上方 E017 分支）。
            _mk_args.append(f"TESTS={suite}")
        cmd.extend(_mk_args)
    elif backend == "iverilog":
        # iverilog 后端：调用方提供的是 shell 脚本（内部自己调 iverilog+vvp），
        # 与 verilator 后端一样用 bash 驱动；区别只在环境校验与不传 VERILATOR。
        cmd.extend(["bash", str(script_p.resolve()), suite])
    else:
        cmd.extend(["bash", str(script_p.resolve()), suite])

    import os
    import time

    run_env = os.environ.copy()
    # PWD 必须与子进程 cwd 一致。`subprocess.run(cwd=...)` 只改变工作目录，
    # **不会**更新环境里的 PWD；而 `os.environ["PWD"]` 仍是调用方的工作目录，
    # 被原样传给子进程。cocotb 的 Makefile 惯用 `VERILOG_SOURCES = $(PWD)/x.sv`，
    # 于是它在仓库根目录找 /home/.../fpga_toolbox/dut.sv 而不是 /tmp/coco/dut.sv：
    #     make: *** No rule to make target '.../dut.sv'
    # 实测踩中，且在 shell 里直接 `make` 完全正常（shell 会维护 PWD），
    # 只有被 run_sim 拉起时才失败 —— 典型的「工具调用与手工执行不一致」。
    run_env["PWD"] = str(script_p.parent.resolve())
    if backend in ("verilator", "cocotb") and env_info["verilator"]["path"]:
        run_env["VERILATOR"] = str(env_info["verilator"]["path"])
    if backend == "iverilog":
        run_env["IVERILOG"] = shutil.which("iverilog") or "iverilog"
    if seed is not None:
        run_env["SEED"] = str(seed)
    if wait_cycles is not None:
        run_env["WAIT"] = str(wait_cycles)

    # 波形 / 日志抓取：
    #   WAVE=1 让生成的 sim 脚本给 verilator 加 --trace / --trace-fst
    #   WAVE_FORMAT 选择 vcd / fst
    #   WAVE_DIR 存在时 TB 的 $dumpfile 会优先写到该目录（脚本侧使用）
    # 关键：Verilator 在没有 --trace 时**静默忽略** $dumpvars，
    # 只打一条 -Info，仿真仍 PASS、波形文件不存在。所以下面必须做产物断言。
    wave_dir_p: Optional[Path] = None
    if waveform:
        run_env["WAVE"] = "1"
        run_env["WAVE_FORMAT"] = waveform_format
        if log_dir:
            wave_dir_p = Path(log_dir).resolve()
            wave_dir_p.mkdir(parents=True, exist_ok=True)
            run_env["WAVE_DIR"] = str(wave_dir_p)
    elif log_dir:
        wave_dir_p = Path(log_dir).resolve()
        wave_dir_p.mkdir(parents=True, exist_ok=True)

    # 运行前对已有波形做快照。只看 mtime 不可靠：上一次运行刚产生、或
    # 文件系统时间精度较粗时，旧波形会被误认成「本次产出」——于是
    # require_waveform 在「这次其实没抓到」的情况下也能通过（静默通过）。
    # 用 (path -> (size, mtime)) 比对，只认新增或发生变化的文件。
    pre_wave_snapshot: Dict[str, tuple] = {}
    for d in [script_p.parent.resolve()] + ([Path(log_dir).resolve()] if log_dir else []):
        for w in _collect_waveforms([d]):
            try:
                st = Path(w["path"]).stat()
                pre_wave_snapshot[w["path"]] = (st.st_size, st.st_mtime)
            except OSError:
                continue

    started_at = time.time()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(script_p.parent),
            env=run_env,
            capture_output=True,
            text=True,
            # Windows 上 text=True 用 locale 编码（cp1252）解码，Verilator/sim.sh
            # 输出含非 ASCII 字节时抛 UnicodeDecodeError；显式 UTF-8 + replace
            # 保证日志总能被解析，而不是让编码问题打断仿真结果归一化。
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return err_result("run_sim", f"Simulation timed out after {timeout_sec}s: {exc}")
    elapsed = time.time() - started_at

    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    # 即使调用方没给 expected_suites，也要核对**实际启动过的**套件：
    # verify_suite_identities 会把「打印了 header 却没有结束汇总行」（崩溃/超时）
    # 的套件判 FAIL。旧实现 `if expected_suites else None` 直接跳过整段核对，
    # 于是不传 expected_suites 时 `suite_identity` 恒为 null —— 一份日志里明明有
    # 两个套件的完整汇总行，却既没核对身份、也没检查完成度（缺陷 190）。
    # 现在始终核对；expected 为空表示「不要求特定套件」，但观察到的每个套件
    # 仍必须自己证明跑完。
    identity = verify_suite_identities(combined, expected_suites or [])

    # ---- 完整日志持久化 ----
    # 旧实现只在返回值里放 stdout_tail/stderr_tail（各 4000/2000 字符），
    # 超长日志的开头被丢弃，事后无法回溯第一条断言失败附近的上下文。
    log_info: Optional[Dict[str, Any]] = None
    if log_dir:
        log_dir_p = Path(log_dir).resolve()
        log_dir_p.mkdir(parents=True, exist_ok=True)
        suite_tag = re.sub(r"[^\w.-]+", "_", suite or "all")
        log_path = log_dir_p / f"sim_{suite_tag}.log"
        log_path.write_text(combined, encoding="utf-8")
        log_info = {
            "path": str(log_path),
            "size_bytes": log_path.stat().st_size,
            "lines": combined.count("\n") + (1 if combined else 0),
            "truncated_in_response": len(combined) > 4000,
        }

    # ---- 波形产物收集与断言 ----
    # 搜索范围：脚本所在目录 + log_dir（sim 脚本把 obj_* 建在自己目录下，
    # 波形一般也落在 cwd，即脚本目录）。
    search_dirs: List[Path] = [script_p.parent.resolve()]
    if log_dir:
        search_dirs.append(Path(log_dir).resolve())
    waves = _collect_waveforms(search_dirs)
    # 只认「本次运行新增或发生变化」的波形：与运行前快照比对 (size, mtime)。
    # 单纯用 mtime >= started_at 会把上一次刚生成的文件算进来。
    # 注意：筛选必须**无条件**执行，不能只在 waveform=True 时做 —— 否则
    # waveform=False 时磁盘上的旧波形仍会出现在返回结果里，被调用方误读成
    # 「这次产出了波形」（实测：waveform=false + 旧 .vcd 时 files 非空）。
    fresh = []
    for w in waves:
        prev = pre_wave_snapshot.get(w["path"])
        try:
            st = Path(w["path"]).stat()
        except OSError:
            continue
        cur = (st.st_size, st.st_mtime)
        if prev is None or prev != cur:
            fresh.append(w)
    waves = fresh

    logs = _collect_logs(search_dirs, {w["path"] for w in waves})
    waste_evidence = {
        "requested": waveform,
        "format": waveform_format if waveform else None,
        "files": waves,
        "total_bytes": sum(w["size_bytes"] for w in waves),
        "empty_files": [w["path"] for w in waves if w["empty"]],
    }

    data = {
        "script": str(script_p.resolve()),
        "suite": suite,
        "returncode": proc.returncode,
        "elapsed_sec": round(elapsed, 3),
        "eda_env": env_info,
        "suite_identity": identity,
        "stdout_tail": (proc.stdout or "")[-4000:],
        "stderr_tail": (proc.stderr or "")[-2000:],
        "log": log_info,
        "waveform": waste_evidence,
        "log_files": logs,
    }
    if proc.returncode != 0:
        # cocotb 后端的 `make` 失败时，给可操作的指引而不是裸的 exit code。
        # 缺陷 88 的后半段：Makefile 类型检测能拦住 `bash Makefile`（127），
        # 但 cocotb 装好之后 run_sim 会真的去 `make -C <dir> SIM=verilator`，
        # 一旦 Makefile 本身不可构建（缺 targets / 缺 VERILOG_SOURCES），make 报
        # "No targets. Stop." 这类构建期错误，返回值里只剩
        # "Simulation exited with code 2."—— 用户依然不知道该往哪查。
        # 这里识别 cocotb/make 失败，补上和「工具链缺失」分支同一套 actionable hint。
        err_msg = f"Simulation exited with code {proc.returncode}."
        extra_diag: Optional[str] = None
        if backend == "cocotb":
            _make_fail = ("no targets" in combined.lower()
                          or "*** " in combined
                          or "no rule to make target" in combined.lower())
            if _make_fail:
                err_msg = (
                    f"cocotb Makefile build failed (exit {proc.returncode}). "
                    f"{script_p.name} does not define a buildable target. "
                    "This is a cocotb Makefile - run it with make, e.g. "
                    "`make -C <dir> SIM=verilator`; run_sim does exactly that for you. "
                    "The Makefile must set VERILOG_SOURCES / TOPLEVEL / MODULE (the "
                    "one produced by `emit_testbench --spec-path` does). "
                    "To capture a waveform add VERILATOR_TRACE=1 (the generated "
                    "Makefile already sets COCOTB_PLUSARGS=+WAVE)."
                )
                extra_diag = "cocotb Makefile is not buildable (missing targets/sources)."
        return err_result("run_sim", err_msg, data=data, diagnostics=[{"severity": "ERROR", "code": "E022", "path": suite, "message": extra_diag or (data["stderr_tail"][:300] or "non-zero exit")}])
    if identity and not identity["all_verified"]:
        return err_result(
            "run_sim",
            f"Suite identity check failed (missing={identity['missing']}, failed={identity['failed']}).",
            data=data,
            diagnostics=[{"severity": "ERROR", "code": "E023", "path": suite, "message": "Silent skip or failed suite detected."}],
        )
    # 「声称要核对套件，但日志里一个套件头都没有」= 什么都没核对，不能算通过。
    # 实测：一个只 `echo "some output"; exit 0` 的脚本（没有 `== sim: <name> ==`
    # 头）得到 ok=True、零诊断 —— 调用方看到「仿真成功」，实际没有任何断言
    # 被验证过。这正是本项目要拦的静默通过。
    # 注意仅在 expected_suites **非空**时才判负：用户没指定期望套件时
    # （identity["expected"] == []），"没有任何套件"是合法情形（自审计 A6
    # 依赖这一点，否则会对「无预期且无观察」假报警）。
    if identity and identity.get("expected") and not identity.get("observed_any"):
        return err_result(
            "run_sim",
            f"Expected suite(s) {identity['expected']} were never started: the "
            "simulation log contains no '== sim: <name> ==' header at all, so "
            "nothing was actually verified.",
            data=data,
            diagnostics=[{
                "severity": "ERROR", "code": "E023", "path": suite,
                "message": ("No suite header observed although expected_suites was "
                            "given - the script ran but verified nothing."),
            }],
        )

    # 「脚本跑完了，但日志里一个套件头都没有」= 这次运行没有任何可核对的
    # 断言证据。不能判失败（用户可能只是跑个编译/清屏脚本，且没指定
    # expected_suites 时"零套件"合法），但**必须给出告警** —— 旧实现返回
    # ok=True 且**零诊断**，调用方看到"仿真成功"却完全不知道没有断言被验证。
    # 实测：`#!/bin/bash\necho output\nexit 0` 的脚本得到 ok=True、无任何提示。
    if identity and not identity.get("observed_any"):
        w_unverified = [{
            "severity": "WARNING", "code": "W016", "path": suite,
            "message": ("The simulation log contains no '== sim: <name> ==' suite "
                        "header, so no assertion/suite result was verified. The script "
                        "may have run only setup/compile steps, or it may not be a "
                        "verification script at all."),
        }]
    else:
        w_unverified = []

    # 波形要求下的产物断言：请求了波形就必须真的有非空波形文件。
    # 最典型的成因是 Verilator 缺 --trace —— 它只打一条 -Info 就静默跳过
    # $dumpvars，仿真 PASS、exit 0，而波形不存在。若不在这里拦，调用方会
    # 以为"波形抓到了"，等调试时才发现是空的。
    if require_waveform:
        if not waves:
            hint = (
                " Verilator silently ignores $dumpvars without --trace; "
                "make sure the sim script passes --trace/--trace-fst (run_sim sets WAVE=1)."
                if waveform else ""
            )
            return err_result(
                "run_sim",
                f"waveform required but no waveform file was produced (searched {[str(d) for d in search_dirs]}).{hint}",
                data=data,
                diagnostics=[{
                    "severity": "ERROR", "code": "E024", "path": "waveform",
                    "message": f"No non-empty waveform file found.{hint}",
                }],
            )
        if all(w["empty"] for w in waves):
            return err_result(
                "run_sim",
                "waveform required but every waveform file is empty (0 bytes).",
                data=data,
                diagnostics=[{"severity": "ERROR", "code": "E024", "path": "waveform",
                              "message": "Waveform file(s) exist but are all zero-length."}],
            )
    # waveform=True 但 require_waveform=False 时也要给信号：最常见成因是脚本
    # 不响应 WAVE=1（用户手写的 sim.sh 不知道 WAVE 这个变量）。波形静默没开，
    # 仿真 PASS、files 为空，调用方容易误以为"波形开了只是没人看"。降级为
    # WARNING（W014）不阻塞 ok=True —— 毕竟没要求硬性保证 —— 但必须进
    # diagnostics（调用方读的就是这个字段，埋在 data 里等于没说）。
    w014: List[Dict[str, Any]] = []
    if waveform and not waves:
        w014 = [{"severity": "WARNING", "code": "W014", "path": "waveform",
                 "message": (
                     "waveform=true but no waveform file was produced. The sim script "
                     "may not honour WAVE=1 / --trace (hand-written scripts need to add "
                     "--trace themselves). Use require_waveform=true to make this a hard "
                     "error."
                 )}]
        data["waveform_warnings"] = w014
    return ok_result("run_sim", data, diagnostics=list(w014) + w_unverified)


if __name__ == "__main__":
    import sys

    from ..cli import run_single_tool

    sys.exit(run_single_tool("run_sim"))

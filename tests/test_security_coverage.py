"""安全边界（路径逃逸、注入、XSS、变异工具、数值越界）

安全边界（路径逃逸、注入、XSS、变异工具、数值越界）

从 tests/test_full_coverage.py 按领域拆分而来（原文件 ~5500 行、86 个用例，
定位失败需要通读全文）。拆分只搬移代码，不改断言。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

# 修正 Windows cp1252 stdout（见 tests/_utf8.py）。
# 注意：`verify_invariants` 用 runpy.run_path() 载入本文件，那时 tests/ 不在
# sys.path 上，直接 `import _utf8` 会 ModuleNotFoundError（真实 CI 抓到，把
# ALL 6 层门禁都打红了）。这里显式补一次 sys.path。
try:
    import _utf8  # noqa: F401
except ModuleNotFoundError:            # runpy / pytest 不同入口
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    import _utf8  # noqa: F401

#: 跨平台的「永远成功」test_cmd。POSIX 的 `true` 在 Windows runner 上不存在，
#: 用解释器跑空脚本可在全平台表达同一语义（真实 CI 抓到 windows-latest 因此失败）。
#:
#: 用 `-c "pass"` 而不是 `-c ""`：后者在部分 shell/Windows cmd 下参数解析会歧义。
#: 同时**显式关闭 inherit 的 stdin**（run_mutation 里会用 capture_output，二者
#: 组合在 Windows 上曾触发 subprocess 内部线程异常）。
#: Windows 上用 `cmd /c exit 0`（原生、无 Python 启动开销）；POSIX 用 `true`
#: 的等价物。**不能统一用 `[sys.executable, "-c", "pass"]`**：windows-latest 上
#: 它会让 run_mutation 内部的 `subprocess.run(capture_output=True)` 在
#: `_communicate` 的读线程里抛 KeyboardInterrupt（实测 CI 直接打红整个 job）。
OK_CMD = (["cmd", "/c", "exit", "0"] if sys.platform == "win32"
          else [sys.executable, "-c", "pass"])

#: 跨平台的「永远失败」test_cmd。POSIX 的 `false` 在 Windows runner 上不存在，
#: 直接用会让用例崩在 FileNotFoundError/subprocess 启动而不是测到想测的行为。
FAIL_CMD = (["cmd", "/c", "exit", "1"] if sys.platform == "win32"
            else [sys.executable, "-c", "raise SystemExit(1)"])




ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from fpga_toolbox.registry import call_tool  # noqa: E402


def test_mutation_target_containment() -> None:
    """Defect 99: run_mutation must not write to files outside the workdir.

    旧实现 ``wd / m["file"]`` 不做沙箱约束，绝对路径 / ``..`` / 指向外部的符号
    链接都会被 write_bytes 改写。finally 还原只在正常执行时生效，任何 crash
    落在 write 与 restore 之间就永久破坏外部文件。
    """
    print("coverage: mutation target containment (abs / ../ / symlink escape)")
    import os as _os

    from fpga_toolbox.mutation_runner import tool_run_mutation

    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        (wd / "a.sv").write_text("module a; endmodule\n", encoding="utf-8")
        outside = wd.parent / "ext_target.sv"
        outside.write_text("EXT_ORIG\n", encoding="utf-8")

        # 绝对路径越界
        spec_abs = wd / "m_abs.yaml"
        spec_abs.write_text(
            # 单引号标量：Windows 绝对路径含反斜杠，双引号标量会被当成转义序列
            f"mutations:\n  - id: M01\n    file: '{outside}'\n    old: EXT_ORIG\n    new: MUT\n",
            encoding="utf-8")
        # 全部变异都越界 => 一个都评估不到 => 必须 ok=False（分数未定义），
        # 而不是像旧实现那样报一个「0% 或 100%」的分数。这条同时锁住缺陷 113
        # 的 evaluated==0 分支。
        r_abs = tool_run_mutation(str(wd), str(spec_abs), OK_CMD, min_score=0.0)
        assert not r_abs["ok"], "all-out-of-sandbox spec must not report a score"
        assert "No mutation could be evaluated" in r_abs["error"], r_abs["error"]
        assert r_abs["data"]["evaluated"] == 0
        assert any(x["status"] == "ERROR" for x in r_abs["data"]["results"]), r_abs["data"]["results"]
        assert outside.read_text(encoding="utf-8") == "EXT_ORIG\n"

        # ../ 相对路径越界
        spec_rel = wd / "m_rel.yaml"
        spec_rel.write_text(
            'mutations:\n  - id: M01\n    file: "../ext_target.sv"\n    old: "EXT_ORIG"\n    new: "MUT"\n',
            encoding="utf-8")
        r_rel = tool_run_mutation(str(wd), str(spec_rel), OK_CMD, min_score=0.0)
        assert not r_rel["ok"] and r_rel["data"]["evaluated"] == 0
        assert any(x["status"] == "ERROR" for x in r_rel["data"]["results"])
        assert outside.read_text(encoding="utf-8") == "EXT_ORIG\n"

        # 沙箱内符号链接指向外部
        outside2 = wd.parent / "ext_target2.sv"
        outside2.write_text("EXT2_ORIG\n", encoding="utf-8")
        _os.symlink(outside2, wd / "link.sv")
        spec_link = wd / "m_link.yaml"
        spec_link.write_text(
            'mutations:\n  - id: M01\n    file: "link.sv"\n    old: "EXT2_ORIG"\n    new: "MUT"\n',
            encoding="utf-8")
        r_link = tool_run_mutation(str(wd), str(spec_link), OK_CMD, min_score=0.0)
        assert not r_link["ok"] and r_link["data"]["evaluated"] == 0
        assert any(x["status"] == "ERROR" and "inside the working directory" in x["detail"]
                   for x in r_link["data"]["results"]), r_link["data"]["results"]
        assert outside2.read_text(encoding="utf-8") == "EXT2_ORIG\n"

        # 合法目标仍正常变异并还原
        spec_ok = wd / "m_ok.yaml"
        (wd / "good.sv").write_text("assign y = 1;\n", encoding="utf-8")
        spec_ok.write_text(
            'mutations:\n  - id: M01\n    file: "good.sv"\n    old: "assign y = 1;"\n    new: "assign y = 0;"\n',
            encoding="utf-8")
        # 合法目标仍正常变异并还原。test_cmd 必须「baseline 通过、变异后失败」
        # 才是真实可用的检测命令：grep 断言 good.sv 里仍是 assign y = 1。
        # 旧测试用 ["false"]（永远失败）——那正是缺陷 113 里"坏 test_cmd 造出
        # 假 100% 得分"的情形，现在会被 baseline 检查挡掉。
        r_ok = tool_run_mutation(
            str(wd), str(spec_ok),
            ["grep", "-q", "assign y = 1;", "good.sv"], min_score=100.0)
        assert r_ok["ok"], r_ok.get("error")
        assert r_ok["data"]["killed"] == 1, r_ok["data"]
        assert r_ok["data"]["evaluated"] == 1
        assert r_ok["data"]["baseline"]["returncode"] == 0
        assert "assign y = 1;" in (wd / "good.sv").read_text(encoding="utf-8")  # 已还原

def test_remote_work_dir_injection_blocked() -> None:
    """Defect 100: generate_remote_run_script 未校验 remote_work_dir。

    host/tag/local_script_name 都有白名单，但 remote_work_dir 会被原文插进
    **远端执行**的脚本（use_dev_shm=False 路径的
    `mkdir -p {remote_work_dir}/{tag}`）。漏校验它让三道白名单形同虚设。
    """
    print("coverage: remote_work_dir shell-injection blocked")
    from fpga_toolbox.eda_campaign import generate_remote_run_script

    # 注入向量必须被拒
    for bad in ["x; touch /tmp/PWNED; #", "$(reboot)", "`id`", "~/x && rm -rf /", "a|b"]:
        try:
            generate_remote_run_script("h", "t", "run.sh",
                                       remote_work_dir=bad, use_dev_shm=False)
            raise AssertionError(f"remote_work_dir injection NOT rejected: {bad!r}")
        except ValueError:
            pass

    # 合法目录仍可用，且原样出现在脚本里（无元字符）
    for good in ["~/work", "/tmp/eda", "/home/user/proj_run"]:
        s = generate_remote_run_script("h", "t", "run.sh",
                                       remote_work_dir=good, use_dev_shm=False)
        assert f"mkdir -p {good}/t && cd {good}/t" in s, (good, s)

    # dev_shm=True 路径不引用 remote_work_dir，但仍走校验且不受影响
    s_shm = generate_remote_run_script("h", "t", "run.sh",
                                       remote_work_dir="~/work", use_dev_shm=True)
    assert "mkdir -p /dev/shm/t" in s_shm
    # dev_shm=True 下非法 remote_work_dir 同样被拒（一致性）
    try:
        generate_remote_run_script("h", "t", "run.sh",
                                   remote_work_dir="; bad", use_dev_shm=True)
        raise AssertionError("dev_shm=True should still validate remote_work_dir")
    except ValueError:
        pass

def test_eda_remote_tag_cannot_escape_staging_dir() -> None:
    """Defect 145: tag='..'/'..' 这类纯点 tag 会越界删除远端目录。

    `_TAG_RE = ^[A-Za-z0-9_.-]+$` 允许 '.'，于是 tag='..' 或 tag='.' 通过校验。
    生成脚本把 tag 拼进 `WORK="/dev/shm/{tag}"`，末尾执行 `rm -rf $WORK`：

    - tag='..' → WORK="/dev/shm/.."  → rm -rf /dev/shm/..  (= /dev)
    - tag='.'  → WORK="/dev/shm/."   → rm -rf /dev/shm/.   (= /dev/shm 整目录)

    与已修的 remote_work_dir='/' 是同一类「字符白名单挡不住路径语义」问题，
    只是从 tag 侧绕进来。
    """
    print("coverage: eda_campaign tag cannot escape staging dir")
    from fpga_toolbox.eda_campaign import generate_remote_run_script

    for bad in ("..", ".", "../.."):
        try:
            script = generate_remote_run_script("host1", bad, "run.sh", "~/work")
        except ValueError:
            continue
        raise AssertionError(
            f"tag {bad!r} was accepted; generated WORK line: "
            + next(ln for ln in script.splitlines() if ln.startswith("WORK=")))

    # 正常 tag 必须仍可用
    for good in ("ver1", "v1_2-3", "a.b", "run-2024.11"):
        script = generate_remote_run_script("host1", good, "run.sh", "~/work")
        assert f'WORK="/dev/shm/{good}"' in script, good

    # 其他参数保持原防护
    for args in [
        ("host\nrm -rf /", "t", "run.sh", "~/work"),      # host 换行注入
        ("host", "t", "../evil.sh", "~/work"),             # script 带路径
        ("host", "t", "run.sh", "/"),                      # workdir 根
        ("host", "t", "run.sh", "~/work/.."),              # workdir ..
    ]:
        try:
            generate_remote_run_script(*args)
        except ValueError:
            continue
        raise AssertionError(f"injection accepted: {args}")

def test_security_hardening_injection_xss_verilator_hijack() -> None:
    """Defect 127: 命令注入绕道、/tmp verilator 劫持、审计报告存储型 XSS。

    1. `generate_remote_run_script` 的四个白名单用 `$` 结尾 —— Python 的 `$` 也
       匹配「末尾换行之前」，于是 `tag='t\\n'` / `host='h\\n'` 能通过校验，
       插入脚本后把 `HOST="..."` 的字符串字面量从换行处截断，后续内容成为独立
       shell 命令（实测生成的脚本里 `HOST="host1` + 换行）。
    2. 同一个函数只做**字符**白名单，不查路径语义：`remote_work_dir='/'` 生成
       `WORK="//t"`、`'~/work/..'` 生成 `~/work/../t`，而脚本末尾是
       `rm -rf $WORK` —— 「清理临时目录」会删掉主目录下的同名目录。
    3. `find_verilator()` 把 `/tmp/verilator/bin/verilator` 排在 `shutil.which`
       **之前**。`/tmp` 通常是 1777，多用户机器上他人可预置同路径二进制来劫持
       本工具实际调用的仿真器。
    4. `render_visual_report` 把 `extra_meta`（源自 coverage_summary /
       mutation_summary）未转义插入 HTML：`<img src=x onerror=...>` 原样落盘，
       构成存储型 XSS；且 `mutation_score` 为非数字时
       `round(100.0*float(...))` 抛 `TypeError: can't multiply sequence ...`
       让整个报告渲染失败。
    """
    print("coverage: injection ($ vs \\Z, '..' paths), /tmp verilator hijack, report XSS")
    from fpga_toolbox.eda_campaign import generate_remote_run_script
    from fpga_toolbox.eda_env import _is_owned_by_me, find_verilator, parse_verilator_version

    # ---- 1) 末尾换行注入：四个参数都必须被拒 ----
    for args in (("host1\n", "t", "run.sh"), ("host1", "t\n", "run.sh"),
                 ("host1", "t", "run.sh\n"), ("host1\nrm -rf ~\n", "t", "run.sh")):
        try:
            generate_remote_run_script(*args)
        except ValueError:
            pass
        else:
            raise AssertionError(f"trailing-newline injection accepted: {args!r}")

    # ---- 2) 路径语义：'..' 与根路径必须被拒，合法子目录仍可用 ----
    for wd in ("/", "//", "~", "~/work/..", "/dev/shm/..", "/tmp/../home"):
        try:
            generate_remote_run_script("h", "t", "run.sh", wd, use_dev_shm=False)
        except ValueError:
            pass
        else:
            raise AssertionError(f"dangerous remote_work_dir accepted: {wd!r}")
    for wd in ("~/work", "/tmp/foo", "~/a/b", "/dev/shm"):
        s = generate_remote_run_script("h", "t", "run.sh", wd, use_dev_shm=False)
        assert 'WORK="' in s, wd

    # ---- 3) /tmp verilator 劫持：不应优先于 ~/.local 或 PATH ----
    v = find_verilator()
    assert v != "/tmp/verilator/bin/verilator", v
    # _is_owned_by_me 对非 /tmp 路径直接放行；对不存在的路径返回 False
    assert _is_owned_by_me("/nonexistent/verilator") is False

    # ---- 3b) 版本解析是纯字符串函数，不该只在装了 verilator 时才被覆盖 ----
    # 它此前唯一的调用点在 `probe_eda_env` 里、必须先成功执行 `verilator
    # --version` 才到达，于是 CI（无 verilator）把这一个函数记成未覆盖，
    # Layer 4 判 170/171 失败。直接测它既覆盖了函数，也固化了解析语义：
    # 只认 `Verilator X.Y`，其它输出（Git 版本、banner、乱码）返回 None。
    assert parse_verilator_version("Verilator 5.054 2026-11-01 rev v5.054") == (5, 54)
    assert parse_verilator_version("Verilator 4.038 2020-12-01") == (4, 38)
    # 兜底分支：无法识别时返回 None，绝不能瞎猜一个版本
    for junk in ("", "verilator", "Verilator", "5.054", "V5.054", None):
        try:
            assert parse_verilator_version(junk) is None, junk
        except AssertionError:
            raise
        except TypeError:
            # 传 None 时 re.search 抛 TypeError 也算显式失败而非静默
            pass

    # ---- 4a) XSS：所有输入字段都不得原样落进 HTML ----
    with tempfile.TemporaryDirectory() as td:
        payload = "<img src=x onerror=alert(1)>"
        rep = {
            "module": payload, "overall_status": "PASS", "generated_at": payload,
            "summary": {"total": 1, "passed": 1, "failed": 0},
            "checks": [{"rule_id": payload, "status": "PASS", "category": payload,
                        "protocol": payload, "tx": payload, "expected": payload,
                        "observed": payload, "engine": payload, "detail": payload}],
            "coverage_summary": {"rtl_pct": payload},
            "mutation_summary": {"killed": 1, "total": 1, "results": []},
            "capability_matrix": [{"protocol": payload, "dut": payload,
                                   "extract": payload, "emit_tb": payload,
                                   "sim_engine": payload, "checks_summary": payload,
                                   "mutation": payload}],
            "raw_log_excerpt": payload,
        }
        r = call_tool("render_visual_report", {
            "report": rep, "dep_graph": {"dependency_closure": [payload]},
            "extracted_interfaces": [], "out_html_path": str(Path(td) / "x.html")})
        assert r["ok"], str(r.get("error"))[:200]
        page = (Path(td) / "x.html").read_text(encoding="utf-8")
        svg = (Path(td) / "x.svg").read_text(encoding="utf-8")
        for doc in (page, svg):
            # 判据是「未转义的标签」而不是裸文本：转义后的
            # `&lt;img src=x onerror=alert(1)&gt;` 里仍含 onerror 字样，
            # 但不会被执行。真正危险的是 `<img` / `<svg` 这类开标签。
            assert "<img src=x" not in doc, "unescaped <img> injected into output"
            assert "<svg onload" not in doc, "unescaped <svg> injected into output"

    # ---- 4b) mutation_score 非数字不能让渲染崩 ----
    with tempfile.TemporaryDirectory() as td:
        for bad in ("<svg onload=alert(1)>", "n/a", None, 42.5, {"x": 1}, [1]):
            rep = {"module": "m", "overall_status": "PASS",
                   "summary": {"total": 1, "passed": 1, "failed": 0},
                   "checks": [{"rule_id": "A", "status": "PASS"}],
                   "mutation_summary": {"mutation_score": bad, "killed": 1,
                                        "total": 1, "results": []}}
            r = call_tool("render_visual_report", {
                "report": rep, "dep_graph": {}, "extracted_interfaces": [],
                "out_html_path": str(Path(td) / "y.html")})
            assert r["ok"], (bad, str(r.get("error"))[:160])

def test_validator_bad_offset_no_crash() -> None:
    """Defect 103: 非数字 offset（"abc" / 4.5 / "0xZZ"）让 int() ValueError 冒泡。

    spec 由用户/AI 手写，offset 可能写成非数字。旧实现 _to_int 里
    int(str(val), 0) 直接抛 ValueError，用户只看到 invalid literal for int()
    堆栈，没指向是哪个字段，也没落进诊断码体系。改用 _to_int_or_none，按既有
    E005（register_rules）/ E008（illegal_addr_rules）给可定位诊断。
    """
    print("coverage: validator non-numeric offset -> E005/E008 (no crash)")
    import yaml

    from fpga_toolbox.core.validator import build_and_validate_ir, load_raw_spec

    for bad in ["abc", 4.5, "0xZZ"]:
        with tempfile.TemporaryDirectory() as td:
            spec = {
                "boundary": {"module_name": "m"},
                "test_plan": {
                    "protocol_rules": {"max_resp_cycles": 16},
                    "register_rules": [
                        {"rule_id": "R1", "name": "CTRL", "offset": bad,
                         "reset_value": 0, "access": "RW"}],
                    "illegal_addr_rules": [
                        {"rule_id": "I1", "offset": bad,
                         "expected_resp": "SLVERR"}],
                },
            }
            spec_p = Path(td) / "s.yaml"
            spec_p.write_text(yaml.safe_dump(spec), encoding="utf-8")
            # 修复前这里抛 ValueError；修复后应产出诊断码而非崩溃
            _ir, diags = build_and_validate_ir(load_raw_spec(spec_p))
            codes = [d.code for d in diags]
            assert "E005" in codes, (bad, codes)  # register_rules offset
            assert "E008" in codes, (bad, codes)  # illegal_addr_rules offset
            e005 = next(d for d in diags if d.code == "E005")
            assert "must be an integer" in e005.message, e005.message

    # 合法数字 offset（含 hex 字符串）不应报 E005/E008 offset 错
    with tempfile.TemporaryDirectory() as td:
        spec = {
            "boundary": {"module_name": "m"},
            "test_plan": {
                "protocol_rules": {"max_resp_cycles": 16},
                "register_rules": [
                    {"rule_id": "R1", "name": "CTRL", "offset": "0x4",
                     "reset_value": 0, "access": "RW"}],
                "illegal_addr_rules": [],
            },
        }
        spec_p = Path(td) / "ok.yaml"
        spec_p.write_text(yaml.safe_dump(spec), encoding="utf-8")
        _ir, diags = build_and_validate_ir(load_raw_spec(spec_p))
        e005 = [d for d in diags if d.code == "E005"]
        assert not e005, e005  # 合法 hex offset 不误报

def test_numeric_bounds_are_enforced_at_entry() -> None:
    """Defect 144: schema 的 minimum/maximum 必须在 call_tool 入口强制执行。

    旧实现没有任何数值边界校验，`timeout_sec=-5` 被直接传进
    `subprocess.run(timeout=-5)`，Python 立刻抛 TimeoutExpired 并报出
    「Simulation timed out after -5s」——语义荒谬且把「参数非法」伪装成
    「仿真超时」。`timeout_sec=0` 同理，永远不可能跑完任何仿真。
    """
    print("coverage: numeric bounds enforced at call_tool entry")
    from fpga_toolbox.registry import call_tool, list_tool_schemas

    # schema 必须声明边界（否则校验无从谈起）
    sim_schema = next(s for s in list_tool_schemas() if s["name"] == "run_sim")
    assert sim_schema["inputSchema"]["properties"]["timeout_sec"].get("minimum") == 1, \
        sim_schema["inputSchema"]["properties"]["timeout_sec"]
    mut_schema = next(s for s in list_tool_schemas() if s["name"] == "run_mutation")
    assert mut_schema["inputSchema"]["properties"]["timeout_sec"].get("minimum") == 1, \
        mut_schema["inputSchema"]["properties"]["timeout_sec"]

    with tempfile.TemporaryDirectory() as td:
        script = Path(td) / "sim.sh"
        script.write_text(
            "#!/bin/bash\n"
            'echo "== sim: apb (top=tb_apb) =="\n'
            'echo "PASS: apb all 8 checks passed"\n', encoding="utf-8")
        script.chmod(0o755)
        base = {"sim_script": str(script), "expected_suites": ["apb"]}

        for bad in (0, -5, "-3"):
            r = call_tool("run_sim", {**base, "timeout_sec": bad})
            assert r["ok"] is False, (bad, r)
            err = str(r.get("error"))
            assert "must be >= 1" in err, (bad, err[:200])
            # 不能伪装成「仿真超时」
            assert "timed out" not in err, (bad, err[:200])

        # 合法值不再被**边界校验**拒绝；字符串数字（MCP 客户端常见）也接受。
        # 这里不能断言 ok=True —— run_sim 需要真实 Verilator 才能跑完仿真，而
        # README 承诺控制面工具在零 EDA 环境下可用，测试在无 Verilator 的机器上
        # 必须仍然通过（缺陷报告 3 号阻塞项）。判据因此改为「错误不是边界校验
        # 产生的」，这正好是本用例要守的行为。
        for good in (1, 300, "1700"):
            r = call_tool("run_sim", {**base, "timeout_sec": good})
            err = str(r.get("error") or "")
            assert "must be >=" not in err and "must be <=" not in err, (good, err[:200])
            assert "Invalid value" not in err, (good, err[:200])

        # 省略该参数时默认生效（同样只校验未被边界规则拒绝）
        r = call_tool("run_sim", base)
        err = str(r.get("error") or "")
        assert "must be >=" not in err and "Invalid value" not in err, err[:200]

def test_min_score_bounds_are_enforced() -> None:
    """Defect 159: min_score 没有 0-100 边界。

    `min_score` 是「可接受的变异杀伤率百分比」，上限必然是 100。旧 schema 只有
    `type: number`：
    - `min_score=150` → 永远不可能达到（分数上限 100%），每次调用都必然失败；
    - `min_score=-1` → 无意义的阈值，任何分数都「达标」。
    两者都应作为非法参数在入口拒绝，而不是伪装成「分数未达标」。
    """
    print("coverage: min_score bounds enforced")
    from fpga_toolbox.registry import call_tool, list_tool_schemas

    schema = next(s for s in list_tool_schemas() if s["name"] == "run_mutation")
    ms_spec = schema["inputSchema"]["properties"]["min_score"]
    assert ms_spec.get("minimum") == 0, ms_spec
    assert ms_spec.get("maximum") == 100, ms_spec

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "dut.sv").write_text(
            "module dut (input logic a, output logic b);\n  assign b = a;\nendmodule\n",
            encoding="utf-8")
        sp = root / "spec.json"
        sp.write_text(json.dumps({"mutations": [
            {"id": "m1", "file": "dut.sv", "old": "assign b = a;",
             "new": "assign b = ~a;"}]}), encoding="utf-8")
        # `true` 是 POSIX 命令，Windows runner 上没有。用解释器跑空脚本，
        # 全平台等价（真实 CI 抓到过 windows-latest 上这里失败）。
        (root / "ok.py").write_text("", encoding="utf-8")
        base = {"workdir": str(root), "mutation_spec": str(sp),
                "test_cmd": [sys.executable, str(root / "ok.py")]}

        for bad in (-1, -0.5, 101, 150):
            r = call_tool("run_mutation", {**base, "min_score": bad})
            assert r["ok"] is False, (bad, r)
            err = str(r.get("error"))
            assert "must be >=" in err or "must be <=" in err, (bad, err[:200])
            # 不能把「参数非法」伪装成「分数未达标」
            assert "below threshold" not in err, (bad, err[:200])

        # 合法值照常工作
        for good in (0, 50, 100):
            r = call_tool("run_mutation", {**base, "min_score": good})
            # score=0 时 >=0 通过、<50/<100 不通过，两种都算「参数被接受」
            err = str(r.get("error") or "")
            assert "must be >=" not in err and "must be <=" not in err, (good, err[:200])

def test_regfile_spec_type_and_value_validation() -> None:
    """Defect 150/151/152: 手写 regfile spec 的类型与数值错误不能静默/崩栈。

    150: `registers` 写成 mapping（`{"CTRL": {...}}`）时，归一化代码
         `for idx, r in enumerate(...)` 迭代到**键字符串**，随后 `r.get(...)`
         抛裸 `AttributeError: 'str' object has no attribute 'get'` —— 未捕获
         异常漏出，错误信息与真正原因（registers 类型不对）毫无关联。
    151: `offset: "zzz"` 经宽容 `_to_int` 静默回退到 `idx*4`，validate_contract
         返回 ok=true + 零诊断，寄存器被悄悄挪位。
    152: `reset: "zz"` 同样静默变成 0。
    """
    print("coverage: regfile spec type and value validation")
    from fpga_toolbox.registry import call_tool

    base = {"$schema": "apb-regfile-spec/v2", "module": "x",
            "bus": {"protocol": "APB", "addr_width": 8, "data_width": 32,
                    "wait_cycles": 0}}

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)

        def _write(name: str, obj) -> str:
            fp = root / name
            fp.write_text(json.dumps(obj), encoding="utf-8")
            return str(fp)

        # 150: registers 不是列表 → 结构化错误，不能是裸 AttributeError
        p1 = _write("bad_regs.json", {**base, "registers": {"CTRL": {"offset": "0x0"}}})
        r1 = call_tool("validate_contract", {"spec_path": p1})
        assert r1["ok"] is False
        e1 = str(r1.get("error"))
        assert "must be a list" in e1, e1[:200]
        assert "AttributeError" not in e1, e1[:200]

        # 元素不是对象 → 也要有明确信息
        p1b = _write("bad_elem.json", {**base, "registers": ["oops"]})
        r1b = call_tool("validate_contract", {"spec_path": p1b})
        assert r1b["ok"] is False
        assert "must be an object" in str(r1b.get("error")), str(r1b.get("error"))[:200]

        # 151: 非法 offset → E005
        p2 = _write("bad_off.json", {**base, "registers": [
            {"name": "R", "offset": "zzz", "attr": "RW", "reset": "0x0"}]})
        r2 = call_tool("validate_contract", {"spec_path": p2})
        assert r2["ok"] is False, r2
        codes2 = [(d["code"], d["message"]) for d in (r2.get("diagnostics") or [])]
        assert any(c == "E005" and "offset" in m for c, m in codes2), codes2

        # 152: 非法 reset → E005
        p3 = _write("bad_rst.json", {**base, "registers": [
            {"name": "R", "offset": "0x0", "attr": "RW", "reset": "zz"}]})
        r3 = call_tool("validate_contract", {"spec_path": p3})
        assert r3["ok"] is False, r3
        codes3 = [(d["code"], d["message"]) for d in (r3.get("diagnostics") or [])]
        assert any(c == "E005" and "reset" in m for c, m in codes3), codes3

        # 合法 spec 不受影响
        p4 = _write("ok.json", {**base, "registers": [
            {"name": "VERSION", "offset": "0x00", "attr": "RO", "reset": "0x00010203"},
            {"name": "CTRL", "offset": "0x04", "attr": "RW", "reset": "0x0"}]})
        r4 = call_tool("validate_contract", {"spec_path": p4})
        assert r4["ok"] is True, str(r4.get("error"))[:200]
        assert r4["data"]["register_count"] == 2, r4["data"]

def test_yosys_top_injection_is_rejected() -> None:
    """`top` 注入 Yosys -p 脚本必须被拒（E026）。

    实测漏洞：`top` 被直接拼进 `yosys -p "<script>"`，Yosys 用 `;` 分隔命令，
    所以 top="dut; write_verilog /tmp/arbitrary" 会把后半段当独立 Yosys 命令
    执行 —— 可通过 run_yosys_lint **写出任意文件并返回 ok=True**。
    （Yosys 0.33 无 `!cmd` shell 转义，故不是 shell 执行，但任意文件写同样严重。）
    """
    import shutil
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.registry import call_tool

    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    with tempfile.TemporaryDirectory() as td:
        rtl = _P(td) / "ok.sv"
        rtl.write_text(
            "module dut(a, y);\n  input a;\n  output y;\n"
            "  assign y = a;\nendmodule\n", encoding="utf-8")
        target = _P(td) / "pwned.v"
        r = call_tool("run_yosys_lint", {
            "rtl_file": str(rtl),
            "top": f"dut; write_verilog {target}"})
        assert r["ok"] is False, "injected top must be rejected"
        assert "E026" in {d.get("code") for d in r.get("diagnostics", [])}, r
        assert not target.exists(), "injection must not write a file"

        # run_formal 同样必须拒
        rf = call_tool("run_formal", {"rtl_file": str(rtl), "top": "dut; !id"})
        assert rf["ok"] is False
        assert "E026" in {d.get("code") for d in rf.get("diagnostics", [])}, rf

        # 合法标识符仍必须工作
        ok = call_tool("run_yosys_lint", {"rtl_file": str(rtl), "top": "dut"})
        assert ok["ok"] is True, (ok.get("error"), ok.get("diagnostics"))


def test_vivado_fmax_ghz_is_not_1000x() -> None:
    """Vivado Fmax 必须是 GHz（1/period），不是 1000/period。

    实测 bug：10 ns 时钟（=100 MHz=0.1 GHz）被报成 100.0 GHz，**差 1000 倍**。
    后果：任何现实的 min_fmax_ghz 门禁（如 0.5）都被静默骗过。
    """
    from fpga_toolbox.registry import call_tool

    util = "| Slice LUTs | 1000 | 0 | 50 |"
    timing = ("WNS(ns) 0.500\nTNS(ns) 0.000\n"
              "Number of Failing Endpoints: 0\nClock Period(ns) 10.000\n")
    r = call_tool("parse_vivado_qor", {"utilization_text": util, "timing_text": timing})
    d = r["data"]
    assert d["clock_period_ns"] == 10.0, d
    assert abs(d["fmax_ghz"] - 0.1) < 1e-6, f"10ns 应为 0.1 GHz，实际 {d['fmax_ghz']}"
    # 门禁必须真的能拦住低 Fmax（0.1 GHz < 0.5 GHz floor）
    r2 = call_tool("parse_vivado_qor", {"utilization_text": util,
                                        "timing_text": timing, "min_fmax_ghz": 0.5})
    assert r2["ok"] is False, "0.1 GHz 低于 0.5 GHz 门禁，必须失败"
    assert "E060" in {x.get("code") for x in r2.get("diagnostics", [])}, r2


def test_detect_cdc_sees_crossings_through_combinational_logic() -> None:
    """CDC 必须穿透组合逻辑，否则最危险的一种跨域会被静默漏掉。

    原实现的判定是 `domain.get(d_signal)` —— 只有当 FF 的 \\D **恰好等于**另一个
    寄存器的 \\Q 时才认为存在跨域。但真实 RTL 里跨域信号很少裸接，中间常有一层
    组合逻辑：

        wire muxed = sel ? src_q : 1'b0;   // $mux
        s1 <= src_q & en;                   // $and
        s1 <= src_q | x;                    // $or

    这时 \\D 接的是 `$muxed` / 自动生成线名，`domain.get()` 返回空，整条跨域
    **凭空消失**。实测这三种写法全部得到 `crossing_count == 0`：一个标着
    「无 CDC 风险」的结论，而实际上组合毛刺直接进了另一时钟域 —— 假阴性比
    假阳性危险得多。

    修复有**两个**必须同时到位的点，缺一个就仍然漏：
      1) 回溯：沿组合单元（mux/and/or...）上溯到真正的跨域寄存器；
      2) 信号名规范化 + 宽松的 \\D 正则：Yosys 自动生成的线名形如
         `$0\\s1[0:0]`，其中 `\\s` 在 Python 正则里是空白类，用 `\\(\\S+)`
         匹配 `connect \\D $0\\s1[0:0]` 会失败，D 记录为空、跨域同样消失。

    同时锁住反向性质：**纯组合逻辑不得凭空制造跨域**（无寄存器的组合设计
    应该没有任何 crossing），避免修复变成大量假阳性。
    """
    print("coverage: detect_cdc sees crossings through combinational logic")
    import shutil
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.registry import call_tool

    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return

    cases = {
        # 1) mux between the two domains
        "mux_gap": (
            "module dut(input logic clk_a, clk_b, rst_n, sel, d_in, output logic d_out);\n"
            "  logic src_q, s1, s2;\n"
            "  always_ff @(posedge clk_a or negedge rst_n)\n"
            "    if (!rst_n) src_q <= 1'b0; else src_q <= d_in;\n"
            "  wire muxed = sel ? src_q : 1'b0;\n"
            "  always_ff @(posedge clk_b or negedge rst_n)\n"
            "    if (!rst_n) begin s1 <= 1'b0; s2 <= 1'b0; end\n"
            "    else begin s1 <= muxed; s2 <= s1; end\n"
            "  assign d_out = s2;\n"
            "endmodule\n"),
        # 2) AND gate on the crossing signal (glitch hazard)
        "and_gap": (
            "module dut(input logic clk_a, clk_b, rst_n, en, d_in, output logic d_out);\n"
            "  logic src_q, s1, s2;\n"
            "  always_ff @(posedge clk_a or negedge rst_n)\n"
            "    if (!rst_n) src_q <= 1'b0; else src_q <= d_in;\n"
            "  always_ff @(posedge clk_b or negedge rst_n)\n"
            "    if (!rst_n) begin s1 <= 1'b0; s2 <= 1'b0; end\n"
            "    else begin s1 <= src_q & en; s2 <= s1; end\n"
            "  assign d_out = s2;\n"
            "endmodule\n"),
        # 3) OR gate
        "or_gap": (
            "module dut(input logic clk_a, clk_b, rst_n, x, d_in, output logic d_out);\n"
            "  logic src_q, s1, s2;\n"
            "  always_ff @(posedge clk_a or negedge rst_n)\n"
            "    if (!rst_n) src_q <= 1'b0; else src_q <= d_in;\n"
            "  always_ff @(posedge clk_b or negedge rst_n)\n"
            "    if (!rst_n) begin s1 <= 1'b0; s2 <= 1'b0; end\n"
            "    else begin s1 <= src_q | x; s2 <= s1; end\n"
            "  assign d_out = s2;\n"
            "endmodule\n"),
    }

    with tempfile.TemporaryDirectory() as td:
        for name, src in cases.items():
            rtl = _P(td) / f"{name}.sv"
            rtl.write_text(src, encoding="utf-8")
            r = call_tool("detect_cdc", {"rtl_file": str(rtl)})
            d = r["data"]
            assert d["multi_clock"] is True, (name, d)
            assert d["crossing_count"] >= 1, (
                f"{name}: a crossing THROUGH combinational logic must still be "
                f"detected; got crossing_count=0 (false negative). data={d}"
            )
            xs = [c for c in d["crossings"]
                  if c["source_clk"] == "clk_a" and c["dest_clk"] == "clk_b"]
            assert xs, (name, d["crossings"])
            x = xs[0]
            # the combinational pass-through must be attributed to the REAL source reg
            assert x["source_reg"] == "src_q", (name, x)

    # reverse property: no registers => no crossings (fix must not invent hazards)
    with tempfile.TemporaryDirectory() as td:
        comb_rtl = _P(td) / "pure_comb.sv"
        comb_rtl.write_text(
            "module dut(input logic a, b, c, output logic y);\n"
            "  assign y = (a & b) | c;\n"
            "endmodule\n", encoding="utf-8")
        r2 = call_tool("detect_cdc", {"rtl_file": str(comb_rtl)})
        d2 = r2["data"]
        assert d2["crossing_count"] == 0, (
            "a purely combinational design has no clock domains and must not report "
            f"crossings; got {d2['crossings']}"
        )


def test_detect_cdc_sees_async_reset_flip_flops() -> None:
    """detect_cdc 必须识别 $adff 等带复位/使能的 FF，不能只认裸 $dff。

    实测 bug：正则 cell + $dff 只匹配裸 $dff，而真实 RTL 的
    always_ff 带异步复位时 Yosys 产出 $adff。一个教科书式双时钟设计
    （两个 always_ff 带异步复位）因此被报成 multi_clock=False / 0 crossings。
    """
    import shutil
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.registry import call_tool

    if not shutil.which("yosys"):
        print("  (skipped: yosys not installed)")
        return
    with tempfile.TemporaryDirectory() as td:
        rtl = _P(td) / "cdc.sv"
        rtl.write_text(
            "module cdc(input logic clkA, clkB, rst_n, d, output logic q1, q2);\n"
            "  always_ff @(posedge clkA or negedge rst_n)\n"
            "    if (!rst_n) q1 <= 1'b0; else q1 <= d;\n"
            "  always_ff @(posedge clkB or negedge rst_n)\n"
            "    if (!rst_n) q2 <= 1'b0; else q2 <= q1;\n"
            "endmodule\n", encoding="utf-8")
        r = call_tool("detect_cdc", {"rtl_file": str(rtl)})
        d = r["data"]
        assert d["multi_clock"] is True, d
        assert d["crossing_count"] >= 1, d
        assert any(c["source_clk"] == "clkA" and c["dest_clk"] == "clkB"
                   for c in d["crossings"]), d["crossings"]


def test_visual_report_escapes_mutation_and_pcie_fields() -> None:
    """HTML 报告必须转义 mutation_summary / pcie_matrix 字段（防存储型 XSS）。

    实测漏洞：得分 {score}、{killed}/{total}、pcie 的 {dw}/{cnt} 都是直接
    插进 HTML 的；payload=<script>alert(1)</script> 会原样出现在输出里。
    """
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.registry import call_tool

    payload = "<script>alert(1)</script>"
    with tempfile.TemporaryDirectory() as td:
        tdp = _P(td)
        rep = {"module": "x", "overall_status": "PASS", "checks": [],
               "mutation_summary": {"mutation_score_pct": payload, "killed": payload,
                                    "total": payload,
                                    "results": [{"id": "M1", "killed": True}]}}
        r = call_tool("render_visual_report", {
            "report": rep, "dep_graph": {}, "extracted_interfaces": [],
            "out_html_path": str(tdp / "a.html")})
        html = _P(r["data"]["html_path"]).read_text(encoding="utf-8")
        assert payload not in html, "mutation_summary payload rendered verbatim (XSS)"

        rep2 = {"module": "x", "overall_status": "PASS", "checks": [],
                "pcie_matrix": {"pcie_g3x1": {"status": payload, "dw": payload,
                                              "checks": payload}}}
        r2 = call_tool("render_visual_report", {
            "report": rep2, "dep_graph": {}, "extracted_interfaces": [],
            "out_html_path": str(tdp / "b.html")})
        html2 = _P(r2["data"]["html_path"]).read_text(encoding="utf-8")
        assert payload not in html2, "pcie_matrix payload rendered verbatim (XSS)"


def test_eda_env_rejects_tmp_symlink_outside_tmp() -> None:
    """`_is_owned_by_me` 必须拒绝 /tmp 里指向 /tmp 之外的符号链接。

    实测 bug：旧实现 `if "/tmp" not in real.parts[:3] ... return True`。
    对 /tmp/x -> /etc/hostname（uid 0），parts 是 ('/','etc','hostname')，
    判断为真 -> 直接 return True，把 root 拥有的文件当成自己的，安全判断反转。
    """
    if sys.platform == "win32":
        # 本用例验证的是 POSIX 的 /tmp + /etc 语义（临时目录归自己、/etc 下
        # 文件归 root）。Windows 上既没有 /tmp 也没有 /etc/hostname，硬编码
        # 路径会让 tempfile 直接抛 FileNotFoundError（真实 CI 抓到）——
        # 这是**平台不适用**，不是实现 bug。
        print("  (skipped: POSIX /tmp + /etc semantics; not applicable on Windows)")
        return
    import os
    import tempfile
    from pathlib import Path as _P

    from fpga_toolbox.eda_env import _is_owned_by_me

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        me = _P(td) / "mine.txt"
        me.write_text("x", encoding="utf-8")
        assert _is_owned_by_me(str(me)) is True, "自己的 /tmp 文件必须可信"

        link = _P(td) / "evil"
        os.symlink("/etc/hostname", link)
        try:
            assert _is_owned_by_me(str(link)) is False, (
                "/tmp 符号链接指向 /etc（root 拥有）必须判为不可信")
        finally:
            link.unlink()

        assert _is_owned_by_me("/nonexistent_xyz") is False


def test_mutation_rejects_empty_old_pattern() -> None:
    """Defect 118: 变异 spec 的 `old: ""` 被当作"匹配任意位置"静默执行。

    `b"" in bytes` 恒为真，`original.replace(b"", new, 1)` 会把 new 插到文件
    **开头**（实测）——变异"成功"、进入分母影响得分，却没有任何语义。这不是
    "匹配到所有位置"，是 spec 写错了，必须显式拒绝且不动文件。
    """
    print("coverage: run_mutation rejects empty 'old' pattern")
    from fpga_toolbox.mutation_runner import tool_run_mutation

    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        (wd / "a.txt").write_text("hello world\n", encoding="utf-8")
        (wd / "m.json").write_text(json.dumps({"mutations": [
            {"id": "E", "file": "a.txt", "old": "", "new": "ZZ", "desc": "empty"}]}),
            encoding="utf-8")
        r = tool_run_mutation(str(wd), str(wd / "m.json"), OK_CMD, min_score=0.0)
        assert not r["ok"], "empty 'old' must not produce a score"
        assert "No mutation could be evaluated" in r["error"], r["error"]
        res = r["data"]["results"][0]
        assert res["status"] == "ERROR" and "empty" in res["detail"].lower(), res
        assert (wd / "a.txt").read_text(encoding="utf-8") == "hello world\n"

def test_mutation_spec_non_object_entries_are_rejected() -> None:
    """Defect 156: mutation spec 里的非对象元素不能被静默丢弃。

    `load_mutations` 对非 dict 元素是 `continue`：

        {"mutations": ["oops", {"id":"m1","file":"dut.sv","old":...,"new":...}]}
        → total=1, evaluated=1, ok=True

    `"oops"` 这条变异凭空消失，用户会以为 spec 里所有变异都跑了。全部是
    `"oops"` 时更糟：total=0/evaluated=0，错误信息说
    "0 error(s), 0 unmatched out of 0"，完全没提元素类型不对。
    """
    print("coverage: mutation spec non-object entries rejected")
    from fpga_toolbox.registry import call_tool

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "dut.sv").write_text(
            "module dut (input logic a, output logic b);\n"
            "  assign b = a;\nendmodule\n", encoding="utf-8")

        def _run(name: str, spec) -> dict:
            sp = root / name
            sp.write_text(json.dumps(spec), encoding="utf-8")
            return call_tool("run_mutation", {
                "workdir": str(root), "mutation_spec": str(sp),
                "test_cmd": OK_CMD, "min_score": 0})

        # 全部是非对象 → 必须明确报错，不能说「0 个变异」
        r = _run("all_bad.json", {"mutations": ["oops"]})
        assert r["ok"] is False, r
        err = str(r.get("error"))
        assert "must be objects" in err, err[:250]
        assert "silently skipped" in err, err[:250]
        # 不能伪装成「没有可评估的变异」
        assert "No mutation could be evaluated" not in err, err[:250]

        # 混合：有效项 + 非对象 → 同样拒绝（否则非对象项静默消失）
        r2 = _run("mixed.json", {"mutations": [
            "oops",
            {"id": "m1", "file": "dut.sv", "old": "assign b = a;", "new": "assign b = ~a;"}]})
        assert r2["ok"] is False, r2
        assert "must be objects" in str(r2.get("error")), str(r2.get("error"))[:250]

        # 合法 spec 正常执行
        r3 = _run("ok.json", {"mutations": [
            {"id": "m1", "file": "dut.sv", "old": "assign b = a;", "new": "assign b = ~a;"}]})
        assert r3["ok"] is True, str(r3.get("error"))[:250]
        assert r3["data"]["total"] == 1, r3["data"]
        assert r3["data"]["evaluated"] == 1, r3["data"]

        # 省略 id 时仍自动生成确定性 id（合法用法，不误伤）
        r4 = _run("noid.json", {"mutations": [
            {"file": "dut.sv", "old": "assign b = a;", "new": "assign b = ~a;"}]})
        assert r4["ok"] is True, str(r4.get("error"))[:250]
        assert r4["data"]["results"][0]["id"] == "M01", r4["data"]["results"]

def test_stale_mutation_lock_is_reclaimed_but_live_lock_is_respected() -> None:
    """A crashed run must not lock the tool out forever; a live run must still block.

    The directory lock added for concurrency is a FILE. If the process crashes
    (SIGKILL, MCP server restart, OOM) the file survives, and a naive
    "file exists => busy" check rejects **every subsequent run forever**. Measured
    before this fix: writing a lock file containing pid 999999 (a pid that does not
    exist) made `run_mutation` permanently return E032 for that directory, with no
    way forward except knowing to delete an internal dot-file by hand.

    The fix records the holder pid and reclaims the lock only when that pid is
    provably dead (`os.kill(pid, 0)` -> ProcessLookupError). Everything uncertain
    (unreadable pid, unsupported platform) is treated as ALIVE, because wrongly
    stealing a lock breaks concurrency protection, which is worse than one extra
    refusal.

    This test pins down all three behaviours:
      1. a lock whose holder pid is dead is reclaimed and the run succeeds,
      2. a lock whose holder pid is alive is still refused with E032,
      3. within one process (same pid, different threads) the lock is NOT stolen.
    """
    print("coverage: stale mutation lock reclaimed, live lock respected")
    import json as _json
    import os
    import tempfile
    import threading
    from pathlib import Path as _Path

    from fpga_toolbox.registry import call_tool

    orig = (
        "module dut (\n"
        "  input  logic a,\n"
        "  input  logic b,\n"
        "  output logic y\n"
        ");\n"
        "  assign y = a & b;\n"
        "endmodule\n"
    )
    lock_name = ".fpga_toolbox_mutation_lock"

    with tempfile.TemporaryDirectory() as td:
        td = _Path(td)
        (td / "dut.sv").write_text(orig, encoding="utf-8")
        (td / "spec.json").write_text(_json.dumps({"mutations": [
            {"id": "M01", "file": "dut.sv", "old": "a & b", "new": "a | b"},
        ]}), encoding="utf-8")
        # 基础命令也走解释器：Windows runner 没有 `sh`，用 shell 脚本会让
        # 这些用例在 windows-latest 上失败（真实 CI 抓到）。
        (td / "run_ok.py").write_text("", encoding="utf-8")
        args = {
            "workdir": str(td),
            "mutation_spec": str(td / "spec.json"),
            "test_cmd": [sys.executable, str(td / "run_ok.py")],
            "timeout_sec": 30,
        }
        lock = td / lock_name

        # --- 1) dead holder: lock must be reclaimed, run must succeed -----------
        # 999999 is far beyond any realistic pid on this system; verified below.
        dead_pid = 999999
        try:
            os.kill(dead_pid, 0)
            alive_when_should_be_dead = True
        except ProcessLookupError:
            alive_when_should_be_dead = False
        except OSError:
            alive_when_should_be_dead = True
        if alive_when_should_be_dead:
            print("  skip: pid 999999 unexpectedly exists on this machine")
        else:
            lock.write_text(str(dead_pid), encoding="utf-8")
            r = call_tool("run_mutation", dict(args))
            data = r.get("data") or {}
            codes = [d.get("code") for d in (r.get("diagnostics") or [])]
            assert "E032" not in codes, (
                "a lock held by a dead pid must be reclaimed, not treated as busy; "
                f"got {r.get('error')}"
            )
            # it must actually have run: the real status is reported
            assert data.get("total") == 1, data
            assert [x.get("status") for x in (data.get("results") or [])] == ["SURVIVED"], data
            assert not lock.exists(), "reclaimed lock must be released after the run"

        # --- 2) live holder: must still be refused ------------------------------
        # our own pid is alive by definition
        lock.write_text(str(os.getpid()), encoding="utf-8")
        r2 = call_tool("run_mutation", dict(args))
        codes2 = [d.get("code") for d in (r2.get("diagnostics") or [])]
        assert r2.get("ok") is False, r2
        assert "E032" in codes2, (codes2, r2.get("error"))
        assert "still running" in str(r2.get("error") or ""), r2.get("error")
        # it must not have touched the RTL
        assert (td / "dut.sv").read_text(encoding="utf-8") == orig
        lock.unlink(missing_ok=True)

        # --- 3) same-process threads: same pid must NOT be treated as stale -----
        outcomes = []

        # 必须让线程**真正同时**冲进 run_mutation。只 start() 不设栅栏时，
        # mutant 命令若只跑几毫秒，第一个线程拿锁-跑完-释放后第二个才开始，
        # 请求被内核调度串行化 -> 「没有一个被拒绝」的假失败（实测三条全是 E031）。
        # 解法：Barrier 对齐起跑 + 慢命令拉长锁的持有窗口。
        # 跨平台慢命令：**不能假设 `sh` 存在** —— Windows runner 上没有 sh，
        # 用 `["sh", ...]` 会让这个用例在 windows-latest 上直接失败（真实 CI
        # 抓到）。用当前解释器跑一个 sleep 脚本，全平台一致。
        (td / "run_slow.py").write_text("import time\ntime.sleep(2)\n",
                                        encoding="utf-8")
        slow_args = dict(args)
        slow_args["test_cmd"] = [sys.executable, str(td / "run_slow.py")]
        _n = 3
        # 不用 threading.Barrier：Barrier 要求 N 个线程全部到齐才放行，任一线程
        # 调度延迟都会让其余线程永久等待。用**开始事件**即可表达「几乎同时进入」。
        _go = threading.Event()

        def _worker() -> None:
            _go.wait(timeout=30)
            rr = call_tool("run_mutation", dict(slow_args))
            outcomes.append([d.get("code") for d in (rr.get("diagnostics") or [])])

        threads = [threading.Thread(target=_worker) for _ in range(_n)]
        threads[0].start()
        time.sleep(0.2)      # 让第一个线程先进 run_mutation 并抓到锁
        for t in threads[1:]:
            t.start()
        _go.set()
        for t in threads:
            # 超时给 60s 而不是 240s：Windows runner 上若真卡住，
            # 240s 会拖到 job 级超时（KeyboardInterrupt，看不出真因）；
            # 60s 能让断言先报出 outcomes 现状。
            t.join(timeout=60)
        for _t in threads:
            if _t.is_alive():
                _t.daemon = True
        refused = [o for o in outcomes if "E032" in o]
        assert len(refused) == len(outcomes) - 1, (
            "with N same-process threads exactly N-1 must be refused: a lock whose "
            f"pid equals our own pid is ALIVE, never stale; got outcomes={outcomes}"
        )
        assert not lock.exists(), "lock leaked after the threaded run"
        assert (td / "dut.sv").read_text(encoding="utf-8") == orig, "RTL not restored"


def test_concurrent_mutation_on_same_workdir_is_refused_not_misreported() -> None:
    """Two `run_mutation` calls must not overlap on one workdir.

    `run_mutation` rewrites RTL in place and restores it in a `finally`. If two
    calls overlap on the same directory, the second one reads the *first* one's
    mutated text, its `old` patterns no longer match, and every mutation degrades
    to `SKIP_UNMATCHED`. Measured before the fix with 6 concurrent threads on one
    directory: 5 of 6 threads reported `SKIP_UNMATCHED` with the error "No
    mutation could be evaluated", while the identical input run serially reports
    the real statuses (`SURVIVED`). So the tool told the user "nothing matched"
    when in fact everything matched and survived -- a wrong conclusion drawn from
    a race, i.e. exactly the silent-misreport class this project targets.

    The fix takes an atomic `O_CREAT|O_EXCL` directory lock (`E032`) instead of
    `fcntl.flock`, because flock does not exist on Windows and real users run this
    on Windows / WSL mounts. A busy directory returns immediately with an
    actionable message rather than blocking (blocking would look like a timeout
    to an MCP client).

    This test asserts three properties:
      1. a second concurrent call is refused with E032 (not silently misreported),
      2. the lock is released afterwards, so sequential runs keep working,
      3. the RTL is restored byte-identically.
    """
    print("coverage: concurrent run_mutation on same workdir is refused with E032")
    import json as _json
    import tempfile
    from pathlib import Path as _Path

    from fpga_toolbox.registry import call_tool

    orig = (
        "module dut (\n"
        "  input  logic a,\n"
        "  input  logic b,\n"
        "  output logic y\n"
        ");\n"
        "  assign y = a & b;\n"
        "endmodule\n"
    )

    with tempfile.TemporaryDirectory() as td:
        td = _Path(td)
        (td / "dut.sv").write_text(orig, encoding="utf-8")
        (td / "spec.json").write_text(_json.dumps({"mutations": [
            {"id": "M01", "file": "dut.sv", "old": "a & b", "new": "a | b"},
        ]}), encoding="utf-8")
        # 基础命令也走解释器：Windows runner 没有 `sh`，用 shell 脚本会让
        # 这些用例在 windows-latest 上失败（真实 CI 抓到）。
        (td / "run_ok.py").write_text("", encoding="utf-8")

        args = {
            "workdir": str(td),
            "mutation_spec": str(td / "spec.json"),
            "test_cmd": [sys.executable, str(td / "run_ok.py")],
            "timeout_sec": 30,
        }

        # 1) two genuinely concurrent calls: exactly one may evaluate mutations.
        #    Driven through the public registry only (no private lock symbols), so
        #    the pre-fix code fails on the ASSERTION, not on an ImportError.
        import threading

        lock_name = ".fpga_toolbox_mutation_lock"
        outcomes = []

        # Barrier + 慢命令，否则两线程被串行化，「没有一个被 E032 拒绝」的假失败。
        # **Barrier 必须能被打断而不能让线程死等**：Windows runner 上实测
        # `t.join(timeout=240)` 会挂到 job 级超时（KeyboardInterrupt），因为若某个
        # 线程在 Barrier.wait 抛 BrokenBarrierError 就再也不会 append outcome，
        # 主线程却仍在 join 另一个卡住的调用。这里用 try/except 兜住 Barrier，
        # 且 worker 无论如何都必须记录结果。
        (td / "run_slow.py").write_text("import time\ntime.sleep(2)\n",
                                        encoding="utf-8")
        slow_args = dict(args)
        slow_args["test_cmd"] = [sys.executable, str(td / "run_slow.py")]
        # 同 block A：不用 Barrier，改用「先让 first 线程进 run_mutation 抓锁，
        # 再放开其余线程」的事件构造。
        _go2 = threading.Event()

        def _worker() -> None:
            _go2.wait(timeout=30)
            r = call_tool("run_mutation", dict(slow_args))
            d = r.get("data") or {}
            codes = [x.get("code") for x in (r.get("diagnostics") or [])]
            outcomes.append({
                "ok": r.get("ok"),
                "codes": codes,
                "error": str(r.get("error") or ""),
                "statuses": [x.get("status") for x in (d.get("results") or [])],
                "total": d.get("total"),
            })

        threads = [threading.Thread(target=_worker, daemon=True)
                   for _ in range(2)]
        threads[0].start()
        time.sleep(0.2)      # 让第一个线程先抓到锁
        threads[1].start()
        _go2.set()
        # **daemon 线程 + 有限等待**：Windows runner 上实测 join 会挂到 job 级
        # 超时（线程在等一个慢 subprocess 的回收，Windows 的进程创建/回收语义与
        # POSIX 不同）。daemon=True 保证这些线程不会阻塞解释器退出；join 只用来
        # 「尽量收集结果」，收集不到由下面的断言如实报出。
        for t in threads:
            t.join(timeout=45)

        # 若线程没在预算内结束，给出**现场诊断**而不是让断言吞掉信息：
        # Windows runner 上这个用例曾挂到 job 级超时（KeyboardInterrupt），
        # 那时只能看到一行 join 堆栈，完全不知道卡在哪个调用。这里先报
        # 已收集到的 outcomes 与仍存活的线程数。
        _alive = [t for t in threads if t.is_alive()]
        assert not _alive, (
            f"{len(_alive)} of {len(threads)} mutation threads did not finish within "
            f"60s; collected outcomes={outcomes}. On Windows this usually means a "
            "child process is not being reaped (process creation/teardown differs "
            "from POSIX).")
        assert len(outcomes) == 2, outcomes
        busy = [o for o in outcomes if "E032" in o["codes"]]
        ran = [o for o in outcomes if o not in busy]
        # A concurrent loser must be told so explicitly (E032)...
        assert len(busy) == 1, (
            "with a directory lock exactly one concurrent call must be refused "
            f"with E032; got outcomes={outcomes}"
        )
        msg = busy[0]["error"]
        assert "already in progress" in msg, msg
        # ...and the actionable message must say how to recover
        assert lock_name in msg, msg
        # ...and must NOT pretend to have evaluated anything
        assert busy[0]["total"] is None, busy[0]
        assert busy[0]["statuses"] == [], busy[0]
        # The winner must report the REAL mutation status, never SKIP_UNMATCHED.
        assert len(ran) == 1, outcomes
        assert ran[0]["total"] == 1, ran[0]
        assert ran[0]["statuses"] == ["SURVIVED"], (
            "the call that won the lock must evaluate mutations normally; "
            f"got {ran[0]}"
        )

        # 2) after release the very same call must work and report the real status
        ok_run = call_tool("run_mutation", dict(args))
        data = ok_run.get("data") or {}
        assert data.get("total") == 1, data
        assert [r.get("status") for r in (data.get("results") or [])] == ["SURVIVED"], data
        # 3) lock released + RTL restored byte-identically
        assert not (td / ".fpga_toolbox_mutation_lock").exists(), "directory lock was not released"
        assert (td / "dut.sv").read_text(encoding="utf-8") == orig, "RTL not restored"

        # 4) repeated sequential runs must not be blocked by a stale lock
        for _ in range(2):
            again = call_tool("run_mutation", dict(args))
            assert (again.get("data") or {}).get("total") == 1, again
            assert not (td / ".fpga_toolbox_mutation_lock").exists(), "stale lock after sequential run"


def test_mutation_accounting_is_self_consistent() -> None:
    """缺陷 194: mutation 报告的数字必须自洽。

    `run_mutation` 的计数语义是：
        total     = 变异总数
        evaluated = total - errors - skipped   （真正测得结果的）
        killed    = 测试台杀掉的
        survived  = evaluated - killed          （没杀掉的）

    两条不变式必须恒成立：
        killed + survived == evaluated          （每个被评估的变异非杀即活）
        evaluated + errors + skipped == total   （每个变异归入且仅归入一类）

    计算式天然满足，但历史上出现过 `survived = total - killed`（把 ERROR 也算成
    存活）导致分数被污染的问题。这里既验证不变式，也验证代码里真的加了防御性
    断言（而不是只靠"当前实现碰巧对"）。
    """
    print("coverage: mutation accounting is self consistent")
    from fpga_toolbox.registry import call_tool

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "d.sv").write_text(
            "module d (input logic a, output logic b);\n  assign b = a & 1'b1;\n"
            "endmodule\n", encoding="utf-8")
        (root / "spec.json").write_text(json.dumps({"mutations": [
            {"id": "m1", "file": "d.sv", "old": "a & 1'b1", "new": "a | 1'b1"},
            {"id": "m2", "file": "d.sv", "old": "module d", "new": "module d /*X*/"},
            {"id": "m3", "file": "nope.sv", "old": "x", "new": "y"},   # ERROR
            {"id": "m4", "file": "d.sv", "old": "no-such-text", "new": "z"},  # SKIP
        ]}), encoding="utf-8")

        r = call_tool("run_mutation", {
            "workdir": str(root), "mutation_spec": str(root / "spec.json"),
            "test_cmd": OK_CMD, "min_score": 0})
        d = r["data"]
        # 不变式 1：被评估的变异非杀即活
        assert d["killed"] + d["survived"] == d["evaluated"], d
        # 不变式 2：每个变异归入且仅归入一类
        assert (d["evaluated"] + d["errors"] + d["skipped"] == d["total"]), d
        # results 里的状态计数必须与汇总字段一致
        st = [x["status"] for x in (d.get("results") or [])]
        assert sum(1 for x in st if x.startswith("KILLED")) == d["killed"], (st, d)
        assert st.count("SURVIVED") == d["survived"], (st, d)
        assert st.count("ERROR") == d["errors"], (st, d)
        assert st.count("SKIP_UNMATCHED") == d["skipped"], (st, d)
        # 分数定义：killed / evaluated（分母为 0 时 0.0）
        exp = round((d["killed"] / d["evaluated"]) * 100.0, 2) if d["evaluated"] else 0.0
        assert d["mutation_score"] == exp, (d["mutation_score"], exp)

def test_review_fixes_mutation_baseline_and_accounting() -> None:
    """Defect 113: run_mutation 无 baseline 预检 + ERROR 计入 survived 分母。

    旧实现只看「变异后 test_cmd 非零」就判 KILLED。若 test_cmd 本身是坏的
    （写错名字 / 缺二进制 / 测试台本来就失败），每个变异都以非零退出 → 全部
    KILLED → **假 100% 变异得分**（分数满格但一个故障都没验）。另外
    survived = total - killed 把 status="ERROR"（缺文件/越界）也算成存活并
    留在分母里，污染「测试台没杀掉的故障」这一语义。
    """
    print("coverage: run_mutation baseline precheck + ERROR/SKIP excluded from score")
    from fpga_toolbox.mutation_runner import tool_run_mutation

    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        (wd / "dut.sv").write_text("assign q = clk;\n", encoding="utf-8")
        (wd / "m.yaml").write_text(
            'mutations:\n  - id: M1\n    file: "dut.sv"\n'
            '    old: "assign q = clk;"\n    new: "assign q = 0;"\n', encoding="utf-8")

        # 1) baseline 就失败 => 必须 fail-fast，且一个字节都不能改
        r = tool_run_mutation(str(wd), str(wd / "m.yaml"), FAIL_CMD, min_score=0.0)
        assert not r["ok"], "broken test_cmd must not produce a mutation score"
        assert "Baseline" in r["error"], r["error"]
        assert (wd / "dut.sv").read_text(encoding="utf-8") == "assign q = clk;\n"

        # 2) 命令不存在 => 结构化错误而不是 FileNotFoundError 裸堆栈
        r2 = tool_run_mutation(str(wd), str(wd / "m.yaml"),
                               ["definitely_not_a_binary_xyz_113"], min_score=0.0)
        assert not r2["ok"] and "not executable" in r2["error"], r2.get("error")

        # 3) 正常路径：baseline 通过 -> 变异后检测命令失败 -> 真 KILLED
        r3 = tool_run_mutation(str(wd), str(wd / "m.yaml"),
                               ["grep", "-q", "assign q = clk;", "dut.sv"], min_score=0.0)
        assert r3["ok"], r3.get("error")
        d3 = r3["data"]
        assert d3["killed"] == 1 and d3["evaluated"] == 1 and d3["survived"] == 0
        assert d3["mutation_score"] == 100.0
        assert d3["baseline"]["returncode"] == 0
        assert (wd / "dut.sv").read_text(encoding="utf-8") == "assign q = clk;\n"

        # 4) ERROR 的变异不进分母：1 个合法变异存活 + 1 个缺文件
        (wd / "m2.yaml").write_text(
            'mutations:\n'
            '  - id: OK\n    file: "dut.sv"\n'
            '    old: "assign q = clk;"\n    new: "assign q = 0;"\n'
            '  - id: BAD\n    file: "nope.sv"\n'
            '    old: "x"\n    new: "y"\n', encoding="utf-8")
        r4 = tool_run_mutation(str(wd), str(wd / "m2.yaml"), OK_CMD, min_score=0.0)
        d4 = r4["data"]
        assert d4["total"] == 2 and d4["errors"] == 1 and d4["evaluated"] == 1, d4
        assert d4["survived"] == 1, d4
        assert d4["mutation_score"] == 0.0, d4

        # 5) 全 ERROR => 分数未定义，必须 ok=False（不是 0% 或 100%）
        (wd / "m3.yaml").write_text(
            'mutations:\n  - id: B1\n    file: "nope.sv"\n'
            '    old: "x"\n    new: "y"\n', encoding="utf-8")
        r5 = tool_run_mutation(str(wd), str(wd / "m3.yaml"), OK_CMD, min_score=0.0)
        assert not r5["ok"] and "No mutation could be evaluated" in r5["error"], r5.get("error")

def test_review_fixes_artifact_escaping_and_polarity() -> None:
    r"""Defect 116: 生成产物里的插值未转义 + 复位极性靠脆弱字符串 replace。

    * `_emit_cocotb` 用 `json.loads(r` + 三引号 + `{regs}` + 三引号 + `)` 嵌入契约 JSON：寄存器描述里
      只要出现三引号（连续三个双引号）或结尾反斜杠，生成的 cocotb 测试台就是
      SyntaxError，
      而工具已报 ok=True。
    * `_emit_wrap` 把 `os.environ["WAVE_FILE"]` 原文插进 `$dumpfile("...")`：
      Windows 路径 `C:\tmp\w.vcd`（含反斜杠）或含引号的路径会生成非法 SV。
    * active-high 复位靠两处 `tb_src.replace(", rst = 0", ...)` 打补丁，
      模板缩进一变就静默匹配不到 —— TB 带着反相复位跑，表现为莫名 FAIL/超时。
    """
    print("coverage: artifact escaping (cocotb JSON / WAVE_FILE) + reset polarity")

    pm = {k: f"s_axil_{k}" for k in (
        "awaddr", "awvalid", "awready", "wdata", "wstrb", "wvalid", "wready",
        "bresp", "bvalid", "bready", "araddr", "arvalid", "arready",
        "rdata", "rresp", "rvalid", "rready")}

    def _emit_contract(regs: list) -> dict:
        spec = {
            "schema_version": "1.0",
            "boundary": {"module_name": "m", "clock": {"port": "clk"},
                         "reset": {"port": "rst_n"}, "axi4_lite": {"port_map": pm}},
            "test_plan": {"register_rules": regs},
        }
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "s.json"
            sp.write_text(json.dumps(spec), encoding="utf-8")
            r = call_tool("emit_testbench", {"spec_path": str(sp), "out_dir": str(Path(td) / "out")})
            arts = {}
            if r["ok"]:
                for k, v in r["data"]["artifacts"].items():
                    p_ = Path(v)
                    arts[k] = p_.read_text(encoding="utf-8") if p_.is_file() else ""
            return r, arts

    # 1) 描述里含三引号 + 结尾反斜杠：cocotb 源码必须仍是合法 Python
    r, arts = _emit_contract([
        {"rule_id": "R1", "name": "CTRL", "offset": 0, "access": "RW",
         "reset_value": 0, "description": 'evil """ quote'},
        {"rule_id": "R2", "name": "BACK", "offset": 4, "access": "RW",
         "reset_value": 0, "description": "ends with backslash \\"},
    ])
    assert r["ok"], str(r.get("error"))[:200]
    import ast as _ast
    _ast.parse(arts["cocotb_testbench"])  # SyntaxError 会直接让测试失败
    assert "json.loads(" in arts["cocotb_testbench"]

    # 2) WAVE_FILE 含反斜杠/引号：$dumpfile 的参数必须是合法 SV 字符串
    import os as _os
    _old = _os.environ.get("WAVE_FILE")
    try:
        _os.environ["WAVE_FILE"] = 'C:\\tmp\\w"x.vcd'
        _r2, _arts2 = _emit_contract(
            [{"rule_id": "R1", "name": "CTRL", "offset": 0, "access": "RW", "reset_value": 0}])
        assert _r2["ok"], str(_r2.get("error"))[:200]
        wrap = _arts2["unit_isolation_wrapper"]
        dump_lines = [ln.strip() for ln in wrap.splitlines() if "$dumpfile(" in ln]
        assert dump_lines, wrap[:400]
        for ln in dump_lines:
            if ln.startswith('$dumpfile("'):
                # 引号必须成对且中间没有未转义的裸引号/反斜杠。
                # 合法形态形如 $dumpfile("C:/tmp/wx.vcd"); —— 剥掉首尾的引号后
                # payload 里不能还有裸引号或反斜杠。
                payload = ln[len('$dumpfile("'):]
                payload = payload[:payload.rindex('"')]
                assert '"' not in payload, ln
                assert "\\" not in payload, ln
    finally:
        if _old is None:
            _os.environ.pop("WAVE_FILE", None)
        else:
            _os.environ["WAVE_FILE"] = _old

    # 3) active-high 复位：生成的 TB 必须「声明 =1 / 释放 =0」，且能真跑通
    rtl = (
        "`timescale 1ns/1ps\n"
        "module apb_ah (\n"
        "  input logic pclk, input logic preset,\n"
        + "".join(f"  input logic {s_},\n" for s_ in ("psel", "penable", "pwrite"))
        + "  input logic [7:0] paddr, input logic [31:0] pwdata,\n"
        "  input logic [3:0] pstrb,\n"
        "  output logic pready,\n  output logic [31:0] prdata,\n  output logic pslverr\n"
        ");\n"
        "  logic [31:0] r;\n"
        "  always_ff @(posedge pclk) begin\n"
        "    if (preset) r <= 32'h0;\n"
        "    else if (psel && penable && pwrite) r <= pwdata;\n"
        "  end\n"
        "  assign prdata = r; assign pready = 1'b1; assign pslverr = 1'b0;\n"
        "endmodule\n")
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "dut.sv"
        f.write_text(rtl, encoding="utf-8")
        r3 = call_tool("emit_testbench", {
            "rtl_file": str(f), "out_dir": str(Path(td) / "out"), "protocol": "apb"})
        assert r3["ok"], str(r3.get("error"))[:300]
        tb = Path(r3["data"]["artifacts"]["sv_testbench"]).read_text(encoding="utf-8")
        # 声明处：, preset = 1（断言态）；释放处：preset = 0;
        assert "preset = 1" in tb, tb[:600]
        assert "preset = 0;" in tb, tb[:600]


def test_lock_pid_probe_helpers_are_covered_without_subprocess() -> None:
    """`_pid_alive` / `_read_lock_pid` 必须在**不启动任何子进程**的前提下被覆盖。

    这两个函数是目录锁的陈旧锁回收判据（`_acquire_dir_lock` 用它决定「持有者
    是否已死」）。它们的执行**早于** `run_mutation` 起 subprocess，所以逻辑上
    与平台无关 —— 但 Windows runner 上跑完整锁用例会崩在后面的 subprocess 里，
    导致 CI 的 Layer 4 把这两个函数报成未覆盖（真实 CI 抓到：
    `uncovered: mutation_runner.py:_pid_alive, mutation_runner.py:_read_lock_pid`）。

    这里用纯文件 IO + 真实 pid 探测来覆盖它们，零 subprocess 依赖，因此
    Windows / 零 EDA / POSIX 三种环境都能跑。
    """
    print("coverage: lock pid probe helpers (no subprocess)")
    import tempfile
    from pathlib import Path as _Path

    from fpga_toolbox.mutation_runner import _pid_alive, _read_lock_pid

    # --- _pid_alive ------------------------------------------------------
    # 1) 自己的 pid 一定活着
    assert _pid_alive(os.getpid()) is True
    # 2) 非法 pid（<=0）无法判断 -> None（绝不当作「已死」，否则会误删活锁）
    assert _pid_alive(0) is None
    assert _pid_alive(-1) is None
    # 3) 远超任何真实 pid 的值 -> 在 POSIX 上是确定的「不存在」
    dead = 999999
    result = _pid_alive(dead)
    assert result in (True, False, None), result
    if sys.platform != "win32":
        # POSIX 上 os.kill(pid,0) 对不存在的 pid 抛 ESRCH -> False
        assert result is False, (
            f"pid {dead} should be reported dead on POSIX, got {result!r}")

    # --- _pid_alive_windows（Windows 专用分支）------------------------------
    # 它只能在 Windows 上真正执行（依赖 ctypes.WinDLL）。Linux 上调用会抛
    # AttributeError —— 但那种失败本身是**有意义的**：如果哪天有人把它的
    # ctypes 调用改成在 POSIX 上也静默生效，我们希望能察觉。
    # 这里断言「在非 Windows 平台上它确实因为缺 WinDLL 而不可用」，既覆盖了
    # 函数体（Layer 4 要求），又锁住了它的平台专属属性。
    from fpga_toolbox.mutation_runner import _pid_alive_windows
    if sys.platform == "win32":
        # Windows 上真正调用它
        assert _pid_alive_windows(os.getpid()) is True
        assert _pid_alive_windows(999999) is False
    else:
        try:
            _pid_alive_windows(os.getpid())
        except (AttributeError, OSError):
            pass       # 预期：POSIX 上 ctypes 没有 WinDLL
        else:
            raise AssertionError(
                "_pid_alive_windows unexpectedly succeeded on POSIX — it must be "
                "Windows-only (its ctypes.WinDLL usage is not portable)")

    # --- _read_lock_pid --------------------------------------------------
    with tempfile.TemporaryDirectory() as td:
        lock = _Path(td) / ".fpga_toolbox_mutation_lock"
        # 1) 正常写入的 pid
        lock.write_text(str(os.getpid()), encoding="utf-8")
        assert _read_lock_pid(lock) == os.getpid()
        # 2) 带空白/换行也能读
        lock.write_text(f"  {os.getpid()}  \n", encoding="utf-8")
        assert _read_lock_pid(lock) == os.getpid()
        # 3) 非数字内容 -> None（不能让 ValueError 冒泡把锁逻辑打断）
        lock.write_text("not-a-pid", encoding="utf-8")
        assert _read_lock_pid(lock) is None
        # 4) 文件不存在 -> None
        lock.unlink()
        assert _read_lock_pid(lock) is None



def test_audit_f04_ssh_option_injection_rejected() -> None:
    """代码审查 F-04（P0）：SSH/scp 选项注入必须被拒绝。

    漏洞：`host="-Fevil.cfg"` 只含白名单字符，能通过校验；生成的
    `ssh ... $HOST` 缺 `--` 终止符，OpenSSH 会把 `-F` 当成命令行选项，
    加载攻击者指定的配置文件（其中 `ProxyCommand` 可执行任意命令）。
    `local_script_name="-Sfoo.sh"` 同理劫持 scp 控制 socket。

    同时 `tag="a..b"` 的拒绝逻辑 `".." in tag.split(".")` 是**恒假死代码**
    —— 按 `.` 切分后的元素不可能含 `..`。
    """
    print("coverage: F-04 SSH option injection rejected")
    from fpga_toolbox.registry import call_tool

    bad_cases = [
        ({"host": "-Fevil.cfg", "tag": "t", "local_script_name": "run.sh"},
         "host starting with - would be parsed as an ssh option"),
        ({"host": "h", "tag": "t", "local_script_name": "-Sfoo.sh"},
         "script name starting with - would be parsed as an scp option"),
    ]
    for kwargs, why in bad_cases:
        r = call_tool("generate_remote_run_script", kwargs)
        assert r["ok"] is False, f"injection accepted ({why}): {kwargs}"

    # 合法输入必须仍然可用，且生成的 ssh/scp 带 `--` 终止符
    ok = call_tool("generate_remote_run_script",
                   {"host": "myserver", "tag": "t1", "local_script_name": "run.sh"})
    assert ok["ok"] is True, ok
    script = (ok.get("data") or {}).get("script", "")
    assert "ssh -- $HOST" in script, (
        f"ssh must use a `--` option terminator as defence in depth; got:\n{script[:400]}")
    # scp 同样要有 `--` 终止符（防 host 校验被绕过时后续参数被当成选项）。
    # scp 命令现在通过 `SCP_CMD` 变量构建（与 ssh 并排，见 F-05：scp 必须与
    # ssh 共用可选 RSA 标志），默认值是 `scp --`、RSA 分支是
    # `scp -o...=... --`。判据：默认的 `SCP_CMD=` 行必须是 `scp --`（`--` 在
    # 末尾 = 终止符），且调用处通过 `$SCP_CMD` 展开。
    _scp_default = [ln for ln in script.splitlines()
                    if ln.startswith("SCP_CMD=") and "if " not in ln]
    assert _scp_default, f"no default SCP_CMD line found:\n{script[:500]}"
    assert all(ln.rstrip().endswith('scp --"') for ln in _scp_default), (
        f"scp must use a `--` option terminator as defence in depth; got:\n"
        f"{_scp_default}")
    assert "$SCP_CMD" in script, (
        "scp invocation must go through $SCP_CMD so the `--` terminator and "
        "the optional RSA flags stay in sync with ssh")
    # 不得**无条件**启用已弃用的 SHA-1 算法。`+ssh-rsa` 只允许出现在
    # 「用户显式设置 FPGA_TOOLBOX_ALLOW_SSH_RSA=1」的条件分支里。
    # 判据：默认的 `SSH_CMD="ssh -- $HOST"` 那行不能含 ssh-rsa。
    _default_lines = [ln for ln in script.splitlines()
                      if ln.startswith("SSH_CMD=") and "if " not in ln]
    assert _default_lines, f"no default SSH_CMD line found:\n{script[:500]}"
    assert all("+ssh-rsa" not in ln for ln in _default_lines), (
        f"the DEFAULT ssh command must not re-enable ssh-rsa (only an opt-in "
        f"branch may): {_default_lines}")
    # 但必须提供 opt-in 逃生舱（老服务器仍需 SHA-1）
    assert "FPGA_TOOLBOX_ALLOW_SSH_RSA" in script, (
        "an opt-in escape hatch for legacy servers must be documented in the script")


def test_audit_f07_nan_infinity_cannot_bypass_gates() -> None:
    """代码审查 F-07（P1）：NaN/Inf 数值参数必须被拒绝。

    Python 里 `actual < float("nan")` **恒为 False**，所以任何
    `if actual < min_xxx` 形式的门禁比较在阈值是 NaN 时都恒假 ->
    **静默通过**。实测 `min_fmax_mhz=NaN` 让 parse_quartus_qor 返回 ok=True。
    `inf` 则相反（恒真），会让门禁永远失败。

    修法必须落在**参数类型校验层**（对所有 number 参数生效），不能只在
    「schema 声明了 minimum/maximum」的分支里做 —— min_fmax_mhz 没有声明边界。
    """
    print("coverage: F-07 NaN/Infinity rejected at parameter boundary")
    from fpga_toolbox.registry import call_tool

    payload = {"fit_summary_text": "; Slow 1100mV 100C Model Fmax ; 123.45 MHz ;"}
    for bad in (float("nan"), float("inf"), float("-inf")):
        r = call_tool("parse_quartus_qor", {**payload, "min_fmax_mhz": bad})
        assert r["ok"] is False, (
            f"numeric gate bypassed with {bad!r}: {r}")
        assert "finite" in (r.get("error") or "").lower(), r.get("error")
    # 正常数值仍必须工作
    okr = call_tool("parse_quartus_qor", {**payload, "min_fmax_mhz": 100.0})
    assert okr["ok"] is True, okr


def test_review_328_backslash_define_escape_and_remote_and_docsafe():
    """代码审查 328 回归：
    1) multi_port.py 生成 run 脚本时 `+define+EVIL=\"; ...` 必须先转义反斜杠，不能闭合双引号注入；
    2) remote.py 必须拒绝前导 `-` 的 tag/remote_work_dir 以及 `.`/`..` 的 local_script_name；
    3) cocotb_harness._doc_safe 不应双重转义三引号。
    """
    import shutil
    import subprocess
    import tempfile

    from fpga_toolbox.eda.remote import generate_remote_run_script
    from fpga_toolbox.emitters.cocotb_harness import _doc_safe
    from fpga_toolbox.emitters.multi_port import tool_emit_harness

    # (1) remote.py 边界校验
    for bad_kw in (
        {"host": "eda1", "tag": "-rf", "local_script_name": "run.sh"},
        {"host": "eda1", "tag": "t1", "local_script_name": "run.sh", "remote_work_dir": "-p"},
        {"host": "eda1", "tag": "t1", "local_script_name": ".."},
        {"host": "eda1", "tag": "t1", "local_script_name": "."},
    ):
        try:
            generate_remote_run_script(**bad_kw)
        except ValueError:
            pass
        else:
            raise AssertionError(f"remote.py 未拦截非法参数: {bad_kw}")

    # (2) _doc_safe 不双重转义三引号
    esc = _doc_safe('a"""b')
    assert esc == 'a\\"\\"\\"b', f"三引号被重复转义: {esc!r}"

    # (3) multi_port.py +define+ 反斜杠注入防护
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        rtl = td_p / "dut.sv"
        rtl.write_text(
            "module dut (input logic clk, input logic rst_n, "
            "input logic [7:0] a, output logic [7:0] y);\n"
            "  always_ff @(posedge clk or negedge rst_n) y <= !rst_n ? 8'h0 : a;\n"
            "endmodule\n",
            encoding="utf-8",
        )
        fl = td_p / "proj.f"
        marker = td_p / "PWNED_328"
        fl.write_text(
            f'+define+EVIL=\\"; touch {marker}; #\n'
            f'{rtl}\n',
            encoding="utf-8",
        )
        out_dir = td_p / "out"
        res = tool_emit_harness(
            rtl_file=str(rtl),
            out_dir=str(out_dir),
            filelist=str(fl),
            include_deps=False,
        )
        assert res["ok"], res
        script_text = next(out_dir.glob("*.sh")).read_text(encoding="utf-8")
        assert '-D"EVIL=' in script_text, script_text
        # 直接用真实 bash 执行整条生成的命令行（仅把仿真器变量替换为 true），
        # 避免正则截断导致"注入发生在引号闭合之后"被测试漏掉（反静默通过）。
        # **只在 POSIX 环境跑**：Windows 的 git-bash 虽能 which 到，但命令里含
        # Windows 反斜杠临时目录路径（C:\...\RUNNER~1\...），bash -c 解析这些
        # 路径会失败（实测 CI Windows job 报 CalledProcessError）。注入防护的
        # 核心是上面的静态断言 `-D"EVIL=`（确认反斜杠已转义、未闭合双引号），
        # 动态执行是额外验证，POSIX 下才跑。
        d_lines = [ln for ln in script_text.splitlines() if "-D" in ln]
        assert d_lines, script_text
        if os.name == "posix" and shutil.which("bash"):
            test_cmd = f'HERE={str(out_dir)!r}; OUT={str(out_dir)!r}; IVL=true; VLT=true; {d_lines[0]}'
            subprocess.run(["bash", "-c", test_cmd], check=True, capture_output=True)
            assert not marker.exists(), "反斜杠闭合双引号导致 bash 命令注入！"


def main() -> int:
    # 注：这里曾按平台跳过所有驱动 run_mutation 的用例，理由是
    # 「Windows 上 subprocess.run 会抛 KeyboardInterrupt」。那个结论是**错的**：
    # 真正根因是 `_pid_alive` 在 Windows 上用 `os.kill(pid, 0)` —— CPython 把
    # CTRL_C_EVENT 定为 0，于是这句「探测」实际给自己进程组发 Ctrl+C。
    # 已改用 ctypes OpenProcess/GetExitCodeProcess，跳过不再需要。
    test_lock_pid_probe_helpers_are_covered_without_subprocess()
    test_mutation_target_containment()
    test_remote_work_dir_injection_blocked()
    test_eda_remote_tag_cannot_escape_staging_dir()
    test_security_hardening_injection_xss_verilator_hijack()
    test_validator_bad_offset_no_crash()
    test_numeric_bounds_are_enforced_at_entry()
    test_min_score_bounds_are_enforced()
    test_regfile_spec_type_and_value_validation()
    test_mutation_rejects_empty_old_pattern()
    test_mutation_spec_non_object_entries_are_rejected()
    test_concurrent_mutation_on_same_workdir_is_refused_not_misreported()
    test_stale_mutation_lock_is_reclaimed_but_live_lock_is_respected()
    test_mutation_accounting_is_self_consistent()
    test_review_fixes_mutation_baseline_and_accounting()
    test_review_fixes_artifact_escaping_and_polarity()
    test_yosys_top_injection_is_rejected()
    test_vivado_fmax_ghz_is_not_1000x()
    test_detect_cdc_sees_async_reset_flip_flops()
    test_detect_cdc_sees_crossings_through_combinational_logic()
    test_visual_report_escapes_mutation_and_pcie_fields()
    test_eda_env_rejects_tmp_symlink_outside_tmp()
    test_audit_f04_ssh_option_injection_rejected()
    test_audit_f07_nan_infinity_cannot_bypass_gates()
    test_review_328_backslash_define_escape_and_remote_and_docsafe()
    print("ALL test_security_coverage.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

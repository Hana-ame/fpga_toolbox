"""RTL 变体库 × 全部结构分析工具的批量 smoke 回归。

用 ``tests/fixtures/rtl_variants/`` 里的 20 个风格差异很大的 Verilog 变体
（见该目录的 README），逐个喂给每个**接受 RTL 文件**的工具，断言：

1. **不抛异常** —— 任何变体、任何工具的组合都不许崩。
   历史教训：`v15_func_struct.sv`（package + struct packed）让 `detect_cdc`
   走 Yosys 前端失败，返回 "Yosys exited 1 (front-end error)"。工具没错（它
   确实解析不了），但**必须是一条结构化错误**，不能是未捕获异常。
2. **不返回结构损坏的结果** —— `ok=True` 时必需的 data 键必须在。
3. **变体文件本身可被仓库索引** —— `index_repo` 能列出模块名，且多模块文件
   （`v14_hier_top.sv`）两个模块都出现。

## 为什么这是 smoke 而不是语义测试

具体的「该报什么码」由 `tests/test_eda_tools.py` 里的专项用例负责（深度）。
这里负责**广度**：20 变体 × 4 工具 = 80 次组合，每次只验证「结果结构健全」。
两者的职责不能混 —— 把语义断言堆进 smoke 会让失败定位变难（不知道是哪个
变体的哪个特性出问题）。

## 为什么不放 CI 的零 EDA job 之外的额外依赖

所有断言在**无 yosys/slang/verilator** 时也成立：工具要么正常工作，要么返回
结构化错误。所以不需要 `@_requires_tool` 打桩，也不需要跳过。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402

VARIANTS = Path(__file__).resolve().parent / "fixtures" / "rtl_variants"

#: 接受单个 RTL 文件的工具 -> 它在 ok=True 时必须提供的 data 键。
#: 只列**结构性**键（不列内容键）：这些键缺失说明工具内部逻辑断了，
#: 而不是「这个变体碰巧没触发某个特性」。
RTL_TOOLS = {
    "extract_interfaces": ("modules", "rtl_file"),
    "detect_cdc": ("clock_domains", "crossings", "crossing_count"),
    "run_yosys_lint": (),          # 无 slang/yosys 时结构化失败也算合格
    "suggest_mutations": (),       # 同上
}


def _variant_files() -> list:
    assert VARIANTS.is_dir(), f"missing variant dir: {VARIANTS}"
    files = sorted(VARIANTS.glob("*.sv"))
    assert len(files) >= 20, f"变体库被删减了？只有 {len(files)} 个 .sv"
    return files


def test_variant_library_is_intact() -> None:
    """变体库完整性：数量、非空、可被索引。

    这条先跑：后面所有 smoke 都以「库还在」为前提。若有人误删变体，
    后面的循环会「 happily 通过 0 个文件」—— 典型的假绿。
    """
    print("coverage: RTL 变体库完整性")
    files = _variant_files()
    assert len(files) == 20, f"期望 20 个变体，实际 {len(files)}"
    for f in files:
        assert f.stat().st_size > 0, f"空变体文件: {f.name}"
        text = f.read_text(encoding="utf-8")
        # 每个变体必须有 module 或 interface 声明，且带注释说明意图
        assert ("module " in text or "interface " in text), (
            f"{f.name} 不含 module/interface 声明")
    # README 说明必须存在（否则后来者不知道这些文件能不能删）
    readme = VARIANTS / "README.md"
    assert readme.is_file(), "变体库必须有 README 说明每个文件的用途"
    assert "v20_lint_targets" in readme.read_text(encoding="utf-8"), (
        "README 必须列出全部变体（至少覆盖故意非法的那个）")


def test_every_variant_through_every_rtl_tool() -> None:
    """20 变体 × 4 工具：不许抛异常，不许返回结构损坏的结果。

    对每个组合断言：
      * `call_tool` 本身不抛（工具内部异常必须被 registry 兜成 err_result）；
      * 结果必须是 dict 且有 `ok` 键（ToolResult 信封）；
      * `ok=False` 时必须有可读的 `error` 字符串（不能是空错误）；
      * `ok=True` 时 `data` 必须含该工具的结构性键。
    """
    print("coverage: RTL 变体 × 全部结构分析工具（smoke）")
    files = _variant_files()
    checked = 0
    failures = []

    for f in files:
        for tool, required_keys in RTL_TOOLS.items():
            checked += 1
            try:
                r = call_tool(tool, {"rtl_file": str(f)})
            except Exception as exc:                      # noqa: BLE001
                failures.append(f"{f.name} / {tool}: 抛异常 "
                                f"{type(exc).__name__}: {exc}")
                continue
            if not isinstance(r, dict) or "ok" not in r:
                failures.append(f"{f.name} / {tool}: 返回不是 ToolResult 信封: "
                                f"{type(r).__name__}")
                continue
            if r["ok"]:
                data = r.get("data") or {}
                for k in required_keys:
                    if k not in data:
                        failures.append(
                            f"{f.name} / {tool}: ok=True 但 data 缺 '{k}'; "
                            f"got {sorted(data)}")
            else:
                err = (r.get("error") or "").strip()
                if not err:
                    failures.append(
                        f"{f.name} / {tool}: ok=False 但 error 为空（调用方无从"
                        f"判断原因）")

    assert not failures, "变体 smoke 出现 %d 个问题:\n  %s" % (
        len(failures), "\n  ".join(failures[:12]))
    assert checked == len(files) * len(RTL_TOOLS), f"覆盖数异常: {checked}"


def test_index_repo_handles_all_variants_together() -> None:
    """把 20 个变体放进同一个工程目录，`index_repo` 必须全部索引到。

    这是真实使用形态（一个工程里多种写法共存）。多模块文件
    `v14_hier_top.sv` 必须同时列出 `v14_hier_top` 与 `v14_leaf` —— 只列一个
    说明索引器按文件而非按模块聚合。
    """
    print("coverage: index_repo 全变体共存")
    files = _variant_files()
    with tempfile.TemporaryDirectory() as td:
        dst = Path(td) / "proj"
        dst.mkdir()
        for f in files:
            shutil.copy(f, dst / f.name)

        r = call_tool("index_repo", {"project_root": str(dst)})
        assert r["ok"], f"index_repo 失败: {r.get('error')}"
        data = r["data"]
        assert data["total_rtl_files"] >= len(files), data

        mods = data.get("modules") or []
        names = {m["module_name"] if isinstance(m, dict) else m for m in mods}
        # 多模块文件里的两个模块都要在
        assert "v14_hier_top" in names, f"缺 v14_hier_top; got {sorted(names)[:8]}"
        assert "v14_leaf" in names, (
            f"多模块文件的第二个模块必须也被索引; got {sorted(names)[:8]}")

        # 至少覆盖大部分变体的主模块（interface 文件没有 module 是正常的）
        expected = {f.stem for f in files if not f.stem.startswith("v08")}
        missing = expected - names
        assert not missing, f"未索引到的模块: {sorted(missing)}"


def test_variant_library_readme_matches_directory() -> None:
    """README 里列的每个文件必须真实存在，且目录里每个文件都被列出。

    文档漂移是静默的：加/删变体但忘了改 README，下次没人知道哪些是有效夹具。
    这条把它变成硬约束（与仓库其它 docs 门禁同一口径）。
    """
    print("coverage: 变体库 README 与目录一致")
    files = {f.name for f in VARIANTS.glob("*.sv")}
    readme = (VARIANTS / "README.md").read_text(encoding="utf-8")
    missing_in_readme = sorted(n for n in files if n not in readme)
    assert not missing_in_readme, (
        f"这些变体没在 README 里说明: {missing_in_readme}")
    # 反向：README 里提到但文件不存在
    import re
    mentioned = set(re.findall(r"`(v\d+_[a-z0-9_]+\.sv)`", readme))
    ghost = sorted(mentioned - files)
    assert not ghost, f"README 提到但文件不存在: {ghost}"


def test_tool_errors_are_actionable_not_opaque() -> None:
    """工具失败时错误消息必须**可操作**（这是变体库发现的真实缺陷）。

    探测 `v15_func_struct.sv`（`package` + `struct packed`）时发现：三个工具
    （`detect_cdc` / `run_formal` / `run_yosys_lint`）在前端失败时都只回一句

        Yosys exited 1 (front-end error).

    而 Yosys 的 stderr 里其实有精确的行号和原因：

        v15_func_struct.sv:3: ERROR: syntax error, unexpected '{'

    **丢弃它等于让调用方自己去猜**：是 RTL 写法问题？文件损坏？工具版本不匹配？
    实测用户只能看到一句无信息量的 "front-end error"（`run_formal` 甚至只说
    "see log" —— 而调用方拿不到 log）。

    这类缺陷不会让任何断言失败（工具确实正确判定了失败），所以只能靠「消息
    质量」断言来守。修法是三处共用 `parsers.yosys_frontend_error_hint`。
    """
    print("coverage: 错误消息可操作性（含 Yosys stderr 提取）")
    from fpga_toolbox.eda.parsers import yosys_frontend_error_hint

    # --- 辅助函数本身 ---
    assert yosys_frontend_error_hint("") == "", "无错误行时不该编造内容"
    assert yosys_frontend_error_hint("just some log\nno errors here") == ""

    out = yosys_frontend_error_hint(
        "/abs/path/to/f.sv:3: ERROR: syntax error, unexpected '{'")
    assert "f.sv:3" in out, f"必须带行号（且只留 basename）: {out!r}"
    assert "/abs/path" not in out, f"绝对路径应被剥掉: {out!r}"
    assert "syntax error" in out, out
    assert "struct packed" in out, f"syntax error 应附降级提示: {out!r}"

    # 非 syntax error 不该附「写法不被支持」的提示（那是误导）
    other = yosys_frontend_error_hint("x.v:9: ERROR: module `foo' not found")
    assert "module" in other and "struct packed" not in other, (
        f"只有 syntax error 才该建议换写法: {other!r}")

    # 多条错误只取第一条（语法错误会连锁，第一条才是根因）
    multi = yosys_frontend_error_hint(
        "a.sv:3: ERROR: syntax error, unexpected '}'\n"
        "a.sv:9: ERROR: unrelated later error")
    assert "a.sv:3" in multi and "a.sv:9" not in multi, multi

    # --- 端到端：真实变体必须带出确切原因 ---
    if not shutil.which("yosys"):
        # 零 EDA 环境下无法触发前端错误，但辅助函数已单独验证
        print("  (yosys not installed: 端到端部分跳过，辅助函数已验证)")
        return

    target = VARIANTS / "v15_func_struct.sv"
    assert target.is_file(), f"缺少 v15 变体: {target}"
    checked = 0
    for tool in ("detect_cdc", "run_yosys_lint"):
        r = call_tool(tool, {"rtl_file": str(target)})
        if r["ok"]:
            # 该变体在当前 Yosys 版本上居然能解析 —— 不算失败，跳过消息断言
            continue
        checked += 1
        err = r.get("error") or ""
        assert "syntax error" in err, (
            f"{tool}: 错误消息必须包含 Yosys 的确切原因，不能只说 "
            f"'front-end error'; got {err!r}")
        assert "v15_func_struct.sv" in err, (
            f"{tool}: 必须指出是哪个文件出错; got {err!r}")
        assert len(err) > 60, (
            f"{tool}: 错误消息过短，缺少可操作信息; got {err!r}")
    assert checked >= 1, "至少一个工具应在 v15 上前端失败（struct packed 不被支持）"


def main() -> int:
    test_variant_library_is_intact()
    test_variant_library_readme_matches_directory()
    test_every_variant_through_every_rtl_tool()
    test_index_repo_handles_all_variants_together()
    test_tool_errors_are_actionable_not_opaque()
    print("ALL test_rtl_variants.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""真实工程编译上下文（ProjectContext）回归。

## 这批测试守的是什么

工具此前只看"单个 RTL 文件 + 向上爬 2 层目录猜 package"，在**真实大项目**里
系统性失效。下面每条都对应一个已用真实布局实测的卡点：

1. **`.f` filelist 不被支持** —— 真实工程的编译文件列表由 `.f` 给定，含顺序、
   `+incdir+`、`-D`、`-f` 嵌套。靠目录猜必然漏文件。
2. **`-D` 宏不被支持** —— 真实 RTL 用 `` `ifdef SIMULATION `` / `` `ifdef FPGA ``
   切换端口与例化。缺宏时 AST 与真实综合/仿真形态**不一致**：实测同一份 RTL
   在无宏时解析出 `asic_bus`，带 `+define+SIMULATION +define+FPGA` 时解析出
   `sim_debug, fpga_pin` —— **端口列表完全不同**。
3. **`-I` include 顺序不被支持** —— 同名 header 靠顺序裁决。
4. **同名 header 静默覆盖** —— `repo_index.headers` 原本以 basename 为键，
   `ip_a/defs.svh` 与 `ip_b/defs.svh` 只剩一条（实测）。
5. **`closure_is_complete` 不看 header** —— 缺 header / 同名歧义时仍报 True，
   调用方拿"看起来完整"的清单去 copy_sandbox，编译失败却看不出是闭包问题。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import tempfile  # noqa: E402

from fpga_toolbox.project_context import ProjectContext  # noqa: E402
from fpga_toolbox.registry import call_tool  # noqa: E402

# 一份用 `ifdef 切换端口的 RTL —— 真实工程的常态写法
_MACRO_RTL = """module dut (
  input  logic clk,
`ifdef SIMULATION
  output logic [31:0] sim_debug,
`endif
`ifdef FPGA
  output logic [7:0]  fpga_pin,
`else
  output logic [15:0] asic_bus,
`endif
  input  logic [7:0]  din
);
  assign sim_debug = '0;
  assign fpga_pin = '0;
  assign asic_bus = '0;
endmodule
"""


def _port_names(result: dict) -> list:
    m = result["data"]["modules"][0]
    names = [p["port"] for p in (m.get("out_of_scope_ports") or [])]
    if m.get("clock"):
        names.append(m["clock"]["port"])
    return sorted(names)


def test_filelist_parses_all_supported_syntax() -> None:
    """filelist：嵌套 `-f`、glob、`+incdir+`/`-I`、`+define+`/`-D` 全部生效。

    未识别的选项必须进 `unknown_options` **而不是静默丢弃** ——
    「没解析 = 没生效」必须可见，否则调用方以为它生效了。
    """
    print("coverage: ProjectContext filelist 语法")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "rtl" / "inc").mkdir(parents=True)
        (root / "rtl" / "sub").mkdir(parents=True)
        (root / "rtl" / "inc" / "defs.svh").write_text("`define WIDTH 8\n")
        (root / "rtl" / "top.sv").write_text("module top; endmodule\n")
        (root / "rtl" / "sub" / "child.sv").write_text("module child; endmodule\n")
        (root / "sub.f").write_text("rtl/sub/child.sv\n+define+FROM_NESTED=1\n")
        (root / "rtl.f").write_text(
            "# 注释\n"
            "+incdir+rtl/inc\n"
            "+define+SIMULATION\n"
            "+define+WIDTH=32\n"
            "-D VCS_MACRO\n"
            "-I rtl/inc\n"
            "-f sub.f\n"
            "rtl/top.sv\n"
            "rtl/sub/*.sv\n"
            "-sverilog\n")

        ctx = ProjectContext.from_filelist(root / "rtl.f")
        names = sorted(p.name for p in ctx.rtl_files)
        assert names == ["child.sv", "top.sv"], f"glob + 嵌套 -f 都要展开; got {names}"
        # 宏：3 种写法 + 嵌套 filelist 里的
        assert "SIMULATION" in ctx.defines, ctx.defines
        assert "WIDTH=32" in ctx.defines, ctx.defines
        assert "VCS_MACRO" in ctx.defines, f"-D 风格; got {ctx.defines}"
        assert "FROM_NESTED=1" in ctx.defines, f"嵌套 filelist 的宏; got {ctx.defines}"
        # include 目录去重但保序
        assert [d.name for d in ctx.include_dirs] == ["inc"], ctx.include_dirs
        # 未识别选项**必须保留**
        assert "-sverilog" in ctx.unknown_options, (
            f"未识别选项不能静默丢弃; got {ctx.unknown_options}")


def test_filelist_circular_reference_does_not_hang() -> None:
    """循环 filelist 引用必须被检测并告警，不能死循环。"""
    print("coverage: ProjectContext 循环 filelist")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "a.f").write_text("-f b.f\n")
        (root / "b.f").write_text("-f a.f\n")
        ctx = ProjectContext.from_filelist(root / "a.f")
        assert any("circular" in w for w in ctx.warnings), ctx.warnings


def test_filelist_missing_returns_none_and_warning() -> None:
    """filelist 不存在时容错版返回 (None, warnings)，不抛异常。"""
    print("coverage: ProjectContext 缺失 filelist")
    ctx, warns = ProjectContext.try_from_filelist("/nonexistent/x.f")
    assert ctx is None, ctx
    assert warns and "not found" in warns[0].lower(), warns
    # 空值也不炸
    ctx2, warns2 = ProjectContext.try_from_filelist(None)
    assert ctx2 is None and warns2 == []


def test_macro_defines_change_parsed_ports() -> None:
    """**`-D` 宏必须真实改变 AST 解析结果**（这批修复的核心价值）。

    `ifdef 会改变端口列表，缺宏等于在解析**另一份设计**：

    ```
    无宏              -> asic_bus（`else 分支）
    +SIMULATION +FPGA -> sim_debug, fpga_pin（`ifdef 分支）
    ```
    """
    print("coverage: `-D` 宏改变 AST 端口")
    import shutil as _shutil

    if not _shutil.which("slang"):
        # **builtin 解析器不展开 `ifdef**（它是轻量结构化解析器，不做预处理）。
        # 无 slang 时本次断言不成立 —— 但**不能静默跳过**，否则「宏支持」
        # 在 CI 的一半节点上从未被验证过。改为直接验证**参数真的传给了后端**：
        # ProjectContext 解析出的宏必须是 slang 的 -D 参数来源。
        print("  (no slang: 验证 ProjectContext 侧的宏解析，而非 AST 效果)")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "dut.sv").write_text(_MACRO_RTL, encoding="utf-8")
            (root / "rtl.f").write_text(
                "+define+SIMULATION\n+define+FPGA\ndut.sv\n", encoding="utf-8")
            ctx = ProjectContext.from_filelist(root / "rtl.f")
            assert ctx.defines == ["SIMULATION", "FPGA"], ctx.defines
            assert ctx.compile_args()[:4] == ["-D", "SIMULATION", "-D", "FPGA"], (
                f"宏必须转成 -D 传给 slang; got {ctx.compile_args()}")
        return

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "dut.sv").write_text(_MACRO_RTL, encoding="utf-8")
        (root / "rtl.f").write_text(
            "+define+SIMULATION\n+define+FPGA\ndut.sv\n", encoding="utf-8")

        no_macro = call_tool("extract_interfaces", {"rtl_file": str(root / "dut.sv")})
        assert no_macro["ok"], no_macro.get("error")
        base_ports = _port_names(no_macro)
        assert "asic_bus" in base_ports, f"无宏时应走 `else 分支; got {base_ports}"

        with_macro = call_tool("extract_interfaces", {
            "rtl_file": str(root / "dut.sv"), "filelist": str(root / "rtl.f")})
        assert with_macro["ok"], with_macro.get("error")
        macro_ports = _port_names(with_macro)
        assert "sim_debug" in macro_ports, (
            f"+define+SIMULATION 未生效（`ifdef 分支未展开）; got {macro_ports}")
        assert "fpga_pin" in macro_ports, (
            f"+define+FPGA 未生效; got {macro_ports}")
        assert "asic_bus" not in macro_ports, (
            f"FPGA 已定义，`else 分支不该出现; got {macro_ports}")
        assert macro_ports != base_ports, "宏必须真实改变端口的集合"

        # 生效的上下文必须**回显**给调用方（否则"我传了 filelist"是信仰）
        ctx_summary = with_macro["data"].get("project_context") or {}
        assert ctx_summary.get("defines") == ["SIMULATION", "FPGA"], ctx_summary


def test_duplicate_header_basenames_are_all_indexed() -> None:
    """同名 header 不能被静默覆盖（真实大项目多子 IP 目录的常态）。

    旧实现 `headers = {p.name: relpath}`，`ip_a/defs.svh` 与 `ip_b/defs.svh`
    只剩后一条 —— `ip_a` 的定义在索引里彻底消失（实测）。
    """
    print("coverage: 同名 header 全部索引")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for sub, width in (("ip_a", "8"), ("ip_b", "16")):
            (root / sub).mkdir()
            (root / sub / "defs.svh").write_text(f"`define WIDTH {width}\n")
        r = call_tool("index_repo", {"project_root": str(root)})
        assert r["ok"], r.get("error")
        hdrs = r["data"]["headers"]
        assert "ip_a/defs.svh" in hdrs, f"ip_a 的定义被覆盖了; got {sorted(hdrs)}"
        assert "ip_b/defs.svh" in hdrs, f"ip_b 的定义被覆盖了; got {sorted(hdrs)}"
        # 便利索引：一个 basename -> 多个相对路径
        bn = r["data"].get("header_basenames") or {}
        assert sorted(bn.get("defs.svh") or []) == ["ip_a/defs.svh", "ip_b/defs.svh"], bn


def test_ambiguous_include_is_reported_not_guessed() -> None:
    """`include "defs.svh" 有多个候选时必须报 W118 **而不是猜一个**。

    猜一个会让闭包带上**错的** header（编译能过但宏值不同）—— 比缺失更危险。
    同时 `closure_is_complete` 必须为 False：旧实现只看未解析实例化，
    有歧义时仍报 True（自相矛盾）。
    """
    print("coverage: 同名 include 歧义报 W118")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for sub, width in (("ip_a", "8"), ("ip_b", "16")):
            (root / sub).mkdir()
            (root / sub / "defs.svh").write_text(f"`define WIDTH {width}\n")
        (root / "top.sv").write_text(
            '`include "defs.svh"\nmodule top(input logic clk); endmodule\n',
            encoding="utf-8")

        r = call_tool("resolve_deps", {"target_module": "top",
                                       "project_root": str(root)})
        codes = {d["code"] for d in (r.get("diagnostics") or [])}
        assert r["ok"], r.get("error")
        assert "W118" in codes, f"同名歧义必须报 W118; got {codes}"
        msg = next(d["message"] for d in r["diagnostics"] if d["code"] == "W118")
        assert "ip_a/defs.svh" in msg and "ip_b/defs.svh" in msg, (
            f"必须列出全部候选让调用方能裁决; got {msg!r}")
        assert r["data"]["closure_is_complete"] is False, (
            "有歧义 = 闭包不完整；旧实现只看未解析实例化，会错报 True")


def test_incomplete_closure_explains_which_reason() -> None:
    """`closure_is_complete=False` 必须能分辨**原因**，不能只给一个布尔。

    ## 为什么布尔不够

    `False` 有两种完全不同的成因，对调用方的行动也完全不同：

    | 成因 | 该做什么 |
    |---|---|
    | 缺模块（vendor IP / 加密 IP / 未克隆子模块） | 生成黑盒 stub、或挂载厂商仿真库 |
    | 缺口文件（`include 找不到 / 同名歧义） | 修 include 路径、补 `-I` 顺序、或写完整相对路径消歧义 |

    旧实现只给 `closure_is_complete=False`，调用方（尤其 LLM）只能靠解析诊断码
    （W101/W102/W118）反推 —— 猜错方向的代价是折腾一轮才发现"原来不是这个
    问题"。这与 213/215 修的是同一类缺陷：**同一个值承载两种原因**。

    修法：新增 `closure_incomplete_reasons` 列表，取值
    `missing_include` / `unresolved_instantiation`，两者可同时出现。
    """
    print("coverage: 闭包不完整时给出结构化原因")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "rtl").mkdir()

        # 情形 1：只缺模块
        (root / "rtl" / "only_vendor.sv").write_text(
            "module only_vendor(input logic clk);\n"
            "  vendor_mystery u_v(.clk(clk));\n"
            "endmodule\n", encoding="utf-8")
        r1 = call_tool("resolve_deps", {"target_module": "only_vendor",
                                        "project_root": str(root)})
        assert r1["ok"], r1.get("error")
        d1 = r1["data"]
        # **本子项依赖 slang CST 识别未知例化**。无 slang 时 token 启发式按设计
        # 不报未知模块（`test_compile_context.py` 的
        # `test_heuristic_fallback_still_works_without_slang` 明确断言
        # `unresolved_instantiations` 为空 —— 宁可漏报也不误报 106 条噪声）。
        # 所以情形 1 的断言只在有 slang 时成立；无 slang 时改验证「不误报」。
        import shutil as _shutil
        if not _shutil.which("slang"):
            print("  (no slang: 缺模块检测依赖 CST，验证不误报 closure=False)")
            assert d1["closure_is_complete"] is True, d1["closure_is_complete"]
            assert not (d1.get("closure_incomplete_reasons") or []), d1
        else:
            assert d1["closure_is_complete"] is False, d1["closure_is_complete"]
            assert d1.get("closure_incomplete_reasons") == ["unresolved_instantiation"], (
                f"缺模块必须明确标成 unresolved_instantiation: "
                f"{d1.get('closure_incomplete_reasons')}")

        # 情形 2：只缺口文件
        (root / "rtl" / "need_header.sv").write_text(
            '`include "nope_missing.svh"\n'
            "module need_header(input logic clk); endmodule\n",
            encoding="utf-8")
        r2 = call_tool("resolve_deps", {"target_module": "need_header",
                                        "project_root": str(root)})
        assert r2["ok"], r2.get("error")
        d2 = r2["data"]
        assert d2["closure_is_complete"] is False
        assert d2.get("closure_incomplete_reasons") == ["missing_include"], (
            f"缺口文件必须明确标成 missing_include: "
            f"{d2.get('closure_incomplete_reasons')}")

        # 情形 3：两者都有 -> 两条原因都在
        (root / "rtl" / "both.sv").write_text(
            '`include "nope_missing.svh"\n'
            "module both(input logic clk);\n"
            "  vendor_mystery u_v(.clk(clk));\n"
            "endmodule\n", encoding="utf-8")
        r3 = call_tool("resolve_deps", {"target_module": "both",
                                        "project_root": str(root)})
        d3 = r3["data"]
        if not _shutil.which("slang"):
            # 无 slang 时 `unresolved_instantiation` 检测不到（依赖 CST，见情形 1），
            # 只剩 missing_include 一条。
            assert sorted(d3.get("closure_incomplete_reasons") or []) == \
                ["missing_include"], d3
        else:
            assert sorted(d3.get("closure_incomplete_reasons") or []) == \
                ["missing_include", "unresolved_instantiation"], d3

        # 情形 4：完整闭包 -> 空列表（防误报）
        (root / "rtl" / "ok_mod.sv").write_text(
            "module ok_mod(input logic clk); endmodule\n", encoding="utf-8")
        r4 = call_tool("resolve_deps", {"target_module": "ok_mod",
                                        "project_root": str(root)})
        d4 = r4["data"]
        assert d4["closure_is_complete"] is True, d4
        assert d4.get("closure_incomplete_reasons") == [], (
            f"完整闭包不该有原因条目（防误报）: "
            f"{d4.get('closure_incomplete_reasons')}")


def test_unambiguous_include_path_resolves_cleanly() -> None:
    """带完整相对路径的 include 必须唯一解析、零告警（防过度报警）。"""
    print("coverage: 明确 include 路径零告警")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for sub, width in (("ip_a", "8"), ("ip_b", "16")):
            (root / sub).mkdir()
            (root / sub / "defs.svh").write_text(f"`define WIDTH {width}\n")
        (root / "top.sv").write_text(
            '`include "ip_a/defs.svh"\nmodule top(input logic clk); endmodule\n',
            encoding="utf-8")
        r = call_tool("resolve_deps", {"target_module": "top",
                                       "project_root": str(root)})
        assert r["ok"], r.get("error")
        codes = {d["code"] for d in (r.get("diagnostics") or [])}
        assert "W118" not in codes, f"明确的路径不该报歧义; got {codes}"
        assert r["data"]["closure_is_complete"] is True, r["data"]
        assert "ip_a/defs.svh" in (r["data"].get("header_files") or []), (
            f"闭包必须带上被引用的 header; got {r['data'].get('header_files')}")


def test_context_convenience_api() -> None:
    """ProjectContext 的其余公开 API 必须可用（Layer 4 覆盖率 + 真实接线需要）。

    `from_rtl_files` 服务于 `staged_rtl_files` 这类"调用方已有文件列表"的场景；
    `compile_args` / `verilator_args` 是各后端真正消费的形式 —— 两家模拟器的
    宏语法**不同**（slang/iverilog 用 `-D`，Verilator 用 `+define+`），
    转错会让宏静默不生效，所以两者的输出都要有断言。

    `include_dirs` 的顺序必须保持：同名 header 靠 `-I` 顺序裁决，重排会让
    `ip_a/defs.svh` 与 `ip_b/defs.svh` 谁生效发生变化 —— 这是静默的行为改变。
    """
    print("coverage: ProjectContext 便捷 API")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "a.sv").write_text("module a; endmodule\n")
        (root / "b.sv").write_text("module b; endmodule\n")
        inc1 = root / "inc1"
        inc2 = root / "inc2"
        inc1.mkdir()
        inc2.mkdir()

        # from_rtl_files：显式列表（存在性过滤 + 告警）
        ctx = ProjectContext.from_rtl_files(
            [str(root / "a.sv"), str(root / "b.sv"), str(root / "missing.sv")])
        assert [p.name for p in ctx.rtl_files] == ["a.sv", "b.sv"], ctx.rtl_files
        assert any("missing.sv" in w for w in ctx.warnings), ctx.warnings
        assert not ctx.is_empty(), "有文件时不该是 empty"

        # 空上下文
        empty = ProjectContext()
        assert empty.is_empty(), "什么都没有时 is_empty 必须 True"
        assert ProjectContext.from_rtl_files([]).is_empty()

        # compile_args / verilator_args：两家宏语法不同，顺序保持
        ctx2 = ProjectContext()
        ctx2.defines = ["SIMULATION", "WIDTH=32"]
        ctx2.include_dirs = [inc1, inc2]
        assert ctx2.compile_args() == [
            "-D", "SIMULATION", "-D", "WIDTH=32",
            "-I", str(inc1), "-I", str(inc2)], ctx2.compile_args()
        assert ctx2.verilator_args() == [
            "+define+SIMULATION", "+define+WIDTH=32",
            f"+incdir+{inc1}", f"+incdir+{inc2}"], ctx2.verilator_args()

        # rtl_file_strs 与 summary 一致
        ctx3 = ProjectContext.from_rtl_files([str(root / "a.sv")])
        assert ctx3.rtl_file_strs() == [str((root / "a.sv").resolve())], ctx3.rtl_file_strs()
        summ = ctx3.summary()
        assert summ["rtl_file_count"] == 1, summ
        assert summ["defines"] == [], summ


def test_include_dir_order_is_preserved() -> None:
    """filelist 里 `-I` 的**出现顺序**必须原样保留（决定同名 header 谁生效）。

    这是「宁可显式失败也不静默改语义」的另一面：顺序本身是有含义的输入，
    工具不该自作聪明重排。
    """
    print("coverage: ProjectContext include 顺序")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "z_inc").mkdir()
        (root / "a_inc").mkdir()
        # filelist 里先 z 后 a（故意与字母序相反）
        (root / "rtl.f").write_text("+incdir+z_inc\n+incdir+a_inc\n", encoding="utf-8")
        ctx = ProjectContext.from_filelist(root / "rtl.f")
        names = [d.name for d in ctx.include_dirs]
        assert names == ["z_inc", "a_inc"], (
            f"include 顺序必须与 filelist 一致（不要排序）; got {names}")
        args = ctx.compile_args()
        # -I 出现顺序也要跟着走
        incs = [args[i + 1] for i, a in enumerate(args) if a == "-I"]
        assert [Path(x).name for x in incs] == ["z_inc", "a_inc"], incs


def main() -> int:
    test_filelist_parses_all_supported_syntax()
    test_filelist_circular_reference_does_not_hang()
    test_filelist_missing_returns_none_and_warning()
    test_macro_defines_change_parsed_ports()
    test_duplicate_header_basenames_are_all_indexed()
    test_ambiguous_include_is_reported_not_guessed()
    print("== test_incomplete_closure_explains_which_reason ==")
    test_incomplete_closure_explains_which_reason()
    print("== test_unambiguous_include_path_resolves_cleanly ==")
    test_unambiguous_include_path_resolves_cleanly()
    test_context_convenience_api()
    test_include_dir_order_is_preserved()
    print("ALL test_project_context.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

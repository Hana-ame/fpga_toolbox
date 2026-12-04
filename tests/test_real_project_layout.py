"""真实工程目录布局下的依赖闭包与编译脚本（审计第 2 条）。

## 为什么单独一份

多文件依赖闭包此前已有实现（changelog 169），但是按"所有文件平铺在一个
目录里"的模型验证的。真实 FPGA 工程**几乎从不这样组织**：

    proj/                     <- 真正的工程根
      rtl/apb_wrap.sv         <- 用户传进来的 rtl_file（DUT）
      rtl/mid_ctrl.sv         <- DUT 例化的子模块
      rtl/leaf_mem.sv         <- 子模块的子模块（三层链）
      inc/defs.svh            <- 被 `include "defs.svh"`（**裸 basename**）
      inc/base.svh            <- header 之间互相 include
      pkg/cfg_pkg.sv          <- package
      top.f                   <- filelist：宏 / incdir / 文件顺序

按平铺模型写出来的实现，放到这个布局上会暴露三个互不相同的真实缺陷
（本文件逐条守住）：

1. **`project_root` 取错**：orchestrator 把 DUT 的 `parent`（即 `rtl/`）
   当工程根，于是索引看不到兄弟目录 `inc/` 和 `pkg/` —— 头文件全部
   `W101 not found`、`closure_is_complete` 变成 `False`（**误报**）。
   实测同一个仓库：project_root 给 `proj/` 是 `complete=True`，给 `rtl/`
   就 `False` 且 `all_files` 只剩 3 个 `.sv`。

2. **相对路径被拼错**：`resolve_deps` 返回的是相对 `project_root` 的路径
   （`rtl/apb_wrap.sv`）。若 orchestrator 仍用 `rp.parent`（=`rtl/`）去
   绝对化，会得到 `proj/rtl/rtl/apb_wrap.sv` —— 三重路径，编译报
   `Cannot find file`。

3. **缺 `+incdir+` / `-I`**：头文件不能当编译单元传（`.svh` 里没有 module，
   iverilog 报 `No top level modules`），必须加成 include 搜索路径。而 DUT
   里写的是 `` `include "defs.svh" ``（裸 basename），没有 `-I inc` 时
   实测报 `/proj/rtl/leaf_mem.sv:2: Include file defs.svh not found`。

这三条都不是"边界情况"——它们在这个布局上是**必然发生**的，而该布局是
Xilinx/Intel/开源项目的默认习惯。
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
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fpga_toolbox.emitters.orchestrator import _guess_project_root  # noqa: E402
from fpga_toolbox.registry import call_tool  # noqa: E402

#: 三层依赖链的叶子：include 一个**裸 basename** 的 header（真实习惯写法）。
_LEAF = """`include "defs.svh"
module leaf_mem #(parameter int W = `FTB_DATA_W) (
  input logic clk, rst_n,
  input logic we,
  input logic [`FTB_ADDR_W-1:0] addr,
  input logic [W-1:0] wdata,
  output logic [W-1:0] rdata
);
  logic [W-1:0] mem [0:4095];
  always_ff @(posedge clk) if (we) mem[addr] <= wdata;
  assign rdata = mem[addr];
endmodule
"""

#: 中间层：例化叶子。
_MID = """`include "defs.svh"
module mid_ctrl (
  input logic clk, rst_n,
  input logic req, wr,
  input logic [`FTB_ADDR_W-1:0] addr,
  input logic [`FTB_DATA_W-1:0] wdata,
  output logic [`FTB_DATA_W-1:0] rdata,
  output logic ack
);
  logic we;
  logic [`FTB_DATA_W-1:0] mem_rdata;
  assign we = req & wr;
  leaf_mem u_mem(.clk(clk), .rst_n(rst_n), .we(we), .addr(addr),
                 .wdata(wdata), .rdata(mem_rdata));
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin rdata <= '0; ack <= 1'b0; end
    else begin rdata <= mem_rdata; ack <= req; end
endmodule
"""

#: 顶层：APB 从机，例化中间层。同时 include 两个 header（其中一个再 include
#: 另一个是真实习惯，这里保持平铺以聚焦本文件关心的三个缺陷）。
_TOP = """`include "defs.svh"
module apb_wrap (
  input  logic        pclk,
  input  logic        presetn,
  input  logic        psel, penable, pwrite,
  input  logic [11:0] paddr,
  input  logic [31:0] pwdata,
  input  logic [3:0]  pstrb,
  output logic [31:0] prdata,
  output logic        pready,
  output logic        pslverr
);
  logic ack;
  logic [31:0] rdata;
  mid_ctrl u_ctrl(.clk(pclk), .rst_n(presetn),
                  .req(psel & penable), .wr(pwrite),
                  .addr(paddr[11:0]), .wdata(pwdata), .rdata(rdata), .ack(ack));
  assign prdata = rdata;
  assign pready = ack;
  assign pslverr = 1'b0;
endmodule
"""

_DEFS_SVH = "`define FTB_DATA_W 32\n`define FTB_ADDR_W 12\n"
_BASE_SVH = "`define FTB_TIMEOUT 64\n"

_CFG_PKG = """package cfg_pkg;
  localparam int AW = 12;
  localparam int DW = 32;
endpackage
"""


def _build_tree(td: Path) -> Path:
    """建一个真实工程的目录布局：rtl/ + inc/ + pkg/ 并列 + filelist。"""
    root = td / "proj"
    (root / "rtl").mkdir(parents=True)
    (root / "inc").mkdir()
    (root / "pkg").mkdir()
    (root / "rtl" / "leaf_mem.sv").write_text(_LEAF, encoding="utf-8")
    (root / "rtl" / "mid_ctrl.sv").write_text(_MID, encoding="utf-8")
    (root / "rtl" / "apb_wrap.sv").write_text(_TOP, encoding="utf-8")
    (root / "inc" / "defs.svh").write_text(_DEFS_SVH, encoding="utf-8")
    (root / "inc" / "base.svh").write_text(_BASE_SVH, encoding="utf-8")
    (root / "pkg" / "cfg_pkg.sv").write_text(_CFG_PKG, encoding="utf-8")
    (root / "top.f").write_text(
        "+define+FTB_DATA_W=32\n+define+FTB_ADDR_W=12\n"
        "+incdir+inc\n"
        "rtl/apb_wrap.sv\nrtl/mid_ctrl.sv\nrtl/leaf_mem.sv\n"
        "pkg/cfg_pkg.sv\n", encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# 1. 工程根探测：不能取 DUT 的 parent
# ---------------------------------------------------------------------------
def test_project_root_is_guessed_not_taken_from_dut_parent() -> None:
    """`rtl/` 与 `inc/` 并列时，工程根必须是 `proj/` 而不是 `rtl/`。

    这是缺陷 1 的直接判据。把 `rtl/apb_wrap.sv` 的 parent 当工程根，索引
    就看不到兄弟目录 `inc/`：头文件全部 `W101 not found`，
    `closure_is_complete` 误报 `False`。
    """
    with tempfile.TemporaryDirectory() as td:
        root = _build_tree(Path(td))
        dut = root / "rtl" / "apb_wrap.sv"
        guessed = _guess_project_root(dut)
        assert guessed == root.resolve(), (
            f"工程根应探测为 {root}，实际 {guessed}（取 DUT 的 parent 会让 "
            f"inc/ 不可见）")

        # 用探测出来的根跑闭包：必须完整且能看到头文件
        r = call_tool("resolve_deps", {
            "target_module": "apb_wrap", "project_root": str(guessed)})
        assert r["ok"], r.get("error")
        d = r["data"]
        assert d["closure_is_complete"] is True, (
            f"闭包应完整: unresolved={d.get('unresolved_instantiations')}")
        hdrs = [Path(h).name for h in (d.get("header_files") or [])]
        assert "defs.svh" in hdrs, f"头文件必须被找到: {hdrs}"

        # 反证：把 parent（rtl/）当根就会误报不完整 —— 这条断言守住"为什么"
        # 要探测，防止有人把 _guess_project_root 改回 rp.parent。
        r_bad = call_tool("resolve_deps", {
            "target_module": "apb_wrap",
            "project_root": str(root / "rtl")})
        assert r_bad["ok"], r_bad.get("error")
        assert r_bad["data"]["closure_is_complete"] is False, (
            "把 rtl/ 当工程根时头文件必然找不到（这正是要修的场景）")

        # **接线断言**：上面只证明了 `_guess_project_root` 本身对。还必须证明
        # `emit_testbench` **真的用了**它 —— 否则把 orchestration 里的调用改回
        # `rp.parent`，函数测试依然全绿（实测过：只注入这一步时本条测试不会红，
        # 只有后面的 incdir 断言碰巧红了）。测试必须测接线，不只是测函数。
        r_emit = call_tool("emit_testbench", {
            "rtl_file": str(dut), "out_dir": str(Path(td) / "out_probe"),
            "protocol": "apb", "backend": "iverilog"})
        assert r_emit["ok"], r_emit.get("error")
        _w = " ".join(str(x) for x in (r_emit["data"].get("warnings") or []))
        assert "INCOMPLETE" not in _w, (
            f"emit_testbench 内部必须用探测出的工程根，否则会误报闭包不完整 "
            f"（说明 orchestration 里还在用 rp.parent）: {_w}")


# ---------------------------------------------------------------------------
# 2. 三层依赖链必须完整进闭包
# ---------------------------------------------------------------------------
def test_three_level_dependency_chain_is_complete() -> None:
    """apb_wrap -> mid_ctrl -> leaf_mem 三层链必须全部进闭包。

    只解析一层就停会让生成的脚本缺子模块，编译报
    `Cannot find file containing module 'leaf_mem'`。
    """
    with tempfile.TemporaryDirectory() as td:
        root = _build_tree(Path(td))
        r = call_tool("resolve_deps", {
            "target_module": "apb_wrap", "project_root": str(root)})
        assert r["ok"], r.get("error")
        d = r["data"]
        closure = set(d.get("dependency_closure") or [])
        assert {"apb_wrap", "mid_ctrl", "leaf_mem"} <= closure, closure
        files = {Path(f).name for f in (d.get("all_files") or [])}
        for expect in ("apb_wrap.sv", "mid_ctrl.sv", "leaf_mem.sv"):
            assert expect in files, f"{expect} 必须在 all_files 里: {files}"


# ---------------------------------------------------------------------------
# 3. 生成的脚本必须带 include 搜索路径
# ---------------------------------------------------------------------------
def test_generated_script_passes_include_dir() -> None:
    """生成的脚本必须带 `-I <inc>`（iverilog）/ `+incdir+`（verilator）。

    DUT 里写的是 `` `include "defs.svh" ``（裸 basename），没有搜索路径时
    实测报 `/proj/rtl/leaf_mem.sv:2: Include file defs.svh not found`。
    头文件也**不能**被当编译单元传（`.svh` 里没有 module，iverilog 会报
    `No top level modules`）。
    """
    with tempfile.TemporaryDirectory() as td:
        root = _build_tree(Path(td))
        dut = root / "rtl" / "apb_wrap.sv"
        r = call_tool("emit_testbench", {
            "rtl_file": str(dut), "out_dir": str(Path(td) / "out"),
            "protocol": "apb", "backend": "iverilog"})
        assert r["ok"], r.get("error")
        script = Path(r["data"]["artifacts"]["sim_script"]).read_text(encoding="utf-8")
        assert "-I" in script, (
            f"iverilog 脚本必须带 include 搜索路径（否则裸 basename 的 "
            f"`include 找不到）: {script}")
        assert "inc" in script, script
        # 头文件不能作为编译单元出现在编译行里
        for line in script.splitlines():
            if "run_one apb" in line:
                # 编译行允许出现 -I 后面跟的 inc 目录，但不能有 .svh 文件
                assert ".svh" not in line, (
                    f"头文件被当成编译单元传了（iverilog 会报 No top level "
                    f"modules）: {line}")


# ---------------------------------------------------------------------------
# 4. 相对路径必须被正确绝对化（不能三重拼接）
# ---------------------------------------------------------------------------
def test_paths_are_not_triple_concatenated() -> None:
    """`resolve_deps` 返回相对工程根的路径，绝对化时基准必须是工程根。

    若基准用 DUT 的 parent（`rtl/`），会得到 `proj/rtl/rtl/apb_wrap.sv`
    —— 实测踩过，编译报 `Cannot find file`。
    """
    with tempfile.TemporaryDirectory() as td:
        root = _build_tree(Path(td))
        dut = root / "rtl" / "apb_wrap.sv"
        r = call_tool("emit_testbench", {
            "rtl_file": str(dut), "out_dir": str(Path(td) / "out"),
            "protocol": "apb", "backend": "iverilog"})
        assert r["ok"], r.get("error")
        script = Path(r["data"]["artifacts"]["sim_script"]).read_text(encoding="utf-8")
        # 三重拼接的典型症状：`rtl/rtl/`
        assert "rtl/rtl/" not in script.replace("\\\\", "/"), (
            f"路径被三重拼接（基准取错）: {script}")
        assert "inc/inc/" not in script.replace("\\\\", "/"), script


# ---------------------------------------------------------------------------
# 5. 误报的 INCOMPLETE 必须消失
# ---------------------------------------------------------------------------
def test_no_false_incomplete_warning_on_real_layout() -> None:
    """真实布局下不得报 `closure is INCOMPLETE`。

    同一个仓库，工程根取对时 `closure_is_complete=True`，取错时 `False`。
    若 orchestrator 用的是错的根，它会把这个**误报**塞进 warnings，用户会
    被引向"去查缺了哪个文件"，而实际什么都不缺。
    """
    with tempfile.TemporaryDirectory() as td:
        root = _build_tree(Path(td))
        dut = root / "rtl" / "apb_wrap.sv"
        r = call_tool("emit_testbench", {
            "rtl_file": str(dut), "out_dir": str(Path(td) / "out"),
            "protocol": "apb", "backend": "iverilog"})
        assert r["ok"], r.get("error")
        warns = " ".join(str(w) for w in (r["data"].get("warnings") or []))
        assert "INCOMPLETE" not in warns, (
            f"闭包其实是完整的，不该报 INCOMPLETE（误报会误导用户）: {warns}")


# ---------------------------------------------------------------------------
# 6. filelist 的宏 / incdir 必须进脚本
# ---------------------------------------------------------------------------
def test_filelist_macros_and_incdirs_reach_script() -> None:
    """filelist 里的 `+define+` / `+incdir+` 必须落到编译命令行。

    真实工程的编译上下文（宏、include 顺序）几乎只存在于 `.f` 文件里。
    丢了宏，RTL 里 `ifdef 掉的分支会走错；丢了 incdir，header 找不到。
    """
    with tempfile.TemporaryDirectory() as td:
        root = _build_tree(Path(td))
        dut = root / "rtl" / "apb_wrap.sv"
        r = call_tool("emit_testbench", {
            "rtl_file": str(dut), "out_dir": str(Path(td) / "out"),
            "protocol": "apb", "backend": "iverilog",
            "filelist": str(root / "top.f")})
        assert r["ok"], r.get("error")
        script = Path(r["data"]["artifacts"]["sim_script"]).read_text(encoding="utf-8")
        # iverilog 只认 -D；+define+ 必须被转换（否则宏静默不生效）
        assert "-D" in script, f"filelist 的宏没进脚本: {script}"
        assert "FTB_DATA_W" in script, script
        assert "FTB_ADDR_W" in script, script


# ---------------------------------------------------------------------------
# 6b. shell 注入：filelist 的宏值不能被执行
# ---------------------------------------------------------------------------
def test_filelist_define_cannot_inject_shell_commands() -> None:
    """`.f` 里的 `+define+` 必须被**引号包住**，不能当 shell 代码执行。

    ## 这是可执行的注入，不是理论风险

    `_def_flags` 原本是 `" ".join(f"-D{d}" for d in defines)` —— **没有引号**，
    而 define 值来自 filelist（可控输入）。实测：

        +define+EVIL=$(touch /tmp/PWNED)

    生成 `-DEVIL=$(touch /tmp/PWNED)` 后被 bash 求值，**真的创建了文件**。
    同一份脚本里 `inc_dirs` 和文件列表都加了引号，只有 `-D` 漏了 —— 这种
    "部分加引号"最容易在 review 中被忽略。

    修法：整个 flag 用双引号包住并转义 `$` / 反引号 / 双引号，生成
    `-D"NAME=VALUE"`（对 iverilog/verilator 与 `-DNAME=VALUE` 等价）。
    """
    marker = "FTB_INJECTED_MARKER"
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rtl = root / "rtl"
        rtl.mkdir()
        (rtl / "d.sv").write_text(
            "module d(input logic clk, input logic rst_n, output logic q);\n"
            "  assign q = clk;\nendmodule\n", encoding="utf-8")
        (root / "inc").mkdir()
        (root / "x.f").write_text(
            f"+define+EVIL=$(touch {root / marker})\n"
            f"+incdir+{root / 'inc'}\n{rtl / 'd.sv'}\n", encoding="utf-8")

        from fpga_toolbox.emitters.multi_port import tool_emit_harness
        r = tool_emit_harness(rtl_file=str(rtl / "d.sv"),
                              out_dir=str(root / "out"),
                              filelist=str(root / "x.f"), include_deps=False)
        assert r["ok"], r.get("error")
        script = Path(r["data"]["artifacts"]["sim_script"]).read_text(encoding="utf-8")

        # 静态：define flag 必须带引号
        for line in script.splitlines():
            if "-D" in line:
                assert '-D"' in line, (
                    f"define flag must be quoted or bash evaluates it: {line}")

        # 动态：**真的跑一遍**，确认命令替换没有执行
        subprocess.run(["bash", str(r["data"]["artifacts"]["sim_script"])],
                       capture_output=True, text=True, timeout=180)
        assert not (root / marker).exists(), (
            "shell injection executed: the filelist define was evaluated by bash")

    # 副作用：正常的不会含特殊字符的 define 仍必须生效
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rtl = root / "rtl"
        rtl.mkdir()
        (rtl / "d.sv").write_text(
            "`ifdef WIDE\n`define DW 31:0\n`else\n`define DW 15:0\n`endif\n"
            "module d(input logic clk, input logic [`DW] q);\nendmodule\n",
            encoding="utf-8")
        (root / "inc").mkdir()
        (root / "w.f").write_text(
            f"+define+WIDE\n+incdir+{root / 'inc'}\n{rtl / 'd.sv'}\n",
            encoding="utf-8")
        from fpga_toolbox.emitters.multi_port import tool_emit_harness
        r = tool_emit_harness(rtl_file=str(rtl / "d.sv"),
                              out_dir=str(root / "out"),
                              filelist=str(root / "w.f"), include_deps=False)
        assert r["ok"], r.get("error")
        sv = Path(r["data"]["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        assert "logic [31:0] h_q" in sv, (
            "quoting the define flag must not break normal macro propagation")


# ---------------------------------------------------------------------------
# 6c. iverilog 与 verilator 的 -I 语法不同
# ---------------------------------------------------------------------------
def test_include_flags_match_the_selected_backend() -> None:
    """两个后端的 `-I` 写法不同，生成脚本必须分别处理。

    * iverilog : `-I "dir"`（分离参数，引号包路径）
    * verilator: `-I<dir>`（**紧贴**，不允空格）

    verilator 用分离写法会把目录当成**输入源文件**，报

        %Error: Cannot find file containing module: /proj/inc

    这个错误说"找不到包含模块的文件 /proj/inc"，看起来像 include 路径配错，
    实际是 `-I` 写法不对 —— 症状与根因之间没有提示。

    实测确认这是长期存在的缺陷（不是本轮引入）：同一份 filelist，
    iverilog 通路正常、verilator 通路必红。
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rtl = root / "rtl"
        rtl.mkdir()
        (root / "inc").mkdir()
        (root / "inc" / "defs.svh").write_text("`define DW 31:0\n", encoding="utf-8")
        (rtl / "d.sv").write_text(
            '`include "defs.svh"\n'
            "module d(input logic clk, input logic rst_n,\n"
            "         input logic [`DW] a, output logic [`DW] y);\n"
            "  assign y = a;\nendmodule\n", encoding="utf-8")
        (root / "p.f").write_text(
            f"+define+WIDE=1\n+incdir+{root / 'inc'}\n{rtl / 'd.sv'}\n",
            encoding="utf-8")

        from fpga_toolbox.emitters.multi_port import tool_emit_harness
        scripts = {}
        for backend in ("iverilog", "verilator"):
            r = tool_emit_harness(rtl_file=str(rtl / "d.sv"),
                                  out_dir=str(root / f"out_{backend}"),
                                  filelist=str(root / "p.f"),
                                  backend=backend, include_deps=False)
            assert r["ok"], r.get("error")
            scripts[backend] = Path(
                r["data"]["artifacts"]["sim_script"]).read_text(encoding="utf-8")

        # 静态：verilator 脚本里的 -I 必须紧贴目录（不能是 `-I "..."`）
        vlt_lines = [ln for ln in scripts["verilator"].splitlines() if "-I" in ln]
        assert vlt_lines, scripts["verilator"]
        for ln in vlt_lines:
            assert '-I "' not in ln, (
                f"verilator needs attached -I<dir>, got separated form: {ln}")
            assert '-I"' in ln, ln
        # iverilog 保持分离形式（紧贴形式它不认）
        ivl_ln = [ln for ln in scripts["iverilog"].splitlines() if "-I" in ln][0]
        assert '-I "' in ivl_ln, ivl_ln

        # 动态：两个后端都真的能编译（有对应工具时才跑）
        for backend, tool in (("iverilog", "iverilog"), ("verilator", "verilator")):
            if not shutil.which(tool):
                print(f"  (skipped: {tool} not found)")
                continue
            proc = subprocess.run(
                ["bash", str(root / f"out_{backend}" /
                         next(p.name for p in (root / f"out_{backend}").glob("run_*.sh")))],
                capture_output=True, text=True, timeout=900)
            assert proc.returncode == 0, (
                f"{backend} backend failed on a project with +incdir+:\n"
                + (proc.stdout + proc.stderr)[-1500:])


def test_define_flag_is_stripped_by_prefix_not_by_char_set() -> None:
    """`-D` 前缀必须按**前缀**剥离，不能用 `lstrip`。

    `lstrip("-D")` 剥的是**字符集合**而不是前缀，于是宏名以 D/A/T 开头时
    会被静默改名：

        "-DATA_W=9".lstrip("-D")  ->  "ATA_W=9"      （错）

    真实宏名以 D/ATA 开头并不罕见（`DATA_W`、`ADDR_W`、`DW`），一旦改名：
    * cocotb runner 的 `--define` 传了一个不存在的宏（静默不生效）；
    * 而宏影响端口位宽，位宽就按默认值解析 —— 与审计一.1 的
      "AST 与实际形态不一致" 同一个后果。

    加引号（堵 shell 注入）之后又多一层错：`-D"WIDE"` 被 lstrip 成 `"WIDE"`
    （带引号），下游需要裸名。
    """
    from fpga_toolbox.emitters.multi_port import _strip_define_flag

    cases = {
        '-D"WIDE"': "WIDE",
        "-DWIDE": "WIDE",
        "-DWIDE=1": "WIDE=1",
        '-D"SIM_MODE=1"': "SIM_MODE=1",
        "+define+FPGA=1": "FPGA=1",
        # 这条专门守 lstrip 的字符集合 bug：宏名以 A 开头
        "-DATA_W=9": "ATA_W=9",   # `-D` 之后才是宏名，正确结果就是 ATA_W
        "-DDW=32": "DW=32",
    }
    for flag, want in cases.items():
        got = _strip_define_flag(flag)
        assert got == want, f"{flag!r} -> {got!r}, want {want!r}"


# ---------------------------------------------------------------------------
# 7. 端到端：生成的脚本真的能编译通过
# ---------------------------------------------------------------------------
def test_generated_script_compiles_on_real_layout() -> None:
    """**决定性证据**：真实布局下生成的脚本能真的编译（不报 include 缺失）。

    只断言"脚本里有 -I"是不够的 —— 那句 `-I` 可能位置错、路径错。这里直接
    抽出编译行跑一遍 iverilog，只有真正编译成功才算过。

    无 iverilog 的节点（CI windows）跳过，但前 6 条静态断言始终跑。
    """
    if not shutil.which("iverilog"):
        # 用能被 scripts/check_zero_eda.py 的 _SKIP_RE 识别的措辞
        print("  (skipped: iverilog not found on this node; "
              "static assertions still ran)")
        return

    with tempfile.TemporaryDirectory() as td:
        root = _build_tree(Path(td))
        dut = root / "rtl" / "apb_wrap.sv"
        out = Path(td) / "out"
        r = call_tool("emit_testbench", {
            "rtl_file": str(dut), "out_dir": str(out),
            "protocol": "apb", "backend": "iverilog"})
        assert r["ok"], r.get("error")
        d = r["data"]
        script = Path(d["artifacts"]["sim_script"]).read_text(encoding="utf-8")
        tb = Path(d["artifacts"]["sv_testbench"])

        # 从脚本里抽编译文件清单：比手工拼路径更能验证生成物本身
        srcs, incdirs, defines = [], [], []
        for line in script.splitlines():
            if "run_one apb" not in line:
                continue
            toks = line.split()
            i = 0
            while i < len(toks):
                t = toks[i]
                if t == "-I" and i + 1 < len(toks):
                    incdirs.append(toks[i + 1])
                    i += 2
                    continue
                if t == "-D" and i + 1 < len(toks):
                    defines.append(toks[i + 1])
                    i += 2
                    continue
                if t.endswith((".sv", ".v", ".vhd")):
                    # 去掉 shlex.quote 可能加的单引号
                    srcs.append(t.strip("'"))
                i += 1
        assert srcs, f"编译行里没有源文件: {script}"

        cmd = ["iverilog", "-g2012", "-o", str(Path(td) / "x.vvp")]
        for dd in defines:
            cmd.append(f"-D{dd}")
        for inc in incdirs:
            cmd.extend(["-I", inc])
        cmd.extend(srcs)
        # tb 可能已在 srcs 里（生成脚本会带上），去重后补齐
        if str(tb) not in srcs:
            cmd.append(str(tb))
        cp = subprocess.run(cmd, capture_output=True, text=True)
        assert cp.returncode == 0, (
            f"真实布局下生成的脚本编译失败（include/宏/路径有问题）:\n"
            f"cmd={' '.join(cmd)}\nstderr={cp.stderr}")


# ---------------------------------------------------------------------------
# 8. 工程根探测不能一路爬到文件系统根
# ---------------------------------------------------------------------------
def test_project_root_guess_is_bounded() -> None:
    """没有任何工程标志时，不能一路向上爬到 `/` 或 `/tmp`。

    爬到文件系统根会让索引去扫整个磁盘（慢到不可用），而且会把无关目录
    里的同名模块混进来 —— 比"用 DUT 的 parent"更糟。
    """
    with tempfile.TemporaryDirectory() as td:
        # 深目录，没有任何工程标志文件
        deep = Path(td) / "a" / "b" / "c" / "d"
        deep.mkdir(parents=True)
        f = deep / "dut.sv"
        f.write_text("module dut(input logic clk); endmodule\n", encoding="utf-8")
        got = _guess_project_root(f)
        # 兜底必须是 DUT 的 parent，而不是更上层
        assert got == deep.resolve(), (
            f"无工程标志时应回退到 DUT 的 parent（{deep}），实际 {got}")
        # 明确不能是文件系统根 / 临时目录根
        assert got != Path("/"), got
        assert got != Path(td).resolve().parent, got


def main() -> int:
    # **逐个显式登记**：scripts/check_zero_eda.py 用正则
    # `^[ \t]+(test_\w+)\s*\(` 静态扫描 main() 里的语句式调用，写成
    # 列表+循环会让它扫到 0 个并让 zero-EDA job 变红。
    print("== test_project_root_is_guessed_not_taken_from_dut_parent ==")
    test_project_root_is_guessed_not_taken_from_dut_parent()
    print("== test_three_level_dependency_chain_is_complete ==")
    test_three_level_dependency_chain_is_complete()
    print("== test_generated_script_passes_include_dir ==")
    test_generated_script_passes_include_dir()
    print("== test_paths_are_not_triple_concatenated ==")
    test_paths_are_not_triple_concatenated()
    print("== test_no_false_incomplete_warning_on_real_layout ==")
    test_no_false_incomplete_warning_on_real_layout()
    print("== test_filelist_macros_and_incdirs_reach_script ==")
    test_filelist_macros_and_incdirs_reach_script()
    print("== test_filelist_define_cannot_inject_shell_commands ==")
    test_filelist_define_cannot_inject_shell_commands()
    print("== test_include_flags_match_the_selected_backend ==")
    test_include_flags_match_the_selected_backend()
    print("== test_define_flag_is_stripped_by_prefix_not_by_char_set ==")
    test_define_flag_is_stripped_by_prefix_not_by_char_set()
    print("== test_generated_script_compiles_on_real_layout ==")
    test_generated_script_compiles_on_real_layout()
    print("== test_project_root_guess_is_bounded ==")
    test_project_root_guess_is_bounded()
    print("ALL test_real_project_layout.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

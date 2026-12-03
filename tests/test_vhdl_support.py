"""VHDL 支持的回归测试（用户审计第 3 条：厂商原语/加密 IP/VHDL 无法打桩）。

## 背景：VHDL 此前被完全忽略

真实 FPGA 工程里 IP 常以 **VHDL** 交付（Xilinx/Intel 老 IP、第三方编码器、
军工件）。旧实现的 `RTL_EXTS = {".v", ".sv", ".vh", ".svh"}` **不含任何 VHDL
扩展名**，扫描时直接跳过。后果链条很具体：

1. `index_repo` 的 `total_rtl_files` 只数 Verilog。一个混语言工程显示
   "1 个文件"，实际有几十个 VHDL IP —— 用户据此误判工程规模。
2. Verilog 顶层例化 VHDL entity 时，`unresolved_instantiations` 报
   `{"top": ["fifo_ctrl"]}`，`resolve_deps` 报
   `W102 Instantiation of module 'fifo_ctrl' has no definition in this repo`，
   `closure_is_complete=False`。**但那个 entity 就在 `fifo_ctrl.vhd` 里**。
   用户被引向"去补一个不存在的文件"这条错路。
3. 即使 `all_files` 算对了，Verilator 后端也不支持 VHDL，生成脚本必然编译
   失败，而工具报 `ok=True`。

## 本文件守住的不变量

* VHDL entity 名必须算"已定义"，闭包不再报假 W102；
* `.vhd` 文件必须进 `all_files`（否则调用方拿清单编译仍失败）；
* entity 端口与 generic 推出的位宽必须正确（否则生成的桩端口形状错）；
* **VHDL 标识符不区分大小写**（`generic(WIDTH)` 与 `width-1` 是同一个）；
* 闭包含 VHDL 时生成的脚本必须**换到 iverilog 后端**并说明原因。

第 5 条不是"实现选择"而是硬约束：实测 Verilator 5.020 对 `.vhd` 报
`%Error-UNSUPPORTED: ... reserved word not implemented: 'library'`，
而 `iverilog -g2012` 能编译混合语言设计并正常仿真出正确结果。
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

from fpga_toolbox.registry import call_tool  # noqa: E402
from fpga_toolbox.vhdl_parser import (  # noqa: E402
    parse_vhdl_text,
    vhdl_ports_as_verilog,
    vhdl_type_width,
)

#: 一个典型 VHDL IP：generic 参数化位宽 + 一行声明多个端口 + 大小写混用。
#: 这些都不是刻意刁难，而是真实厂商 IP 的常见写法。
_VHDL_FIFO = """library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity fifo_ctrl is
  generic (
    DEPTH : integer := 16;
    WIDTH : integer := 32
  );
  port (
    clk, rst_n : in  std_logic;
    wr_en      : in  std_logic;
    rd_en      : in  std_logic;
    din        : in  std_logic_vector(WIDTH-1 downto 0);
    dout       : out std_logic_vector(WIDTH-1 downto 0);
    full       : out std_logic;
    empty      : out std_logic
  );
end entity fifo_ctrl;

architecture rtl of fifo_ctrl is
begin
  full  <= '0';
  empty <= '1';
  dout  <= din;
end architecture rtl;
"""

_SV_TOP = """module top (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [31:0] din,
  output logic [31:0] dout,
  output logic        full
);
  logic empty;
  fifo_ctrl u_fifo (
    .clk(clk), .rst_n(rst_n),
    .wr_en(1'b0), .rd_en(1'b0),
    .din(din), .dout(dout), .full(full), .empty(empty)
  );
endmodule
"""

#: APB 从机顶层，内部例化 VHDL entity（模拟真实厂商 IP 的接线方式）。
_SV_APB_TOP = """module top_apb_vhdl (
  input  logic        pclk,
  input  logic        presetn,
  input  logic        psel,
  input  logic        penable,
  input  logic        pwrite,
  input  logic [7:0]  paddr,
  input  logic [31:0] pwdata,
  input  logic [3:0]  pstrb,
  output logic [31:0] prdata,
  output logic        pready,
  output logic        pslverr
);
  logic [31:0] dout;
  logic        full, empty;
  assign prdata = dout; assign pready = 1'b1; assign pslverr = 1'b0;
  fifo_ctrl u_fifo (
    .clk(pclk), .rst_n(presetn),
    .wr_en(psel & penable & pwrite), .rd_en(psel & penable & ~pwrite),
    .din(pwdata), .dout(dout), .full(full), .empty(empty)
  );
endmodule
"""


# ---------------------------------------------------------------------------
# 1. entity 名与端口解析
# ---------------------------------------------------------------------------
def test_vhdl_entity_and_ports_are_parsed() -> None:
    """entity 名、端口方向、一行多端口声明都要解析出来。

    `clk, rst_n : in std_logic;` 是**两个**端口。旧思路把逗号左边当整体
    会只剩一个名字，生成的桩就缺端口 -> 例化处 PINNOTFOUND。
    """
    ents = parse_vhdl_text(_VHDL_FIFO, file="fifo_ctrl.vhd")
    assert len(ents) == 1, f"应解析出 1 个 entity，实际 {len(ents)}"
    e = ents[0]
    assert e.name == "fifo_ctrl", e.name
    assert e.architectures == ["rtl"], e.architectures
    assert e.has_architecture is True, "有 architecture，不应报缺失"
    names = {p.name: p for p in e.ports}
    assert set(names) == {"clk", "rst_n", "wr_en", "rd_en", "din", "dout",
                          "full", "empty"}, sorted(names)
    # 方向必须正确（桩的方向错了会在例化处冲突）
    assert names["clk"].direction == "input", names["clk"]
    assert names["din"].direction == "input", names["din"]
    assert names["dout"].direction == "output", names["dout"]
    assert names["full"].direction == "output", names["full"]
    # 标量端口位宽 1
    assert names["clk"].width == 1, names["clk"]


# ---------------------------------------------------------------------------
# 2. generic 推导位宽，且 VHDL 大小写不敏感
# ---------------------------------------------------------------------------
def test_vhdl_generic_resolves_width_case_insensitively() -> None:
    """`generic (WIDTH := 32)` 必须让 `std_logic_vector(WIDTH-1 downto 0)` 变 32 位。

    这里有个**只有真跑才暴露**的坑：VHDL 标识符**不区分大小写**，
    `generic (WIDTH ...)` 与 `din : in std_logic_vector(width-1 downto 0)`
    指的是同一个 generic。若按大小写敏感存键，位宽求值必然查不到 ->
    一律降级成"未知位宽"（实测 `din`/`dout` 都解析成 width=0）。
    """
    ents = parse_vhdl_text(_VHDL_FIFO)
    e = ents[0]
    # generic 键统一小写
    assert e.generics.get("width") == 32, e.generics
    assert e.generics.get("depth") == 16, e.generics
    names = {p.name: p for p in e.ports}
    assert names["din"].width == 32, f"din 位宽应为 32（WIDTH 代入），实际 {names['din'].width}"
    assert names["dout"].width == 32, names["dout"].width

    # 小写写法也必须解析出同样的位宽
    assert vhdl_type_width("std_logic_vector(width-1 downto 0)",
                           {"width": 32}) == 32
    # 字面量、ascending range、integer 也要对
    assert vhdl_type_width("std_logic_vector(31 downto 0)", {}) == 32
    assert vhdl_type_width("std_logic_vector(0 to 7)", {}) == 8
    assert vhdl_type_width("integer", {}) == 32
    assert vhdl_type_width("std_logic", {}) == 1
    # 求不出的必须返回 0（未知），**绝不猜**
    assert vhdl_type_width("std_logic_vector(foo'length-1 downto 0)", {}) == 0
    assert vhdl_type_width("my_custom_type", {}) == 0


# ---------------------------------------------------------------------------
# 3. index_repo 必须扫到 VHDL，且不再虚报 "no definition"
# ---------------------------------------------------------------------------
def test_index_repo_sees_vhdl_and_does_not_fake_missing_module() -> None:
    """核心回归：VHDL entity 必须算「已定义」。

    旧实现：`unresolved_instantiations = {"top": ["fifo_ctrl"]}` —— 而
    `fifo_ctrl` 就在仓库的 `.vhd` 文件里。这条假告警会把用户引向"去补一个
    不存在的文件"，是本次修复要消灭的头号误导。
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "fifo_ctrl.vhd").write_text(_VHDL_FIFO, encoding="utf-8")
        (root / "top.sv").write_text(_SV_TOP, encoding="utf-8")
        r = call_tool("index_repo", {"project_root": str(root)})
        assert r["ok"], r.get("error")
        d = r["data"]
        # VHDL 文件必须被计入（旧实现 total_vhdl_files 这个键根本不存在）
        assert d.get("total_vhdl_files") == 1, d.get("total_vhdl_files")
        ents = d.get("vhdl_entities") or []
        assert [e["entity_name"] for e in ents] == ["fifo_ctrl"], ents
        assert ents[0]["has_architecture"] is True, ents[0]
        # **关键断言**：不能把有定义的 entity 报成缺失
        unresolved = d.get("unresolved_instantiations") or {}
        assert "fifo_ctrl" not in (unresolved.get("top") or []), (
            f"fifo_ctrl 定义在 .vhd 里，不该被报成缺失: {unresolved}")
        # 也不该有 VHDL 解析告警
        assert not (d.get("vhdl_warnings") or []), d.get("vhdl_warnings")


# ---------------------------------------------------------------------------
# 4. resolve_deps 必须把 .vhd 放进 all_files
# ---------------------------------------------------------------------------
def test_resolve_deps_includes_vhdl_files_in_closure() -> None:
    """`all_files` 少了 .vhd 就等于给出"看起来完整"的错误清单。

    只让 `unresolved_instantiations` 变空是不够的：调用方拿 `all_files`
    去 `copy_sandbox` 然后编译，VHDL 文件不在清单里仍然报
    `Cannot find file containing module 'fifo_ctrl'`。
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "fifo_ctrl.vhd").write_text(_VHDL_FIFO, encoding="utf-8")
        (root / "top.sv").write_text(_SV_TOP, encoding="utf-8")
        r = call_tool("resolve_deps", {
            "target_module": "top", "project_root": str(root)})
        assert r["ok"], r.get("error")
        d = r["data"]
        assert d.get("closure_is_complete") is True, (
            f"闭包应完整（VHDL entity 有定义）: {d.get('unresolved_in_closure')}")
        files = [Path(f).name for f in (d.get("all_files") or [])]
        assert "fifo_ctrl.vhd" in files, (
            f"VHDL 文件必须进 all_files，否则拿清单编译仍失败: {files}")
        assert "top.sv" in files, files


# ---------------------------------------------------------------------------
# 5. 闭包含 VHDL 时必须换后端（Verilator 不支持 VHDL）
# ---------------------------------------------------------------------------
def test_vhdl_dependency_switches_backend_to_iverilog() -> None:
    """Verilator 不支持 VHDL —— 生成期就必须换后端并说明。

    实测 Verilator 5.020 对 `.vhd` 报
    `%Error-UNSUPPORTED: ... reserved word not implemented: 'library'`，
    而 `iverilog -g2012` 能编译混合语言设计。若照旧生成 verilator 脚本，
    用户执行时立刻失败，而工具报 `ok=True` —— 又一份"生成成功但跑不了"。
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "fifo_ctrl.vhd").write_text(_VHDL_FIFO, encoding="utf-8")
        (root / "top_apb_vhdl.sv").write_text(_SV_APB_TOP, encoding="utf-8")
        r = call_tool("emit_testbench", {
            "rtl_file": str(root / "top_apb_vhdl.sv"),
            "out_dir": str(root / "out"), "protocol": "apb"})
        assert r["ok"], r.get("error")
        d = r["data"]
        script = Path(d["artifacts"]["sim_script"]).read_text(encoding="utf-8")
        assert "IVERILOG" in script or "iverilog" in script, (
            "闭包含 VHDL 时必须走 iverilog 后端（Verilator 不支持 VHDL）")
        # 后端切换必须显式说明，不能静默换掉
        blob = " ".join(str(w) for w in (d.get("warnings") or []))
        assert "iverilog" in blob.lower(), (
            f"换后端必须在 warnings 里说明原因: {d.get('warnings')}")
        assert "Verilator" in blob or "verilator" in blob, d.get("warnings")
        # 编译行必须真的带上 .vhd，否则换后端也没用
        assert "fifo_ctrl.vhd" in script, (
            f"编译行缺少 VHDL 文件: {script}")


# ---------------------------------------------------------------------------
# 6. 端到端：混合语言真跑（ivarilog 编译 + 仿真出正确值）
# ---------------------------------------------------------------------------
def test_mixed_language_simulation_actually_runs() -> None:
    """**决定性证据**：VHDL entity + Verilog 顶层真的能编译并仿真。

    这条测试直接验证「VHDL 不再被当成不存在的依赖」这件事的最终效果：
    拿 `all_files` 的清单去 `iverilog -g2012` 编译，能编过、能跑出正确数据。
    无 iverilog 的节点（CI windows）跳过，但前 5 条静态断言仍跑。

    注意这里**不跑生成的协议 TB**：toy DUT 不满足 APB 寄存器语义（VHDL 端口
    是直通），协议检查会 FAIL。本测试要证明的是"混合语言能编译能仿真"这个
    基础设施能力，所以用一个专门的极简 TB。
    """
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        # 用能被 scripts/check_zero_eda.py 的 _SKIP_RE 识别的措辞
        print("  (skipped: iverilog/vvp not found on this node; "
              "static assertions still ran)")
        return

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "fifo_ctrl.vhd").write_text(_VHDL_FIFO, encoding="utf-8")
        (root / "top.sv").write_text(_SV_TOP, encoding="utf-8")
        # 闭包清单必须被用来驱动编译（而不是手工拼路径）
        rd = call_tool("resolve_deps", {
            "target_module": "top", "project_root": str(root)})
        assert rd["ok"], rd.get("error")
        files = [str(root / f) for f in (rd["data"].get("all_files") or [])]

        tb = root / "tb_mixed.sv"
        tb.write_text(
            "module tb_mixed;\n"
            "  logic clk = 0, rst_n = 0;\n"
            "  logic [31:0] din, dout;\n"
            "  logic full;\n"
            "  logic empty;\n"
            "  top dut(.clk(clk), .rst_n(rst_n), .din(din), .dout(dout),\n"
            "          .full(full));\n"
            "  always #5 clk = ~clk;\n"
            "  initial begin\n"
            "    rst_n = 1; din = 32'hCAFE_1234;\n"
            "    repeat (2) @(posedge clk);\n"
            "    if (dout === 32'hCAFE_1234) $display(\"MIXED_LANG_PASS\");\n"
            "    else $display(\"MIXED_LANG_FAIL dout=%h\", dout);\n"
            "    $finish;\n"
            "  end\n"
            "endmodule\n", encoding="utf-8")

        vvp_out = root / "mixed.vvp"
        cp = subprocess.run(
            ["iverilog", "-g2012", "-o", str(vvp_out), str(tb), *files],
            capture_output=True, text=True)
        assert cp.returncode == 0, (
            f"混合语言编译失败（VHDL 未进清单或后端不对）: {cp.stderr}")
        sim = subprocess.run(["vvp", str(vvp_out)], capture_output=True, text=True)
        assert sim.returncode == 0, f"仿真失败: {sim.stdout}\n{sim.stderr}"
        assert "MIXED_LANG_PASS" in sim.stdout, (
            f"VHDL entity 未正确参与仿真: {sim.stdout}")


# ---------------------------------------------------------------------------
# 7. 只有 entity 没有 architecture 时必须告警（不静默）
# ---------------------------------------------------------------------------
def test_entity_without_architecture_is_warned() -> None:
    """只有 `entity` 声明、没有 `architecture` 时，仿真会报 "no architecture"。

    这是真实工程里常见的"IP 只交付了接口声明、实现缺失"或"文件被截断"。
    必须显式告警，而不是把它当完整定义 —— 否则闭包说"完整"，用户编译时
    才撞上 `no architecture for entity`。
    """
    src = """
entity orphan_ip is
  port (
    clk : in std_logic;
    q   : out std_logic
  );
end entity orphan_ip;
"""
    ents = parse_vhdl_text(src)
    assert len(ents) == 1, ents
    e = ents[0]
    assert e.name == "orphan_ip", e.name
    assert e.has_architecture is False, e.architectures
    blob = " ".join(e.warnings)
    assert "architecture" in blob, f"必须告警缺少 architecture: {e.warnings}"


# ---------------------------------------------------------------------------
# 8. 一个文件多个 entity（老 IP 常见写法）
# ---------------------------------------------------------------------------
def test_multiple_entities_in_one_file() -> None:
    """一个 `.vhd` 里可以有多个 entity（老 IP 常把相关联的模块写在一起）。

    只解析第一个会让后面的 entity 被当成"仓库里没有定义"。
    """
    src = """
entity alpha is
  port (a : in std_logic; y : out std_logic);
end entity alpha;

architecture rtl of alpha is
begin
  y <= a;
end architecture rtl;

entity beta is
  port (b : in std_logic; z : out std_logic);
end entity beta;

architecture rtl of beta is
begin
  z <= b;
end architecture rtl;
"""
    ents = parse_vhdl_text(src)
    names = [e.name for e in ents]
    assert names == ["alpha", "beta"], names
    for e in ents:
        assert e.has_architecture is True, (e.name, e.architectures)
        assert len(e.ports) == 2, (e.name, [p.name for p in e.ports])


# ---------------------------------------------------------------------------
# 9. 注释掉的端口不能被当成真实端口
# ---------------------------------------------------------------------------
def test_commented_out_ports_are_ignored() -> None:
    """注释掉的端口必须忽略。

    真实工程里"注释掉一个端口"极其常见（改版留下的痕迹）。若把注释放进
    解析，生成的桩会多出一个不存在的端口 —— 例化处报 PINNOTFOUND，而真实
    RTL 里根本没这个端口，排查方向被彻底带偏。
    """
    src = """
entity legacy_ip is
  port (
    clk : in  std_logic;
    -- old_dbg : out std_logic;   -- 已删除，勿接
    q   : out std_logic
  );
end entity legacy_ip;

architecture rtl of legacy_ip is
begin
  q <= clk;
end architecture rtl;
"""
    ents = parse_vhdl_text(src)
    assert len(ents) == 1
    names = {p.name for p in ents[0].ports}
    assert "old_dbg" not in names, f"注释掉的端口被解析进来了: {names}"
    assert names == {"clk", "q"}, names


# ---------------------------------------------------------------------------
# 10. 与 SV 解析器对齐的形状（供 vendor_stub 消费）
# ---------------------------------------------------------------------------
def test_ports_convert_to_verilog_shape() -> None:
    """`vhdl_ports_as_verilog` 必须给出与 `parse_sv_file` 对齐的形态。

    `vendor_stub.infer_stubs` 消费的是 `{name, direction, width}`，VHDL 解析
    结果必须能直接喂进去，否则"VHDL IP 打桩"这条链路是断的。
    """
    ents = parse_vhdl_text(_VHDL_FIFO)
    rows = vhdl_ports_as_verilog(ents[0])
    assert len(rows) == 8, rows
    for r in rows:
        assert set(r) == {"name", "direction", "width"}, r
        assert r["direction"] in {"input", "output", "inout"}, r
        assert isinstance(r["width"], int), r
    dout = next(r for r in rows if r["name"] == "dout")
    assert dout["direction"] == "output" and dout["width"] == 32, dout




# ---------------------------------------------------------------------------
# 11. VHDL entity 打桩：方向/位宽以 entity 声明为准，且 banner 不许说假话
# ---------------------------------------------------------------------------
def test_stub_from_vhdl_entity_uses_declaration_not_guessing() -> None:
    """VHDL IP 打桩必须用 entity 声明，而不是从例化处反推。

    反推（`infer_stubs`）对厂商原语是唯一办法，但它会猜错方向/位宽。
    而 `entity ... port (dout : out std_logic_vector(31 downto 0))` 是**权威
    事实**。既然 entity 在仓库里，就该用它。

    这条测试同时守住 banner 不许撒谎：从 entity 生成的桩若还印着
    "not defined in this repository" 和 "inferred from the instantiation
    site"，就是在骗人 —— 那个 entity 明明就在 `fifo_ctrl.vhd` 里，方向也
    不是猜的。技术上生成了、文字上撒谎，比不生成更坏。
    """
    from fpga_toolbox.vendor_stub import (
        render_stub_files,
        stubs_from_vhdl_entities,
    )

    ents = [e.as_dict() for e in parse_vhdl_text(_VHDL_FIFO)]
    stubs = stubs_from_vhdl_entities(ents)
    assert "fifo_ctrl" in stubs, sorted(stubs)
    stub = stubs["fifo_ctrl"]
    assert stub.provenance == "vhdl_entity", stub.provenance
    ports = {p.name: p for p in stub.ports}
    # 方向来自 entity 声明
    assert ports["din"].direction == "input", ports["din"]
    assert ports["dout"].direction == "output", ports["dout"]
    # 位宽来自 generic 推导（不是从例化信号猜）
    assert ports["dout"].width == 32, ports["dout"].width
    assert ports["din"].width == 32, ports["din"].width
    assert ports["clk"].width == 1, ports["clk"].width

    src = render_stub_files(stubs)["fifo_ctrl_stub.sv"]
    # banner 里的句子按 80 列折行，先压平再比语义片段
    flat = " ".join(src.replace("//", " ").split())
    # banner 必须如实说明来源
    assert "IS defined in this repository as a VHDL entity" in flat, flat[:600]
    assert "authoritative" in flat, "必须说明方向/位宽来自 entity 声明"
    assert "is not defined in this repository" not in flat, (
        f"banner 在撒谎：entity 就在仓库里: {flat[:400]}")
    # 注意：VHDL banner 里本来就有 "NOT inferred from the instantiation
    # site" 这句**否定式**说明。所以判据不能用"是否包含该短语"（会命中自己
    # 的否定句），而要确认那句 "Ports and directions were inferred..." 的
    # **肯定式**陈述不存在。
    assert "were inferred from the instantiation site" not in flat, (
        f"banner 在撒谎：方向来自 entity 声明，不是反推: {flat[:400]}")
    # 桩本身必须可编译
    assert f"module {stub.name} (" in src, src
    assert "endmodule" in src, src


# ---------------------------------------------------------------------------
# 12. 反推来的桩仍用旧 banner（两种来源的说法不能混）
# ---------------------------------------------------------------------------
def test_instantiation_inferred_stub_keeps_honest_banner() -> None:
    """从例化处反推的桩（厂商原语）必须继续说明"这是猜的"。

    两类桩的 banner 不能共用：反推的方向/位宽是 best-effort，必须提醒用户
    别据此验证功能正确性；而 VHDL entity 的是权威声明。共用一份文本必然
    在其中一种来源上说假话。
    """
    from fpga_toolbox.vendor_stub import StubModule, StubPort, render_stub_files

    stub = StubModule(name="MMCME2_BASE", source="clk_wiz.v")
    stub.ports.append(StubPort(name="CLKIN1", direction="input", width=1))
    stub.ports.append(StubPort(name="CLKOUT0", direction="output", width=1))
    assert stub.provenance == "instantiation", stub.provenance
    src = render_stub_files({"MMCME2_BASE": stub})["MMCME2_BASE_stub.sv"]
    # banner 里的句子是**按 80 列折行**的（`... is not defined in this\n//
    # repository`），所以不能拿整句去做子串匹配 —— 那样断言会因为换行而
    # 假失败。压掉 `//` 与换行后再比语义片段。
    flat = " ".join(src.replace("//", " ").split())
    assert "is not defined in this repository" in flat, flat[:500]
    assert "inferred from the instantiation site" in flat, flat[:500]
    assert "authoritative" not in flat, (
        f"反推的桩不能说方向是权威的: {flat[:400]}")


# ---------------------------------------------------------------------------
# 13. VHDL 位宽未知时桩必须告警（不静默出 0 位宽）
# ---------------------------------------------------------------------------
def test_vhdl_stub_warns_on_unknown_width() -> None:
    """generic 无默认值时位宽求不出，桩必须告警。

    静默把位宽当 1（或 0）会生成**端口形状错误**的桩：例化处要么位宽不匹配
    报错，要么在窄总线上静默截断 —— 后者更危险，仿真能跑但数据是错的。
    """
    from fpga_toolbox.vendor_stub import stubs_from_vhdl_entities

    ents = [{
        "entity_name": "param_ip",
        "file": "param_ip.vhd",
        "has_architecture": True,
        "ports": [
            # width=0 表示解析器求不出（generic 无默认值）
            {"name": "data", "direction": "input", "width": 0},
            {"name": "clk", "direction": "input", "width": 1},
        ],
    }]
    stubs = stubs_from_vhdl_entities(ents)
    blob = " ".join(stubs["param_ip"].warnings)
    assert "width unknown" in blob, stubs["param_ip"].warnings
    assert "data" in blob, stubs["param_ip"].warnings


def main() -> int:
    # **逐个显式登记**：scripts/check_zero_eda.py 用正则
    # `^[ \t]+(test_\w+)\s*\(` 静态扫描 main() 里的语句式调用，写成
    # 列表+循环会让它扫到 0 个并让 zero-EDA job 变红。
    print("== test_vhdl_entity_and_ports_are_parsed ==")
    test_vhdl_entity_and_ports_are_parsed()
    print("== test_vhdl_generic_resolves_width_case_insensitively ==")
    test_vhdl_generic_resolves_width_case_insensitively()
    print("== test_index_repo_sees_vhdl_and_does_not_fake_missing_module ==")
    test_index_repo_sees_vhdl_and_does_not_fake_missing_module()
    print("== test_resolve_deps_includes_vhdl_files_in_closure ==")
    test_resolve_deps_includes_vhdl_files_in_closure()
    print("== test_vhdl_dependency_switches_backend_to_iverilog ==")
    test_vhdl_dependency_switches_backend_to_iverilog()
    print("== test_mixed_language_simulation_actually_runs ==")
    test_mixed_language_simulation_actually_runs()
    print("== test_entity_without_architecture_is_warned ==")
    test_entity_without_architecture_is_warned()
    print("== test_multiple_entities_in_one_file ==")
    test_multiple_entities_in_one_file()
    print("== test_commented_out_ports_are_ignored ==")
    test_commented_out_ports_are_ignored()
    print("== test_ports_convert_to_verilog_shape ==")
    test_ports_convert_to_verilog_shape()
    print("== test_stub_from_vhdl_entity_uses_declaration_not_guessing ==")
    test_stub_from_vhdl_entity_uses_declaration_not_guessing()
    print("== test_instantiation_inferred_stub_keeps_honest_banner ==")
    test_instantiation_inferred_stub_keeps_honest_banner()
    print("== test_vhdl_stub_warns_on_unknown_width ==")
    test_vhdl_stub_warns_on_unknown_width()
    print("ALL test_vhdl_support.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

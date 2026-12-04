"""SV interface / struct packed 成员展开回归。

## 这批测试守的是什么

现代大型 SV 仓库（Ibex、CVA6、企业级设计）大量使用 interface 与 struct
打包端口。工具此前只识别「这个端口是 `axi_lite_if.slave` 类型」，**不展开
内部成员**：

```
module dut(axi_lite_if.slave s);
->  total_ports: 1, port_map: {}, unexpanded_sv_interfaces: [...]
```

`unexpanded_sv_interfaces` 让限制**可见**（不是静默），但 LLM 做接口分解时
看不到 `awaddr` / `wdata` / `bresp`，生成不了细粒度激励；`emit_testbench`
也只能拒绝生成 —— 这类仓库就完全用不了。

展开后 `port_map` 与**扁平端口的 port_map 同构**（`{canonical: "s.member"}`），
下游（TB 生成、契约校验）不需要改就能按成员名接线。

## 三个实现中撞到的真实问题

1. **位宽依赖 interface 参数**：`logic [AW-1:0] awaddr` 直接解析只能给 1 bit。
   32 位地址总线被当成 1 bit 是**静默错**。加了 `resolve_width()` 按
   `#(parameter AW = 32)` 的默认值求值，`[DW/8-1:0]` 也能算出 4。
2. **builtin 解析器对 package 限定类型给 `<error>`**：`input types_pkg::req_t
   req` 的 width_expr 是 `<error>`，struct 端口当时永远展开不了。改为从原始
   源码的模块头部提取「类型 名字」对。
3. **展开后 `emit_testbench` 退化**：旧判据是「有 sv_interface 且 port_map
   为空」才报「这是 interface 端口」。展开让 port_map 非空 -> 跳过那条 ->
   落到「DUT is missing port(s) psel->apb.psel」，**正是缺陷 140 要消灭的
   误导**。判据改为「端口是 SV interface 类型」即成立，与展开无关。
   —— 这个回归被既有的 `test_unexpanded_sv_interface_ports_are_reported`
   当场抓住，说明那条测试是真的在守。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.core.sv_iface_expand import (  # noqa: E402
    parse_interface,
    parse_struct_typedefs,
    resolve_width,
)
from fpga_toolbox.registry import call_tool  # noqa: E402

AXI_IF = """interface axi_lite_if #(parameter AW = 32, DW = 32)
                            (input logic clk, rst_n);
  logic [AW-1:0]   awaddr;
  logic            awvalid;
  logic            awready;
  logic [DW-1:0]   wdata;
  logic [DW/8-1:0] wstrb;
  logic            wvalid, wready;
  logic [1:0]      bresp;
  logic            bvalid, bready;
  modport slave (
    input  awaddr, awvalid, wdata, wstrb, wvalid, bready,
    output awready, wready, bresp, bvalid
  );
endinterface
"""

AXI_DUT = """module dut(axi_lite_if.slave s);
  assign s.awready = 1'b0;
  assign s.wready   = 1'b0;
  assign s.bresp    = 2'b00;
  assign s.bvalid   = 1'b0;
endmodule
"""

STRUCT_PKG = """package types_pkg;
  typedef struct packed {
    logic [31:0] addr;
    logic [7:0]  len;
    logic        valid;
  } req_t;
endpackage
"""

STRUCT_DUT = """module sm( input logic clk, input types_pkg::req_t req,
                 output logic [7:0] q);
  assign q = req.addr[7:0];
endmodule
"""


def test_resolve_width_uses_interface_parameters() -> None:
    """位宽表达式按 interface 参数求值（否则 32 位总线被当成 1 bit）。

    `[DW/8-1:0]` 也要能算（wstrb 真的是 4 位）。未知标识符必须**不猜** ——
    猜错位宽比不展开更糟。
    """
    print("coverage: interface 位宽按参数求值")
    cases = {
        "[AW-1:0]": ({"AW": 32}, 32),
        "[DW-1:0]": ({"DW": 32}, 32),
        "[DW/8-1:0]": ({"DW": 32}, 4),
        "[7:0]": ({}, 8),
        "[1:0]": ({}, 2),
        "[AW*2-1:0]": ({"AW": 8}, 16),
        "[WIDTH:0]": ({"WIDTH": 4}, 5),
    }
    for expr, (params, want) in cases.items():
        got = resolve_width(expr, params)
        assert got == want, f"{expr} with {params}: want {want}, got {got}"

    # 未知标识符 -> 1（不猜）
    assert resolve_width("[N-1:0]", {}) == 1, "未知参数不能猜"
    assert resolve_width("", {}) == 1, "空表达式 -> 1 bit"
    # 非法字符不炸
    assert resolve_width("[a$b-1:0]", {}) == 1


def test_parse_interface_members_and_modport_directions() -> None:
    """interface 成员 + modport 方向 + 参数都要解析出来。"""
    print("coverage: interface 成员/modport/参数")
    d = parse_interface(AXI_IF)
    assert d is not None, "interface 未解析出来"
    assert d.name == "axi_lite_if"
    assert d.parameters == {"AW": 32, "DW": 32}, d.parameters
    names = [m.name for m in d.members]
    assert "awaddr" in names and "wstrb" in names and "bresp" in names, names
    # 位宽按参数求值
    bw = {m.name: m.width for m in d.members}
    assert bw["awaddr"] == 32, bw
    assert bw["wdata"] == 32, bw
    assert bw["wstrb"] == 4, bw
    assert bw["bresp"] == 2, bw
    # modport 方向
    dirs = d.modports.get("slave") or {}
    assert dirs.get("awaddr") == "input", dirs
    assert dirs.get("awready") == "output", dirs
    assert dirs.get("bresp") == "output", dirs


def test_interface_members_expand_into_port_map() -> None:
    """**核心能力**：interface 端口的成员必须展开成 `{canonical: "s.member"}`。

    展开前：`port_map={}`、`interfaces_expandable=False`、
    `unexpanded_sv_interfaces` 有 1 条。
    展开后：`port_map` 有全部成员、`interfaces_expandable=True`、
    `unexpanded_sv_interfaces` 为空。
    """
    print("coverage: interface 成员展开成 port_map")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "axi_if.sv").write_text(AXI_IF, encoding="utf-8")
        (root / "dut.sv").write_text(AXI_DUT, encoding="utf-8")
        r = call_tool("extract_interfaces", {
            "rtl_file": str(root / "dut.sv"),
            "staged_rtl_files": [str(root / "axi_if.sv")]})
        assert r["ok"], str(r.get("error"))[:300]
        mod = r["data"]["modules"][0]

        assert mod["interfaces_expandable"] is True, (
            "interface 定义在同批文件里时应该能展开")
        assert not mod["unexpanded_sv_interfaces"], mod["unexpanded_sv_interfaces"]

        iface = mod["interfaces"][0]
        pm = iface.get("port_map") or {}
        assert pm, "port_map 不能为空（这是本次修复的核心）"
        assert pm.get("awaddr") == "s.awaddr", pm
        assert pm.get("wready") == "s.wready", pm
        assert len(pm) >= 10, f"AXI-Lite 应有 10+ 个成员; got {len(pm)}"

        # 成员的位宽与方向也要给出来（LLM 生成激励需要）
        sigs = iface.get("member_signals") or {}
        assert sigs.get("awaddr", {}).get("width") == 32, sigs.get("awaddr")
        assert sigs.get("wstrb", {}).get("width") == 4, sigs.get("wstrb")
        assert sigs.get("awready", {}).get("direction") == "output", sigs.get("awready")


def test_struct_packed_fields_are_expanded() -> None:
    """`typedef struct packed` 的字段要展开（LLM 需要看到打包总线内部）。

    builtin 解析器对 `types_pkg::req_t` 这类**非内建类型**给 `<error>`，
    所以类型名必须从原始源码的模块头部提取 —— 否则 struct 端口永远展开不了。
    """
    print("coverage: struct packed 字段展开")
    # 纯函数层
    defs = parse_struct_typedefs(STRUCT_PKG)
    assert "req_t" in defs, sorted(defs)
    fields = {f.name: f.width for f in defs["req_t"].fields}
    assert fields == {"addr": 32, "len": 8, "valid": 1}, fields

    # 端到端：struct 端口要给出 struct_fields
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "types.sv").write_text(STRUCT_PKG, encoding="utf-8")
        (root / "sm.sv").write_text(STRUCT_DUT, encoding="utf-8")
        r = call_tool("extract_interfaces", {
            "rtl_file": str(root / "sm.sv"),
            "staged_rtl_files": [str(root / "types.sv")]})
        assert r["ok"], str(r.get("error"))[:300]
        mod = r["data"]["modules"][0]
        sp = mod.get("struct_ports") or {}
        assert "req" in sp, f"struct 端口未展开; struct_ports={sp}"
        info = sp["req"]
        assert info["struct_type"].endswith("req_t"), info
        got = {f["name"]: f["width"] for f in info["fields"]}
        assert got == {"addr": 32, "len": 8, "valid": 1}, got
        assert info["total_width"] == 41, info


def test_interface_state_distinguishes_none_from_expanded() -> None:
    """`interfaces_expandable` 一词两义，必须有能区分的三态字段。

    ## 实测的两义

    该字段的语义是"已识别接口的成员是否展开出来了"，但 `ifaces` 为空时返回
    True（没有接口 => 谈不上"没展开"）。于是：

        a.sv  无接口                     -> interfaces_expandable = True
        b.sv  有 apb_if 但定义在别处     -> interfaces_expandable = False
        c.sv  有 apb_if 且已展开         -> interfaces_expandable = True

    **a 与 c 同值**，调用方据此判断"接口能不能用"就会把"完全没有接口"与
    "接口已就绪"混为一谈。

    修法：保留旧字段（既有消费者依赖它的值），新增 `interface_state`
    三态：`none` / `unexpanded` / `expanded`。
    """
    _iface = (
        "interface apb_if(input logic pclk);\n"
        "  logic psel, penable, pwrite, pready, pslverr;\n"
        "  logic [7:0] paddr; logic [31:0] pwdata, prdata;\n"
        "  modport slave(input psel,penable,pwrite,paddr,pwdata,\n"
        "                output pready,prdata,pslverr);\n"
        "endinterface\n")

    def _state(src: str, name: str):
        """每个用例独立目录：同目录的 sibling interface 会被自动发现。"""
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / f"{name}.sv"
            f.write_text(src, encoding="utf-8")
            r = call_tool("extract_interfaces", {"rtl_file": str(f)})
            assert r["ok"], r.get("error")
            return r["data"]["modules"][0]

    a = _state("module a(input logic clk); endmodule\n", "a")
    assert a["interface_state"] == "none", a.get("interface_state")
    assert not a["interfaces"], a["interfaces"]

    b = _state("module b(input logic clk, apb_if.slave apb); endmodule\n", "b")
    assert b["interface_state"] == "unexpanded", b.get("interface_state")
    assert b["interfaces_expandable"] is False, b["interfaces_expandable"]

    c = _state(_iface + "module c(input logic pclk, apb_if.slave apb); endmodule\n", "c")
    assert c["interface_state"] == "expanded", c.get("interface_state")
    assert c["interfaces_expandable"] is True, c["interfaces_expandable"]

    # 核心断言：a 与 c 的旧字段同值，但新字段必须区分得开
    assert a["interfaces_expandable"] is c["interfaces_expandable"] is True
    assert a["interface_state"] != c["interface_state"], (
        "none 与 expanded 必须是不同的状态，否则调用方无法区分"
        "'没有接口' 与 '接口已就绪'")


def test_expansion_does_not_break_interface_port_diagnosis() -> None:
    """展开后 `emit_testbench` 仍必须把成因说成「SV interface 端口」。

    这是缺陷 140 的核心诉求，也是本次改动的**真实回归**：

    旧判据「有 sv_interface 且 port_map 为空」在展开后不成立 -> 跳过专门
    报错 -> 落到「DUT is missing port(s) psel->apb.psel ...」，把「端口是
    interface 类型」误述成「DUT 漏了端口」，排查方向完全错。

    **展开 ≠ 扁平模板能驱动 interface 端口。**
    """
    print("coverage: 展开后 interface 端口诊断不退化")
    src = (
        "interface apb_if (input logic clk, input logic rst_n);\n"
        "  logic psel, penable, pwrite, pready;\n"
        "  logic [7:0] paddr;\n"
        "  logic [31:0] pwdata, prdata;\n"
        "  logic pslverr;\n"
        "  modport slave (input psel, penable, pwrite, paddr, pwdata,\n"
        "                 output pready, prdata, pslverr);\n"
        "endinterface\n"
        "module iface_dut (input logic clk, input logic rst_n, apb_if.slave apb);\n"
        "endmodule\n")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        f = root / "d.sv"
        f.write_text(src, encoding="utf-8")
        from fpga_toolbox.protocol_tb_emitter import emit_protocol_testbench
        r = emit_protocol_testbench(str(f), str(root / "tb"), "apb")
        assert r["ok"] is False, "interface 端口不能用扁平模板驱动"
        err = str(r.get("error"))
        assert "SV interface port" in err, err[:300]
        assert "apb_if" in err, err[:300]
        assert "DUT is missing port(s)" not in err, (
            f"不能把 interface 端口误述成「DUT 漏了端口」; {err[:300]}")
        # 展开信息应随错误一起给出（调用方据此自己接线）
        d = r.get("data") or {}
        assert d.get("expanded_member_count", 0) >= 1, d
        assert d.get("port_map"), d


def test_interface_rejection_points_at_the_working_alternative() -> None:
    """`emit_testbench` 拒绝 SV interface 端口时**必须指出可行的替代路径**。

    ## 为什么这条断言值得单独存在

    拒绝本身是对的（扁平模板驱动不了 interface 端口），但旧错误文案只说
    "要么改 RTL、要么自己写 TB" —— 而本仓库的 `emit_harness` **已经完整
    支持** SV interface 端口：实例化 interface、按 modport 方向驱动成员、
    必要时自动切 verilator 后端。

    实测同一个 DUT 的两条路径：

        emit_testbench -> 拒绝
        emit_harness   -> 生成并跑通（HARNESS_TXN x3, HARNESS_DONE errs=0）

    不指明这条路，用户会去改 RTL 或手写 TB —— **把已经具备的能力藏起来**。
    这是"错误信息只说不行、不说怎么行"的典型代价：它不是 bug 报告，而是
    让用户绕远路的指路牌。
    """
    print("coverage: interface 拒绝文案指向 emit_harness")
    src = (
        "interface apb_if (input logic clk, input logic rst_n);\n"
        "  logic psel, penable, pwrite, pready;\n"
        "  logic [7:0] paddr;\n"
        "  logic [31:0] pwdata, prdata;\n"
        "  logic pslverr;\n"
        "  modport slave (input psel, penable, pwrite, paddr, pwdata,\n"
        "                 output pready, prdata, pslverr);\n"
        "endinterface\n"
        "module iface_dut (input logic clk, input logic rst_n, apb_if.slave apb);\n"
        "endmodule\n")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        f = root / "d.sv"
        f.write_text(src, encoding="utf-8")
        from fpga_toolbox.protocol_tb_emitter import emit_protocol_testbench
        r = emit_protocol_testbench(str(f), str(root / "tb"), "apb")
        assert r["ok"] is False
        err = str(r.get("error"))
        # 必须点名可行工具
        assert "emit_harness" in err, (
            f"rejection must point at emit_harness (the path that DOES work): "
            f"{err[:400]}")

        # 而且那条路必须真的能跑通 —— 否则文案就是在推荐一个不存在的方案。
        from fpga_toolbox.emitters.multi_port import tool_emit_harness
        h = tool_emit_harness(rtl_file=str(f), out_dir=str(root / "h"),
                              include_deps=False)
        assert h["ok"] is True, h.get("error")
        arts = h["data"]["artifacts"]
        assert Path(arts["sv_harness"]).is_file()
        hd = h["data"]
        kinds = {i.get("kind") for i in (hd.get("interfaces") or [])}
        assert "sv_interface" in kinds, kinds
        # 含 interface 端口时必须切 verilator（Icarus 不认 modport 端口声明）
        assert hd.get("backend") == "verilator" or any(
            "verilator" in (d.get("message") or "") for d in (h.get("diagnostics") or [])), (
            "SV interface harness must use the verilator backend")


def test_anonymous_inline_struct_port_is_expanded() -> None:
    """端口位置上的**匿名** `struct packed { ... } port` 必须展开出字段。

    ## 为什么这是独立的缺口

    `parse_struct_typedefs()` 只认 `typedef struct packed { ... } name_t;`。
    但 SystemVerilog 允许在端口列表里**直接**写结构体：

        input struct packed { logic en; logic [2:0] mode; } cfg

    这种写法**没有 typedef 名**，旧实现抓不到它 —— 于是 `struct_ports`
    恒为 `{}`，端口只剩一个 `width_expr` 字符串
    `"struct packed{logic en;logic[2:0] mode;}sp.s"`。

    下游后果：`emit_harness` 把它当成一个扁平向量驱动成 `3'b0`，
    **无法单独配置 `.en` 或 `.mode`** —— 正是审计二.2 说的「LLM 看不到完整
    字段，无法做细粒度接口拆解」。typedef 写法（`input cfg_t cfg`）是
    正常的，所以这个缺口只咬匿名写法，容易漏。

    判据：
      1. `parse_anonymous_struct_ports()` 直接返回 `端口名 -> 字段表`；
      2. `extract_interfaces` 的 `struct_ports[<port>]` 含字段名与位宽；
      3. typedef 写法**不受影响**（反向断言，防止修成"一律按匿名处理"）。
    """
    from fpga_toolbox.core.sv_iface_expand import (
        parse_anonymous_struct_ports,
        parse_struct_typedefs,
    )
    from fpga_toolbox.registry import call_tool

    src = """module sp (input logic clk,
  input struct packed { logic en; logic [2:0] mode; } cfg,
  output logic [7:0] y);
  assign y = cfg.en ? cfg.mode : 8'd0;
endmodule
"""
    # 1. 解析器直接返回端口名 -> 字段表
    anon = parse_anonymous_struct_ports(src)
    assert "cfg" in anon, f"匿名 struct 端口没被解析出来: {list(anon)}"
    names = [f.name for f in anon["cfg"].fields]
    assert names == ["en", "mode"], f"字段名不对: {names}"
    widths = [f.width for f in anon["cfg"].fields]
    assert widths == [1, 3], f"字段位宽不对: {widths}"

    # 2. typedef 写法不受影响（它有自己的类型名）
    typedef_src = (
        "typedef struct packed { logic en; logic [2:0] mode; } cfg_t;\n"
        "module norm (input cfg_t cfg, output logic [7:0] y); endmodule\n")
    assert "cfg_t" in parse_struct_typedefs(typedef_src), "typedef 解析被破坏"
    # 匿名解析器不该把 typedef 形式误报成匿名（那里是 `} cfg_t;`，不是端口名）
    assert "cfg_t" not in parse_anonymous_struct_ports(typedef_src), (
        "匿名解析器误把 typedef 形式当成匿名端口")

    # 3. 端到端：extract_interfaces 的 struct_ports 必须带字段
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "sp.sv"
        f.write_text(src)
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        assert r["ok"], r.get("error")
        sp = r["data"]["modules"][0].get("struct_ports") or {}
        assert "cfg" in sp, f"struct_ports 里没有 cfg: {sp}"
        fields = sp["cfg"]["fields"]
        got = [fl["name"] for fl in fields]
        assert got == ["en", "mode"], (
            f"匿名 inline struct 的字段没有展开到 struct_ports: {fields}")
        assert sp["cfg"]["total_width"] == 4, sp["cfg"]


def test_struct_port_fields_are_driven_individually() -> None:
    """packed struct 端口必须按**字段**驱动，且 `cfg_values` 能用点号路径。

    ## 229 只做了一半

    229 让 `extract_interfaces` 展开出字段层级（`struct_ports[cfg].fields`）。
    但字段信息**到此为止** —— `emit_harness` 仍把整个 struct 当扁平向量
    `3'b0` 驱动，LLM 无法单独配置 `.en` 或 `.mode`。

    实测还暴露一个连带 bug：解析器对 `struct packed { logic en;
    logic [2:0] mode; }` 给出的端口 width 是 **3**（把最后一个字段的宽当成
    整个端口宽），而字段实际总和是 **4**。若只按 `width<=0` 才回填，
    字段切片会生成 `h_cfg[3:1]`，而 `h_cfg` 只声明了 `[2:0]` —— **越界**。

    判据（缺一条都漏缺陷）：
      1. 端口位宽 = 字段总和（`4`，不是解析器给的 `3`）；
      2. 生成物里每个字段都有独立的切片赋值（`h_cfg[0]`、`h_cfg[3:1]`）；
      3. `cfg_values` 的点号路径 `cfg.mode` 精确命中该字段。
    """
    from fpga_toolbox.registry import call_tool
    src = """module sp (input logic clk,
  input struct packed { logic en; logic [2:0] mode; } cfg,
  output logic [7:0] y);
  assign y = cfg.en ? cfg.mode : 8'd0;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = Path(td) / "sp.sv"
        f.write_text(src)

        # 1. 端口位宽必须等于字段总和
        ex = call_tool("extract_interfaces", {"rtl_file": str(f)})
        sp = ex["data"]["modules"][0].get("struct_ports") or {}
        assert sp.get("cfg", {}).get("total_width") == 4, sp
        h = call_tool("emit_harness",
                      {"rtl_file": str(f), "out_dir": str(tdp / "out"),
                       "include_deps": False})
        assert h["ok"], h.get("error")
        sv = Path(h["data"]["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        # 2. 每个字段独立切片，且不越界（声明须是 [3:0] 而非 [2:0]）
        assert "logic [3:0] h_cfg" in sv or "logic[3:0] h_cfg" in sv, (
            "h_cfg 声明宽度不是字段总和 4 —— 字段切片会越界:\n"
            + "\n".join(ln for ln in sv.splitlines() if "h_cfg" in ln))
        assert "h_cfg[0]" in sv, "没有 .en 的字段切片"
        assert "h_cfg[3:1]" in sv, "没有 .mode 的字段切片"
        assert "  assign h_cfg = " not in sv, (
            "struct 端口仍被当成扁平向量整体驱动")

        # 3. cfg_values 点号路径精确命中字段
        h2 = call_tool("emit_harness",
                       {"rtl_file": str(f), "out_dir": str(tdp / "out2"),
                        "include_deps": False,
                        "cfg_values": {"cfg.mode": 2, "cfg.en": 1}})
        assert h2["ok"], h2.get("error")
        sv2 = Path(h2["data"]["artifacts"]["sv_harness"]).read_text(
            encoding="utf-8")
        assert "assign h_cfg[0] = 1;" in sv2, (
            ".en=1 没有下发生成物:\n"
            + "\n".join(ln for ln in sv2.splitlines() if "h_cfg" in ln))
        assert "assign h_cfg[3:1] = 2;" in sv2, (
            ".mode=2 没有下发生成物:\n"
            + "\n".join(ln for ln in sv2.splitlines() if "h_cfg" in ln))

        # 4. 非法字段名必须报错（否则静默退回，用户以为配了）
        bad = call_tool("emit_harness",
                        {"rtl_file": str(f), "out_dir": str(tdp / "bad"),
                         "include_deps": False,
                         "cfg_values": {"cfg.nosuch": 1}})
        assert bad["ok"] is False, (
            f"不存在的字段 cfg.nosuch 被接受了: {bad.get('data')}")
        assert "nosuch" in str(bad.get("error") or ""), bad.get("error")


def main() -> int:
    test_resolve_width_uses_interface_parameters()
    test_parse_interface_members_and_modport_directions()
    test_interface_members_expand_into_port_map()
    test_struct_packed_fields_are_expanded()
    test_interface_state_distinguishes_none_from_expanded()
    test_expansion_does_not_break_interface_port_diagnosis()
    print("== test_interface_rejection_points_at_the_working_alternative ==")
    test_interface_rejection_points_at_the_working_alternative()
    print("== test_anonymous_inline_struct_port_is_expanded ==")
    test_anonymous_inline_struct_port_is_expanded()
    print("== test_struct_port_fields_are_driven_individually ==")
    test_struct_port_fields_are_driven_individually()
    print("ALL test_sv_iface_expand.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

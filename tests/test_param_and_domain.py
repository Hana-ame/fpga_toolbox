"""实例参数传播 + 端口→时钟域映射 —— 用户审计第二部分第三条。

## 缺的是两件事

审计原文：「缺少**实例参数传播**与**端口-时钟域-控制依赖**结构化视图：同一
子模块在不同父模块里可能以不同参数（DATA_W、CH_NUM）例化；目前
extract_interfaces 只看模块声明的默认参数，不结合父级例化覆盖值。LLM 做
接口分解时，还需要知道每个端口归属哪个时钟域、哪些控制寄存器/输入口影响
数据通路行为。」

### 缺口一：实例参数

`index_repo` 的 `parameters` 只记模块声明处的**默认值**。而真实设计：

    child #(.DATA_W(64), .CH_NUM(4)) u_big (...);
    child #(.DATA_W(32), .CH_NUM(1)) u_small (...);

同一个模块名在不同上下文里是**不同硬件**。按默认值 `DATA_W=8` 算位宽，
生成的激励全错，而所有中间步骤都报成功。

### 缺口二：时钟域

扁平端口列表不告诉 LLM 哪个端口在哪个时钟沿上被采样。搞错时钟域的表现是
"激励看起来驱动了、仿真也不报错，但数据根本没进寄存器"——最难排查的一类。

## 本文件守住的不变量

两条都刻意**不猜**：参数解析不出保留原表达式（而不是丢弃或填 0）；时钟域
无证据时显式给 `unknown`（归到错的域比报 unknown 更危险）。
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

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fpga_toolbox.registry import call_tool  # noqa: E402

_CHILD = """module child #(parameter int DATA_W = 8, parameter int CH_NUM = 1) (
  input  logic              clk,
  input  logic [DATA_W-1:0] din,
  output logic [DATA_W-1:0] dout
);
  assign dout = din;
endmodule
"""

_PARENT = """module parent (
  input  logic        pclk,
  input  logic [63:0] pdata,
  output logic        done
);
  child #(.DATA_W(64), .CH_NUM(4)) u_big (
    .clk(pclk), .din(pdata), .dout()
  );
  assign done = 1'b1;
endmodule
"""

#: 两个时钟域、各自有真实 always 块的设计 —— 时钟域分析的主判据来自 always。
_TWO_DOMAIN = """module two_domain (
  input  logic        pclk,
  input  logic        presetn,
  input  logic        aclk,
  input  logic        aresetn,
  input  logic        cfg_en,
  input  logic [31:0] cfg_data,
  input  logic [31:0] adata,
  input  logic        avalid,
  output logic        aready,
  output logic [31:0] pstatus
);
  logic [31:0] cfg_q, a_q;
  always_ff @(posedge pclk or negedge presetn)
    if (!presetn) cfg_q <= '0;
    else if (cfg_en) cfg_q <= cfg_data;
  always_ff @(posedge aclk or negedge aresetn)
    if (!aresetn) begin a_q <= '0; aready <= 1'b0; end
    else begin aready <= avalid; if (avalid) a_q <= adata; end
  always_ff @(posedge pclk or negedge presetn)
    if (!presetn) pstatus <= '0; else pstatus <= cfg_q ^ a_q;
endmodule
"""


# ---------------------------------------------------------------------------
# 1. 实例参数覆盖必须被记录
# ---------------------------------------------------------------------------
def test_instance_parameter_overrides_are_captured() -> None:
    """父模块里 `#(.DATA_W(64))` 的覆盖值必须出现在 `instantiation_params`。

    只记模块默认值（`DATA_W=8`）会让位宽推算全错。
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "child.sv").write_text(_CHILD, encoding="utf-8")
        (root / "parent.sv").write_text(_PARENT, encoding="utf-8")
        r = call_tool("index_repo", {"project_root": str(root)})
        assert r["ok"], r.get("error")
        mods = r["data"]["modules"]
        # 子模块自己的默认值不变（这是声明处事实）
        assert mods["child"]["parameters"] == {"DATA_W": 8, "CH_NUM": 1}, (
            mods["child"]["parameters"])
        # 父模块里必须记录实例级覆盖
        ip = mods["parent"].get("instantiation_params") or {}
        assert "child" in ip, f"instantiation_params 缺 child: {ip}"
        inst = ip["child"][0]
        assert inst["instance"] == "u_big", inst
        assert inst["params"] == {"DATA_W": 64, "CH_NUM": 4}, (
            f"实例参数覆盖没被正确记录: {inst}")


# ---------------------------------------------------------------------------
# 2. 同一子模块多实例不同参数各自记录
# ---------------------------------------------------------------------------
def test_multiple_instances_with_different_params() -> None:
    """同一子模块多次例化、参数各不相同时，每个实例都要有自己的一条。

    这正是审计说的场景：同一子模块在不同父模块（或同父模块不同实例）里是
    不同硬件。只留一份会把 64 位实例和 32 位实例混成一个。
    """
    src = """module multi (
  input  logic clk
);
  child #(.DATA_W(64), .CH_NUM(4)) u_big  (.clk(clk), .din(), .dout());
  child #(.DATA_W(32), .CH_NUM(1)) u_small(.clk(clk), .din(), .dout());
  child #(.DATA_W(16)) u_min (.clk(clk), .din(), .dout());
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "child.sv").write_text(_CHILD, encoding="utf-8")
        (root / "multi.sv").write_text(src, encoding="utf-8")
        r = call_tool("index_repo", {"project_root": str(root)})
        assert r["ok"], r.get("error")
        ip = r["data"]["modules"]["multi"].get("instantiation_params") or {}
        assert "child" in ip, ip
        rows = {x["instance"]: x["params"] for x in ip["child"]}
        assert rows.get("u_big") == {"DATA_W": 64, "CH_NUM": 4}, rows
        assert rows.get("u_small") == {"DATA_W": 32, "CH_NUM": 1}, rows
        assert rows.get("u_min") == {"DATA_W": 16}, rows


# ---------------------------------------------------------------------------
# 3. 参数表达式不可求值时保留原文，不填 0
# ---------------------------------------------------------------------------
def test_unresolvable_parameter_keeps_raw_expression() -> None:
    """参数值是宏/包常量时保留原表达式，**不能**填 0 或丢弃。

    `#(.DATA_W(PKG_W*2))` 解析不出常量是常态。填 0 会让下游以为位宽是 0；
    丢弃会让下游以为"没覆盖、用默认值" —— 两种都是错的。保留原文至少让
    调用方知道"这个参数被覆盖了，值需要查宏"。
    """
    src = """module use_macro (
  input logic clk
);
  child #(.DATA_W(TYPES_PKG_W * 2), .CH_NUM(NUM_CH)) u_x (
    .clk(clk), .din(), .dout());
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "child.sv").write_text(_CHILD, encoding="utf-8")
        (root / "use_macro.sv").write_text(src, encoding="utf-8")
        r = call_tool("index_repo", {"project_root": str(root)})
        assert r["ok"], r.get("error")
        ip = r["data"]["modules"]["use_macro"].get("instantiation_params") or {}
        params = ip["child"][0]["params"]
        assert "DATA_W" in params, params
        # 保留原文（是字符串而不是被塞成 0）
        assert str(params["DATA_W"]).strip() != "0", (
            f"不可求值的参数被填成 0（会误导下游位宽推算）: {params}")
        assert "TYPES_PKG_W" in str(params["DATA_W"]), params


def test_unknown_param_override_is_not_emitted_into_the_instantiation() -> None:
    """未声明的参数名不得写进 DUT 例化 `#(...)`，否则 harness 编译失败。

    ## 实测缺陷

    `emit_harness(param_overrides={'NOSUCHPARAM': 8})` 的旧行为把名字原样
    抄进生成物：

        .NOSUCHPARAM(8)

    于是 iverilog 报

        tb_dut_harness.sv:37: error: parameter `NOSUCHPARAM` not found in `dut`
        2 error(s) during elaboration.

    **错误指向生成的文件，根因却是调用参数**（本项目反复修过的"错误信息指向
    别处"同型）。更糟的是 `applied_param_overrides` 回显里也写着这个名字，
    等于工具自己也认为它生效了。

    修法：`_apply_param_overrides` 只接受模块**声明过**的参数，未声明的剔除
    并在 `applied_param_overrides` 里用保留键 `_unknown_param_overrides_`
    回执；`emit_harness` 用过滤后的结果生成例化，并给出 W120 说明哪些没被
    应用。
    """
    leaf = (
        "module leaf #(parameter DATA_W = 8, parameter CH = 1) (\n"
        "  input  logic              clk,\n"
        "  input  logic [DATA_W-1:0] din,\n"
        "  output logic [DATA_W-1:0] dout,\n"
        "  output logic [CH-1:0]     ch_valid\n"
        ");\n"
        "  assign dout = din; assign ch_valid = '1;\n"
        "endmodule\n")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        f = root / "leaf.sv"
        f.write_text(leaf, encoding="utf-8")

        # extract 层：未知参数被剔除并回执
        ex = call_tool("extract_interfaces", {
            "rtl_file": str(f),
            "param_overrides": {"DATA_W": 64, "BOGUS": 1}})
        assert ex["ok"], ex.get("error")
        m = ex["data"]["modules"][0]
        applied = m.get("applied_param_overrides") or {}
        assert "BOGUS" not in applied, (
            f"unknown param leaked into applied: {applied}")
        assert applied.get("_unknown_param_overrides_") == ["BOGUS"], applied
        assert applied.get("DATA_W") == 64, applied
        widths = {p["name"]: p["width"] for p in m["ports"]}
        assert widths["din"] == 64, widths

        # emit 层：生成物里不得出现未知参数名，且要有告警
        from fpga_toolbox.emitters.multi_port import tool_emit_harness
        r = tool_emit_harness(
            rtl_file=str(f), out_dir=str(root / "out"), include_deps=False,
            param_overrides={"DATA_W": 64, "BOGUS": 1})
        assert r["ok"], r.get("error")
        sv = Path(r["data"]["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        assert "BOGUS" not in sv, (
            f"unknown param name leaked into the instantiation (would fail to "
            f"elaborate): {[ln for ln in sv.splitlines() if 'BOGUS' in ln]}")
        # 合法参数仍然生效
        assert ".DATA_W(64)" in sv, (
            f"valid override must still be emitted: "
            f"{[ln for ln in sv.splitlines() if 'DATA_W' in ln][:3]}")
        # 必须告知调用方哪些没被接受
        msgs = " ".join(d.get("message", "") for d in (r.get("diagnostics") or []))
        assert "BOGUS" in msgs and "NOT applied" in msgs, msgs[:300]


# ---------------------------------------------------------------------------
# 4. 时钟域归属来自 always 块（硬证据）
# ---------------------------------------------------------------------------
def test_clock_domain_from_always_block() -> None:
    """`always_ff @(posedge aclk)` 里引用的端口必须归到 `aclk` 域。

    这是最硬的证据：寄存器实际在哪个域采样，源码里写得很清楚。搞错时钟域
    的表现是"激励驱动了、不报错、但数据没进寄存器"，最难排查。
    """
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "two_domain.sv"
        f.write_text(_TWO_DOMAIN, encoding="utf-8")
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        assert r["ok"], r.get("error")
        mod = r["data"]["modules"][0]
        assert mod["multi_clock"] is True, mod.get("clocks")
        cd = mod.get("clock_domains") or {}
        assert cd, f"返回体缺 clock_domains: {sorted(mod.keys())}"
        # aclk 域
        for pn in ("adata", "avalid", "aready"):
            assert cd[pn]["domain"] == "aclk", (pn, cd[pn])
            assert cd[pn]["confidence"] == "high", (pn, cd[pn])
        # pclk 域
        for pn in ("cfg_data", "cfg_en", "pstatus"):
            assert cd[pn]["domain"] == "pclk", (pn, cd[pn])


# ---------------------------------------------------------------------------
# 5. gated_by 暴露控制依赖
# ---------------------------------------------------------------------------
def test_gated_by_exposes_control_dependency() -> None:
    """`gated_by` 必须指出该端口被哪个使能信号门控。

    审计原话：「哪些控制寄存器/输入口影响数据通路行为」—— 漏了使能条件，
    数据看起来驱动了但根本没被采样。`cfg_data` 只在 `cfg_en` 高时进寄存器。
    """
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "two_domain.sv"
        f.write_text(_TWO_DOMAIN, encoding="utf-8")
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        mod = r["data"]["modules"][0]
        cd = mod["clock_domains"]
        assert "cfg_en" in cd["cfg_data"]["gated_by"], cd["cfg_data"]
        assert "avalid" in cd["adata"]["gated_by"], cd["adata"]
        # 复位/时钟不能被算成"门控条件"（它们在 if 里是复位分支）
        assert cd["cfg_data"]["gated_by"] == ["cfg_en"], (
            f"复位不该混进门控条件: {cd['cfg_data']['gated_by']}"
            f"（否则真正的使能信号被复位噪声掩盖）")


# ---------------------------------------------------------------------------
# 6. 无证据时必须显式 unknown，不能猜
# ---------------------------------------------------------------------------
def test_unknown_domain_is_explicit_not_guessed() -> None:
    """纯 `assign` 设计（无 always 块）里，端口域必须报 `unknown`。

    **归到错的时钟域比报 unknown 更危险**：生成的激励看起来对、实际在错的
    域上驱动，仿真可能还是"通过"（因为组合直通）。如实报 unknown 才能让
    调用方去查 RTL 或让 LLM 询问人类。
    """
    src = """module comb_only (
  input  logic        clk,
  input  logic [31:0] din,
  output logic [31:0] dout
);
  assign dout = din;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "comb_only.sv"
        f.write_text(src, encoding="utf-8")
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        mod = r["data"]["modules"][0]
        cd = mod.get("clock_domains") or {}
        assert cd, f"返回体缺 clock_domains: {sorted(mod.keys())}"
        for pn in ("din", "dout"):
            assert cd[pn]["domain"] == "unknown", (
                f"{pn} 无 always 证据，必须报 unknown 而不是猜一个域: {cd[pn]}")
            assert cd[pn]["confidence"] == "none", cd[pn]
            assert cd[pn]["evidence"], "unknown 也要说明为什么无法判断"


# ---------------------------------------------------------------------------
# 7. 跨块引用会被记录下来（CDC 线索）
# ---------------------------------------------------------------------------
def test_cross_block_reference_records_only_real_crossings() -> None:
    """`also_in` 只记**真正跨域**的引用，同域多块引用不记。

    同一端口在同域的两个 always 块里出现是常态（`presetn` 就在两个 pclk 块
    里）—— 那不是 CDC 线索。若把它也记进 `also_in`，调用方会白去排查一条
    不存在的跨域路径。

    真实跨域场景：同一个输入被两个不同时钟域的块采样（下面 `cross_clk` 的
    `shared_in`）。这才是需要同步器的地方，必须被记下来。
    """
    cross_src = """module cross_clk (
  input  logic       pclk,
  input  logic       aclk,
  input  logic       shared_in,
  output logic [1:0] p_q,
  output logic [1:0] a_q
);
  always_ff @(posedge pclk)
    p_q <= {p_q[0], shared_in};
  always_ff @(posedge aclk)
    a_q <= {a_q[0], shared_in};
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        # (a) 跨域：shared_in 被两个域的块引用 -> 必须记 also_in
        f = Path(td) / "cross_clk.sv"
        f.write_text(cross_src, encoding="utf-8")
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        cd = r["data"]["modules"][0]["clock_domains"]
        also = cd["shared_in"].get("also_in") or []
        assert also, (
            f"shared_in 被两个时钟域采样，应记入 also_in 作为 CDC 线索: {cd['shared_in']}")
        assert cd["shared_in"]["domain"] not in also, (
            f"also_in 不能包含主域本身: {cd['shared_in']}")

        # (b) 同域多块引用：presetn 在两个 pclk 块里出现 -> **不记** also_in
        f2 = Path(td) / "two_domain.sv"
        f2.write_text(_TWO_DOMAIN, encoding="utf-8")
        r2 = call_tool("extract_interfaces", {"rtl_file": str(f2)})
        cd2 = r2["data"]["modules"][0]["clock_domains"]
        for pn, info in cd2.items():
            same = [d for d in (info.get("also_in") or [])
                    if d == info["domain"]]
            assert not same, (
                f"{pn}: also_in 记了与主域相同的域 {same}（同域多块不是跨域线索，"
                f"会让调用方白查一条不存在的 CDC 路径）: {info}")


def test_module_qualified_param_key_from_index_repo_is_accepted() -> None:
    """`index_repo` 的 `instantiation_params` 形式（`sub.DW=32`）必须被接受。

    ## 为什么这是接线缺口（审计二.3「实例参数传播」）

    `index_repo` 输出的 `instantiation_params` 键是
    `{子模块: [{instance, params}]}`。调用方把它摊平成
    `param_overrides={'sub.DW': 32}` 传给 `extract_interfaces` 时，
    键带**模块名前缀**。

    `_apply_param_overrides` 只认裸 `DW`（模块声明过的参数名），于是
    `sub.DW` 被判成"未知"并剔除 —— 端口宽度**退回默认值 8**，而
    `applied` 回执里还写着 `sub.DW=32 已生效` 又同时写着
    `_unknown_param_overrides_=['sub.DW']`，**自相矛盾**。

    实测修前：`ports=[din:8, dout:8, ch_out:2]`（默认值），
    `applied={"sub.DW":32, "_unknown_":["sub.DW"]}` —— 两个矛盾信号并存。

    判据：
      1. 点号键生效：端口宽变成 32/32/4；
      2. `applied` 只写 `DW`/`CH`，**不再有矛盾回执**；
      3. 真正未知的参数（`NOSUCH`）**仍要报**（防修成"一律接受"）。
    """
    from fpga_toolbox.registry import call_tool
    rtl = """module sub #(parameter DW = 8, parameter CH = 2)(
  input  logic clk,
  input  logic [DW-1:0] din,
  output logic [DW-1:0] dout,
  output logic [CH-1:0] ch_out
);
  assign dout = din;
  assign ch_out = {CH{1'b1}};
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "sub.sv"
        f.write_text(rtl)

        # 1. 点号键生效
        r = call_tool("extract_interfaces",
                      {"rtl_file": str(f),
                       "param_overrides": {"sub.DW": 32, "sub.CH": 4}})
        assert r["ok"], r.get("error")
        m = r["data"]["modules"][0]
        widths = {p["name"]: p["width"] for p in m["ports"]}
        assert widths["din"] == 32 and widths["dout"] == 32, (
            f"sub.DW=32 没生效，端口宽退回默认值: {widths}")
        assert widths["ch_out"] == 4, (
            f"sub.CH=4 没生效: {widths}")
        applied = m.get("applied_param_overrides") or {}
        # 2. 回执不再自相矛盾
        assert "_unknown_param_overrides_" not in applied, (
            f"`sub.DW` 已生效却被同时报成未知 —— 回执自相矛盾会误导调用方"
            f"以为参数没应用: {applied}")

        # 3. 真正未知的参数仍要报（防修成"一律接受"）
        r2 = call_tool("extract_interfaces",
                       {"rtl_file": str(f),
                        "param_overrides": {"NOSUCH": 9}})
        ap2 = r2["data"]["modules"][0].get("applied_param_overrides") or {}
        assert ap2.get("_unknown_param_overrides_") == ["NOSUCH"], (
            f"真正的未知参数 NOSUCH 应仍被报出: {ap2}")
        # 且不生效（端口宽保持默认）
        w2 = {p["name"]: p["width"] for p in r2["data"]["modules"][0]["ports"]}
        assert w2["din"] == 8, f"NOSUCH 不该影响端口宽: {w2}"


def main() -> int:
    # **逐个显式登记**：scripts/check_zero_eda.py 用正则
    # `^[ \t]+(test_\w+)\s*\(` 静态扫描 main() 里的语句式调用，写成
    # 列表+循环会让它扫到 0 个并让 zero-EDA job 变红。
    print("== test_instance_parameter_overrides_are_captured ==")
    test_instance_parameter_overrides_are_captured()
    print("== test_multiple_instances_with_different_params ==")
    test_multiple_instances_with_different_params()
    print("== test_unresolvable_parameter_keeps_raw_expression ==")
    test_unresolvable_parameter_keeps_raw_expression()
    print("== test_unknown_param_override_is_not_emitted_into_the_instantiation ==")
    test_unknown_param_override_is_not_emitted_into_the_instantiation()
    print("== test_clock_domain_from_always_block ==")
    test_clock_domain_from_always_block()
    print("== test_gated_by_exposes_control_dependency ==")
    test_gated_by_exposes_control_dependency()
    print("== test_unknown_domain_is_explicit_not_guessed ==")
    test_unknown_domain_is_explicit_not_guessed()
    print("== test_module_qualified_param_key_from_index_repo_is_accepted ==")
    test_module_qualified_param_key_from_index_repo_is_accepted()
    print("== test_cross_block_reference_records_only_real_crossings ==")
    test_cross_block_reference_records_only_real_crossings()
    print("ALL test_param_and_domain.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

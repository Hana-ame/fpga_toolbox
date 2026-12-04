"""通用（非标准）接口抽象 —— 用户审计第二部分第一条。

## 缺的是什么

`canonical_iface.py` 覆盖 14 类**标准**总线（APB/AXI4/AHB/SPI/I2C/UART/
DDR/HBM/PCIe/Ethernet/Wishbone...）。但 LLM 把大项目拆成测试段时，切出来的
边界**很少全是标准协议**。真实情况是：

* 自定义 **valid/ready** 流：`s_valid` / `s_ready` / `s_data` / `s_meta`
* **存储口**：`ram_we` / `ram_addr` / `ram_wdata` / `ram_rdata`
* **控制/状态口**：`start` / `done` / `busy` / `cfg_*`

这些全部落进 `out_of_scope_ports`，然后被 tie 成 `1'b0`。实测一个 11 端口的
自定义 DUT，`extract_interfaces` 给出：

    s_valid=1'b0  s_data=32'b0  s_meta=8'b0  start=1'b0  ram_rdata=32'b0 ...

LLM 拿到这份清单**无法生成有效激励**：它不知道 `s_valid` 和 `s_ready` 是一对
握手，也不知道 `start` 是启动脉冲还是普通输入。

## 本文件守住的不变量

`generic_iface.classify_generic` 用**结构证据**（不是猜名字）识别这些接口，
并把结论接到 `extract_interfaces` 的返回体里（`generic_interfaces` /
`unanchored_ports`）。核心断言都是"LLM 能据此生成激励"这个可检验目标。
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

from fpga_toolbox.generic_iface import (  # noqa: E402
    classify_generic,
    summarize_unanchored,
)
from fpga_toolbox.registry import call_tool  # noqa: E402

#: 典型的"三合一"自定义 DUT：valid/ready 流 + start/done 控制 + SRAM 写口。
_CUSTOM_DUT = """// 非标准接口的组合：真实验里极常见，标准分类器一个都覆盖不到
module custom_top (
  input  logic        clk,
  input  logic        rst_n,
  // 自定义 valid/ready 输入流
  input  logic        s_valid,
  output logic        s_ready,
  input  logic [31:0] s_data,
  input  logic [7:0]  s_meta,
  // 控制脉冲
  input  logic        start,
  output logic        done,
  output logic        busy,
  // SRAM 写口（固定读延迟）
  output logic        ram_we,
  output logic [9:0]  ram_addr,
  output logic [31:0] ram_wdata,
  input  logic [31:0] ram_rdata
);
  assign s_ready = 1'b1;
  assign done = start;
  assign busy = 1'b0;
  assign ram_we = start;
  assign ram_addr = s_data[9:0];
  assign ram_wdata = s_data;
endmodule
"""


def _ports(*rows) -> list:
    return [{"name": n, "direction": d, "width": w} for n, d, w in rows]


# ---------------------------------------------------------------------------
# 1. valid/ready 握手
# ---------------------------------------------------------------------------
def test_valid_ready_handshake_is_recognized() -> None:
    """同一 token 组内的 valid + ready 必须识别成握手接口。

    判据是**结构**（同组内一对方向相反的有效/就绪），不是名字猜测 —— 所以
    `s_valid`/`s_ready`、`in_vld`/`in_rdy`、`wr_valid`/`wr_ready` 都要命中。
    """
    ports = _ports(
        ("clk", "input", 1), ("rst_n", "input", 1),
        ("s_valid", "input", 1), ("s_ready", "output", 1),
        ("s_data", "input", 32), ("s_meta", "input", 8),
    )
    ifaces = classify_generic(ports)
    hs = [g for g in ifaces if g.kind == "handshake"]
    assert len(hs) == 1, f"应识别出 1 个握手，实际 {[(g.kind, g.group) for g in ifaces]}"
    h = hs[0]
    assert h.group == "s", h.group
    assert h.ports["valid"] == "s_valid", h.ports
    assert h.ports["ready"] == "s_ready", h.ports
    # **数据载荷必须被归入**：LLM 知道要拉 high s_valid，还得知道往哪送数据
    assert h.ports.get("data") == "s_data", (
        f"握手的数据载荷没归入（LLM 无法知道送哪个口）: {h.ports}")
    # 边带信号也算这个接口的成员，不能又被报成"未识别"
    assert "s_meta" in h.members, h.members
    # 证据必须可核对
    assert any("valid=" in e for e in h.evidence), h.evidence

    # 不同拼写风格也要命中（结构判据的意义所在）
    for vn, rn in [("in_vld", "in_rdy"), ("wr_valid", "wr_ready"),
                   ("tvalid", "tready")]:
        alt = _ports((vn, "input", 1), (rn, "output", 1),
                     ("data", "input", 8))
        got = [g for g in classify_generic(alt) if g.kind == "handshake"]
        assert got, f"{vn}/{rn} 未被识别成握手: {[g.kind for g in classify_generic(alt)]}"


# ---------------------------------------------------------------------------
# 2. 存储口
# ---------------------------------------------------------------------------
def test_memory_port_is_recognized() -> None:
    """使能 + 地址 + 数据 三者齐全才算存储口。

    缺一个就不能当存储口（例如只有 `addr` 没有使能，可能是纯组合译码）——
    宁可漏判也不要把非存储口误判成存储口，否则 LLM 会去等一个不存在的
    读延迟。
    """
    ports = _ports(
        ("clk", "input", 1),
        ("ram_we", "output", 1), ("ram_addr", "output", 10),
        ("ram_wdata", "output", 32), ("ram_rdata", "input", 32),
    )
    mems = [g for g in classify_generic(ports) if g.kind == "mem_port"]
    assert len(mems) == 1, [(g.kind, g.group) for g in classify_generic(ports)]
    m = mems[0]
    assert m.group == "ram", m.group
    assert m.ports.get("wr_en") == "ram_we", m.ports
    assert m.ports.get("addr") == "ram_addr", m.ports
    assert m.ports.get("wdata") == "ram_wdata", m.ports
    assert m.ports.get("rdata") == "ram_rdata", m.ports
    # 驱动提示必须提醒"读延迟不是同拍"
    assert "latency" in m.as_dict()["drive_hint"].lower(), m.as_dict()["drive_hint"]

    # 只有 addr 没有使能/数据 -> 不是存储口
    partial = _ports(("addr", "input", 10))
    assert not [g for g in classify_generic(partial) if g.kind == "mem_port"], (
        "只有地址没有使能+数据不该被当成存储口")


# ---------------------------------------------------------------------------
# 3. 控制/状态口
# ---------------------------------------------------------------------------
def test_control_status_port_is_recognized() -> None:
    """start 类输入 + done/busy 类输出 = 控制/状态口。

    驱动提示必须明确"要把 start 拉起来"，因为把它 tie 成 0 就是数据通路
    永不启动 —— 正是当前 `out_of_scope_ports` 的默认行为。
    """
    ports = _ports(
        ("clk", "input", 1),
        ("start", "input", 1), ("done", "output", 1), ("busy", "output", 1),
    )
    ctrls = [g for g in classify_generic(ports) if g.kind == "ctrl_status"]
    assert len(ctrls) == 1, [(g.kind, g.group) for g in classify_generic(ports)]
    c = ctrls[0]
    assert c.ports.get("start") == "start", c.ports
    assert c.ports.get("done") == "done", c.ports
    assert c.ports.get("busy") == "busy", c.ports
    hint = c.as_dict()["drive_hint"]
    # 断言"明确禁止 tie 死"这件事，而不是碰巧出现某个子串。
    # 注意不能用 `"tie" in hint.lower()`：文本里可能是 "Tying"（ty-ing），
    # 其中并不含连续子串 "tie" —— 这类字符串匹配最容易写出假失败/假通过。
    assert "start" in hint, hint
    assert "do not tie" in hint.lower(), (
        f"必须明确写出错误做法的后果（tie 死 start = 数据通路永不启动）: {hint}")
    assert "never starts" in hint, hint


# ---------------------------------------------------------------------------
# 4. 一侧握手不能编造成完整握手
# ---------------------------------------------------------------------------
def test_one_sided_handshake_is_reported_not_invented() -> None:
    """只有 valid 没有 ready 时**不能编造 ready**，但单向流是可驱动的。

    ## 这个断言改过一次，原因值得记

    原断言是"必须报 partial_handshake 且不得出现 handshake" —— 用意是
    "不能假装有握手让 LLM 去等一个永不到来的 ready"，这层意思完全正确。

    但实测发现它把**真实可测的分段**也毙掉了。最常见的中间段形态：

        input  req_vld,  input  [7:0] req_data     // DUT 收流，无反压
        output resp_vld, output [7:0] resp_data    // DUT 发流，无反压

    旧实现把两组都判成 `partial_handshake`，于是 `emit_harness` **一个接口
    都不驱动**（`driven_iface_count=0`）—— 这个分段其实完全可测：按拍给
    vld+data 即可，根本不需要 ready。

    所以判据细化为**单向流**（valid 存在、ready 缺失、valid 与同组 data
    方向一致、且有 payload）时归为可驱动的 `handshake`，同时：

    * `ready` 显式留空字符串（**没有编造信号**）；
    * 保留一条 warning 说明"按固定吞吐处理"（若 DUT 其实有反压只是名字不同，
      调用方应当知道）。

    真正无法处理的情形（孤立 valid 无 payload、valid/data 方向矛盾）仍报
    `partial_handshake` 并告警。
    """
    # 情形 1：单向流（valid + 同向 data）-> 可驱动，但 ready 必须为空
    ports = _ports(("s_valid", "input", 1), ("s_data", "input", 32))
    ifaces = classify_generic(ports)
    hs = [g for g in ifaces if g.kind == "handshake"]
    assert hs, f"单向流必须可驱动（否则中间段一个接口都驱不了）: {[g.kind for g in ifaces]}"
    assert not hs[0].ports.get("ready"), (
        f"不得编造 ready 信号名: {hs[0].ports}")
    assert hs[0].ports.get("valid") == "s_valid", hs[0].ports
    assert hs[0].warnings, "单向流必须有告警说明按固定吞吐处理"

    # 情形 2：孤立 valid 没有 payload -> 仍无法驱动
    orphan_v = classify_generic(_ports(("go_valid", "input", 1)))
    k2 = {g.kind for g in orphan_v}
    assert "partial_handshake" in k2, f"孤立 valid 应报 partial: {k2}"
    assert "handshake" not in k2, k2

    # 情形 3：valid 与 data 方向矛盾 -> 不当作单向流
    mixed = classify_generic(_ports(("m_valid", "input", 1),
                                    ("m_data", "output", 8)))
    k3 = {g.kind for g in mixed}
    assert "partial_handshake" in k3, f"方向矛盾应报 partial: {k3}"
    assert "handshake" not in k3, k3


# ---------------------------------------------------------------------------
# 5. 时钟/复位不属于接口
# ---------------------------------------------------------------------------
def test_all_cfg_ports_in_one_group_are_preserved() -> None:
    """同组多个 cfg 口**一个都不能丢**。

    ## 实测缺陷

    `role_map` 是 `Dict[str, str]`（role -> 端口名，单值），而同一个
    `cfg` 槽位只能放一个端口。旧代码 `iface.ports.setdefault("cfg", cf[0])`
    只取 `cf[0]`，其余 cfg 口**静默丢弃** —— 它们会落进
    `out_of_scope_ports` 被 tie 成 `1'b0`。

    症状隐蔽：`out_of_scope_ports` 本来就是"未建模端口"清单，多一条看起来
    无害；而 harness 报告 `errs=0` 照常通过。真实代价：

      * 该口永远保持 `1'b0`（tie 值），而它**影响数据通路**；
      * 使用者在 `cfg_values` 里写它的名字会得到「端口不存在」，更困惑
        —— 这个口明明在 RTL 里；
      * 报告没有任何提示说"少了一个配置口"。

    fixture 三个 cfg 口（`cfg_mode` / `cfg_en` / `cfg_bypass`），修前只
    识别两个。
    """
    from fpga_toolbox.generic_iface import classify_generic
    from fpga_toolbox.registry import call_tool

    ports = [
        {"name": "cfg_mode", "direction": "input", "width": 4},
        {"name": "cfg_en", "direction": "input", "width": 1},
        {"name": "cfg_bypass", "direction": "input", "width": 1},
        {"name": "out_valid", "direction": "output", "width": 1},
        {"name": "out_data", "direction": "output", "width": 16},
    ]
    ifaces = classify_generic(ports)
    seen = set()
    for i in ifaces:
        seen |= set(i.cfg_ports or [])
    for want in ("cfg_mode", "cfg_en", "cfg_bypass"):
        assert want in seen, (
            f"cfg 口 {want} 被丢弃了 —— 同组的多个 cfg 口只有一个会进 "
            f"role_map，其余必须进 cfg_ports。识别到的: {sorted(seen)}")

    # 端到端：emit_harness 里三个口都要被驱动
    rtl = """module mm (
  input  logic       clk, input logic rst_n,
  input  logic [1:0] cfg_mode, input logic cfg_en, input logic cfg_bypass,
  output logic [7:0] out_data, output logic out_valid
);
  assign out_valid = cfg_en;
  assign out_data  = {5'b0, cfg_mode} + (cfg_bypass ? 8'd32 : 8'd0);
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        f = tdp / "mm.sv"
        f.write_text(rtl)
        r = call_tool("emit_harness",
                      {"rtl_file": str(f), "out_dir": str(tdp / "out"),
                       "include_deps": False,
                       "cfg_values": {"cfg_mode": 1, "cfg_bypass": 1}})
        assert r["ok"], r.get("error")
        sv = (Path(r["data"]["artifacts"]["sv_harness"]).read_text(encoding="utf-8"))
        for port in ("cfg_mode", "cfg_en", "cfg_bypass"):
            assert f"h_{port} <=" in sv, (
                f"{port} 没有被驱动 —— 它会被 out_of_scope tie 成 1'b0，"
                f"而用户以为已经用 cfg_values 配好了: "
                f"{[ln for ln in sv.splitlines() if port in ln][:5]}")
        # `cfg_table` 也必须列出全部三个口（表格漏报比不生成更危险，
        # 因为用户照着表核对，看不见的口会一直保持保活值）
        tbl = Path(r["data"]["artifacts"]["cfg_table"]).read_text(encoding="utf-8")
        for port in ("cfg_mode", "cfg_en", "cfg_bypass"):
            assert port in tbl, f"cfg 端口表里缺少 {port}"


def test_clock_and_reset_are_not_interface_members() -> None:
    """时钟/复位由 clocks/resets 单独报告，不能混进接口成员列表。

    若混进去，LLM 会以为时钟是它要驱动或采样的一部分，而时钟是 TB 自己
    产生的 —— 这种混淆会直接导致生成的激励结构错误。
    """
    ports = _ports(
        ("clk", "input", 1), ("rst_n", "input", 1),
        ("s_valid", "input", 1), ("s_ready", "output", 1),
        ("start", "input", 1), ("done", "output", 1),
    )
    ifaces = classify_generic(ports)
    members = set()
    for g in ifaces:
        members.update(g.members)
    assert "clk" not in members, f"时钟不能成为接口成员: {members}"
    assert "rst_n" not in members, f"复位不能成为接口成员: {members}"


# ---------------------------------------------------------------------------
# 6. 多通道各自成组（双向设计）
# ---------------------------------------------------------------------------
def test_separate_channels_stay_separate() -> None:
    """`s_*` 与 `m_*` 是两个真实接口，不能合并成一个。

    双向设计（如桥接器两侧）里两组信号前缀不同、方向相反。合并会让 LLM
    以为只有一个握手，只驱动一半端口。
    """
    ports = _ports(
        ("s_valid", "input", 1), ("s_ready", "output", 1), ("s_data", "input", 16),
        ("m_valid", "output", 1), ("m_ready", "input", 1), ("m_data", "output", 16),
    )
    hs = [g for g in classify_generic(ports) if g.kind == "handshake"]
    groups = sorted(g.group for g in hs)
    assert groups == ["m", "s"], f"两个通道必须各自成组: {groups}"
    by = {g.group: g for g in hs}
    assert by["s"].ports["valid"] == "s_valid" and by["s"].ports["ready"] == "s_ready"
    assert by["m"].ports["valid"] == "m_valid" and by["m"].ports["ready"] == "m_ready"


# ---------------------------------------------------------------------------
# 7. 端到端：extract_interfaces 必须把结论交给调用方
# ---------------------------------------------------------------------------
def test_extract_interfaces_exposes_generic_interfaces() -> None:
    """**决定性判据**：`extract_interfaces` 返回体里必须有通用接口结论。

    只实现 `classify_generic` 而不接到工具返回体，LLM 依然看不到 —— 这正是
    "函数写了但没接线"的形态（本仓库历史上栽过：测函数不等于测接线）。
    """
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "custom_top.sv"
        f.write_text(_CUSTOM_DUT, encoding="utf-8")
        r = call_tool("extract_interfaces", {"rtl_file": str(f)})
        assert r["ok"], r.get("error")
        mod = r["data"]["modules"][0]
        assert "generic_interfaces" in mod, (
            f"返回体缺 generic_interfaces: {sorted(mod.keys())}")
        gifs = mod["generic_interfaces"]
        kinds = {g["kind"] for g in gifs}
        assert {"handshake", "mem_port", "ctrl_status"} <= kinds, (
            f"三类接口都要识别出来: {kinds}")
        # 每类都必须带 role_map / evidence / drive_hint（LLM 直接消费这三项）
        for g in gifs:
            assert g.get("role_map"), g
            assert g.get("evidence"), g
            assert g.get("drive_hint"), g
        # `unanchored_ports` 只剩时钟/复位（它们单独在 clocks/resets 里报）
        un = {p["name"] for p in (mod.get("unanchored_ports") or [])}
        assert un <= {"clk", "rst_n"}, (
            f"所有功能端口都应被某个接口解释，实际未解释: {un}")


# ---------------------------------------------------------------------------
# 8. 标准总线端口不重复报成通用接口
# ---------------------------------------------------------------------------
def test_standard_bus_ports_are_not_double_reported() -> None:
    """已被标准总线绑定的端口不能又被报成自定义握手。

    AXI4 的 `awvalid`/`awready` 结构上就是握手。若不排除已绑定端口，
    调用方会看到"标准 AXI4 接口 + 一个自定义握手"，重复且误导。
    """
    ports = _ports(
        ("clk", "input", 1),
        ("awvalid", "input", 1), ("awready", "output", 1), ("awaddr", "input", 32),
        ("start", "input", 1), ("done", "output", 1),
    )
    # 模拟标准总线已占用 AW 通道
    claimed = {"awvalid", "awready", "awaddr"}
    ifaces = classify_generic(ports, claimed=claimed)
    assert not [g for g in ifaces if g.kind == "handshake"], (
        f"已绑定到标准总线的端口不该重复报成握手: "
        f"{[(g.kind, g.ports) for g in ifaces]}")
    # 而未绑定的控制口仍要被识别
    assert [g for g in ifaces if g.kind == "ctrl_status"], (
        f"未绑定的控制口仍要识别: {[g.kind for g in ifaces]}")


# ---------------------------------------------------------------------------
# 9. unanchored 只报真正没解释的端口
# ---------------------------------------------------------------------------
def test_unanchored_reports_only_truly_unknown_ports() -> None:
    """`summarize_unanchored` 只报既不属于标准总线、也没被通用接口识别的端口。

    这是 LLM 判断"还有哪个口我不知道怎么驱动"的唯一依据。报了已解释的端口
    会让它重复劳动；漏报未解释的会让它漏掉激励。
    """
    ports = _ports(
        ("s_valid", "input", 1), ("s_ready", "output", 1), ("s_data", "input", 32),
        ("mystery_in", "input", 7),     # 真正无法归类的
    )
    ifaces = classify_generic(ports)
    un = summarize_unanchored(ports, ifaces)
    names = {p["name"] for p in un}
    assert names == {"mystery_in"}, f"只该报真正未解释的端口: {names}"
    # 未识别端口必须保留方向/位宽（LLM 需要这些才能兜底驱动）
    row = un[0]
    assert row["direction"] == "input" and row["width"] == 7, row


def main() -> int:
    # **逐个显式登记**：scripts/check_zero_eda.py 用正则
    # `^[ \t]+(test_\w+)\s*\(` 静态扫描 main() 里的语句式调用，写成
    # 列表+循环会让它扫到 0 个并让 zero-EDA job 变红。
    print("== test_valid_ready_handshake_is_recognized ==")
    test_valid_ready_handshake_is_recognized()
    print("== test_memory_port_is_recognized ==")
    test_memory_port_is_recognized()
    print("== test_control_status_port_is_recognized ==")
    test_control_status_port_is_recognized()
    print("== test_one_sided_handshake_is_reported_not_invented ==")
    test_one_sided_handshake_is_reported_not_invented()
    print("== test_clock_and_reset_are_not_interface_members ==")
    test_clock_and_reset_are_not_interface_members()
    print("== test_separate_channels_stay_separate ==")
    test_separate_channels_stay_separate()
    print("== test_extract_interfaces_exposes_generic_interfaces ==")
    test_extract_interfaces_exposes_generic_interfaces()
    print("== test_standard_bus_ports_are_not_double_reported ==")
    test_standard_bus_ports_are_not_double_reported()
    print("== test_unanchored_reports_only_truly_unknown_ports ==")
    test_unanchored_reports_only_truly_unknown_ports()
    print("== test_all_cfg_ports_in_one_group_are_preserved ==")
    test_all_cfg_ports_in_one_group_are_preserved()
    print("ALL test_generic_iface.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Agent 友好的波形诊断器（waveform_diag.py）。

覆盖三个真实能力：
  1. **X/Z 传播点** —— 首个未知值出现在哪个信号/时刻（X 是仿真失败最常见根因）
  2. **握手死锁窗口** —— VALID 拉高后 READY 从未拉高（DUT 流控实现问题）
  3. **恒定信号** —— 整个窗口从未翻转（疑似常量/未驱动）

全部用**内联 VCD 夹具**，不依赖任何 EDA 工具（VCD 是文本格式）。
"""

from __future__ import annotations

import sys
import tempfile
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402

#: 带 X 污染 + 握手死锁的最小 VCD
# 注意 id code 必须避开 `#`（时间戳前缀），否则 `#0` 时间标记与 `#` 信号 id 冲突
VCD_DEADLOCK = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 1 " tvalid $end
$var wire 1 # tready $end
$var wire 8 $ data $end
$upscope $end
$enddefinitions $end
#0
0!
0"
0#
bx $
#10
1!
#20
0!
#30
1!
1"
#40
0!
#50
1!
#60
0!
#70
1!
#80
0!
"""

#: 健康握手（tready 会拉高，无死锁、无 X）
VCD_HEALTHY = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 1 " tvalid $end
$var wire 1 # tready $end
$upscope $end
$enddefinitions $end
#0
0!
0"
0#
#10
1!
#20
0!
#30
1!
1"
#40
0!
#50
1!
1#           tready 拉高 -> 握手完成
#60
0!
0"
"""


def test_waveform_tool_registered() -> None:
    """diagnose_waveform 必须通过 registry / MCP 暴露。"""
    print("coverage: diagnose_waveform registered as a tool")
    r = call_tool("diagnose_waveform", {"waveform_path": "/nonexistent.vcd"})
    assert r["tool"] == "diagnose_waveform", r
    assert r["ok"] is False and "not found" in (r.get("error") or ""), r


def test_x_propagation_detection() -> None:
    """首个 X/Z 传播点必须带信号名与时刻。"""
    print("coverage: X/Z propagation detection")
    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "x.vcd"
        vcd.write_text(VCD_DEADLOCK, encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd)})
        assert r["ok"], r.get("error")
        xp = r["data"]["x_propagation"]
        assert xp["count"] >= 1, xp
        first = xp["first"][0]
        assert first["signal"].endswith("data"), first
        assert first["time"] == 0, first
        assert first["value"].lower().startswith("x"), first
        assert "根因" in xp["interpretation"] or "追溯" in xp["interpretation"], xp["interpretation"]


def test_handshake_deadlock_detection() -> None:
    """VALID 拉高后 READY 从未拉高 -> 必须报死锁窗口。"""
    print("coverage: handshake deadlock detection")
    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "dead.vcd"
        vcd.write_text(VCD_DEADLOCK, encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd)})
        h = r["data"]["handshake_deadlocks"]
        assert h["count"] == 1, h
        w = h["windows"][0]
        assert w["valid_signal"].endswith("tvalid"), w
        assert w["valid_high_since"] == 30, w
        assert w["ready_signal"].endswith("tready"), w
        assert "死锁" in h["interpretation"], h["interpretation"]


def test_healthy_handshake_no_false_positive() -> None:
    """tready 会拉高的健康波形必须**不**报死锁（防假阳性）。"""
    print("coverage: healthy handshake -> no false deadlock")
    with tempfile.TemporaryDirectory() as td:
        vcd = Path(td) / "ok.vcd"
        vcd.write_text(VCD_HEALTHY, encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd)})
        h = r["data"]["handshake_deadlocks"]
        assert h["count"] == 0, h
        assert r["data"]["x_propagation"]["count"] == 0, r["data"]["x_propagation"]


def test_fst_is_rejected_with_guidance() -> None:
    """FST 是二进制格式，必须给可操作错误而不是解码异常。"""
    print("coverage: FST rejected with actionable guidance")
    with tempfile.TemporaryDirectory() as td:
        fst = Path(td) / "w.fst"
        fst.write_bytes(b"FSTheader\x00\x00")  # 任意二进制
        r = call_tool("diagnose_waveform", {"waveform_path": str(fst)})
        assert r["ok"] is False, r
        err = (r.get("error") or "").lower()
        assert "vcd" in err and ("convert" in err or "waveform_format" in err), r.get("error")
        assert "traceback" not in err, err


def test_missing_path_is_structured_error() -> None:
    """空路径与不存在的路径都要给结构化错误。"""
    print("coverage: missing waveform path -> structured error")
    empty = call_tool("diagnose_waveform", {"waveform_path": ""})
    assert empty["ok"] is False and "required" in (empty.get("error") or ""), empty
    miss = call_tool("diagnose_waveform", {"waveform_path": "/no/such.vcd"})
    assert miss["ok"] is False and "not found" in (miss.get("error") or ""), miss



def test_apb_handshake_deadlock_detection() -> None:
    """APB 死锁：PSEL 拉高后 PREADY 从未拉高。

    APB 是三信号协议（PSEL+PENABLE 构成请求、PREADY 应答），与 AXI 的
    VALID/READY 两信号握手不同。旧实现的过滤器只收集以 VALID/READY 结尾的
    信号，APB 的 psel/penable/pready 全被排除 -> APB 死锁检测完全不工作。
    """
    print("coverage: APB handshake deadlock detection")
    lines = [
        "$timescale 1ns $end",
        "$scope module tb $end",
        '$var wire 1 ! clk $end',
        '$var wire 1 ' + '"' + ' psel $end',
        "$var wire 1 # penable $end",
        '$var wire 1 $ pready $end',
        "$upscope $end",
        "$enddefinitions $end",
        "#0",
        "0!",
        "0" + '"',
        "0#",
        "0$",
        "#10",
        "1!",
        "#20",
        "0!",
        "#30",
        "1!",
        "1" + '"',
        "1#",
        "#40",
        "0!",
        "#50",
        "1!",
        "#60",
        "0!",
    ]
    with tempfile.TemporaryDirectory() as td:
        vcd_path = Path(td) / "apb.vcd"
        vcd_path.write_text("\n".join(lines), encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd_path)})
        h = r["data"]["handshake_deadlocks"]
        assert h["count"] == 1, h
        w = h["windows"][0]
        assert w["valid_signal"].endswith("psel"), w
        assert w["valid_high_since"] == 30, w
        assert w["ready_signal"].endswith("pready"), w


def test_apb_healthy_no_false_positive() -> None:
    """PREADY 会拉高的健康 APB 必须不报死锁。"""
    print("coverage: APB healthy handshake -> no false deadlock")
    lines = [
        "$timescale 1ns $end",
        "$scope module tb $end",
        '$var wire 1 ! clk $end',
        '$var wire 1 ' + '"' + ' psel $end',
        "$var wire 1 # penable $end",
        '$var wire 1 $ pready $end',
        "$upscope $end",
        "$enddefinitions $end",
        "#0",
        "0!",
        "0" + '"',
        "0#",
        "0$",
        "#10",
        "1!",
        "#20",
        "0!",
        "#30",
        "1!",
        "1" + '"',
        "1#",
        "#40",
        "0!",
        "#50",
        "1!",
        "1$",
        "#60",
        "0!",
        "0" + '"',
        "0#",
    ]
    with tempfile.TemporaryDirectory() as td:
        vcd_path = Path(td) / "apb_ok.vcd"
        vcd_path.write_text("\n".join(lines), encoding="utf-8")
        r = call_tool("diagnose_waveform", {"waveform_path": str(vcd_path)})
        h = r["data"]["handshake_deadlocks"]
        assert h["count"] == 0, h



def test_ready_of_strips_common_channel_prefixes() -> None:
    """_ready_of 必须剥掉常见的**多段通道前缀**。

    真实 RTL 里 VALID 名常带通道前缀（axi_awvalid / axi_bvalid / u_tvalid）。
    旧实现只剥 s_/m_ + axis 一段前缀，`axi_awvalid` 这类裸 axi_ 前缀查不到 ->
    返回 None -> 明明同时查了 READY 仍漏报死锁（实测 axi_awvalid@10 拉高、
    axi_awready 从未拉高却检不出）。改为逐段剥前缀直到命中表项。
    """
    print("coverage: _ready_of strips multi-segment channel prefixes")
    from fpga_toolbox.waveform_diag import _ready_of
    cases = {
        "axi_awvalid": "AWREADY",
        "axi_bvalid": "BREADY",
        "axi_rvalid": "RREADY",
        "u_tvalid": "TREADY",
        "axis_tvalid": "TREADY",
        "s_axi_bvalid": "BREADY",
        "m_axis_tvalid": "TREADY",
        "tvalid": "TREADY",
        "bvalid": "BREADY",
    }
    for sig, want in cases.items():
        got = _ready_of(sig)
        assert got == want, (sig, got, want)
    # APB 信号无 VALID/READY 对，返回 None 是正确的
    assert _ready_of("psel") is None
    assert _ready_of("pready") is None



# --- P1-2 协议事务级摘要 ---

_AXI_TXN_VCD = """$scope module tb $end
$var wire 1 ! s_axi_awvalid $end
$var wire 1 " s_axi_awready $end
$var wire 1 # s_axi_wvalid $end
$var wire 1 $ s_axi_wready $end
$var wire 1 % s_axi_bvalid $end
$var wire 1 & s_axi_bready $end
$upscope $end
$enddefinitions $end
$dumpvars
#0
0!
1"
0#
1$
0%
1&
$end
#10
1!
#12
0!
#20
1!
#30
0!
#40
1!
#50
0!
#60
1#
#62
0#
#70
1%
#72
0%
"""


def test_protocol_transactions_axi4_without_eda(tmp_path) -> None:
    """P1-2：把 AXI 波形解成事务级摘要（纯文本，零 EDA 依赖）。

    已有三个 ``_find_*_deadlocks`` 只在**出错**时给结论。但用户拿着正常跑完的
    波形最常问的是「跑通了几笔、每笔多慢、哪个通道最慢」—— 这从日志和裸波形
    都看不出。本测试锁住事务解码的三个核心点。

    实现过程中抓到两个真 bug（都不写测试就发现不了）：

    1. **通道查表用了完整 base**：`_AXI_CHANNELS.get('s_axi_awvalid')` 恒为
       None（键是裸名 `awvalid`），导致整个 AXI 解码恒为 `unknown`。
    2. **READY 通道前缀剥离错误**：用 `ready_key`（`awready`）去截
       `s_axi_awready` 只剩 `s_axi_`，与 VALID 的 `s_axi_aw` 永不相等，
       `channels` 全空。
    3. 还有一个**子串陷阱**：`s_axi_awready`.endswith('wready') 为 **True**
       （`awready` 末尾就是 `wready`），所以 W 通道会错配到 AW 的 ready。
    """
    from fpga_toolbox.waveform_scan import _find_protocol_transactions, _scan

    vcd = tmp_path / "axi.vcd"
    vcd.write_text(_AXI_TXN_VCD, encoding="utf-8")
    scan = _scan(vcd, None, None)
    txn = _find_protocol_transactions(scan)

    assert txn["protocol"] == "axi4", txn
    assert set(txn["channels"]) == {"AW", "W", "B"}, txn["channels"]
    # AW 有 3 次 VALID 上升沿，READY 常高 -> 3 笔完成
    assert txn["channels"]["AW"]["completed"] == 3, txn["channels"]["AW"]
    assert txn["channels"]["W"]["completed"] == 1, txn["channels"]["W"]
    assert txn["channels"]["B"]["completed"] == 1, txn["channels"]["B"]
    assert txn["total_completed"] == 5, txn

    # **通道配对必须精确**：W 的 ready 绝不能是 awready（子串陷阱）
    assert txn["channels"]["AW"]["ready_signal"].endswith("awready"), txn["channels"]
    assert txn["channels"]["W"]["ready_signal"].endswith("wready"), (
        f"W channel must pair with wready, got {txn['channels']['W']['ready_signal']} "
        f"('awready' also ends with 'wready' -- a real substring trap)")
    assert txn["channels"]["B"]["ready_signal"].endswith("bready"), txn["channels"]
    # 每笔事务都要有延迟数据（这里 READY 常高，同拍完成 -> 全 0）
    for ch in txn["channels"].values():
        assert len(ch["latencies"]) == ch["completed"], ch

    # 反证：没有握手信号的波形 -> unknown，且明确说明「不是零事务」
    plain = tmp_path / "plain.vcd"
    plain.write_text(
        "$scope module tb $end\n$var wire 1 ! clk $end\n$upscope $end\n"
        "$enddefinitions $end\n$dumpvars\n#0\n0!\n$end\n#5\n1!\n",
        encoding="utf-8")
    txn2 = _find_protocol_transactions(_scan(plain, None, None))
    assert txn2["protocol"] == "unknown", txn2
    assert txn2["channels"] == {} and txn2["total_completed"] == 0, txn2
    assert "NOT a claim that zero" in txn2["transaction_note"], txn2["transaction_note"]


def test_protocol_transactions_apb_without_eda(tmp_path) -> None:
    """P1-2：APB 事务解码（PSEL & PENABLE & PREADY 同拍高 = 一笔完成）。"""
    from fpga_toolbox.waveform_scan import _find_protocol_transactions, _scan

    vcd = tmp_path / "apb.vcd"
    vcd.write_text(
        "$scope module tb $end\n"
        "$var wire 1 ! psel $end\n"
        "$var wire 1 \" penable $end\n"
        "$var wire 1 # pready $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "#0\n0!\n0\"\n0#\n$end\n"
        "#10\n1!\n"        # PSEL high
        "#12\n1\"\n"        # PENABLE high (ready still low -> wait state)
        "#14\n1#\n"        # PREADY high -> one completed transfer
        "#16\n0!\n0\"\n0#\n",
        encoding="utf-8")
    txn = _find_protocol_transactions(_scan(vcd, None, None))
    assert txn["protocol"] == "apb", txn
    assert txn["total_completed"] == 1, txn
    assert txn["channels"]["APB"]["completed"] == 1, txn["channels"]


def test_diagnose_waveform_includes_transactions(tmp_path) -> None:
    """事务摘要必须出现在 diagnose_waveform 的输出里（否则等于没接）。"""
    from fpga_toolbox.registry import call_tool

    vcd = tmp_path / "axi.vcd"
    vcd.write_text(_AXI_TXN_VCD, encoding="utf-8")
    r = call_tool("diagnose_waveform", {"waveform_path": str(vcd)})
    assert r["ok"] is True, r
    assert "protocol_transactions" in r["data"], sorted(r["data"])
    t = r["data"]["protocol_transactions"]
    assert t["protocol"] == "axi4" and t["total_completed"] == 5, t


def test_fst_transparent_conversion_via_env_converter(tmp_path) -> None:
    """P1-2 FST 透明回退：给了转换器就自动转换并诊断，结果标注来源。

    为什么必须做这个回退：FST 是 Verilator ``--trace-fst`` 的推荐格式（比 VCD
    小一个数量级），用户手里大量波形是 FST。过去工具直接 err_result 拒绝、
    让用户自己找 fst2vcd —— 等于把波形诊断挡在门外。

    本机两个 Verilator 安装**都没装** fst2vcd（只用发行版 tarball 提供），
    所以这里用桩脚本模拟，验证链路本身而非依赖环境。
    """
    import os
    import stat

    from fpga_toolbox.registry import call_tool

    converter = tmp_path / "fake_fst2vcd.py"
    converter.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('-o') + 1]\n"
        "open(out, 'w').write(%r)\n" % _AXI_TXN_VCD,
        encoding="utf-8")
    converter.chmod(converter.stat().st_mode | stat.S_IXUSR)

    fst = tmp_path / "wave.fst"
    fst.write_bytes(b"fake fst binary")

    old = os.environ.get("FPGA_TOOLBOX_FST2VCD")
    os.environ["FPGA_TOOLBOX_FST2VCD"] = str(converter)
    try:
        r = call_tool("diagnose_waveform", {"waveform_path": str(fst)})
    finally:
        if old is None:
            os.environ.pop("FPGA_TOOLBOX_FST2VCD", None)
        else:
            os.environ["FPGA_TOOLBOX_FST2VCD"] = old

    assert r["ok"] is True, r
    d = r["data"]
    assert d["converted_from"] == "fst", d
    # `waveform` 必须指向**原始**文件（临时 VCD 已删除，指向它就是失效路径）
    assert d["waveform"].endswith("wave.fst"), d["waveform"]
    assert "transparently converted" in (d["conversion_note"] or ""), d
    assert d["protocol_transactions"]["total_completed"] == 5, d["protocol_transactions"]


def test_fst_without_converter_is_actionable_error(tmp_path) -> None:
    """找不到转换器时必须给**可操作**错误（含环境变量名），不是一句 Unsupported。"""
    import os
    import shutil

    from fpga_toolbox.registry import call_tool

    fst = tmp_path / "wave.fst"
    fst.write_bytes(b"fake fst binary")
    old_env = os.environ.pop("FPGA_TOOLBOX_FST2VCD", None)
    real_which = shutil.which
    shutil.which = lambda c, *a, **k: (None if c in ("fst2vcd", "verilator")
                                       else real_which(c, *a, **k))
    try:
        r = call_tool("diagnose_waveform", {"waveform_path": str(fst)})
    finally:
        shutil.which = real_which
        if old_env is not None:
            os.environ["FPGA_TOOLBOX_FST2VCD"] = old_env
    assert r["ok"] is False, r
    assert "E095" in {x["code"] for x in r["diagnostics"]}, r["diagnostics"]
    assert "FPGA_TOOLBOX_FST2VCD" in r["error"], (
        f"the error must name the env var that enables conversion, got {r['error']!r}")
    assert r["data"]["converter_found"] is False, r["data"]



# ---------------------------------------------------------------------------
# 大 VCD 扫描性能：热点必须是"每名字一次"而不是"每行一次"
# ---------------------------------------------------------------------------
def test_scan_hotpath_caching_preserves_results():
    """扫描优化用的缓存必须**不改变结果**。

    审计指出的瓶颈：「waveform_diag.py 用纯 Python 扫描明文 VCD...大项目跑
    数万拍后波形体积可达数百 MB 到数 GB，容易成为耗时和内存瓶颈」。

    profile 实测（71MB VCD / 60 信号 / 180 万条值变化行）：
      * `_is_reset_name` 被调用 **180 万次**，内部 3420 万次 `str.endswith`，
        累计 5.5s（占总耗时 26%）—— 而信号名只有几十个；
      * `endswith(("VALID","READY",...))` 每行都算一次。

    加缓存后 7.05s -> 2.93s（2.4 倍）。但**优化绝不能改变判定结果** ——
    这两条判据决定"该信号的 X 是否合法"和"是否参与死锁检测"，判错会直接
    让诊断结论失真。所以本测试逐条核对缓存前后语义。
    """
    from fpga_toolbox.waveform_scan import _is_reset_name

    for nm in ("rst_n", "rstn", "reset_n", "resetn", "aresetn", "presetn",
               "sys_rst_n", "p_rst_n"):
        assert _is_reset_name(nm) is True, f"{nm} 应判为 active-low 复位"
    for nm in ("rst", "reset", "areset", "preset", "sys_rst", "core_rst"):
        assert _is_reset_name(nm) is False, f"{nm} 应判为 active-high 复位"
    for nm in ("clk", "data", "valid", "ready", "my_rst_data", "reset_done"):
        assert _is_reset_name(nm) is None, f"{nm} 不该被判成复位"
    for _ in range(3):
        assert _is_reset_name("rst_n") is True
        assert _is_reset_name("clk") is None


def test_scan_results_are_deterministic(tmp_path):
    """同一份 VCD 扫两遍必须得到完全一致的结果（缓存不得引入状态污染）。

    缓存在模块级 dict 里跨调用存活。若缓存键设计有误（例如只按 basename
    缓存而不同 scope 下同名信号语义不同），第二次扫描就会拿到错的结果 ——
    这类 bug 只在"连续诊断两个波形"时才暴露，最难排查。
    """
    from fpga_toolbox.waveform_scan import _scan

    vcd = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 1 \" rst_n $end
$var wire 1 # data $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0\"
0#
$end
#5
1!
#10
1\"
1#
#15
0!
#20
1!
0#
"""
    f = tmp_path / "w.vcd"
    f.write_text(vcd, encoding="utf-8")
    a = _scan(f, None, None)
    b = _scan(f, None, None)
    assert a["toggles"] == b["toggles"], (a["toggles"], b["toggles"])
    assert a["signals"] == b["signals"], "signals 不一致"
    assert a["prev_value"] == b["prev_value"], "prev_value 不一致"
    assert a["max_time_seen"] == b["max_time_seen"], (
        a["max_time_seen"], b["max_time_seen"])
    _data_id = next(k for k, v in a["signals"].items() if v["name"] == "data")
    assert a["toggles"].get(_data_id) == 2, a["toggles"]


def test_scan_reports_transition_truncation():
    """变迁历史被截断时必须透传 `transitions_truncated`，不能静默。

    截断会让"跑到末尾才死锁"这个最典型的场景漏报。若工具静默地少存了
    变迁，用户会拿到 "no deadlock found" 却不知道判据其实没跑完 ——
    假阴性比报错更危险。
    """
    import tempfile as _tf
    from pathlib import Path as _P

    from fpga_toolbox import waveform_scan as ws

    vcd_lines = ["$timescale 1ns $end", "$scope module tb $end",
                 "$var wire 1 ! clk $end", '$var wire 1 " awvalid $end',
                 "$upscope $end", "$enddefinitions $end", "#0", "$dumpvars",
                 '0!', '0"', "$end"]
    t = 1
    for i in range(ws._MAX_TRANSITIONS_PER_SIGNAL + 10):
        vcd_lines.append(f"#{t}")
        vcd_lines.append("1!" if i % 2 == 0 else "0!")
        vcd_lines.append('1"' if i % 2 == 0 else '0"')
        t += 1

    with _tf.TemporaryDirectory() as td:
        f = _P(td) / "trunc.vcd"
        f.write_text("\n".join(vcd_lines) + "\n", encoding="utf-8")
        r = ws._scan(f, None, None)
        assert "transitions_truncated" in r, (
            f"返回体缺 transitions_truncated: {sorted(r.keys())}")
        assert r["transitions_truncated"], (
            "变迁数已超上限，必须报告截断而不是静默")
        blob = " ".join(r["transitions_truncated"]).lower()
        assert "awvalid" in blob, r["transitions_truncated"]


def main() -> int:
    test_waveform_tool_registered()
    test_x_propagation_detection()
    test_handshake_deadlock_detection()
    test_healthy_handshake_no_false_positive()
    test_fst_is_rejected_with_guidance()
    test_apb_handshake_deadlock_detection()
    test_apb_healthy_no_false_positive()
    test_ready_of_strips_common_channel_prefixes()
    test_missing_path_is_structured_error()
    # coverage_gate 测试需要 tmp_path fixture；在 __main__/runpy 下没有 pytest，
    # 手工建临时目录喂进去，确保 Layer 4 tracer 能 trace 到 coverage_gate.py。
    import tempfile as _tmpf
    with _tmpf.TemporaryDirectory() as _td:
        from pathlib import Path as _P
        _tdp = _P(_td)
        test_coverage_gate_pass_and_fail(_tdp)
        test_coverage_gate_parses_real_verilator_point_format(_tdp)
        test_coverage_gate_accepts_raw_coverage_dat(_tdp)
        test_parse_coverage_dat_binary_path(_tdp)
        test_detect_format_vcd_gz_not_dead_branch()
        test_scan_hotpath_caching_preserves_results()
        test_scan_reports_transition_truncation()
        test_scan_results_are_deterministic(_tdp)
        test_ahb_lite_deadlock_detected(_tdp)
        test_reset_window_detected(_tdp)
        test_vcd_gz_streaming(_tdp)
        test_signal_slice_markdown_ascii(_tdp)
        test_protocol_transactions_axi4_without_eda(_tdp)
        test_protocol_transactions_apb_without_eda(_tdp)
        test_diagnose_waveform_includes_transactions(_tdp)
        test_fst_transparent_conversion_via_env_converter(_tdp)
        test_fst_without_converter_is_actionable_error(_tdp)

        # 以下 8 个测试被定义但**从未登记进 main()** —— 意味着从未在 CI 或本地
        # 执行过。由 scripts/check_zero_eda.py 的「定义数 vs 登记数」对账发现。
        # 它们覆盖的都是真实修过的 bug（握手死锁 channel 前缀配对、stuck 信号
        # 检测永久返回 0、scope 截断等），不跑等于把回归防护丢掉。
        test_handshake_deadlock_real_case_still_detected(_tdp)
        test_handshake_deadlock_always_ready_not_false_positive(_tdp)
        test_handshake_deadlock_uppercase_prefix_not_missed(_tdp)
        test_apb_deadlock_channel_prefix_pairing(_tdp)
        test_ahb_non_idle_then_idle_not_deadlock(_tdp)
        test_ahb_real_deadlock_reports_signal_name_not_vcd_id(_tdp)
        test_stuck_signals_detects_never_toggling_signal(_tdp)
        test_stuck_signal_frozen_at_x_is_not_called_a_constant(_tdp)
        test_scope_full_chain_not_truncated(_tdp)
    print("\nALL WAVEFORM DIAG TESTS PASSED")
    return 0


def test_detect_format_vcd_gz_not_dead_branch():
    """x.vcd.gz 的 Path.suffix 只返回 '.gz'，早年 suffix in (..., '.vcd.gz') 是死分支。"""
    from pathlib import Path

    from fpga_toolbox.waveform_diag import _detect_format
    assert _detect_format(Path("dump.vcd")) == "vcd"
    # 核心修复：.vcd.gz 必须识别为 VCD（此前永远匹配不到 .vcd.gz -> 当不支持漏掉）
    assert _detect_format(Path("dump.vcd.gz")) == "vcd"
    assert _detect_format(Path("dump.fst")) == "fst"
    assert _detect_format(Path("dump.lxt2")) == "lxt2"


def test_ahb_lite_deadlock_detected(tmp_path):
    """AHB-Lite 死锁检测：真死锁要报，非死锁不能误报。

    旧实现两个 bug 互相叠加，而这个测试**固化了它们**（报出来的正是错的）：

      1. `non_idle_start` 在 HTRANS 回到 IDLE 时从不重置为 None（与 docstring
         所述行为相反），导致「短暂传输后回 IDLE、传输正常完成」仍被判死锁；
      2. 兜底分支 `ready_full = cand` 把 **VCD id 符号**（如 `'#'`）而非信号名
         `id_to_name[cand]` 写进报告 —— 旧测试的失败输出里 `ready_signal='#'`
         正是这个 bug 的现场证据。

    本测试用例的 VCD 里 HREADY 只在 t=0 有一条 `1#`（dumpvars 初始值），此后
    再无跳变 —— 即 HREADY **全程保持高**。t=20 的 NONSEQ 传输在 HREADY=1 下
    立即完成，**不是死锁**。旧代码只因「HREADY 在 non_idle_start 之后没有新
    跳变」就误报（它的当前态明明是高）。

    故拆成两个真用例：
      * held-high HREADY -> 不得报死锁（假阳性回归）；
      * HREADY 起始为低且从未拉高 -> 必须报死锁（真死锁回归）。
    """
    from fpga_toolbox.waveform_diag import diagnose_waveform

    # --- 场景 A：HREADY 全程保持高 -> 不是死锁 ---
    vcd_a = tmp_path / "ahb_ok.vcd"
    vcd_a.write_text(
        "$scope module tb $end\n"
        "$var wire 1 ! HCLK $end\n"
        "$var wire 2 \" HTRANS $end\n"
        "$var wire 1 # HREADY $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\nb00 \"\n1#\n$end\n"
        "#10 0!\n#20 1!\nb10 \"\n#30 0!\n#40 1!\n", encoding="utf-8")
    r_a = diagnose_waveform(str(vcd_a))
    dl_a = r_a["data"]["handshake_deadlocks"]["windows"]
    ahb_a = [d for d in dl_a if "AHB" in d.get("note", "")]
    assert not ahb_a, (
        "HREADY is held HIGH throughout, so the t=20 NONSEQ transfer completes "
        f"immediately -- NOT a deadlock. Old code mis-reported it because "
        f"non_idle_start was never reset to None on return-to-IDLE and it keyed "
        f"READY by the VCD id symbol. Got: {[d.get('ready_signal') for d in ahb_a]}")

    # --- 场景 B：HREADY 起始为低且从未拉高 -> 必须报死锁 ---
    vcd_b = tmp_path / "ahb_dead.vcd"
    vcd_b.write_text(
        "$scope module tb $end\n"
        "$var wire 1 ! HCLK $end\n"
        "$var wire 2 \" HTRANS $end\n"
        "$var wire 1 # HREADY $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\nb00 \"\n0#\n$end\n"
        "#20 1!\nb10 \"\n", encoding="utf-8")
    r_b = diagnose_waveform(str(vcd_b))
    dl_b = r_b["data"]["handshake_deadlocks"]["windows"]
    ahb_b = [d for d in dl_b if "AHB" in d.get("note", "")]
    assert ahb_b, f"expected a real AHB deadlock, got {[d.get('note') for d in dl_b]}"
    # 报告里的 READY 必须是**信号名**，不能是 VCD id 符号（如 '#')
    for d in ahb_b:
        assert not (len(d["ready_signal"]) == 1 and not d["ready_signal"].isalnum()), \
            f"ready_signal must be a signal name, got the VCD id symbol {d['ready_signal']!r}"
        # RTL 里的信号名本身就是大写 HREADY，报原名是对的；只要求它确实指向
        # HREADY（而不是 VCD id 符号或别的信号）。
        assert d["ready_signal"].split(".")[-1].lower() == "hready", \
            f"ready_signal should name the HREADY signal, got {d['ready_signal']!r}"


def test_reset_window_detected(tmp_path):
    """v0.7.8: 复位信号识别 + 释放时刻；复位期间 X 不当 bug。"""
    from fpga_toolbox.waveform_diag import diagnose_waveform
    vcd = tmp_path / "rst.vcd"
    vcd.write_text(
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 1 \" rst_n $end\n"
        "$var wire 8 # dbus $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\n0\"\nxxxxxxxx #\n$end\n"
        "#10 0!\n#20 1!\n1\"\n#30 0!\n#40 1!\n", encoding="utf-8")
    r = diagnose_waveform(str(vcd))
    rst = r["data"]["x_propagation"].get("reset")
    assert rst is not None
    assert rst["name"].endswith("rst_n")
    assert rst["release_time"] == 20


def test_vcd_gz_streaming(tmp_path):
    """v0.7.8: .vcd.gz 必须能被 gzip 流式解压诊断（此前 open() 读到二进制乱码）。"""
    import gzip

    from fpga_toolbox.waveform_diag import diagnose_waveform
    vcd = tmp_path / "gz.vcd.gz"
    data = (
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 1 \" en $end\n"
        "$var wire 1 # y $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\n0\"\n0# $end\n"
        "#10 0!\n#20 1!\n1\"\n#30 0!\n#40 1!\n"
    )
    with gzip.open(vcd, "wt", encoding="utf-8") as f:
        f.write(data)
    r = diagnose_waveform(str(vcd))
    assert r["ok"] is True, r.get("error")
    assert r["data"]["signal_count"] >= 1


def test_signal_slice_markdown_ascii(tmp_path):
    """v0.7.8: 信号切片导出 —— 给定时间窗 + 信号列表输出 Markdown/ASCII 波形。"""
    from fpga_toolbox.waveform_diag import diagnose_waveform
    vcd = tmp_path / "slice.vcd"
    vcd.write_text(
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 1 \" en $end\n"
        "$var wire 8 # dbus $end\n"
        "$upscope $end\n$enddefinitions $end\n$dumpvars\n"
        "1!\n0\"\nb00000000 #\n$end\n"
        "#10 0!\n#20 1!\n1\"\n#30 0!\n#40 1!\nb00001111 #\n#50 0!\n", encoding="utf-8")
    r = diagnose_waveform(str(vcd), signals=["clk", "en"])
    sl = r["data"].get("signal_slice")
    assert sl is not None
    assert sl["signals_found"] == ["clk", "en"]
    assert sl["signals_missing"] == []
    assert "### 波形切片" in sl["markdown"]
    assert "`clk`" in sl["markdown"]




def _gen_vcd(tmp_path, body: str, sigs: str) -> Path:
    """写一个最小合法 VCD（含 $dumpvars 初始值），供死锁/stuck 用例复用。"""
    vcd = tmp_path / "w.vcd"
    vcd.write_text(
        "$date\n t\n$end\n$timescale 1ns $end\n"
        f"$scope module tb $end\n{sigs}$upscope $end\n"
        "$enddefinitions $end\n" + body, encoding="utf-8")
    return vcd


def test_stuck_signals_detects_never_toggling_signal(tmp_path):
    """stuck_signals 必须能检出「初始化后从未翻转」的信号。

    三个叠加 bug 曾让 stuck_signals **永久返回 0**：
      1. toggles 把 t=0 的 $dumpvars 初始赋值也计为一次跳变 -> 从未变化的信号
         cnt==1，而判据是 cnt==0，两者永不相交（假阴性）；
      2. waveform_diag 用 scan["prev_value"] 取值，但 _scan() 从不返回该键 ->
         一旦 cnt==0 命中就是 KeyError（死代码 + 潜伏崩溃）；
      3. stuck 的 signals 过滤用层次全名比 basename，永远 False。
    """
    from fpga_toolbox.registry import call_tool
    sigs = ("$var wire 1 ! clk $end\n"
            "$var wire 1 \" never_toggles $end\n"
            "$var wire 1 # toggler $end\n")
    body = ("#0\n$dumpvars\n0!\n1\"\n0#\n$end\n"
            "#5\n1!\n#10\n0!\n#15\n1#\n#20\n0!\n#25\n0#\n#30\n1!\n#35\n1#\n")
    vcd = _gen_vcd(tmp_path, body, sigs)
    d = (call_tool("diagnose_waveform", {"waveform_path": str(vcd),
                                        "signals": ["never_toggles"]}).get("data") or {})
    stuck = d.get("stuck_signals") or {}
    names = [x["signal"] for x in stuck.get("signals", [])]
    assert any("never_toggles" in n for n in names), (
        f"a signal declared 1 and never toggled must be reported as stuck; "
        f"got count={stuck.get('count')} signals={names}")
    # the reported value must come from scan["prev_value"] (would KeyError before fix 2)
    ent = [x for x in stuck["signals"] if "never_toggles" in x["signal"]][0]
    assert ent.get("value") is not None, ent



def test_stuck_signal_frozen_at_x_is_not_called_a_constant(tmp_path):
    """冻结在 `x` 的信号不是"常量"——它没有值。

    旧 `stuck_signals.interpretation` 无条件写「可能是常量、未驱动或被
    optimize 掉了」。但一个从头到尾都是 `x` 的信号**不是常量**：读者会以为
    DUT 把它固定住了（设计意图），实际是没驱动 —— 排查方向完全相反。

    这与 218/219/220/221 同族：**未定义不是值**，在波形诊断层也要分开表述。

    判据（三条互相独立）：
      1. 恒定 X 的信号要标 `unknown=True`；
      2. 顶层 `unknown_count` 要数出它们；
      3. 措辞必须提到 X/Z 未驱动，**不得**只说是常量。
    反向（防"一律说成 X"）：恒定确定值的信号不得被标 unknown。
    """
    from fpga_toolbox.registry import call_tool

    sigs = ('$var wire 1 ! clk $end\n'
            '$var wire 8 " frozen_x $end\n'
            '$var wire 1 # frozen_zero $end\n')
    # frozen_x 只在 t=0 是 x 后再无赋值（VCD 省略 = 保持），frozen_zero 恒 0
    body = ("#0\n0!\nbxxxxxxxx \"\n0#\n"
            "#5\n1!\n#10\n0!\n#15\n1!\n")
    vcd = _gen_vcd(tmp_path, body, sigs)
    d = (call_tool("diagnose_waveform",
                   {"waveform_path": str(vcd)}).get("data") or {})
    stuck = d.get("stuck_signals") or {}
    by_name = {x["signal"]: x for x in stuck.get("signals", [])}
    fx = [v for k, v in by_name.items() if "frozen_x" in k]
    fz = [v for k, v in by_name.items() if "frozen_zero" in k]
    assert fx, f"frozen_x 应被检出为从未翻转: {stuck}"
    assert fz, f"frozen_zero 应被检出为从未翻转: {stuck}"

    # 1. X 的那个必须带 unknown 标记
    assert fx[0].get("unknown") is True, (
        f"恒定为 X 的信号没有标 unknown —— 会被读成\"常量\": {fx[0]}")
    # 2. 确定值那个**不得**被标 unknown（防"一律说成未驱动"）
    assert not fz[0].get("unknown"), (
        f"恒定确定值被误标成 unknown: {fz[0]}")
    # 3. 顶层计数与措辞
    assert stuck.get("unknown_count") == 1, (
        f"unknown_count 应为 1，实际 {stuck.get('unknown_count')}: {stuck}")
    interp = stuck.get("interpretation") or ""
    assert ("X/Z" in interp) or ("未驱动" in interp), (
        f"措辞没有区分 X/Z 未驱动与确定值常量: {interp}")


def test_handshake_deadlock_always_ready_not_false_positive(tmp_path):
    """常高 READY（always-ready slave）不得被误报成握手死锁。

    VCD 只在值变化时写一行。一个 t=0 拉高后**一直保持**的 TREADY/PREADY/HREADY，
    在 VALID 拉高（t=20）时不会产生新记录；旧判据
    `any(is_r and ct_r >= high_start)` 找不到 >= high_start 的跳变就误判死锁。
    """
    from fpga_toolbox.waveform_scan import _find_handshake_deadlocks, _scan
    sigs = ("$var wire 1 ! awvalid $end\n"
            "$var wire 1 \" awready $end\n")
    # awready 拉高一次后永久保持高；awvalid 在 t=20 才拉高
    body = ("#0\n$dumpvars\n0!\n0\"\n$end\n#5\n1\"\n#20\n1!\n")
    vcd = _gen_vcd(tmp_path, body, sigs)
    scan = _scan(vcd, None, None)
    dl = _find_handshake_deadlocks(scan)
    assert dl == [], (
        "an always-high READY must NOT be reported as a deadlock; got "
        f"{[(d['valid_signal'], d['ready_signal']) for d in dl]}")


def test_handshake_deadlock_real_case_still_detected(tmp_path):
    """真死锁（VALID 拉高、READY 一直为低）必须仍被检出（不因上面的修复漏掉）。"""
    from fpga_toolbox.waveform_scan import _find_handshake_deadlocks, _scan
    sigs = ("$var wire 1 ! awvalid $end\n"
            "$var wire 1 \" awready $end\n")
    # awready 起始为低且从未拉高 -> 真死锁
    body = ("#0\n$dumpvars\n0!\n0\"\n$end\n#20\n1!\n")
    vcd = _gen_vcd(tmp_path, body, sigs)
    scan = _scan(vcd, None, None)
    dl = _find_handshake_deadlocks(scan)
    assert len(dl) == 1, (
        f"a VALID high with a never-high READY IS a deadlock and must be reported; "
        f"got {[(d['valid_signal'], d['ready_signal']) for d in dl]}")


def test_handshake_deadlock_uppercase_prefix_not_missed(tmp_path):
    """大写前缀信号（S_AXI_AWVALID/S_AXI_AWREADY）的死锁不得漏报。

    旧实现的通道前缀 `chan` 没转小写（且重复赋值两次），而候选信号做了
    `.lower()`，导致大写前缀对永远配不上、真实死锁漏报。
    """
    from fpga_toolbox.waveform_scan import _find_handshake_deadlocks, _scan
    sigs = ("$var wire 1 ! S_AXI_AWVALID $end\n"
            "$var wire 1 \" S_AXI_AWREADY $end\n")
    body = ("#0\n$dumpvars\n0!\n0\"\n$end\n#20\n1!\n")
    vcd = _gen_vcd(tmp_path, body, sigs)
    scan = _scan(vcd, None, None)
    dl = _find_handshake_deadlocks(scan)
    assert len(dl) == 1, (
        "an uppercase-prefix VALID/READY deadlock must be detected; got "
        f"{[(d['valid_signal'], d['ready_signal']) for d in dl]}")
    assert dl[0]["ready_signal"].endswith("S_AXI_AWREADY"), dl[0]


def test_ahb_non_idle_then_idle_not_deadlock(tmp_path):
    """HTRANS 回到 IDLE 时 non_idle_start 必须重置，否则短暂传输被误报死锁。

    旧实现在 non_idle_start is None 时才赋值，HTRANS 回 IDLE(00) 从不重置，
    与 docstring「过滤掉 HTRANS 自身回到 IDLE 的情况」相反。实测
    「NONSEQ -> 回 IDLE、传输正常完成」被误报死锁。
    """
    from fpga_toolbox.waveform_scan import _find_ahb_deadlocks, _scan
    sigs = ("$var wire 1 ! HCLK $end\n"
            "$var wire 2 \" HTRANS $end\n"
            "$var wire 1 # HREADY $end\n")
    # HREADY 在 t=0 拉高后保持；HTRANS t=10 NONSEQ、t=20 回 IDLE（传输完成）
    body = ("#0\n$dumpvars\n0!\n1#\n$end\n"
            "#10\nb10 \"\n#20\nb00 \"\n")
    vcd = _gen_vcd(tmp_path, body, sigs)
    scan = _scan(vcd, None, None)
    dl = _find_ahb_deadlocks(scan)
    assert dl == [], (
        "HTRANS that returned to IDLE with HREADY already high is NOT a deadlock; "
        f"got {[(d['valid_signal'], d['ready_signal']) for d in dl]}")


def test_ahb_real_deadlock_reports_signal_name_not_vcd_id(tmp_path):
    """AHB 死锁报告里的 ready_signal 必须是信号名，不能是 VCD id 符号。

    旧兜底分支 `ready_full = cand` 写入的是 transitions 的键（VCD id，如 `'#'`），
    不是 id_to_name[cand]。
    """
    from fpga_toolbox.waveform_scan import _find_ahb_deadlocks, _scan
    sigs = ("$var wire 1 ! HCLK $end\n"
            "$var wire 2 \" HTRANS $end\n"
            "$var wire 1 # HREADY $end\n")
    # HREADY 起始为低且从未拉高 -> 真死锁；且 HREADY 不在同 scope（触发兜底分支）
    body = ("#0\n$dumpvars\n0!\n0#\n$end\n#20\nb10 \"\n")
    vcd = _gen_vcd(tmp_path, body, sigs)
    scan = _scan(vcd, None, None)
    dl = _find_ahb_deadlocks(scan)
    assert len(dl) == 1, f"expected a real AHB deadlock; got {dl}"
    rs = dl[0]["ready_signal"]
    assert rs.split(".")[-1].lower() == "hready", (
        f"ready_signal must name the HREADY signal, not the VCD id symbol; got {rs!r}")




def test_apb_deadlock_channel_prefix_pairing(tmp_path):
    """APB 死锁必须按**通道前缀**配对，支持 s_apb_psel/s_apb_pready。

    旧实现只在**同 scope** 内找 `{prefix}.pready`，配不上
    `s_apb_psel`/`s_apb_pready` 这类「前缀写在同一 basename 里」的常见命名
    （实测漏报）。同时锁：常高 PREADY（always-ready）不得误报。
    """
    from fpga_toolbox.waveform_scan import _find_apb_deadlocks, _scan

    # 真死锁：PSEL 拉高，PREADY 起始为低且从未拉高
    # VCD $var 格式：$var <type> <width> <ID> <NAME> $end（ID 在 NAME 之前）
    sigs = ("$var wire 1 ! s_apb_psel $end\n"
            '$var wire 1 " s_apb_penable $end\n'
            "$var wire 1 # s_apb_pready $end\n")
    # VCD 值变化行必须是「值+id」，裸数字会被解析器跳过
    body = ("#0\n$dumpvars\n0!\n0\"\n0#\n$end\n"
            "#10\n1!\n1\"\n#60\n")
    vcd = _gen_vcd(tmp_path, body, sigs)
    dl = _find_apb_deadlocks(_scan(vcd, None, None))
    assert len(dl) == 1, (
        "a PSEL high with a never-high PREADY (s_apb_ prefix) is a deadlock; "
        f"got {[(d['valid_signal'], d['ready_signal']) for d in dl]}")
    assert dl[0]["ready_signal"].endswith("s_apb_pready"), dl[0]

    # always-high PREADY -> 不得误报
    sigs2 = ("$var wire 1 ! s_apb_psel $end\n"
             "$var wire 1 # s_apb_pready $end\n")
    body2 = "#0\n$dumpvars\n0!\n1#\n$end\n#10\n1!\n"
    vcd2 = _gen_vcd(tmp_path, body2, sigs2)
    dl2 = _find_apb_deadlocks(_scan(vcd2, None, None))
    assert dl2 == [], (
        "an always-high PREADY must NOT be reported as a deadlock; got "
        f"{[(d['valid_signal'], d['ready_signal']) for d in dl2]}")


def test_scope_full_chain_not_truncated(tmp_path):
    """VCD 信号全名必须保留完整 scope 链，不能只取最后一级。

    旧实现 `scope_stack[-1]` 在深层嵌套（tb.u_mid.u_leaf.sig）时丢掉中间层级，
    得到 "u_leaf.sig"，与 tb 下的同名信号无法区分。
    """
    from fpga_toolbox.waveform_scan import _scan
    # 注意：_gen_vcd 已经包了一层 `tb` scope，这里只加 u_mid/u_leaf 两级
    sigs = ("$var wire 1 ! clk $end\n"
            "$scope module u_mid $end\n"
            "$scope module u_leaf $end\n"
            '$var wire 1 " sig $end\n'
            "$upscope $end\n$upscope $end\n")
    body = "#0\n$dumpvars\n0!\n0\"\n$end\n#5\n1!\n#10\n0!\n"
    vcd = _gen_vcd(tmp_path, body, sigs)
    scan = _scan(vcd, None, None)
    names = list(scan["id_to_name"].values())
    assert "tb.u_mid.u_leaf.sig" in names, (
        f"deep nesting must preserve the full scope chain; got {names}")
def test_coverage_gate_pass_and_fail(tmp_path):
    """v0.13.0: coverage_gate 解析 Verilator 覆盖率并强制最低门禁。"""
    from fpga_toolbox.coverage_gate import tool_coverage_gate
    cov = tmp_path / "coverage.txt"
    cov.write_text(
        "# SystemC::Coverage-3\nL 90 100\nT 80 100\nB 70 100\n", encoding="utf-8")
    # PASS: all above floors
    r = tool_coverage_gate(str(cov), min_line=90, min_toggle=80, min_branch=70)
    assert r["ok"] is True and r["data"]["passed"] is True
    # FAIL: line below floor
    r2 = tool_coverage_gate(str(cov), min_line=95)
    assert r2["ok"] is False and r2["data"]["violation_count"] >= 1
    # coverage_gate is registered as a tool
    from fpga_toolbox import TOOL_REGISTRY
    assert "coverage_gate" in TOOL_REGISTRY


def test_coverage_gate_parses_real_verilator_point_format(tmp_path):
    """v0.15.2: coverage_gate 必须解析 verilator_coverage --write 的真实格式。

    缺陷：旧解析器只认 ``L/T/B`` 汇总行和 ``"..."`` 点格式，而真实 Verilator 5.020
    的 ``verilator_coverage --write``（以及原始 coverage.dat）输出的是
    ``C '<\\x01 分隔的 keys>' <count>`` 行，kind 编码在 ``page`` 键的值里
    （``v_line``/``v_toggle``/``v_branch``），covered 的判定是 count > 0。
    旧解析器对这些真实报告一个点都匹配不到 → 永远 fail-closed，工具形同虚设。
    这里用一份真实采样（\\x01/\\x02 字节保留）做回归。
    """
    from fpga_toolbox.coverage_gate import tool_coverage_gate

    # 真实格式：C '<keys>' <count>，keys 内用 \x01 分隔、\x02 分隔 key/value。
    # 11 line 点（10 覆盖）、22 toggle 点（14 覆盖）、4 branch 点（3 覆盖）。
    real = (
        "# SystemC::Coverage-3\n"
        "C '\x01f\x02counter2.sv\x01l\x021\x01n\x0229\x01page\x02v_toggle/counter2\x01o\x02clk\x01h\x02TOP.tb_self.dut' 27\n"
        "C '\x01f\x02counter2.sv\x01l\x021\x01n\x0246\x01page\x02v_toggle/counter2\x01o\x02rst_n\x01h\x02TOP.tb_self.dut' 1\n"
        "C '\x01f\x02counter2.sv\x01l\x0211\x01n\x0225\x01page\x02v_branch/counter2\x01o\x02if\x01S\x0211\x01h\x02TOP.tb_self.dut' 1\n"
        "C '\x01f\x02counter2.sv\x01l\x0211\x01n\x0226\x01page\x02v_branch/counter2\x01o\x02else\x01h\x02TOP.tb_self.dut' 13\n"
        "C '\x01f\x02counter2.sv\x01l\x0211\x01n\x023\x01page\x02v_line/counter2\x01o\x02block\x01S\x0211\x01h\x02TOP.tb_self.dut' 14\n"
        "C '\x01f\x02counter2.sv\x01l\x023\x01n\x023\x01page\x02v_line/counter2\x01o\x02block\x01S\x023-4\x01h\x02TOP.tb_self.dut' 0\n"
        "C '\x01f\x02counter2.sv\x01l\x026\x01n\x023\x01page\x02v_line/counter2\x01o\x02block\x01S\x026\x01h\x02TOP.tb_self.dut' 14\n"
        "C '\x01f\x02tb_self.sv\x01l\x0210\x01n\x025\x01page\x02v_toggle/tb_self\x01o\x02clk\x01h\x02TOP.tb_self' 27\n"
        "C '\x01f\x02tb_self.sv\x01l\x0210\x01n\x025\x01page\x02v_toggle/tb_self\x01o\x02cnt[0]\x01h\x02TOP.tb_self' 0\n"
        "C '\x01f\x02tb_self.sv\x01l\x0210\x01n\x025\x01page\x02v_line/tb_self\x01o\x02block\x01S\x0210\x01h\x02TOP.tb_self' 10\n"
    )
    cov = tmp_path / "coverage.dat"
    cov.write_text(real, encoding="utf-8")

    r = tool_coverage_gate(str(cov), min_line=1, min_toggle=1, min_branch=1)
    assert r["ok"] is True and r["data"]["passed"] is True, r.get("error")
    m = r["data"]["metrics"]
    # line: 4 点，3 覆盖（count>0，含 1 个 count=0 的未覆盖点）；
    # toggle: 4 点，3 覆盖；branch: 2 点，2 覆盖
    assert m["line"]["total"] == 4 and m["line"]["covered"] == 3, m["line"]
    assert m["toggle"]["total"] == 4 and m["toggle"]["covered"] == 3, m["toggle"]
    assert m["branch"]["total"] == 2 and m["branch"]["covered"] == 2, m["branch"]
    # 旧解析器对这些真实报告 metrics 为空 → 必须能算出非零 total
    assert all(v["total"] > 0 for v in m.values())

    # 高门禁 → fail（line 75%、toggle 75% 低于 95%；branch 100% 通过）
    r2 = tool_coverage_gate(str(cov), min_line=95, min_toggle=95, min_branch=95)
    assert r2["ok"] is False and r2["data"]["violation_count"] == 2


def test_coverage_gate_accepts_raw_coverage_dat(tmp_path):
    """原始 coverage.dat（非文本）也能被 coverage_gate 解析（自动转文本）。"""
    from fpga_toolbox.coverage_gate import tool_coverage_gate

    real = (
        "# SystemC::Coverage-3\n"
        "C '\x01f\x02a.sv\x01l\x021\x01n\x021\x01page\x02v_line/a\x01o\x02block\x01h\x02TOP' 5\n"
        "C '\x01f\x02a.sv\x01l\x021\x01n\x022\x01page\x02v_line/a\x01o\x02block\x01h\x02TOP' 0\n"
    )
    cov = tmp_path / "coverage.dat"  # .dat → 走 _parse_coverage_dat 路径
    cov.write_text(real, encoding="utf-8")
    r = tool_coverage_gate(str(cov), min_line=1)
    # 有 verilator_coverage 时自动转文本；kind 归一为 line，1/2 覆盖
    assert r["ok"] is True and r["data"]["metrics"]["line"]["total"] >= 1, r.get("error")


def test_parse_coverage_dat_binary_path(tmp_path):
    """_parse_coverage_dat 直连路径：二进制 .dat -> verilator_coverage 转换。

    tool_coverage_gate 只在**文本不以 SystemC 头开头**时才走这条分支；上面
    那个测试的文件带 SystemC 头，走的是 _parse_coverage_text，因此
    _parse_coverage_dat 从未被执行。这里直接调用它，覆盖「调 verilator_coverage
    -> 若失败则返回空映射」的 fail-soft 行为（不许抛异常）。
    """
    from fpga_toolbox.coverage_gate import _parse_coverage_dat

    # 垃圾字节：verilator_coverage 无法识别 -> 不产生 .txt -> 返回 {}
    junk = tmp_path / "garbage.dat"
    junk.write_bytes(b"\x00\x01\x02 not a real coverage database \xff")
    out = _parse_coverage_dat(junk)
    assert isinstance(out, dict), out  # 绝不抛异常，最差返回空映射

    # 文本变体：verilator_coverage --write 能接受的点格式
    real = tmp_path / "real.dat"
    real.write_text(
        "# SystemC::Coverage-3\n"
        "C '\x01f\x02a.sv\x01l\x021\x01n\x021\x01page\x02v_line/a\x01o\x02block\x01h\x02TOP' 3\n",
        encoding="utf-8",
    )
    out2 = _parse_coverage_dat(real)
    assert isinstance(out2, dict), out2


if __name__ == "__main__":
    raise SystemExit(main())

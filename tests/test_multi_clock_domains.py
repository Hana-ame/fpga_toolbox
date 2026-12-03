"""多时钟域 DUT 的测试平台生成（用户审计第 4 条工程难点的回归测试）。

## 为什么单独一个文件

协议模板天生只有**一个**时钟。真实 DUT 常常有 2~3 个时钟域
（`pclk`/`aclk`/`user_clk`），而三者的频率、复位极性都可能不同。

演进过三代实现，每一代的问题都不一样，所以这份测试同时守住三代：

1. **静默 tie-off**（最坏）：只驱动第一个时钟，其余在 `extract_interfaces`
   里被 tie 成 `1'b0`。生成的 TB 能编译、工具报 `ok=True`，但被 tie 的
   时钟永不翻转 -> 那些域永远停在复位 -> 仿真永久挂起。用户拿到的是
   "生成成功但永远跑不完" 的 TB，且没有任何提示。
2. **直接拒绝**：发现多时钟就 `err_result`，给三条建议。不再骗人，但用户
   拿不到 TB —— 工具的价值是产出可用的东西，不是解释为什么不产出。
3. **真实接线**（当前）：模板仍在主时钟域跑完整激励（测试语义零回归），
   其余时钟域由 `add_extra_clocks` 真实驱动——时钟按各自周期翻转、复位
   按**各自极性**同步释放。用户拿到能编译、能跑完、其余域不悬空的 TB。

关键回归点（每一条都对应一个实测过的真实缺陷）：
  * 三个时钟必须在 VCD 里显示**不同的上升沿数量**（证明真的不同频）；
  * 混合极性复位（`presetn` active-low + `user_rst` active-high）必须
    各自按极性释放，否则某一域被永久钉在复位；
  * 主复位不能被重复释放（曾经生成两行 `presetn = 1;`）；
  * 时钟**声明**必须在 `always #` 翻转语句**之前**（曾经反序 -> 编译失败）；
  * `multi_clock_notes` 必须出现在返回体里，否则用户无从判断是否接上了。
"""

from __future__ import annotations

# Windows cp1252 stdout 修正 + import 路径引导（与其它 test 文件同一套：
# verify_invariants 用 runpy.run_path() 载入，那时 tests/ 与仓库根都不在
# sys.path 上，直接 import 会 ModuleNotFoundError，把 6 层门禁一起打红）。
try:
    import _utf8  # noqa: F401
except ModuleNotFoundError:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    import _utf8  # noqa: F401

import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fpga_toolbox.registry import call_tool  # noqa: E402

# ---------------------------------------------------------------------------
# 三时钟域 APB 寄存器堆：符合 ftb APB 模板语义，另加两个可观测计数器
# ---------------------------------------------------------------------------
_MC_APB_DUT = """// 三时钟域 APB 寄存器堆。
// dbg_aclkcnt / dbg_usercnt 是判定"额外时钟域是否真的被驱动"的探针：
// 若那些域被 tie-off 或永不翻转，它们会恒为 0。
module mc_apb_regfile (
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
  output logic        pslverr,
  input  logic        aclk,
  input  logic        aresetn,
  input  logic        user_clk,
  input  logic        user_rst,
  output logic [31:0] dbg_aclkcnt,
  output logic [31:0] dbg_usercnt
);
  logic [31:0] rw_q;
  logic [31:0] w1c_q;

  always_ff @(posedge pclk or negedge presetn)
    if (!presetn) begin rw_q <= 32'h12345678; w1c_q <= 32'h000000FF; end
    else begin
      if (psel & penable & pwrite) begin
        if (paddr == 8'h00) begin
          if (pstrb[0]) rw_q[ 7: 0] <= pwdata[ 7: 0];
          if (pstrb[1]) rw_q[15: 8] <= pwdata[15: 8];
          if (pstrb[2]) rw_q[23:16] <= pwdata[23:16];
          if (pstrb[3]) rw_q[31:24] <= pwdata[31:24];
        end
        if (paddr == 8'h08) w1c_q <= w1c_q & ~pwdata;
      end
    end

  always_comb begin
    pready  = 1'b1;
    pslverr = (paddr > 8'h0C) && (paddr != 8'h00) && (paddr != 8'h08);
    case (paddr)
      8'h00:   prdata = rw_q;
      8'h04:   prdata = 32'hDEAD0001;
      8'h08:   prdata = w1c_q;
      default: prdata = 32'h0;
    endcase
  end

  // 第二时钟域：aclk，active-low 复位 aresetn
  always_ff @(posedge aclk or negedge aresetn)
    if (!aresetn) dbg_aclkcnt <= '0; else dbg_aclkcnt <= dbg_aclkcnt + 1'b1;

  // 第三时钟域：user_clk，**active-high** 复位 user_rst
  always_ff @(posedge user_clk or posedge user_rst)
    if (user_rst) dbg_usercnt <= '0; else dbg_usercnt <= dbg_usercnt + 1'b1;
endmodule
"""


def _has_sim() -> bool:
    return bool(shutil.which("iverilog")) and bool(shutil.which("vvp"))


def _emit(td: Path, name: str = "mc.sv", **kw: Any) -> Dict[str, Any]:
    f = td / name
    f.write_text(_MC_APB_DUT, encoding="utf-8")
    out = td / "out"
    return call_tool("emit_testbench", {
        "rtl_file": str(f), "out_dir": str(out),
        "protocol": "apb", "backend": "iverilog", **kw})


# ---------------------------------------------------------------------------
# 1. 基础：多时钟 DUT 必须能生成（不再直接拒绝），且三个时钟都被接线
# ---------------------------------------------------------------------------
def test_multi_clock_dut_emits_instead_of_refusing() -> None:
    """三代实现的核心断言：多时钟 DUT **必须产出 TB**，而不是报错。

    第 2 代实现（直接拒绝）会在这里红：`ok=False` + "Cannot emit a
    single-clock ... testbench"。用户审计第 4 条要求的是"支持"，不是
    "礼貌地拒绝"。
    """
    with tempfile.TemporaryDirectory() as td:
        r = _emit(Path(td))
        assert r["ok"], (
            "多时钟域 DUT 必须能生成 TB（旧实现直接拒绝）：" + str(r.get("error")))
        d = r["data"]
        # 三个时钟域都必须被识别并回传
        assert d["multi_clock"] is True, d
        assert set(d["clock_ports"]) == {"pclk", "aclk", "user_clk"}, d["clock_ports"]

        tb = Path(d["artifacts"]["sv_testbench"]).read_text(encoding="utf-8")
        # 每个额外时钟都要有声明、有翻转、有端口连接。三者缺一都是
        # "声明了但没接"/"接了但没动"的半成品。
        for ck in ("aclk", "user_clk"):
            assert f"logic {ck} = 0;" in tb, f"{ck} 未声明: {tb}"
            assert "always #" in tb and f"{ck} = ~{ck};" in tb, (
                f"{ck} 未翻转（会永远停在初值）: {tb}")
            assert f".{ck}({ck})" in tb, f"{ck} 未接入 DUT 端口: {tb}"


# ---------------------------------------------------------------------------
# 2. 各域**频率必须不同**：三份都 #5 会让多域在仿真里等价于同步域
# ---------------------------------------------------------------------------
def test_extra_clocks_get_independent_periods() -> None:
    """额外时钟不能也写成 `always #5`。

    若附加时钟与主时钟同频同相，跨域握手在仿真里退化成同拍完成 —— 真实的
    CDC / 异步 FIFO 缺陷恰恰只在**频率不同、相位漂移**时才暴露。所以这里
    断言生成物里存在**不止一种** `always #N` 周期。
    """
    import re

    with tempfile.TemporaryDirectory() as td:
        r = _emit(Path(td))
        assert r["ok"], r.get("error")
        d = r["data"]
        tb = Path(d["artifacts"]["sv_testbench"]).read_text(encoding="utf-8")
        # 反向引用 `\2` 才是时钟名（第 2 组）。写成 `\1` 会去比对 half-period
        # 字符串，永远匹配不上 -> 空 list -> 断言误报"没有时钟翻转"。
        periods = re.findall(r"always #([0-9.]+) (\w+) = ~\2;", tb)
        assert len(periods) == 3, f"应有 3 个时钟翻转，实际 {periods}: {tb}"
        # 三个 (half_period, name) 里半周期必须不全相同
        halves = [p for p, _ in periods]
        assert len(set(halves)) > 1, (
            f"所有时钟半周期都是 {halves}：多域退化成同步域，掩盖 CDC 缺陷")
        # 主时钟固定是 #5（模板不变，保证单时钟 DUT 行为零回归）
        assert "5" in halves, halves


# ---------------------------------------------------------------------------
# 3. 混合极性复位：active-low 与 active-high 必须各自按极性释放
# ---------------------------------------------------------------------------
def test_mixed_polarity_resets_released_individually() -> None:
    """`presetn`(active-low) 与 `user_rst`(active-high) 同在一个 DUT 里。

    旧实现一律按 active-low 处理：声明 `= 0`、释放成 `= 1`。对 `user_rst`
    恰好反相 —— 该域从此**永远停在复位**，内部逻辑永不启动，而 TB 照常
    跑完、报 PASS。这是"看起来通过、实际没验证"的假通过。
    """
    with tempfile.TemporaryDirectory() as td:
        r = _emit(Path(td))
        assert r["ok"], r.get("error")
        d = r["data"]
        tb = Path(d["artifacts"]["sv_testbench"]).read_text(encoding="utf-8")

        # 初始值：active-low 复位=0（复位中），active-high 复位=1（复位中）
        assert "logic aresetn = 0;" in tb, f"aresetn 初值应为 0（active-low 复位中）: {tb}"
        assert "logic user_rst = 1;" in tb, (
            f"user_rst 是 active-high，初值应为 1（复位中）；若为 0 则该域"
            f"从未复位过: {tb}")

        # 释放电平：active-low -> 1；active-high -> 0
        assert "aresetn = 1;" in tb, tb
        assert "user_rst = 0;" in tb, (
            f"user_rst 是 active-high，释放应为 0；写成 1 等于把它重新复位: {tb}")
        assert "user_rst = 1;" not in tb.replace("logic user_rst = 1;", ""), (
            f"user_rst 被当作 active-low 释放了: {tb}")


# ---------------------------------------------------------------------------
# 4. 主复位不能被重复释放
# ---------------------------------------------------------------------------
def test_primary_reset_not_released_twice() -> None:
    """`_resets` 是**全部**复位，其中包含主复位。

    若不从"额外复位"里剔除主复位，会生成两行 `presetn = 1;` —— 看似无害
    （重复赋同值），但它暴露了"额外复位集合算错了"这个结构性问题：一旦
    极性改成从集合里逐个读，主复位就可能被按错误极性再赋一次。
    """
    with tempfile.TemporaryDirectory() as td:
        r = _emit(Path(td))
        assert r["ok"], r.get("error")
        tb = Path(r["data"]["artifacts"]["sv_testbench"]).read_text(encoding="utf-8")
        n = tb.count("presetn = 1;")
        # 声明是 `logic ... presetn = 0;`，所以只应有一条释放赋值
        assert n == 1, f"主复位释放了 {n} 次（应为 1）: {tb}"


# ---------------------------------------------------------------------------
# 5. 时钟声明必须在 always 翻转之前（曾因插入顺序反了导致编译失败）
# ---------------------------------------------------------------------------
def test_clock_declarations_precede_toggles() -> None:
    """声明与 `always #` 的相对顺序。

    add_extra_clocks 里若分两次插在**同一个锚点**，后插的翻转语句会跑到
    先插的声明**之前**，生成 `always #4 aclk = ~aclk;` 在 `logic aclk = 0;`
    上方 —— 编译报 `Can't find definition of variable`。静读代码看不出来，
    只有真跑一遍编译器才暴露。这里用文本位置断言代替跑编译器入门禁。
    """
    with tempfile.TemporaryDirectory() as td:
        r = _emit(Path(td))
        assert r["ok"], r.get("error")
        tb = Path(r["data"]["artifacts"]["sv_testbench"]).read_text(encoding="utf-8")
        for ck in ("aclk", "user_clk"):
            d = tb.find(f"logic {ck} = 0;")
            t = tb.find(f"{ck} = ~{ck};")
            assert d >= 0 and t >= 0, (ck, tb)
            assert d < t, (
                f"{ck} 的翻转语句出现在声明之前（编译必失败）: "
                f"decl@{d} toggle@{t}\n{tb}")


# ---------------------------------------------------------------------------
# 6. 返回体必须披露多时钟接线情况
# ---------------------------------------------------------------------------
def test_multi_clock_notes_are_reported() -> None:
    """`multi_clock_notes` 必须在返回体里。

    旧实现收集了 notes 却没放进返回体（实测 keys 里没有
    `multi_clock_notes`）——调用方看到 `ok=True` 就以为多域已接好，
    无从判断到底驱动了几个域、各是什么频率、复位按什么极性释放。
    """
    with tempfile.TemporaryDirectory() as td:
        r = _emit(Path(td))
        d = r["data"]
        notes = d.get("multi_clock_notes") or []
        assert notes, f"multi_clock_notes 为空，用户看不到接线情况: {d}"
        blob = " ".join(notes)
        for ck in ("aclk", "user_clk"):
            assert ck in blob, f"{ck} 没有出现在说明里: {notes}"
        # 极性信息也要在说明里（混合极性是最容易错的地方）
        assert "active-high" in blob or "user_rst -> 0" in blob, (
            f"混合极性复位没有在说明里披露: {notes}")
        assert d.get("clock_ports") == ["pclk", "aclk", "user_clk"], d.get("clock_ports")


# ---------------------------------------------------------------------------
# 7. 端到端：真跑仿真，三个域都真的在翻转（VCD 证据）
# ---------------------------------------------------------------------------
def test_multi_clock_tb_runs_and_all_domains_toggle() -> None:
    """**决定性证据**：跑真实仿真，从 VCD 里数三个时钟的上升沿。

    这是唯一能证明"额外时钟域不是被 tie-off"的检查。若某个域被 tie 成
    常数，它的上升沿数会是 0；若三个域同频同相，三个数会完全相等。真实
    的异步多域必须给出**三个不同的数**。

    无 iverilog/vvp 的节点（CI windows）跳过仿真部分，但仍然保留上面的
    静态检查——那些不依赖工具，必须始终跑。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        r = _emit(tdp)
        assert r["ok"], r.get("error")
        d = r["data"]

        if not _has_sim():
            # 用 `(skipped: ... not found ...)` 这种**能被
            # scripts/check_zero_eda.py 的 _SKIP_RE 识别**的措辞。写成
            # `(skip: 无 iverilog)` 匹配不上（正则要求 `skipped` 或
            # `not installed/not found/missing`），zero-EDA 预检会把本文件
            # 记为 "0 skip line"，统计失真；万一将来测试名命中纯解析提示词
            # （_PURE_TEST_HINT_RE），还会被误判成"纯解析测试却没跑"。
            print("  (skipped: iverilog/vvp not found on this node; "
                  "static assertions still ran)")
            return

        import subprocess

        from fpga_toolbox.trace_replay import find_clock_edges, parse_vcd_traces

        rtl = tdp / "mc.sv"
        tb = Path(d["artifacts"]["sv_testbench"])
        vvp_bin = tdp / "mc.vvp"
        vcd = tdp / "mc.vcd"
        cp = subprocess.run(
            ["iverilog", "-g2012", "-o", str(vvp_bin), str(rtl), str(tb)],
            capture_output=True, text=True)
        assert cp.returncode == 0, f"生成的 TB 编译失败: {cp.stderr}"
        sp = subprocess.run(
            ["vvp", str(vvp_bin), "+WAVE", f"+WAVE_FILE={vcd}"],
            capture_output=True, text=True)
        assert sp.returncode == 0, f"仿真失败: {sp.stdout}\n{sp.stderr}"
        assert "PASS: apb all 8 checks passed" in sp.stdout, (
            f"多时钟 TB 应当全检查通过，实际: {sp.stdout}\n{sp.stderr}")
        assert vcd.is_file(), "VCD 未生成"

        cap, err = parse_vcd_traces(str(vcd))
        assert err is None, err
        # VCD 里是层次化名：tb_xxx.dut.<port>
        edges = {}
        for ck in ("pclk", "aclk", "user_clk"):
            full = [n for n in cap.signals if n.endswith(f".dut.{ck}")]
            assert full, f"VCD 里找不到 {ck}（未接/未 dump）: {sorted(cap.signals)}"
            edges[ck] = len(find_clock_edges(cap, full[0]))

        for ck, n in edges.items():
            assert n > 0, (
                f"{ck} 在仿真里从未翻转（被 tie-off）——这正是旧实现的死锁症状; "
                f"edges={edges}")
        # 三个数必须不全相同：证明各域频率真的不同（而非仿真的同步域）
        assert len(set(edges.values())) > 1, (
            f"三个时钟上升沿数完全相同 {edges}：多域在仿真里退化成同步域")


def main() -> int:
    # **逐个显式登记**，不要写成 `for fn in [test_a, test_b]: fn()` 的循环。
    # `scripts/check_zero_eda.py` 用正则 `^[ \t]+(test_\w+)\s*\(` 静态扫描
    # main() 里的"语句式调用"来判断有没有登记；列表 + 循环会让它扫到 0 个，
    # 直接报 "7 test(s) defined but 0 registered in main()" 并让 zero-EDA
    # job 变红（真实 CI 抓到）。这个检查存在的理由很硬：本仓库历史上真出现过
    # "定义了但没登记"的测试 —— 它既不在 CI 里跑，也不计入 Layer 4 覆盖。
    print("== test_multi_clock_dut_emits_instead_of_refusing ==")
    test_multi_clock_dut_emits_instead_of_refusing()
    print("== test_extra_clocks_get_independent_periods ==")
    test_extra_clocks_get_independent_periods()
    print("== test_mixed_polarity_resets_released_individually ==")
    test_mixed_polarity_resets_released_individually()
    print("== test_primary_reset_not_released_twice ==")
    test_primary_reset_not_released_twice()
    print("== test_clock_declarations_precede_toggles ==")
    test_clock_declarations_precede_toggles()
    print("== test_multi_clock_notes_are_reported ==")
    test_multi_clock_notes_are_reported()
    print("== test_multi_clock_tb_runs_and_all_domains_toggle ==")
    test_multi_clock_tb_runs_and_all_domains_toggle()
    print("ALL test_multi_clock_domains.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

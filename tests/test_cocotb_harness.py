"""cocotb Python 层 —— 用户审计第四部分 P0「让 LLM 只写 Python」。

## 审计原文

> 改自动生成一个多时钟、多接口、零悬空的顶层 Wrapper + **Cocotb Harness**…
> 让 LLM 只需写高层 Python 协同激励和 Golden Model 比对逻辑。

`emit_harness` 的纯 SV harness（changelog 179/180）解决了零悬空与结构激励，
但激励**写死在 SV 里** —— 要加一个功能检查就得改 SV 源码。本文件守住新增的
cocotb 层：SV 降级为纯容器，行为全在 Python。

## 本文件守住的四条不变量

1. **生成零依赖**：没装 cocotb 也能生成并静态校验全部产物（CI 里没有
   cocotb，这条是能否被验证的前提）。
2. **产物语法合法**：生成的三份 Python 都能 `ast.parse`。这不是形式检查 ——
   实测过一次 `str.format` 与模板里的 dict 字面量 `{}` 冲突、以及接口清单
   被当成裸表达式写进模块顶层，两种都只在"生成后解析"时才暴露。
3. **方向是唯一权威**：DUT 的 output 绝不能被 Python 驱（多驱动冲突），
   DUT 的 input 绝不能被当成"采样对象"（会与自己刚写的值对上，假通过）。
   两个方向各有一个真实反例守在这里。
4. **事务记录格式与 Scoreboard 兼容**：`harness_txn.record()` 产出的 dict
   直接喂给 `compare_transactions()`，不需要任何转换层。

## 为什么第 4 条要用"真的 import 生成物"来验证

把 `record()` 写进 cocotb 测试文件里的话，"格式兼容"就只能在装了 cocotb 的
机器上验证 —— 而 CI 没有 cocotb，等于这条契约永远不被检查。拆成纯 Python
模块后，本测试可以**真的** import 它、真的 record、真的比对。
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

import ast
import importlib.util
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fpga_toolbox.emitters.multi_port import (  # noqa: E402
    compare_transactions,
    tool_emit_harness,
)
from fpga_toolbox.registry import call_tool  # noqa: E402

#: 多接口 DUT：APB 从机 + AXI-Stream sink + 自定义输出。
#: 与真实分段模块同形态（配置面 + 数据面并存）。
_COMBO = """module combo (
  input  logic        pclk,
  input  logic        presetn,
  input  logic        psel,
  input  logic        penable,
  input  logic        pwrite,
  input  logic [7:0]  paddr,
  input  logic [31:0] pwdata,
  output logic        pready,
  output logic [31:0] prdata,
  input  logic        s_tvalid,
  input  logic [31:0] s_tdata,
  output logic        s_tready,
  output logic [31:0] out_data,
  output logic        out_valid
);
  logic [31:0] acc;
  assign pready   = psel && penable;
  assign prdata   = acc;
  assign s_tready = 1'b1;
  always_ff @(posedge pclk or negedge presetn) begin
    if (!presetn) acc <= 32'd0;
    else if (psel && penable && pwrite) acc <= pwdata;
    else if (s_tvalid && s_tready) acc <= acc + s_tdata;
  end
  assign out_data  = acc;
  assign out_valid = (acc != 32'd0);
endmodule
"""

#: DUT 是**主机**：它自己产出 tvalid/tdata，只接收 tready。
#: 方向判反时生成物会去驱 DUT 的 output，并拿 input 当 valid 等 —— 一次传输
#: 都观测不到，症状看起来像"接口没识别出来"。
_MASTER = """module axis_master (
  input  logic        aclk,
  input  logic        aresetn,
  input  logic        pclk,
  input  logic        presetn,
  output logic        m_tvalid,
  output logic [15:0] m_tdata,
  input  logic        m_tready,
  output logic [15:0] wid,
  output logic        wvalid,
  input  logic        wready
);
  logic [15:0] cnt;
  always_ff @(posedge aclk or negedge aresetn)
    if (!aresetn) cnt <= 16'd0;
    else if (m_tvalid && m_tready) cnt <= cnt + 16'd1;
  assign m_tvalid = 1'b1;
  assign m_tdata  = cnt;
  logic [15:0] cnt2;
  always_ff @(posedge pclk or negedge presetn)
    if (!presetn) cnt2 <= 16'd0;
    else if (wvalid && wready) cnt2 <= cnt2 + 16'd3;
  assign wvalid = 1'b1;
  assign wid = cnt2;
endmodule
"""

#: ready 永远为 0 的 DUT。**这份夹具存在的唯一目的就是证明不会假通过**：
#: 第一版生成器在这里报了 4 条 transfer 并 PASS（它记录的是"我驱动了什么"，
#: 不是"什么完成了"）。修正后必须 FAIL。
_DEAD = """module dead_dut (
  input  logic       aclk,
  input  logic       aresetn,
  input  logic       tvalid,
  input  logic [7:0] tdata,
  output logic       tready,
  output logic [7:0] out_data,
  output logic       out_valid
);
  assign tready    = 1'b0;
  assign out_data  = 8'd0;
  assign out_valid = 1'b0;
endmodule
"""

#: 四种**通用**接口并存（审计二.1 说的"内部切面 80% 是非标准接口"）。
#:
#: * `mem_port`     —— BRAM 读写口，固定 1 拍读延迟
#: * `ctrl_status`  —— `start` 进、`done` 出（`done` 是**状态位**不是流控）
#: * `cfg`          —— 纯配置字（`cfg_mode`/`cfg_en`），无请求/响应概念
#: * `handshake`    —— DUT 产出的 valid/ready
#:
#: `done`/`out_valid` 都依赖 `cfg_en`，所以这份夹具同时能暴露"配置口没被
#: 驱动"这类缺陷：`cfg_en` 悬空为 `x` 时 `done` 也是 `x`，其它接口会跟着
#: 表现为"停滞"，而根因根本不在那些接口上。
_GENERIC = """module gen_dut (
  input  logic        clk,
  input  logic        rst_n,
  input  logic        mem_wr_en,
  input  logic [7:0]  mem_addr,
  input  logic [15:0] mem_wdata,
  output logic [15:0] mem_rdata,
  input  logic        start,
  output logic        done,
  output logic        out_valid,
  output logic [15:0] out_data,
  input  logic        out_ready,
  input  logic [3:0]  cfg_mode,
  input  logic        cfg_en
);
  logic [15:0] mem [0:255];
  logic [15:0] rd_q;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) rd_q <= 16'd0;
    else begin
      if (mem_wr_en) mem[mem_addr] <= mem_wdata;
      rd_q <= mem[mem_addr];
    end
  end
  assign mem_rdata = rd_q;
  assign done      = cfg_en;
  assign out_valid = cfg_en && (cfg_mode != 4'd0);
  assign out_data  = rd_q + 16'd1;
endmodule
"""


def _emit(tmp: Path, src: str, name: str, **kw):
    """把 RTL 写到 tmp 并调用 emit_harness(cocotb=True)。"""
    rtl = tmp / f"{name}.sv"
    rtl.write_text(src, encoding="utf-8")
    return tool_emit_harness(
        rtl_file=str(rtl), out_dir=str(tmp / f"out_{name}"), cocotb=True, **kw)


def _art(r):
    """取 cocotb 产物字典（断言成功 + 结构存在）。"""
    assert r["ok"], r.get("error")
    arts = (r["data"]["artifacts"] or {}).get("cocotb")
    assert arts, "cocotb=True must emit an artifacts.cocotb entry"
    return arts


def _load_txn_module(path: Path):
    """把生成的 harness_txn.py 当模块加载（纯 Python，不需要 cocotb）。"""
    spec = importlib.util.spec_from_file_location("generated_harness_txn", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. 生成零依赖 + 产物语法合法
# ---------------------------------------------------------------------------
def test_generation_needs_no_cocotb_and_emits_parseable_python():
    """生成过程不得 import cocotb；三份产物都必须是合法 Python。

    第一断言用 `ast` 检查源码里没有裸的 `import cocotb` 出现在**生成器**
    一侧是不够的 —— 真正要证的是"在没有 cocotb 的机器上跑得通"。所以这里
    在子进程里装一个 meta_path 拦截器**彻底屏蔽** cocotb，再调工具。
    """
    blocker = r'''
import sys

# 必须实现 find_spec，不能只实现旧式 find_module/load_module：
# Python 3.12 起 find_module 已从 import 协议里移除，旧式 hook 是**无声的
# no-op** —— 拦截器看起来装着、实际什么都没拦，测试于是恒绿。实测踩过：
# 一个真的把 `import cocotb` 放回模块顶层的注入 bug 没能让这条测试变红。
class _Blocker:
    def find_spec(self, name, path=None, target=None):
        if name == "cocotb" or name.startswith("cocotb."):
            raise ImportError(name + " is blocked in this subprocess")
        return None

sys.meta_path.insert(0, _Blocker())
from fpga_toolbox.emitters.multi_port import tool_emit_harness

r = tool_emit_harness(
    rtl_file=sys.argv[1], out_dir=sys.argv[2], cocotb=True)
assert r["ok"], r.get("error")
arts = (r["data"]["artifacts"] or {}).get("cocotb") or {}
missing = [k for k in ("cocotb_test", "cocotb_runner", "txn_module")
           if not arts.get(k)]
assert not missing, missing
print("BLOCKED-OK")
'''
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        rtl = tdp / "combo.sv"
        rtl.write_text(_COMBO, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-c", blocker, str(rtl), str(tdp / "out")],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        assert proc.returncode == 0, (
            "generation must work without cocotb installed:\n"
            + proc.stdout + proc.stderr)
        assert "BLOCKED-OK" in proc.stdout, proc.stdout + proc.stderr

        # 三份产物必须都能被解析 —— 只在"生成后的文本"上才暴露的语法错误
        # 已经踩过两次（模板 dict 字面量撞 str.format、接口清单漏注释）。
        py_files = sorted((tdp / "out").glob("*.py"))
        assert len(py_files) == 3, [p.name for p in py_files]
        for p in py_files:
            ast.parse(p.read_text(encoding="utf-8"))  # 语法错就抛
    print("coverage: cocotb 缺失时可生成 + 三份产物语法合法")
    return True


# ---------------------------------------------------------------------------
# 2. 生成物内容：driver 命名、并发、TODO 标记
# ---------------------------------------------------------------------------
def test_generated_test_has_driver_per_interface_and_golden_todos():
    """每个被建模的接口都要有一个 driver，且必须留 TODO(golden) 标记。"""
    with tempfile.TemporaryDirectory() as td:
        arts = _art(_emit(Path(td), _COMBO, "combo"))
        test_path = Path(arts["cocotb_test"])
        src = test_path.read_text(encoding="utf-8")

        # 接口 -> driver 名字必须出现在 artifacts.drivers 里，且真的定义在源码中
        assert arts["drivers"], arts["drivers"]
        for drv in arts["drivers"]:
            assert f"async def {drv}(" in src, f"driver {drv} not defined"

        # APB 与 AXI-Stream 都必须被驱动（不是只驱动第一个）
        assert "apb" in src.lower()
        assert "axi4_stream" in src.lower()

        # 未写 golden model 这件事必须**在代码里**可见，而不是只写在文档里
        assert "# TODO(golden)" in src
        assert src.count("# TODO(golden)") >= 2, (
            "each interface driver must carry its own golden-model marker")

        # 并发执行（与 SV 侧 fork/join 同语义）：串行会让消费者在生产者
        # 已经结束后才采样，读到全 x 后看起来像 DUT 坏了。
        assert "cocotb.start_soon(" in src

        # 不许出现第三方 BFM 依赖 —— 有依赖就无法在 CI 证明产物可用
        assert "cocotbext" not in src.replace(
            "cocotbext-axi", ""), "generated file must not import cocotbext-*"
    print("coverage: 每接口一个 driver + TODO(golden) + 并发 + 零第三方 BFM")
    return True


# ---------------------------------------------------------------------------
# 3. 方向权威（反例一）：DUT output 绝不能被驱动
# ---------------------------------------------------------------------------
def test_dut_outputs_are_never_driven_by_the_python_layer():
    """DUT 的 output 只能读；DUT=Master 时请求侧全是 output。

    真实反例：AXI-Stream sink 的 `tready` 在协议角色表里属于"请求侧"
    （因为 SV harness 两侧都驱动），但它是 DUT 的 **output**。按角色表生成
    `_set(dut, 's_tready', 1)` 就是驱 DUT 输出 —— cocotb 里表现为"值不生效"，
    根因却是多驱动冲突，极难排查。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        r = _emit(tdp, _COMBO, "combo")
        arts = _art(r)
        src = Path(arts["cocotb_test"]).read_text(encoding="utf-8")

        # 收集 DUT 的 output 端口名（从工具回传的 bindings 拿，不靠猜）
        outs = {b["port"] for b in r["data"]["bindings"]
                if b["direction"] == "output"}
        assert "s_tready" in outs and "pready" in outs, outs
        for pn in outs:
            assert f'_set(dut, "{pn}"' not in src, (
                f"generated layer drives DUT output {pn!r} "
                f"(multi-driver conflict)")

        # driver 必须**等**这些信号，而不是驱它们
        assert "s_tready" in src        # 作为 ready 被等待
        assert "pready" in src
    print("coverage: DUT output 不被驱动（反例一：tready）")
    return True


# ---------------------------------------------------------------------------
# 4. 方向权威（反例二）：DUT=Master 时握手方向必须翻过来
# ---------------------------------------------------------------------------
def test_dut_as_master_responds_instead_of_driving():
    """DUT 是主机时必须生成 responder：只驱 DUT input，采样 DUT output。

    第一版生成器把协议表的"请求侧"当可驱动集合，于是：驱 `m_tvalid`
    （DUT output）、拿 `m_tready`（DUT input）当 valid 去等。握手条件完全
    反过来，一次传输都观测不到。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        r = _emit(tdp, _MASTER, "axis_master")
        arts = _art(r)
        src = Path(arts["cocotb_test"]).read_text(encoding="utf-8")
        drivers = arts["drivers"]
        assert any(d.startswith("respond_") for d in drivers), drivers

        # DUT output 一律不可驱动
        outs = {b["port"] for b in r["data"]["bindings"]
                if b["direction"] == "output"}
        assert "m_tvalid" in outs and "m_tdata" in outs, outs
        for pn in outs:
            assert f'_set(dut, "{pn}"' not in src, (
                f"responder drives DUT output {pn!r}")

        # DUT input 必须被驱动（ready 类），否则 DUT 永远等不到对端接受
        ins = {b["port"] for b in r["data"]["bindings"]
               if b["direction"] == "input"}
        assert "m_tready" in ins
        assert '_set(dut, m_tready, 1)' in src or "_set(dut, ready, 1)" in src
    print("coverage: DUT=Master 生成 responder 且方向正确（反例二）")
    return True


# ---------------------------------------------------------------------------
# 5. 多时钟域
# ---------------------------------------------------------------------------
def test_every_clock_domain_is_started():
    """每个时钟域都要有自己的 start_<clk>，且各域不同频。"""
    with tempfile.TemporaryDirectory() as td:
        r = _emit(Path(td), _MASTER, "axis_master")
        arts = _art(r)
        src = Path(arts["cocotb_test"]).read_text(encoding="utf-8")
        clocks = [c["port"] for c in r["data"]["clocks"]]
        assert len(clocks) >= 2, clocks
        periods = []
        for ck in clocks:
            assert f"def start_{ck}(" in src, f"missing start_{ck}"
            assert f"start_{ck}(dut)" in src, f"start_{ck} never called"
        # 不同频（同频会让跨域握手退化成同拍完成，掩盖真实 CDC 问题）
        for line in src.splitlines():
            if "period_ns: int =" in line and "def start_" in src[:0] is None:
                continue
        import re as _re
        for m in _re.finditer(r"def start_(\w+)\(dut, period_ns: int = (\d+)\)", src):
            periods.append(int(m.group(2)))
        assert len(periods) == len(clocks), (periods, clocks)
        assert len(set(periods)) == len(periods), (
            f"clock domains must run at different rates, got {periods}")
    print("coverage: 每个时钟域都启动且不同频")
    return True


# ---------------------------------------------------------------------------
# 6. 事务记录与 Scoreboard 的原生兼容
# ---------------------------------------------------------------------------
def test_txn_module_records_dicts_that_the_scoreboard_accepts():
    """`harness_txn` 的 dict 必须能直接喂 `compare_transactions()`。

    这条在**零 EDA** 环境下也真的执行（不是静态断言）：
    把生成物当模块加载、record 两条、与期望比对。
    """
    with tempfile.TemporaryDirectory() as td:
        arts = _art(_emit(Path(td), _COMBO, "combo"))
        txn = _load_txn_module(Path(arts["txn_module"]))

        assert txn.transactions() == []
        txn.record("apb:default", data=0x11)
        txn.record("axi4_stream:s", data=0x22)
        got = txn.transactions()
        assert [r["iface"] for r in got] == ["apb:default", "axi4_stream:s"]
        assert [r["data"] for r in got] == [0x11, 0x22]

        # 直接喂 Scoreboard：不转换、不改键名
        cmp_ok = compare_transactions(
            got, [{"iface": "apb:default", "data": 0x11},
                  {"iface": "axi4_stream:s", "data": 0x22}])
        assert cmp_ok["ok"] is True, cmp_ok

        # 反向：错的数据必须被判失败（否则"兼容"只是单向的假象）
        cmp_bad = compare_transactions(
            got, [{"iface": "apb:default", "data": 0x11},
                  {"iface": "axi4_stream:s", "data": 0x99}])
        assert cmp_bad["ok"] is False, cmp_bad
        assert cmp_bad["first_mismatch"]["index"] == 1

        # 数量不等也要判失败（丢传输是最典型的缺陷）
        cmp_len = compare_transactions(got, [{"iface": "apb:default", "data": 0x11}])
        assert cmp_len["ok"] is False

        # summary() 与 reset 的语义
        assert txn.summary() == {"apb:default": 1, "axi4_stream:s": 1}
        txn.reset_transactions()
        assert txn.transactions() == []
        assert txn.summary() == {}
    print("coverage: harness_txn <-> compare_transactions 双向兼容")
    return True


# ---------------------------------------------------------------------------
# 7. 防假通过：停滞的接口必须 FAIL
# ---------------------------------------------------------------------------
def test_stalled_handshake_is_a_failure_not_a_recorded_transfer():
    """ready 永远为 0 的 DUT 必须让测试 FAIL。

    **这是本文件最重要的一条。** 第一版生成器在这个 DUT 上记录了 4 条
    transfer 并 PASS —— 因为 driver 记录的是"我驱动了什么"，而不是"什么完成
    了"。若只有"生成物能跑起来"这一层验证，这个假通过会完整穿过 CI：

    * 生成 3 个合法 Python 文件 -> 过；
    * cocotb 跑完 exit 0 -> 过；
    * 事务条数大于 0 -> 过；
    * 而 DUT 一个字节都没收到。

    所以断言有两层：生成物里必须有 STALLED 名单与对应的 assert，且该夹具
    在有 cocotb 的机器上必须真的跑成 FAIL。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        arts = _art(_emit(tdp, _DEAD, "dead_dut"))
        src = Path(arts["cocotb_test"]).read_text(encoding="utf-8")

        # 静态层：停滞必须显式登记并断言
        assert "STALLED" in src, "generated test must track stalled handshakes"
        assert "assert not STALLED" in src, (
            "a stalled interface must FAIL the test, not be logged and ignored")

        # 静态层：驱动失败时**不得**记录事务（记录即造假）
        assert "STALLED.append(" in src
        stalled_at = src.index("STALLED.append(")
        seg = src[stalled_at:stalled_at + 400]
        assert "break" in seg, (
            "after a stall the driver must stop, not record the failed beat")

        # 动态层：有 cocotb 时真的跑一遍，必须 FAIL
        if shutil.which("iverilog") and _cocotb_available():
            proc = subprocess.run(
                [sys.executable, str(arts["cocotb_runner"])],
                cwd=str(tdp / "out_dead_dut"), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=300,
            )
            assert proc.returncode != 0, (
                "the dead-DUT fixture MUST fail; a green run means the harness "
                "fabricates transactions\n" + proc.stdout[-3000:])
            assert "handshake never completed" in (proc.stdout + proc.stderr)
    print("coverage: 停滞握手 -> FAIL（假通过已修）")
    return True


def test_runner_exit_code_reflects_failing_testcase():
    """生成的 runner 必须在 cocotb 测试 FAIL 时返回非零退出码。

    ## 这条守的是一个**极其隐蔽**的假通过

    `cocotb_tools.runner.Runner.test()` **只在 pytest 下**才把失败测试变成
    非零退出码；脱离 pytest 直接 `python run_..._cocotb.py` 时它只 return
    结果文件路径，测试 FAIL 了进程照样 exit 0。

    实测：dead-DUT 夹具打印 `TESTS=1 PASS=0 FAIL=1`，runner 退出码却是 0。
    CI 只看退出码 —— 仿真跑了、cocotb 报了、进程成功，完美的假通过。

    修法是 runner 自己解析 JUnit XML。这里用**合成的** results.xml 验证三个
    分支（全过 / 有失败 / 空报告），这样在没装 cocotb 的 CI 上也能测到
    真实逻辑 —— 而不是"只在有 cocotb 的机器上才验证"。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        arts = _art(_emit(tdp, _COMBO, "combo"))
        runner_path = Path(arts["cocotb_runner"])
        src = runner_path.read_text(encoding="utf-8")

        # 静态：必须真的解析结果，而不是 `return 0`
        assert "check_results" in src, "runner must validate the results file"
        assert "testcase" in src
        assert "return 0" not in src.split("def main")[-1], (
            "main() must return check_results(...), not a hard-coded 0")

        # 动态：把 runner 当模块加载，用合成 JUnit XML 驱动 check_results
        spec = importlib.util.spec_from_file_location("gen_runner", runner_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["gen_runner"] = mod
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.modules.pop("gen_runner", None)

        ok_xml = (tdp / "results_ok.xml")
        ok_xml.write_text(
            '<?xml version="1.0"?><testsuites><testsuite name="s" tests="1">'
            '<testcase name="t1" classname="c"/></testsuite></testsuites>',
            encoding="utf-8")
        assert mod.check_results(str(ok_xml)) == 0, "passing report must exit 0"

        bad_xml = (tdp / "results_bad.xml")
        bad_xml.write_text(
            '<?xml version="1.0"?><testsuites><testsuite name="s" tests="2">'
            '<testcase name="t1" classname="c"/>'
            '<testcase name="t2" classname="c">'
            '<failure message="handshake never completed">boom</failure>'
            '</testcase></testsuite></testsuites>',
            encoding="utf-8")
        assert mod.check_results(str(bad_xml)) == 1, (
            "a failing testcase MUST produce a non-zero exit code")

        # 空报告等于"什么都没验证"，不能算通过
        empty_xml = (tdp / "results_empty.xml")
        empty_xml.write_text(
            '<?xml version="1.0"?><testsuites></testsuites>', encoding="utf-8")
        assert mod.check_results(str(empty_xml)) == 2, (
            "'no testcase ran' must not be reported as success")

        # 结果文件缺失（构建失败）也不能算通过
        assert mod.check_results(str(tdp / "does_not_exist.xml")) == 2
    print("coverage: runner 退出码反映真实测试结果（含空报告/缺文件）")
    return True


def test_generated_runner_is_importable_without_cocotb():
    """生成的 runner 必须在**没有 cocotb 的机器上可 import**。

    ## 这条是真实 CI 失败（6 个 job 全红）之后补的

    第一版 runner 在模块顶层 `from cocotb_tools.runner import get_runner`。
    后果不是"运行失败"（那是预期的），而是**根本无法 import** —— 于是
    `check_results()`（退出码判定逻辑）在没有 cocotb 的机器上永远测不到，
    而本仓库 CI 恰恰不装 cocotb。6 个 job 同时红：

        ModuleNotFoundError: No module named 'cocotb_tools'
        ModuleNotFoundError: No module named 'cocotb'

    修法：cocotb 改在 `_get_runner()` 里延迟 import。恰好退出码逻辑是
    最该被测的部分（它正是阻止"测试失败看起来像通过"的那一环），所以
    "可 import"本身就是一个必须守住的不变量。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        arts = _art(_emit(tdp, _COMBO, "combo"))
        runner_path = Path(arts["cocotb_runner"])
        src = runner_path.read_text(encoding="utf-8")

        # 静态：模块**顶层**（顶格、无缩进）不得 import cocotb。
        # 不能只看 "import 出现在 def 之前" —— `_get_runner()` 的**函数体**
        # 里就该有这行 import，那正是"延迟"的含义。判据是缩进：顶格的
        # import 语句才会在模块加载时执行。
        for line in src.splitlines():
            stripped = line.strip()
            if not stripped.startswith(("from cocotb", "import cocotb")):
                continue
            assert line != stripped, (
                "cocotb is imported at module scope: "
                f"{stripped!r}. It must live inside _get_runner(), otherwise "
                "the file cannot even be imported without cocotb (CI).")
        assert "_get_runner" in src

        # 动态：在**屏蔽 cocotb** 的子进程里 import 并调用 check_results
        probe = (
            "import importlib.util\n"
            "import sys\n"
            "\n"
            "\n"
            "class _Blocker:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'cocotb' or name.startswith('cocotb.'):\n"
            "            raise ImportError(name + ' blocked')\n"
            "        return None\n"
            "\n"
            "\n"
            "sys.meta_path.insert(0, _Blocker())\n"
            "spec = importlib.util.spec_from_file_location('gen_runner',\n"
            "                                              sys.argv[1])\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "assert mod.check_results(sys.argv[2]) == 0\n"
            "assert mod.check_results(sys.argv[3]) == 1\n"
            "print('LAZY-IMPORT-OK')\n"
        )
        ok_xml = tdp / "ok.xml"
        ok_xml.write_text(
            '<?xml version="1.0"?><testsuites><testsuite>'
            '<testcase name="t"/></testsuite></testsuites>', encoding="utf-8")
        bad_xml = tdp / "bad.xml"
        bad_xml.write_text(
            '<?xml version="1.0"?><testsuites><testsuite>'
            '<testcase name="t"><failure message="x"/></testcase>'
            '</testsuite></testsuites>', encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-c", probe, str(runner_path),
             str(ok_xml), str(bad_xml)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "LAZY-IMPORT-OK" in proc.stdout, proc.stdout + proc.stderr
    print("coverage: runner 在无 cocotb 环境下可 import 且退出码逻辑可测")
    return True


def test_generated_artifacts_parse_on_windows_paths():
    r"""产物在 **Windows 路径**下必须仍是合法 Python。

    ## 真实 CI 失败：只有 windows job 红，Linux 5 个 job 全绿

    生成的 docstring 里嵌了源文件路径。Windows 路径 `D:\a\fpga_toolbox\...`
    里的 `\U` 会被 Python 当成 unicode 转义起始：

        SyntaxError: (unicode error) 'unicodeescape' codec can't decode bytes
        in position 124-125: truncated \UXXXXXXXX escape

    症状指向生成物的第 1 行 docstring，很难联想到"路径没转义"；而 Linux 路径
    没有反斜杠，这个分支在开发机上永远跑不到。

    修法：嵌入 docstring 的路径统一过 `_doc_safe()`（反斜杠翻倍 + 换行压平）。
    """
    from fpga_toolbox.emitters import cocotb_harness as ch
    from fpga_toolbox.emitters.multi_port import plan_harness
    from fpga_toolbox.iface_extractor import tool_extract_interfaces

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        rtl = tdp / "combo.sv"
        rtl.write_text(_COMBO, encoding="utf-8")
        ex = tool_extract_interfaces(str(rtl))
        mod = ex["data"]["modules"][0]
        plan = plan_harness(mod)

        # 真实 CI 的路径形态：Windows runner 的 tempdir 是
        #   C:\Users\RUNNER~1\AppData\Local\Temp\tmpXXXX\out_combo\...
        # 其中 `\U`（`\Users`）才是把生成物打红的那一个 —— 用 `D:\a\...`
        # 复现不出来（`\a`/`\f`/`\t` 都是**合法**转义，ast.parse 照样通过，
        # 只有一个"恰好合法"的假夹具才会让测试显得在验某件事）。
        win_sv = ("C:\\Users\\RUNNER~1\\AppData\\Local\\Temp"
                  "\\tmpabc\\out_combo\\tb_combo_harness.sv")
        text = ch.render_cocotb_test(plan, sv_harness=win_sv,
                                     runner="run_combo_cocotb.py")
        ast.parse(text)          # 反斜杠没转义时这里就抛 SyntaxError

        runner_text = ch.render_cocotb_runner(
            plan,
            sources=["C:\\a\\rtl\\dut.sv"],
            includes=["C:\\a\\rtl\\inc"],
            defines=["FAST_MODE=1"],
        )
        ast.parse(runner_text)

        # `_doc_safe` 本身的行为：反斜杠翻倍、换行压平
        assert ch._doc_safe("a\\b") == "a\\\\b"
        assert ch._doc_safe("a\nb") == "a b"

        # ---- 引号：这是**代码注入**，不只是格式问题 ----
        # 文件名/目录名可以合法包含连续三个双引号（Linux 上实测可创建），而
        # `_doc_safe()` 的结果会被塞进生成文件的三引号 docstring。第一版只
        # 处理了反斜杠和换行，于是 out_dir 以三个双引号结尾时生成物 docstring
        # 提前闭合 -> SyntaxError: unterminated triple-quoted string literal。
        # 更糟的是带换行就能注入任意语句。
        _tq = '"' * 3
        _inject = "a" + _tq + "\nimport os\n" + _tq + "\nx = 1\n" + _tq
        for bad in ("a" + _tq + "b", "a" + ("'" * 3) + "b", 'a"b', _inject):
            esc = ch._doc_safe(bad)
            ast.parse('"""harness: ' + esc + '\n"""')
        # 注入后**不得**出现注入载荷。判据不能只看"有没有 import os" ——
        # 生成物本身合法地 import os/sys，那样断言永远为真（第一版就写错，
        # 修好的代码上也报"注入成功"）。正确的判据是注入语句里的**唯一标记**
        # `x = 1` 不能出现在模块顶层。
        _marker = "INJECTED_MARKER"
        _inject2 = "a" + _tq + "\n" + _marker + " = 1\n" + _tq
        injected_src = ch.render_cocotb_test(
            plan, sv_harness=_inject2, runner="run_cocotb.py")
        _tree = ast.parse(injected_src)
        _assigned = set()
        for _n in ast.walk(_tree):
            if isinstance(_n, ast.Assign):
                for _t in _n.targets:
                    if isinstance(_t, ast.Name):
                        _assigned.add(_t.id)
        assert _marker not in _assigned, (
            f"docstring injection executed: module-level assigns={sorted(_assigned)[:10]}")
    print("coverage: Windows 路径 + 引号注入下产物仍可解析")
    return True


def test_module_name_with_quotes_cannot_break_generated_files():
    """模块名含引号时，test/runner 两份产物都必须仍是合法 Python。

    这是同一类注入的**另一处**：`render_cocotb_runner()` 的模板把模块名插进
    文件头的 docstring 正文，而第一版只给 `sv_harness`/`runner` 两个参数过
    `_doc_safe()`，漏了模块名本身。

    SV 模块名在真实 RTL 里是标识符、不会含引号 —— 但 `plan.module_name` 来自
    解析结果与调用方传参，生成器的安全边界不能建立在"上游一定合法"之上：
    生成物一旦语法非法，用户看到的是指向生成文件第 1 行的报错，与"我的模块名
    有问题"之间毫无提示。
    """
    from fpga_toolbox.emitters import cocotb_harness as ch
    from fpga_toolbox.emitters.multi_port import HarnessPlan

    _tq = '"' * 3
    for nm in ("m" + _tq + "x", "m" + ("'" * 3) + "x", 'a"b', "normal_mod"):
        plan = HarnessPlan(module_name=nm, top_name="t")
        ast.parse(ch.render_cocotb_test(plan))
        ast.parse(ch.render_cocotb_runner(plan, sources=['/a"b/c.sv']))
    print("coverage: 模块名含引号不破坏生成物")
    return True


def test_all_four_generic_interface_kinds_get_a_real_driver():
    """四种通用接口都必须有真正驱动信号的函数，不能只登记 `NOT_DRIVEN`。

    审计二.1 原文说内部切面「80% 是非标准接口」。`generic_iface` 分了四类
    （`handshake` / `mem_port` / `ctrl_status` / `cfg`），cocotb 层必须四类
    都覆盖，否则"通用接口支持"就是一句空话。

    实测过的两个真实缺陷：

    * `cfg` 类根本没进 `_GENERIC_SPEC` -> 生成物只有一句
      `NOT_DRIVEN.append('cfg:cfg (no request members)')`，配置输入**一个
      都没驱动**。`cfg_en` 悬空成 `x` 后 `done`/`out_valid` 也是 `x`，于是
      其它接口全部表现为停滞 —— 根因却在这条被"如实登记"后忽略的接口上。
    * `ctrl_status` 的 `done` 被当成流控信号去 `_wait_high` -> 等不到就判
      `STALLED` 失败。`done` 是**状态位**，合理行为是"有界等待后报告"。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        r = _emit(tdp, _GENERIC, "gen_dut")
        arts = _art(r)
        src = Path(arts["cocotb_test"]).read_text(encoding="utf-8")

        kinds = {i.get("protocol") for i in r["data"]["interfaces"]
                 if i.get("kind") == "generic"}
        assert {"handshake", "mem_port", "ctrl_status", "cfg"} <= kinds, kinds

        # 四类都要有 driver 函数，且都不是"只登记 NOT_DRIVEN"的空壳
        for drv in arts["drivers"]:
            assert f"async def {drv}(" in src, drv
        # cfg 的两个配置输入必须真的被写（它们不在任何"请求侧角色"里）
        assert "_set(dut, nm," in src
        # ctrl_status 不得把 done 当握手去等成失败
        assert "STALLED.append" in src          # 机制仍在（dead_dut 要用）
        assert "completed" in src               # ctrl_status 的完成标记
        assert "did not assert within" in src   # 有界等待后**报告**而非失败

        # cfg 是保持而不是脉冲：配置在数据面运行期间必须持续有效
        cfg_seg = src[src.index("cfg_ports = "):]
        cfg_seg = cfg_seg[:cfg_seg.index("async def ") if "async def " in cfg_seg
                          else len(cfg_seg)]
        assert "for nm in ctrl" not in cfg_seg, (
            "cfg driver must HOLD its values, not pulse them like ctrl_status")
    print("coverage: 四类通用接口都有真实 driver（cfg 配置被驱、done 不作握手）")
    return True


def test_generic_harness_runs_clean_end_to_end():
    """四种通用接口并存的 DUT 必须端到端 PASS，且无 NOT_DRIVEN/STALLED。

    静态断言看不出"驱动写进去了但方向不对"，也看不出"配置口没驱导致 x 传播"。
    这条在**有 cocotb + iverilog** 时真的跑一遍，并要求三个接口都出现事务。
    """
    if not (shutil.which("iverilog") and _cocotb_available()):
        print("skip: requires iverilog + cocotb")
        return True

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        arts = _art(_emit(tdp, _GENERIC, "gen_dut"))
        proc = subprocess.run(
            [sys.executable, str(arts["cocotb_runner"])],
            cwd=str(Path(arts["cocotb_runner"]).parent),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=300,
        )
        out = proc.stdout + proc.stderr
        assert proc.returncode == 0, out[-3000:]
        # 四条接口都必须真的产生事务（cfg 每个配置周期一条、ctrl 一条）
        for iface in ("handshake:out", "mem_port:mem",
                      "ctrl_status:default", "cfg:cfg"):
            assert iface in out, f"{iface} produced no transaction:\n{out[-2000:]}"
        assert "NOT driven by this cocotb layer" not in out, (
            "some modelled interface was silently skipped:\n" + out[-2000:])
    print("coverage: 四类通用接口端到端 PASS（含 cfg / ctrl_status）")
    return True



def test_x_payload_is_a_failure_not_a_recorded_transfer():
    """载荷读成 `x` 的握手必须**失败**，不能被记成一次成功的 transfer。

    ## 实测过的假通过（changelog 219）

    `_get()` 为了让"个别端口缺失"不至于炸掉整轮，把 x/z 容错成默认值 0。这对
    控制信号是对的（不可知就当没有），对**载荷**是错的：`record(data=_get(...))`
    把"DUT 什么都没驱动"变成"DUT 驱动了 0"，于是下面这个 DUT

        logic [7:0] mem [0:3];          // 从未初始化
        always_ff @(posedge clk) q <= mem[0];

    报出 `interface handshake:out: 4 transfer(s)` 并 **PASS**。而同一个 DUT 走
    SV 层报 `HARNESS_STREAM_UNINIT` + `unverified` 并**非 0 退出** —— 两层对
    "什么算通过"给了相反答案，这种不一致会让使用者按哪一层都不会对。

    ## 与 STALLED 的分工

    两种失败必须分开报，因为下一步排查方向不同：

      * STALLED    —— 握手从未完成（ready/ack 没拉高）；
      * UNVERIFIED —— 握手完成了，但载荷未定义。

    若 UNVERIFIED 的情形先撞上 STALLED，错误信息会写成 "handshake never
    completed"，把人引去查 ready 为什么不拉高 —— 实际该查的是数据通路。
    """
    if not (shutil.which("iverilog") and _cocotb_available()):
        print("skip: requires iverilog + cocotb")
        return
    rtl = """module xonly (
  input  logic       clk,
  input  logic       rst_n,
  output logic       out_valid,
  output logic [7:0] out_data
);
  logic [7:0] mem [0:3];
  logic [7:0] q;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) q <= mem[0];
    else        q <= mem[0];
  end
  assign out_valid = 1'b1;
  assign out_data  = q;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        src = tdp / "xonly.sv"
        src.write_text(rtl)
        arts = _art(_emit(tdp, rtl, "xonly"))
        proc = subprocess.run(
            [sys.executable, str(arts["cocotb_runner"])],
            cwd=str(Path(arts["cocotb_runner"]).parent),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=300,
        )
        out = proc.stdout + proc.stderr
        # 1. 必须失败（否则 CI 是绿的，假通过）
        assert proc.returncode != 0, (
            f"载荷为 x 的握手被判成通过（假通过）:\n{out[-3000:]}")
        # 2. 归因必须是 UNVERIFIED，不能是 STALLED
        assert "payload read back as x/z" in out, (
            f"没有识别出载荷未定义:\n{out[-3000:]}")
        assert "handshake never completed" not in out, (
            f"把\"握手完成但载荷是 x\"错报成\"握手从未完成\" —— 归因错误，"
            f"会把人引去查 ready 而不是数据通路:\n{out[-3000:]}")
        # 3. 不得出现"记了多少次 transfer"式的成功叙述
        assert "transfer(s)" not in out or "0 transfer(s)" in out, (
            f"载荷为 x 却报告了成功 transfer 计数:\n{out[-3000:]}")


def test_multi_clock_reset_release_waits_every_domain():
    """复位释放后必须等**每个**时钟域，否则慢域的第一次采样读到复位值 x。

    实测（`axis_master`：aclk 域 + pclk 域，`aresetn`/`presetn` 分属两域）：
    旧实现释复位后只 `await _tick(clocks[0])`，pclk 域在 presetn 还没被采到
    时就开始第一次采样，读到 `x` —— 而 DUT 完全正常（单独 iverilog 探针在
    pclk 第一个沿就读到确定的 `wid=0`）。

    症状会被归到"载荷未驱动"（UNVERIFIED），而根因是**释复位与时钟域不匹配**。
    只多等一拍不够：谁先跑取决于周期比，换个 DUT 就复发。
    """
    if not (shutil.which("iverilog") and _cocotb_available()):
        print("skip: requires iverilog + cocotb")
        return
    rtl = """module twodom (
  input  logic        aclk,
  input  logic        aresetn,
  input  logic        pclk,
  input  logic        presetn,
  output logic        wvalid,
  output logic [15:0] wid,
  input  logic        wready
);
  logic [15:0] c;
  always_ff @(posedge pclk or negedge presetn)
    if (!presetn) c <= 16'd0; else if (wvalid && wready) c <= c + 16'd3;
  assign wvalid = 1'b1;
  assign wid    = c;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        arts = _art(_emit(tdp, rtl, "twodom"))
        test_py = Path(arts["cocotb_test"]).read_text(encoding="utf-8")
        # 静态：释复位后两个时钟域都出现了 _tick
        after = test_py.split("release_resets", 1)[-1]
        assert "await _tick(dut, 'aclk', 2)" in after, (
            f"释复位后没有等待 aclk 域:\n{after[:800]}")
        assert "await _tick(dut, 'pclk', 2)" in after, (
            f"释复位后没有等待 pclk 域 —— pclk 域会读到复位值 x:\n{after[:800]}")
        proc = subprocess.run(
            [sys.executable, str(arts["cocotb_runner"])],
            cwd=str(Path(arts["cocotb_runner"]).parent),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=300,
        )
        out = proc.stdout + proc.stderr
        assert proc.returncode == 0, (
            f"双时钟域 DUT 被判失败（很可能是释复位只等了一个域）:\n{out[-3000:]}")


def test_x_status_bit_is_unknown_not_negative():
    """`done=x` 必须报成"是否完成未知"，不能报成"没完成"。

    ctrl_status 的语义与 stream 不同：`done` 是**状态位**，不是流控。等不到
    它只报告、不判失败（结构 harness 不负责配好所有使能）。但"等不到"有两种：
    `done=0`（确实没完成）和 `done=x`（根本不知道）。用 `_get()` 会把后者
    折成前者 —— 报出「done did not assert within 64 cycles」，而事实是它
    从来没被定义过，排查方向完全不同。

    SV 层已经分开（`HARNESS_CTRL_UNRESOLVED` + `unverified++`），本层要对齐。
    """
    if not (shutil.which("iverilog") and _cocotb_available()):
        print("skip: requires iverilog + cocotb")
        return
    rtl = """module cdut (
  input  logic clk,
  input  logic rst_n,
  input  logic start,
  output logic done,
  input  logic cfg_mode
);
  logic [7:0] mem [0:3];
  assign done = mem[0];   // 未初始化 -> X
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        arts = _art(_emit(tdp, rtl, "cdut"))
        proc = subprocess.run(
            [sys.executable, str(arts["cocotb_runner"])],
            cwd=str(Path(arts["cocotb_runner"]).parent),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=300,
        )
        out = proc.stdout + proc.stderr
        # 1. 必须明确说"未知"，而不是"没完成"
        assert "UNKNOWN" in out, (
            f"`done=x` 没有被报成\"未知\"（很可能被当成 0 处理）:\n{out[-3000:]}")
        assert "did not assert within" not in out, (
            f"`done=x` 被错报成\"没完成\"—— 归因错误，会把排查引向"
            f"\"使能没配好\"而不是\"状态位没定义\":\n{out[-3000:]}")
        # 2. 没有其它确定观测时，整轮应判失败（与 SV 层口径一致）
        #    （本 DUT 只有一个 status 接口，全部未定义 -> 无确定值可核对）
        assert proc.returncode != 0, (
            f"整轮没有任何确定观测却 PASS（假通过）:\n{out[-3000:]}")


def test_cocotb_drives_every_cfg_port_not_just_the_first():
    """cocotb 层必须驱动同接口的**全部** cfg 口，不能只驱动第一个。

    227 的缺陷在 cocotb 层有同样的形态：`role_map` 是单值 dict，
    `req`（= `_request_members`）里同一个 cfg 槽位只装一个端口，于是
    `cfg_bypass` 既不会被 `cfg_values` 下发、也不会被 keep-alive 覆盖 ——
    它落进 `out_of_scope_ports` 被 tie 成 `1'b0`。

    而 SV 层修好了同一缺陷，所以**修一层不修另一层 = 层间不一致**（219 的
    教训）：SV 跑 mode=5+bypass=1，cocotb 跑 mode=5+bypass=0，
    两份报告都说通过，但测的是两个不同设计。

    判据是**生成物文本**（静态）：`cfg_values = {'cfg_mode': 5,
    'cfg_bypass': 1}` 两项都必须出现，且 keep-alive 只覆盖未指定的口。
    """
    if not (shutil.which("iverilog") and _cocotb_available()):
        print("skip: requires iverilog + cocotb")
        return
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
        # `cfg_mode` 是 2 bit（最大 3），取 3 而不是 5 —— 否则会被 225 的
        # E109 位宽校验拒绝（那正是它该做的事：拦住会静默截断的值）。
        arts = _art(_emit(tdp, rtl, "mm", cfg_values={"cfg_mode": 3,
                                                       "cfg_bypass": 1}))
        test_py = Path(arts["cocotb_test"]).read_text(encoding="utf-8")
        # 两个用户指定的口都要进 cocotb 的 cfg_values
        assert "cfg_values = {'cfg_mode': 3, 'cfg_bypass': 1}" in test_py, (
            "cocotb 层只下发了部分 cfg 口 —— 未下发的会被 out_of_scope "
            "tie 成 1'b0，与 SV 层不一致:\n"
            + "\n".join(ln for ln in test_py.splitlines() if "cfg" in ln)[:600])
        # 未指定的 cfg_en 必须仍有 keep-alive
        assert "cfg_en" in test_py, (
            "未指定的 cfg_en 应被 keep-alive 覆盖:\n"
            + "\n".join(ln for ln in test_py.splitlines() if "cfg" in ln)[:600])


def test_cfg_values_reach_the_cocotb_layer_too():
    """`cfg_values` 必须同时在 cocotb 层生效，且与 SV 层同源。

    ## 为什么必须两层都验

    219 的教训：同一份 DUT 在两个层得到**相反结论**时，使用者信哪个都是赌。
    配置值更严重 —— 两层跑的是**不同配置**，等于两个人在测两个不同的设计，
    而两份报告都会说"通过"。

    ## 判据用 DUT 输出反证，不看生成物文本

    只看生成物里有 `cfg_values = {...}` 不够（那是"我以为配了"，不是
    "DUT 真的收到了"）。fixture 让输出直接反映配置值：

        assign out_data = {4'b0, cfg_mode} << 1;

    于是 `cfg_mode=7` 必须观测到 `out_data=14`。生成物文本断言 + 运行时
    观测断言各一条，缺一不可。
    """
    if not (shutil.which("iverilog") and _cocotb_available()):
        print("skip: requires iverilog + cocotb")
        return
    rtl = """module cd (
  input  logic       clk,
  input  logic       rst_n,
  input  logic [3:0] cfg_mode,
  output logic [7:0] out_data,
  output logic       out_valid
);
  assign out_valid = 1'b1;
  assign out_data  = {4'b0, cfg_mode} << 1;
endmodule
"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        for val, expected in ((0, 0), (3, 6), (7, 14), (15, 30)):
            # 每组取值用**独立子目录**：`_emit` 的 out_dir 是
            # `tmp/out_<name>`，同目录反复生成会互相覆盖产物。
            sub = tdp / f"v{val}"
            sub.mkdir()
            arts = _art(_emit(sub, rtl, "cd", cfg_values={"cfg_mode": val}))
            test_py = Path(arts["cocotb_test"]).read_text(encoding="utf-8")
            # 1. 静态：配置值来自调用方，而不是按位置猜的占位值
            assert f"cfg_values = {{'cfg_mode': {val}}}" in test_py, (
                f"cfg_values 没有进 cocotb 生成物 (val={val}):\n"
                f"{[ln for ln in test_py.splitlines() if 'cfg' in ln][:10]}")
            # 2. 动态：DUT 的输出必须真的随配置变化
            proc = subprocess.run(
                [sys.executable, str(arts["cocotb_runner"])],
                cwd=str(Path(arts["cocotb_runner"]).parent),
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300,
            )
            out = proc.stdout + proc.stderr
            assert proc.returncode == 0, out[-2500:]
            # 3. **反证 DUT 真的收到了这个配置值**：把生成物里的 cfg driver
            #    插一条观测打印，读出 out_data 与期望核对。
            #
            #    只断言 returncode==0 是不够的 —— 配置值没送达时 DUT 一样
            #    跑得完、一样 PASS（这正是本测试要防的假通过）。
            tf = Path(arts["cocotb_test"])
            src = tf.read_text(encoding="utf-8")
            marker = "    record('cfg:default', configured=list(('cfg_mode',)))"
            assert marker in src, (
                f"cfg driver 形状变了，测试需要同步更新:\n"
                f"{[ln for ln in src.splitlines() if 'configured=' in ln]}")
            src = src.replace(
                marker,
                marker + "\n"
                "    await _tick(dut, 'clk', 2)\n"
                '    dut._log.info("CFGPROBE %0d", _get(dut, "out_data", -999))')
            tf.write_text(src, encoding="utf-8")
            proc2 = subprocess.run(
                [sys.executable, str(arts["cocotb_runner"])],
                cwd=str(Path(arts["cocotb_runner"]).parent),
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300,
            )
            out2 = proc2.stdout + proc2.stderr
            probed = [ln.split("CFGPROBE")[1].strip()
                      for ln in out2.splitlines() if "CFGPROBE" in ln]
            assert probed, f"没读到 out_data 观测（val={val}）:\n{out2[-2000:]}"
            assert int(probed[0]) == expected, (
                f"cfg_mode={val} 时 DUT 的 out_data 应为 {expected}，"
                f"实际 {probed[0]} —— 配置值没有真正送达 DUT")
    print("coverage: cfg_values 在 cocotb 层生效（4 组取值静态+动态反证）")

def test_filelist_defines_reach_the_cocotb_runner():
    r"""`.f` filelist 里的 `+define+` 必须进到生成 runner 的 defines 里。

    审计一.1 的核心：真实 RTL 用 `` `ifdef `` 切换**端口位宽**。宏没传进去，
    cocotb 拿到的 AST 与实际综合形态不一致 —— 生成物按 16 位驱动一个 32 位
    端口，或反之，跑起来就是位宽截断/`x`，而错误信息完全指不到"宏没传"。

    这条用 `` `ifdef `` 真实改变位宽的夹具，断言 SV harness 里声明出 32 位。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        (tdp / "inc").mkdir()
        (tdp / "inc" / "defs.svh").write_text("// header\n", encoding="utf-8")
        rtl = tdp / "dut.sv"
        rtl.write_text(
            "`ifdef WIDE\n`define DW 31:0\n`else\n`define DW 15:0\n`endif\n"
            "module gen_dut (\n"
            "  input logic clk, input logic rst_n,\n"
            "  input logic mem_wr_en, input logic [7:0] mem_addr,\n"
            "  input logic [`DW] mem_wdata, output logic [`DW] mem_rdata,\n"
            "  input logic start, output logic done,\n"
            "  output logic out_valid, output logic [`DW] out_data,\n"
            "  input logic out_ready,\n"
            "  input logic [3:0] cfg_mode, input logic cfg_en\n"
            ");\n"
            "  assign mem_rdata = mem_wdata; assign done = cfg_en;\n"
            "  assign out_valid = cfg_en; assign out_data = mem_wdata;\n"
            "endmodule\n", encoding="utf-8")
        fl = tdp / "proj.f"
        fl.write_text(f"+define+WIDE\n+incdir+{tdp / 'inc'}\n{rtl}\n",
                      encoding="utf-8")

        r = tool_emit_harness(rtl_file=str(rtl), out_dir=str(tdp / "out"),
                              filelist=str(fl), cocotb=True,
                              backend="iverilog", include_deps=False)
        assert r["ok"], r.get("error")
        arts = _art(r)

        # 宏必须体现在产物里：32 位端口（WIDE 生效）
        sv = Path(r["data"]["artifacts"]["sv_harness"]).read_text(encoding="utf-8")
        assert "logic [31:0] h_mem_wdata" in sv, (
            "the +define+WIDE from the .f filelist did not reach parsing; "
            "width stayed 16-bit")
        runner = Path(arts["cocotb_runner"]).read_text(encoding="utf-8")
        assert "'WIDE'" in runner, (
            "generated runner must pass the filelist macro to the simulator")
    print("coverage: .f 的 +define+ 透传到 cocotb runner 与端口位宽")
    return True


def _cocotb_available() -> bool:
    """cocotb 是否可 import（CI 里没有，动态断言需跳过）。

    异常也要吞：本仓库的"零 cocotb 环境"模拟用一个 `find_spec` 钩子抛
    `ImportError` 来屏蔽模块，而 `importlib.util.find_spec()` 会把那个
    异常往上抛 —— 只捕 `None` 不够。
    """
    try:
        return importlib.util.find_spec("cocotb") is not None
    except (ImportError, ValueError):
        return False


# ---------------------------------------------------------------------------
# 8. 默认关闭：不开 cocotb 时不产生 Python 产物
# ---------------------------------------------------------------------------
def test_cocotb_layer_is_opt_in():
    """`cocotb` 默认 false：不产生任何 Python 产物。

    默认口径必须保持"纯 SV、零 Python 依赖" —— 多数调用方只想要一个能跑的
    harness，多写三个文件是噪音。同时验证不开时 `artifacts.cocotb` 不存在，
    这样调用方可以用 `in` 判断而不是去读空字典。
    """
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        rtl = tdp / "combo.sv"
        rtl.write_text(_COMBO, encoding="utf-8")
        r = tool_emit_harness(rtl_file=str(rtl), out_dir=str(tdp / "out"))
        assert r["ok"], r.get("error")
        assert "cocotb" not in (r["data"]["artifacts"] or {})
        assert list((tdp / "out").glob("*.py")) == []
        assert (tdp / "out" / "tb_combo_harness.sv").is_file()
    print("coverage: cocotb 层默认关闭")
    return True


# ---------------------------------------------------------------------------
# 9. MCP 契约：schema 里必须有 cocotb 且能通过 call_tool 走到
# ---------------------------------------------------------------------------
def test_schema_declares_cocotb_and_call_tool_reaches_it():
    """必须能通过 MCP `call_tool` 路径打开 cocotb 层（不只是直接调函数）。"""
    from fpga_toolbox.registry import TOOL_REGISTRY
    props = TOOL_REGISTRY["emit_harness"]["inputSchema"]["properties"]
    assert "cocotb" in props, sorted(props)
    assert props["cocotb"]["type"] == "boolean"
    assert "cocotb" not in (TOOL_REGISTRY["emit_harness"]["inputSchema"]
                            .get("required") or []), (
        "cocotb must stay optional: requiring it would break every existing "
        "caller")

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        rtl = tdp / "combo.sv"
        rtl.write_text(_COMBO, encoding="utf-8")
        r = call_tool("emit_harness", {"rtl_file": str(rtl),
                                       "out_dir": str(tdp / "out"),
                                       "cocotb": True})
        assert r["ok"], r.get("error")
        arts = (r["data"]["artifacts"] or {}).get("cocotb") or {}
        assert Path(arts["cocotb_test"]).is_file()
    print("coverage: MCP call_tool 路径可达 + schema 可选参数")
    return True


# ---------------------------------------------------------------------------
# 10. 报告如实：说明 cocotb 层需要什么、怎么跑
# ---------------------------------------------------------------------------
def test_report_states_runtime_requirement_and_run_command():
    """回传里必须写明"运行时才需要 cocotb"以及具体运行命令。"""
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        r = _emit(tdp, _COMBO, "combo")
        arts = _art(r)
        assert arts["requires"] == ["cocotb"]
        assert arts["run"].startswith("cd ")
        assert "python run_combo_cocotb.py" in arts["run"]

        # W120 说明里必须区分「生成零依赖」与「运行需要 cocotb」——
        # 这两件事混为一谈会让调用方以为必须装 cocotb 才能用这个工具。
        msgs = " ".join(d["message"] for d in (r.get("diagnostics") or [])
                        if d.get("code") == "W120")
        assert "cocotb" in msgs
        assert "generation" in msgs and "no cocotb dependency" in msgs, msgs
    print("coverage: 报告区分生成期/运行期依赖")
    return True


def main() -> int:
    print("== test_generation_needs_no_cocotb_and_emits_parseable_python ==")
    test_generation_needs_no_cocotb_and_emits_parseable_python()
    print("== test_generated_test_has_driver_per_interface_and_golden_todos ==")
    test_generated_test_has_driver_per_interface_and_golden_todos()
    print("== test_dut_outputs_are_never_driven_by_the_python_layer ==")
    test_dut_outputs_are_never_driven_by_the_python_layer()
    print("== test_dut_as_master_responds_instead_of_driving ==")
    test_dut_as_master_responds_instead_of_driving()
    print("== test_every_clock_domain_is_started ==")
    test_every_clock_domain_is_started()
    print("== test_txn_module_records_dicts_that_the_scoreboard_accepts ==")
    test_txn_module_records_dicts_that_the_scoreboard_accepts()
    print("== test_stalled_handshake_is_a_failure_not_a_recorded_transfer ==")
    test_stalled_handshake_is_a_failure_not_a_recorded_transfer()
    print("== test_runner_exit_code_reflects_failing_testcase ==")
    test_runner_exit_code_reflects_failing_testcase()
    print("== test_generated_runner_is_importable_without_cocotb ==")
    test_generated_runner_is_importable_without_cocotb()
    print("== test_generated_artifacts_parse_on_windows_paths ==")
    test_generated_artifacts_parse_on_windows_paths()
    print("== test_module_name_with_quotes_cannot_break_generated_files ==")
    test_module_name_with_quotes_cannot_break_generated_files()
    print("== test_all_four_generic_interface_kinds_get_a_real_driver ==")
    test_all_four_generic_interface_kinds_get_a_real_driver()
    print("== test_generic_harness_runs_clean_end_to_end ==")
    test_generic_harness_runs_clean_end_to_end()
    print("== test_x_payload_is_a_failure_not_a_recorded_transfer ==")
    test_x_payload_is_a_failure_not_a_recorded_transfer()
    print("== test_multi_clock_reset_release_waits_every_domain ==")
    test_multi_clock_reset_release_waits_every_domain()
    print("== test_x_status_bit_is_unknown_not_negative ==")
    test_x_status_bit_is_unknown_not_negative()
    print("== test_cocotb_drives_every_cfg_port_not_just_the_first ==")
    test_cocotb_drives_every_cfg_port_not_just_the_first()
    print("== test_cfg_values_reach_the_cocotb_layer_too ==")
    test_cfg_values_reach_the_cocotb_layer_too()
    print("== test_filelist_defines_reach_the_cocotb_runner ==")
    test_filelist_defines_reach_the_cocotb_runner()
    print("== test_cocotb_layer_is_opt_in ==")
    test_cocotb_layer_is_opt_in()
    print("== test_schema_declares_cocotb_and_call_tool_reaches_it ==")
    test_schema_declares_cocotb_and_call_tool_reaches_it()
    print("== test_report_states_runtime_requirement_and_run_command ==")
    test_report_states_runtime_requirement_and_run_command()
    print("ALL test_cocotb_harness.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

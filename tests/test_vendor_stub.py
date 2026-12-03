"""厂商原语 / 加密 IP 的端口级黑盒 Stub 回归。

## 这批测试守的是什么

真实 FPGA 工程大量例化**仓库里没有定义**的模块：`MMCME2_BASE`、
`xpm_fifo_sync`、`IBUFDS`、加密 IP、未 clone 的子模块。旧行为只报 W102 就停
在那里 —— 对"知道有问题"有用，对"能跑起来"没用：沙箱里
`%error: Cannot find file containing module` 直接编译失败。

`resolve_deps(stub_unresolved=True)` 从**例化处**反推端口（方向/位宽），生成
空壳模块，并把路径追加进 `all_files`。

## 三个在实现中撞到的真实缺陷

1. **方向推理反了**：第一版把「连接到父模块 input 端口」判成原语 **output**。
   实际数据流向是「外部 → 父模块 input 端口 → 原语端口」，所以原语侧是
   **input**。实测 `MMCME2_BASE.CLKIN1` 被判成 output，生成的桩在
   elaboration 时方向冲突。
2. **数字字面量被当成信号名**：`8'h00` 被 `[A-Za-z_]\\w*` 扫出 `h00`，污染
   信号用法表。必须先剥 `\\d*'[sS]?[bBoOdDhH]…` 形式。
3. **inout 比例 92%**：只靠「父模块端口方向」判定时，绝大多数内部 wire 都推不出
   方向，桩的信息量几乎为零。加了「信号用法反推」（被 assign 驱动 -> 原语收数据；
   只被消费 -> 原语产出）后降到 50%。

## 诚实性约束

桩**不是真实行为**：输出会是 0/X。所以三件事必须成立：

* 每个桩文件带显眼 banner（`AUTO-GENERATED STUB — NOT A REAL IMPLEMENTATION`）
* `stubbed_modules` 明确列出桩化了哪些模块
* **默认不生成**（`stub_unresolved=False`），避免「编译通过」掩盖「功能缺失」
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fpga_toolbox.registry import call_tool  # noqa: E402
from fpga_toolbox.vendor_stub import (  # noqa: E402
    infer_signal_usage,
    infer_stubs,
    render_stub_files,
)

#: 一份例化两个厂商原语的顶层（仓库里没有它们的定义）
VENDOR_TOP = """module top(
  input  logic clk, rst_n,
  input  logic [7:0] din,
  output logic [7:0] dout
);
  logic clk_100m, locked;
  logic [7:0] fifo_dout;
  logic fifo_valid;

  MMCME2_BASE #(.CLKIN1_PERIOD(10.0)) u_mmcm (
    .CLKIN1(clk), .CLKOUT0(clk_100m), .LOCKED(locked));

  xpm_fifo_sync #(.WIDTH(8), .FIFO_DEPTH(16)) u_fifo (
    .wr_clk(clk), .rd_clk(clk_100m),
    .din(din), .dout(fifo_dout),
    .wr_en(locked), .empty(), .full(),
    .rd_en(1'b1), .valid(fifo_valid));

  assign dout = fifo_valid ? fifo_dout : 8'h00;
endmodule
"""


def test_signal_usage_inference() -> None:
    """信号用法反推：assign 左侧 -> source，只在右侧 -> sink。

    这是把 inout 比例从 92% 降到 50% 的关键判据。数字字面量必须先剥掉，
    否则 `8'h00` 的 `h00` 会被当成信号名污染结果。
    """
    print("coverage: 信号用法反推")
    usage = infer_signal_usage(
        "module m; assign dout = valid ? data : 8'h00; endmodule")
    assert usage.get("dout") == "source", f"assign 左侧 = source; got {usage}"
    assert usage.get("valid") == "sink", f"只在右侧 = sink; got {usage}"
    assert usage.get("data") == "sink", usage
    # 数字字面量不能变成信号
    assert "h00" not in usage, f"数字字面量被当成信号: {sorted(usage)}"
    assert not any(k.startswith("h") and k[1:].isdigit() for k in usage), usage

    # always 块里的非阻塞赋值目标是 source
    u2 = infer_signal_usage(
        "module m; always_ff @(posedge clk) q <= d; endmodule")
    assert u2.get("q") == "source", u2
    assert u2.get("clk") == "sink", f"敏感列表里的信号 = 被消费; {u2}"
    assert u2.get("d") == "sink", u2


def test_stub_port_directions_follow_data_flow() -> None:
    """方向必须按**数据流向**推断（第一版把方向写反了）。

    判据：
      * 连接父模块 **input** 端口 -> 原语 **input**
        （外部 → 父模块 input → 原语，原语收数据）
      * 连接父模块 **output** 端口 -> 原语 **output**
      * 连接常量 -> 原语 **input**
      * 内部信号按其用法推（source -> input，sink -> output）
      * 实在推不出 -> inout + 告警（宁可 inout 也不瞎猜）
    """
    print("coverage: stub 方向按数据流向")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "top.sv").write_text(VENDOR_TOP, encoding="utf-8")
        if not shutil_which("slang"):
            # 未解析例化检测依赖 slang（repo_indexer 的既定设计：宁缺勿噪）。
            # 无 slang 时直接测纯函数层，不静默跳过。
            print("  (no slang: 用纯函数层验证方向推断)")
            _check_direction_pure()
            return

        r = call_tool("resolve_deps", {
            "target_module": "top", "project_root": str(root),
            "stub_unresolved": True})
        assert r["ok"], r.get("error")
        stubs = r["data"].get("stubbed_modules") or []
        assert "MMCME2_BASE" in stubs, f"必须桩化 MMCME2_BASE; got {stubs}"

        # 读生成的桩文件，检查 MMCME2_BASE 的 CLKIN1 是 input
        stub_files = r["data"].get("stub_files") or []
        mmcm = next(p for p in stub_files if "MMCME2_BASE" in p)
        text = Path(mmcm).read_text(encoding="utf-8")
        import re
        m = re.search(r"^\s*(input|output|inout)\s+CLKIN1;", text, re.M)
        assert m, f"CLKIN1 端口未生成:\n{text}"
        assert m.group(1) == "input", (
            f"CLKIN1 接父模块 input 端口 clk，数据流进原语，必须是 input; "
            f"got {m.group(1)}（第一版写反成 output，elaboration 会失败）")


def _check_direction_pure() -> None:
    """纯函数层验证方向推断（无 slang 时也能跑）。"""
    src = VENDOR_TOP
    stubs = infer_stubs(
        {"top.sv": src}, {"top": ["MMCME2_BASE"]},
        widths={"top": {"clk": 1, "clk_100m": 1, "locked": 1}},
        module_dirs={"top": {"clk", "rst_n", "din"}},
        module_outputs={"top": {"dout"}},
        module_usage={"top": infer_signal_usage(src)})
    st = stubs.get("MMCME2_BASE")
    assert st is not None, stubs
    by_name = {p.name: p for p in st.ports}
    assert by_name["CLKIN1"].direction == "input", (
        f"接父模块 input 端口 -> 原语 input; got {by_name['CLKIN1'].direction}")
    # 内部 wire 无法判定 -> inout + 告警（不能瞎猜）
    assert by_name["CLKOUT0"].direction == "inout", by_name["CLKOUT0"]
    assert any("CLKOUT0" in w for w in st.warnings), st.warnings


def test_stub_generation_is_opt_in_and_self_describing() -> None:
    """桩必须**显式开启**，且生成物要显眼标注"这不是实现"。

    默认关闭的理由：桩的输出是 0/X，静默生成会让「编译通过」掩盖
    「功能缺失」。这类假通过正是本仓库一路在防的。
    """
    print("coverage: stub 默认关闭 + 自描述")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "top.sv").write_text(VENDOR_TOP, encoding="utf-8")

        # 默认不生成
        r = call_tool("resolve_deps", {
            "target_module": "top", "project_root": str(root)})
        assert r["ok"], r.get("error")
        assert not (r["data"].get("stub_files") or []), (
            "默认不该生成桩（会让「编译通过」掩盖「功能缺失」）")
        assert not (r["data"].get("stubbed_modules") or [])

    # 生成物的 banner 必须存在且显眼
    stubs = infer_stubs(
        {"top.sv": VENDOR_TOP}, {"top": ["MMCME2_BASE"]},
        widths={"top": {"clk": 1}}, module_dirs={"top": {"clk"}})
    text = render_stub_files(stubs)["MMCME2_BASE_stub.sv"]
    assert "AUTO-GENERATED STUB" in text, "必须有 AUTO-GENERATED STUB 标记"
    assert "NOT A REAL IMPLEMENTATION" in text, text[:300]
    assert "Do NOT use it to validate functional correctness" in text, (
        "必须明说不能用于功能验证")
    assert "MMCME2_BASE" in text and "module MMCME2_BASE" in text, text[:400]
    assert "endmodule" in text, "必须是完整可编译的模块"


def test_stub_files_are_listed_in_all_files() -> None:
    """桩路径必须进 `all_files` —— 否则调用方拿闭包清单去沙箱还是缺文件。"""
    print("coverage: 桩进 all_files")
    if not shutil_which("slang"):
        print("  (skipped: 未解析例化检测依赖 slang)")
        return
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "top.sv").write_text(VENDOR_TOP, encoding="utf-8")
        r = call_tool("resolve_deps", {
            "target_module": "top", "project_root": str(root),
            "stub_unresolved": True})
        assert r["ok"], r.get("error")
        d = r["data"]
        all_files = d.get("all_files") or []
        stub_files = d.get("stub_files") or []
        assert stub_files, "应该生成了桩文件"
        # 断言「桩的**文件名**出现在 all_files 里」，而不是 exact relative_to：
        # Windows 上临时目录的 8.3 短名（`RUNNER~1`）会让 relative_to 抛
        # ValueError（CI windows job 实测）。文件名匹配足以验证「桩被登记」。
        all_names = {Path(f).name for f in all_files}
        for sp in stub_files:
            assert Path(sp).name in all_names, (
                f"桩 {Path(sp).name} 必须出现在 all_files 里（调用方按它拷贝"
                f"沙箱）; all_files={all_files}")
            assert Path(sp).is_file(), sp


def test_unresolved_warning_still_reported() -> None:
    """生成桩之后 W102 仍然要报 —— 「有桩」不等于「问题消失」。

    桩让设计能编译，但"这个模块在仓库里不存在"这个事实必须继续可见，
    否则调用方会以为依赖是完整的。
    """
    print("coverage: 桩化后仍报 W102")
    if not shutil_which("slang"):
        print("  (skipped: 未解析例化检测依赖 slang)")
        return
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "top.sv").write_text(VENDOR_TOP, encoding="utf-8")
        r = call_tool("resolve_deps", {
            "target_module": "top", "project_root": str(root),
            "stub_unresolved": True})
        codes = [x["code"] for x in (r.get("diagnostics") or [])]
        assert "W102" in codes, f"未定义模块必须仍报 W102; got {codes}"
        # 桩化不改变「闭包不完整」的事实
        assert r["data"].get("closure_is_complete") is False, (
            "有未解析例化时闭包就是不完整的，桩不该改变这个判断")


def shutil_which(name: str):
    import shutil
    return shutil.which(name)


def main() -> int:
    test_signal_usage_inference()
    test_stub_port_directions_follow_data_flow()
    test_stub_generation_is_opt_in_and_self_describing()
    test_stub_files_are_listed_in_all_files()
    test_unresolved_warning_still_reported()
    print("ALL test_vendor_stub.py TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

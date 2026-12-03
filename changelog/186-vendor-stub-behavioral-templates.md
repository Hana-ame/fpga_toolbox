# 186 · `vendor_stub` 支持 PLL/FIFO/BRAM 可选最小行为桩

> 对应评审报告 `changelog/183-large-project-segmented-fixture-review.md` **第 1.3 项**。

## 问题与根因

`fpga_toolbox/vendor_stub.py` 的 `StubModule.to_verilog()` 此前只生成端口级空壳并将多 bit 输出 tie 为 `'0'`。在分段测试中，若被测模块依赖 PLL/MMCM 的 `LOCKED` 释放复位、或经过 `xpm_fifo` / `blk_mem_gen` 传递数据，纯空壳会导致下游永久处于复位态或读出全 0/X。

## 修改内容

1. **`fpga_toolbox/vendor_stub.py`**：
   - 新增 `STUB_BANNER_BEHAVIORAL` 明确声明该模块为简化行为桩而非周期精确的厂商硅片模型。
   - `StubModule` 新增 `detect_primitive_kind()` 方法，识别 `pll`（`mmcm`/`pll`/`clk_wiz`/`clocking`）、`fifo`（`fifo`）与 `bram`（`bram`/`blk_mem`/`ram`/`rom`）。
   - `StubModule.to_verilog(*, behavioral: bool = False)`：默认 `False` 保持既有纯黑盒空壳行为完全兼容；当 `behavioral=True` 时，分别为 PLL 生成时钟透传与 `LOCKED = 1'b1`，为 FIFO 生成 16 深度环形缓冲区行为，为 BRAM 生成 256 深度同步存储阵列行为。

## 验证

- `tests/test_review_183_fixes.py::test_1_3_vendor_stub_behavioral_templates`：验证 `MMCME2_BASE`、`xpm_fifo_sync`、`blk_mem_gen_0` 在 `behavioral=True` 下正确生成对应行为逻辑，且 `behavioral=False` 维持原空壳输出。
- `tests/test_vendor_stub.py` 全量通过。

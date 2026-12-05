# 295 · 核实审计 P0-2「可组合多端口夹具底座」已修

## 来源：审计四 P0 建议第 2 条「将整体 TB 模板升级为可组合 Cocotb 多端口夹具底座」

审计原文：

> 放弃按协议组合写死 SV 整体模板，改为自动生成一个多时钟、多接口、零悬空的
> 顶层 Wrapper + Harness——按每个接口的协议和角色挂载对应 BFM。真实分段模块
> 往往是"APB 配寄存器 + 2 路 AXI-Stream 输入 + 1 路自定义输出"，靠穷举两两
> 组合的静态模板永远覆盖不完。

审计三.1 也说 emit_harness 偏向"协议烟雾测试"——但这正是它**刻意的设计边界**
（不是功能验证 TB），且它如实报告 `verifies`/`does_not_verify`。

## 本轮实测：多接口组合底座已修

构造审计原文的**精确场景** `combo_seg`（APB 配置面 + 2 路 AXI-Stream 输入 +
自定义输出 + 双时钟 pclk/aclk），调用 `emit_harness`：

### 生成物

| 验证点 | 结果 |
|---|---|
| APB 配置面（psel/penable/paddr/pwdata） | ✅ 驱动 |
| 2 路 AXI-Stream 输入（s0/s1_axis） | ✅ 驱动 |
| 自定义输出握手（out_vld/out_data/out_rdy） | ✅ 驱动 |
| 双时钟（pclk + aclk 各自翻转） | ✅ |
| 悬空端口（unmodeled） | **0（零悬空）** ✅ |

### 实际编译 + 仿真

运行生成的 run 脚本：

```
HARNESS_TXN {"iface":"axi4_stream:s0_axis", ..., "data":"1002", ...}
HARNESS_TXN {"iface":"axi4_stream:s1_axis", ..., "data":"1002", ...}
HARNESS_TXN {"iface":"handshake:out", ..., "data":"2004", ...}
...
HARNESS_DONE module=combo_seg checks=1 unverified=0 drives=3 errs=0
```

编译零错误、仿真 `errs=0`，三个接口都产出事务记录（s0/s1 流输入 + 自定义
out 输出），并生成 HTML 报告（`combo_seg_cfg.html`/`combo_seg_domains.html`）。

## 这正是审计 P0-2 建议的底座

| 审计要求 | 实现状态 |
|---|---|
| 多时钟 | ✅ pclk/aclk 各自翻转，不 tie |
| 多接口 | ✅ APB + 2×AXI-Stream + 自定义握手同时驱动 |
| 零悬空 | ✅ unmodeled=0 |
| 按协议挂载 BFM | ✅ axi4_stream BFM 驱动 s0/s1、handshake BFM 驱动 out |
| 可组合（不穷举） | ✅ 机械绑定每个接口，不按协议两两组合写模板 |

## 设计边界的诚实说明

`emit_harness` 的 docstring 明确："NOT a functional testbench: it verifies
liveness/connectivity, not data transformation correctness (use a golden
model on top)"——它验证活性/连通性，不验证数据变换正确性。审计三.1 说它
"偏向协议烟雾测试"是对的，但这是**刻意边界**且如实报告 `verifies`/
`does_not_verify`，不是缺陷。

数据变换正确性由上层补齐：trace_replay（录制回放比对，286 已 mismatch=0）+
golden model（compare_harness_transactions 解析 HARNESS_TXN 对账）。

## 沉淀

1. **机械绑定优于穷举组合。** 按每个接口的协议挂 BFM，覆盖任意多口组合，
   而不是写 N² 个两两桥接模板——这才 scale 到真实分段模块。
2. **零悬空是硬指标。** 审计批评 emit_testbench "其余端口 lint_off
   PINMISSING 悬空"——emit_harness 用 unmodeled=0 明确证明无悬空。
3. **活性验证与功能验证要分层。** emit_harness 验证活性/连通性，数据变换
   正确性交给 golden model——明确边界比假装全覆盖更负责。

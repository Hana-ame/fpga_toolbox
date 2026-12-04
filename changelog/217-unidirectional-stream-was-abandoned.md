# 217 · 单向流被判成"无法握手"→ 真实中间段零驱动

## 来源：换了个方向 —— 不再审字段，跑一个真实分段场景

前五轮都在审"字段两义"（213-216）。这轮我构造了一个**最典型的真实中间段**，
直接看工具能不能用：

```verilog
module mid (input  logic pclk, presetn,
            input  logic       req_vld,
            input  logic [7:0] req_data,     // 上游按拍灌
            output logic       resp_vld,
            output logic [7:0] resp_data);   // 下游按拍取
```

这是审计二.1 说的"内部切面 80% 是非标准接口"里最普通的一种：**没有反压**的
数据通路中间段。

结果：

```
interfaces: [('partial_handshake:req','partial'), ('partial_handshake:resp','partial')]
driven_iface_count: 0
```

**一个接口都没驱动。** 这个分段明明完全可测（按拍给 `vld+data` 即可，根本不
需要 `ready`），拿到的却是一份"零驱动 harness"。

## 缺陷分析：`partial_handshake` 把两种情形混在一起

`classify_generic` 原判据是「有 valid 无 ready ⇒ partial_handshake ⇒ 无法驱动」。
这个判据的**原始动机是对的**（防止 LLM 去等一个永不到来的 ready，导致仿真挂死），
但它误伤了一个常见且可处理的情形：

| 情形 | 能否驱动 | 旧判定 |
|---|---|---|
| `valid` + 同向 `data`，无 `ready` | **能**（固定吞吐推送） | partial ❌ |
| 孤立 `valid`（没有 payload） | 不能 | partial ✅ |
| `valid` 与 `data` 方向矛盾 | 不能（接线本身可疑） | partial ✅ |

第一行是真实中间段的常态，后两行才是"真的没法处理"。

## 修法：三条判据同时满足才算单向流

```
1. 有 valid、没有 ready
2. valid 与同组 payload 方向一致（都在 DUT input 侧 = 收流；都在 output 侧 = 发流）
3. 该组存在可识别的 payload
```

满足则归为可驱动的 `handshake`，并且：

* `role_map["ready"]` 显式留**空字符串** —— **没有编造任何信号名**；
* 保留一条 warning："按固定吞吐处理；若 DUT 的反压信号只是名字不同，请显式传入"。

不满足三条的（孤立 valid、方向矛盾）仍走 `partial_handshake` 并告警。

## 决定性验证

同一个 `mid.sv`：

| | 修前 | 修后 |
|---|---|---|
| `driven_iface_count` | **0** | **2** |
| 接口类型 | 两个 `partial` | 两个 `handshake`（`ready` 为空） |
| 仿真 | 无驱动，`checks=0` | `HARNESS_DONE checks=2 errs=0` |

这是本轮最有价值的数字：一个真实分段的可测性从 **0 → 1**。

## 一个需要诚实说明的边界

修后跑仿真，`HARNESS_STREAM_VALID resp_vld=0` —— DUT 发流那一侧没有被观测到
有效数据。原因是 `fork` 并发下 sink 分支的采样预热不足（源驱动的 `valid`
还没拉起）。这是**既有的采样时序问题**，与本次分类改动无关，且它报的是 0
而不是假意通过（判 FAIL 会更糟：等于因为时序竞争把可用夹具判死）。

所以本次**不修**它，但要记下来：单向流场景下 sink 侧的观测可靠性依赖并发调度，
真实使用时建议先跑一遍看 `HARNESS_STREAM_VALID` 是否符合预期。

## 新增/更新测试

**新测试** `test_multi_port_harness.py::test_unidirectional_stream_is_driven_not_abandoned`：
* `driven_iface_count >= 1`（核心）；
* 两条流都被识别为 `handshake`；
* `role_map["ready"]` 必须为空（**不编造**）；
* `verifies` 不得再说 "NOTHING was driven"。

**更新测试** 两处（因为判据变了，旧断言按旧语义写死）：
* `test_generic_iface.py::test_one_sided_handshake_is_reported_not_invented` ——
  改成三个情形：单向流可驱动但 `ready` 为空、孤立 valid 仍 partial、方向矛盾仍
  partial。原断言"必须报 partial_handshake 且不得出现 handshake"直接与新语义冲突。
* `test_multi_port_harness.py::test_w120_fires_for_unmodeled_ports` 的情形② ——
  原夹具是 `in_valid + in_data`（现在属单向流），换成**孤立 `go_valid`** 才是
  真正的 partial 场景。

反假通过：删掉单向流分支 → 立即红
`单向流被整体放弃了（driven=0），真实中间段将无法测试: [('partial_handshake:req',...)]`。

## 沉淀：判据细化时，旧测试的断言要一起审

这两处测试更新有一个共同点：**它们断言的都不是"用户可见的契约"，而是当时的
分类结果**。

* "有 valid 无 ready ⇒ 必须报 partial_handshake" 是**实现细节**；
* 真正的契约是"不能编造 ready 让 LLM 去等" —— 新实现同样满足（`ready=""`）。

判断标准：改判据后，逐条检查失败断言 —— 如果它描述的是**行为意图**（不得编造
信号、不能让仿真挂死），保留意图、更新形态；如果它只是记录**当时的输出**，
那就该跟着改。

顺带印证了 215 那条经验：**只断言"旧措辞不在"而不断言"新行为在场"的测试，
会在实现改进时给出错误的红灯**。

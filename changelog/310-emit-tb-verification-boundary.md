# 310 · emit_testbench 显式声明验证边界（verifies / does_not_verify）

## 来源：实测"假绿" + 外部审查三.2

实测一个握手完全合规、但数据错值的设计（`m_axis_tdata = s_axis_tdata + 1`），
`emit_testbench` 照样报 `PASS: 5 beats accepted`。它验证的是**协议合规**（不死锁、
握手守恒、拍数、边界字段），**不验证数据变换正确性**。不写清这条，调用方拿到那个
绿 PASS 会误以为整个模块都对——这正是外部审查三.2 说的"偏向协议烟雾测试"。

## 改动

`emitters/orchestrator.py` 的 `emit_testbench` 返回体新增两个字段：

- `verifies`（4 条）：协议合规（不死锁）、握手与拍数守恒、payload 稳定性、
  边界字段（TKEEP/TLAST）
- `does_not_verify`（1 条）：**数据变换正确性** —— 握手对但数据通路算错的
  设计（如 `m_axis_tdata = s_axis_tdata + 1`）在这里照样 PASS；要查数据正确性
  需 golden model（`trace_replay` 录制回放 + `compare_harness_transactions`）

## 实测依据

同一个错值设计（tdata+1）走了两层：

- `emit_testbench` → `PASS: 5 beats accepted`（抓不到，因为它只查握手）
- `trace_replay` golden 比对 → `ok=False mismatch=13`（抓到了：expected
  `00000000` actual `1`、`11101111` actual `11110000`）

对照组：正确透传的设计 → emit_testbench PASS 且 trace_replay mismatch=0。
说明不是"永远报红"，是真在区分握手好坏。

## 验证

| 检查 | 结果 |
|---|---|
| 返回体含 `verifies`(4) / `does_not_verify`(1) | ✅ |
| test_protocol_emitter_coverage / test_sv_iface_expand | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47591937707`）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **PASS 必须配 does_not_verify。** 一个只验证局部属性的工具，报 PASS 时
   不说清"没验证什么"，就是另一种静默通过——用户会拿局部绿当整体绿。
2. **实测驱动文档，不是拍脑袋写注释。** `does_not_verify` 那段的措辞
   （"a design with a correct handshake but wrong datapath will still
   report PASS"）来自实际跑通的那个 tdata+1 案例，不是想象出来的警告。
3. **明确边界比假装全覆盖更负责。** emit_testbench 是协议合规工具，
   emit_harness 是活性/连通性工具，数据正确性是 golden model 层——三层各管
   各的，每层都如实声明边界，用户才知道该在哪一层做什么。

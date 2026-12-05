# 251 · 核实审计二.1「标准协议分类器覆盖不到」已修

## 来源：审计二.1「LLM 分解接口的语义与抽象困难」

审计原文：

> 内部切面多为非标准接口，标准协议分类器覆盖不到 LLM 把大项目拆成多个
> 测试段时，切出来的边界很少全是标准 AXI/APB/PCIe，更多是自定义
> req_vld/req_rdy/meta、BRAM/FIFO 读写口（带固定读延迟）、以及
> start/done/busy/cfg_* 控制口。当前 canonical_iface.py 没有"通用握手
> （Generic Valid/Ready）""存储接口（Mem/FIFO）""控制/状态口"的抽象，
> 导致这些关键接口全掉进 out_of_scope_ports，LLM 无法通过工具直接生成
> 驱动和监控。

## 本轮核实：已修

实测 `generic_iface.py` 的 `classify_generic` 已有**四类抽象**：

```python
class GenericInterface:
    kind: str    # handshake / mem_port / ctrl_status / cfg
```

实测审计二.1 点名的三种接口**全部覆盖**：

| 审计点名的接口 | 识别出的 kind | group |
|---|---|---|
| 通用握手（valid/ready） | **handshake** | s |
| 存储接口（BRAM/FIFO） | **mem_port** | ram |
| 控制/状态口（start/done/busy/cfg_*） | **ctrl_status** | (no prefix) |

审计说"没有这些抽象"已不成立 —— `generic_iface.py` **已有**这些抽象
（`kind: handshake / mem_port / ctrl_status / cfg`）。

## 两个模块的关系

审计点名的是 `canonical_iface.py`（标准总线分类器），而抽象在
`generic_iface.py`（非标准接口分类器）—— **两者是互补的**：

| 模块 | 职责 | 覆盖 |
|---|---|---|
| `canonical_iface.py` | **标准总线**（AXI/APB/PCIe 等 14 类） | 标准协议 |
| `generic_iface.py` | **非标准接口**（handshake/mem_port/ctrl_status/cfg） | 内部切面 |

审计二.1 的诉求（通用握手/存储接口/控制状态口的抽象）由
`generic_iface.py` 满足，不是 `canonical_iface.py` 的职责。**审计把
两个模块的职责混在一起了。**

## 当前状态

审计二.1 已修：`generic_iface.py` 已有四类抽象，审计点名的三种接口全部
覆盖。这些接口**不再掉进 out_of_scope_ports**，LLM 可以通过工具直接
生成驱动和监控。

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计把两个模块的职责混在一起了。** `canonical_iface.py`（标准总线）
   与 `generic_iface.py`（非标准接口）是互补的，审计说"canonical_iface.py
   没有这些抽象"—— 但这些抽象本就该在 `generic_iface.py` 里，不在
   `canonical_iface.py`。
2. **核实审计项要先分清"该在哪个模块"。** 审计点名 `canonical_iface.py`，
   但抽象在 `generic_iface.py`。**先查清职责边界，再判断是否真的缺失。**
3. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进 —— 审计时的判断可能已过时（本例：审计说"没有抽象"，实测
   已有四类）。

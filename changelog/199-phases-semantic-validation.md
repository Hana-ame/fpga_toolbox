# 199 — `emit_harness` 的 `phases` 语义校验

**补完审计第三部分 3.3（声明式阶段编排）缺失的另一半：编排声明本身会错。**

## 背景

changelog 196 给 `emit_harness` 加了声明式 `phases`（先配置 → 再并发灌流+
Responder → 最后读状态），这是从"连通性烟雾"迈向"功能分段测试"的关键。

但该实现只把 phases 当**渲染指令**：`plan.phases = [dict(ph) for ph in phases]`
直接照单全收，没有任何校验。而阶段的**声明**可以错，且错得非常隐蔽 ——
生成物依然能编译、能跑、报 `errs=0`，只是它验证的东西和调用方以为的不一样。
这是最坏的一类缺陷：**假通过**。

## 实测确认的四类静默错误

### 1. 阶段引用不存在的接口 → 静默空阶段

```
phases=[{'name':'config','interfaces':['typo_xyz']}]
```

实测输出：`ok=True`、**0 诊断**，生成物里只有一行 `// Phase 0: config`
注释，后面什么都不跑。用户以为"配置阶段跑过了"。

这是最危险的一类：`config` 阶段的全部作用（写寄存器、使能数据通路）静默
消失，而后续阶段的失败会被归咎到 DUT。

### 2. 同一接口被两个阶段引用 → 同一驱动被调用两次

```
phases=[{'name':'p1','interfaces':['axi4_stream']},
        {'name':'p2','interfaces':['axi4_stream']}]
```

实测生成物里 `drive_axi4_stream_s0_axis()` 出现 **2 次**
（`{'drive_axi4_stream_s0_axis': 2, 'drive_axi4_stream_s1_axis': 2, ...}`）。
第二轮驱动会重写寄存器、重灌数据流，时序不再是任一阶段想要的样子，而
`errs=0` 照旧。

### 3. 裸协议名匹配到多个接口 → "全都驱动"

DUT 有 `s0_axis` 与 `s1_axis` 两路 AXI-Stream 时，`interfaces: ['axi4_stream']`
会同时驱动两路。这几乎肯定不是调用方想要的（他想指定某一路），但生成物
不报错。

### 4. 阶段名重复 → 日志无法归因

两个 `// Phase 0: config` 让失败无法定位到具体阶段。

## 实现

新增 `validate_phases()`，在 `plan_harness` 里生成前调用，结果存
`plan.phase_errors` / `plan.phase_bindings`。`tool_emit_harness` 见到
`phase_errors` 非空就 `err_result` **拒绝生成**（与零悬空自检同一口径：
宁可显式失败，不交付"看起来成功、实际没验证"的东西）。

错误消息必须**可操作**：告诉调用方正确的接口名有哪些、用完整 `iface_id`
消歧、以及后果是什么。

返回体新增 `phase_bindings`：

```json
"phase_bindings": [
  {"phase": "config", "phase_index": 0, "interfaces": ["apb:default"], "unmatched": []},
  {"phase": "stream", "phase_index": 1,
   "interfaces": ["axi4_stream:s0_axis", "axi4_stream:s1_axis"], "unmatched": []},
  {"phase": "check",  "phase_index": 2, "interfaces": ["handshake:out"], "unmatched": []},
  {"phase": "(remaining)", "phase_index": -1,
   "interfaces": [...],
   "note": "not assigned to any declared phase; driven concurrently after the last phase"}
]
```

目的：让调用方能核对"我声明的编排"与"实际跑的东西"是否一致。只看生成物里
一行 `// Phase 0: config` 是不够的 —— 它可能是空阶段。

## 一个必须收窄的判据（过度校验也是缺陷）

我曾想把"流接口被分成顺序阶段"一律报错，因为实测踩到：

```
phases=[{'name':'in','interfaces':['s0_axis']}, {'name':'out','interfaces':['out']}]
```

顺序执行时 phase 2 开始时 `tvalid` 已被拉低，`out_valid` 恒为 0 ——
生成物编译运行全绿，但那不是"DUT 没实现"。

**但一刀切报错是错的**：把"灌流"与"检查输出"分成顺序阶段是**完全合理**的
用法（先跑完激励再收结果）。真正矛盾的只有一种形态：调用方把两个本该互相
顶着的流接口拆到不同阶段、**还都标了 `parallel=true`** —— 那说明他以为它们
在并发，实际在串行。

所以判据收窄为"两阶段都显式 parallel=true"，并顺带修掉了内层循环重复
报同一对阶段的问题（实测报了 2 条相同错误）。

**过度校验和漏校验一样是缺陷**：前者会拦住用户的合法用法，比后者更快
失去信任。

## 新增测试（5 条）

| # | 守住的不变量 |
|---|---|
| 1 | 引用不存在接口 → 拒绝，且**不落盘半成品**、告知正确的接口名 |
| 2 | 同一接口被两阶段引用 → 拒绝，消息含"twice"/"overwrite"后果 |
| 3 | 裸协议名歧义匹配 → 拒绝，建议用完整 `iface_id` |
| 4 | 两阶段都标 parallel 却分属不同阶段 → 拒绝；**未标 parallel 的显式串行 → 通过**（防过度校验） |
| 5 | 合法编排 → 通过、`phase_bindings` 正确、渲染顺序正确、每驱动只调一次 |

第 4 条同时验证正反两面，是防止我以后又把判据收紧回去的护栏。

## 实证

```
合法编排渲染：
    drive_apb_default();
    fork
      drive_axi4_stream_s0_axis();
      drive_axi4_stream_s1_axis();
    join
    drive_handshake_out();
```

编译运行：`HARNESS_DONE module=combo_top checks=1 errs=0`。

（注意此时 `out_valid=0` —— 这只是因为 `check` 阶段在 `stream` 收工后才跑，
正是上面第 4 类问题的现象，也印证了为什么需要校验。）

# 201 · cocotb 通用 BFM 补齐：cfg 接口未被驱动 + `done` 被误当流控

## 这条的来源：不再只测标准总线

changelog 200 的端到端实证只覆盖了**标准总线**（APB / AXI-Stream）。审计二.1
原文说内部切面「**80% 是非标准接口**」—— 若通用接口（valid/ready、SRAM 口、
控制脉冲、配置字）没被真跑过，那"支持通用接口"就只是一句声明。

于是补了一个四类通用接口并存的真实夹具（`_GENERIC`）：

```
mem_port     —— BRAM 读写口（1 拍读延迟）
ctrl_status  —— start 进、done 出
cfg          —— cfg_mode[3:0] / cfg_en 纯配置字
handshake    —— out_valid / out_data / out_ready（DUT 产出）
```

第一次跑就红了，而且红了**两次**，两个都是真缺陷。

## 缺陷 1：`cfg` 类接口根本没进驱动表 -> 配置输入悬空成 `x`

`_GENERIC_SPEC` 只有 `handshake`/`mem_port`/`ctrl_status` 三项，
`generic_iface.classify_generic()` 却会产出第四类 `cfg`。生成物对它的处理是：

```python
# No request-side role resolved for this interface.
NOT_DRIVEN.append('cfg:cfg (no request members)')
```

"如实登记"看起来符合本仓库一贯口径，但这里是错的：`NOT_DRIVEN` 的语义是
"这个接口本层不负责"，而 `cfg_en` 是**DUT 的一个 input**，它悬空为 `x`
会污染所有依赖它的组合逻辑。实测链：

```
cfg_en = x  ->  done = x  ->  ctrl_status 等 done 超时 -> 判 STALLED
cfg_en = x  ->  out_valid = x && ... = x  ->  handshake:out 零事务
```

症状分别指向 `ctrl_status` 和 `handshake:out`，根因在一条被"如实登记后忽略"
的 `cfg` 接口上。这是本项目反复出现的同一类错误：**把"我记录了它没做"当成
"我正确地没做"**。

修法：`cfg` 类把**全部 input** 都当配置字驱动，并**保持**（不是脉冲）——
配置在数据面整个运行期间都必须有效，清掉等于让下游看到"未使能"。

## 缺陷 2：`ctrl_status` 的 `done` 被当成流控信号去等

`_GENERIC_SPEC` 的第二项原本语义含糊（我写成"响应 ready 角色"），于是
`ctrl_status` 的 `done` 被塞进 `ready` 槽位，生成物去 `_wait_high(dut, 'done')`
并**在超时后判 STALLED 失败**。

但 `done` 是**状态位**，不是握手应答。合理语义是"有界等待后如实报告"，
与 SV harness 的 `HARNESS_CTRL_DONE` 一致。区别很关键：

| 语义 | 超时后的正确行为 |
|---|---|
| 流控（valid/ready、pready） | **FAIL** —— DUT 没接收激励，什么都没验证 |
| 状态（done/busy） | **报告** —— 状态位可能需要本层没设置的前置配置 |

修法：把 `_GENERIC_SPEC` 第二项从"ready 信号名"改成**布尔 `has_handshake`**，
新增 `_has_handshake()` 供所有判据统一使用；`ctrl_status` 走专用函数体
（脉冲 start → 有界等 done → 记录 `completed` → 未置起时 `warning` 而非失败）。

## 缺陷 3（在修 1、2 过程中发现的更一般的问题）

即使把 `cfg` 类修好，`handshake:out` **仍然**零事务。根因是 `cfg_mode`：

```
ctrl_status role_map = {start: start, done: done, cfg: cfg_mode}
```

`cfg_mode` 挂在 `ctrl_status` 名下，但它既不是动作信号也不是状态信号，而是
配置字 —— 只驱动协议动作（`start`）时它悬空，于是
`out_valid = cfg_en && (cfg_mode != 0)` 恒为 `x`。

所以真正的一般原则不是"按接口 kind 打补丁"，而是：

> **被建模接口的每一个 DUT input 都必须被驱动。**

协议角色表只决定"哪些信号按哪种节拍驱动"，不决定"要不要驱动"。新增
`_held_members()` 实现这条：把接口里属于 DUT input、但不在协议动作序列里的
成员全部**保持**驱动。`ctrl_status` 与通用从机路径都接了它。

## 验证

四类接口并存的夹具，修前 vs 修后：

| 阶段 | 结果 |
|---|---|
| 修前 | `mem_port 4`、`ctrl_status` STALLED、`cfg` NOT_DRIVEN、`handshake:out` **0 事务**、整体 FAIL |
| 修后 | `mem_port 4`、`ctrl_status 1`、`cfg 1`、`handshake:out 4`、整体 **PASS**、无 NOT_DRIVEN/STALLED |

## 新增测试（第 14-16 条，共 16 条）

14. `test_all_four_generic_interface_kinds_get_a_real_driver` —— 四类都有真实
    driver；`cfg` 是保持而非脉冲；`ctrl_status` 不得把 `done` 当握手。
15. `test_generic_harness_runs_clean_end_to_end` —— 有 cocotb+iverilog 时**真跑**，
    要求四条接口都产生事务且日志无 `NOT driven`；无 cocotb 时 `skip` 且不算失败。
16. `test_filelist_defines_reach_the_cocotb_runner` —— 用 `` `ifdef WIDE `` 真实改变
    位宽的夹具，断言 `.f` 里的 `+define+WIDE` 透传到解析（SV harness 声明出
    `logic [31:0] h_mem_wdata`）与生成 runner 的 `defines`。审计一.1 的
    "宏没传进去 -> AST 与综合形态不一致"由此从文档承诺变成可执行断言。

## 反假通过

三条测试都做了注入验证：

* 注释掉 `ctrl_status` 专用函数体 → `did not assert within` 断言变红。
* `_held_members()` 返回 `[]`（还原缺陷 3）→ `handshake:out produced no
  transaction` 断言变红。
* 复原后两条都恢复绿。

**没有走"注入→确认红"这一步的回归测试，等于给缺陷发免死金牌** —— 这一点
在 changelog 200 已经用 `find_module` 的无声失效付过学费。

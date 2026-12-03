# 177 — 通用（非标准）接口抽象：valid/ready、存储口、控制/状态口

**用户审计第二部分第一条：「内部切面多为非标准接口，标准协议分类器覆盖
不到」。**

## 缺的是什么

`canonical_iface.py` 覆盖 14 类**标准**总线。但 LLM 把大项目拆成测试段时，
切出来的边界**很少全是标准协议**。真实情况是：

* 自定义 **valid/ready** 流：`s_valid` / `s_ready` / `s_data` / `s_meta`
* **存储口**：`ram_we` / `ram_addr` / `ram_wdata` / `ram_rdata`
* **控制/状态口**：`start` / `done` / `busy` / `cfg_*`

这些全部落进 `out_of_scope_ports`，然后被 tie 成 `1'b0`。实测一个 11 端口的
自定义 DUT：

```
out_of_scope: s_valid=1'b0  s_data=32'b0  s_meta=8'b0  start=1'b0
              ram_rdata=32'b0  ...
```

LLM 拿到这份清单**无法生成有效激励**：它不知道 `s_valid` 与 `s_ready` 是一对
握手，也不知道 `start` 是启动脉冲还是普通输入。

## 实现：识别**结构**，不猜名字

新增 `fpga_toolbox/generic_iface.py`。与标准总线分类不同，这里没有协议名可
依赖，所以判据是端口的**结构证据**：

| 抽象 | 判据（需同时满足） |
|---|---|
| `handshake` | 同 token 组内有 `*valid` 类输入 **且** `*ready` 类输出 |
| `mem_port` | 有 `*we`/`*wr_en` 写使能 **且** `*addr` 地址 **且** `*wdata`/`*din` 数据 |
| `ctrl_status` | 有 `start`/`enable` 启动类输入，或 `done`/`busy` 状态类输出 |
| `partial_handshake` | 只有 valid 没有 ready（或反之）—— **如实告警，不编造** |

匹配走 **token 尾段拼接**，所以 `s_valid` / `in_vld` / `wr_valid` / `tvalid`
都能命中；`wr_en` / `wr_enable` 这类两词复合名也认。分组用命中角色词之前的
token 作前缀，因此 `s_*` 与 `m_*` 各自成组 —— 双向设计里这是两个真实接口。

每个结果都带三样东西供 LLM 直接消费：

* `role_map` —— 角色 → 实际端口名（`{"valid": "s_valid", "ready": "s_ready"}`）
* `evidence` —— 靠哪些端口、什么判据得出的（可核对，不是黑箱）
* `drive_hint` —— 一句话"该怎么驱动"，且**明确指出错误做法的后果**
  （「Do not tie `s_valid` to 0 - the transfer never happens」）

## 刻意保守的三处

1. **没有握手的裸数据口不编造成 handshake**。只有 `data` 没有 `valid`/`ready`
   的端口，若同组没有握手就落回 unanchored —— 编造会让 LLM 去等一个永不到来
   的 ready。
2. **一侧握手必须告警**（`partial_handshake`）。真实成因有两种：对端信号用了
   完全不同的名字，或这个设计用固定延迟协议（根本没 ready）。两种都不能假装
   有握手。
3. **时钟/复位不是接口成员**。它们由 `clocks`/`resets` 单独报告；混进成员
   列表会让 LLM 以为时钟是它要驱动/采样的一部分。

## 接线（测函数 ≠ 测接线）

只实现 `classify_generic` 而不接进工具返回体，LLM 依然看不到。所以同时扩展
`extract_interfaces` 的返回体：

* `generic_interfaces` —— 识别出的通用接口列表
* `unanchored_ports` —— 真正剩下没被任何抽象覆盖的端口（时钟/复位除外）
* 标准总线已绑定的端口**不参与**通用分类（否则 AXI4 的 `awvalid`/`awready`
  会被重复报成自定义握手）

修后同一个 11 端口 DUT：

```
[handshake]   group='s'   {valid: s_valid, ready: s_ready, data: s_data}
[mem_port]    group='ram' {wr_en: ram_we, addr: ram_addr, wdata: ram_wdata,
                           rdata: ram_rdata}
[ctrl_status] group=''    {start: start, done: done, busy: busy}
unanchored: ['clk', 'rst_n']
```

## 实现中修掉的两个自己的 bug

1. **`_drive_hint` 引用了未定义的 `rd`** —— mem_port 的提示里写了一段废代码
   （`.replace(...)` 拼在 f-string 之后），一调用就 `NameError`。因为它在
   `as_dict()` 里，任何消费接口信息的地方都会崩。
2. **握手的数据载荷没被归入**。第一版只在命中角色词的端口里找 `data`，而
   `s_data` 没命中任何角色词，根本没进 `groups['s']` —— 结果握手只报
   valid/ready，LLM 知道要拉高 `s_valid` 却不知道往哪个口送数据，等于没解决
   原问题。修法是让未命中角色词的端口也按前缀归组，并用 `members` 记录
   同组全部端口，避免 `s_meta` 这类边带信号又被重复报成 unanchored。

## 新增 `tests/test_generic_iface.py`（9 个用例）

| # | 守住的不变量 |
|---|---|
| 1 | valid/ready 识别（含 `in_vld`/`wr_valid`/`tvalid` 多种拼写）+ 载荷归入 |
| 2 | 存储口识别（三要素齐全才算）+ 读延迟提示 |
| 3 | 控制/状态口识别 + 「tie 0 = 永不启动」提示 |
| 4 | 一侧握手必须告警，不能编造 |
| 5 | 时钟/复位不是接口成员 |
| 6 | `s_*` 与 `m_*` 各自成组 |
| 7 | **端到端**：`extract_interfaces` 返回体真的带这些结论 |
| 8 | 标准总线端口不重复报成通用接口 |
| 9 | `unanchored_ports` 只报真正未解释的端口（含方向/位宽） |

第 7 条是刻意加的接线断言：本仓库历史上多次栽在"函数写了但没接线"（测函数
不等于测接线）。

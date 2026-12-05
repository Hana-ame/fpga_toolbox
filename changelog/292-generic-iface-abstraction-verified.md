# 292 · 核实审计二.1「非标准接口无抽象被 tie 死」已修

## 来源：审计二.1「内部切面多为非标准接口，标准协议分类器覆盖不到」

审计原文：

> 当前 canonical_iface.py 没有"通用握手（Generic Valid/Ready）""存储接口
> （Mem/FIFO）""控制/状态口"的抽象，导致这些关键接口全掉进 out_of_scope_ports，
> LLM 无法通过工具直接生成驱动和监控。

## 本轮实测：四类抽象已修

构造含三类非标准接口的 DUT `nonstd_core`（自定义握手 req_vld/req_rdy/req_meta
+ SRAM 读写口 ram_we/ram_addr/ram_wdata/ram_rdata + 控制状态口 start/cfg_mode/
done/busy），调用 `extract_interfaces`：

| 验证点 | 结果 |
|---|---|
| generic_interfaces 数量 | **3 类全识别** ✅ |
| handshake（req 组） | 成员 `req_vld/req_rdy/req_meta` ✅ |
| mem_port（ram 组） | 成员 `ram_we/ram_addr/ram_wdata/ram_rdata` ✅ |
| ctrl_status | 成员 `start/cfg_mode/done/busy` ✅ |

每类都带 `kind`/`group`/`members`/`evidence`（结构判据）/`drive_hint`（怎么驱动）。

### harness 实际驱动（不是 tie）

调用 `emit_harness`，生成的 harness **主动驱动**这些非标准端口：

```verilog
h_cfg_mode <= 1'b1;   // ctrl_status cfg 驱动
h_start    <= 1'b1;   // ctrl_status 控制脉冲
h_ram_addr <= '0;     // mem_port 地址
if ((h_req_vld === 1'b1) && (h_req_rdy === 1'b1)) begin  // handshake 握手逻辑
```

**非标准接口成员由 generic BFM 驱动，未被 tie 成 1'b0** —— 审计说的
"全掉进 out_of_scope_ports 被 tie 成 1'b0、LLM 无法生成有效激励"已不成立。

## 代码链路

`generic_iface.py`：`classify_generic` 用**结构证据**识别（不猜名字）：

| kind | 判据 |
|---|---|
| `handshake` | 同 token 组内同时出现 valid 与 ready |
| `mem_port` | 存在 `*we`/`*wr_en` 写使能 + `*addr` 地址 + `*wdata`/`*din` 数据 |
| `ctrl_status` | 有 start/enable/cfg_* 输入，或 done/busy/ready 输出 |
| `cfg` | 仅配置口（无控制/状态） |

每个结果带 `evidence`（哪些端口、靠什么判据）与 `drive_hint`（该怎么驱动），
让 LLM 核对而不是盲信。`iface_extractor.classify_module` 集成它，输出
`generic_interfaces` 字段。

## 一个表面矛盾的说明（诚实记录）

`out_of_scope_ports` 仍会列出 generic interface 成员（如 req_vld/start/ram_we），
看起来与 generic_interfaces 矛盾。实测确认这不是 bug：

- `out_of_scope_ports` 是"未被 standard 协议绑定"的**报告清单**（含位宽），
  下游 `multi_port.py` 用它**补全端口表**，不是据此 tie
- 绑定计划里 generic interface 成员走 `how="generic"`/BFM 驱动路径
- harness 实测这些端口被主动驱动（见上）

所以 `out_of_scope_ports` 含 generic 成员是**冗余报告**（generic_interfaces
才是权威驱动来源），不影响实际驱动。

## 审计二.1 状态

| 子项 | 状态 |
|---|---|
| 通用握手（Generic Valid/Ready）抽象 | ✅ 已修（handshake，req_vld/req_rdy/req_meta） |
| 存储接口（Mem/FIFO）抽象 | ✅ 已修（mem_port，ram_we/addr/wdata/rdata） |
| 控制/状态口抽象 | ✅ 已修（ctrl_status，start/cfg_mode/done/busy） |
| LLM 能生成驱动 | ✅ 已修（harness 主动驱动非标准端口，带 drive_hint） |

## 沉淀

1. **结构证据优于名字猜测。** `handshake` 靠"同组内 valid+ready"判据，而非
   名字含 `vld`；`mem_port` 靠"使能+地址+数据"三件套——比名字后缀可靠。
2. **端到端看 harness 才能确认"未 tie"。** 只看 extract_interfaces 输出
   out_of_scope_ports 会误判为"被 tie"，必须生成 harness 看 BFM 实际驱动。
3. **out_of_scope_ports 是报告不是 tie 指令。** 它含 generic 成员是冗余，
   但下游用它补端口表而非 tie——读代码要看到实际消费方才能下结论。

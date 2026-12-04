# 225 · 配置寄存器只能"保活"不能"配置"：`cfg_values` 入参

## 来源：用户追问"reg 的配置也需要"

前几轮把 cfg 口从"只写注释不驱动"修成了"驱动并保持 `1'b1`"（changelog 218）。
那解决的是**结构**问题：`cfg_en` 悬空读成 `x`，会顺着组合逻辑污染**别的接口**的
输出。

但用户指出的是另一个层：**配置寄存器需要真的配置**。

`1'b1` 是保活常量，不是业务值。一个 `cfg_mode` 有 4 种取值的多模式设计，在
现有 harness 下永远只能跑到 `mode=1` —— 另外三种模式的分支**永远测不到**，
而所有报告都会说"通过"。

审计原文 P0 第二条写得很明确：

> 契约驱动路径虽有寄存器读写检查，但只覆盖 AXI4-Lite 寄存器模型，**不支持
> 「先配寄存器、再灌数据流、同时响应下游反压」的跨接口协同序列**。

## 现状核对（先确认能力边界，避免重复实现）

| 能力 | 位置 | 是否覆盖通用 cfg 口 |
|---|---|---|
| 寄存器规格校验（偏移/位域/属性） | `core/validator.py` | 只覆盖 APB/AXI 寄存器表（`register_rules`） |
| 自动读写测试（`rw_write_readback` / `ro_immutable`） | `tb_emitter.py` | **只走 AXI**（`AxiResp`），与通用端口不互通 |
| 示例 12 寄存器 APB regfile | `examples/axi_apb_ref/` | 需要真实总线接口 |
| cfg 口驱动 | `multi_port.py` / `cocotb_harness.py` | **硬编码常量**，无值入参 |

所以缺口精确地是：**非标准 cfg 口**（靠命名前缀 `cfg_*` / `conf_*` / `reg_*`
识别，没有总线协议）无法下发业务配置值。这类口在 LLM 切出来的分段边界上极其
常见（审计二.1：「切出来的边界很少全是标准 AXI/APB/PCIe」）。

## 修法：`cfg_values` 入参（两层同源）

### 1. 数据通路

```
tool_emit_harness(cfg_values={...})
  -> plan_harness(cfg_values=...)
  -> HarnessPlan.cfg_values          # 原样收下
  -> _generic_drive_block(cfg 分支)  # SV 层渲染
  -> cocotb_harness._driver_lines    # cocotb 层渲染
```

### 2. SV 层：有值用值，没值保活

```systemverilog
// configuration from caller (cfg_values): business values, maintained.
h_cfg_mode <= 3;
h_cfg_en   <= 1;
```

未列出的 cfg 输入**仍退回 `1'b1` 保活** —— 不能因为调用方只关心
`cfg_mode`，就让 `cfg_en` 悬空成 `x`（那正是 218 修掉的缺陷）。

### 3. cocotb 层：同一个值源

```python
cfg_values = {'cfg_mode': 7}
for nm, val in cfg_values.items():
    _set(dut, nm, val)
```

**两层必须同源**。219 的教训是：同一份 DUT 在两层得到**相反结论**时，使用者
信哪个都是赌。配置值更严重 —— 两层跑的是**不同配置**，等于两个人在测两个不同
的设计，而两份报告都说"通过"。

## 关键：五类错误必须**整体失败**，不能警告后照常生成

这是本次改动的核心判断。`cfg_values` 写错时，旧式做法（警告 + 继续生成）会
产出**"能编译、能跑、`errs=0`"** 的 harness，而寄存器里是调用方没期望的值 ——
这是最难排查的一类假通过：**配置错了，但仿真绿了**。

| 错误 | 不拦住的后果 |
|---|---|
| 端口名拼错（`cfg_mod` vs `cfg_mode`） | 值被静默忽略，退回 `1'b1`。以为配了 3，实际 1 |
| 值超端口位宽（4 位口配 20） | SystemVerilog **静默截断**成 4。以为配了 20 |
| 负数 | 伪装的巨大无符号值 |
| 非整数 | 生成物里是垃圾字面量 |
| 目标是 DUT output | 多驱动 / 编译失败 |

所以校验在规划阶段做，**发现任何一条就 `err_result` + `E109`**：

```python
if plan.cfg_value_errors:
    return err_result("emit_harness", "cfg_values rejected: " + ...,
                      diagnostics=[{"severity": "ERROR", "code": "E109", ...}])
```

新增诊断码 `E109`（94 个码，此前 93），已登记到 `docs/FEATURES.md` 并同步
wheel 内快照（L5 不变量守着"pip install 后 MCP 客户端不会看到过期码表"）。

## 验证

### 端到端（DUT 输出直接反映配置值）

fixture：`assign out_data = {4'b0, cfg_mode} << 1;`

| 调用 | `out_data` | 结论 |
|---|---|---|
| 默认（保活常量 1） | **2** | 与旧行为一致，无回归 |
| `cfg_values={'cfg_mode':3}` | **6** | 配置值真的送达 |

### cocotb 层（四组取值反证）

| `cfg_mode` | 期望 `out_data` | 实测 |
|---|---|---|
| 0 | 0 | 0 |
| 3 | 6 | 6 |
| 7 | 14 | 14 |
| 15 | 30 | 30 |

### 五类错误全部拒绝

```
typo port    ok=False code=['E109']
overflow     ok=False code=['E109']
negative     ok=False code=['E109']
not int      ok=False code=['E109']
output port  ok=False code=['E109']
```

## 测试与反假通过

三条新测试：

1. `test_cfg_values_drive_real_configuration` —— 默认值是 2、指定 3 后是 6。
2. `test_cfg_values_rejects_values_that_would_silently_mislead` —— 五类错误
   逐个断言 `ok is False` + `E109` + 错误信息含具体原因（不只是"失败了"）。
3. `test_cfg_values_reach_the_cocotb_layer_too` —— 四组取值，每组**静态断言
   生成物含该值** + **动态反证 DUT 的 `out_data`**。

第 3 条第一版只断言 `returncode == 0` —— 那是不够的：配置值没送达时 DUT
一样跑得完、一样 PASS。改成在生成的 cfg driver 后面插一条 `_get(dut,
"out_data")` 观测，读出来与期望核对。**"跑通了" ≠ "配对了"**。

四轮注入精确命中（SV 层忽略值 / 关掉位宽校验 / 不整体失败 / cocotb 层忽略值），
复原后全绿。

## 沉淀

1. **"保活"与"配置"是两个层次，修好前者不等于修好后者。** 218 把 cfg 口从
   "不驱动"修成"驱动常量"，解决了 x 污染；但功能配置一直缺位，而**症状
   完全相同**（都是"报告说通过"）。判断标准：修复之后，**这个设计是否多了
   一种可测的运行方式**？常量驱动没有。
2. **配置值出错必须整体失败，不能降级。** 配置类入参的错误模式与激励类不同：
   激励错了顶多测不到东西，配置错了会**测到另一个设计的功能**且报告通过。
3. **两层实现必须同源。** 219 建立的"层间一致性"检查，在配置值上尤其关键 ——
   不同配置的两层，比都没配置的两层更危险（都配置了所以看着很认真）。
4. **用户提出的是需求分层，不是重复抱怨。** 上一轮修的是"端口悬空"，这一轮
   要的是"值可控"，同一句"cfg 口"下藏着两个不同的问题。

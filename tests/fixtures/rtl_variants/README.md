# RTL 变体库（用于探测工具的结构盲区）

这 20 个 `.sv` 文件不是「示例」，是**探测夹具**：每个变体代表一种真实存在、
风格差异很大的 RTL 写法，用来验证 `extract_interfaces` / `detect_cdc` /
`index_repo` / `resolve_deps` / `suggest_mutations` 这类**结构分析工具**在
各种输入形态下都不漏检、不误报。

## 为什么需要它

自造单个 fixture 与工具一起设计，会**系统性遗漏真实写法**。这个仓库已经多次
被这条规律击中：

- `rst_ni`（lowRISC 主流复位命名）认不出（changelog/155）
- Quartus 默认**表格排版**一行资源都解析不出（changelog/162）
- 死寄存器让整个时钟域消失（changelog/163）

都是「拿真实输入去跑」才暴露的。变体库把这件事从临时探测变成常规回归。

## 变体清单

| 文件 | 覆盖的形态 | 关注点 |
|---|---|---|
| `v01_comb.sv` | 纯组合 `always_comb` | 无时钟/无复位时不能误报 |
| `v02_sync_rst.sv` | 同步复位时序 | `rst_n` 低有效识别 |
| `v03_async_rst_sync.sv` | 异步复位 + 标准复位同步器 | 复位同步链**不是**缺陷 |
| `v04_cdc_good.sv` | 单 bit + 2FF 同步器 | 必须判 synchronized / 无告警 |
| `v05_cdc_bad_bus.sv` | 8bit 输入端口直接跨域 | **边界**：`clk_a` 未使用，工具无从推断端口域 |
| `v06_axil.sv` | AXI4-Lite 从机（全信号） | 协议分组 + 18 端口 |
| `v07_apb.sv` | APB 从机 | 10 端口 |
| `v08_iface.sv` | SV `interface` + `modport` | interface 端口展开 |
| `v09_param_gen.sv` | 参数化 + `generate for` | 位宽表达式 `N*W-1` |
| `v10_fsm.sv` | FSM + `typedef enum` | enum 状态不误判成复位 |
| `v11_mem.sv` | 存储器推断 | 数组端口不误判 |
| `v12_tristate.sv` | 三态 `inout` | inout 需特殊处理 |
| `v13_macro.sv` | `` `define `` + `` `ifdef `` | 宏展开前的解析 |
| `v14_hier_top.sv` | 两个模块、层次例化 | 多模块文件、顶层选择 |
| `v15_func_struct.sv` | `package` + `struct packed` + `function` | 旧式解析器可能失败 |
| `v16_v2001.sv` | Verilog-2001 旧式语法 | 非 SV 语法不能崩 |
| `v17_genif.sv` | `generate if` 条件例化 | 分支内寄存器 |
| `v18_clk_gate.sv` | 门控时钟 `assign gclk = clk & en` | 同源派生，**不是** CDC |
| `v19_gray_cdc.sv` | 格雷码 + 2FF 跨域 | 正确做法，不能误报 |
| `v20_lint_targets.sv` | 多驱动 `assign a = 1'b0; assign a = 1'b1;` | 故意缺陷，供 lint 类工具使用 |

## 已知的解析器限制（不是文件错误）

- `v08_iface.sv`：slang 会把「顶层模块有未连接的 interface 端口」报为错误——
  这是 slang 对 **top-level design unit** 的规则，用 `--top` 指定子模块即可。
- `v15_func_struct.sv`：**iverilog 不支持** `package`/`struct packed`（报
  syntax error），slang 正常。这类变体用于验证「无 slang 时优雅降级」。
- `v20_lint_targets.sv`：iverilog 报 `Unresolved net/uwire a cannot have
  multiple drivers`——这是**故意**的，它就是给 lint 用的负样本。

## 使用

```python
from pathlib import Path
VARIANTS = Path(__file__).parent / "fixtures" / "rtl_variants"
for f in sorted(VARIANTS.glob("*.sv")):
    r = call_tool("detect_cdc", {"rtl_file": str(f)})
    assert r["ok"], f       # 任何变体都不能让工具崩溃
```

批量回归在 `tests/test_rtl_variants.py`。它做的是「**所有工具 × 所有变体**」
的 smoke：任何组合都不许抛异常、不许返回结构性错误。具体的语义断言（该报
什么码）在 `tests/test_eda_tools.py` 的专项用例里，不放这里——smoke 测试的
职责是**广度**，不是深度。

## 加新变体的规则

1. **一个变体只引入一种新形态**，不要「大杂烩」——出问题时要能定位到具体写法。
2. **注释说明它想捕获什么缺陷**，否则下次没人知道能不能删。
3. 如果是**故意非法**的（如 `v20`），在文件名或注释里标出来，并在使用处
   遵守「按负样本处理」。
4. 加完后跑一遍批量 smoke，确认它不会让任何工具崩。

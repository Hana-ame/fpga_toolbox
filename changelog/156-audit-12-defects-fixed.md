# 外部代码审查 12 项缺陷：4 项 P0 全部复现并修复

## 审计结论与我的核对

外部审查报告（基于 `b6d0d52` / v0.19.0）指出 12 项缺陷，其中 4 项 P0。
**我逐条本地复现，12 项全部成立**——没有一项是误报。这份报告的准确性值得
单独记一笔：它指出的 P0 里有 3 项直接落在我最近几轮刚写的代码上
（`eda/cdc.py` 的 E093、`eda/vendor_qor.py`、`constraint_lint.py`）。

核心批评是一句话：

> 「100% 函数覆盖率能证明代码都跑过，但只有把真实硬件形态、厂商报告变体与
> 畸形边界输入纳入测试，反静默通过才真正成立。」

这与我上一轮 P3-1 的结论同源：**覆盖率与自造夹具都不等于语义正确**。

---

## P0-1（F-01）· CDC 多 bit 向量两级同步被误判为安全

**我的错误假设**：E093 的初版认为「向量整体同步（`WIDTH N` + `D <向量名>`）
是安全的，只有被拆成多个 `WIDTH 1` + `D <名> [i]` 才危险」。

**为什么错**：综合到 FPGA 的 LUT/FF 或 ASIC 标准单元后，一个 `WIDTH 8` 的
`$dff` 就是 **8 个独立触发器**，位间布线偏斜与亚稳态窗口和"拆开写"完全一样。
而

```verilog
always_ff @(posedge clk_b) begin s1 <= cnt_a; s2 <= s1; end
```

恰恰是 Verilog 里**最常见的错误多 bit CDC 写法**——却被我判成 `risk=LOW`。

复现确认：

```
crossings: s1 src=cnt_a depth=2 synchronized=True risk=LOW
multibit=0, diags=[]
```

**修法**：判据从「位有没有被拆开写」改为 **「位宽 > 1 且跨时钟域」一律不安全**。
现在同时覆盖两种形态（`form` 字段区分）：

* `split_bits` —— 同一源向量的多个 bit 拆成各自 WIDTH 1 触发器（>=2 bit）
* `vector`    —— 向量整体作为一个 `WIDTH N` 触发器跨域

两者都报 E093。**单 bit 跨域仍不报**（那是正常同步器，由 E092 的链深逻辑负责）。

诚实声明：格雷码向量物理上安全但静态分析识别不出编码性质，**仍会告警**，
note 里说明如何豁免。这是刻意保守——漏报比误报危险。

## P0-2（F-02）· Quartus 频率门禁静默放行 + 标准报告行解析失败

两个独立缺陷，都复现了：

```python
# 1) 要求门禁但报告无 Fmax -> ok=True（静默通过）
parse_quartus_qor(fit_summary_text="; ALMs needed ; 1,234 ;", min_fmax_mhz=500.0)
# => ok=True, fmax_mhz=None, diagnostics=[]

# 2) 标准 Quartus 行 -> 解析为空
"Logic utilization (in ALMs) : 1,234 / 41,910 ( 3 % )"
# => ok=True, parsed=False, resources={}
```

第 1 条尤其讽刺：**同文件的 `parse_openlane_qor` 在 wns 缺失时是会报 E060 的**，
两个工具的 fail-closed 口径自相矛盾。

**修法**：
* `min_fmax_mhz` 指定而 `fmax_mhz is None` -> E060（缺失证据不是通过）
* `_QR_RES_RE` 支持 `NAME : used / total ( % )` 三种形态，只取**已用量**
  （取总量会让资源门禁形同虚设）

## P0-3（F-03）· constraint_lint 四条规则同时失效

| 子问题 | 复现 |
|---|---|
| `W112` 恒死代码 | `_all_switches()` 已剥前导 `-`，代码却判 `"-datapath_only" in sw` -> 带 `-datapath_only` 的 XDC **零告警** |
| `E102` 误报 | `-source [get_pins u_div/Q]` 把字面量 `'[get_pins'` 当钟名 -> `E102: references clock '[get_pins'` |
| `W114` 误报 1 | `always_ff @(posedge clk or negedge rst_n)` 把 `rst_n` 当时钟 -> `clock port(s) ['clk','rst_n']` |
| `W114` 误报 2 | `create_clock -name sys_clk [get_ports clk]` 的目标端口 `clk` 未计入已覆盖 |
| `_strip_comments` | 反斜杠处 `continue` 后**重新检查被转义字符**，`\"` 与 `\#` 处理错误 |

一个检查器同时存在「核心规则完全不生效」与「对标准 RTL 大面积误报」，
比没有检查器更糟——后者会被误报淹没，前者给人虚假安全感。

**修法**：四处逐个修正。`W114` 改为只看 `posedge` 侧 + 排除复位命名 +
与真实端口取交集 + 计入 `create_clock` 目标端口。
`_strip_comments` 改 while 循环显式 `i += 2` 跳过转义字符
（**改的时候我自己引入过死循环 —— 补丁漏了 `i += 1`，当场发现并修正**）。

## P0-4（F-04）· 远程 SSH/SCP 脚本选项注入

```python
host="-Fevil.cfg"    # 通过白名单！OpenSSH 把 -F 当选项，加载恶意配置
                     # 其中 ProxyCommand 可执行任意命令
local_script_name="-Sfoo.sh"   # scp 同理
tag="a..b"           # ".." in tag.split(".") 是恒假死代码 -> 通过
```

字符白名单挡不住**语义**危险：前导 `-` 只含白名单字符。

**修法**：
* `host` / `local_script_name` 显式拒绝前导 `-`
* 生成的 `ssh` / `scp` 都加 `--` 选项终止符（双保险）
* 移除**无条件**启用的 `+ssh-rsa`（已弃用的 SHA-1，安全降级），改为
  `FPGA_TOOLBOX_ALLOW_SSH_RSA=1` 显式 opt-in
* tag 检查：**保留 `a..b` 合法的原设计语义**（它作为单个路径段不穿越），
  但把死代码改成真正有效的 `any(seg == ".." for seg in tag.split("/"))`

最后一条是刻意的：审计报告指出的是「死代码」，不是「`a..b` 必须拒绝」。
过度拒绝合法输入同样是缺陷——这个原则在本仓库反复出现。

---

## P1 修复

| 编号 | 问题 | 修法 |
|---|---|---|
| F-05 | `_data/FEATURES.md` 快照停在 26 工具/67 码，且被**优先读取** -> MCP 丢 19 个码 | 改为源码树优先、快照兜底；同步快照；**Layer 5 新增两者一致性校验** |
| F-07 | `NaN` 绕过所有数值门禁（`x < NaN` 恒假） | 参数**类型校验层**统一拒绝非有限浮点（不在 minimum/maximum 分支里做——`min_fmax_mhz` 没有声明边界） |
| F-08 | `_parse_coverage_dat` 在源文件同目录写 `.txt` 且不清理 | 改 `TemporaryDirectory`（与同文件 `extract_covered_lines` 一致） |
| F-09 | 沙箱 `../` 相对 include 误报缺失 | `posixpath.normpath` 显式折叠 |

F-07 的修法位置是关键：我第一次改在「schema 声明了 min/max」的分支，
测了才发现 `min_fmax_mhz` 没有声明边界、根本走不到那里——NaN 依然通过。

## P2 修复

* **F-10**：OpenLane 文本回退正则补科学计数法指数段。
  `1.5e-3` 曾被截断成 `1.5`（**放大 1000 倍**）。

## 未在本轮处理的项

F-06（MCP 锁与慢连接）、F-11（CHANGELOG 断层、E003–E006 未入码表）、
F-12（CI 冗余、5 处死常量 `_NUM`、`tb_emitter.py` 裸 assert）——
这三项是 P1/P2 且不涉及静默通过或安全问题，留待下一轮。

## 验证

**7 个新回归测试**，每个都对应一条审计发现，且先在修复前确认能复现：

| 测试 | 覆盖 |
|---|---|
| `test_audit_f01_vector_two_stage_sync_is_flagged` | 向量 8 bit 两级同步必报 E093；1 bit 不误报 |
| `test_audit_f02_quartus_missing_fmax_and_standard_rows` | 缺 Fmax 门禁必失败 + 标准 used/total 行解析 |
| `test_audit_f03_constraint_lint_regressions` | W112 触发 / E102 不误报 / W114 不误报 |
| `test_audit_f04_ssh_option_injection_rejected` | 前导 `-` 拒绝 + `--` 终止符 + ssh-rsa 仅 opt-in |
| `test_audit_f05_packaged_features_snapshot_in_sync` | 文件字节一致 + MCP 实际码数覆盖 docs 建表码 |
| `test_audit_f07_nan_infinity_cannot_bypass_gates` | NaN/±Inf 被拒绝且是结构化错误 |
| `test_audit_f10_openlane_scientific_notation` | `1.5e-3` 不被截断 |

**两个既有测试的断言被翻转为更严格的语义**（F-01 改变了正确性定义）：

* `test_detect_cdc_multibit_bus_bit_by_bit_sync`：原来断言「向量整体同步是
  正确设计不该报」-> 改为「必须报」（那正是 F-01 的错误假设）
* 纯函数测试同理

这不是「改测试来迁就代码」，而是**测试原本编码了错误的硬件语义**。

## 一点自我批评

这份审计最值得记的不是 12 个 bug，而是它们为什么逃过了我的 6 层门禁：

1. **E093 的假设错了** —— 我从"位是否被拆开写"推断"是否安全"，这是从
   **写法**推断**物理语义**。正确做法是从综合后的硬件结构推断。
2. **Quartus 门禁不对称** —— OpenLane 侧做了 fail-closed，Quartus 侧忘了。
   同一个文件里两个相似函数口径不一致，是典型的复制-修改遗漏。
3. **constraint_lint 四条规则同时失效** —— 我写它时只测了"该报的报了"，
   没测"不该报的不报"（误报），也没测死代码分支（W112 从未被任何测试命中）。

第 3 条是这轮最有价值的教训：**新增检查器必须同时测「命中」与「不命中」**。
只测命中会让死代码永远隐藏。

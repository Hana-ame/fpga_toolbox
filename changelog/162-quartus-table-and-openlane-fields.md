# 162 — P2-2 深化：Quartus 默认表格排版 + OpenLane 真实字段

## 怎么发现的

不是靠读代码，而是拿**真实报告格式**去跑解析器。

上一轮 F-02 修了 Quartus 的「单行 used/total」变体：

```
Logic utilization (in ALMs) : 1,234 / 41,910 ( 3 % )
```

但 Quartus `.fit.summary` 的**默认**排版是多列表格，一行里用分号分隔多个单元格。
用它一试，一行都解析不出来：

```
$ parse_quartus_qor("; Logic utilization (in ALMs) ; 1,234 ; 41,910 ; 3 % ;")
resources: {}          <- 空
codes: ['W060']
```

**真实 Quartus 报告直接失去全部资源数据**，只剩一条「格式可能不匹配」的警告。

## 五个缺陷（都在同一个正则上）

### A. 尾部要求「紧接行尾」，表格行匹配不上

旧模式末尾是 `\s*;?\s*$`，要求已用量数字之后**立即到行尾**。表格行在它之后还有
`; 总量 ; 百分比 ;` 甚至空单元格：

```
; Logic utilization (in ALMs) ; 1,234 ; 41,910 ; 3 % ;
                               ^^^^^   这里之后还有东西
```

放宽尾部为「任意剩余分号单元格（可空）」，仍只捕获**第二个单元格**（已用量）。

### B. `\s` 跨行吞掉后续所有资源行

放宽尾部时我写成了含 `\s` 的字符类。`\s` 包含 `\n`，而正则是 `MULTILINE` 的 ——
于是 `(?:...)*` 一路匹配过换行，把后面 8 行资源全吞进**一个**匹配：

```
实测：9 行资源表格 -> 只解析出 1 个键
```

改成显式 `[ \t]`（行内空白），不含换行。这是本轮最隐蔽的一个 bug —— 正则
「能匹配上」和「只匹配一行」是两件事，而前者通过时后者完全看不出来。

### C. 键名归一表是死映射

`_QR_RES_KEY_MAP` 里写的是 `"dsp blocks"` / `"total pll"` / `"m9k"`，而真实报告写
`Total DSP Blocks` / `Total PLLs` / `M9K blocks`（**复数 + Total 前缀**）。这些键
永远匹配不上，资源解析出来但散落成 `total_dsp_blocks` / `total_plls` /
`m9k_blocks`，调用方按 `dsp` / `pll` / `m9k` 取会全部 `KeyError`。

补齐单复数与前缀的所有变体。

### D. `Total ALMs` 被映射成已用量（语义错误）

这个最严重。fixture 里同时有两行：

```
; ALMs needed ; 12,345 ;     <- 已用量
; Total ALMs ; 41,910 ;      <- 器件总量
```

两者都归一到 `alm`，后出现的**总量覆盖了已用量**。资源门禁读到的数字变成
「整个器件有多大」—— 门禁形同虚设。

这不是「多收了一行」，是**语义相反的两个量混同**。移除 `Total ALMs` 的映射，
并在代码里写清楚为什么不能加。

### E. 黑名单漏掉了报告元数据

旧过滤只排除 `("", "flow", "quartus")` 三个词：

```
Quartus Prime Version : 21     -> quartus_prime_version: 21
Revision Name : 5              -> revision_name: 5
```

`Revision Name : 5` 尤其危险 —— `resources` 非空让 `parsed=True`，**掩盖了
「一行资源都没解析到」**这件事，而 `parsed=True` + 空资源正是最该报警的形态。

改成**白名单**：只认归一表里登记过的合法资源键。宁可漏收未知资源，也不让元数据
冒充资源 —— 与「缺失证据 ≠ 通过」同一口径。

## OpenLane 侧：能报错不等于数据完整

用一份真实形状的 metrics.json（8 个常见字段）探测，旧别名表只归一出 **1 项**
（`total_power_mw`）。缺的里面有 `design__instance__area` —— 面积是 ASIC 流片的
核心成本指标，漏掉是实质缺口。

### corner 后缀

OpenLane 2.x 给时序指标加版本相关的 corner 后缀：

```
timing__setup__ws__corner:sig_corner
timing__hold__ws__corner:nom_tt_025C_1v80
```

后缀名（角名）是**可变部分**，写不进别名表。旧实现只做精确匹配，于是真实报告里的
时序指标**全部丢弃**。

补充 `_ol_lookup`：精确名优先，失败再按 `a + "__corner:"` 前缀兜底。

保守性要点：多 corner 并存时取**最差**（最小）裕量。把最好的角当结论会让门禁
漏掉真实违例。

值得记的是：**fail-closed 语义本身没坏**。`require_timing_clean` 对 `None` 仍然报
E061，所以这个缺陷不会造成假通过。但它让 `data.metrics` 不完整，调用方拿不到 WNS
数值去判断「差多少」。**能报错 ≠ 数据完整**，两者都得管。

## 一个被我推翻的「我以为的规则」

写测试时我断言「最差角违例必须让 `ok=False`」。跑出来 `ok` 是 `True`，我第一反应
是缺陷。查下来不是：

```
parse_vivado_qor / parse_quartus_qor / parse_openlane_qor
  负 slack / 负 WNS 本身**不**让 ok=False
  门禁由显式参数控制（require_timing_clean / min_wns_ns）
```

三个解析器口径一致：解析器**如实报告**，门禁由调用方显式声明。这是正确的分层 ——
如果解析器见到任何负 slack 就失败，调用方就失去了「只采数据、不做判定」的能力。

改的是测试，不是实现。这与之前 `dut$` 在 SV 里是合法标识符那次同类：
**先怀疑自己的假设。**

## 反假绿验证（8 项注入，全部确认会红）

Quartus：

```
1. 尾部改回 `\s*;?\s*$`（表格解析不出）      -> KeyError 'alm'
2. 尾部用含 \s 的字符类（跨行吞并）           -> 'registers'
3. 移除 "total dsp blocks" 归一               -> 'dsp'
4. 白名单改回黑名单（元数据冒充资源）          -> 版本号/修订名不能当成资源;
                                                 got {'quartus_prime_version': 21, ...}
5. 恢复 "total alms" -> alm 错误映射           -> Total ALMs 是总量...got {'alm': 41910}
```

OpenLane：

```
6. 移除 design__instance__area 别名            -> 'instance_area'
7. 禁用 corner 后缀兜底                        -> 'wns_ns'
8. corner 取 max 而非 min                      -> 多 corner 必须取最差 -0.9; got 0.5
```

（另有一次「失败」是陈旧 `__pycache__` 导致的假失败，清掉后正常 —— 反假绿验证时
注入/恢复后要确认字节码没缓存，否则会对着旧代码下结论。）

## 测试

新增两个（注册到 `main()`）：

- `test_quartus_table_format_and_key_normalization` —— 8 行真实表格全解析、键名归一、
  跨行不吞并、总量不覆盖已用、元数据不冒充资源、只有 `Total ALMs` 时不误报
- `test_openlane_real_metrics_fields_and_corner_suffix` —— 8 个真实字段全识别、
  `1.5e-3` 不截断、corner 后缀识别、多 corner 取最差、精确名优先

修正既有 F-02 测试的键名（`logic_utilization_in_alms` -> `alm`，因为补了归一映射），
其核心意图（取已用量 1234 而非总量 41910）保持不变。

## 变更清单

- `fpga_toolbox/eda/vendor_qor.py`
  - `_QR_RES_RE`：支持表格排版，`[ \t]` 避免跨行
  - `_QR_RES_KEY_MAP`：补齐单复数/前缀变体，移除错误的 `Total ALMs -> alm`
  - +`_QR_RES_KEYS` 白名单，解析循环由黑名单改白名单
  - `_OL_METRIC_ALIASES`：+6 个真实字段（instance_area / stdcell_* / macro_count / die_w/h）
  - +`_ol_lookup`：精确优先 + `__corner:` 前缀兜底，多角取最差
- `tests/test_eda_tools.py`
  - +2 个回归测试（含 8 项注入验证）
  - +`import json`
  - F-02 测试键名更新为归一后的 `alm`

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_eda_tools.py` → ALL EDA TOOL TESTS PASSED（zero-EDA 模拟同样通过）
- `python tests/test_eda_campaign.py` → ALL EDA CAMPAIGN TESTS PASSED
- `check_diag_coverage.py --strict` → 90/90 (100%)
- `verify_invariants.py --fast` → 5 层全 PASS

# P3-1：真实开源 IP 压测 —— 当场抓到 `rst_ni` 复位命名识别缺失

## 为什么这一步不能省

仓库现有的 22 个 DUT 夹具全是**自己造的**。这类夹具有个系统性缺陷：它们与工具
**一起设计**。工具解析器恰好能吃下的写法，夹具里就有；工具没考虑到的写法，
夹具里也不会出现。

本项目已经有过实例：解析器长期只匹配 `$dff`，而教科书设计刚好都生成 `$dff` ——
一整个 CDC 检测器对真实 RTL **完全盲**，夹具测试却全绿。

所以 P3-1 不是"再多跑几个例子"，而是**换一个作者**来写输入。

## 实现：`scripts/stress_real_ip.py`

压测两个真实 RISC-V 核：

| IP | 规模 | 压测点 |
|---|---|---|
| **PicoRV32** | 41 RTL 文件 / 26 模块 | 大文件单模块（~2000 行）、大量参数化端口、可选 PCPI 子模块缺失 |
| **Ibex** | 693 RTL 文件 / 342 模块 | SV package/struct、宏密集代码、vendor prim 原语、105 个顶层端口 |

每个 IP 跑完整链路并对**具体的、来自该 IP 的已知事实**断言：

* `index_repo`：模块数 >= 阈值、顶层模块在索引里
* `extract_interfaces`：端口数 >= 阈值、**时钟/复位被识别**
* `resolve_deps`：闭包包含顶层、闭包完整性字段如实报告
* `run_yosys_lint`：真实综合的判定
* `detect_cdc`：**单时钟设计不能误报跨域**（误报比漏报更能说明检测器坏了）

### 设计取舍

**1. 网络不可用就 SKIP + exit 0。** CI 网络抖动不该让流水线红，但只要能拉到
代码就必须真的验证。全部跳过时明确打印「这不是通过，但也不该让 CI 失败」。

**2. 断言要"具体到该 IP"，不能只断言 `ok=True`。** 一个把所有输入都返回
`ok=True, data={}` 的工具也能通过弱断言。所以断言的是「PicoRV32 顶层有 >=50
个端口」「Ibex 的 rst_ni 要被识别成复位」这种只有真正解析对了才成立的事实。

**3. 数字是人工从源码核对的，不是工具输出反推的。** 否则就成了「用工具验证
工具」。

## 抓到的真实缺陷：`rst_ni` 认不出

Ibex 首跑就红：

```
FAIL extract_reset: reset port detected: None
```

`ibex_core.sv` 的复位端口是 **`rst_ni`**（n = active-low，i = input）。
这是 lowRISC 等主流 RISC-V 核的命名惯例，在低功耗/汽车 IP 里极常见。

旧 `_RST_RE` 的问题：它把 `_ni` 当成单个后缀，而 `_ni` 不在允许列表里
（列表只有 `in|i|o|extra|aux|2nd|b|p|n|async|sync|a|hard|soft`）。
于是：

* `_is_reset('rst_ni')` -> **False** -> 端口落进 `out_of_scope_ports` 被 tie 死
* 连既有的 "reset-like port left out of scope" 警告都不触发
* `extract_interfaces` 报告 `reset: None`

**这正是自造夹具永远抓不到的**：我们写的测试 DUT 从来不用 `rst_ni` 这种命名。

### 修法

1. `_RST_RE` 允许「极性字母 + 方向字母」的两字母复合后缀（`[nb][io]` / `[ap][io]`）。
   只放宽到这两类组合，不引入任意两字母后缀（那会把 `rst_xy` 误判成复位）。
2. `_reset_active_low` 同步支持：末两字母是 `[nb][io]` 时看第一个字母定极性。

实测：

```
rst_ni    is_reset=True  active_low=True
rst_no    is_reset=True  active_low=True
rst_pi    is_reset=True  active_low=False
rst_po    is_reset=True  active_low=False
rst_xy    is_reset=False              (放宽未引入误报)
```

### 一个刻意的取舍

`rst_ni_i`（rst + ni + i 三段叠加）识别为复位但极性判成 False。要正确处理
需要「在名字中间找极性段」的解析，而真实 IP 里 `rst_ni` 就是完整名字，
三段叠加极罕见。测试里**显式写明这是有意识的不支持**，而不是静默漏掉。

## 同时发现自己两个错误

真实 IP 压测不只找工具的 bug，也找**我的预期错**：

**1. `deps_reports_incomplete` 断言写错**：我给 Ibex 硬编码
`expect_incomplete_closure: True`，实测它的 closure 其实是**完整**的
（30 模块、0 unresolved，`prim_*` 也在仓库的 vendor/ 下）。改为只断言
「工具如实给出布尔值」，不硬编码期望。

**2. 期望值语义方向反了**：`expect_incomplete_closure=True` 表示「期望不完整」
即期望 `closure_is_complete=False`，但我直接拿 True 去和 `closure_is_complete`
做 `is` 比较 —— PicoRV32 明明给出了正确的 False 却判 FAIL。

**3. `--workdir` 重跑失败**：目标目录已存在且非空时 `git clone` 报错。
改为复用已有目录。

## 结果

```
REAL-IP STRESS RESULT: 2 IP(s), 28/28 checks passed, 0 skipped
  ibex         12/12 checks
  picorv32     16/16 checks
```

Ibex 的 `extract_reset` 从 FAIL 变 ok（`reset port detected: 'rst_ni'`）。

## 接入 CI

加到 `test-no-eda` job（不需要 EDA 工具就能验证解析类工具；yosys 存在时会
自动加跑综合 lint），设 `timeout-minutes: 10`。

网络不可用 -> 全 SKIP + exit 0，不会让流水线红。

## 验证

- 扩展 `test_secondary_reset_names_are_recognised()` 覆盖复合后缀，
  含极性断言与**反误报断言**（`rst_xy` / `rst_ab` / `rst_2x` 不能是复位）
- **反伪通过验证**：回退 `rst_ni` 支持 -> `CORRECTLY-FAILED:
  composite-suffix reset not recognised: rst_ni`
- 顺带修正 `docs/GOAL_STATUS.md` 里两条过期记录（P3-1 之前标未做但摘要里
  声称有 `stress_real_ip.py`；P2-3 已完成后仍标未做）

---

## 补记：CI 首次运行失败 —— 硬编码期望值遇上「环境差异」

压测脚本加进 CI 后，**只有 zero-EDA job 红**：

```
REAL-IP STRESS RESULT: 2 IP(s), 22/23 checks passed
FAIL deps_completeness_matches_expectation:
  expected closure_is_complete=False (IP references optional/vendor modules: True), got True
```

而我本地跑同一个 commit 明明是 `closure_is_complete=False`。

### 根因：未解析例化的检测**依赖 slang**

`repo_indexer.py` 里有一行关键注释：

> 用 slang CST 的 HierarchyInstantiation 精确拿例化目标；**slang 不可用时返回
> None，退回旧行为且不报未知（宁缺勿噪）**。

于是同一个 PicoRV32：

| 环境 | slang | unresolved_instantiations | closure_is_complete |
|---|---|---|---|
| 本地 | ✅ 装了 | `picorv32` 缺 `pcpi_*` 等 | **False** |
| CI zero-EDA | ❌ 没装 | 空（设计如此） | **True** |

**这两个结果都是正确的。** 「宁缺勿噪」是刻意设计：没有 slang 时凭文本启发式
报"未知例化"会产生大量误报（实测 106 条噪声），不如不报。

### 这是我的第二个同类错误

上一轮 changelog/150 的教训是「本地环境太全，CI 的 zero-EDA 约束本地看不见」。
这一轮**又踩了同一个坑**：我硬编码了一个依赖环境能力的期望值。

### 修法：断言「自洽性」而不是「绝对值」

```python
_unresolved = rdd.get("unresolved_instantiations") or {}
# 1) 两个字段必须互相一致（工具不能撒谎）
check("deps_completeness_consistent_with_unresolved",
      (_complete is True and not _unresolved)
      or (_complete is False and bool(_unresolved)), ...)

# 2) 结果必须与 slang 可用性自洽（这是环境差异，不是缺陷）
_has_slang = shutil.which("slang") is not None
check("deps_unresolved_matches_slang_availability",
      _has_slang or _complete is True, ...)
```

第一条抓「工具撒谎」，第二条承认「环境差异」。**没有一条会因为上游仓库变动
或环境不同而随机红。**

### 验证两个环境都对

| 环境 | 结果 |
|---|---|
| 本地（有 slang） | 31/31 checks passed（ibex 14 + picorv32 17） |
| 模拟 zero-EDA（无 slang/yosys/verilator） | 26/26 checks passed（ibex 13 + picorv32 13） |

现在**在 push 前就模拟了 CI 环境**——这是 changelog/150 那条教训的落实。

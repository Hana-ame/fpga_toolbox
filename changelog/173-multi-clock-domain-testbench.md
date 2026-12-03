# 173 — 多时钟域 DUT 的真实 TB 生成（不再拒绝、不再 tie-off）

**用户审计第 4 条工程难点：单时钟/单复位假设锁死多域模块。**

协议模板天生只有**一个**时钟（`always #5 clk = ~clk;`）。真实 DUT 常有
2~3 个时钟域（`pclk`/`aclk`/`user_clk`），频率不同、复位极性也可能不同。

## 三代实现，三种病

| 代 | 行为 | 后果 |
|---|---|---|
| 1 | 只驱动第一个时钟，其余在 `extract_interfaces` 里 tie 成 `1'b0` | TB **能编译**、工具报 `ok=True`，但被 tie 的时钟永不翻转 → 那些域永远停在复位 → 仿真**永久挂起**。用户拿到"生成成功但永远跑不完"的 TB，且零提示。 |
| 2 | 检测到多时钟就 `err_result` 拒绝，给 3 条建议 | 不再骗人，但用户**拿不到 TB**。工具的价值是产出可用物，不是解释为何不产出。 |
| 3 | **真实接线**（本次） | 主时钟域跑完整激励（测试语义零回归），其余域由 `add_extra_clocks` 真实驱动：时钟按**各自周期**翻转、复位按**各自极性**同步释放。 |

## 关键设计

**频率必须不同。** 各域频率不同才是多时钟域的意义。附加时钟绝不能也写 `#5`
—— 三份同频在仿真里等价于同步域，跨域握手退化成同拍完成，真实的 CDC/
异步 FIFO 缺陷恰恰只在**频率不同、相位漂移**时才暴露。半周期按名字确定性
推导（`_clock_half_period_ns`）：

- 显式频率：`axi_clk_200m` → 半周期 **2.5ns**（`timescale 1ns/1ps` 允许小数）
- 高速线索：`gt`/`serdes`/`pcie`/`ddr`/`hbm` → 2ns
- 慢速线索：`jtag`/`cfg`/`slow`/`32k`/`xtal` → 32ns
- 兜底：端口名 CRC32 稳定散列到互质档位 `(3,4,6,7,8,11,13)`

**极性必须逐个携带。** `extract_interfaces` 的 `resets` 是
`[{port, active_low}]`。混合极性 DUT（`presetn` active-low + `user_rst`
active-high）**同在一个模块里**。旧实现一律按 active-low 处理（声明 `= 0`、
释放成 `= 1`），对 `user_rst` 恰好反相 —— 该域从此**永远停在复位**，内部
逻辑永不启动，而 TB 照常跑完、报 PASS。这是"看起来通过、实际没验证"的
假通过，比编译失败危险得多。

**失败必须整体回退。** `add_extra_clocks` 任何一步找不到锚点（模板形态变了）
就返回 `SKIPPED` 说明，调用方**整体降级为 `err_result`**，绝不让已注入的
半成品落盘 —— "声明了时钟却没接/没翻转"的 TB 比直接拒绝更危险，因为它
看起来"生成成功了"。

## 实测（真跑，不是推演）

三时钟域 APB 寄存器堆（`pclk` + `aclk` + `user_clk`，混合极性复位）：

```
$ bash run_mc_apb_regfile_apb.sh
PASS: apb all 8 checks passed          # 8/8 检查全过，仿真正常结束
```

VCD 里数三个时钟的上升沿（**决定性证据**，证明真的在翻转且频率不同）：

| 时钟 | 上升沿数 |
|---|---|
| `pclk` (半周期 5ns) | 27 |
| `aclk` (半周期 6ns) | 22 |
| `user_clk` (半周期 7ns) | 19 |

三数各不相同 → 三个域以不同频率真实翻转，未被 tie-off、未退化成同步域。

生成物节选：

```systemverilog
  logic aresetn = 0;        // active-low：0 = 复位中
  logic user_rst = 1;       // active-high：1 = 复位中
  always #6 aclk = ~aclk;
  always #7 user_clk = ~user_clk;
  always #5 pclk = ~pclk;
  ...
    presetn = 1;            // active-low 释放
    aresetn = 1;            // active-low 释放
    user_rst = 0;           // active-high 释放
```

## 踩到并修掉的 4 个真实缺陷

1. **声明被插到翻转之后** — 分两次插在同一个锚点，后插的 `always #4 aclk`
   跑到先插的 `logic aclk` 之上，编译报 `Can't find definition of variable`。
   改为声明与翻转**一次插入、声明在前**。
2. **主复位被释放两次** — `_resets` 是全部复位（含主复位），未剔除会生成
   两行 `presetn = 1;`。加 `r != _primary_reset` 过滤。
3. **镜像复位插入点算错** — `_m.end()+1` 跳过换行符，把镜像语句挤到同一行尾。
   改用 `out.find("\n", _m.end())` 定位行尾。
4. **`multi_clock_notes` 没进返回体** — 收集了却没回传（实测返回 keys 里没有），
   调用方看到 `ok=True` 就以为多域接好了，无从判断驱动了几个域、什么频率、
   什么极性。

## 抗假阳性验证

| 注入的缺陷 | 测试反应 |
|---|---|
| 额外时钟不翻转（退回 tie-off 死锁） | `AssertionError: aclk 未翻转（会永远停在初值）` |
| 复位极性统一按 active-low | `AssertionError: user_rst 是 active-high，初值应为 1` |

两处注入都让测试**变红**，恢复后**变绿**（每轮清 `__pycache__`）。

## 回归

新增 `tests/test_multi_clock_domains.py`（7 个用例，含端到端 VCD 证据）。
无 `iverilog`/`vvp` 的节点（CI windows）跳过仿真部分，但**静态断言始终跑**
——它们不依赖工具链。

设计上「宁可显式失败」的原则保留：模板形态一旦变化使接线无法完成，
整体回退为 `err_result` 并说明原因，而不是落盘一份半接线的 TB。

## CI 问题留档：zero-EDA 预检红 —— 测试登记被静态扫描漏掉

推 `e816514` 后 CI 结果 **7/8 绿**（lint / ubuntu 3.10·3.11·3.13 /
ubuntu-24.04 3.10 / no-slang / windows 3.13 / build 全绿），
`test (ubuntu-latest, py3.11, zero EDA tools)` 红：

```
PROBLEMS (1):
  - test_multi_clock_domains.py: 7 test(s) defined but 0 registered in main()
    -- CI runs `python test_multi_clock_domains.py`, so unregistered tests
    never execute (and never contribute to Layer 4 coverage)
```

**根因**：`scripts/check_zero_eda.py::_count_registered_tests` 用正则
`^[ \t]+(test_\w+)\s*\(` **静态扫描** `main()` 里的"语句式调用"。我写成了

```python
tests = [test_a, test_b, ...]
for fn in tests:
    fn()
```

—— 列表元素不是调用语句，正则扫到 0 个。**这不是误报**：这个检查存在的
理由很硬，本仓库历史上真出现过"定义了但没登记"的测试，它既不在 CI 里跑，
也不计入 Layer 4 覆盖（等于死测试）。

**修法**：按仓库既有规范逐个显式调用，并在 `main()` 里留注释说明为什么
不能写成循环（否则下一个人会重犯）。

**第二个问题（自查发现）**：我的跳过标记写成 `(skip: 本节点无 iverilog/vvp...)`，
匹配不上 `_SKIP_RE`（要求 `skipped` 或 `not installed/not found/missing`）。
当前不会触发判据 B（该判据只对名字命中 `_PURE_TEST_HINT_RE` 的测试生效），
但会让 zero-EDA 预检把本文件记为 "0 skip line"、统计失真；且一旦将来测试
改名命中纯解析提示词，就会被误判成"纯解析测试却没跑"。改成
`(skipped: iverilog/vvp not found on this node; static assertions still ran)`。

修后 `python3 scripts/check_zero_eda.py`：`test_multi_clock_domains.py 7/7 1 1 0`
+ `OK: no suspicious whole-file skip, and every def test_* is registered`。

## 同批次自查的三项盲区门禁

| 门禁 | 结果 |
|---|---|
| `check_zero_eda.py` | OK（7/7 登记，1 skip 行正确归因） |
| `check_requires_tool.py` | OK（5 marker，0 个缺少外部工具调用证据） |
| `check_fixtures_tracked.py` | OK（69 个 fixture 全被 git 跟踪） |
| `check_diag_coverage.py --strict` | OK（每个诊断码都有测试提及） |

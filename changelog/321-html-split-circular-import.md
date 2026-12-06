# 321 · HTML 块拆分会引入循环导入：收益不抵代价，已回退

## 来源：续 313/314/319 的 multi_port 拆分

319 搬走模板常量后，HTML 渲染块的 F821 从 15 个降到 **3 个**（只剩 `_dir_of`
共享辅助 + 两个已搬走的模板常量）。看起来这刀现在能切了。

## 尝试

抽 HTML 块到 `emitters/harness_report.py`，依赖通过 import 解决：
- `_DOMAIN_HTML_TMPL` / `_CFG_HTML_TMPL` ← `harness_templates`（无循环）
- `_dir_of` ← `multi_port`（**循环**：multi_port 也要 import harness_report）

实测：**循环导入运行时没崩**（Python 处理了部分初始化），功能也正常。但
`ruff` 报 **8 个错误**：

- `harness_report.py`：I001 import 未排序、F401 `html` 未用、
  F821 `HarnessPlan` ×2（TYPE_CHECKING 导入但注解处仍报）
- `multi_port.py`：F401 `_CFG_HTML_TMPL`/`_DOMAIN_HTML_TMPL` 未用（模板搬走后
  multi_port 自己不用了）、E402 + I001（re-import 在文件中部）

## 判断：收益（-175 行）不抵代价

| 代价 | 说明 |
|---|---|
| **循环导入** | harness_report ← multi_port ← harness_report，运行时靠 import 顺序侥幸工作，结构性脆弱 |
| **8 个 lint 问题** | 5 个可 --fix 但改的是"为绕开循环而写的别扭 import"，2 个 F821 需运行时 import HarnessPlan |
| **净收益** | 只减 175 行，multi_port 仍 2500+ 行 |

对比成功的 313/319：它们抽出后 **0 个 lint 问题、无循环导入**。

**结论**：HTML 块与 `_dir_of`（SV 渲染共用）**循环耦合**——这是 314 就发现的
根本阻塞点，模板常量搬走只解决了表层。强行拆会引入循环导入这个结构性隐患。
**已回退**，工作树干净，test_multi_port_harness 通过。

## 要真正解锁需先重构

HTML 块要干净拆出，必须先把 `_dir_of` 提取到**两者都能 import 的中立位置**
（如 `harness_common.py`），消除循环。但 `_dir_of` 被 SV 渲染块 9 处共用，
搬它会牵动 render_harness——那是比"拆 HTML"更大的重构，超出本轮范围。

## 验证

回退后 `test_multi_port_harness.py` 全 PASS，工作树干净（无 diff 需提交）。

## 沉淀

1. **F821 降到个位数 ≠ 可以拆。** 314 时 15 个 F821 失败，319 搬走模板后降到
   3 个，但剩下 3 个里 `_dir_of` 是**循环耦合**——拆它引入循环导入。F821
   数量要配合"依赖是否成环"一起看。
2. **循环导入即使运行时不崩也是坏味道。** Python 靠 import 顺序侥幸工作，
   但这是结构性脆弱（换个入口或加个初始化就可能崩），且会连带产生一堆别扭
   的 lint 问题。有循环 = 该块不该单独拆。
3. **拆分的"代价"不只是行数。** 这次净减 175 行看似划算，但代价是循环导入 +
   8 个 lint 问题 + 脆弱的 import 顺序。**评估拆分要算总代价，不是只看减几行。**

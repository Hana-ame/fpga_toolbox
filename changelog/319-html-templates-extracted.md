# 319 · 拆出 multi_port.py 的 HTML 模板常量到 harness_templates.py

## 来源：续 313/314 的 multi_port 拆分

313 抽出事务比对块（280 行）成功；314 试抽 HTML 报告**函数**失败（耦合
`_dir_of` + 模板常量 + 共用辅助，ruff 报 15 个 F821）。

本轮切的是**另一个性质**的块：两个 HTML 模板**常量**（`_CFG_HTML_TMPL` /
`_DOMAIN_HTML_TMPL`，各 70+ 行完整 HTML+CSS），共 118 行。

## 为什么这次能成，314 不能

| | 314（渲染**函数**） | 本轮（模板**常量**）|
|---|---|---|
| 内容 | `render_domain_map_html` 等逻辑 | 纯 HTML+CSS 字符串字面量 |
| 依赖 | `_dir_of` + 模板常量 + typing | **零**（只有字面量本身）|
| ruff | **15 个 F821**（未定义名）| **0 个** |
| 结果 | 不是干净边界，回退 | 干净，成功 |

**判据再次验证**：ruff F821 数量 = 边界干净度。0 个 → 可切；一堆 → 深度耦合。

## 改动

- 新增 `emitters/harness_templates.py`（138 行）：承载两个模板常量
- `multi_port.py` 顶部加 `from .harness_templates import _CFG_HTML_TMPL,
  _DOMAIN_HTML_TMPL`
- `multi_port.py` **2866 → 2751 行**

## 关键注意点（写进新模块 docstring）

模板里的 `{...}` 是 **`.format()` 占位符**（不是 CSS），所以 CSS 里真正的
花括号都写成 `{{` / `}}` 转义。改动模板务必保持这个转义，否则 `.format()`
会把 CSS 花括号当成占位符报 `KeyError`。

## 验证

| 检查 | 结果 |
|---|---|
| 语法 compileall（两文件）| OK |
| ruff（两文件）| All checks passed! |
| test_multi_port_harness（HTML 报告仍生成）| 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47637791025`）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **同一个文件的不同块，拆分难度天差地别。** 同在 multi_port.py，事务比对
   块零耦合（313 成功）、HTML 报告函数深耦合（314 失败）、HTML 模板常量零
   耦合（本轮成功）。**逐块评估耦合度，不要按行数贪心。**
2. **"纯字面量搬运"是零风险拆分。** 模板常量是纯字符串，搬走不改变任何逻辑
   或依赖关系——这是风险最低的拆分类型，适合先做。
3. **含 `.format()` 占位符的模板要防 CSS 花括号冲突。** CSS 的 `{}` 必须
   转义成 `{{}}`，否则 `.format()` 报 KeyError。这个约束要写进 docstring，
   不然后人改模板必踩。

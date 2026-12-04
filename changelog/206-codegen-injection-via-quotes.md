# 206 · 代码生成器把用户输入当代码写出去（引号注入）

## 来源：继续审自己的代码，这次审"外部输入边界"

上一轮（changelog 205）审出 3 个缺陷后，我按同样的方法继续撞
`emitters/cocotb_harness.py`（约 1170 行，上一轮新写）的边界。这一轮聚焦
**一个具体问题：哪些外部输入被直接拼进了生成的 Python 源码？**

答案是三处：

| 输入 | 拼进哪里 | 上一轮是否防护 |
|---|---|---|
| `sv_harness` / `runner` 路径 | 生成文件 docstring | 有（`_doc_safe`） |
| `plan.module_name` | **runner 的 docstring 正文** | **没有** |
| `plan.module_name` | test 的 docstring 正文 | **没有** |

而 `_doc_safe()` 本身也只处理了**反斜杠和换行**，没处理引号。

## 缺陷 1：`_doc_safe()` 不转义引号，导致注入

`_doc_safe()` 的结果会被塞进生成文件的三引号 docstring：

```python
_TEST_PRELUDE = '''"""cocotb harness for `{module}` ...
```

而**目录名/文件名里可以合法出现连续三个双引号**。实测 Linux：

```
mkdir 'a"""b'      # 成功
```

于是 `out_dir = '/x/a"""b/out'` 生成的 Python 是：

```python
"""cocotb harness ... /x/a"""b/tb_x.sv
```

`"""` 把 docstring 提前闭合 -> `SyntaxError: unterminated triple-quoted
string literal`。

**更严重的是可注入任意代码**。`_doc_safe()` 会把换行压成空格，但顺序是先压
换行再替换别的 —— 若注入串里带换行，压平之后仍是同一行，而三引号仍在，
于是：

```
out_dir 含: a"""<换行>import os<换行>"""<换行>x = 1<换行>"""
-> 生成的 docstring 被闭合三次，中间那句 import os 成为模块顶层语句
```

实测确认（注入 `"""` + `import os` + `"""` 后，生成物里出现真实的顶层
`import os`）。

### 为什么这算「生成器缺陷」而不是「用户输入非法」

`rtl_file` / `out_dir` 都是**调用方可控**的外部输入，而文件名含引号是操作系统
允许的。生成器的职责是把输入安全地**当作数据**写进产物，而不是假设"上游一定
不给奇怪字符"。这条在 changelog 200/202 已经踩过同类（Windows 路径 `\U`、
宏值反斜杠）—— 这次只是同一个错误的第三种形态：**反斜杠 -> 反斜杠+引号 ->
引号**。

修法：`_doc_safe()` 补齐三引号、单引号、双引号的转义（顺序：反斜杠 -> 换行
-> 三引号 -> 单双引号）。

## 缺陷 2：模块名漏过 `_doc_safe()`

补完缺陷 1 后继续测"哪些值没走 `_doc_safe()`"，发现 `render_cocotb_test()`
里 `sv_harness`/`runner` 都过了，但 `module=plan.module_name` 没有；
`render_cocotb_runner()` 的模板更是把模块名直接插进 docstring 第一行：

```python
text = f'''"""Run the generated cocotb harness for `{plan.module_name}`.
```

`module_name="m\"\"\"x"` 直接产出非法 Python。

SV 模块名在真实 RTL 里是标识符、不会含引号 —— 但 `plan.module_name` 来自
**解析结果与调用方传参**（`emit_harness(module_name=...)`）。生成器的安全边界
不能建立在"上游一定合法"上：产物一旦语法非法，用户看到的是指向生成文件第 1
行的报错，与"我的模块名有问题"之间毫无提示。

修法：两处模块名都过 `_doc_safe()`。

## 修的过程中我又犯了同一类错

改 `_doc_safe()` 的 docstring 时，我在**说明文档里**原样写了三个双引号
（`mkdir 'a"""b'`），结果把**那个 Python 文件自己**写成了语法错误：

```
fpga_toolbox/emitters/cocotb_harness.py:127
    ``mkdir 'a"""b'`` 成功），而本函数的结果会被塞进生成文件的
                 ^
SyntaxError: unterminated string literal
```

这是"描述引号问题的文档自己触发了引号问题"。修法不是把文档删掉，而是用
"连续三个双引号"这类措辞代替字面量 —— **说明性文字里出现危险字面量本身就是
一种风险**。

## 验证

| 用例 | 结果 |
|---|---|
| `out_dir` 含 `"""` | 三份产物都能 `ast.parse` |
| `out_dir` 含 `"""` + 换行注入串 | 解析通过，且**无**注入的顶层赋值 |
| `module_name` 含 `"""` / `'''` / `"` | test 与 runner 都可解析 |
| 组合路径（`"""` + `'` + `\`） | 端到端生成 + 全部可解析 |

## 新增测试（`tests/test_cocotb_harness.py`）

并入既有测试（不新增文件）：
* `test_generated_artifacts_parse_on_windows_paths` 追加引号注入断言；
* 新增 `test_module_name_with_quotes_cannot_break_generated_files`。

**注入断言的判据踩过一次坑**：第一版写 `assert "os" not in imports` —— 但
生成物本来就合法地 import os/sys，于是断言在**修好的代码上**也报"注入成功"。
改成检查注入语句里的**唯一标记**（`INJECTED_MARKER = 1` 不能出现在模块顶层
赋值里）。这也印证上一轮的结论：写断言时要先确认它在正确代码上是绿的。

## 反假通过

两次注入，确认变红后复原变绿：

1. `_doc_safe()` 退回只处理反斜杠/换行 ->
   `SyntaxError: unterminated triple-quoted string literal`
2. 模块名不过 `_doc_safe()` -> `SyntaxError: invalid syntax`（指向 test 里
   对产物做 `ast.parse` 的那行）

## 结论：把"外部输入边界"当成一个固定的审查清单

这轮之后，本项目在生成器上踩过的输入类缺陷可以列成清单：

1. 反斜杠（Windows 路径，changelog 202）
2. 反斜杠作为 `re.sub` 替换串（changelog 203）
3. 引号/三引号（本条）

三次都是**同一类错误的变体**：把外部字符串直接拼进源码。后续新增任何
"生成代码"的功能，应当先过这份清单，而不是等 CI 在某个平台上偶然撞到。

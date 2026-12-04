# 207 · 代码自查（续）：shell 注入 + verilator `-I` 语法 + `lstrip` 改名

## 来源：审 `emit_harness` 的脚本生成边界

上一轮（changelog 206）审的是"哪些外部输入拼进生成的 **Python**"。这一轮同样
的问题换到"拼进生成的 **bash 脚本**"，抓到 3 个真实缺陷，其中第 2 个是**长期
存在的审计一.2 缺口**（不是本轮引入）。

## 缺陷 1：filelist 的 `+define+` 可执行任意 shell 命令

`_def_flags` 原本是 `" ".join(f"-D{d}" for d in defines)` —— **完全没加引号**，
而 define 值来自 filelist（可控输入）。实测：

```
+define+EVIL=$(touch /tmp/PWNED)
```

生成的脚本是

```bash
"$IVL" -g2012 -I "/proj/inc" -DEVIL=$(touch /tmp/PWNED) -o ... 
```

bash 会执行 `$(...)`。**实测确认 `/tmp/PWNED` 真的被创建了**（不只是"看起来
能注入"）。

同一份脚本里 `inc_dirs` 和文件列表都用了 `"` 包裹，**只有 `-D` 漏了**——
这种"部分加引号"在 review 里最容易被跳过，因为整段代码读起来"到处都是引号"。

修法：整个 flag 用双引号包住并转义 `$`/反引号/`"`，生成 `-D"NAME=VALUE"`
（对 iverilog/verilator 与 `-DNAME=VALUE` 等价）。另加一层兜底：若构造漏了，
最终拼接时再补引号。

## 缺陷 2：verilator 的 `-I` 语法与 iverilog 不同（长期存在）

修缺陷 1 后跑两个后端的端到端验证，verilator 必红：

```
%Error: Cannot find file containing module: /proj/inc
```

**这看起来像 include 路径配错，实际是 `-I` 的写法不对**：

| 后端 | 正确写法 | 错误写法的后果 |
|---|---|---|
| iverilog | `-I "dir"`（分离，引号包路径） | — |
| verilator | `-I<dir>`（**紧贴**，无空格） | 目录被当作**输入源文件** |

用 git stash 回到改动前验证：**同样必红**，所以这是长期缺陷，不是本轮引入。
实测枚举三种写法后确认 verilator 只认紧贴形式。

修法：分别构造 `_inc_flags`（iverilog）与 `_inc_flags_vlt`（verilator）。

这条属于审计一.2"多文件依赖闭包与测试台生成断链"的残留：脚本能生成、
filelist 也读了，但**verilator 通路其实一直编译不过**，而之前的测试只跑
iverilog（`test_generated_script_compiles_on_real_layout` 固定用 iverilog）。

## 缺陷 3：`lstrip("-D")` 把宏名改了

cocotb runner 需要裸宏名，原实现：

```python
defines=[d.lstrip("-D") for d in defines_flags]
```

`lstrip` 剥的是**字符集合**不是前缀。两处错：

1. `"-DATA_W=9".lstrip("-D")` → `"ATA_W=9"`（宏名被改名）。真实宏名以
   D/A/T 开头很常见（`DATA_W`/`ADDR_W`/`DW`）。改名后 cocotb 传一个不存在的
   宏 → 静默不生效 → 端口位宽回到默认值，正是审计一.1 描述的
   "AST 与实际形态不一致"。
2. 给 define 加引号后，`-D"WIDE"` 被 lstrip 成 `"WIDE"`（**带引号**），
   下游需要裸名。

修法：新增 `_strip_define_flag()`，按**前缀**剥 `-D`/`+define+`，再剥包裹
引号。（注意 `-DATA_W=9` 的正确结果是 `ATA_W=9`——`-D` 之后才是宏名；这条
写进测试用例，专门守 `lstrip` 的字符集合语义。）

## 附带发现：一条安全修复被一条脆弱断言判成回归

改完引号后 `test_review_183_fixes.py` 报错：

```
assert "-DSIM_MODE=1" in script
```

它钉死了**拼写**而不是行为。我把断言改成"宏名与值都进命令行"（同时接受
加引号与不加引号两种合法拼写）。

**这是"测试脆性"的一种具体形态**：断言实现细节的测试，会在实现被改好时
变红。它不是"发现了回归"，而是"拒绝变化"。判断标准：断言应该描述**契约**
（宏必须到命令行），而不是**当天的实现长什么样**。

## 验证

| 检查 | 结果 |
|---|---|
| define 注入（`$(touch ...)`） | 不再执行，marker 未创建 |
| 正常 define 仍生效 | `+define+WIDE` → `logic [31:0] h_q` |
| iverilog 端到端 | exit 0 |
| verilator 端到端（含 `+incdir+`） | exit 0（修前必红） |
| `_strip_define_flag` 边界 | 7 组用例全过 |

## 新增测试（`tests/test_real_project_layout.py`）

* `test_filelist_define_cannot_inject_shell_commands` —— 静态断言 `-D"` 存在
  + **真的执行脚本**确认 marker 未被创建 + 副作用检查（正常宏仍生效）。
* `test_include_flags_match_the_selected_backend` —— verilator 脚本里 `-I`
  必须紧贴、iverilog 必须分离；两个后端在装有时都真的编译一遍。
* `test_define_flag_is_stripped_by_prefix_not_by_char_set` —— 7 组用例，
  含 `-DATA_W=9` 这条专守 `lstrip` 字符集合语义。

三次注入验证（未加引号的 `-D`、verilator 用分离 `-I`、`lstrip` 实现），
每次确认变红后复原变绿。

## 沉淀：生成**非 Python** 产物时的审查清单

changelog 206 的清单是给"生成 Python"用的。这轮补上"生成 shell/编译命令"：

1. 每个拼进命令行的**值**都要按 shell 规则引号，不只是**路径**；
2. **不同工具对同一 flag 的语法可能不同**（`-I dir` vs `-Idir`），不能共用
   一份拼接；
3. 字符串处理用**前缀剥离**（`startswith` + 切片），不要用 `lstrip`/`rstrip`
   这类字符集合语义的函数去处理"前缀/后缀"；
4. 修完要跑**所有**后端/所有路径，不能只跑改动前就在跑的那一条
   （verilator 的 `-I` 缺陷正是这样长期躲过的）。

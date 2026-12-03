# 176 — 编译上下文自动推导的两个静默盲区（审计第 1 条）

**用户审计第 1 条：编译上下文（`.f` filelist / `-D` 宏 / `-I` 顺序 / 大规模
索引）。**

`ProjectContext` 早就解析得对（changelog 167）。但"解析得对"和"**被用上**"
是两条独立通路，本次修的是**第二条**：不给 filelist 时，slang 后端要自己
推导 include 路径与同批编译文件。这条自动推导路径有两个静默盲区。

## 盲区一：`inc/` 兄弟目录不在搜索路径里

`_find_slang_context` 沿「目标文件所在目录 → 逐级父目录」收集 include 路径，
而真实工程是**并列**布局：

```
proj/
  rtl/top.sv        <- 目标文件
  inc/mode.svh      <- 兄弟目录！不在这条路径上
```

于是 `` `include "mode.svh" `` 找不到。**致命之处在于 slang 出错时仍输出
AST**，所以不报错、只是解析了**另一份设计**。实测：

```
inc/mode.svh:
  `define USE_FAST_PATH

rtl/top_ifdef.sv:
  `ifdef USE_FAST_PATH
    fast_unit u_impl(...);
  `else
    slow_unit u_impl(...);
  `endif
```

| inc_dirs | CST 给出的例化 |
|---|---|
| `[rtl/, proj/, /]`（旧） | **`slow_unit`** ← 错 |
| 加上 `-I proj/inc` | **`fast_unit`** ← 对 |

"静默解析错分支"比编译失败危险得多：例化关系、端口列表全按错的设计来，
而所有中间步骤都报成功。

**修法**：对已走过的每个目录，再检查其**子目录**里是否有 include 语义明确
的目录名（`inc`/`include`/`includes`/`hdr`/`headers`/`defs`/`def`/`common`/
`shared`/`pkg`/`packages`），有就加成 `-I` 并收集其中的 `*_pkg.sv`/`*_if.sv`。

**为什么不把所有子目录都加成 `-I`**：`-I` 的**顺序决定同名 header 的胜负**，
上百个无关目录既拖慢 header 解析，又可能引入错误的优先关系。只认语义明确的
目录名是更保守、可预测的选择。

## 盲区二：CST 结论没有取代 ifdef-盲的启发式

即使 slang 已经算出 `['fast_unit']`，旧实现仍把**启发式**结果写进
`instantiated_modules`——而启发式在 `` `ifdef 上是瞎的，把**所有分支**的
模块名都收进来（`['fast_unit', 'slow_unit']`）。旧代码只在"找未知模块"时
用 CST，等于白丢掉 slang 已经算对的结论。

后果不只是多编译一个文件：若 else 分支引用的模块已被删除，会报**假 W102**；
若两个分支的模块名在仓库里指向不同实现，闭包会包含**错**的那份。

**修法**：CST 可用时直接采用其结果（只保留仓库内已知名字，未知的仍走
`unresolved_instantiations` —— 这是既有契约，`test_regression.py` 明确断言
`instantiated_modules == ["leaf"]` 而 `vendor_ip` 只在 unresolved 里）；
CST 不可用时退回启发式，行为不变。

修后闭包从 `['top_ifdef', 'fast_unit', 'slow_unit']` 变成
`['top_ifdef', 'fast_unit']`。

## 大规模索引：性能与缓存

221 文件 / 三层依赖链（`apb_big` → 20 `mid` → 200 `leaf`）实测：

| 阶段 | 耗时 |
|---|---|
| `index_repo` | 8.6s |
| `resolve_deps`（复用索引） | 0.00s |

profile 显示主因是 **663 次 slang 子进程**（每文件 AST 1 次 + CST 2 次），
`select.poll` 占 5s。据此加了三层缓存/优化：

1. **AST 缓存**（`_SLANG_AST_CACHE`）：`_run_slang` 按
   `(路径, extra_files, inc_dirs, defines)` 缓存。key 必须含**解析上下文**
   ——同一个文件在不同宏下是不同设计（`ifdef 改变端口列表），复用错的树会
   给出错误结论。返回**副本**，防止调用方就地改 `diags` 污染缓存。
2. **CST 缓存**（`_SLANG_CST_CACHE`）：`slang_instantiation_targets` 走的是
   `--cst-json`，独立于 `--ast-json`，所以 AST 缓存覆盖不到它。
   `None`（"无法判断"）也要缓存，但**与 `[]`（"确实没有例化"）严格区分**。
3. **目录条目数缓存**（`_ENTRY_COUNT_CACHE`）：`_cached_glob` 为检测 Windows
   上不可靠的目录 mtime 而每次 `len(list(d.iterdir()))`——旧实现累计 **130 万
   次 iterdir**。改成按目录 + mtime 绑定缓存，同一目录只数一次。

三个缓存都通过 `clear_slang_ast_cache()` 在 `index_repo` 结束时清空：批量
解析期间命中是收益来源，跨工具调用复用没有收益且会持有陈旧树。

## 新增 `tests/test_compile_context.py`（5 个用例）

| # | 守住的不变量 |
|---|---|
| 1 | 兄弟 `inc/` 必须进搜索路径；非 include 语义的子目录**不能**盲目加 |
| 2 | `` `ifdef `` 必须解析成真实分支（`fast_unit` 而非 `slow_unit`） |
| 3 | CST 结论必须取代启发式：`instantiated_modules == ['fast_unit']`，闭包不含 `slow_unit` |
| 4 | 未知模块仍只进 `unresolved_instantiations`（既有契约） |
| 5 | 大规模索引不重复解析同一文件（AST ≤1 次、CST ≤2 次/文件） |

第 2/3/5 条在无 slang 的节点（CI windows / no-slang job）跳过，第 1/4 条
始终跑。

## 抗假阳性验证

| 注入的缺陷 | 测试反应 |
|---|---|
| 不扫兄弟 include 目录 | `AssertionError: 兄弟目录 inc/ 必须在 include 搜索路径里` |
| CST 不取代启发式（退回 `if False`） | `AssertionError: 应只含真实分支 fast_unit...实际 ['fast_unit', 'slow_unit']` |

两处注入都让测试变红，恢复后变绿（每轮清 `__pycache__`）。

## 一个既有测试救了我

把 CST 改成权威来源后第一次跑回归，`test_regression.py::test_unknown_
instantiations_reported` 立刻红：`known instantiation still recorded` 期望
`instantiated_modules == ["leaf"]`，而我的实现把 `vendor_ip` 也放进去了。

这不是它的断言太严——`instantiated_modules` 的契约就是"仓库内**已知**的
例化目标"，未知的走 `unresolved_instantiations`。如果没有这条既有测试，
vendor IP 会混进"已知例化"里，闭包去找一个不存在的定义。修法是采用 CST
结论时**保留过滤**，而不是放宽断言。

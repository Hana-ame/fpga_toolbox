# 224 · 索引性能：`rglob` 扫两遍不剪枝 + filelist 快速路径根本没生效

## 来源：审计原文一.1 点名的"大规模索引开销"

审计原文有两条：

> `repo_indexer.py`（`tool_index_repo`）直接全仓 rglob……
> 同时按文件逐个拉起 slang 子进程在数百文件仓库里耗时过高。

前几轮都在修"未定义/分母"一类语义缺陷，这轮转向**性能**。构造一个真实大项目
形状的仓库来量化：

```
500 个 rtl/*.sv  +  20000 个 build/*.v  +  3000 个 .git/objects/*
共 23500 个文件，93MB
```

实测 `index_repo`：**跑 10 分钟仍未结束**（我直接放弃并转后台）。

## 缺陷 1：`rglob` 扫两遍，且完全不剪枝

```python
rtl_files  = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in RTL_EXTS)
vhdl_files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in VHDL_EXTS)
```

两个问题叠在一起：

1. **两次完整遍历**：Verilog 一次、VHDL 一次，各自走遍整棵树；
2. **没有忽略目录**：`.git/`、`build/`、`obj_dir/`、`node_modules/` 全部进入
   候选集。

第 2 点才是致命的。`build/obj_*.v` 的后缀是 `.v`，会被当成 RTL，于是每个都走
`read_text()` + `parse_sv_file()`（正则 + AST 构建）。**这不是"多读几个文件"
的问题，而是把 2 万个构建产物当成设计源码去解析。**

修法：一次 `os.walk` + **剪枝**。

```python
_DEFAULT_IGNORE_DIRS = frozenset({
    ".git", ".svn", ".hg",
    "build", "build_dir", "obj_dir", "obj", "out",
    "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "venv", ".venv", "env", ".tox",
    "target", "dist", ".cache",
})

for dirpath, dirnames, filenames in os.walk(root):
    dirnames[:] = [d for d in dirnames if d not in ignored ...]   # ← 剪枝
```

**原地修改 `dirnames` 才是真剪枝**：`os.walk` 不会再进入这些子目录，连 `stat`
都不发生。剪枝比"扫完再过滤"快一个数量级。

剪枝判据用**目录名**而不是路径前缀：真实工程里 `ip_a/build` 与 `ip_b/build` 都
要跳过，写成路径前缀就得枚举所有可能组合。

结果：23500 → 500 个候选文件，`build/` 与 `.git/` 一条不漏。

## 缺陷 2：`ProjectContext` 快速路径**根本没生效**

profile 修完剪枝后的结果很反常：

```
_find_slang_context  被调 1000 次（每个文件 2 次）
iterdir              累计 728 万次
_make_child_relpath  728 万次，33s
```

去看 `_find_slang_context` 的 `project_ctx` 分支：

```python
if project_ctx is not None:
    ...
    inc_dirs = [d for d in ctx_incs if d not in inc_dirs] + inc_dirs   # 合并
    merged = [f for f in ctx_files if f != _tgt]                       # 合并
    extra_files = merged
```

**只做合并，没有跳过前面的目录扫描。** 于是即使调用方给了完整 filelist，每个
文件仍然要：

- 沿祖先目录逐级 `is_dir()`；
- 每级做两次 `_cached_glob`（每次都要数目录条目）；
- 再对每个祖先目录的**子目录**做一次 `_subdirs_cached`。

这是"给了权威数据却仍去猜"，**既慢又可能猜错**（`ifdef` 分支、同名 header
顺序）。

修法：`project_ctx.rtl_files` 非空时**直接返回**，不再扫描：

```python
_ctx_files_raw = [...]
if _ctx_files_raw:
    defines = 去重(ctx.defines)
    incs    = 去重(ctx.include_dirs)      # 顺序原样保留
    files   = [f for f in ctx.rtl_files if f != 目标文件]
    files  += extra_staged                # 调用方额外暂存的文件仍并入
    return files, incs, defines
```

## 缺陷 3（附带）：条目计数用 `iterdir`，比 `scandir` 慢 3.8 倍

缓存失效判据需要"目录条目数"，旧实现每次都 `len(list(d.iterdir()))`。
`Path.iterdir()` 会为每个条目构造 `Path` 对象（profile 里的 728 万次
`_make_child_relpath` 就来自这里）。

实测（500 条目目录，6000 次计数）：

| 方式 | 耗时 |
|---|---|
| `len(list(Path.iterdir()))` | 5.58s |
| `len(list(os.scandir()))` | **1.47s** |

改成 `os.scandir` 计数，**语义完全一致**（都数条目、都不递归），不影响缓存
失效的**正确性** —— 测试 `test_cached_glob_invalidates_on_directory_change`
要求"不碰时间戳也能失效"，靠的正是这个计数，所以计数必须照旧每次都真的数。

## 验证

| 场景 | 修前 | 修后 |
|---|---|---|
| 23500 文件仓库（无 filelist） | **>600s 未结束** | **30.2s** |
| 同上（带 filelist） | — | **19.8s** |
| `build/` 里 2 万个 `.v` 进索引 | 是（被当 RTL 解析） | **否** |
| `iterdir` 累计次数 | 728 万 | 几十 |
| 目录扫描在 profile 热点中 | 占 75% | **完全消失** |

带 filelist 时的 profile（19.8s 总和）：

```
1500 次 subprocess.run       13.3s   ← slang 子进程本身
 500 次 _parse_with_slang     4.9s   ← AST 解析
```

**目录扫描已经彻底不在热点里了**，剩下的全是 slang 子进程这个"无法再省"的
成本（审计原文要求的"按文件逐个拉起子进程"要真正解决得靠批量/AST 复用，
那是更大的改动，本轮不做）。

无 filelist（30.2s）比有 filelist（19.8s）慢的那 10s，正是目录猜测的残余
成本 —— 这也从反面印证了快速路径的价值。

## 正确性验证（比性能更重要）

快速路径省掉目录扫描后，必须保证**不会漏依赖**。用 `ifdef` 夹具验证：

```
rtl/top.sv           `include "mode.svh" / `ifdef USE_FAST 例化 fast_unit
rtl/fast_pkg.sv      package fast_pkg
inc/mode.svh         `define USE_FAST
```

| 路径 | extra_files | inc_dirs | defines |
|---|---|---|---|
| 无 ctx（猜） | `[rtl/fast_pkg.sv]` | `[rtl, fastpath, /tmp, inc]` | — |
| 有 ctx（快速） | `[rtl/fast_pkg.sv]` | **`[inc]`** | `[USE_FAST]` |

**有 ctx 的结果既更准（没有 `/tmp` 这类无关祖先目录，避免同名 header 被错误
优先）又快。** 而且 `defines` 只有在 ctx 路径下才有 —— 这解决了审计原文
"缺宏会导致 AST 与实际综合形态不一致"的根因。

## 测试与反假通过

新增两条，都在 `test_compile_context.py`：

1. `test_index_walk_prunes_build_and_vcs_dirs` —— 构造 500+ 个构建产物与 git
   对象，断言：索引只剩 6 个真 RTL、`build/obj_dir/.git` 一条不漏、默认忽略
   集合里确实含这些目录名。
2. `test_filelist_context_skips_directory_guessing` —— **用计数器证明零目录
   扫描**（`_cached_glob` / `_subdirs_cached` 各调 0 次），而不只是计时。
   同时断言结果来自 ctx 且**不含**猜出来的祖先目录。

**为什么用计数器而不是计时**：计时在慢机/CI 上不稳定，容易变成 flaky 的
性能断言。计数器是确定性的 —— 它直接验证"这条代码路径没被执行"，而这正是
修复的本质。

两轮注入精确命中：

- 去掉剪枝 → 测试 1 红；
- 去掉快速路径 → 测试 2 红；
- 复原 → 9/9 绿。

## 沉淀

1. **"有了权威数据却仍去猜"是最常见的性能 + 正确性双重缺陷。** `project_ctx`
   分支只合并不短路，于是 filelist 的收益完全没兑现，而且猜出来的祖先目录
   会**污染 include 顺序**（同名 header 靠 `-I` 顺序裁决）。性能问题背后往往
   藏着正确性问题。
2. **剪枝必须在遍历时做，不能扫完再过滤。** 差别不是一个常数因子：扫完再
   过滤意味着 2 万个构建产物**已经被读进内存并解析过了**。
3. **性能测试用计数器，不要用计时。** 计时断言在共享 CI 上必然 flaky；
   "某函数被调用 0 次"是确定性的，且直接对应修复意图。
4. **改性能前先 profile，别猜。** 我原以为是 `rglob` 慢，profile 后发现真凶
   是 `_cached_glob` 里的 `iterdir`（728 万次）—— 那是**为正确性服务**的
   代码（缓存失效判据），不能简单删掉，只能换更便宜的实现。

---

## 追加：剪枝的代价必须可控且可见

剪枝有一个**真实代价**：如果某个工程的 RTL 真的放在名为 `build/` 的目录里
（少见但存在，例如某些厂商参考设计的默认布局），它会被漏掉。

实测确认这个取舍：

```
/tmp/legit/
  src/a.sv          -> module a
  build/b.sv        -> module b_build
```

默认剪枝下 `modules = ['a']` —— **`b_build` 消失了**。

### 修法：`ignore_dirs` 出口 + `pruned_dirs` 回执

两件事同时做，缺一不可：

**1. 给出口（先补的）**

```python
def tool_index_repo(..., ignore_dirs: Optional[List[str]] = None):
```

- 不传 → 用 `_DEFAULT_IGNORE_DIRS`（真实工程的常规形态）；
- 传 `[]` → **不剪枝**，扫描全部；
- 传列表 → 用该列表替换默认集合。

实测 `ignore_dirs=[]` 后 `modules = ['a', 'b_build']` —— 文件找回来了。

**2. 让"剪掉了什么"可见（后补的，但更重要）**

只给出口还不够：用户**不知道自己需要它**。默认剪枝下 `b_build` 静默消失，
他只会看到"索引结果少了个模块"，然后去怀疑解析器、宏、filelist —— 排查方向
全错。

所以结果里必须有回执：

```json
"pruned_dirs": ["/tmp/legit/build"],
"pruned_dir_count": 1
```

看到这个字段，使用者立刻知道"被剪了，且剪在 build/ 上"，从而能一步决定：
是我的布局反常（用 `ignore_dirs=[]`），还是这确实是构建产物（保持默认）。

**「静默丢文件比慢更危险」** —— 慢只是体验问题，静默丢文件会让整个索引结论
错得毫无痕迹。这与 218/220/221/222 那条主线（未定义/无数据不能冒充"有值"）
是同一条原则在**遍历层**的体现。

### 验证

| 调用 | modules | pruned_dirs |
|---|---|---|
| 默认 | `['a']` | `['/tmp/legit/build']` |
| `ignore_dirs=[]` | `['a', 'b_build']` | `[]` |

测试补了三条断言：`pruned_dir_count >= 2`、回执里含 `build`、
`ignore_dirs=[]` 能把 build/ 里的 RTL 找回来且 `pruned_dir_count == 0`。

**注入踩坑（又一次"注入后仍绿"）**：第一版注入把
`if _ignore is not None and not _ignore:` 改成 `if False:` —— 测试**仍然绿**。
因为这个改动让控制流落到 `else` 分支传入 `_ignore`（空集合），而空集合本来
就等价于不剪枝，**语义没变**。改成"无条件用默认集合"（真正让 `ignore_dirs`
失效）后，测试立刻变红。

这印证了 205/207/218 反复记的那条：**注入必须真的改变语义**，改一行让控制流
换个分支但结果相同，是假注入 —— 它给出的"测试是绿的"结论毫无价值。

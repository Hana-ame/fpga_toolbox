# CI 真实失败记录：新增 `cex.py` 在 zero-EDA job 打红 Layer 4（6 个 test job 全红）

## 现象

本地 `test_eda_tools.py` 全绿、`--fast` 门禁 5 层全绿，push 后 CI 却是：

```
success  build distributions
success  lint
failure  test (ubuntu-latest, py3.11, zero EDA tools)     <- Layer 4
failure  test (ubuntu-latest, py3.11, no slang)           <- Layer 4
failure  test (ubuntu-latest, py3.11)                     <- Layer 4
failure  test (windows-latest, py3.13)                    <- Layer 4
failure  test (ubuntu-24.04, py3.10)                      <- Layer 4
failure  test (ubuntu-latest, py3.13)                     <- Layer 4
```

日志：

```
[FAIL] Layer 4: 100% Function Coverage Floor: Coverage 285/293;
uncovered: cex.py:is_next_state, cex.py:vcd_display_name, cex.py:_pretty_formal,
           cex.py:_parse_vcd, cex.py:_value_at, cex.py:parse_counterexample_vcd,
           cex.py:_interpret, cex.py:_base
```

## 根因：测试分层不清，不是「漏测」

我写了两条反例测试，开头都是：

```python
if not shutil.which("yosys"):
    print("  (skipped: yosys not installed)")
    return
```

这在**开发机**上没问题（装了 yosys，测试真跑了、也真抓到了 bug）。但 CI 有一个
`test-no-eda` job（只装 PyYAML，不装任何 EDA 工具）跑 `--full`，此时两条测试
都在第一行 return，`cex.py` 的代码**一行都没执行** —— 于是 Layer 4 的 100%
函数覆盖率门禁直接红。

关键区分：`cex.py` 是**纯文本 VCD 解析**，本身完全不需要 yosys。需要 yosys 的
只是"生成 VCD 文件"这一步。我把整个测试都挂在 yosys 上，是把**生成**和
**解析**混为一谈了。

这也解释了为什么 `--fast` 本地全绿：`--fast` 跳过 Layer 4（覆盖率追踪开销大），
所以本地看不到这个问题。**这正是「本地加速门禁不等于 CI」的具体代价** ——
不过这次不是我主动跳过的，是 `--fast` 本就不含 Layer 4，而 CI 的 `--full` 含。

## 修法：用 VCD 文本夹具直接测解析器

新增 `test_counterexample_vcd_parser_without_yosys()`，用一段**真实格式**的
Yosys VCD（从实测输出复制，保留 `\cnt` 转义名、`_0_` 镜像、`[0_0]_6` 位选
后缀）直接喂 `parse_counterexample_vcd`，零外部依赖。

这样做的额外收益：能测真实 Yosys 产不出来的边界 ——

* 路径不存在 -> `parse_error` 而非抛异常
* 无 `$var` 声明的垃圾文本 -> `parse_error`
* **完全没有 assert 信号**的 VCD（violation_time 必须为 None，
  结论文本要说明"没有断言被违反"，而不是静默给出空结果）

同时删掉了未被调用的 `is_next_state()` 辅助函数（判定逻辑内联后它失去用途，
留着就是白占覆盖率分母），把它的语义说明并入模块 docstring —— 那段说明
（`_CHECK` 极性、`$0$` 镜像之别）是实现时最容易搞错的部分，不能随函数一起删。

## 结果

```
Layer4: PASS
100.0% function coverage (307/307 functions across 66 modules);
line-level 87.2% (6045/6929 statements)
```

（函数数从 285→307 是因为本地这次真跑了含 EDA 的完整套件，更多
`@_requires_tool` 函数被计入分母。）

## 教训

1. **写测试时先问「这个被测模块自身依赖什么」**，而不是「我的测试场景依赖
   什么」。`cex.py` 依赖 yosys 才能拿到输入，但它自己不吃 yosys。
2. **`--fast` 绿 ≠ CI 绿**：`--fast` 明确跳过 Layer 4。新增模块后必须
   单独跑一次 Layer 4（或等 CI）。这次是我 push 后由 CI 抓到的，符合
   "CI 是唯一判定"，但本可以在 push 前用一条命令自查：

   ```bash
   python3 -c "import sys; sys.path.insert(0,'scripts'); \
     import verify_invariants as v; print(v._check_layer4_function_coverage())"
   ```
   （约 3 分钟，比 15 分钟全量门禁便宜得多。）

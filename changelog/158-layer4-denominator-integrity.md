# 补上「Layer 4 分母完整性」检查：4 个纯函数被误标 `@_requires_tool`

## 上轮遗留的机制缺口

上一轮（changelog/157）修完 `parse_formal_result` 的误标后，我写下：

> `scripts/check_zero_eda.py` 只检查「测试是否被跳过」，**不检查「Layer 4 分母
> 是否被人为缩小」**——后者还缺自动检查。

这轮把这个缺口补上。

## 为什么「分母」值得单独一个门禁

Layer 4 的 100% 函数覆盖率依赖 `@_requires_tool(...)` 装饰器：带标记的函数在
对应工具缺失时被**从分母里剔除**（否则 zero-EDA 环境永远无法通过）。

这个豁免是必要的，但它有个口子：

> **误标一个纯函数，就能把它从分母里拿掉，覆盖率数字立刻变好看 ——
> 而"它到底有没有被测到"从此不可见。**

`parse_formal_result` 就是这样在 6 轮"100% 覆盖率"里从未被执行过。

## 新脚本 `scripts/check_requires_tool.py`

对每个带标记的函数，取**函数体源码**（去掉 docstring，避免注释里提到工具名
造成假阳性），检查是否出现以下任一证据：

* `subprocess.` / `Popen(`
* `os.system` / `os.popen` / `os.exec*` / `os.spawn`
* `shutil.which("<被声明的工具名>")`
* 调用**另一个同样带标记的函数**（传递依赖，如 `_parse_with_slang` 调 `_run_slang`）

无证据 -> `SUSPECT`。

### 首次运行就抓到 4 个滥用

```
fpga_toolbox/eda/cdc.py:54        _parse_rtlil_dff_domains      yosys   SUSPECT
fpga_toolbox/eda/cdc.py:90        _parse_rtlil_derived_clocks   yosys   SUSPECT
fpga_toolbox/eda/yosys.py:34      _safe_yosys_top               yosys   SUSPECT
fpga_toolbox/core/slang_backend.py:411  _iter_cst_nodes         slang   SUSPECT
```

四个都是纯计算：

| 函数 | 真实性质 |
|---|---|
| `_parse_rtlil_dff_domains` | 输入是**已由 yosys 产出**的 RTLIL 字符串，只做文本解析 |
| `_parse_rtlil_derived_clocks` | 同上 |
| `_safe_yosys_top` | 纯正则校验（防 Yosys `-p` 脚本注入） |
| `_iter_cst_nodes` | 接收**已解析好的** Python dict/list，纯树递归 |

标记全部移除，标记数 9 -> 5（剩下 5 个都有真实的 `subprocess` / `shutil.which`
调用或传递依赖）。

`_safe_yosys_top` 尤其不该被豁免：它是**安全校验**函数（挡脚本注入），把它
移出覆盖率分母是反效果——安全代码最该被测到。

## 移除标记后 zero-EDA 立刻红了（这次是本地预检先抓到）

移除 4 个标记后，它们重新进入分母。我第一次跑**本地** Layer 4 预检：

```
Layer4: PASS  100.0% (323/323)
```

但这次**没有就此下结论**——按上一轮的教训，我又模拟了 zero-EDA 环境
（打桩 `shutil.which`）：

```
zero-EDA Layer4: FAIL
Coverage 310/313; uncovered: slang_backend.py:_iter_cst_nodes,
                             cdc.py:_parse_rtlil_dff_domains,
                             yosys.py:_safe_yosys_top
```

**这正是以前要等 CI 才发现的问题，这次本地 6 分钟内抓到了。**

### 补零 EDA 依赖测试

`test_pure_helpers_no_longer_marked_as_requiring_tools()` 用文本夹具直接调用
4 个函数，覆盖它们的真实语义：

* `_iter_cst_nodes`：`kind=None` 必须遍历**整棵树**（历史 bug：只返回根节点）；
  `kind` 过滤；list 入参；非节点输入
* `_parse_rtlil_dff_domains`：必须匹配 `$adff`（不只 `$dff`）；空输入
* `_parse_rtlil_derived_clocks`：`$and` 产出的门控时钟要记录
* `_safe_yosys_top`：空串返回 `""`；空白剥离；**拒绝注入串**；接受合法 SV 标识符

写最后一条时我又错了一次：我把 `dut$` 放进"必须拒绝"列表，实测才发现
**`$` 在 SystemVerilog 里是合法标识符字符**（首字符允许 `[A-Za-z_$]`）。
测试当场报错，改为接受。这类"我以为的规则"只有真跑才暴露。

修完后 zero-EDA：

```
zero-EDA Layer4: PASS  100.0% (313/313)
  10 tool-gated function(s) excluded because their EDA binary is absent:
    slang_backend.py:_run_slang(needs slang), ...
```

**注意输出里逐条列出了被排除的函数** —— 这让分母的构成透明可查，而不是一个
孤零零的"100%"。这个透明化是必要的：门禁给豁免，就必须说明豁免了什么。

## 接入 CI

加到 `test-no-eda` job（与 `check_zero_eda.py` 相邻，两者互补）：

```yaml
- name: requires_tool marker integrity (Layer 4 denominator)
  run: python scripts/check_requires_tool.py --strict
```

* `check_zero_eda.py` —— 查「测试有没有被意外跳过」
* `check_requires_tool.py` —— 查「函数有没有被意外移出分母」

两者合起来堵住「没被检查却看起来通过」的两个入口。

## 验证

- 2 个新测试（纯函数语义 + 脚本自身逻辑）
- **反伪验证**：把 `@_requires_tool("yosys")` 加回 `_safe_yosys_top` ->
  `strict exit = 1`，精确报出 `_safe_yosys_top SUSPECT`；恢复后 exit 0
- 本地 Layer 4：`PASS 323/323`
- 模拟 zero-EDA Layer 4：`PASS 313/313`（含 10 个透明列出的豁免）
- CI 8 job 全绿（含新步骤）

## 一点反思

这轮的顺序是：**先建检查器 -> 它立刻抓到 4 个旧问题 -> 修完 -> 再验证修的效果**。

对比前几轮：我通常是"写功能 -> 跑测试 -> 等 CI 红"。
先建**针对自己盲区**的检查器，能在写功能之前就暴露积累的问题。
这可能是这个仓库最值得继续投入的方向 —— 检查器的价值已经反复超过功能本身。

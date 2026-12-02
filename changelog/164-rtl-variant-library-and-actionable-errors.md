# 164 — RTL 变体库固化 + Yosys 错误消息可操作化

## 做了什么

上一轮临时造的 20 个 Verilog 变体只在探测时用了一次就丢了。这轮把它们**固化
进仓库**（`tests/fixtures/rtl_variants/`），加一个批量 smoke 测试，并接进 CI
的两个 job（主矩阵 + 零 EDA）。

固化过程中又发现一个真实缺陷：**三个工具丢弃 Yosys 的 stderr**，把「第 3 行
语法错误」压缩成一句没有信息量的 "front-end error"。

## 变体库

20 个文件、4KB，覆盖：

```
组合 / 同步复位 / 异步复位+复位同步器 / 2FF 同步器 / 危险 8bit 跨域 /
AXI4-Lite / APB / interface+modport / 参数化+generate / FSM+enum /
存储器 / 三态 / 宏+ifdef / 层次化 / package+struct / Verilog-2001 /
generate if / 门控时钟 / 格雷码跨域 / 多驱动（故意非法）
```

`README.md` 逐个说明「它想捕获什么缺陷」，并列出**已知的解析器限制**（不是
文件错误）：

- `v08_iface.sv`：slang 把「顶层模块有未连接 interface 端口」报错——那是
  top-level design unit 规则，`--top` 指定子模块即可
- `v15_func_struct.sv`：**iverilog 不支持** `package`/`struct packed`
- `v20_lint_targets.sv`：iverilog 报多驱动——**故意的**，它就是负样本

加新变体的规则也写进 README：一个变体只引入一种新形态、必须注释说明意图、
故意非法的要在名字/注释里标出来。

### 为什么固化而不是每次临时造

这条规律已经在本仓库生效三次：

| 缺陷 | 只有真实输入才能暴露 |
|---|---|
| `rst_ni` 认不出（changelog/155） | lowRISC 主流复位命名 |
| Quartus 表格排版解析不出（changelog/162） | `.fit.summary` 默认输出 |
| 死寄存器让时钟域消失（changelog/163） | 未接出的性能计数器 |

「拿真实输入去跑」目前是**临时动作**，靠人想起来。固化成回归后不再依赖记性。

## 测试：`tests/test_rtl_variants.py`

5 个测试，职责是**广度**而非深度：

1. `test_variant_library_is_intact` —— 数量、非空、含 module/interface、README 存在
2. `test_variant_library_readme_matches_directory` —— **双向**一致（README 提到
   的文件必须存在；目录里的文件必须被 README 说明）
3. `test_every_variant_through_every_rtl_tool` —— 20 变体 × 4 工具 = 80 次组合，
   断言不抛异常 / 返回 ToolResult 信封 / `ok=False` 必须有非空 error /
   `ok=True` 必须含结构性 data 键
4. `test_index_repo_handles_all_variants_together` —— 20 个变体同一目录，
   多模块文件的两个模块都要被索引
5. `test_tool_errors_are_actionable_not_opaque` —— 见下

### 为什么第 3 条是 smoke 而不是语义测试

具体的「该报什么码」由 `tests/test_eda_tools.py` 的专项用例负责（深度）。
这里只验证「结果结构健全」。职责混在一起会让失败定位变难——不知道是哪个
变体的哪个特性出问题。

### 零 EDA 下也成立

所有断言在无 yosys/slang/verilator 时同样通过：工具要么正常工作，要么返回
**结构化错误**。所以不需要 `@_requires_tool` 打桩，也不需要跳过。

实测两个环境：

```
有 yosys  : detect_cdc ok 19/20   (v15 因 struct 不被前端支持而结构化失败)
零 EDA    : detect_cdc ok  0/20    (全部结构化错误 = 合格)
```

零 EDA 那次我特意**验证了模拟真的生效**（`shutil.which('yosys') is None` 且
`detect_cdc` 确实返回 "Yosys is not installed"）——历史上踩过「替换没生效但
测试显示 PASS」的假阳性。

## 缺陷：三个工具丢弃 Yosys stderr

固化后跑 `v15_func_struct.sv`（`package` + `struct packed`），三个工具返回：

```
detect_cdc    : Yosys exited 1 (front-end error).
run_formal    : Yosys exited 1 (front-end error); see log.
run_yosys_lint: Yosys exited 1 (synthesis front-end error); see log.
```

而 Yosys 的 stderr 里其实有精确信息：

```
tests/fixtures/rtl_variants/v15_func_struct.sv:3: ERROR: syntax error, unexpected '{'
```

**丢弃它等于让调用方自己去猜**：是 RTL 写法问题？文件损坏？工具版本不匹配？
`run_formal` 甚至说 "see log" —— 而调用方拿不到 log。

这类缺陷特别隐蔽：**工具正确判定了失败**，任何断言都不会红。只能靠「消息
质量」断言来守。

### 修法：三处共用一个提取函数

`fpga_toolbox/eda/parsers.py::yosys_frontend_error_hint(stderr)`：

```python
yosys_frontend_error_hint("f.sv:3: ERROR: syntax error, unexpected '{'")
# -> " Yosys said: f.sv:3: ERROR: syntax error, unexpected '{' This usually
#     means the RTL uses a construct Yosys' Verilog front-end does not support
#     (e.g. `struct packed`, some `interface` usages, `package` imports in
#     older Yosys). Try simplifying the module or use a different tool..."
```

设计取舍写进 docstring：

- **只取第一行错误** —— 语法错误会连锁产生一串，第一行才是根因
- **路径只留 basename** —— 绝对路径回显噪音大，也不利于日志聚合
- **只有 `syntax error` 才附「写法可能不被支持」的提示** —— 其它错误（如
  找不到模块）附这个提示反而是误导

修复后：

```
detect_cdc    : ... Yosys said: v15_func_struct.sv:3: ERROR: syntax error,
                unexpected '{' This usually means ... (struct packed) ...
run_yosys_lint: (同上)
```

### 边界验证（不能把所有错误都说成 syntax error）

```
正常文件          -> ok=True，无额外消息（无噪音）
文件不存在        -> E010 "RTL file not found: /nonexistent.sv"（保留）
空文件            -> ok=True, 无诊断（空文件合法，不误报）
module not found  -> 不提 struct/interface 提示（避免误导）
```

## 反假绿（5 项注入，全部确认会红）

变体库：

```
1. 删除一个变体文件      -> "变体库被删减了？只有 19 个 .sv"
2. 清空变体文件          -> "空变体文件: v01_comb.sv"
3. 加 README 未列的变体  -> "期望 20 个变体，实际 21"
4. README 文件名写错     -> "这些变体没在 README 里说明: ['v13_macro.sv']"
```

错误消息：

```
5. 辅助函数返回空（模拟旧行为）-> "必须带行号（且只留 basename）: ''"
6. cdc 不透传 hint              -> "detect_cdc: 错误消息必须包含 Yosys 的确切
                                   原因，不能只说 'front-end error'"
```

（注入后清 `__pycache__` —— 上轮踩过陈旧字节码造成假失败。）

## 变更清单

- +`tests/fixtures/rtl_variants/`（20 个 `.sv` + `README.md`）
- +`tests/test_rtl_variants.py`（5 个测试，含错误消息质量）
- `fpga_toolbox/eda/parsers.py`：+`yosys_frontend_error_hint`
- `fpga_toolbox/eda/cdc.py` / `formal.py` / `yosys.py`：前端错误改用该函数
- `.github/workflows/ci.yml`：主矩阵 + 零 EDA 两个 job 都加变体 smoke step

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_rtl_variants.py` → ALL PASSED（零 EDA 模拟同样 PASS）
- `python tests/test_eda_tools.py` → ALL PASSED
- `python tests/test_regression.py` → ALL CHECKS PASSED
- `check_diag_coverage.py --strict` → 90/90 (100%)
- `check_zero_eda.py` → 15 个测试文件，全部 `def test_*` 已注册
- `verify_invariants.py --fast` → 5 层全 PASS

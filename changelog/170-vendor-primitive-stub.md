# 170 — 厂商原语 / 加密 IP 的端口级黑盒 Stub

## 缺陷：只报 W102 就停在那里

真实 FPGA 工程大量例化**仓库里没有定义**的模块：

* Xilinx：`MMCME2_BASE`、`xpm_fifo_sync`、`IBUFDS`、`BUFG`、`GTYE4_CHANNEL`
* Intel：`altera_pll`、`altera_syncram`、`ALTDDIO_OUT`
* 加密 IP（vendor 工具处理成空壳）
* 尚未 clone 的子模块

`resolve_deps` 对它们只做一件事：报 W102、`closure_is_complete=False`，然后停住。

实测一个例化了 MMCM 与 XPM FIFO 的顶层：

```
closure_is_complete: False
unresolved_instantiations: {'top': ['MMCME2_BASE', 'xpm_fifo_sync']}
all_files: ['top.sv']
codes: ['W102', 'W102']
```

**"知道有问题"不等于"能跑起来"。** 沙箱里 `verilator --lint-only` 直接：

```
%Error: top.sv:11:3: Cannot find file containing module: 'MMCME2_BASE'
%Error: top.sv:14:3: Cannot find file containing module: 'xpm_fifo_sync'
```

分段测试从这里开始就断了。

## 做法：从例化处反推端口

```verilog
MMCME2_BASE #(.CLKIN1_PERIOD(10.0)) u_mmcm (
  .CLKIN1(clk), .CLKOUT0(clk_100m), .LOCKED(locked));
```

生成：

```verilog
module MMCME2_BASE (CLKIN1, CLKOUT0, LOCKED);
  parameter CLKIN1_PERIOD = 0;
  input  CLKIN1;      // parent input port 'clk' feeds this port
  inout  CLKOUT0;     // connected to internal signal 'clk_100m'; direction unknown
  inout  LOCKED;
endmodule
```

### 方向推断（按可靠性排序）

| 连接目标 | 原语端口 | 理由 |
|---|---|---|
| 父模块 **input** 端口 | **input** | 外部 → 父模块 input → 原语，数据流进原语 |
| 父模块 **output** 端口 | **output** | 原语产出 → 父模块送出 |
| 常量（`1'b0`） | **input** | 常量不可能是输出目标 |
| 内部 wire（用法可判） | 按用法 | 被 assign 驱动 → input；只被消费 → output |
| 推不出 | **inout** + 告警 | 宁可 inout 也不瞎猜 |

## 三个在实现中撞到的真实缺陷

### ① 方向推理写反了

第一版把「连接到父模块 **input** 端口」判成原语 **output**：

```python
if base and base in parent_inputs:
    return "output", f"drives parent input port '{base}'", w   # ← 错
```

数据流向是「外部 → 父模块 input 端口 → 原语端口」，所以原语侧**收数据**，
是 input。实测 `MMCME2_BASE.CLKIN1` 被标成 output —— 生成的桩在 elaboration
时方向冲突。

反假绿注入这条时，测试消息直接指出：「CLKIN1 接父模块 input 端口 clk，
数据流进原语，必须是 input; got output」。

### ② 数字字面量被当成信号名

信号用法分析用 `[A-Za-z_]\w*` 扫标识符，于是 `8'h00` 扫出 `h00`：

```
{'dout': 'source', 'fifo_dout': 'sink', 'fifo_valid': 'sink', 'h00': 'sink'}
```

`h00` 是垃圾条目，还会污染方向推断。必须先剥数字字面量：

```python
_NUM_LITERAL_RE = re.compile(
    r"\b\d*'\s*[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+"
    r"|\b\d+\s*'\s*[sS]?[bBoOdDhH]?\s*[0-9a-fA-FxXzZ_?]+")
```

### ③ `inout` 比例 92%，桩几乎没有信息量

只靠「父模块端口方向」判定时，绝大多数内部 wire 推不出方向：

```
总端口 12, inout 11 (92%)
```

加了「信号用法反推」后降到 **50%**：

* 信号被 `assign` 左侧 / `always` 目标驱动 → 它有驱动源 → 原语 **input**
* 信号只出现在 `assign` 右侧 / 条件 / 敏感列表 → 原语 **output**

这里又踩了两个小坑：

* `always_ff @(posedge clk) q <= d;` 里的 **`d` 完全没被记录** —— 第一版只
  收了赋值目标的左侧，右侧（数据来源）漏了。而 `d` 正是"数据流进本模块"的
  关键证据。
* `always_comb begin y = a & b; end` 里 `=` 前面是 `begin` 不是语句边界，
  正则匹配不到。加上 `begin`/`end` 边界才修好。

## 诚实性约束（三条硬要求）

桩**不是真实行为**：输出是 0/X。所以：

1. **每个桩文件带显眼 banner**

   ```
   // AUTO-GENERATED STUB — NOT A REAL IMPLEMENTATION
   // ... Its behavior is EMPTY: outputs will be undriven ...
   // Do NOT use it to validate functional correctness.
   ```

2. **`stubbed_modules` 明确列出桩化了哪些模块**（调用方必须知道）

3. **默认不生成**（`stub_unresolved=False`）

   静默生成会让「编译通过」掩盖「功能缺失」—— 这类假通过正是本仓库一路在
   防的。反假绿注入「默认开启」时测试消息：

   > 默认不该生成桩（会让「编译通过」掩盖「功能缺失」）

另外：**桩化之后 W102 仍然要报**，「有桩」不等于「问题消失」。
`closure_is_complete` 也仍然是 `False` —— 桩让设计能编译，但"这个模块在
仓库里不存在"这个事实必须继续可见。

## 端到端验证

不只断言生成了文件，还**真的编译**：

```
无 stub:  verilator --lint-only top.sv
          %Error: Cannot find file containing module: 'MMCME2_BASE'  (4 个错误)

有 stub:  verilator --lint-only top.sv .fpga_toolbox_stubs/*.sv
          (exit=0，无错误)
```

桩真的让设计通过了 elaboration。

## 反假绿（3 项注入，全部确认会红）

```
1. 方向推理反了（input<->output）
   -> "CLKIN1 接父模块 input 端口 clk，数据流进原语，必须是 input; got output"
2. 默认开启桩（破坏 opt-in）
   -> "默认不该生成桩（会让「编译通过」掩盖「功能缺失」）"
3. 桩不进 all_files
   -> "桩 .fpga_toolbox_stubs/MMCME2_BASE_stub.sv 必须出现在 all_files 里"
```

## 变更清单

- +`fpga_toolbox/vendor_stub.py`
  - `infer_stubs()`：从例化处反推端口
  - `infer_signal_usage()`：信号用法分析（source/sink）
  - `render_stub_files()`：渲染成可编译空壳
  - `_bash_path` 同源的路径/字面量卫生（剥数字字面量、去注释字符串）
- `fpga_toolbox/repo_indexer.py`
  - `tool_resolve_deps` +`stub_unresolved` / `stub_dir`
  - 输出 +`stubbed_modules` / `stub_files` / `stub_warnings`
  - `all_files` 含桩路径（调用方按它拷贝沙箱）
- `fpga_toolbox/registry.py`：schema 补 2 个参数
- +`tests/test_vendor_stub.py`（5 个测试）

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_vendor_stub.py` → ALL PASSED
- `test_repo_and_sandbox_coverage` / `test_project_context` /
  `test_regression` / `test_tooling_coverage` → 全 PASS
- `verify_invariants.py --fast` → 5 层全 PASS
- 端到端：生成的桩让 `verilator --lint-only` 从 4 个错误变成 0 错误

## 限制（写清楚而不是假装没有）

- 只处理**具名端口连接**（`.port(sig)`）。位置连接与 `.*` 无法可靠推断方向
- 参数只保留名字（不解析真实语义）
- 不能用于需要**功能正确性**的测试 —— 只能让其余部分编译/跑通
- 实时原语（PLL、GT）的锁定时序在桩里完全不存在

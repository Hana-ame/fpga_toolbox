# CI 真实失败（第二次同类）：P2-3 的辅助函数在 zero-EDA job 打红 Layer 4

## 现象

`d057dc9` push 后，9 个 job 里 **6 个 test job 全红**：

```
[FAIL] Layer 4: 100% Function Coverage Floor: Coverage 305/307;
uncovered: cdc.py:_parse_rtlil_ff_widths, cdc.py:_analyze_multibit_bus
```

zero-EDA job 是 `298/300`，同样这两个函数。

`lint`、`build distributions` 通过。

## 根因：**完全重复 changelog/147 的错误**

| | changelog/147（上一轮） | 本次 |
|---|---|---|
| 未覆盖的函数 | `cex.py:parse_counterexample_vcd` 等 8 个 | `cdc.py:_parse_rtlil_ff_widths`, `_analyze_multibit_bus` |
| 函数性质 | **纯文本 VCD 解析**，不碰 yosys | **纯文本 RTLIL 解析**，不碰 yosys |
| 测试怎么写的 | 整个测试挂在 `shutil.which("yosys")` 上 | 同样 |

被覆盖的两个函数签名是：

```python
_parse_rtlil_ff_widths(rtlil_text: str) -> Dict[str, Dict[str, Any]]
_analyze_multibit_bus(ff_widths: Dict, domain: Dict, crossings: List) -> List
```

**输入是字符串和字典，压根不碰外部工具。** 我却把测试写成「先用 yosys 生成
RTLIL，再断言结果」，于是 zero-EDA job 里测试提前 return，两个函数一行没跑到。

## 为什么上一轮的「防御措施」没拦住

上一轮（147）我加了一条测试断言：

```python
src = (ROOT / "fpga_toolbox" / "eda" / "vendor_qor.py").read_text()
for banned in ("import subprocess", "shutil.which", "os.system"):
    assert banned not in src
```

它只检查**新模块源码**不含外部工具调用，**没有检查「这个模块的测试是否真的
不依赖外部工具」**。这次新增的是 `cdc.py`（老模块，源码里本来就有
`shutil.which("yosys")` 用于入口检查），那条断言既没覆盖它，也不该覆盖它。

真正的规则应该是：

> **被测函数依赖什么，测试就只需要提供什么。**
> RTLIL 文本是字符串，不需要 yosys 来生成它 —— 从实测输出里复制一段即可。

## 更重要的一点：本地 Layer 4 预检**没能提前发现**

我 push 前确实跑了 `_check_layer4_function_coverage()`，结果是
`PASS 315/315`。但**本地装了 yosys**，所以功能测试真跑了，两个函数被覆盖到；
CI 的 zero-EDA job 才会暴露。

所以「push 前本地预检 Layer 4」这个做法**不足以**防止这类失败。正确做法是
**模拟 zero-EDA 环境**跑一次：

```bash
python3 - <<'PY'
import shutil
_real = shutil.which
def fake(cmd, *a, **k):
    if cmd in ("yosys","verilator","slang","iverilog","vcs","dc_shell","pt_shell"):
        return None
    return _real(cmd, *a, **k)
shutil.which = fake
sys.path.insert(0, 'tests')
import test_eda_tools as t
t.test_cdc_multibit_helpers_without_yosys()   # 必须真跑，不能 skip
PY
```

这次我就是用这个办法验证修复的：新测试在隐藏 yosys 后**确实执行了**
（没有打印 skip），而功能测试正确跳过。

## 修法

新增 `test_cdc_multibit_helpers_without_yosys()`，用**真实 Yosys 0.33 输出
片段**（从实测 `indivbit.sv` 复制，保留 `parameter \WIDTH 1` 与
`connect \D \src [0]` 位选）直接喂两个辅助函数：

* `_parse_rtlil_ff_widths`：断言位宽与位选都被正确提取
  （`d_bit==0`/`1`、向量整体时 `d_bit is None`、位选从 D 名里剥掉）
* `_analyze_multibit_bus`：断言逐 bit 被检出（2 bit -> 1 条总线、`safe=False`、
  note 里要提到 gray code 等替代方案），以及 **4 个反证**
  （向量整体不报 / 单 bit 不报 / 不同目标时钟不报）

## 结果

```
Layer4: PASS
100.0% function coverage (315/315 functions across 67 modules)
```

## 教训（写给下一次的自己）

1. **同一个错误连犯两次，说明我没把它变成机制。** 上一轮只加了「零依赖断言」，
   但那只是检查一个模块的源码；真正该检查的是**测试的策略**。这次的修法是
   直接把纯函数独立测掉，而不是加更多断言。
2. **本地 PASS ≠ CI PASS，不只是因为 `--fast` 跳过 Layer 4**（147 的教训），
   还因为**本地环境比 CI 更全**（装了 yosys）。zero-EDA job 是 CI 特有的
   约束，本地必须主动模拟才能提前发现。
3. 写任何依赖外部命令的测试前，先问：**我要测的那个函数，真的需要这个命令吗？**
   如果只需要它的**输出格式**，那就把一段真实输出当夹具。

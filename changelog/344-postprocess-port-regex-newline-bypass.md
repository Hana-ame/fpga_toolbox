# 344 · postprocess 端口名正则 $→\Z 换行绕过修复

## 背景

审计续轮发现 `emitters/postprocess.py` 的 `add_extra_clocks` 端口名正则用
`$` 而非 `\Z`：`clk\n` 能通过校验，随后注入的 `logic clk\n = 0;` 把声明
劈成两行，后半行（`= 0;`）成为独立语句 —— 与审计 P0-4 同型的换行绕过。

## 实测复现

- 旧正则 `^[A-Za-z_][A-Za-z0-9_$]*$` 对 `clk\n` → **放行**（Python 的 $
  也匹配「末尾换行符之前」的位置）；
- `add_extra_clocks(tb, [("clk\n", 5.0)], [], rst="rst_n")` 会把
  `  logic clk\n = 0;` 写进 TB，声明劈行。

## 修法

两处（时钟端口 + 复位端口）统一改 `\Z`：
```python
if not re.match(r"[A-Za-z_][A-Za-z0-9_$]*\Z", _name):
```

## 验证

- `clk` 正常放行；`clk\n` / `bad name` / `a b` 全部被拒（跳过并返回诊断）；
- ruff 全过、test_cocotb_harness + test_multi_clock_domains 全 PASS。
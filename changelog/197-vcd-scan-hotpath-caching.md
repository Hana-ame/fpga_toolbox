# 183 — 大 VCD 扫描热点缓存（2.4 倍加速）

**审计最后一项未做的瓶颈：波形诊断性能。**

## 审计原文

> `waveform_diag.py` 用纯 Python 扫描明文 VCD（FST 需先经 `fst2vcd` 展开），
> 大项目跑数万拍后波形体积可达数百 MB 到数 GB，容易成为耗时和内存瓶颈。

## 先量化，不猜

构造 71.3 MB / 60 信号 / 180 万条值变化行的 VCD 实测：

| 指标 | 值 |
|---|---|
| `_scan` 耗时 | **7.05s** |
| 峰值 RSS | 399 MB |

profile（`sort_stats('tottime')`）直接指出热点：

```
ncalls     tottime  function
1800057    5.483    waveform_scan.py:37(_is_reset_name)
34201084   4.926    {method 'endswith' of 'str' objects}
1800057    0.659    waveform_scan.py:26(_is_unknown)
```

**`_is_reset_name` 被调用 180 万次**（每条值变化行一次），内部 3420 万次
`str.endswith`，累计 5.5s —— 占总耗时 26%。而它的输入（信号名）只有 60 个。

## 两处缓存

### 1. `_RESET_NAME_CACHE`：信号名 → active_low

判据本身是**纯函数**（输入字符串，输出只依赖两张常量元组），所以缓存无失效
问题。每个名字只算一次。

### 2. `_HS_KIND_CACHE`：层次全名 → 是否握手/控制类

第二热点：`base.endswith(("VALID","READY","PSEL","PENABLE","PREADY","HTRANS",
"HREADY","HSEL","HWRITE"))` 也是每行都算。同样按名字缓存。

顺带把 `raw.strip()` 改成 `raw.rstrip()`：VCD 行前导空白只在极少见的格式化
输出里出现，而 `strip` 会无条件从两侧扫描。

### 结果

| 版本 | 耗时 |
|---|---|
| 基线 | 7.05s |
| `rstrip` | 6.83s |
| + `_RESET_NAME_CACHE` | 3.05s |
| + `_HS_KIND_CACHE` | **2.93s** |

**2.4 倍加速**，结果逐字段一致（`toggles` / `signals` / `prev_value` /
`max_time_seen` 全等）。

## 关于 399 MB 内存：查清了，不是泄漏

一开始我怀疑是 `value_history`（每个信号的全量 `(t, value)` 序列）或
`transitions`（每次握手变化）。实测用 tracemalloc 追：

```
transitions keys: 0 | 总条数: 0
htrans keys: 0
first_x: 0
value_history keys: 0
```

**全部为空** —— 这些容器本来就是按需累积的（`value_history` 只在
`track_signals` 指定时填）。399 MB 是逐行读取 71MB 文件时的**临时对象峰值**，
Python 的 allocator 会保留 arena 不立即归还 OS，所以 RSS 看着高，但
tracemalloc 显示实际持有量接近 0。**没有泄漏，只有速度问题。**

顺带补了一处**以防未来**的内存上限：`_MAX_TRANSITIONS_PER_SIGNAL = 1_000_000`。
超过上限时不再追加，并把信号名记进 `transitions_truncated` 透传。

## 为什么截断必须如实报告

死锁判据（`_find_apb_deadlocks` / `_find_handshake_deadlocks`）只看"相邻两
次握手的时间间隔"，不需要全部历史。但截断会丢掉**末尾**的变迁，而"跑到最后
才死锁"恰恰是最典型的情况 —— 静默截断会让它漏报，用户看到
"no deadlock found" 却不知道判据其实没跑完。

**假阴性比报错更危险**，所以 `transitions_truncated` 必须透传给调用方，
让它自己决定是否加大 `max_time` 分段重扫。

## 新增测试（3 条）

| # | 守住的不变量 |
|---|---|
| 1 | 缓存不改变判定语义（8 个 active-low / 6 个 active-high / 6 个非复位逐条核对）+ 缓存幂等 |
| 2 | 同一 VCD 扫两遍结果完全一致（缓存不跨调用污染） |
| 3 | 变迁超上限时 `transitions_truncated` 必须报告，不能静默 |

第 2 条尤其重要：缓存在**模块级 dict** 里跨调用存活。若缓存键设计有误
（例如只按 basename 缓存而不同 scope 下同名信号语义不同），第二次扫描就会
拿到错结果 —— 这类 bug 只在"连续诊断两个波形"时才暴露。

## 能力边界

优化只针对**解析热点**。若 VCD 达数 GB，纯 Python 逐行仍会慢 —— 那是
fst2vcd / C 扩展的领域，不在本次范围。本次把"数十 MB 级"从 7s 降到 3s，
让常规分段的诊断不再是瓶颈。

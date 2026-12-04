# 211 · "只驱动不比对"的回放 + 未知算子静默返回空列表

## 来源：继续推广"退化输入"审查

210 把"什么输入会让工具看起来成功但实际什么都没做"系统化，只修了
`index_repo`。这轮把同样的问法用到另外两个工具上，又抓到 2 个同类缺陷。

## 缺陷 1：`trace_replay` 没有输出时只驱动不比对，却零诊断

`trace_replay` 已有 `W117` 告警"没有 INPUT 信号"（激励为空，无法重现场景）。
但**没有对称地检查"没有 OUTPUT"**：

```
trace_replay(waveform, rtl_file, inputs=['din'], outputs=[])
->  ok=True,  written_files=['t.json','d.sv'],  diagnostics=[]
```

生成的驱动文件里**一个输出信号都不出现**（实测 grep `dout` 无命中）。

回放的价值 = 灌入录到的激励 **+ 比对 DUT 输出是否一致**。没有输出就没有
比对 —— 跑完 `errs=0` 不能说明任何数据变换正确性。这是一种"看起来成功的
回放"，而本工具的口径一直是让调用方分得清"验证了什么 / 没验证什么"。

修法：加对称告警 `W117 path=trace.outputs`：

> no OUTPUT signals matched; the replay driver will drive stimulus but perform
> NO comparison. A passing run then proves nothing about data transformation.

"无输入"与"无输出"缺一不可，所以必须**对称**检查 —— 只查一边是这类缺陷的
典型形态（第一版就只查了 inputs）。

## 缺陷 2：`suggest_mutations` 未知算子名静默返回空列表

```python
allowed = set(ops) if ops else None
```

空列表的处理是**对的**（空 = 不过滤，与 `None` 等价）。但传拼错/不存在的
算子名时，过滤结果为空 → 返回 `ok=True` + `mutations=[]` + **零诊断**：

```
suggest_mutations(rtl, ops=['nosuchop'])
->  ok=True,  mutations=[],  by_op={},  zero diagnostics
```

调用方（尤其 LLM 从文档抄了个近似名，比如把 `eq_neq` 记成 `arith`）会以为
"这个 RTL 没有可变异点"，而实际是参数写错了。

与 210 的 `index_repo` 空索引是同一形态。区别是这里**能提前校验**（schema
里已写明 8 个合法算子名），所以不该把错误留到下一步让人猜。

修法：比对 `_MUTATION_OPS` 的合法 id，未知的显式拒绝并列出合法值：

```
Unknown mutation op(s): ['arith']. Known ops: ['and_or', 'bitand_bitor',
'bitor_bitand', 'eq_neq', 'gt_ge', 'lt_le', 'neq_eq', 'or_and']. Refusing to
return an empty mutation list, which would look like 'this RTL has nothing to
mutate' instead of 'you passed a wrong op name'.
```

## 验证

| 输入 | 修前 | 修后 |
|---|---|---|
| `outputs=[]` | ok + 零诊断 + 驱动无输出 | ok + `W117 trace.outputs` |
| 有输入有输出 | ok | ok（**无**该告警，防误报） |
| `ops=[]` | ok + 5 条变异 | 不变（空 = 不过滤） |
| `ops=None` | ok + 5 条变异 | 不变 |
| `ops=['nosuchop']` | ok + **0 条 + 零诊断** | **拒绝** + 列出合法值 |
| `ops=['eq_neq']` | ok + 变异 | 不变 |

## 新增测试

* `test_trace_replay.py::test_w117_fires_when_no_output_signals_match` ——
  断言 `W117 path=trace.outputs` 出现、消息含 "no comparison"，且
  **有输入有输出时不得误报**。
* `test_eda_tools.py::test_suggest_mutations_rejects_unknown_op_names` ——
  未知算子拒绝且列出合法值；`ops=[]` 仍等价于不传；合法算子仍能出变异。

两处都做了注入验证（删告警 / 删校验），确认变红后复原变绿。

## 写测试时又踩了一个"想当然"

`suggest_mutations` 的变异记录只有 `id/file/old/new/desc` **五个字段，
没有 `op`** —— 算子名嵌在 `desc` 的 `[eq_neq] ...` 前缀里。我第一版断言写了
`m.get("op") == "eq_neq"`，直接 AttributeError/AssertionError。

教训很小但通用：**断言字段前先打印一条真实记录**，别按"应该长这样"写。
这类错误在断言里尤其危险 —— 它会以"测试失败"的形式出现，而问题在测试自己。

## 沉淀：对称性检查清单

缺陷 1 值得单独提炼一条：

> 当一个工具对"缺少 A"告警时，问一句**"缺少 B 呢"**。

本轮的 A/B 是输入/输出；同类还有：
* 有 compare 无 golden model；
* 有驱动无监视；
* 有 expect 无 actual。

只检查一半是这类缺陷最常见的形态 —— 因为"写第一条告警的人"通常只想着自己
刚遇到的那个方向，而对称的那一半要等真实场景撞上来。

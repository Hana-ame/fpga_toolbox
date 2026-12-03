# 198 — 切面回放的两个修复：`fscanf` 换行转义 + `module` 字段被覆盖成空

**本轮对 trace_replay 做端到端实证时发现的两个真实缺陷。**

## 背景：我做了一次完整的真实工程端到端验证

搭了一个三层依赖的真实工程（`top_seg` → `mid_pipe` → `leaf_fifo`，带兄弟
`inc/`、package、filelist 宏、APB + 2×AXIS + 自定义 handshake + ctrl 控制口），
把整条流水线跑了一遍：

```
index_repo(filelist)    -> 3 模块、unresolved 为空
extract_interfaces      -> 3 标准接口 + 2 通用接口、20 条时钟域映射
resolve_deps            -> 闭包 3 层、complete=True
emit_harness            -> 5 接口、未建模端口 []
  真跑               -> HARNESS_DONE checks=2 errs=0
  事务解析            -> 36 条覆盖全部 5 个接口
trace_replay            -> 10 拍、反压注入、TRACE_REPLAY_DONE
```

`emit_harness` 这条链路完全成立。但 `trace_replay` 的实证暴露了两个缺陷。

## 缺陷一：`$fscanf` 格式串里的换行没转义

生成的驱动代码：

```systemverilog
_vec_rc = $fscanf(_vec_fd, "%b %b %b %b %b %b %b %b
", _v_paddr, ...);
```

**SV 字符串字面量被真实换行截断**。编译报：

```
replay.sv:106: error: Missing closing quote for string.
replay.sv:108: syntax error
```

根因在 Python 侧：

```python
L.append(f'{_ind}_vec_rc = $fscanf(_vec_fd, "{_fmt}\n", {_vars});')
#                                                ^^^^ f-string 里的 \n 是真实换行
```

f-string 表达式里的 `\n` 会被解释成换行符，而这里需要的是**两个字符**
（反斜杠 + n）出现在生成的 SV 源码里。修法：Python 源码写 `\\\\n`（四个
反斜杠），生成物里恰好是 `\n`。

这类"生成器里的转义"缺陷有个共同特征：**静态读代码看不出来**，因为源码里
`\n` 长得完全正常，只有把生成物喂给编译器才会暴露。

## 缺陷二：`trace.json` 的 `module` 字段被覆盖成空串

`infer_ports_and_module()` 已经从 RTL 拿到真实模块名（那是修
`Unknown module type: dut` 的关键），但紧接着一行：

```python
rec["module"] = module_name or ""     # ← 调用方没传 module_name 时写回空串
```

把推断结果**覆盖**了。实测不传 `module_name` 时 trace 里 `module: ""`，
尽管驱动生成时用的是正确的推断值 —— 同一份数据在两条路径上不一致。

下游影响：`module` 字段为空时，任何按 trace 反查 DUT 类型的消费者都拿不到
信息（"这个 trace 属于哪个模块"无从确定）。

修法：`rec["module"] = _resolved_module or module_name or ""`。
修后 `module: 'top_seg'` ✓。

## 顺带确认：回放比对失败是**边界**不是 bug

我跑 `compare_replay_observed` 时得到 `mismatch_count=24`。查证后确认
**这是预期行为**，不是缺陷：

我的测试 DUT `tb_wave` 只跑了 8 拍就 `$finish`，而 replay 驱动按录制的
10 拍推进；更关键的是**录制窗口内的初始条件**（`presetn` 释放时刻、各
`*_tvalid` 的相位）在独立沙箱里无法自动复现 —— 回放只能保证"输入序列一致"，
不保证"环境一致"。

这是切面回放的**固有边界**，但工具此前没有任何提示，用户拿到
`mismatch_count=24` 会误以为"DUT 行为变了"。所以补文档说明：

> 回放比对要求录制窗口**完整覆盖**一个可复现的场景（复位已释放、所有输入
> 都有确定初值）。若录制被 `$finish` 截断或初始条件依赖外部状态，比对会
> 出现大量 `expected` vs `actual` 不适合的项 —— 那不是 DUT 退化。

## 实证

```
$ iverilog -g2012 -I inc -DFAST_MODE -o rp.vvp rp2.sv rtl/*.sv pkg/types_pkg.sv
$ vvp rp.vvp
TRACE_OBSERVED {"edge":9,"sig":"pready","val":"0"}
TRACE_OBSERVED {"edge":9,"sig":"s0_tready","val":"1"}
TRACE_OBSERVED {"edge":9,"sig":"s1_tready","val":"1"}
TRACE_REPLAY_DONE edges=10
```

反压注入生效（`backpressure_signal=s1_tvalid`），观测导出可用，
`TRACE_REPLAY_DONE` 正常收尾。

## 本轮结论

审计第四部分的 P0–P3 路线图（changelog 184–196）已全部落地并通过 CI。
本次端到端实证额外发现并修复了 2 个 trace_replay 缺陷（198）。

`emit_harness` 链路是**当前最强的一环**：真实三层工程、5 个接口、零悬空、
filelist 宏与兄弟 `inc/` 全部正确进编译行、36 条事务覆盖所有接口。
`trace_replay` 链路可用，但边界比 harness 多（初始条件依赖、录制窗口完整性）。

# 212 · 未知参数覆盖被原样写进例化，导致生成的 harness 编译失败

## 来源：把"退化输入"审查用到字典参数

210/211 查的是列表参数（空索引、空 keys、未知算子名）。这轮查**字典参数**
`param_overrides`：它能退化成什么样？

## 缺陷：未声明的参数名被原样流传到 `#(...)`

```python
emit_harness(rtl_file=dut, param_overrides={"NOSUCHPARAM": 8})
```

旧行为把名字原样抄进生成物：

```verilog
combo #(
    .NOSUCHPARAM(8)
) dut (...);
```

iverilog 报：

```
tb_dut_harness.sv:37: error: parameter `NOSUCHPARAM` not found in `tb_dut_harness.dut`.
2 error(s) during elaboration.
```

**错误指向生成的文件，根因却是调用参数** —— 这正是本项目反复修过的同一类
"错误信息指向别处"（changelog 140/171/204）。而且 `applied_param_overrides`
回显里也写着 `NOSUCHPARAM: 8`，等于**工具自己也认为它生效了**。

## 修法：两层都要改

修在中间层不够，因为数据流是"extract 算 → emit 用"：

1. **`_apply_param_overrides`**：只接受模块**声明过**的参数。未声明的在
   **写入之前**跳过（不是写完之后 `continue` —— 第一版就是这个顺序错误，
   `continue` 成了空操作，覆盖照样写进去了），并把名单通过保留键
   `_unknown_param_overrides_` 回执。
2. **`emit_harness`**：改用 `applied_param_overrides`（已过滤）而不是调用方
   原始 `param_overrides`，并发 `W120` 说明哪些没被应用、模块到底声明了哪些。

第二条同样重要：只修 filter 而不修 emit，生成物**照样**含未知参数
（实测确认，注入验证 B 覆盖这一点）。

## 验证

| 场景 | 修前 | 修后 |
|---|---|---|
| 只传未知参数 | 生成物含 `.NOSUCH(8)`，编译失败 | 生成物无它，`W120` 说明未应用 |
| 合法 + 未知混传 | 两者都进例化 | 只进合法的，`W120` 列出未知 |
| 只传合法参数 | 正常 | 不变（`64-bit din` + `#(.CH(4))` + 仿真 exit 0） |

## 新增测试（`tests/test_param_and_domain.py`）

`test_unknown_param_override_is_not_emitted_into_the_instantiation`：
分两层断言 —— extract 层未知名被剔除且保留键回执、合法名生效且位宽正确；
emit 层生成物不含未知名、合法参数仍进 `#(...)`、且有 `W120` 告知。

两次注入验证：

* 去掉 `_apply_param_overrides` 的过滤 → `unknown param leaked into applied`；
* 让 `emit_harness` 用回原始 `param_overrides` → `unknown param name leaked
  into the instantiation: ['    .BOGUS(1)']`。

## 一个值得记的排查插曲

修完后跑合法参数的那个 fixture，出现 `HARNESS_DONE module=leaf checks=0`，
我第一反应是"208 的漏计又回来了"。查下来这个 DUT 只有一个
`partial_handshake`（只有 valid 或只有 ready，握不了手），**本来就不该驱动
任何接口**，`checks=0` 是正确的。

这条说明 208 的修复引入了新的阅读负担：`checks=0` 现在有两义 ——
"漏计"与"确实没驱动任何接口"。区别在于后者会**同时**出现在
`interfaces` 里且 `drive=None`/`kind=partial`。要不要为后者也加一句说明，
值得下轮评估（当前 `unmodeled_ports` / W120 已能间接看出来）。

## 沉淀：字典参数的退化形态

列表参数的退化是"空/不存在"，字典参数多一种：

1. 键**不是该对象接受的键**（本条的未知参数名）；
2. 值为空/None；
3. 全部键都无效 → 等价于没传，但**调用方以为传了**。

第 3 点与 210 的"空索引"同构。通用判据：**参数被接受 ≠ 参数被应用**，
两者都要能核对 —— 所以 `applied_param_overrides` 这类"回执字段"不是装饰，
它是唯一能反证"我以为生效了"的东西。

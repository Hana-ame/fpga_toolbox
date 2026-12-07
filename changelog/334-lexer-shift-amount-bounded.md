# 334 · lexer 移位量设上限 64，防天量整数分配 DoS（P1）

## 来源：外部代码审查 P1-3（已复现）

外部审查 P1-3：`eval_int_expr` 里 `operator.lshift` / `operator.rshift` 的移位量
没有上界，可被超大移位量造成内存 DoS。

## 复现

`eval_int_expr("1 << ADDR_W", {"ADDR_W": 2**31})` 真的分配出一个 **268MB** 的
整数（实测单次调用峰值 RSS 287MB）；`2**60` 的移位量会要求 ~128PB、直接卡死。

## 根因

与已修的 `_bounded_pow`（`**` 指数上限 64）完全同类，但移位量当时没被一起限。
更关键：这个分配发生在 `_ev` 的 `except Exception: return None` **保护之内**，
`ValueError` 还没机会抛出、进程就已经膨胀/挂住了 —— fail-soft 兜不住。

## 修法

新增 `_bounded_shift`，移位量限定 `0 <= b <= 64`，超出抛 `ValueError` → 外层
fail-soft 返回 `None`。用两个 lambda 分别绑定 `<<` / `>>` 方向：

```python
ast.LShift: lambda a, b: _bounded_shift(a, b, _op=operator.lshift),
ast.RShift: lambda a, b: _bounded_shift(a, b, _op=operator.rshift),
```

> 单个 helper 无法假定方向：首次实现把两个 op 都指到同一个 `_bounded_shift`，
> `8 >> 2` 被算成 `8 << 2 == 32` —— 被回归测试当场抓住后才改成按方向绑定。

上限 64 与 `validator.py` 的 `min(addr_w, 64)`、`_bounded_pow` 的指数上限一致。

## 验证

- `1 << ADDR_W`（`2**31` / `2**60`）、`1 >> ADDR_W`（`2**40`）全部 fail-soft
  `None`，耗时 ~0ms；峰值 RSS **287MB → 14MB**。
- 边界：移位量 64 合法（`1<<64 == 2**64`），65 拒绝。
- 方向：`8>>2 == 2`、`1<<4 == 16`；正常参数化移位 `1<<ADDR_W(32) == 2**32` 不受影响。

永久回归：`tests/test_sv_parser_coverage.py::test_eval_int_expr_shift_amount_is_bounded`。

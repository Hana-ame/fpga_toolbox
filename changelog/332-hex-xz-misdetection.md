# 332 · harness_compare 合法十六进制不再误判为含 X/Z（P1）

## 来源：外部代码审查 P1-1（已复现）

外部审查 P1-1：`compare_transactions` 将合法 `0x...` 十六进制数据误判为含
X/Z。实测 `compare_transactions([{"data": "0x1234"}], [{"data": "0x1234"}])`
返回 `ok: False`（误报载荷含 x/z）。

## 根因

`_x_idx` 检测未知态时用 `.find("x") >= 0`，会命中 `0x1234` 前缀里的 `x`。
而 `_norm()` 在 L126 明文**支持** `0x...` 十六进制 —— 两处口径不一致。

## 修法

新增 `_has_xz()` 辅助，剥离合法 `0x`/`0X` 前缀后再判定 x/z：

```python
def _has_xz(s: str) -> bool:
    s = s.strip().lower()
    if re.fullmatch(r"(0[xX])?[0-9a-fA-F]+", s):
        return False          # 合法十六进制，非未知态
    return "x" in s or "z" in s
```

只对**不匹配** `^(0[xX])?[0-9a-fA-F]+$` 的字符串做 X/Z 判定 —— 与 `_norm()`
的十六进制支持口径一致。

## 验证

| 检查 | 结果 |
|---|---|
| 合法 `0x1234` 两边相同 | `ok=True`（不再误报）|
| 真 X 载荷 `xxxx` | `ok=False`（仍拒绝）|
| 真 Z 载荷 `1z34` | `ok=False`（仍拒绝）|
| test_multi_port_harness / test_security_coverage | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47851452548`）| **`conclusion=success`**，8/8 job 全过 |

**判别力保留**：真含 X/Z 的载荷仍被正确拒绝，只是不再把合法十六进制误判。

## 沉淀

1. **同一个值的两种处理口径必须一致。** `_norm()` 支持 `0x...`，但 `_x_idx`
   检测没剥离前缀 —— 两处对同一个值的理解不同就会产生误判。改一处时要检查
   同一数据的其它处理点。
2. **字符串包含检测（`.find`/`in`）对前缀敏感。** 检测"含 x/z"时，`0x` 前缀
   里的 x 会误命中。先剥离已知合法前缀，再做包含判定。
3. **正则锚定（`fullmatch` + `$`）比包含检测可靠。** `_has_xz` 用
   `re.fullmatch(r"(0[xX])?[0-9a-fA-F]+")` 先排除合法十六进制，比
   `.find("x")` 精确。

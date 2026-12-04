# 214 · 修报告矛盾时要**逐条**核对，别只改被抓到的那一句

## 来源：接着修"报告自相矛盾"

213 修了 `verifies` 里一句与 `checks=0` 矛盾的话：

> each bus/generic interface receives structural stimulus

修完把报告完整打出来看，发现**同一份报告里还有第二句空话**：

> every successful transfer is recorded as a HARNESS_TXN JSON line

零驱动的 DUT 不可能有成功握手，实跑确认 `HARNESS_TXN` 行数 = 0。

## 这就是本条的教训

> 修"报告自相矛盾"时，要**逐条**核对整个列表，只改被抓到的那一句，
> 剩下的照样在说谎。

213 的测试只断言了"不得含 receives structural stimulus + 必须含 NOTHING was
driven"，所以第二句空话完全躲过了测试。这类"修一条漏一条"的模式在真实缺陷
里很常见 —— 因为**报告是并列陈述的集合**，而人的注意力被第一个矛盾吸引住。

## 修法

第二条也条件化：

| `driven_iface_count` | 关于事务记录的陈述 |
|---|---|
| ≥ 1 | every successful transfer is recorded as a HARNESS_TXN JSON line (parse with …) |
| 0 | **NO transaction is recorded either** (nothing was driven, so no handshake can succeed) - do not expect HARNESS_TXN lines |

用词刻意选 "either"，与上一条 "NOTHING was driven" 呼应，让读者一眼看出这是
同一件事的两个后果，而不是两条独立声明。

## 测试补强

213 的测试只覆盖了"激励"那句。这次把断言改成**遍历 `verifies` 里所有提到
事务记录的条目**：

```python
txn_claims = [v for v in verifies if "TXN" in v]
assert txn_claims, "verifies should mention transaction recording at all"
assert not any("every successful transfer is recorded" in v for v in txn_claims)
assert any("NO transaction is recorded" in v for v in txn_claims)
```

关键是**正反两面都断言**：只断言"不得含旧措辞"的话，把这条整个删掉也能过。

反假通过：把 TXN 那句改回无条件 → 立即红
`with zero drivers there can be no successful transfer, so claiming records is a lie: [...]`。

## 现在的完整对照

零驱动 DUT（只有 `partial_handshake`）的 `verifies`：

1. every DUT port is connected (zero dangling)            ← 真（零悬空自检保证）
2. all clock domains toggle (never tied off)              ← 真（时钟照常翻转）
3. **NOTHING was driven** … checks=0                     ← 条件化（213）
4. no multi-driver conflict (DUT outputs are read)       ← 真
5. **NO transaction is recorded either** …               ← 条件化（本条）

对照 `does_not_verify` / `unmodeled_ports` / `driven_iface_count`，整份报告
现在没有互相矛盾的陈述。

## 沉淀：并列陈述的审查方法

一个报告/清单类的返回体，审查方式与单值字段不同：

* 单值字段 → 问"这个值可能来自两种原因吗"（213 的 `checks=0`）；
* **并列列表** → 问"列表里每一条在**最坏输入**下还成立吗"。

最坏输入 = 使功能退化的那个输入（零驱动、零文件、零操作）。把报告在**退化
输入**下完整打印一遍，逐条读 —— 这比逐个字段想快得多，而且能发现"字段之间
互相矛盾"这类单看字段看不出问题的情况。

本条与 210/211/212 是同一个方法的延伸：那些查的是"字段值退化"，这条查的是
"**列表叙述**退化"。

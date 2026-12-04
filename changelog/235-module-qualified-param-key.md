# 235 · `index_repo` 的模块限定参数键不被 `extract_interfaces` 接受

## 来源：审计二.3「实例参数传播」的接线缺口

审计原文：

> 同一子模块在不同父模块里可能以不同参数（DATA_W、CH_NUM）例化；
> 目前 extract_interfaces 只看模块声明的默认参数，不结合父级例化覆盖值。

## 现状核对：数据层早已修好，缺的是接线

实测确认 `index_repo` **已经输出** `instantiation_params`：

```json
"top": {
  "instantiated_modules": ["sub"],
  "instantiation_params": {
    "sub": [{"instance": "u_sub", "params": {"DW": 32, "CH": 4}}]
  }
}
```

而 `_apply_param_overrides` 也确实存在（注释里明确写着"e.g. from
instantiation_params"）。

**但两者对不上**：调用方把 `instantiation_params` 摊平成
`param_overrides={'sub.DW': 32}` 传进来时，键带**模块名前缀**；而
`_apply_param_overrides` 只认裸 `DW`（模块声明过的参数名）。

## 缺陷：两条矛盾信号并存

实测修前：

```
ports = [din:8, dout:8, ch_out:2]          # ← 退回默认值
applied = {"sub.DW": 32,                    # ← 又说已生效
           "_unknown_param_overrides_": ["sub.DW"]}   # ← 还说未知
```

**三个信号互相矛盾**：端口宽是默认值 8（参数没生效）、`applied` 说
`sub.DW=32 已生效`、`_unknown` 说 `sub.DW 未知`。使用者无论信哪一条都会
得出错误结论。

这**不是数据缺失**，而是**接线断裂**：两端都已实现，中间的键形式不匹配。

## 修法

### 1. `_apply_param_overrides` 支持模块限定键

识别 `父模块.参数名` 形式，当模块名与当前模块匹配时剥掉前缀：

```python
_k = str(k)
if _k not in _declared and "." in _k:
    _owner, _pname = _k.split(".", 1)
    if _owner == _modname and _pname in _declared:
        _k = _pname
```

后续 `merged` / `applied` 都用 `_k`（**剥前缀后**的键）。第一版我只改了
判断、没改赋值，结果 `merged["sub.DW"]` 与 `applied["sub.DW"]` 仍是错的
—— 这类"改了判断忘了改赋值"很容易漏。

### 2. 消除矛盾回执

`_unknown` 的计算也要用剥前缀后的键，否则 `sub.DW` 已生效却被同时报成
未知。

## 验证

| 场景 | 修前 | 修后 |
|---|---|---|
| `{'sub.DW':32, 'sub.CH':4}` | 端口宽 8/8/2 + 矛盾回执 | **32/32/4**，回执干净 |
| `{'NOSUCH':9}`（真未知） | 报 `_unknown` | **仍报** `_unknown`（防修成"一律接受"） |
| `{'DW':32}`（裸键） | 生效 | 仍生效（向后兼容） |

新增 `test_module_qualified_param_key_from_index_repo_is_accepted`，
三条断言：

1. 点号键生效（端口宽 32/32/4）；
2. `applied` 不再有矛盾回执；
3. **真未知仍报**（反向断言，防修成"一律接受"）。

**注入验证**：删掉模块限定键的处理 → 测试立刻红；复原 → 绿。

## 沉淀

1. **两端都实现了，中间的键形式不匹配 = 接线断裂。** 这与"数据缺失"完全
   不同：前者要补数据，后者要**对齐键的形式**。诊断时要先分清是哪一类。
2. **改了判断要检查所有用旧键的地方。** 我第一版只改了 `if` 判断，
   `merged`/`applied`/`_unknown` 三处仍用旧 `k` —— 其中两处（`applied`
   和 `_unknown`）产生矛盾信号。**改一个判断要追它影响的所有变量。**
3. **矛盾回执比没有回执更糟。** `applied` 同时说"已生效"和"未知"，使用者
   无论信哪条都会错。这与 218/220/221/222 的"别让不确定伪装成确定"同族，
   但形态是**两条信号互相矛盾**。
4. **反向断言防住了过度修正。** 如果只断言"点号键生效"，把 `_unknown`
   整个删掉也能通过；断言"真未知仍要报"才能锁住判别力。

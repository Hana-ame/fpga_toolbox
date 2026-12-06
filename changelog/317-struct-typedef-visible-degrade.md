# 317 · struct typedef 解析失败从纯 pass 升级为可见降级（W013）

## 来源：316 审计的进一步改进

316 审计 7 处 except-pass 时给两处无注释的补了说明注释。但注释只能让"为何吞"
有据可查，**降级本身仍是静默的**——调用方看不到"struct 字段没展开"这件事。

本轮把其中一处（`iface_extractor.py` 的 struct typedef 收集）从「吞掉 + 注释」
升级为「吞掉但记进诊断」。

## 改动

struct typedef 收集循环里，单个文件 `parse_struct_typedefs` 失败原来纯 pass：

- 影响：struct 字段缺失只让 `struct_ports` 少一项、不改其它端口判定（降级合理）
- 问题：**"struct 字段没展开"从此无从排查**（零可见性的静默降级）

修法：except 分支 append 进 `parse_diags`——该变量会以 **W013 WARNING** 透传到
返回的 `diagnostics`。降级仍发生（不阻断抽取），但调用方看得到原因：

```python
except Exception as _exc:      # noqa: BLE001
    parse_diags.append(
        f"struct typedef parse failed in {_cf.name}: {_exc}")
```

## 验证

| 检查 | 结果 |
|---|---|
| 语法 compileall | OK |
| test_sv_parser_coverage / test_iface_binding_coverage / test_sv_iface_expand | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47626342557`）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **「注释说明」是底线，不是终点。** 316 给 except-pass 补注释让"为何吞"有据
   可查，但吞掉的事实对调用方仍不可见。真正符合反静默通过文化的是：降级可以，
   但要留一条可见信号（诊断/告警），让人能顺着排查。
2. **复用已有的诊断透传通道，别造新的。** `parse_diags` 本来就以 W013 透传，
   struct typedef 失败 append 进去即可——零新管道、零返回结构改动，却让降级
   变可见。改返回结构会波及调用方，复用既有通道是零成本方案。
3. **编辑生成式代码里引用变量前先看上文。** 我第一次写成 `Path(_txt_path).name`
   ——`_txt_path` 在该作用域不存在，正确的是 `_cf`。看 try 块上文确认变量名
   再写，比编译报 NameError 后再改便宜。

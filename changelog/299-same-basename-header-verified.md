# 299 · 核实审计一.1「同名 header 按 basename 覆盖」已修

## 来源：审计一.1「同名 header 按 basename 互相覆盖」

审计原文：

> repo_indexer.py（tool_index_repo）直接全仓 rglob，且 headers 字典以文件
> basename 为键（第 120 行）。真实大项目里多个子 IP 目录常有同名 defs.svh /
> config.svh，会发生静默覆盖。

## 本轮实测：按相对路径索引，同名 header 不覆盖

构造两个子 IP 目录各有同名 `defs.svh`（内容不同）：

```
/tmp/hdr/ip_a/defs.svh   -> #define WIDTH_A 8
/tmp/hdr/ip_b/defs.svh   -> #define WIDTH_B 16
```

调用 `index_repo`：

| 验证点 | 结果 |
|---|---|
| headers 键 | `['ip_a/defs.svh', 'ip_b/defs.svh']` ✅ |
| 同名 defs.svh 条目数 | **2（两个都保留）** ✅ |

**headers 按相对路径（`ip_a/defs.svh`）索引，不是 basename（`defs.svh`）**
——两个同名 header 都在字典里，未静默覆盖。

## 代码链路

`repo_indexer.py` 的 `headers` 字典键从 **basename** 改为**相对 project_root
的路径**。真实大项目里多个子 IP 目录的同名 `defs.svh`/`config.svh` 各自独立
保留，下游 `resolve_deps` 按路径（含目录）解析 include，不会拿错同名文件。

## 审计一.1 全部子项状态

| 子项 | 状态 | 证据 |
|---|---|---|
| -D 宏定义影响 AST | ✅ 已修 | 271（不传 -D 3 端口，传 -D 4 端口）|
| .f filelist | ✅ 已修 | 260 |
| -I 顺序控制 | ✅ 已修 | 268（inc_dirs）|
| **同名 header 按 basename 覆盖** | ✅ **已修** | 本轮（ip_a/ip_b 同名 defs.svh 都保留）|

审计一.1 的四个子项**全部已修**。

## 沉淀

1. **字典键用路径不用 basename 是防覆盖的根本。** basename 作键天然会把
   `ip_a/x.svh` 与 `ip_b/x.svh` 撞成一个——相对路径作键才能共存。
2. **同名 header 是真实场景。** 多子 IP 各带 `defs.svh`/`config.svh` 是大
   项目常态，静默覆盖会让下游 include 解析拿错文件、宏值错乱。
3. **纯验证轮同样闭环了审计项。** 本轮无代码改动，但把"同名 header 已修"
   从推断变成端到端证据（两个同名文件都在 headers 里），审计项才真正
   打勾。

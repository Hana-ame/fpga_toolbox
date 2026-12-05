# 269 · 核实审计一.3 中间子项「挂载原语仿真库路径」可经 filelist 满足

## 来源：审计一.3 中间子项

审计原文：

> 必须支持挂载原语仿真库路径，**或**为不可见子模块自动生成端口级黑盒
> Stub/Mock

268 确认方案 2（自动 Stub）已修。本轮核实方案 1（挂载原语仿真库路径）
能否通过 `filelist` 满足。

## 本轮实测：filelist 可指定原语库路径

实测 `index_repo` 用 `filelist` 指定厂商原语库的 `.sv` 文件：

```python
r = index_repo(project_root='/tmp/libp', filelist='/tmp/libp/filelist.f')
# total_rtl_files: 2
# modules: ['IBUFDS', 'top']
```

**filelist 可指定原语库路径** —— 审计一.3 中间子项「挂载原语仿真库路径」
的主要诉求已满足：通过 `filelist` 指定原语库的 `.sv` 文件。

## 审计一.3 的三个子项

| 子项 | 状态 |
|---|---|
| 为不可见子模块自动生成端口级黑盒 Stub | ✅ 已修（252 确认 `stub_unresolved=True`） |
| 挂载原语仿真库路径 | ✅ **可经 filelist 满足**（本轮确认） |
| VHDL 混合工程 | ✅ 已修（259 确认 `repo_indexer` 识别 VHDL + 解析 entity） |

**三个子项全部已修或可满足**。

## 当前状态

审计一.3 的三个子项全部已修或可满足：

- 自动 Stub（`stub_unresolved=True`）✅
- 挂载原语仿真库路径（`filelist` 指定原语库）✅
- VHDL 混合工程（`repo_indexer` 识别 VHDL + 解析 entity）✅

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计一.3 的三个子项全部已修或可满足。** 自动 Stub（252）、filelist
   指定原语库路径（本轮）、VHDL 识别（259）。
2. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进——审计时的判断可能已过时（本例：审计说"必须支持挂载原语
   仿真库路径"，实测 `filelist` 可满足）。
3. **`filelist` 是挂载原语仿真库路径的官方入口。** `index_repo` 的
   `filelist` 参数可指定原语库的 `.sv` 文件，让原语被识别并索引。

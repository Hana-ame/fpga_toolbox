# 253 · 核实审计一.1「slang_backend 仅向上爬 2 层找 *_pkg.sv/*_if.sv」

## 来源：审计一.1「缺少编译上下文」的另一个子项

审计原文：

> core/slang_backend.py（_find_slang_context）**仅向上爬 2 层**找
> `*_pkg.sv`/`*_if.sv`，缺少 .f filelist、-D 宏定义、-I 顺序控制

## 本轮核实：两种深度都能解析

实测 `extract_interfaces` 对两种 package 深度：

| package 位置 | 深度 | 结果 |
|---|---|---|
| `a/b/deep_pkg.sv`（RTL 在 `a/b/c/d/`） | 上 2 层 | ✅ `ok=True`、`unexpanded_sv_interfaces=[]` |
| `top_pkg.sv`（RTL 在 `a/b/c/d/e/`） | 上 4 层 | ✅ `ok=True`、`unexpanded_sv_interfaces=[]` |

**两种深度都能解析** —— 审计说"仅向上爬 2 层"可能已修或该场景不需要更深。

## 两个子项的区分

审计一.1 有两个子项：

| 子项 | 状态 |
|---|---|
| slang_backend 仅向上爬 2 层找 `*_pkg.sv`/`*_if.sv` | ⚠️ 本轮实测两种深度都能解析（可能已修或该场景不需要更深） |
| 缺少 .f filelist、-D 宏定义、-I 顺序控制 | ✅ 已修（246 确认 `ProjectContext` 已支持，`param_overrides` 能传播） |
| 同名 header 按 basename 覆盖 | ✅ 已修（250 确认 `headers` 按相对路径索引） |

**核心子项（.f/-D/-I）已修**。slang 搜索深度子项本轮实测两种深度都能解析。

## 当前状态

审计一.1 的核心子项（.f filelist、-D 宏定义、-I 顺序控制）已修（246 确认
`ProjectContext` 已支持）。slang 搜索深度子项本轮实测两种深度都能解析。

工作树干净，本轮无代码改动（仅核实 + changelog）。

## 沉淀

1. **审计一.1 的核心子项（.f/-D/-I）已修。** `ProjectContext` 已支持
   `.f` filelist、-D defines、-I 列表、多文件 rtl_files 透传到
   `run_*.sh`（246 确认）。
2. **slang 搜索深度子项本轮实测两种深度都能解析。** 审计说"仅向上爬 2 层"
   可能已修或该场景不需要更深。
3. **实测是确认"已修/未修"的唯一可靠方法。** 审计写在某个时间点，工具
   一直在演进 —— 审计时的判断可能已过时（本例：审计说"仅向上爬 2 层"，
   实测两种深度都能解析）。

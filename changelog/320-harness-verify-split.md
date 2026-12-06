# 320 · 拆出 multi_port.py 的悬空端口校验到 harness_verify.py

## 来源：续 313/314/319 的 multi_port 拆分

用 314 学到的判据（ruff F821 数量 = 边界干净度）主动探测下一个干净边界。
实测 `verify_no_dangling` + `_strip_define_flag`（55 行，2 个函数）抽出后
**0 个 F821** —— 干净边界，可切。

## 改动

- 新增 `emitters/harness_verify.py`（72 行）：
  - `verify_no_dangling`：静态扫描生成的 SV，确认没有未连接的端口（零悬空
    是 emit_harness 的核心卖点）
  - `_strip_define_flag`：从 `-D NAME=VALUE` 形式的宏参数剥出名字
- 只依赖 `re` / typing 与 `HarnessPlan`（TYPE_CHECKING 导入避免循环依赖）
- `multi_port.py` **2751 → 2696 行**

## 关键判断：`_guess_project_root` 不一并抽出

同块的 `_guess_project_root` 与 `orchestrator.py` 的同名函数是**两个演化
版本**：

- `multi_port` 版：简化，只找 `.git`
- `orchestrator` 版：完善，多标志探测（`.git` / `rtl`+`inc` 并存 / `*.f`
  filelist / Makefile / `*.qsf` / `*.xpr` / CMakeLists.txt）

合并它们是**独立的重复代码决策**（要决定以哪个为准、改动面波及两个模块的
调用方），本轮不掺入——保持 `_guess_project_root` 在原位，只抽真正零耦合的
两个函数。

## 验证

| 检查 | 结果 |
|---|---|
| 抽出后 ruff F821 | **0 个**（干净边界判据）|
| ruff（两文件，修完未用 import）| All checks passed! |
| test_multi_port_harness / test_real_project_layout | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47644236524`）| **`conclusion=success`**，8/8 job 全过 |

`multi_port.py`：3136（原始）→ 2696 行（累计 -440 行）。

## 沉淀

1. **314 的 F821 判据是可复用的探测工具。** 本轮先用 5 行脚本抽出候选块、
   跑 ruff 数 F821（0 个），确认干净才正式拆——比"拆了才发现"便宜。
2. **发现重复代码不要顺手合并。** `_guess_project_root` 两份实现不同（简化
   vs 完善），合并是独立决策（要定哪个为准、波及两模块调用方）。拆分时
   **只搬真正零耦合的部分**，把"重复代码合并"这类独立决策单独处理——混在
   拆分里会让一次 PR 混两件事。
3. **拆分要记录"刻意没拆什么"。** 本条明确写了"`_guess_project_root` 未一并
   抽出及原因"，后来者不会疑惑为什么同块的两个函数分开了。

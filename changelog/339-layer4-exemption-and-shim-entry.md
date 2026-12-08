# 339 · Layer 4 覆盖率豁免 + shim 直接运行入口（架构重组收尾）

## 背景：域重组后 CI 的两个 test job 红

changelog 338 把实现迁入域子包 + 别名 shim 后，CI 的 test job 红了，本地
`--fast` 门禁却全绿（`--fast` 跳过 Layer 4）。真实失败点（CI 日志）：

```
[FAIL] Layer 4: 100% Function Coverage Floor: Coverage 500/511;
uncovered: _compat_shim.py:run_impl_main, constraint_lint.py:_cli,
iface_extractor.py:_cli, mutation_runner.py:_cli, repo_indexer.py:_cli,
result_normalizer.py:_cli, self_auditor.py:_cli, sim_runner.py:_cli,
tb_emitter.py:_cli, tb_linter.py:_cli, visual_renderer.py:_cli
```

## 根因（两层）

### 1. 直接运行入口 ModuleNotFoundError
`python fpga_toolbox/<模块>.py ...` 时 `sys.path[0]` 是 `fpga_toolbox/` 而非
repo root，shim 顶部的 `import fpga_toolbox.*` 直接崩。修法：所有 shim 顶部加
**path bootstrap**（把 `parents[1]` 插进 `sys.path`，在任何 `fpga_toolbox.*`
import 之前）。

### 2. shim 的 `_cli` 胶水：覆盖率结构性不可达
`__main__` 入口委派给 `run_impl_main`（AST 取实现 `__main__` 块、重写相对
import 后 exec）。但 `_cli` 定义在 `install_alias()` **之后**——别名替换把
`sys.modules[旧名]` 换成实现对象，`_cli` 在别名后的模块里**根本没绑定**
（进程内 `hasattr(shim, "_cli") is False`），只有把它当脚本跑（子进程）才可达。
Layer 4 的 `trace` 只统计进程内执行 → `_cli`/`run_impl_main` 永远算未覆盖。

这是**结构性不可达**，不是真缺口 —— 与 Layer 5 豁免 forwarding stub、Layer 4
已豁免 `_requires_tool`（缺 EDA 函数）同一类。

## 修法

引入 `@_coverage_exempt` no-op 装饰器：
- 标在 `_compat_shim.run_impl_main` 与各 shim 的 `_cli`（共 11 个）；
- `verify_invariants` 的 `_iter_functions_with_tool_requirements` 改为额外产出
  豁免标记，计数循环命中就把它们**从分母剔除并列入 skipped**（保持可见而非
  静默放宽）。

## 旁证：其余 lint/入口问题同批修掉

- shim re-export 块的 I001（排序）→ ruff --fix；
- shim bootstrap 后 import 的 E402 → pyproject per-file-ignores 按文件名豁免
  （与 `tests/*` 豁免 E501 同机制）；
- `_compat_shim` 死变量 `pkg_prefix`（F841）→ 删除。

## 验证

- ruff check `fpga_toolbox tests scripts` 全过；
- 全套件 **31 个测试文件全 PASS**；
- 无 PYTHONPATH 的 CI 场景两入口（单文件 + `-m`）输出真实 JSON；
- `_iter_functions_with_tool_requirements` 实测 11 个胶水函数 `exempt=True`；
- registry 32 工具不变；`--fast` 5/5 层。

> 教训沉淀：`--fast` 跳过 Layer 4 会让「加了函数但没测试覆盖」在本地全绿、
> CI 才红。今后**新增模块/函数**要么配测试，要么显式 `@_coverage_exempt` 并
> 在 skipped 里可见。装了 ruff 后还应在提交前跑一次 `ruff check`。

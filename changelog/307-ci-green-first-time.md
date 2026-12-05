# 307 · CI 首次全绿：串起三处降级矩阵真实失败

## 来源：用户指出「CI 从来没过过你不看的？」

`gh run list --limit 60` 显示 **60 次运行 0 次 success**（43 failure + 17
cancelled）。之前多轮只跑本地全量 pytest（本机有 slang + iverilog，520
passed），**从未看 CI 实际结果**——用户的批评成立。

## 串起的三处真实失败（305/306 + 本轮）

CI 的降级矩阵（zero-EDA / no-slang / Windows）走的是本地永不触发的代码分支，
每修好一处前置失败就暴露下一处：

| # | 失败步骤 | 根因 | 修法 | commit |
|---|---|---|---|---|
| 1 | `Project compile context`（no-slang/zero-EDA）| `test_project_context` 情形 1/3 假设 token 启发式能识别未知例化——只在有 slang 时成立，与 `test_compile_context` 的「宁可漏报不误报」决策矛盾 | 给情形 1/3 加 no-slang 护栏 | `9adb742` |
| 2 | `Cut-point trace capture and replay`（全矩阵）| `test_w118_fires_when_explicit_inputs_omit_reset` 需 `tmp_path` 但 `main()` 直接调用它 | `tmp_path=None` 默认参数 + 自建临时目录 + 补 `Optional` 导入 | `9adb742` |
| 3 | `SV interface and struct member expansion`（no-slang）| builtin 解析器把匿名 inline struct 的 body 当端口名来源，`cfg` 丢失解析成 `logic` | `_parse_ansi` 加 `struct` 分支跳过整个 `{...}` body | `6f0ff0c` |
| 4 | `Zero-EDA test-scoping pre-flight` | `test_trace_replay.py` 19 个测试只注册 17 个，两个带 `tmp_path` 的未注册 | 注册 + 加 iverilog skip 守卫 | `dd3da9a` |
| 5 | `Six-layer invariant gate`（**仅 Windows**）| `_find_slang_context` filelist 快速路径排除目标文件时，用 `resolve()` 形式比对；Windows 把临时目录展开成 8.3 短名（`RUNNER~1`），与 ctx.rtl_files 的原始长名匹配不上 | `_is_target()` 加入原始 `rtl_path` 的字符串与 normpath 形式 | `bbe811a` |

## 最终 CI 结果

```
fix(slang): filelist 排除目标文件加入原始（未 resolve）路径形式
{"conclusion":"success","status":"completed"}
失败步骤: []
```

**CI 首次全绿**（run `47529461267`，commit `bbe811a`）。

## 关键教训

1. **本地全绿≠CI 绿。** 本机装了 slang+iverilog，跑的是完整模式；CI 的
   zero-EDA/no-slang/Windows 矩阵走**不同代码分支**。之前每轮只报「520
   passed」却没看 CI，掩盖了降级路径的真实失败。
2. **降级矩阵每一步都要真跑过才算验证。** no-slang job 之前总在
   `Project compile context` 就挂，SV interface 步骤从没真跑过——修好前者才
   暴露 builtin 匿名 struct 的 bug（306）。
3. **Windows 路径 bug 本地 Linux 无法复现。** 只能靠 GitHub Actions 验证——
   第一次修（`5fcf079`）用 resolve 形式比对没生效，第二次（`bbe811a`）加原始
   路径形式才过。**跨平台路径比较要覆盖 resolve 前后两种写法。**
4. **同一仓库的期望可能相互矛盾。** `test_project_context` 假设启发式识别未知
   例化、`test_compile_context` 断言它不报——两个断言只在「有 slang」时同时
   成立，加护栏让各自环境表达正确意图。
5. **改启发式前先看既有设计决策。** 第一反应是给 `repo_indexer` 补 token
   启发式识别未知例化，但它违反「宁可漏报也不误报 106 条噪声」的明确决策
   （`git log -S` 查历史才发现），及时回退改用测试护栏。

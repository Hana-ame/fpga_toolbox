# 311 · CI 静默漏跑 9 个测试文件

## 来源：外部审查仓库卫生项 + 自查证实

外部审查说 `ci.yml` "得手动枚举 20+ 个 `python tests/test_*.py` 调用，新增测试
文件会被静默漏跑"。实测证实，且比审查说的更严重：

- 磁盘上有 **31** 个 `tests/test_*.py`
- `ci.yml` 只枚举了 **22** 个
- **9 个测试文件从不执行** —— 它们里面的回归断言形同虚设

对一个"反静默通过"仓库，这是最讽刺的一类缺口：连自己的 CI 都在静默跳过测试。

## 漏跑的 9 个

```
test_compile_context.py          # filelist / -D / -I / 同名 header / 闭包原因
test_generic_iface.py            # 通用握手 / mem_port / ctrl_status 抽象
test_multi_clock_domains.py      # 多时钟域识别 + clock_domains 映射
test_multi_port_harness.py       # emit_harness 零悬空 / phases 编排
test_param_and_domain.py         # 实例参数传播 + 端口→时钟域
test_real_project_layout.py      # 真实开源 IP 布局
test_review_183_fixes.py         # 历史修复回归
test_vhdl_support.py             # VHDL entity 识别 + 跨语言闭包
test_vivado_qor_variants.py      # Vivado QoR 变体
```

这批恰好覆盖了本次迭代的几个核心能力（多时钟、通用接口、参数传播、VHDL、
filelist）—— 也就是说，做这些能力时写的回归测试，**CI 里从来没执行过**。

## 修法

- 主 matrix 新增步骤 `Domain regression suites (compile ctx / generic iface /
  multi-clk / params)`，跑这 9 个
- zero-EDA job 的 `Domain suites in degraded mode` 补齐其中 8 个
  （`test_project_context.py` 原本已在）

## 验证

| 检查 | 结果 |
|---|---|
| 9 个测试独立直跑（有 slang）| 全部 exit 0 |
| 9 个测试独立直跑（zero-EDA）| 全部 exit 0 |
| CI 枚举集合 vs 磁盘集合 | **31 == 31，无遗漏无死引用** |
| YAML 解析 | OK |
| **GitHub Actions**（run `47597057483`）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **手动枚举测试 = 迟早漏跑。** 新增测试文件不会自动进 CI，靠人记得登记
   不可靠。长期该改成 `pytest tests/` 自动收集（保留各文件的 `main()` 直跑
   入口即可）—— 但那要处理依赖 EDA 工具的测试在各矩阵的跳过逻辑，改动面大，
   本轮先补登把缺口堵上。
2. **"反静默通过"要先反自己的静默。** 一个仓库号称抓所有假通过，自己的 CI
   却静默跳过 30% 的测试 —— 这类自指矛盾只有主动对照（CI 枚举 vs 磁盘）才
   能发现，门禁抓不到。
3. **diff 两个集合是发现这类缺口的标准动作。** 写个 5 行脚本把"CI 枚举的
   测试"和"磁盘上的测试"各列一遍做差集，立刻暴露 9 个漏网。应把这种对照
   固化成 CI 里的一个检查。

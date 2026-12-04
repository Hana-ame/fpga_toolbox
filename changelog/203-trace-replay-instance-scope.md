# 203 · 切面回放真的能按实例路径截取了：裸实例名 + 共享 id 码

## 背景：这条能力之前只是"看起来打通了"

changelog 195/198 打通了 Trace Replay 的录制/回放闭环，`trace_replay` 的
`scope` 参数也一直存在。但审计 P2 的原话是：

> 支持从父级仿真中**按模块实例路径**截取边界信号，导出为周期级/事务级激励
> 与期望输出。

「参数存在」不等于「能定位」。本轮用一个真实三层层次的 VCD
（`tb` → `u_top` → `u_leaf`，Icarus 生成）做端到端验证，抓到**两个真实缺陷**。

## 缺陷 1：只接受完整路径前缀，裸实例名一律报错

旧实现 `_in_scope()` 只做严格前缀匹配：

```python
if not (full == s or full.startswith(s + ".")):
    return False
```

于是 `scope='u_leaf'`（波形里唯一的那个实例）直接失败：

    no signals matched scope='leaf'. The scope prefix must match ...
    (e.g. 'tb.u_dut'). Pass scope='' to capture everything.

而真实层级是 `tb.dut_gen[0].u_subsys.u_leaf` —— 让用户去波形树里手抄完整路径
是把工具的活推给用户。修法：**两层解析**

1. 严格前缀命中（原有语义，向后兼容）；
2. 后缀命中：`u_leaf` 匹配 `tb.u_top.u_leaf`。

**后缀命中必须唯一**。多个候选时报错并列出候选，**绝不猜**：

真实大项目里 `u_leaf` 遍地都是。猜一个会静默截到**另一个实例**的边界 ——
激励与期望输出都"看起来正常"，但对应的是别的模块。回放会通过，而验证的是
别的东西。这与本项目一贯口径一致（零悬空自检、phases 校验、方向权威）：
宁可显式失败，也不交付"验证了别的东西"的夹具。

## 缺陷 2：跨 scope 共享 id 码导致子 scope 捕获丢信号

**这个是本轮最有价值的发现，而且它在真实多实例 VCD 里必然发生。**

Icarus 让 `clk`/`rst_n` 在不同 scope 里**共享同一个 id 码**（实测 `"`/`#`）：

```
$scope module tb $end
  $var reg 1 " clk $end
  $scope module u_leaf $end
    $var wire 1 " clk $end      <- 同一个 id " !
    $var wire 8 # din $end
  $upscope $end
  $scope module u_leaf_other $end
    $var wire 1 " clk $end
  $upscope $end
```

旧实现用 `id_meta[idc] = (...) ` 只保留**最后一条**声明，于是捕获先声明的
`u_leaf` 时 `clk`/`rst_n` 完全消失：

```
scope='tb.u_top.u_leaf'       -> signals = [din, dout]        edges = 0
scope='tb.u_top.u_leaf_other' -> signals = [clk, din, dout, rst_n]  edges = 9
```

随后报 `No rising edges found for clock '(auto)'` —— **症状是"找不到时钟"，
根因是"VCD 的 id 码被另一个实例覆盖了"**，两者之间几乎无法联想。

修法：`id_meta` 改为 `id -> [(full, width, type), ...]`（保留全部声明），
取值时按 scope 过滤挑属于当前捕获的那条。

顺带确认了截取的正确性：两个兄弟实例的 `din` 值序列**确实不同**
（`u_leaf`: `[0,0,1,10,...]` vs `u_leaf_other`: `[0,1,1,10,...]`），
证明拿到的是各自的边界，而不是同一个信号被复制。

## 缺陷 3：错误信息不列候选，且没点破"实例名 vs 模块类型名"

用户最常犯的错是拿**模块类型名**（`leaf`）当实例路径 —— VCD 只记录**实例名**
（`u_leaf`）。旧错误信息只说"must match the VCD hierarchy (e.g. 'tb.u_dut')"。

修后错误信息：

```
no signals matched scope='leaf'. The scope must match the VCD **hierarchy**
(instance names, e.g. 'tb.u_dut' or just 'u_dut'). Note the VCD records
INSTANCE names, not module type names - if the instance is `u_leaf`, pass
'u_leaf', not the module name 'leaf'.
Available instance paths in this waveform: ['tb', 'tb.u_top', 'tb.u_top.u_leaf'].
Pass scope='' to capture everything.
```

## 端到端实证（真实 Icarus VCD，三层层次）

| 输入 scope | 解析结果 | 捕获 |
|---|---|---|
| `u_leaf`（裸实例名） | `tb.u_top.u_leaf` | 4 信号 / 9 边沿 |
| `u_leaf_other` | `tb.u_top.u_leaf_other` | 4 信号 / 9 边沿 |
| `tb.u_top.u_leaf`（全路径） | 同左（严格前缀优先） | 4 信号 |
| `tb` | `tb` | 10 信号 |
| `leaf`（模块类型名） | **报错 + 列出候选路径** | — |
| 两个 `u_leaf` 兄弟时传 `u_leaf` | **报 AMBIGUOUS + 候选** | — |

生成的 `leaf_driver.sv` / `leaf_trace.json` 可直接独立回放（changelog 195 的
能力不变，只是现在**能定位到子模块边界**）。

## 修完才暴露的第三个问题：同一 id 的父子声明该选哪一条

第一版修法是"挑属于当前 scope 的**第一条**声明"。它让共享 id 不再丢信号，
但立刻把 `test_multi_clock_domains` 打红：

```
AssertionError: VCD 里找不到 pclk（未接/未 dump）
```

而 `pclk` 明明在捕获结果里。根因：一份多时钟 TB 的 VCD 里 `pclk` 的 id
同时声明在两处：

```
tb_mc_apb_regfile_apb.pclk        <- TB 顶层连线
tb_mc_apb_regfile_apb.dut.pclk    <- DUT 端口
```

取"第一条"拿到 TB 那层，而调用方按 `.dut.pclk` 查找 —— 找不到。更要紧的是
**语义**：那个测试验证的是"DUT 的每个时钟域都真的翻转了"，拿到 TB 层的连线
会掩盖"DUT 端口没接"的情况（TB 自己在翻转，DUT 端口可能根本没连上）。

修法：在属于当前 scope 的候选里选**路径最长（最深）**的那条。父子都 dump 时
最深的那层最接近 DUT 边界，最不可能被上层连线误导。

**这个 bug 值得单独记的原因**：它是"修一个问题引入另一个问题"的典型，而且是
**另一个测试文件**抓到的（`test_multi_clock_domains`，不是 `test_trace_replay`）。
如果我改完只跑 `test_trace_replay` 就 push，这个回归会直接进 CI。呼应 changelog
199 的教训：**过度校验和漏校验一样是缺陷**，这里则是"只跑相关测试"不够 ——
共享基础设施的改动要看还有谁在用它。

## 新增测试（`tests/test_trace_replay.py` 第 12-14 条，共 15 条）

12. `test_scope_accepts_bare_instance_name` —— 裸实例名解析成功且解析到正确
    的完整路径；全路径仍可用（向后兼容）。
13. `test_ambiguous_scope_is_rejected_not_guessed` —— 后缀匹配多个时必须报
    `AMBIGUOUS` 且列出候选、不返回任何猜测值。
14. `test_shared_ids_across_scopes_do_not_clobber` —— 两个**兄弟**实例共享
    `clk` 的 id 码时，先声明的那个必须仍能取到 `clk` 并找到边沿。

## 反假通过（三次注入，每次确认变红后复原变绿）

1. `id_meta` 改回"只保留最后一条" → 报 `shared id clobbered the child
   scope's clk: ['tb.u_a.din', 'tb.u_a.dout']`；
2. 关掉后缀解析 → 报 `bare instance name must resolve: no signals matched`；
3. 歧义时静默取第一个 → 报 `ambiguous suffix must produce an error, not a
   silent pick`。

## 两个夹具都写错过，值得记

**夹具 1（段序错）**：第一版把 `$enddefinitions` 写在 `$scope` 之前。VCD 规范
要求所有 `$scope/$var` 在前、`$enddefinitions` 收尾，写反了解析器在定义段
之前就结束，测试报"裸实例名不解析"——**看起来像功能坏了，其实是夹具非法**。

**夹具 2（结构错）**：`test_shared_ids_across_scopes_do_not_clobber` 第一版用
**父子嵌套**（`tb` 里嵌 `u_leaf`）。父子嵌套时子 scope 的声明恰好是"最后
一条"，clobbering 的实现也能侥幸拿到 `clk` —— **注入 bug 后测试仍然绿**。
改成两个**兄弟**实例才真正复现（前一个兄弟的声明被后一个覆盖）。

第二条尤其值得记：它和我上一轮 `re.sub` 反斜杠夹具试三版是同一类错误 ——
**一个注入后仍然绿的"回归测试"，等于给缺陷发免死金牌**。写夹具时必须先
让它在**有 bug 的代码**上红，再在修好的代码上绿。

## 附带修的 CI 红灯

补测试时我把 `main()` 里 `test_trace_json_schema_validation()` 的注册调用
覆盖掉了（替换锚点选成了那行），于是 15 个测试只注册 14 个，zero-EDA job 报：

```
test_trace_replay.py: 15 test(s) defined but 14 registered in main()
```

**这是我第五次犯同一个错**（前四次见 changelog 173/184/188/198）。修法不变：
新测试一律在 `main()` 里逐条显式调用，绝不用列表循环（zero-EDA 预检用正则
`^[ \t]+(test_\w+)\s*\(` 扫描，循环扫到 0 个）。

# 167 — 真实工程编译上下文：filelist / -D 宏 / -I 顺序 / 同名 header

## 背景：从「死抠细节」转向「真实工程困难」

前几轮做的是变体探测（Quartus 表格、Verilog 变体、约束文件、模拟器日志），
产出稳定但都是**局部解析正确性**。这轮转向一个更根本的问题：

> 这套工具箱能不能用在**真实大项目**上？

评审提出了四个卡点，我**逐条实测**，全部成立：

| 卡点 | 实测结果 |
|---|---|
| `.f` filelist 不支持 | slang 只向上爬 2 层目录找 `*_pkg.sv` |
| `-D` 宏不支持 | `ifdef` 分支完全不展开（见下） |
| 同名 header 静默覆盖 | 2 个 `defs.svh` → 索引只剩 1 条 |
| 多文件不传给仿真脚本 | `run.sh` 只传 `rtl_abs` + `tb_abs` |

这些都是**阻塞级**问题：不是"解析得不够准"，而是"在真实工程里根本用不了"。

## 缺陷 1：`-D` 宏缺失导致 AST 与真实形态不一致

这是最有说服力的一条。同一份 RTL：

```verilog
module dut (
  input  logic clk,
`ifdef SIMULATION
  output logic [31:0] sim_debug,
`endif
`ifdef FPGA
  output logic [7:0]  fpga_pin,
`else
  output logic [15:0] asic_bus,
`endif
  input  logic [7:0]  din
);
```

实测：

```
无 filelist                        -> ports: asic_bus, clk, din
+define+SIMULATION +define+FPGA    -> ports: clk, din, fpga_pin, sim_debug
```

**端口列表完全不同。** 缺宏等于在解析**另一份设计** —— 后续所有基于端口列表的
能力（接口分类、契约校验、TB 生成）都对着一个不存在的模块工作。

这类缺陷不会报错，只会让工具"看起来正常但结果是错的"。

## 缺陷 2：同名 header 静默覆盖

```python
headers = {p.name: p.relative_to(root).as_posix() for p in rtl_files ...}
```

以 **basename** 为键。真实大项目里多个子 IP 目录常有同名 header：

```
ip_a/defs.svh     `define WIDTH 8
ip_b/defs.svh     `define WIDTH 16
```

后者覆盖前者，`ip_a` 的定义在索引里**彻底消失**。实测两个同名文件 → `headers`
只有 1 条。

修法：按**相对路径**建索引（不丢文件），另给 `header_basenames`
（basename → [相对路径...]，列表保留全部同名）。

## 缺陷 3：同名 include 无法裁决时「猜一个」

修好索引后出现新问题：`` `include "defs.svh" `` 有多个候选时该带哪个？

**猜一个比缺失更危险** —— 编译能过，但宏值不同，设计行为变了而没人知道。

修法：显式报 **W118**，列出全部候选让调用方能裁决：

```
Header 'defs.svh' is AMBIGUOUS: 2 files share that name
(ip_a/defs.svh, ip_b/defs.svh). The dependency closure cannot pick one
without guessing, and guessing would compile against a different macro set
than intended. Add the full relative path to the `include directive (or fix
the -I order) to disambiguate.
```

## 缺陷 4：`closure_is_complete` 不看 header

```python
"closure_is_complete": not unresolved_in_closure
```

只看"有没有未解析的实例化"。于是**有 W118 歧义时仍报 `complete=True`** ——
自相矛盾。调用方拿这份"看起来完整"的清单去 `copy_sandbox`，沙箱里带错 header，
编译行为与预期不同却看不出是闭包的问题。

修法：`not unresolved_in_closure and not missing_inc`。

## 新增：`ProjectContext`

`fpga_toolbox/project_context.py`（纯数据 + 纯解析，不 fork 任何工具）。

支持的 filelist 语法（主流 simulator 共用子集）：

```
# 注释（# 或 //）
rtl/top.sv
rtl/sub/*.sv            # glob
+incdir+rtl/include     # include 目录（顺序敏感）
+define+SIMULATION      # 宏
+define+WIDTH=32        # 带值宏
-D SIMULATION           # VCS 风格
-I rtl/include          # VCS 风格
-f sub.f                # 嵌套 filelist
-y libdir / -v lib.v    # 库（记录不展开）
```

**未识别的选项进 `unknown_options` 而不是静默丢弃** —— 「没解析 = 没生效」必须
可见，否则调用方以为它生效了。

其他设计要点：

- 行尾续行 `\` 合并（filelist 常用它拆长行）
- 循环 `-f` 引用检测（告警而非死循环）
- `include_dirs` **保序**：同名 header 靠顺序裁决，不能重排
- `from_rtl_files` / `try_from_filelist` 两个容错入口

## 接线

- `slang_backend._find_slang_context` 增加 `project_ctx` 参数，返回
  `(extra_files, inc_dirs, defines)` 三元组；宏以 `-D` 传给 slang
- `slang_backend._run_slang` 接收 `defines` 并转成参数
- `sv_parser.parse_sv_file` 透传 `project_ctx`
- `iface_extractor.tool_extract_interfaces` 新增 `filelist` 参数，并把生效的
  上下文**回显**在 `data.project_context` 里
- `repo_indexer`：header 索引改相对路径 + `header_basenames` +
  `_resolve_include` 三级解析 + W118 + `closure_is_complete` 修正
- `registry.py` 手写 schema 补 `filelist`（Layer 1 双射门禁验证仍 29/29 通过）

**回显很重要**：`data.project_context` 让调用方能确认「宏真的传进去了」，
而不是靠信仰。

## 反假绿（3 项注入，全部确认会红）

```
1. headers 改回 basename 索引
   -> "ip_a 的定义被覆盖了; got ['defs.svh']"
2. 宏不传给 slang
   -> "+define+SIMULATION 未生效（`ifdef 分支未展开）; got ['asic_bus','clk','din']"
3. closure_is_complete 不看 header
   -> "有歧义 = 闭包不完整；旧实现只看未解析实例化，会错报 True"
```

## 测试

`tests/test_project_context.py`（7 个测试）：

1. filelist 全部语法（嵌套 `-f`、glob、`+incdir+`/`-I`、`+define+`/`-D`、
   未识别选项保留）
2. 循环 filelist 不死循环
3. 缺失 filelist 容错返回 (None, warnings)
4. **`-D` 宏真实改变 AST 端口**（核心价值）
5. 同名 header 全部索引（不覆盖）+ `header_basenames` 双向
6. 同名歧义报 W118 且 `closure_is_complete=False`
7. 明确路径零告警 + `closure_is_complete=True` + header 进闭包

## 顺带被门禁抓到的两个问题

1. **Layer 5 抓到 `W118` 未登记文档** —— 补进 `docs/FEATURES.md`
2. **Layer 5 又抓到包内快照与 docs 不同步** —— `fpga_toolbox/_data/FEATURES.md`
   是 wheel 里的兜底数据源，不同步会让 MCP 客户端看到陈旧的码表（这正是
   changelog/157 的 F-05 那类问题）。同步后通过。

还有一次：`check_fixtures_tracked.py` 抓到新加的夹具未提交（上轮刚建的门禁
立刻起作用）。

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_project_context.py` → ALL PASSED
- `test_regression` / `test_repo_and_sandbox_coverage` / `test_sv_parser_coverage` /
  `test_iface_binding_coverage` / `test_rtl_variants` / `test_constraint_variants` /
  `test_sim_log_variants` / `test_vivado_qor_variants` / `test_tooling_coverage` /
  `test_mcp_server` → 全 PASS
- `check_fixtures_tracked.py` → 69 个夹具全部被跟踪
- `check_diag_coverage.py --strict` → 90/90 (100%)
- `verify_invariants.py --fast` → 5 层全 PASS

## 未做（下一轮）

评审还提了三项，本轮只做了「编译上下文」这一组：

- **多文件传给仿真脚本**（`postprocess` 的 `run.sh` 仍只传单文件）—— 需要
  `emit_testbench` 接受 `filelist` 并把 `rtl_files` 透传到生成的脚本
- **多时钟/多复位**（`iface_extractor` 只认第一个 clk/rst，其余 tie 到 `1'b0`）
- **厂商原语自动 Stub**（`resolve_deps` 只报 W102）

这三项都不小，分别需要独立设计。

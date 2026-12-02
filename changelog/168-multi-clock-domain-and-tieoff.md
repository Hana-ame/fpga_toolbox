# 168 — 多时钟/多复位：全部报告 + 不再 tie 死 + emit 明确拒绝

## 缺陷：只认第一个时钟，其余被 tie 死

`classify_module` 的实现是：

```python
if clk is None and _is_clock(p.name):
    clk = p
    claimed.add(p.name)
elif rst is None and _is_reset(p.name):
    rst = p
    claimed.add(p.name)
```

`if clk is None` —— **只认第一个**。其余时钟落进 `out_of_scope_ports`，并被
`tie_off=1'b0`。

实测三时钟模块（配置面 `pclk` + 数据面 `aclk` + PHY `user_clk`）：

```
clock:  {'port': 'pclk'}          <- 只有第一个
out_of_scope: aclk      tie_off=1'b0
              user_clk  tie_off=1'b0
              aclk_rst_n tie_off=1'b0
              user_rst_n tie_off=1'b0
```

**被 tie 的时钟永不翻转**，依赖它的逻辑一直停在复位态。大型 FPGA 子系统接
上去就是直接死锁，而工具报 `ok=True`。

## 修法 1：收集全部，但保持向后兼容

```python
clocks: List[SVPortAST] = []
resets: List[SVPortAST] = []
for p in mod.ports:
    if _is_clock(p.name):
        clocks.append(p)
    elif _is_reset(p.name):
        resets.append(p)
clk = clocks[0] if clocks else None     # 单值字段仍给第一个
rst = resets[0] if resets else None
```

输出同时给两套：

| 字段 | 含义 |
|---|---|
| `clock` / `reset` | **第一个**（既有消费者不受影响） |
| `clocks` / `resets` | **全部**（多域模块必须用这个） |
| `clock_count` / `reset_count` / `multi_clock` | 汇总 |

修复后：`clocks = ['pclk', 'aclk', 'user_clk']`，全部复位也在，`oos` 里不再
有时钟/复位。

## 修法 2：`sclk` 必须归协议，不能被时钟启发式抢走

收集全部时钟后立刻撞到一个**回归**：真实 omnihub 参考设计的 SPI 从
`protocols` 里**整个消失**了。

根因：`_is_clock("s_spi_sclk")` 返回 True（名字以 `clk` 结尾），于是
`s_spi_sclk` 被当成时钟域并 `claimed` 抢走 —— 随后 SPI 协议绑定拿不到 `sclk`：

```
修复前实测: protocols = {apb, axi4, ddr4, ethernet, pcie}      <- 少了 spi
```

判据的**可靠性差异**是关键：协议绑定用「token 后缀 + 方向 + 位宽」多重证据，
时钟识别只用名字后缀。**更具体的证据要优先**。

修法：先把所有协议的候选信号收集起来，这些端口不参与时钟/复位归类：

```python
_proto_candidate: Set[str] = set()
for _proto, _ci in CANONICAL_INTERFACES.items():
    for _bi in bind_protocol(_ci, mod.ports, set()):
        for _v in _bi.signals.values():
            _p = _v.port
            _nm = _p if isinstance(_p, str) else getattr(_p, "name", "")
            _proto_candidate.add(_nm)
```

**这里踩了一个静默失败**：第一版写 `_proto_candidate.update(v.port for v in ...)`，
而 `BoundSignal.port` 在这个阶段是 `SVPortAST` 对象不是 `str` —— 集合里全是
对象，`p.name in _proto_candidate` 永远 False，排除逻辑**静默失效**。改了代码
但 `s_spi_sclk` 仍在 `clocks` 里。必须同时处理 str 与 SVPortAST 两种形态。

修复后：`clocks = ['clk']`、`protocols` 含 `spi`。

## 修法 3：多时钟 DUT 上 emit 必须明确拒绝

只收集还不够 —— 下游必须**真的处理**。检查 `emitters/orchestrator.py`：单协议
native 模板只驱动一个时钟。

此前它会高高兴兴给多域 DUT 生成一个单时钟 TB 并报 `ok=True`，而那个 TB
**能编译但永远跑不通**（其余时钟被 tie，DUT 停在复位态）。用户拿到手才发现
仿真挂死。

修法：明确拒绝并给出可操作选项：

```
Cannot emit a single-clock 'apb' testbench for multi_apb: 2 clock ports
detected (pclk, aclk). The native protocol templates drive exactly one clock,
so the other clock domain(s) would be tied off and the DUT would hang in reset
(a testbench that generates but never completes). Options: (a) constrain the
module to a single clock domain, (b) drive the extra clocks yourself in a
hand-written wrapper, or (c) use `extract_interfaces` + a multi-clock harness
(`clocks`/`resets` are reported there).
```

`data` 里带上 `clock_ports` / `reset_ports` / `multi_clock`，调用方可结构化处理。

**宁可显式失败，也不产出注定死锁的 TB。**

反方向验证：单时钟 DUT 必须仍能正常生成（不能过度收紧）。

## 两个既有测试**编码了旧缺陷**

这是我改完后最值得记的部分。

`test_secondary_clock_names_are_recognised`（缺陷 164 的回归测试）原本断言：

```python
assert "clk_extra" in oos          # 必须落进 out_of_scope
assert "warning" in oos["clk_extra"]
```

那是把**缺陷当规格**：落进 oos 就意味着被 `tie_off=1'b0`，多域模块接上去直接
死锁。当时的理由写在注释里 ——「至少给了 warning 而不是完全静默」。但那只是
从"完全没有提示"改善到"有提示但仍会死锁"，**不是可用状态**。

复位侧 `test_secondary_reset_names_are_recognised` 完全同构，同样断言
`rst_extra` 必须在 oos 里。

两条断言方向都反转了：`clk_extra` / `rst_extra` 必须进 `clocks` / `resets`，
**不在** oos 里。测试的核心意图（第二个时钟/复位要能被**识别**）保留并强化。

这条经验值得单独记：**「有告警」不等于「行为正确」**。门禁和测试都应该盯
最终行为，而不是"至少说了点什么"。

## 反假绿（3 项注入，全部确认会红）

```
1. 只收集第一个时钟（恢复旧行为）
   -> "两个时钟都要被识别为时钟; got ['clk']"
2. 移除协议候选排除（sclk 被时钟抢走）
   -> "Missing protos: {'apb','axi4','ddr4','pcie','ethernet'}"（spi 消失）
3. 移除 emit 多时钟守卫
   -> "多时钟 DUT 不能静默生成单时钟 TB"
```

## 测试

`tests/test_iface_binding_coverage.py` 新增 3 个：

1. `test_multi_clock_domains_are_all_reported_and_never_tied_off` ——
   三时钟三复位全部报告、向后兼容单值字段、**不在 oos**
2. `test_protocol_signals_win_over_clock_name_heuristic` ——
   omnihub 的 `spi` 必须在 protocols 里，`s_spi_sclk` 归 SPI 而非 clocks
3. `test_multi_clock_emit_is_refused_not_silently_broken` ——
   拒绝 + 消息可操作（列出端口、给出 Options）+ **单时钟不被误伤**

另更新 2 个既有测试的断言方向（见上）。

## 变更清单

- `fpga_toolbox/iface_extractor.py`
  - `classify_module` 收集**全部** clocks/resets
  - +`_proto_candidate`：协议候选信号优先于时钟名称启发式
  - 输出 +`clocks`/`resets`/`clock_count`/`reset_count`/`multi_clock`
  - +`Set` import、+`SVPortAST` import
- `fpga_toolbox/emitters/orchestrator.py`
  - 多时钟 DUT 明确拒绝并给可操作选项（含 `data.clock_ports`）
- `tests/test_iface_binding_coverage.py`
  - +3 个测试
  - 2 个既有测试的断言方向反转（原断言把缺陷当规格）

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `test_iface_binding_coverage` / `test_protocol_emitter_coverage` /
  `test_sv_parser_coverage` / `test_project_context` / `test_regression` /
  `test_rtl_variants` / `test_constraint_variants` / `test_sim_log_variants` /
  `test_vivado_qor_variants` → 全 PASS
- `verify_invariants.py --fast` → 5 层全 PASS

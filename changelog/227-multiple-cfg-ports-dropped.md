# 227 · 同组多个 cfg 口只留第一个：`cfg_bypass` 静默消失

## 来源：给多端口 DUT 生成 cfg 表时发现的

225 加了 `cfg_values` 之后，我给一个真实多接口 DUT 生成 cfg 端口表：

```verilog
module combo_demo (
  ...
  input  logic [3:0] cfg_mode,
  input  logic       cfg_en,
  input  logic       cfg_bypass,   // ← 这个口
  ...
);
```

生成的表里**只有 `cfg_mode` 和 `cfg_en`，`cfg_bypass` 不见了**。

更糟的是：在 `cfg_values` 里写 `cfg_bypass` 会得到「端口不存在」的错误 ——
而它明明在 RTL 里。

## 根因：`role_map` 是单值 dict

`generic_iface.py` 的 cfg 分支：

```python
cf = [nm for nm in dirs if _is_cfg_port(nm)]   # cf = [cfg_mode, cfg_en, cfg_bypass]
...
if cf:
    iface.ports.setdefault("cfg", cf[0])       # ← 只取第一个！
```

`GenericInterface.ports` 的类型是 `Dict[str, str]`（role → 端口名），`cfg`
槽位只能存一个。于是**同组的第 2 个、第 3 个 cfg 口被静默丢弃**，它们会落进
`out_of_scope_ports` 被 tie 成 `1'b0`。

## 为什么这个缺陷特别难发现

| 症状 | 为什么不像 bug |
|---|---|
| `out_of_scope_ports` 多一条 | 这个清单本来就是"未建模端口"，多一条看着无害 |
| harness 报 `errs=0` 通过 | 没有报错、没有告警 |
| `cfg_values` 写它的名字报「不存在」 | 报错指向"你传错了参数"，不指向工具 |
| 报告里没有任何提示 | 用户无法知道少了一个配置口 |

这四点叠在一起，使用者只能靠**人工比对 RTL 端口清单与生成物**才能发现 ——
而这正是工具本该替他做的事。

## 修法：新增 `cfg_ports` 字段承载全部

`GenericInterface` 加一个列表字段：

```python
cfg_ports: List[str] = field(default_factory=list)   # kind=="cfg" 时全部配置口
```

- `ports["cfg"]` 仍指向**首个**（既有消费者按单值读，不能破坏兼容性）；
- `cfg_ports` 承载全部；
- 序列化时进 `as_dict()`（`role_map` 旁边），并一路带进 `plan.interfaces`。

两处消费方改为遍历 `cfg_ports`：

1. **SV harness 驱动** —— 逐个 `h_<port> <= value;`；
2. **cfg 端口表 HTML** —— 逐个列出行。

## 顺带踩的一个归一化坑

修完 `cfg_ports` 后第一次跑，`cfg_bypass` **仍然没被驱动**。原因：

```python
# _drive_block 里
group = str(iface.get("group") or "default")     # "" -> "default"

# 我写的比较
if ... and str(_if.get("group") or "") == group: # 接口侧是 ""
```

空 group 在两处被写成不同的默认名（一边 `"default"`、一边 `""`），**同一个值
两种写法永远不相等**。这类坑在归一化边界最容易出现，而且表现为"功能时好时坏"
（有前缀的组 `cfg_en` 正常、无前缀的组 `cfg_bypass` 失效）。

修法：比较前把两侧都用同一个归一化函数：

```python
def _norm_group(g):
    return str(g) if str(g or "") else "default"
```

## 验证

| 端口 | 修前 | 修后 |
|---|---|---|
| `cfg_mode` | 驱动 ✓、表 ✓ | 驱动 ✓、表 ✓ |
| `cfg_en` | 驱动 ✓、表 ✓ | 驱动 ✓、表 ✓ |
| `cfg_bypass` | **驱动 ✗、表 ✗**（tie 成 `1'b0`） | **驱动 ✓、表 ✓** |

端到端：`cfg_values={'cfg_mode':5, 'cfg_bypass':1}` 后，`cfg_mode<=5`、
`cfg_bypass<=1`、`cfg_en<=1'b1`（未指定的保持保活）。

## 测试与反假通过

新增 `test_all_cfg_ports_in_one_group_are_preserved`：

- 分类器层面：三个 cfg 口必须全部出现在 `cfg_ports`；
- `emit_harness` 层面：三个口都必须出现在 SV 驱动里；
- `cfg_table` 层面：三个口都必须出现在表里（**表格漏报比不生成更危险**，
  因为用户照着表核对，看不见的口会一直保持保活值而以为已配好）。

注入验证：把 `cfg_ports = list(cf)` 改回 `[cf[0]]`（还原旧缺陷）→ 测试立刻
变红（`cfg_bypass` 消失）；复原 → 绿。

## 沉淀

1. **单值 dict 表达不了"同角色多成员"，必须显式加列表字段。** `role_map`
   这个 `Dict[str, str]` 的形状决定了它天生只能装一个 cfg 口；这不是实现
   偷懒，而是**数据结构选型时就埋下的上限**。当某个角色在真实设计里可以是
   多个（cfg 口、边带信号、同名 role）时，就要在结构里留出承载。
2. **"未建模端口清单"会掩盖丢弃缺陷。** `out_of_scope_ports` 是一个天然的
   兜底桶，掉进去的东西都会被 tie off。**任何"从正常路径移出"的动作都必须
   在移出处留下可读的信号**，不能指望使用者去清单里数条目。
3. **同一个值在两处用不同默认名，是归一化边界的经典坑。** `""` 与
   `"default"` 都表示"无前缀组"，但混用会让比较永假。归一化要集中在**一个**
   函数里，让所有消费方走同一条路。
4. **回归测试要覆盖"驱动 + 表格 + 分类器"三层。** 只测分类器的话，
   `cfg_bypass` 会从 `cfg_ports` 正确流到 `emit_harness` 后又因为
   `group` 归一化 bug 消失 —— 三层各断一次，才能定位到是哪一层丢的。

---

## 追加：cocotb 层有**同样的缺陷**

修完 SV 层后，按 219 建立的「层间一致性」检查去看 cocotb 层 —— **同样只驱动
第一个 cfg 口**：

```python
cfg_values = {'cfg_mode': 5}          # cfg_bypass 丢了
```

原因是 `_request_members()` 返回的 `req` 也来自 `role_map`（单值 dict），
所以 `cfg_bypass` 既不会被 `cfg_values` 下发，也不会被 keep-alive 覆盖。

### 为什么这比「两层都没修」更危险

`SV 层驱了 3 个口` vs `cocotb 层驱 2 个口` —— 两份报告都说通过，但测的是
**两个不同设计**（`cfg_bypass` 一边是 1、一边是 tie 成 `1'b0`）。219 记的
「修一层不修另一层 = 层间不一致」在这里重演：**同一份 DUT 在两个层跑了
不同的配置**。

修法与 SV 层一致：`_all_cfg_ports` 合并 `req` 与 `iface["cfg_ports"]`，
`cfg_values` 下发与 keep-alive 兜底都遍历它；`record(configured=...)` 也
改成完整的口列表（否则日志里只记第一个，外部 scoreboard 会以为只配了一个）。

### 顺带：E109 校验拦住了我自己的测试 fixture

写 cocotb 回归测试时，我用了 `cfg_mode=5`，结果被拒：

```
cfg_values rejected: value 5 does not fit port 'cfg_mode'
(width 2 bit, max 3). SystemVerilog would SILENTLY TRUNCATE ...
```

这是 225 的 `E109` 位宽校验**正确地工作**了。改成 3 就过了。这算是个意外
的正面证据：校验不是摆设，连工具作者自己写测试时都会被它拦住 —— 而在
`E109` 之前，这个值会**静默截断**成 1，测试照样通过。

### 新增测试

`test_cocotb_drives_every_cfg_port_not_just_the_first`：静态断言 cocotb 生成物
里 `cfg_values = {'cfg_mode': 3, 'cfg_bypass': 1}` 两项都在，且未指定的
`cfg_en` 仍有 keep-alive。

**注入踩坑（第三次）**：第一次注入写成了 `for _cand in list(req) + []:`，
导致缩进错误、`ImportError` —— 那是**无效注入**（测试红是因为编译失败，
不是因为抓到了缺陷）。改成 `for _cand in list(req) + []:` 这类**语法正确**
的形式后，测试才真正因为 `cfg_bypass` 消失而红。

这与 205/207/218/223 记的那条一致：**注入必须真的改变语义，且不能靠编译失败
"变红"**。靠语法错误变红的测试给人虚假的信心。

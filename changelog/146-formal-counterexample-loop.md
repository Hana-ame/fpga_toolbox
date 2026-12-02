# P1-1 反例闭环：`run_formal` 证伪时给出「首个违规拍 + 前一拍寄存器快照」

## 问题

`run_formal` 在断言被推翻时只返回一行 `E080`：「找到反例」。用户接下来必须
自己再跑一遍 Yosys、手工加 `-dump_vcd`、找到波形、逐拍翻——而这一切的**答案
Yosys 本来就已经打印出来了**。反例是形式验证相对仿真最有价值的东西（仿真只能
告诉你"这一组输入失败"，反例告诉你"存在一条最短路径必然失败"），却在工具边界
上被丢掉了。

`diagnose_waveform` 也无法直接消费这类波形：它面向仿真 VCD，关心 X 传播、
握手死锁、恒定信号。SAT 反例波形里没有 X（所有值确定），也没有握手语义——实测
把一个 SAT 反例 VCD 喂给它，唯一结论是「clk 恒定不变」，毫无价值。

## 实现

新增 `fpga_toolbox/eda/cex.py`，解析 Yosys `sat -dump_vcd -show-all` 导出的
反例模型，压缩成结构化字段：

| 字段 | 含义 |
|---|---|
| `violation_time` | assert 首次求值为假的那一拍 |
| `snapshot_time` | **前一拍** |
| `snapshot` | 该拍全体寄存器取值（向量附 `decimal`） |
| `asserts` | 每条断言的 `$formal$<file>:<line>$<col>` 名与首个违规时刻 |
| `trace` | 翻转过（非常量）的信号时间线 |

`run_formal` 新增 `dump_cex`（默认 true）。证伪时把上述结构挂到
`data.counterexample`，同时把违规拍号写进 E080 的 message，让「只看
diagnostics 的调用方」也能立刻知道是第几拍炸的。

## 实现过程中踩的 5 个坑（全部靠实测发现，不是设计时想到的）

### 1. `-dump_vcd` 不带 `-show-all` 会得到残缺波形

```bash
yosys -p "... sat -seq 12 -prove-asserts -dump_vcd cex.vcd"
```
导出的 VCD 只有 `#0` 和 `#1` 两拍，后面全丢——信息量还不如不给。

### 2. `-dump_json` 是坏的（Yosys 0.33）

看起来比解析 VCD 可靠得多，实际上它生成的 JSON 里信号名含未转义反斜杠：

```
json.decoder.JSONDecodeError: Invalid \escape: line 6 column 18
```

（信号名 `\cnt` 被原样写进 JSON 字符串。）所以还是得解析 VCD。

### 3. 断言极性：`CHECK=1` 表示**成立**，不是违规

初版按「`_CHECK` 变 1 = 违规」写，结果把每个**通过**的拍都报成违规。
实际语义是：

- `_EN` —— 本拍是否在检查窗口内（`if (rst_n)` 为假时 EN=0，不算违规）
- `_CHECK` —— 本拍断言是否**成立**（1 = 通过，0 = 违规）

判据必须是 `EN==1 && CHECK==0`。

### 4. 本拍 vs 下一拍（`$0$` 前缀）

Yosys 把每组信号导出两份：本拍 + `$0$` 前缀的下一拍镜像。我一度用下一拍组
判定，报出的违规拍比真实值**早一拍**且快照里是复位态。正确做法是用本拍组判定。

相对地，快照要取违规拍的**前一拍**：时钟沿断言采样沿**之前**的寄存器值，而
`CHECK` 信号本身寄存了一拍，于是 `CHECK=0` 出现在"寄存器已更新"的那一拍。
取违规拍本身会看到更新后的值，得出「`cnt=6` 违反了 `assert(cnt != 5)`」这种
自相矛盾的结论。

实测时间线（`assert (cnt != 4'd5)`，自由计数器）：

```
t=11  CHECK=1 EN=1  cnt=5      <- 快照取这拍，cnt=5 正是失败值
t=12  CHECK=0 EN=1  cnt=6      <- 违规被观测到
```

### 5. 名字归约的顺序问题（花了最久）

VCD 内名三种形态要归一到同一个基名才能把 EN 与 CHECK 配对：

```
_formal_bad.sv_7_1_CHECK             本拍 CHECK
_0_formal_bad.sv_7_1_CHECK[0_0]_6    下一拍 CHECK（带位选+序号）
```

必须**先**剥 `[0_0]_6`、**再**剥 `_0_` 前缀、**再**剥前导下划线、**最后**剥
`_CHECK`/`_EN` 后缀。顺序错一步就配不上对，表现为「同一条断言被当成两条」，
产出一个**不存在的违规拍**（实测报了 t=12 而不是 t=11）。具体：先剥 `_0_` 时
位选正则的 `$` 锚点匹配不上（尾巴还有 `_6`），基名残留成
`formal_x_CHECK[0_0]`；而剥完 `_0_` 后本拍组是 `_formal_x`（多一个前导 `_`），
两者差一个字符就永远不相等。

## 验证

- 2 个新测试，均注册进 `test_eda_tools.main()`
- **多设计交叉验证**（不靠单个样本）：自由计数器 `assert(cnt!=5)`、
  `assert(c!=9)`、跨信号不变量 `assert(b<=a)`、恒真断言（应无违规）、
  恒假断言
- 跨信号不变量测试断言「快照必须**真的**违反该不变量」（`b > a`），
  而不只是拍号对——一个满足不变量的快照对 debug 毫无价值
- **反伪通过验证**（两次）：
  1. 让 `snapshot_time = violation_time`（不回退一拍）-> 测试
     `CORRECTLY-FAILED: snapshot must be taken before the violating cycle`
  2. 把极性反转成 `CHECK==1` -> 测试
     `CORRECTLY-FAILED: snapshot must expose ... cnt=5; got 0`
- `dump_cex=False` 时确认不产出反例（避免不想要这一步的调用方白付代价）

## 已知边界

- 断言显示名 `$formal$<file>:<line>$<col>` 是**尽力还原**：VCD 内名把所有非法
  字符换成 `_`，原信息已丢失，路径含下划线时行号/列号的分界可能切错。
- 只解析 Yosys 的 VCD 方言。SymbiYosys 的 `trace.vcd` 结构类似但不保证一致；
  解析失败返回 `parse_error` 而不是抛异常——反例是辅助信息，不能让它把 E080
  这个主判定弄丢。
- 反例 VCD 用完即删（临时目录），不返回路径。需要原始波形请自行跑 Yosys。

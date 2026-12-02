# 模拟器日志变体（用于探测 `normalize_sim_result` 的静默通过面）

验证工程师面对的日志来自**很多种**模拟器，而每家格式完全不同。这批变体
逐个覆盖真实格式，用来验证归一工具能不能识别其中的失败。

## 为什么需要它

`normalize_sim_result` 此前只认 Verilator 的 `%Error` 行。实测：一份含
`Error-[NOA]`（VCS 空指针崩溃）的日志被归一成 `overall_status=NO_RESULTS`、
零诊断 —— **仿真崩了却报告"无结果"**，既不失败也不提示。

这是典型的静默通过面：`NO_RESULTS` 本身是诚实的（"我没解析出结果"），
但调用方在 CI 里看到 `NO_RESULTS` 往往当成"跳过"而不是"看漏了"。
README 明确面向 VCS/DC/PT，所以商业模拟器日志解析不该是空白。

## 变体清单

必须判 **FAIL**（日志里确实有失败证据）：

| 文件 | 格式 | 关键特征 |
|---|---|---|
| `l01_verilator_plain.log` | Verilator 5.x | `%Error: ...` 编译期 |
| `l02_verilator_v4.log` | Verilator 4.x | `%Error:` 无 `-CODE` 后缀 |
| `l04_uvm_standard.log` | UVM 1.2 | `UVM_ERROR @ <t>:` 逐条 + 末尾汇总非零 |
| `l05_vcs_native.log` | VCS | `Error-[NOA]` |
| `l06_questa_native.log` | Questa/ModelSim | `# ** Error: (vsim-3033)` |
| `l07_xcelium.log` | Xcelium | `xmsim: *E,TRNULLID:` |
| `l09_mixed_failure.log` | 混合 | UVM + `$fatal` |
| `l11_ansi_color.log` | UVM + ANSI 颜色 | `\x1b[31mUVM_ERROR @ ...\x1b[0m` |
| `l12_truncated.log` | 截断日志 | **只剩** `UVM_ERROR : 3` 汇总 |
| `l14_sva_fail.log` | VCS 旧式 | `Error: "tb.sv", 88: ... failed` |

不能判 FAIL（没有失败证据 / 无通用判据）：

| 文件 | 说明 |
|---|---|
| `l03_iverilog_vvp.log` | **矛盾日志**：同时有 `TEST PASSED` 和 `Mismatch at time 250`。`Mismatch` 是用户 `$display` 的任意文本，没有通用标准能可靠识别 —— 判 `NO_RESULTS` |
| `l08_cocotb_text.log` | cocotb 文本输出（该工具要的是 `results.xml`，不是文本） |
| `l10_all_pass.log` | `UVM_ERROR : 0` + `TEST PASSED` —— **全通过，不能误判** |
| `l13_vcd_pass.log` | `PASS: 1000 checks, 0 errors` |
| `l15_empty.log` | 空/仅空白 |

## 三个在探测中发现的真实问题

### ① 只认 Verilator（系统性漏报）

12 个含真实失败的日志里只有 2 个能识别（都是 Verilator）。其余 10 个全是
`NO_RESULTS`。

修法：加 `_scan_native_sim_errors()`，覆盖 VCS / Questa / Xcelium / iverilog
的原生行格式 + 任意 UVM 日志。

### ② ANSI 颜色码破坏行首锚定

CI 里模拟器默认带颜色输出：

```
\x1b[31mUVM_ERROR @ 300: uvm_test_top [CMP] mismatch\x1b[0m
```

`^\s*UVM_ERROR` 匹配不到。修法：扫描前先剥 ANSI 转义。

### ③ `UVM_ERROR : 0` 被判成 fatal（最坏的假阳性）

第一版把逐条报告和末尾汇总都算进去了：

```
UVM_ERROR @ 300: ... [CMP] mismatch      <- 逐条，真的失败了
UVM_ERROR :    0                         <- 汇总计数，零错误
```

于是 `l10_all_pass.log`（`UVM_ERROR : 0` + `TEST PASSED`）被判成 2 个 fatal。
**这是最坏的一类缺陷**：它让用户在**一次全绿回归**里看到失败，从而彻底
不信任这个工具。

修法：逐条模式只认 `@ <time>` 形式；`:` 后是纯数字的归汇总计数处理，
且**只有非零才算失败**。

## 刻意不做的

- 不识别 `Mismatch at time ...` / `FAIL: ...` 这类用户自定义文本。它们没有
  通用标准，误报风险远高于收益（见 `l03_iverilog_vvp.log` 的矛盾日志）。
- 不解析 UVM 的 `delivered=` / `fid_bad=` 项目专有字段 —— 那是
  `parse_uvm_log` 那个专用工具的职责，两者的适用面不同。

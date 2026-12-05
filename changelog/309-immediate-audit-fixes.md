# 309 · Immediate 三项外部审查修复（nan 绕过 / eval DoS / scp）

## 来源：外部代码审查（Immediate 优先级）

审查报告核实了三处正确性/安全问题，全部确认属实并修。

## 1. 字符串 "nan"/"inf" 绕过数值门禁（registry.py）

两处：

- **字符串转数字分支**（`float("nan")` 可解析）跳过了 `isfinite` 检查，让
  `min_fmax_mhz="nan"` 绕过所有数值门禁。危害：`actual < float("nan")` 恒为
  False，`x < NaN` 形式的门禁比较恒假 → 静默通过。**修**：转换后立即
  `isfinite` 校验，返回 `err_result`。
- **带 minimum/maximum 分支**的 `raise ValueError` 在 try 块外，会崩掉
  `call_tool`（调用方拿 Python 堆栈而非统一信封）。**修**：改 `return
  err_result`（带 `E010` 诊断码）。

实测四条路径（无 min/max + str'nan'、无 min/max + fltnan、有 min/max + fltnan、
有 min/max + str'nan'）全部返回结构化 `err_result`、`ok=False`，无一崩溃。

## 2. eval 指数 DoS（sv_iface_expand.py + vhdl_parser.py）

两处白名单字符集含 `*`，于是 `**` 能通过 `eval` —— 对抗性/畸形的位宽或范围
表达式 `9**9**9` 让 `eval` 挂死进程并耗尽内存（CPU/内存 DoS）。

**修**：两处改用 `core/lexer.py` 既有的 `eval_int_expr`（`ast.parse` + 白名单
BinOp 走查，`_SAFE_BINOPS` **不含 Pow**）。`9**9**9` 立即返回 None 降级，正常
表达式（`AW-1`/`AW*2+3`/`[AW-1:0]`）结果不变，未知标识符同样返回 None（不猜）。

## 3. scp 未带 RSA 标志 + 暂存路径竞态（eda/remote.py）

- `scp` 没接收 `FPGA_TOOLBOX_ALLOW_SSH_RSA` 的标志 —— 在**恰恰需要**该环境
  变量的老服务器上 scp 会挂掉。**修**：scp 与 ssh 并排构建，共用同一套可选
  RSA 标志。
- 脚本暂存到 `/tmp/$(basename "$SCRIPT")` **不含 TAG** —— 两个不同 TAG 的
  run 复用同名脚本会互相覆盖/竞态。**修**：暂存到
  `/tmp/${TAG}_$(basename "$SCRIPT")` 各 run 隔离。
- 顺带纠正注释 typo（`FPFA_` → `FPGA_TOOLBOX_`）。

## 引出的测试更新（test_security_coverage.py）

F-05 让 scp 与 ssh 共用 RSA 标志后，scp 命令改成通过 `SCP_CMD` 变量构建，
旧断言 `"scp -- "` 找的字面量不再出现，CI 全矩阵失败。**安全性质本身保留了**
（默认 `SCP_CMD="scp --"` 仍以 `--` 终止符结尾，调用处经 `$SCP_CMD` 展开）。
更新断言：默认 `SCP_CMD=` 行必须以 `scp --"` 结尾 + 脚本含 `$SCP_CMD`。

## 验证（以 GitHub Actions 为准）

```
run 47544759941 → conclusion=success, failed=[]
```

8/8 job 全过（含 zero-EDA / no-slang / Windows）。相关套件
test_sv_iface_expand / test_vhdl_support / test_eda_tools /
test_sv_parser_coverage / test_repo_and_sandbox_coverage /
test_security_coverage 全 PASS。

## 沉淀

1. **改生成式代码（f-string 拼 shell）要盯两类变量**：Python 变量用 `{x}`
   插值、shell 变量用 `$x` 保留——写成 `{REMOTE_SCRIPT}` 会让 Python 去
   找同名变量而 NameError（本次实测）。生成远程脚本改动后用 `bash -n` 验语法。
2. **安全断言耦合实现结构**：`"scp -- "` 这种字面量断言在重构（变量化）后会
   失效，即使安全性质没变。改生成逻辑时同步检查 security 套件的字面量断言。
3. **门禁比较必须防 NaN**：`x < NaN` 恒 False 是「静默通过」的典型来源，
   字符串形式的 nan/inf（`float("nan")`）和 float 形式都要在入口拦。

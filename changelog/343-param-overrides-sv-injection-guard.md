# 343 · emit_harness param_overrides 三层防护堵 SV 注入面

## 背景

审计续轮发现 `emit_harness` 的 `param_overrides` 值直接拼进生成的 SV 例化
参数（原代码 ` .{k}({v})` 的 f-string），构成**生成代码注入面**。

## 实测复现

- `W='8 /* , W=0 */ #parameter X=1 //'` → 注入成功，生成的
  `tb_dut_harness.sv` 里出现 `.W(8 /* , W=0 */ #parameter X=1 //)`，
  override 值串成新的 parameter 声明；
- 上游 `extract_interfaces` 原样透传字符串值：`W='8; $display("PWNED")'`
  实测进到 `applied_param_overrides`（未净化）；
- 值里的 `$display`/`;`/`//`/`/*`/`#`/`"`/换行都能改变生成代码结构。

## 修法（multi_port.render_harness，三层防护）

1. **参数名白名单**：`[A-Za-z_][A-Za-z0-9_$]*`（SV 标识符）；
2. **值拒危险字符**：`[;$#"\n\r]|//|/\*|\*/` —— 语句分隔符、系统任务
   美元符、指令符 `#`、字符串引号、换行、注释符；
3. **值 allowlist 兜底**：`[A-Za-z0-9_$`'\[\]{}().,+*/<>=!&|^~-]+` ——
   合法表达式字符全放行（位选字面量 `3'b101`、宏调用 `` (`MACRO) ``、
   运算符 `ADDR_W + 2`），其它一切拒绝；
4. **入口兜住**：`tool_emit_harness` 把 ValueError 转结构化错误，不冒泡
   成 MCP 传输层异常。

## 验证

- 5 个恶意值全拒（含两个实测注入成功的载荷 + `$display` 注入）；
- 5 个合法值不误伤：`16` / `ADDR_W + 2` / `3'b101` / `` (`SOME_MACRO) `` /
  `8'hFF`，生成产物正确（`.W(16)`、`.W(255)` 等）；
- 上游已净化的两个值（`bad-name` 进 `_unknown_param_overrides_` 回执、
  `8\n#parameter` 被重解析为 int 8）不构成缺口；
- ruff 全过、test_cocotb_harness 全 PASS。
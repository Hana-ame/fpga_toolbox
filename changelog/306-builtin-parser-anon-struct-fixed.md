# 306 · 修复 builtin 解析器匿名 inline struct 端口名解析错误

## 来源：修好 CI 前置失败后暴露的第三处真实失败

用户指出「CI 从来没过过」（60 次 0 success）。修 305 的两处失败后，CI 的
`no slang` job 才**首次跑到** `SV interface and struct member expansion`
步骤——之前它总在更早的 `Project compile context` 步骤就失败（显示为 `-`
跳过）。这一步暴露了 builtin 解析器的真实 bug。

## CI 矩阵证据

`gh run view --json jobs` 显示 6 个 test job 里**只有 `no slang` 失败**这一步，
其余 5 个（含 zero-EDA、windows、py3.13）全 ✓：

```
test (ubuntu-latest, py3.11, zero EDA tools)  → 该步骤未跑到（前一步失败）
test (ubuntu-24.04, py3.10)                   → ✓ SV interface and struct member expansion
test (ubuntu-latest, py3.11, no slang)        → ✗ SV interface and struct member expansion
test (windows-latest, py3.13)                 → ✓
test (ubuntu-latest, py3.13)                  → ✓
test (ubuntu-latest, py3.11)                  → ✓
```

## 根因：builtin 解析器把匿名 struct 的 body 当成端口名来源

匿名 inline struct 端口：

```systemverilog
module sp (input logic clk,
  input struct packed { logic en; logic [2:0] mode; } cfg,
  output logic [7:0] y);
```

`SVModuleParser._parse_ansi` 的类型前缀循环遇到 `struct`/`packed` 后停在 `{`，
走 `break`。随后的 `tail_idents` 循环把 struct body 里的 `logic`/`en`/`mode`
和真正的端口名 `cfg` 全收进去，`name_tok = tail_idents[-1]` 本该是 `cfg`——
但实测 builtin 解析成 **`logic`**（端口名取成 body 里的类型关键字），
`cfg` 丢失。

修前实测 builtin 后端：

```
builtin ports: [('clk',...), ('logic','struct::packed::logic::en',0), ('y',...)]
struct_ports = {}          # 端口名错了，struct 展开也跟着为空
```

## 修法

`_parse_ansi` 的类型前缀循环加 `struct` 分支：跳过整个 `{...}` body（
`_split_top` 已保证本 item 内 `{}` 配平），跳完后 `idx` 指向 `}` 之后的
端口名。匿名 struct 位宽纯文本无法求值（= 各字段之和），按 typedef 端口
既有约定记 `width=0`（「未解析」），避免下游按 1-bit 生成错宽度。

修后实测 builtin 后端：

```
builtin ports: [('clk',...), ('cfg','input','struct',0), ('y',...)]
```

端口名 `cfg` 正确，端到端 `struct_ports.cfg.fields == [en, mode]`。

## 验证

| 环境 | 测试 | 结果 |
|---|---|---|
| zero-EDA | sv_parser_coverage / sv_iface_expand / iface_binding / rtl_variants / project_context | 全 PASS |
| 有 slang（本机）| 全量 pytest | 520 passed |

## 沉淀

1. **修好前置失败会暴露下游隐藏失败。** `no slang` job 之前总在
   `Project compile context` 就挂，SV interface 步骤从没真正跑过——修好前者
   才让它第一次跑到后者，暴露了 builtin 匿名 struct 的 bug。**降级矩阵的
   每一步都要真跑过才算验证**。
2. **本地全绿仍可能藏着矩阵特有失败。** 本机有 slang，`auto` 后端走 slang
   路径，builtin 的匿名 struct bug 在本机全量测试里永远不触发——只有 CI 的
   no-slang job 会走到。
3. **同一条审计项要在每个后端验证。** 审计二.2「struct packed 展开」我之前
   只验了 slang 后端（291/301），builtin 后端其实一直坏的——多后端工具的
   每条功能都要在后端矩阵里各验一遍。

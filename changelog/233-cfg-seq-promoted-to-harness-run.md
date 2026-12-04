# 233 · `cfg_seq` 提升到 `harness_run` 顶层：每步配置都能被观测

## 来源：232 的回退结论指出的正确设计

232 回退时记了：

> 让两者协调需要把 `cfg_seq` 从"接口驱动 task 内"挪到 `harness_run()`
> 顶层，在 `fork` 之前执行——但这会改变现有 `fork/join` 的并发语义。

本轮按这个更清晰的设计**做成了**。

## 回退根因的再确认

232 里 `cfg_seq` 写在 `cfg` 分支，而 `cfg_mode` 被归入 `ctrl_status` 接口
（因它同时有 start/done），走的是 `ctrl_status` 分支 → `cfg_seq` 完全
没生效，`h_cfg_mode` 恒为保活的 `1'b1`。

本轮把它提到 `harness_run()` 顶层（`fork` 之前顺序执行），不再依赖
"哪个接口承载 cfg 口"。

## 三处改动

### 1. `harness_run()` 里插入 cfg_seq 驱动（fork 之前）

```systemverilog
task automatic harness_run();
  ...
  fork
    drive_ctrl_status_default();
    drive_handshake_out();
  join
  // ---- cfg_seq: ordered configuration steps ----
  h_cfg_mode <= 0;
  repeat (6) @(posedge clk);
  $display("HARNESS_CFG_OBS step=0 name=m0 out_data=%0h", h_out_data);
  ...
endtask
```

**为什么驱动赋值必须在 task 内**：`<=` 是过程赋值，放在 task 外的 module
顶层是非法的（实测 `Invalid module instantiation` / `syntax error`）。
第一次我把驱动放到了 `endtask` 之后，就是这个错。

### 2. `ctrl_status` 分支不再保活 cfg 口

```python
_held = [pn for pn in rm.values()
         if ... and not (_has_seq and _is_cfg_p(pn))]
```

否则 `_held` 的 `h_cfg_mode <= 1'b1;` 会把 cfg_seq 的每一步都顶掉
（实测 cfg_seq 因此完全失效，`cfg_mode` 恒为 1）。

### 3. 观测收集覆盖接口输出

观测源有两类，旧实现只看第一类：

- `observe` binding 里的输出（struct 端口按字段）
- **接口里的输出**（`how == "iface"`）—— `out_data`/`out_valid` 属于
  handshake 接口，不在 observe binding 里

只看第一类会让 `_obs` 为空、一个观测都不打印。`valid`/`ready`/`done`/
`busy` 是握手信号，单独看没意义，排除。

## 端到端验证

fixture：`out_data` 直接跟随 `cfg_mode`（0→AA, 1→BB, else→CC）：

```
HARNESS_CFG_OBS step=0 name=m0 out_data=aa
HARNESS_CFG_OBS step=1 name=m1 out_data=bb
HARNESS_CFG_OBS step=2 name=m2 out_data=cc
HARNESS_DONE module=seqobs3 checks=2 unverified=0 drives=0 errs=0
```

**三步依次观测到三种模式的数据** —— 232 回退的缺口已闭环。这正是审计
P0 第二条「先配寄存器 → 再观测数据流」的完整形态。

## 测试

更新 `test_cfg_seq_drives_configuration_sequence`：

- 断言**只在 `harness_run` task 边界内**找驱动（fork 里各 drive_* task
  内也有一处同名赋值，用 task 边界限定才精确）；
- 三步按序 `0/1/2` + 每步 `hold_cycles`。

**注入验证**：把顶层 cfg_seq 驱动禁用（`pass`）→ 测试立刻红；复原 → 绿。

## 沉淀

1. **上一轮的回退结论是对的，但执行要分两步。** "提到顶层"这个方向
   232 就想到了，但真正做时暴露了三个执行细节（驱动赋值必须在 task 内、
   held 保活会顶掉 cfg_seq、观测要覆盖接口输出）。**方向对 ≠ 一蹴而就**。
2. **过程赋值 `<=` 只能出现在过程块（task/initial/always）里。** 这是
   SystemVerilog 的硬约束，生成代码时最容易踩——模块顶层只能用 `assign`
   （连续赋值）。两类赋值的边界要牢记。
3. **反向断言防住了两机制互相覆盖。** `cfg_seq` 与 `cfg_values` 都能驱动
   同一个口，断言"静态形式仍只赋值一次"防止它们互相踩。

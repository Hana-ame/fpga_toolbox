# 316 · 审计 7 处 except-pass：全部有意设计，补全 2 处缺失说明

## 来源：外部审查仓库卫生项

外部审查说：静态分析显示**零裸 `except:`、零 shell=True、零不安全 yaml.load**
（这很好），但仍有 **7 处 `except Exception: pass`**（在 emitters/multi_port.py、
iface_extractor.py、mutation_runner.py、repo_indexer.py），值得审计以确保它们
不掩盖真实错误，或收窄到特定异常类型。

## 审计结果：7 处全部是有意设计的宽降级

逐个读了 7 处，**没有一处是"掩盖真实错误"**——全部带 `# noqa: BLE001`，其中
5 处本来就有中文说明注释，说明为何吞异常：

| 位置 | 吞异常的理由（原注释）|
|---|---|
| `emitters/multi_port.py:2592` | filelist 坏不该阻断 harness |
| `emitters/multi_port.py:2630` | 依赖解析失败不阻断单文件 harness |
| `mutation_runner.py:580` | 进度回调失败不能杀死变异测试 |
| `repo_indexer.py:376` | 损坏的缓存静默重建 |
| `repo_indexer.py:686` | 清缓存失败不该影响索引结果 |

剩下 **2 处无注释**（本轮补全）：

- `iface_extractor.py:1186` — struct typedef 收集循环。单个文件解析失败只让
  `struct_ports` 少一项，不改变其它端口的判定。
- `repo_indexer.py:1109` — 端口方向/位宽补全循环。失败时 `_widths`/`_ins`/
  `_outs` 留空，不影响模块发现与依赖闭包等主结论。

两处都在「尽力收集，单个文件坏不阻断整体」的循环里——设计合理，但**零可见性**
（连一句为何吞都没有），与仓库其余 5 处不一致。

## 改动

给这 2 处补上说明注释，讲清「吞的是什么、吞掉的影响范围为何可接受」。**没有**
引入新诊断管道（那会改变返回结构、波及调用方），只补注释——与其余 5 处保持一致。

## 验证

| 检查 | 结果 |
|---|---|
| 语法 compileall（两文件）| OK |
| test_sv_parser_coverage / test_repo_and_sandbox_coverage / test_iface_binding_coverage | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47620849152`）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **审计 `except: pass` 的关键是「吞掉的影响范围」而非「吞本身」。** 这 7 处
   吞的都是**辅助信息的收集**（struct 字段、端口位宽/方向、缓存、进度回调），
   失败时下游按缺省处理，不影响模块发现/依赖闭包/主结论。若吞的是主结论
   本身，那才是掩盖真实错误。
2. **`# noqa: BLE001` 该配一句理由。** noqa 压掉告警但不解释为什么可接受，
   后来者审计时只能逐个重新推导。一句话理由让「有意降级」和「偷懒吞异常」
   可区分。
3. **7 处全部合理说明这项卫生债已清零。** 外部审查把这列为待办，实测确认
   全部是有意降级 + 现在都有据可查——这项可以从待办里划掉。

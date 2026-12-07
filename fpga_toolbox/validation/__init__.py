"""验证执行域：生成测试台、跑仿真/变异、审计覆盖率、自审反伪。

按流程阶段，这是**验证执行 + 验证质量闭环**：RTL 准备好之后，生成测试台 →
跑仿真/变异 → 看覆盖率 → 自审「是不是假通过」。

模块：
  * ``tb_emitter``         —— 生成 SystemVerilog 测试台 / cocotb harness
  * ``tb_linter``          —— 测试台 lint（只 $display 不判定等反模式）
  * ``self_auditor``       —— 反伪通过自审（audit_harness）
  * ``mutation_runner``    —— 变异测试（killed/survived 分数）
  * ``suggest_mutations``  —— 变异点建议
  * ``coverage_gate``      —— 覆盖率门禁

**兼容性**：旧路径 ``fpga_toolbox.tb_emitter`` 等仍是转发 shim，全库既有
import 零改动。新代码请直接 import ``fpga_toolbox.validation.*``。
"""

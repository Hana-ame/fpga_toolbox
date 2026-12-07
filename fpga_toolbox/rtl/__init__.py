"""RTL 前处理域：读懂设计文件、提取接口、定位工程上下文。

按流程阶段，这是**前处理（RTL 侧）**：任何验证/仿真/综合之前，先要把工程师写的
RTL 翻译成机器能算的结构，并搞清「这是哪个工程、依赖哪些文件」。

模块：
  * ``iface_extractor``    —— 从 RTL 提取接口（时钟/复位/总线/握手）
  * ``canonical_iface``    —— 接口规范化（各协议归一到统一表示）
  * ``generic_iface``      —— 通用接口分类（cfg/ctrl 等非标准总线）
  * ``project_context``    —— 工程上下文（根目录/filelist/defines）
  * ``repo_indexer``       —— 仓库索引 + 依赖解析
  * ``vendor_stub``        —— 厂商 IP 的桩生成
  * ``vhdl_parser``        —— VHDL 解析（与 SV 并列的输入语言）
  * ``constraint_lint``    —— XDC/SDC 约束 lint（也是 RTL 侧输入的检查）

**兼容性**：旧路径 ``fpga_toolbox.iface_extractor`` 等仍是别名 shim（见
`_compat_shim`），全库既有 import 零改动，monkeypatch 旧路径仍生效。
新代码请直接 import ``fpga_toolbox.rtl.*``。
"""

"""门禁配置清单（代码与门禁单向解耦）。

本文件集中声明所有需要向 Layer 4 覆盖率门禁报备的特殊函数：
  * ``TOOL_GATED_FUNCTIONS``：依赖外部 EDA 二进制（如 ``slang`` / ``yosys``）才可达的函数。
  * ``COVERAGE_EXEMPT_FUNCTIONS``：结构性不可在进程内覆盖的胶水函数（必须附明理由）。

设计原则（单向依赖 ``scripts/ -> fpga_toolbox/``）：
  * 业务包 ``fpga_toolbox/`` 禁止定义或导入任何门禁装饰器（如 ``@_requires_tool`` /
    ``@_coverage_exempt``），对门禁保持零感知。
  * 本清单的每一项都会由 ``scripts/check_requires_tool.py --strict`` 反向核验：
    目标函数必须真实存在（防止重命名后残留死条目），且 ``TOOL_GATED_FUNCTIONS`` 中
    每个函数的函数体必须包含真实的外部工具调用证据（防止稀释覆盖率分母）。
"""

from __future__ import annotations

from typing import Dict, Tuple

#: 依赖外部 EDA 二进制的函数："<仓库相对路径>:<函数名>" -> (所需可执行文件名, ...)
#: 嵌套函数自动继承外层函数的工具需求（如 _parse_with_slang 内的 _walk）。
TOOL_GATED_FUNCTIONS: Dict[str, Tuple[str, ...]] = {
    "fpga_toolbox/core/slang_backend.py:_run_slang_raw": ("slang",),
    "fpga_toolbox/core/slang_backend.py:_run_slang": ("slang",),
    "fpga_toolbox/core/slang_backend.py:_parse_with_slang": ("slang",),
    "fpga_toolbox/core/slang_backend.py:slang_instantiation_targets": ("slang",),
    "fpga_toolbox/core/slang_backend.py:slang_mutation_targets": ("slang",),
    "fpga_toolbox/eda/cdc.py:tool_detect_cdc": ("yosys",),
}

#: 进程内结构性不可达的胶水函数："<仓库相对路径>:<函数名>" -> 豁免理由
COVERAGE_EXEMPT_FUNCTIONS: Dict[str, str] = {
    "fpga_toolbox/_compat_shim.py:run_impl_main": (
        "subprocess-only shim __main__ runner (never executed in-process)"
    ),
}

#: 禁止回流到生产包 fpga_toolbox/ 的门禁专用符号（由 check_requires_tool.py 强制拦截）
FORBIDDEN_GATE_SYMBOLS: Tuple[str, ...] = (
    "_requires_tool",
    "_REQUIRES_TOOL_ATTR",
    "_coverage_exempt",
)

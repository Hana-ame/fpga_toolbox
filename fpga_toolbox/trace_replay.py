"""兼容 shim：`trace_replay` 的实现已移至 `fpga_toolbox.report.trace_replay`。

这是**别名 shim**，不是转发：执行末尾会调用 `install_alias()` 把
`sys.modules["fpga_toolbox.trace_replay"]` 替换成实现模块对象本身。因此
`import fpga_toolbox.trace_replay as m` 拿到的就是实现模块，**monkeypatch 旧路径属性
也会作用到实现**（与移动前同一文件时行为逐字节等价）。

为什么不能用「import * + re-export」的转发 shim：测试会 `_sa.tool_lint_tb = stub`
打桩旧路径，若 shim 与实现是两个对象，patch 只改 shim 属性、影响不到实现，
测试会静默测个寂寞（实测 test_regression 的 E040 用例就是这么红的）。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.trace_replay import ...`（含直接 import 私有名）零改动仍工作。
新代码请直接 import `fpga_toolbox.report.trace_replay`。
"""

from __future__ import annotations

from fpga_toolbox.report.trace_replay import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字，显式补齐，
# 让 `from fpga_toolbox.trace_replay import <私有名>` 在别名替换前后都能解析。
from fpga_toolbox.report.trace_replay import annotations  # noqa: F401
from fpga_toolbox.report.trace_replay import gzip  # noqa: F401
from fpga_toolbox.report.trace_replay import json  # noqa: F401
from fpga_toolbox.report.trace_replay import re  # noqa: F401
from fpga_toolbox.report.trace_replay import dataclass  # noqa: F401
from fpga_toolbox.report.trace_replay import field  # noqa: F401
from fpga_toolbox.report.trace_replay import Path  # noqa: F401
from fpga_toolbox.report.trace_replay import Any  # noqa: F401
from fpga_toolbox.report.trace_replay import Dict  # noqa: F401
from fpga_toolbox.report.trace_replay import List  # noqa: F401
from fpga_toolbox.report.trace_replay import Optional  # noqa: F401
from fpga_toolbox.report.trace_replay import Set  # noqa: F401
from fpga_toolbox.report.trace_replay import Tuple  # noqa: F401
from fpga_toolbox.report.trace_replay import _VAR_RE  # noqa: F401
from fpga_toolbox.report.trace_replay import _SCOPE_RE  # noqa: F401
from fpga_toolbox.report.trace_replay import _UPSCOPE_RE  # noqa: F401
from fpga_toolbox.report.trace_replay import _ENDDEFS_RE  # noqa: F401
from fpga_toolbox.report.trace_replay import _TIMESCALE_RE  # noqa: F401
from fpga_toolbox.report.trace_replay import _CHANGE_RE  # noqa: F401
from fpga_toolbox.report.trace_replay import _BUS_RE  # noqa: F401
from fpga_toolbox.report.trace_replay import SignalTrace  # noqa: F401
from fpga_toolbox.report.trace_replay import TraceCapture  # noqa: F401
from fpga_toolbox.report.trace_replay import parse_vcd_traces  # noqa: F401
from fpga_toolbox.report.trace_replay import _resolve_scope  # noqa: F401
from fpga_toolbox.report.trace_replay import _in_scope  # noqa: F401
from fpga_toolbox.report.trace_replay import find_clock_edges  # noqa: F401
from fpga_toolbox.report.trace_replay import sample_at_edges  # noqa: F401
from fpga_toolbox.report.trace_replay import find_multi_clock_edges  # noqa: F401
from fpga_toolbox.report.trace_replay import infer_ports_and_module  # noqa: F401
from fpga_toolbox.report.trace_replay import classify_captured  # noqa: F401
from fpga_toolbox.report.trace_replay import build_trace_record  # noqa: F401
from fpga_toolbox.report.trace_replay import write_trace_json  # noqa: F401
from fpga_toolbox.report.trace_replay import read_trace_json  # noqa: F401
from fpga_toolbox.report.trace_replay import render_replay_driver  # noqa: F401
from fpga_toolbox.report.trace_replay import _sv_literal  # noqa: F401
from fpga_toolbox.report.trace_replay import write_streaming_vectors  # noqa: F401
from fpga_toolbox.report.trace_replay import parse_replay_observed  # noqa: F401
from fpga_toolbox.report.trace_replay import _is_undef  # noqa: F401
from fpga_toolbox.report.trace_replay import compare_replay_observed  # noqa: F401
from fpga_toolbox.report.trace_replay import tool_trace_replay  # noqa: F401

from fpga_toolbox._compat_shim import install_alias
install_alias("fpga_toolbox.trace_replay", "fpga_toolbox.report.trace_replay")

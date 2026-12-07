"""兼容转发 shim：真实实现已移至 `fpga_toolbox.report.trace_replay`。

见 `fpga_toolbox.report.__init__` 的说明。本文件**只做转发**，让全库既有的
`from fpga_toolbox.trace_replay import ...`（含测试直接 import 私有名）**零改动**仍工作。
新代码请直接 import `fpga_toolbox.report.trace_replay`。
"""

from fpga_toolbox.report.trace_replay import *  # noqa: F401,F403

# `import *` 不导出下划线私有名 / 常量 / 该模块 import 进来的名字（如 waveform_diag
# 命名空间里也有 _ready_of），但既有调用方会直接 import 它们，故按实现文件顶层
# 绑定的**全部**名字（def/class/常量/import 进来的）显式 re-export。AST 枚举，勿手改。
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

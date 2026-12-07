"""兼容 shim：`trace_replay` 的实现已移至 `fpga_toolbox.report.trace_replay`。

这是**别名 shim**（不是转发）：执行 `install_alias()` 把
`sys.modules["fpga_toolbox.trace_replay"]` 换成实现模块对象本身，`import fpga_toolbox.trace_replay
as m` 拿到的就是实现模块，**monkeypatch 旧路径属性也作用到实现**。详见
`fpga_toolbox/_compat_shim.py`。

全库既有 `from fpga_toolbox.trace_replay import ...` 零改动仍工作。新代码直接 import
`fpga_toolbox.report.trace_replay`。
"""
# 直接运行本 shim 时（`python fpga_toolbox/trace_replay.py ...`），sys.path[0] 是
# fpga_toolbox/ 而非 repo root，下面的 fpga_toolbox.* import 会 ModuleNotFoundError
# （CI 实测）。故在任何 fpga_toolbox import 之前先把 repo root 插进 sys.path。
# 这必须位于顶部 import 之前，故本文件顶部 import 触发 E402 —— 由 pyproject 的
# per-file-ignores 针对本 shim 显式豁免（与 tests/* 豁免 E501 同一机制）。
from __future__ import annotations  # noqa: E402

import sys as _sys  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

from fpga_toolbox._compat_shim import install_alias  # noqa: E402
from fpga_toolbox.report.trace_replay import *  # noqa: F401,F403,E402
from fpga_toolbox.report.trace_replay import (
    _BUS_RE,  # noqa: F401
    _CHANGE_RE,  # noqa: F401
    _ENDDEFS_RE,  # noqa: F401
    _SCOPE_RE,  # noqa: F401
    _TIMESCALE_RE,  # noqa: F401
    _UPSCOPE_RE,  # noqa: F401
    _VAR_RE,  # noqa: F401
    Any,  # noqa: F401
    Dict,  # noqa: F401
    List,  # noqa: F401
    Optional,  # noqa: F401
    Path,  # noqa: F401
    Set,  # noqa: F401
    SignalTrace,  # noqa: F401
    TraceCapture,  # noqa: F401
    Tuple,  # noqa: F401
    _in_scope,  # noqa: F401
    _is_undef,  # noqa: F401
    _resolve_scope,  # noqa: F401
    _sv_literal,  # noqa: F401
    annotations,  # noqa: F401
    build_trace_record,  # noqa: F401
    classify_captured,  # noqa: F401
    compare_replay_observed,  # noqa: F401
    dataclass,  # noqa: F401
    field,  # noqa: F401
    find_clock_edges,  # noqa: F401
    find_multi_clock_edges,  # noqa: F401
    gzip,  # noqa: F401
    infer_ports_and_module,  # noqa: F401
    json,  # noqa: F401
    parse_replay_observed,  # noqa: F401
    parse_vcd_traces,  # noqa: F401
    re,  # noqa: F401
    read_trace_json,  # noqa: F401
    render_replay_driver,  # noqa: F401
    sample_at_edges,  # noqa: F401
    tool_trace_replay,  # noqa: F401
    write_streaming_vectors,  # noqa: F401
    write_trace_json,  # noqa: F401
)

install_alias("fpga_toolbox.trace_replay", "fpga_toolbox.report.trace_replay")


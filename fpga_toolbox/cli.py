"""
模块目的：统一 CLI 入口，把 TOOL_REGISTRY 里的每个原子工具自动映射为子命令与原生 --参数。
发生了什么：
  1. 支持 `python3 -m fpga_toolbox <tool_name> --param value` 与 `fpga-toolbox <tool_name> --param value`，
     不再需要 `.cli` 前缀和 `call --args '{...}'`。
  2. 提供 run_single_tool() 供 tools/*.py 单文件直接运行（`python3 fpga_toolbox/tools/iface_extractor.py --rtl-file ...`）。
  3. object/array 类型参数支持 `@file.json`（从文件读 JSON）、空格分隔多项或行内 JSON 字符串。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .registry import TOOL_REGISTRY, call_tool, list_tool_schemas


def _parse_json_or_file(raw: str) -> Any:
    """支持 `@path.json` 从文件读取 JSON，或直接解析行内 JSON 字符串。

    `@file` 非法 UTF-8 时给出可读错误而不是堆栈冒泡：用户可能拿到别的工具
    导出的 GBK/latin-1 JSON。这里捕获解码异常，抛 ``ValueError`` —— 与
    ``json.JSONDecodeError``（也是 ``ValueError`` 子类）同族，调用方/CLI 的
    既有错误路径能一致处理。

    `@file` 指向的路径不存在时，旧实现让 ``FileNotFoundError``（``OSError``
    子类）直接冒泡成 Python 堆栈 —— 这与「非法 UTF-8」是同一类用户输入错误
    （路径打错 / 文件被删 / 相对路径不对），理应得到同构的可读错误。这里一并
    归一成 ``ValueError``，让 ``main()`` 的 ``except ValueError`` 能接住。
    """
    if raw.startswith("@"):
        path = raw[1:]
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"@{path} is not valid UTF-8 ({exc}); re-export it as UTF-8 "
                "before passing it via @file."
            ) from exc
        except OSError as exc:
            raise ValueError(
                f"@{path} could not be read ({exc}); check the path exists and "
                "is a readable file."
            ) from exc
    return json.loads(raw)


def _add_schema_args(parser: argparse.ArgumentParser, schema: Dict[str, Any]) -> None:
    """根据工具的 inputSchema 自动注册原生 --kebab-case 与 --snake_case 命令行参数。"""
    props = schema.get("properties", {})
    required = set(schema.get("required", []))
    for name, meta in props.items():
        ptype = meta.get("type", "string")
        kebab = "--" + name.replace("_", "-")
        flags = [kebab] if kebab == f"--{name}" else [kebab, f"--{name}"]
        is_req = name in required

        if ptype == "boolean":
            parser.add_argument(
                *flags,
                dest=name,
                action=argparse.BooleanOptionalAction,
                default=None,
                help=f"布尔参数 {name}",
            )
        elif ptype == "array":
            parser.add_argument(
                *flags,
                dest=name,
                nargs="+",
                required=is_req,
                default=None,
                help=f"列表参数 {name}（支持空格分隔多项或 @file.json）",
            )
        elif ptype == "object":
            parser.add_argument(
                *flags,
                dest=name,
                required=is_req,
                default=None,
                help=f"JSON 对象参数 {name}（支持 @file.json 或行内 JSON）",
            )
        elif ptype in ("integer", "number"):
            # 数值型必须按 schema 声明确实转成 int/float。旧实现把除
            # boolean/array/object 之外的一切都当字符串，于是
            #   run_formal --timeout 60
            # 传下去的是 '60'，工具内部 subprocess.run(timeout='60') 会在
            # `timeout + 某浮点` 处抛
            #   TypeError: unsupported operand type(s) for +: 'float' and 'str'
            # —— CLI 直接给出无意义的内部异常，而不是正常执行。
            # 用 type= 让 argparse 自己转换并在非法输入时报可读错误。
            parser.add_argument(
                *flags,
                dest=name,
                type=(int if ptype == "integer" else float),
                required=is_req,
                default=None,
                help=f"{'整数' if ptype == 'integer' else '浮点'}参数 {name}",
            )
        else:
            parser.add_argument(
                *flags,
                dest=name,
                required=is_req,
                default=None,
                help=f"字符串参数 {name}",
            )


def _extract_params(ns: argparse.Namespace, schema: Dict[str, Any]) -> Dict[str, Any]:
    """将 argparse 解析结果按 inputSchema 还原为工具函数的关键字参数字典。"""
    props = schema.get("properties", {})
    params: Dict[str, Any] = {}
    for name, meta in props.items():
        val = getattr(ns, name, None)
        if val is None:
            continue
        ptype = meta.get("type", "string")
        if ptype == "object":
            params[name] = _parse_json_or_file(val)
        elif ptype == "array":
            # 若只传了单个 @file.json 或 '[...]' 字符串则按 JSON 解析，否则保留列表
            if len(val) == 1 and (val[0].startswith("@") or val[0].startswith("[")):
                params[name] = _parse_json_or_file(val[0])
            else:
                params[name] = val
        else:
            params[name] = val
    return params


def run_single_tool(tool_name: str, argv: Optional[List[str]] = None) -> int:
    """
    对外接口：供单个工具文件（tools/*.py）直接作为脚本运行时调用。
    示例：`python3 fpga_toolbox/tools/iface_extractor.py --rtl-file ./dut.sv`
    """
    meta = TOOL_REGISTRY[tool_name]
    p = argparse.ArgumentParser(prog=tool_name, description=meta["description"])
    _add_schema_args(p, meta["inputSchema"])
    ns = p.parse_args(argv)
    # 与 main() 同构：@file 读取失败（路径不存在 / 非 UTF-8）、行内 JSON 语法错
    # 都会从 _extract_params 抛 ValueError。单独以脚本方式调用工具模块时（
    # `python3 -m fpga_toolbox.protocol_tb_emitter --rtl-file @bad.json`）若不接，
    # 用户拿到的是裸 Python 堆栈，而同样的输入走 main() 得到的是结构化错误 ——
    # 同一个函数、两种入口、两种体验。
    try:
        params = _extract_params(ns, meta["inputSchema"])
    except ValueError as exc:
        print(json.dumps({
            "ok": False, "tool": tool_name, "data": {}, "diagnostics": [],
            "error": f"Invalid argument: {exc}",
        }, indent=2, ensure_ascii=False))
        return 1
    res = call_tool(tool_name, params)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["ok"] else 1


def main(argv: Optional[List[str]] = None) -> int:
    """
    包级 CLI 主入口：支持 `python3 -m fpga_toolbox <tool_name> --参数 值`
    以及 `list` / `schemas` 辅助查询命令。
    """
    from . import __version__

    p = argparse.ArgumentParser(
        prog="fpga-toolbox",
        description="FPGA 原子化验证工具箱：直接用 `python3 -m fpga_toolbox <工具名> --参数 值` 调用。",
    )
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="列出全部可用原子工具")
    sub.add_parser("schemas", help="导出全部工具的 MCP / Function-Calling JSON Schema")
    _serve = sub.add_parser(
        "serve-mcp",
        help="启动 MCP (JSON-RPC 2.0) 服务，供 Agent 客户端接入（零外部依赖）",
    )
    # --http 走 Streamable HTTP 传输，其余默认 stdio。
    _serve.add_argument("--http", action="store_true",
                        help="用 Streamable HTTP 传输（单端点 POST /mcp）而非 stdio")
    _serve.add_argument("--host", default="127.0.0.1",
                        help="HTTP 监听地址（默认 127.0.0.1，仅本机）")
    _serve.add_argument("--port", type=int, default=8815,
                        help="HTTP 监听端口（默认 8815）")
    # 每个工具同时注册为一级子命令，参数由 inputSchema 自动生成
    for tname, meta in TOOL_REGISTRY.items():
        tp = sub.add_parser(tname, help=meta["description"])
        _add_schema_args(tp, meta["inputSchema"])

    ns = p.parse_args(argv)
    if ns.cmd == "list":
        print(json.dumps(sorted(TOOL_REGISTRY), indent=2, ensure_ascii=False))
        return 0
    if ns.cmd == "schemas":
        print(json.dumps(list_tool_schemas(), indent=2, ensure_ascii=False))
        return 0
    if ns.cmd == "serve-mcp":
        # 注意：这条分支必须在 TOOL_REGISTRY[ns.cmd] 之前返回。
        # serve-mcp 不是原子工具，查注册表会 KeyError。
        # 必须把 --http/--host/--port 透传给 mcp_main —— 传 [] 会把它们全丢掉
        # （实测 `serve-mcp --http --port 8899` 被当未知参数拒绝）。
        from .mcp_server import main as mcp_main

        mcp_argv = []
        if ns.http:
            mcp_argv += ["--http"]
        mcp_argv += ["--host", ns.host, "--port", str(ns.port)]
        return mcp_main(mcp_argv)

    meta = TOOL_REGISTRY[ns.cmd]
    # 参数抽取（含 @file 读取/JSON 解析）可能失败（非 UTF-8 文件、JSON 语法错）。
    # 这里包一层，让它输出与工具信封同构的结构化错误 + 退出码 1，
    # 而不是让 Python 堆栈直接冒泡给用户（实测 @file 非 UTF-8 会冒泡堆栈）。
    try:
        params = _extract_params(ns, meta["inputSchema"])
    except ValueError as exc:
        print(json.dumps({
            "ok": False, "tool": ns.cmd, "data": {}, "diagnostics": [],
            "error": f"Invalid argument: {exc}",
        }, indent=2, ensure_ascii=False))
        return 1
    res = call_tool(ns.cmd, params)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

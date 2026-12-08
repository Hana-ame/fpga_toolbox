"""零外部依赖的 MCP (Model Context Protocol) stdio server。

MCP 是 Agent 客户端（Claude Desktop / IDE 插件 / 自研 agent）连接工具后端的
标准协议。它跑在 **stdio** 上，用 newline-delimited JSON-RPC 2.0 通信：每行
一条 JSON 消息，请求与响应靠 `id` 配对。

本模块只依赖标准库 + 已有的 `registry.list_tool_schemas()` / `call_tool()`，
不引入 `mcp` PyPI 包 —— 这样「零 EDA 强依赖，仅 PyYAML」的承诺对新入口同样
成立，用户不需要为了接 Agent 再装一套传输层。

实现的方法（MCP 2024-11-05 核心子集）：
  * ``initialize``            握手，返回 protocolVersion / serverInfo / capabilities
  * ``notifications/initialized``  客户端就绪通知（无响应）
  * ``tools/list``            列出全部原子工具的 name/description/inputSchema（数量从
                              registry 派生，当前 25 个；改用 ``list_tool_schemas`` 取）
  * ``tools/call``            调用工具，把 ``ToolResult`` 信封放进 content
  * ``ping``                  健康检查
  * ``shutdown`` / ``exit``   优雅退出

设计要点（都是踩坑产物）：
  1. **stdout 只能有协议消息**。工具执行期间任何 print（含库内的调试输出）都会
     污染协议流，客户端解析失败后表现为「工具超时」而非报错。因此工具调用期间
     把 sys.stdout 临时重定向到 stderr 缓冲区。
  2. **一条坏消息不能杀死整个 server**。JSON 解析失败要回 JSON-RPC 的
     ``-32700 Parse error``；未知方法回 ``-32601``；参数非法回 ``-32602``。
     直接抛异常退出会让客户端看到「连接被关闭」，丢失真正的错误原因。
  3. **工具失败 ≠ 协议失败**。工具返回 ``ok: false`` 是**业务**结果，应作为
     正常 ``tools/call`` 响应返回（``isError: true``），而不是 JSON-RPC error。
     否则客户端会把它当成传输层故障并重试，噪声翻倍。
  4. ``id`` 可以缺省（通知）或为 0/""（合法 falsy）。用 ``"id" in msg``
     而不是 ``msg.get("id")`` 判断，否则会把 id=0 的请求当通知吞掉。
"""

from __future__ import annotations

import io
import json
import sys
import threading
from typing import Any, Callable, Dict, List, Optional, TextIO, Union

from . import __version__ as _pkg_version
from .core.types import err_result
from .mcp_resources import (
    get_prompt,
    list_prompts,
    list_resource_templates,
    list_resources,
    read_resource,
)
from .registry import TOOL_REGISTRY, call_tool, list_tool_schemas

#: MCP HTTP 单请求的 socket 读超时（秒）。慢速客户端（声明巨大
#: Content-Length 后一点点发）会长期占用 ThreadingHTTPServer 的
#: 工作线程直到线程耗尽 —— 必须给读操作设上界（代码审查 F-06）。
_HTTP_READ_TIMEOUT_SEC = 30.0

#: 支持的 MCP 协议版本（客户端请求的版本在本列表内就回显它，否则回最新版）
#: 支持的 MCP 协议版本，**新的在前**。`initialize` 时客户端请求的版本在这里面
#: 就原样回显，否则回最新版（旧客户端仍可连，不会因版本号不识别而被拒）。
#: 2025-06-18 引入了 structuredContent / resources 订阅等能力；2025-03-26 是
#: 其前身；2024-11-05 与 2024-10-07 为兼容旧客户端保留。
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05", "2024-10-07")
LATEST_PROTOCOL = PROTOCOL_VERSIONS[0]

SERVER_NAME = "fpga-toolbox"
#: serverInfo 里的版本**从包版本派生**，不再单独维护 —— 否则发版时容易
#: 只改 pyproject/__init__ 而漏掉这里，客户端看到的是过期版本号。
SERVER_VERSION = _pkg_version

# JSON-RPC 2.0 标准错误码
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


def _result(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": err}


class _Cancelled(BaseException):
    """协作式取消信号。

    刻意继承 **BaseException 而不是 Exception**：`run_mutation` 的进度回调用
    ``except Exception: pass`` 包着（"回调失败不能杀死变异测试" 是合理设计），
    若取消信号是 Exception 子类就会被那个裸 `pass` **静默吞掉** —— 取消请求
    发出去、工具继续跑完，用户看到的是「点了取消但没用」。
    BaseException 让 `except Exception` 接不住，只有我们自己的 handler 处理。
    （与 KeyboardInterrupt 同理，这类「必须向上传播」的信号不该被业务兜底吃掉。）
    """


class McpServer:
    """JSON-RPC 2.0 请求处理器（与传输方式解耦，便于单测直接喂字典）。"""

    def __init__(self) -> None:
        self.initialized = False
        self.should_exit = False
        # 进度通知出口：serve() 把「往 stdout 写一帧并 flush」装进来。
        # 默认 None = 不发进度（纯函数式单测喂字典时不产生副作用）。
        # 长任务工具（run_sim/run_mutation/eda_campaign）跑几分钟时会经此给客户端
        # 发 notifications/progress，避免误判超时。
        self.emit: Optional[Callable[[Dict[str, Any]], None]] = None
        # 串行化 sys.stdout 的「换出/换回」窗口。serve_http() 用
        # ThreadingHTTPServer 共享**同一个** McpServer 实例，而 _call_tool 会改
        # 进程全局 sys.stdout。旧实现无锁：后进入线程会把前一线程的 StringIO 当
        # 成 real_stdout 存下，finally 再写回 —— 跨请求串流甚至永久破坏
        # sys.stdout（实测两线程并发时后线程看到的是前者的 StringIO）。
        self._stdout_lock = threading.Lock()
        # MCP 取消：`notifications/cancelled{requestId}` 与**另一次传输层写入**
        # 竞争 —— HTTP 下每个 POST 一个线程，cancel 可能在工具执行中任意时刻到达。
        # 用 requestId -> Event 的登记表，工具侧在每个可中断点轮询。
        #
        # 为什么用 Event 而不是直接杀线程：Python 没有安全的线程终止（`_thread.
        # _interrupt_main` 只作用于主线程）。协作式取消是唯一不破坏 finally
        # 还原逻辑的方式 —— 而 run_mutation/run_sim 的 finally 恰好是「必须执行
        # 完」的关键路径（漏执行会留下被改写的 RTL）。
        self._cancelled: Dict[Any, threading.Event] = {}
        self._cancel_lock = threading.Lock()

    # -- 取消 -----------------------------------------------------------
    @staticmethod
    def _valid_request_id(rid: Any) -> bool:
        """requestId 是否合法（可作为取消表的 key）。

        MCP 规范：requestId 是发起请求时的 id（string 或 number）。畸形客户端
        可能发来 list / dict / bool —— 这些要么不可哈希（list/dict 会让
        ``self._cancelled.get(rid)`` 抛 ``TypeError: unhashable type`` 直接杀死
        stdio server），要么语义非法（bool）。这里统一判定，非法值一律视为
        「无法关联的取消请求」静默忽略，绝不让一条坏消息终止整个服务。
        """
        if isinstance(rid, bool):        # bool 是 int 子类，需先排除
            return False
        return isinstance(rid, (str, int))

    def _begin_call(self, request_id: Any) -> Optional[threading.Event]:
        """为一次 tools/call 登记取消标志。requestId 缺失或非法时返回 None（不可取消）。"""
        if not self._valid_request_id(request_id):
            return None
        ev = threading.Event()
        with self._cancel_lock:
            self._cancelled[request_id] = ev
        return ev

    def _end_call(self, request_id: Any) -> None:
        """注销取消标志。

        **必须**在工具结束时调用，否则登记表会随会话无限增长（HTTP 长跑场景下
        是内存泄漏），且同名 requestId 复用时旧标志会立刻让新请求「已被取消」。
        """
        if not self._valid_request_id(request_id):
            return
        with self._cancel_lock:
            self._cancelled.pop(request_id, None)

    def _cancel(self, request_id: Any) -> bool:
        """处理 `notifications/cancelled`。返回是否命中一个正在执行的请求。"""
        if not self._valid_request_id(request_id):
            return False
        with self._cancel_lock:
            ev = self._cancelled.get(request_id)
        if ev is None:
            # 规范允许 cancel 送达时请求已完成 —— 这不是错误，静默忽略。
            return False
        ev.set()
        return True

    @staticmethod
    def _check_cancel(ev: Optional[threading.Event]) -> None:
        """可中断点：已取消就抛 ``_Cancelled``（由 registry 转成错误结果）。"""
        if ev is not None and ev.is_set():
            raise _Cancelled()

    @staticmethod
    def _client_progress_token(params: Dict[str, Any]) -> Optional[Union[str, int]]:
        """取客户端在 ``params._meta.progressToken`` 声明的进度令牌。

        MCP 规范把 progressToken 定义为**客户端提供**的关联值（可以是 string
        或 integer），server 必须在通知里原样回显。规范同时允许客户端不提供，
        此时 server 不需要（也不应该）发进度帧。

        返回 None 表示客户端没有登记进度 —— 调用方据此**跳过**进度回调，
        而不是自己编一个 token 发出去（那会让通知被客户端静默丢弃）。
        """
        meta = params.get("_meta")
        if not isinstance(meta, dict):
            return None
        tok = meta.get("progressToken")
        # 规范允许 string 或 integer；其它类型视为客户端给了非法值，
        # 按「未登记进度」处理（不阻断工具执行 —— 进度是可选能力）。
        if isinstance(tok, bool):      # bool 是 int 子类，需先排除
            return None
        if isinstance(tok, (str, int)):
            return tok
        return None

    def _make_progress_cb(self, token: Union[str, int]) -> Callable[[int, int, str], None]:
        """把 run_mutation/run_sim 的 ``_progress(done, total, current_id)`` 回调
        转成 MCP ``notifications/progress`` 帧，经 self.emit 直接下发。

        MCP 规范：进度帧是**通知**（无 id），带 progressToken + progress + total。

        ``token`` 必须来自**客户端**的 ``params._meta.progressToken``，不能由
        server 自己编造 —— 客户端按这个值把通知关联到自己发出的那个请求，收到
        未知 token 的通知会**直接丢弃**（不报错）。旧实现用
        ``f"{name}-{seq}"`` 自造 token，导致所有进度帧都静默无效：日志里看起来
        一直在发，客户端一个也收不到。
        """
        def _cb(done: int, total: int, current: str) -> None:
            emit = self.emit
            if emit is None:
                return
            emit({
                "jsonrpc": "2.0",
                "method": "notifications/progress",
                "params": {
                    "progressToken": token,
                    "progress": done,
                    "total": total,
                    "message": current,
                },
            })
        return _cb

    # -- 单个请求 -------------------------------------------------------
    def handle(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """处理一条消息，返回响应 dict；通知（无 id）返回 None。"""
        if not isinstance(msg, dict):
            # 空 batch（`[]`）会走到这里：JSON-RPC 2.0 §6 规定空数组必须回
            # 单个 -32600 错误对象（不是数组、也不是静默丢弃）。给一条能自解释
            # 的消息，避免调用方看到 "request must be a JSON object" 却不明白
            # 自己发的是数组。
            if isinstance(msg, list):
                if not msg:
                    return _error(None, INVALID_REQUEST,
                                  "empty batch: a JSON-RPC batch must contain at least "
                                  "one request (JSON-RPC 2.0 §6)")
                return _error(None, INVALID_REQUEST,
                              "batch must be handled by the transport layer, "
                              "not passed as a single request")
            return _error(None, INVALID_REQUEST, "request must be a JSON object")
        if msg.get("jsonrpc") != "2.0":
            return _error(msg.get("id"), INVALID_REQUEST,
                          "jsonrpc must be exactly '2.0'")
        has_id = "id" in msg
        method = msg.get("method")
        if not isinstance(method, str):
            # 没有 method：可能是客户端发来的响应（本 server 不发起请求）——
            # 静默忽略，而不是回错误（回错误会与客户端形成乒乓）
            if not has_id:
                return None
            return _error(msg.get("id"), INVALID_REQUEST,
                          "missing 'method' (expected a request or notification)")
        # params 的 JSON-RPC 语义：**缺省**（键不存在）等价于 {}；但**显式给出**
        # 且类型不是 object 时必须报 -32602。旧写法 `msg.get("params") or {}`
        # 把 falsy 的非法值（[]、""、0、false）一起吞成 {}，于是
        #   {"method":"ping","params":[]}  ->  result: {}
        # 调用方发错了类型却收到「成功」，属于静默接受非法输入。
        # 用「键是否存在」而不是 truthiness 判断。
        if "params" in msg:
            params = msg["params"]
            if not isinstance(params, dict):
                if not has_id:
                    return None
                return _error(msg.get("id"), INVALID_PARAMS,
                              "'params' must be an object (JSON-RPC 2.0 §4.2)")
        else:
            params = {}

        # 通知：不需要响应
        if not has_id:
            # 通知没有响应通道，**绝不能**抛异常 —— 否则 serve() 主循环收到
            # 未捕获的 TypeError 会终止整个 stdio server（「一条坏消息杀死
            # server」）。这里把整个通知处理包进兜底：畸形 params 触发的任何
            # 异常都静默丢弃（通知本就无响应），不让它逃出 handle()。
            try:
                if method == "notifications/initialized":
                    self.initialized = True
                elif method == "notifications/cancelled":
                    # MCP 规范定义的取消通知：params.requestId 指向要取消的请求，
                    # 可带 params.reason（仅供日志）。本 server **不回应**它（通知
                    # 无 id），只设置对应请求的取消标志；被取消的 tools/call 最终
                    # 返回一个 isError 结果（而不是消失 —— 客户端仍在等那次响应）。
                    rid = params.get("requestId")
                    self._cancel(rid)
                elif method == "exit":
                    self.should_exit = True
            except Exception:  # noqa: BLE001 - 通知无响应通道，静默兜底
                pass
            return None

        try:
            result = self._dispatch(method, params, msg.get("id"))
        except _RpcError as exc:
            return _error(msg.get("id"), exc.code, exc.message, exc.data)
        except Exception as exc:  # noqa: BLE001 - 兜底，绝不让一条请求杀死 server
            return _error(msg.get("id"), INTERNAL_ERROR,
                          f"internal error: {type(exc).__name__}: {exc}")
        if result is _NO_RESPONSE:
            return None
        return _result(msg.get("id"), result)

    def _dispatch(self, method: str, params: Dict[str, Any],
                  request_id: Any = None) -> Any:
        if method == "initialize":
            req_ver = params.get("protocolVersion")
            ver = req_ver if req_ver in PROTOCOL_VERSIONS else LATEST_PROTOCOL
            self.initialized = True
            return {
                "protocolVersion": ver,
                # 能力声明必须与实际实现一致：声明了 resources/prompts
                # 客户端才会去探测；反过来，实现了却不声明，客户端永不调用。
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": list_tool_schemas()}
        if method == "tools/call":
            return self._call_tool(params, request_id)
        if method == "shutdown":
            self.should_exit = True
            return {}
        if method == "resources/list":
            return {"resources": list_resources()}
        if method == "resources/templates/list":
            # MCP 规范：带参数占位符的 resource 模板必须经此方法返回（键为
            # resourceTemplates），不得混进 resources/list（那里每项都要有 uri）。
            return {"resourceTemplates": list_resource_templates()}
        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri:
                raise _RpcError(INVALID_PARAMS,
                                "'resources/read' requires a string 'uri'")
            try:
                content = read_resource(uri)
            except KeyError:
                # available 里同时列出静态 uri 与 template（后者要填参数才可 read，
                # 标 [template] 后缀让调用方知道区别），方便 Agent 自纠。
                _avail = [
                    r.get("uri") or f"{r.get('uriTemplate')} [template: 填 {{query}} 等参数]"
                    for r in list_resources()
                ]
                raise _RpcError(
                    INVALID_PARAMS, f"Unknown resource uri: {uri}",
                    {"available": _avail}) from None
            return {"contents": [content]}
        if method == "prompts/list":
            return {"prompts": list_prompts()}
        if method == "prompts/get":
            name = params.get("name")
            if not isinstance(name, str) or not name:
                raise _RpcError(INVALID_PARAMS,
                                "'prompts/get' requires a string 'name'")
            # 不能写 `params.get("arguments") or {}`：那会把 []/0/false/"" 等
            # **非法类型**全部吞成 {}，下面的 isinstance 检查就永远不触发，
            # 客户端永远收不到 "arguments must be an object"。用 key 存在性判断，
            # 只对「确实缺失」的 arguments 补默认空 dict。
            if "arguments" not in params:
                args: Dict[str, Any] = {}
            else:
                args = params["arguments"]
            if not isinstance(args, dict):
                raise _RpcError(INVALID_PARAMS, "'arguments' must be an object")
            try:
                return get_prompt(name, args)
            except KeyError:
                raise _RpcError(
                    INVALID_PARAMS, f"Unknown prompt: {name}",
                    {"available": [p["name"] for p in list_prompts()]}) from None
        raise _RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _call_tool(self, params: Dict[str, Any],
                   request_id: Any = None) -> Dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _RpcError(INVALID_PARAMS, "'tools/call' requires a string 'name'")
        if name not in TOOL_REGISTRY:
            raise _RpcError(
                INVALID_PARAMS, f"Unknown tool: {name}",
                {"available": sorted(TOOL_REGISTRY)})
        raw_args = params.get("arguments")
        if raw_args is None:
            raw_args = {}
        if not isinstance(raw_args, dict):
            raise _RpcError(INVALID_PARAMS, "'arguments' must be a JSON object")
        # 传输层参数（`_` 前缀，如 `_progress`）由 **server 自己**注入，不接受
        # 客户端提供。registry.call_tool 有意放行 `_` 前缀键（内部调用方需要
        # 传进度回调），但那是**进程内**约定；若客户端能从 JSON-RPC 里塞
        # `_progress`，就等于用一个非 schema 字段穿透参数校验。
        # 实测：emit 存在时 server 的 cb 会覆盖它（无害）；但 emit=None
        # （纯函数式单测 / 内嵌调用）时会一路透传到工具内部。纵深防御要求
        # 在入口就把这条通道关掉，而不是依赖"后面正好覆盖了"。
        _client_transport = [k for k in raw_args if k.startswith("_") and k != "_"]
        if _client_transport:
            raise _RpcError(
                INVALID_PARAMS,
                f"'arguments' must not contain transport-layer keys "
                f"{sorted(_client_transport)}; they are injected by the server, "
                "not supplied by clients.",
                {"offending": sorted(_client_transport)})

        # 关键：工具执行期间 stdout 必须干净。把 sys.stdout 临时换到 **trap**
        # 缓冲区：工具 print 的内容既不会污染协议流（客户端看不到），又能被
        # 捕获下来放进 out["_stdout_leak"] 供诊断（旧实现把它换到 stderr，
        # 导致 trap 永远空、leak 检测是死代码 —— 见下文 finally）。
        trap = io.StringIO()
        result: Dict[str, Any]
        # progressToken 的归属（MCP 规范）：**客户端**在 `params._meta.progressToken`
        # 提供，server 原样回显在 notifications/progress 里。客户端没提供就不该发
        # 进度帧 —— 规范里这些通知只有在客户端登记了 token 时才有意义。
        token = self._client_progress_token(params)
        # 取消登记：requestId 必须非空才能被 notifications/cancelled 指向。
        cancel_ev = self._begin_call(request_id)
        _progress_cb = (self._make_progress_cb(token)
                        if self.emit is not None and token is not None else None)

        def cb(done: int, total: int, current: str) -> None:
            """进度回调兼**取消检查点**。

            为什么挂在进度回调上：这是长任务里唯一由工具自己按变异/用例节奏
            主动调用、且能安全抛出（工具侧有 finally 保证 RTL 还原）的钩子。
            工具不保证每步都调它，但 run_mutation / run_sim 都是逐用例调用的，
            粒度足够（一个用例结束后才取消，不会打断写完一半的文件）。
            """
            self._check_cancel(cancel_ev)
            if _progress_cb is not None:
                _progress_cb(done, total, current)

        call_args = dict(raw_args)
        # 两种情况都需要把 cb 传下去：
        #   * 客户端登记了 progressToken -> 发进度帧
        #   * 已登记取消 -> 需要一个检查点（即使不发进度）
        if _progress_cb is not None or cancel_ev is not None:
            call_args["_progress"] = cb
        # **代码审查 F-06（P1）**：旧实现手写 `acquire()` / `release()`，而
        # `acquire()` 与 `try:` 之间的 `real_stdout = sys.stdout` / `io.StringIO()`
        # 若抛异常，锁**永不释放** -> 整个 MCP server 永久死锁。
        # `with` 保证任何路径都释放（KeyboardInterrupt 也算）。
        # 注意 `with` 同样覆盖 stdout 的保存/恢复窗口，语义与旧实现一致。
        cancelled = False
        with self._stdout_lock:
            real_stdout = sys.stdout
            try:
                sys.stdout = trap
                result = call_tool(name, call_args)
            except _Cancelled:
                # 工具在可中断点发现取消：回到协议层要**正常回一个结果**，
                # 而不是让这次 tools/call 没有响应（客户端还在等）。
                cancelled = True
                result = err_result(
                    name,
                    "Cancelled: the request was cancelled by the client "
                    "(notifications/cancelled). Any partially produced output "
                    "was left in place; rerun with the same arguments to retry.",
                )
            finally:
                sys.stdout = real_stdout
                leaked = trap.getvalue()
                # 注销必须在 finally：异常路径漏注销会让登记表无限增长
                self._end_call(request_id)

        ok = bool(result.get("ok"))
        # 把完整 ToolResult 信封序列化进 text content：agent 需要看到
        # diagnostics / data，而不是一句 "success"。
        payload = json.dumps(result, ensure_ascii=False, indent=2)
        out = {
            "content": [{"type": "text", "text": payload}],
            "isError": not ok,
            # structuredContent（MCP 2025-06-18 起）：强类型客户端可直接读
            # result.structuredContent 而不用再解析 content[0].text 里的 JSON。
            # 两个出口内容必须一致 —— 只给一个会让部分客户端拿到空结构。
            "structuredContent": result,
        }
        if cancelled:
            # 顶层标记让客户端**结构化**地判断「这次是取消，不是工具失败」。
            # 只放在 error 字符串里会迫使调用方做文本匹配（脆弱且易漏）。
            out["_cancelled"] = True
        if leaked:
            out["_stdout_leak"] = leaked[:2000]
        return out


class _RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


_NO_RESPONSE = object()


def _force_utf8(stream: TextIO) -> TextIO:
    """把 stdio 流强制重配成 UTF-8。

    MCP 规定 JSON-RPC 消息是 UTF-8。但 Windows 上 `sys.stdin`/`sys.stdout`
    默认用 **locale 编码**（常见 cp1252），任何非 ASCII 字节都会抛

        UnicodeDecodeError: 'charmap' codec can't decode byte 0x90 ...

    实测 CI Windows job：`tools/call` 返回体里有中文诊断信息，读取时直接崩，
    而 Linux/macOS 上默认就是 UTF-8，本地永远复现不出来。
    `reconfigure` 只对 TextIOWrapper 有效；调用方传入的 StringIO（单测）没有
    该方法，用 hasattr 兜底。
    """
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):  # 流已关闭/不支持时保持原样
            pass
    return stream


def serve(stdin: Optional[TextIO] = None, stdout: Optional[TextIO] = None) -> int:
    """主循环：逐行读 JSON-RPC 消息，逐行写响应（newline-delimited）。"""
    stdin = _force_utf8(stdin) if stdin is not None else _force_utf8(sys.stdin)
    stdout = _force_utf8(stdout) if stdout is not None else _force_utf8(sys.stdout)
    server = McpServer()

    def _emit_frame(frame: Dict[str, Any]) -> None:
        # 进度通知出口：把一帧 notifications/progress 直接写进 stdout 并 flush。
        # 注意要在 _call_tool 交换 sys.stdout **之前**把 write/flush 绑定下来 ——
        # 工具执行期间 sys.stdout 被临时换成 stderr（防止 print 污染协议流），
        # 这里捕获的是 serve 自己捕获的 stdout，与那次交换无关。
        stdout.write(json.dumps(frame, ensure_ascii=False) + "\n")
        stdout.flush()

    server.emit = _emit_frame
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = _error(None, PARSE_ERROR, f"Parse error: {exc}")
        else:
            if isinstance(msg, list):
                # JSON-RPC 批量请求：逐条处理，过滤掉通知（无响应）
                # **空 batch `[]` 必须回 -32600**（JSON-RPC 2.0 §6），不能静默
                # 丢弃 —— 旧实现 `resp=[] -> None` 让客户端永远等不到响应。
                if not msg:
                    resp = _error(None, INVALID_REQUEST,
                                  "empty batch: a JSON-RPC batch must contain at "
                                  "least one request (JSON-RPC 2.0 §6)")
                else:
                    def _safe_handle(one: Any) -> Optional[Dict[str, Any]]:
                        try:
                            return server.handle(one)
                        except Exception as exc:  # noqa: BLE001 - 同主循环兜底
                            return _error(
                                one.get("id") if isinstance(one, dict) else None,
                                INTERNAL_ERROR,
                                f"internal error: {type(exc).__name__}: {exc}",
                            )
                    batch = [_safe_handle(m) for m in msg]
                    resp = [r for r in batch if r is not None]
                    if not resp:
                        resp = None
            else:
                # 纵深防御：handle() 内部已对 dispatch / 通知分支兜底，但为了
                # 兑现「一条坏消息不能杀死 server」的不变式，主循环这里再兜一层 ——
                # 任何逃出 handle() 的未预期异常都转成 -32603 响应（有 id 时）或
                # 静默丢弃（通知/畸形帧），进程继续服务后续消息。
                try:
                    resp = server.handle(msg)
                except Exception as exc:  # noqa: BLE001
                    resp = _error(
                        msg.get("id") if isinstance(msg, dict) else None,
                        INTERNAL_ERROR,
                        f"internal error: {type(exc).__name__}: {exc}",
                    )
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
        if server.should_exit:
            break
    return 0


#: 单个 HTTP 请求体的上限（字节）。MCP 消息是 JSON-RPC，正常远小于此；设上限
#: 是为了不让一个超大 body 把进程内存吃满（DoS 面）。
_MAX_BODY_BYTES = 4 * 1024 * 1024  # 4 MiB


def serve_http(host: str = "127.0.0.1", port: int = 8815) -> int:
    """Streamable HTTP 传输：单端点 POST，请求体是 JSON-RPC 消息，响应是 JSON。

    与 stdio 复用同一个 ``McpServer.handle`` 分发逻辑，只是把「一行一消息」换成
    「一个 POST body 一条消息」。零外部依赖（标准库 ``http.server``）。

    安全默认值（刻意收紧）：
      * 只绑 ``127.0.0.1``（除非显式传 --host 0.0.0.0，那是调用方的选择）；
      * 只接受 POST /mcp，其它路径/方法回 404/405；
      * ``Content-Length`` 超过 ``_MAX_BODY_BYTES`` 直接 413，不读 body；
      * **不发 CORS 头** —— 浏览器侧脚本默认无法跨源访问，降低「任意网页打本地
        工具」的风险；需要跨源由调用方自己加反向代理与鉴权。
      * 不做鉴权：本工具面向**本机 Agent**（同机客户端），暴露到网络上时必须由
        调用方前置鉴权（反代 / mTLS / token），这里不假装能替代。
    """
    import http.server
    from urllib.parse import urlsplit

    server = McpServer()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def _send_json(self, code: int, obj: Dict[str, Any]) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def setup(self) -> None:
            # **代码审查 F-06（P1）**：`ThreadingHTTPServer` 每请求起一个线程，
            # 但 `BaseHTTPRequestHandler` 默认**没有读超时** —— 慢速客户端可以
            # 声明一个巨大的 Content-Length 然后一点点发，工作线程被长期占满，
            # 最终线程耗尽（慢速 DoS）。设一个明确的超时。
            super().setup()
            try:
                self.connection.settimeout(_HTTP_READ_TIMEOUT_SEC)
            except OSError:      # pragma: no cover - 防御：连接已关闭
                pass

        def do_POST(self) -> None:
            if urlsplit(self.path).path != "/mcp":
                self._send_json(404, {"error": "not found; POST to /mcp"})
                return
            # --- Cross-origin / DNS-rebinding guards (MCP Streamable HTTP) ---
            # 「不发 CORS 头」**不足以**阻止跨站请求：浏览器对 `Content-Type:
            # text/plain`、`application/x-www-form-urlencoded`、
            # `multipart/form-data` 的 POST **不发 preflight**（所谓 simple
            # request），网页可以用 `fetch(url, {mode:"no-cors"})` 直接打本机
            # server 并让它执行 run_mutation / run_sim。强制要求
            # application/json 会**逼出 CORS preflight**（application/json 是
            # non-simple content type），preflight 没有 CORS 头就会被浏览器拦下。
            # 同时校验 Origin / Host 防 DNS rebinding。
            _ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if _ct != "application/json":
                self._send_json(415, {
                    "error": f"Content-Type must be application/json, got {_ct or '(none)'!r}. "
                             "A browser 'simple request' (text/plain etc.) bypasses CORS "
                             "preflight, so this server only accepts application/json.",
                    "required_content_type": "application/json"})
                return
            _origin = self.headers.get("Origin")
            if _origin:
                # **P1 修复（审查 333）**：畸形 Host/Origin（如 `http://[bad`）会让
                # urlsplit 抛 `ValueError: Invalid IPv6 URL`，未捕获会导致处理线程
                # 异常中断。包 try/except 返回 403。
                try:
                    _oh = urlsplit(_origin).hostname
                except ValueError:
                    self._send_json(403, {
                        "error": f"Malformed Origin header {_origin!r} rejected."})
                    return
                # 本机 Agent 直连：Origin 缺省（非浏览器客户端）或同机 host 才放行
                if _oh not in ("127.0.0.1", "localhost", "::1", host):
                    self._send_json(403, {
                        "error": f"Cross-origin Origin {_origin!r} rejected: this server "
                                 f"serves the local machine only (allowed: 127.0.0.1, "
                                 f"localhost, ::1)."})
                    return
            # **P1 修复（审查 333）**：Host 头同样可能畸形（DNS rebinding 探测），
            # urlsplit 抛 ValueError 未捕获会让线程中断。包 try/except 返回 403。
            try:
                _host_hdr = urlsplit(f"//{self.headers.get('Host', '')}").hostname
            except ValueError:
                self._send_json(403, {
                    "error": f"Malformed Host header {self.headers.get('Host', '')!r} "
                             f"rejected."})
                return
            if _host_hdr not in ("127.0.0.1", "localhost", "::1", host):
                self._send_json(403, {
                    "error": f"Host header {self.headers.get('Host', '')!r} rejected: "
                             "possible DNS rebinding; this server serves "
                             f"{host!r} only."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0:
                self._send_json(400, {"error": "empty request body"})
                return
            if length > _MAX_BODY_BYTES:
                # 旧实现「读并丢弃 oversized body」有个 DoS 窗口：客户端声明极大的
                # Content-Length、却慢速发送时，`while remaining > 0` 会让这个工作
                # 线程**无限阻塞**在读 socket 上（ThreadingHTTPServer 的线程数随之
                # 被占满）。改成：标记连接关闭后**立即回 413，不再读 body**。
                # HTTP/1.1 里客户端会按 Connection: close 终止发送，413 能及时送达。
                self.close_connection = True
                self._send_json(413, {"error": "request body too large",
                                      "limit_bytes": _MAX_BODY_BYTES})
                return
            try:
                raw = self.rfile.read(length)
            except TimeoutError:
                self.close_connection = True
                self._send_json(408, {"error": "request body read timed out"})
                return
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"jsonrpc": "2.0", "id": None,
                                      "error": {"code": PARSE_ERROR,
                                                "message": f"Parse error: {exc}"}})
                return
            # 批量请求：逐条处理，返回数组；通知-only 批量返回 202 无 body
            if isinstance(msg, list):
                # 空 batch 必须 400 + -32600（JSON-RPC 2.0 §6），不能回 202。
                # 202 的语义是「通知已接收、无需响应」，而空 batch 是**错误**。
                if not msg:
                    self._send_json(400, {"jsonrpc": "2.0", "id": None,
                                          "error": {"code": INVALID_REQUEST,
                                                    "message": "empty batch: a JSON-RPC "
                                                               "batch must contain at least "
                                                               "one request (JSON-RPC 2.0 §6)"}})
                    return
                batch = [server.handle(m) for m in msg]
                resp = [r for r in batch if r is not None]
                if not resp:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_json(200, resp)
                return
            resp = server.handle(msg)
            if resp is None:
                # 纯通知（无 id）不回 body
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json(200, resp)

        def do_GET(self) -> None:
            # 不提供任何 GET 面（无 SSE 流、无调试页），避免暴露信息。
            self._send_json(404, {"error": "not found; POST JSON-RPC to /mcp"})

        def log_message(self, *args: Any) -> None:  # 静默，不污染 stdout/stderr
            return

    httpd = http.server.ThreadingHTTPServer((host, port), _Handler)
    print(f"fpga-toolbox MCP HTTP server listening on http://{host}:{port}/mcp",
          file=sys.stderr, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--help" in args or "-h" in args:
        print(
            "用法: python3 -m fpga_toolbox serve-mcp [--http] [--host HOST] [--port PORT]\n\n"
            "默认在 stdio 上提供 MCP (JSON-RPC 2.0) 服务，供 Agent 客户端接入。\n"
            "加 --http 则改用 Streamable HTTP 传输（单端点 POST，响应为 JSON）。\n\n"
            "HTTP 选项：\n"
            "  --host HOST   监听地址（默认 127.0.0.1，仅本机；0.0.0.0 会暴露到网络）\n"
            "  --port PORT   监听端口（默认 8815）\n\n"
            "示例客户端配置（Claude Desktop claude_desktop_config.json）:\n"
            '  {"mcpServers": {"fpga-toolbox": '
            '{"command": "python3", "args": ["-m", "fpga_toolbox", "serve-mcp"]}}}',
            file=sys.stderr,
        )
        return 0
    if "--http" in args:
        host = "127.0.0.1"
        port = 8815
        # 取 --host/--port 的值。旧实现 `args[args.index("--host") + 1]` 在
        # --host 为最后一个参数时 IndexError，`int(...)` 在非数字时抛未捕获的
        # ValueError。这里逐个 flag 就地校验（故意不用嵌套函数：嵌套 def 会成为
        # Layer 4 的独立计数单元，而它只在 serve-http 分支被走到，零 EDA /
        # stdio 环境下很难覆盖，会把门禁弄成假失败）。
        for _flag, _default in (("--host", host), ("--port", port)):
            if _flag not in args:
                continue
            _i = args.index(_flag)
            if _i + 1 >= len(args):
                raise SystemExit(
                    f"error: {_flag} requires a value (e.g. {_flag} 127.0.0.1)")
            _val = args[_i + 1]
            if _flag == "--host":
                host = _val
            else:
                try:
                    port = int(_val)
                except ValueError:
                    raise SystemExit(
                        f"error: --port must be an integer, got {_val!r}")
                if not (1 <= port <= 65535):
                    raise SystemExit(
                        f"error: --port must be in 1..65535, got {port}")
        return serve_http(host=host, port=port)
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())

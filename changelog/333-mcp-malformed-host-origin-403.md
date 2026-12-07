# 333 · mcp_server 畸形 Host/Origin 返回 403 而非线程崩溃（P1）

## 来源：外部代码审查 P1-2（已复现）

外部审查 P1-2：MCP Streamable HTTP 传输里，畸形 `Host` / `Origin` 头（如
`http://[bad`）会让处理线程抛未捕获异常、连接被硬切。

## 根因

`do_POST` 用 `urlsplit(...)` 解析 Origin 与 Host 来做跨站 / DNS-rebinding 防护，
但 `urlsplit("http://[bad")` 会抛 `ValueError: Invalid IPv6 URL`。旧实现这两处
都没包 try/except，于是任何带畸形 Host/Origin 的请求都会让工作线程异常中断，
客户端收到 `RemoteDisconnected`（没有任何 HTTP 响应）。

## 影响

- **健壮性**：一个畸形头就能让请求线程崩掉、无响应返回。
- **探测面**：DNS-rebinding 探测可通过「是否硬切连接」区分服务实现。

## 修法

两处 `urlsplit` 都包 `try/except ValueError`，捕获后返回 `403`：

```python
try:
    _oh = urlsplit(_origin).hostname
except ValueError:
    self._send_json(403, {"error": f"Malformed Origin header {_origin!r} rejected."})
    return
```

Host 头同法处理。合法但非本机的 Origin/Host 仍走原有跨站 403 分支。

## 验证（黑盒 + 负对照）

起真实 `serve-mcp --http` 子进程，用原始 socket 伪造任意 Host/Origin：

- 畸形 Origin 6 种 + 畸形 Host 5 种输入全部干净 `403`（修复前为
  `RemoteDisconnected`）。
- 跨站 `https://evil.example`、rebinding Host、`169.254.169.254` 仍 `403`。
- 本机正常请求仍 `200`；一整轮轰炸后服务存活。

负对照：回退到未打补丁的 HEAD 再跑同一探针，13/24 失败（全部
`RemoteDisconnected`），证明测试真实敏感。

永久回归：`tests/test_mcp_server.py::test_mcp_http_malformed_host_origin`
（以 `RemoteDisconnected` 作为线程崩溃判据），已登记 `main()`。

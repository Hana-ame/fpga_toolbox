# 161 — MCP P2：协作式取消 + progressToken 归属修正

## 背景

P2 的 MCP 三项里，`cancel` 此前**完全没有实现**。`notifications/cancelled`
落到 `handle` 的通用通知分支被静默丢弃：

```python
# 旧实现：只有这两个通知被识别，其余一律 return None
if not has_id:
    if method == "notifications/initialized":
        self.initialized = True
    elif method == "exit":
        self.should_exit = True
    return None
```

`run_mutation` 几十个变异、每个带 `subprocess timeout`，可以跑几分钟；`run_sim`
同理。客户端点取消后没有任何效果，只能等它跑完。

## 顺带发现的规范缺陷：progressToken 是服务端自造的

进度通知的代码一直「在工作」——日志里能看到 `notifications/progress` 帧在发。
但 token 是 server 自己编的：

```python
self._call_seq = itertools.count(1)                       # 自造序列号
token = f"{name}-{next(self._call_seq)}"                  # 例如 "run_mutation-7"
```

MCP 规范里 `progressToken` 是**客户端**在 `params._meta.progressToken` 提供、
server 原样回显的关联值。客户端按这个值把通知匹配到自己发出的那个请求；
**收到未知 token 的通知会直接丢弃，不报错**。

所以真实情况是：服务端一直在发，客户端一个也收不到。这种「日志有、客户端无、
双方都不报错」的缺陷是最难查的一类。

### 修法

```python
token = self._client_progress_token(params)   # 只认客户端给的
cb = (self._make_progress_cb(token)
      if self.emit is not None and token is not None else None)
```

客户端没登记 `progressToken` 就**不发进度帧** —— 规范里这些通知只有在客户端
登记了 token 时才是有意义的。`_call_seq` 整个删掉（连同 `itertools` import）。

`_client_progress_token` 的类型处理有个小坑：规范允许 string 或 integer，
但 `bool` 是 `int` 的子类，`True` 会被 `isinstance(x, int)` 接受。先排除 bool。

## 取消设计：为什么是协作式

Python 没有安全的线程终止（`_thread._interrupt_main` 只作用于主线程）。而
`run_mutation` / `run_sim` 的 `finally` 恰好是**必须执行完**的关键路径 —— 漏执行
会把被测 RTL 永久留在变异后的状态（这正是变异测试最不能接受的事）。

所以只能协作式：在工具内部的可中断点轮询取消标志。

### 取消检查点挂在哪

挂在**进度回调**上：

```python
def cb(done, total, current):
    self._check_cancel(cancel_ev)          # 取消检查
    if _progress_cb is not None:
        _progress_cb(done, total, current)  # 正常进度
```

理由是这是长任务里唯一由工具自己按用例节奏主动调用、且能安全抛出的钩子。粒度
刚好：每个变异跑完（此时 `finally: fp.write_bytes(original_bytes)` **已经执行**，
当前文件是干净的）才检查一次。不会打断写完一半的文件。

### `_Cancelled` 必须继承 `BaseException`

这是最容易写错的一点。`run_mutation` 的进度回调外面套着：

```python
try:
    _progress(done, len(mutations), str(m["id"]))
except Exception:  # noqa: BLE001 - 进度回调失败不能杀死变异测试
    pass
```

这个兜底本身是**合理**的（进度回调失败不该杀死变异测试）。但如果取消信号是
`Exception` 子类，就会被这个裸 `pass` **静默吞掉** —— 取消请求发出去了，工具
继续跑完，用户看到的是「点了取消但没用」。

```python
class _Cancelled(BaseException):   # 不是 Exception
```

与 `KeyboardInterrupt` 同理：「必须向上传播」的信号不该被业务兜底吃掉。

反假绿验证：把它改回 `Exception`，`test_mcp_cancellation` 立刻红 ——
响应里 `_cancelled` 缺失、且 `ok: true`（工具跑完了）。

### 被取消的请求仍要回响应

客户端还在等那个 `id`。让请求凭空消失是另一个坑：

```python
except _Cancelled:
    cancelled = True
    result = err_result(
        name,
        "Cancelled: the request was cancelled by the client "
        "(notifications/cancelled). Any partially produced output was left in "
        "place; rerun with the same arguments to retry.",
    )
```

并在响应信封里加**结构化标记**（不靠解析错误字符串）：

```python
if cancelled:
    out["_cancelled"] = True
```

### 登记表必须在 finally 里注销

`_cancelled` 是 `requestId -> Event` 的字典。漏注销会有两个后果：HTTP 长跑场景
内存无限增长；`requestId` 复用时旧 Event 会让新请求**一开始就处于已取消状态**。

```python
finally:
    sys.stdout = real_stdout
    leaked = trap.getvalue()
    self._end_call(request_id)      # 异常路径也注销
```

## 附带的真实缺陷：取消会留下假 journal

端到端测试第一次跑出来时发现：取消生效了、RTL 也还原了，但
`.fpga_toolbox_mutation_journal` **残留**。

journal 的语义是「日志还在 => 本次运行可能把 RTL 留在中间态」，它的删除写在
变异循环**之后的正常路径**上：

```python
for m in mutations:
    ...  # 每个变异 finally 还原文件
# 循环正常结束后才清理
if journal_path is not None:
    journal_path.unlink(missing_ok=True)
```

取消从循环中间抛出，跳过了清理。但每个变异的 `finally` 已经还原了文件，所以
「可能残留」是**假证据** —— 下次运行会据此报一个不存在的残留告警。

修法：把循环包进 `try/finally`，journal 清理放进 `finally`。语义变成「离开循环
时 RTL 一定是干净的，所以 journal 一定该被清掉」，与正常/异常路径无关。

## 跨平台：`["sleep", "0.6"]` 在 Windows 上会静默失效

测试初版用 `sleep 0.6` 作为慢速 `test_cmd`。Windows **没有 `sleep` 命令**，
所有变异会被判 `ERROR`（命令无法执行），取消测试在 `windows-latest` 上就
测不到任何东西 —— 而且不会报错，只是断言变得没有意义。

改用解释器：

```python
"test_cmd": [sys.executable, "-c", "import time; time.sleep(0.6)"]
```

这是本仓库第三次踩「本地能跑、Windows 不能跑」（前两次：`.py` 转换器
WinError 193、noexec 挂载）。**判定标准应该是「用解释器」而不是「用某个
系统命令」。**

## 反假绿验证（三项，逐条注入）

```
1. _Cancelled 改继承 Exception
   -> 响应缺 _cancelled、ok:true（被进度回调的 except Exception 吞掉）
   -> "响应应带 _cancelled 标记"
2. finally 里不清理 journal（改回旧行为）
   -> "取消后不应残留事务日志 ['.fpga_toolbox_mutation_journal']：
       RTL 已还原，journal 留着会让下一次运行报虚假残留"
3. （progressToken）客户端未登记时仍自造 token
   -> "客户端未登记 progressToken 时不应发进度帧（自造 token 会被客户端丢弃）"
```

（第 2 项第一次注入时我把 `finally:` 块清空了，产生 `IndentationError` 而不是
断言失败 —— 语法错误的注入不算有效反证，改为「语法合法但行为退化」重新验证。）

## 测试

新增 `test_mcp_cancellation`（注册到 `main()`），断言四条性质：

1. 真的提前中止 —— 8 个变异 × 0.6s ≈ 4.8s，1.5s 时取消，断言总耗时 < 4.0s
2. 仍返回响应，且 `_cancelled: True` / `isError: True` / 错误消息含 `Cancelled`
3. RTL 内容与原始**逐字节相同**
4. 工作目录无 journal 残留

实测：3.01s 返回（vs 不取消 ~5s+baseline），RTL 完整还原，无残留。

同时修正既有 `test_mcp_progress_notifications`：它之前**编码了错误行为**
（客户端不登记 token 却断言发 2 帧）。现在显式传 `token="tok-abc"` 并断言
回显值正确，另加「未登记则 0 帧」断言。

## 变更清单

- `fpga_toolbox/mcp_server.py`
  - +`_Cancelled(BaseException)`
  - +`_begin_call` / `_end_call` / `_cancel` / `_check_cancel`
  - +`_client_progress_token`（只认客户端 `_meta.progressToken`）
  - `_call_tool`：登记取消、把检查挂进进度回调、`except _Cancelled` 返回可操作错误
  - `handle`：识别 `notifications/cancelled`
  - `_dispatch` / `_call_tool` 增加 `request_id` 参数
  - 删除自造 token 的 `_call_seq` / `itertools`
- `fpga_toolbox/mutation_runner.py`：变异循环包 `try/finally`，journal 清理进 `finally`
- `tests/test_mcp_server.py`
  - +`test_mcp_cancellation`（4 条性质 + 注册）
  - `test_mcp_progress_notifications` 改为符合 MCP 规范的 token 语义
  - 跨平台 `test_cmd`

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `python tests/test_mcp_server.py` → ALL MCP SERVER TESTS PASSED
- `python tests/test_eda_tools.py` → ALL EDA TOOL TESTS PASSED
- `verify_invariants.py --fast` → 5 层全 PASS
- 端到端：3.01s 取消生效、无 journal 残留、RTL 逐字节还原

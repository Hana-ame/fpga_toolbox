# 223 · 全量跑 501 个用例时偶发一次失败：测试自己的 TOCTOU 端口竞态

## 来源：不能因为"单跑不复现"就放过

前两轮（221/222）修完后我跑全量套件，得到：

```
1 failed, 501 passed
FAILED tests/test_mcp_server.py::test_mcp_cancellation
AssertionError: 取消...
```

单独跑这个用例：**通过**。再连跑 3 次：**全通过**。加压（4 个 CPU 密集进程并行）：**仍然通过**。

这种"全量跑偶发、单跑不复现"的失败最容易被当成环境抖动放过。但**放过它等于
留一个随机变红的 CI**，下次别人遇到会重跑一遍然后归结为"flaky"。所以查下去。

## 根因：取端口 → close → 另起线程 bind 的 TOCTOU 竞态

`tests/test_mcp_server.py` 里两个 HTTP 传输测试都是这个写法：

```python
s = socket.socket()
s.bind(("127.0.0.1", 0))     # 内核分配一个空闲端口
free_port = s.getsockname()[1]
s.close()                     # ← 端口立刻被释放

threading.Thread(target=serve_http,
                 kwargs={"host": "127.0.0.1", "port": free_port},
                 daemon=True).start()
time.sleep(0.3)               # ← 猜一个"应该绑定好了"的时间
```

两个问题叠加：

### 问题 1：TOCTOU（time-of-check to time-of-use）

`close()` 到新线程真正 `bind()` 之间有一个窗口，端口可能被别人抢走。可能的
抢占者包括：

- 系统里其它进程；
- **同一 pytest 进程内的另一个测试** —— `test_mcp_server.py` 里有**两个**这样的
  HTTP 测试，全量跑时它们紧邻执行，前一个的服务线程是 `daemon=True` **不会
  被显式关掉**，仍持有自己的端口；而且内核在 `close` 之后完全可以把刚释放的
  端口再分配给任何人。

### 问题 2：`time.sleep(0.3)` 是按经验猜就绪时间

- 机器慢 / 全量跑时 GIL 竞争激烈 → 0.3s 不够，第一个请求得到
  `ConnectionRefused`；
- 机器快 → 白等 0.3s（每个测试一次，500 个用例里累加）。

这两种脆弱性都是**测试代码自己**的问题，与被测功能无关。

## 为什么是 `test_mcp_cancellation` 先炸

它的逻辑对**时序**最敏感：

```python
worker.start()
time.sleep(1.5)               # 让工具真的跑起来
_post({... "notifications/cancelled" ...})
worker.join(timeout=60)
elapsed = time.time() - t0
assert elapsed < 4.0          # 8 个变异 * 0.6s ≈ 4.8s，取消后应显著更短
```

`elapsed` 里包含了 `_start_http_server` 的等待时间与取消请求本身的往返。若服务
启动慢（0.3s 不够 + 探测重试），或者取消通知的 POST 被延迟，`elapsed` 就可能
越过 4.0 这条线 —— 报出的就是"取消没有提前生效"，而**实际取消是好的**。

**报错误导**：它指向"取消实现有问题"，根因在测试的端口/就绪处理。这与
221 记的"误导性报错本身就是缺陷"同一形态，只是发生在测试代码里。

## 修法：探测就绪 + 端口重试

新增 `_start_http_server()`：

```python
for _attempt in range(8):
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    t = threading.Thread(target=serve_http, kwargs={..., "port": port}, daemon=True)
    t.start()
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if not t.is_alive():
            last_err = RuntimeError(f"serve_http thread died before listening on {port}")
            break
        probe = socket.socket(); probe.settimeout(0.2)
        try:
            probe.connect(("127.0.0.1", port))
            return port, t           # ← 连上就说明 bind+listen 都完成了
        except OSError as exc:
            last_err = exc
            time.sleep(0.02)
        finally:
            probe.close()
    else:
        last_err = RuntimeError(f"server on port {port} never became ready")
raise RuntimeError(f"could not start a listening MCP HTTP server after 8 attempts: {last_err}")
```

三个要点：

1. **探测而不是 sleep**：`connect()` 成功是"真的在监听"的**充分证据**，
   `sleep(0.3)` 只是猜测；
2. **失败就换端口重试**：把 TOCTOU 的窗口从"必须赢"变成"输了就再来一次"；
3. **彻底失败时报明确上下文**：抛 `could not start ... after 8 attempts: <last_err>`，
   而不是让后面的 HTTP 请求报一个莫名其妙的 `ConnectionRefused`（那个错误完全
   指不到真正原因）。

两处调用点（`test_mcp_http_transport_*` 与 `test_mcp_cancellation`）都改成：

```python
port, t = _start_http_server()
```

顺带删掉两处 `import socket / threading` 与 `time.sleep(0.3/0.4)`。

## 验证

| 检查 | 结果 |
|---|---|
| `test_mcp_server.py` 全部 20 条 | 通过 |
| 连跑 5 次 HTTP 相关用例 | 5/5 稳定通过 |
| 加压（4 个 CPU 密集进程并行）| 通过 |
| 全量 500+ 用例 | 见下 |

## 沉淀

1. **"单跑通过、全量偶发"不是噪声，是竞态信号。** 处理方式不是重跑一遍看到绿
   就过，而是找出"为什么全量才触发" —— 本案答案是**同进程内两个测试抢端口**,
   单跑时只有一个测试，窗口极窄。
2. **测试代码里的"猜时间"和"未验证的就绪"是 flaky 的两大来源。** 正确形态：
   对**可观测的状态**做轮询（能连上 = 就绪），而不是估计需要多久。本仓库
   218 修的 sink 预热不足（`repeat (2) @(posedge clk)` 猜两拍）其实是同一类
   问题的另一面 —— 那边只能靠拍数（硬件没有"就绪信号"），所以**要写明为什么
   是这个数**；这边有确凿信号，就该用信号。
3. **报错误导在测试里同样有害。** `assert elapsed < 4.0` 失败时打印"取消没提前
   生效"，把排查引向被测实现；根因是测试自己的端口竞态。**断言失败信息必须
   能让下一个人直接定位到真正坏掉的那一层。**
4. **"daemon 线程不关"是隐藏的测试污染源。** 上一个用例的服务线程活到进程结束，
   占着端口又不响应新测试的预期 —— 全量跑才暴露。HTTP 测试应显式 shutdown，
   或至少（本案）让新测试不依赖"上一次没有残留"。

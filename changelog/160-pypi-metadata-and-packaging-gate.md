# 160 — PyPI 元数据补齐 + 打包配置门禁（P3-2 可逆部分）

## 背景

P3-2（PyPI / `uvx` 分发）是路线图里唯一未动的大项。它有不可逆的一步
（`twine upload` 之后同版本号无法重发），所以本轮**只做可逆部分**：

1. 补齐 `pyproject.toml` 的 PyPI 元数据（`classifiers` / `urls` / `keywords` / `authors`）
2. 本地验证 sdist + wheel 真的构建成功、真的能装、真的能跑
3. 补上「打包配置合法性」这层门禁 —— 此前**没有任何测试覆盖它**
4. README 补 `## 安装` 章节

**未执行**：`twine upload` / GitHub Release / PyPI 发布。发布需要明确授权。

## 两个只有 build job 才会暴露的真实错误

补元数据时连续踩了两个，都要本地跑 `python -m build` 才能发现 ——
普通测试只 `import` 模块，从不构建发行包，所以这两类错误在
`test` 矩阵的 6 个节点上**全部是绿的**。

### 错误 1：PEP 621 不接受 `authors[].url`

```toml
authors = [{ name = "Hana-ame", url = "https://github.com/Hana-ame" }]
```

```
ValueError: invalid pyproject.toml config: `project.authors[0]`.
configuration error: `project.authors[0]` must not contain {'url'} properties
ERROR Backend subprocess exited when trying to invoke get_requires_for_build_sdist
```

PEP 621 的 `authors` / `contributors` **只允许 `name` 和 `email`**。作者主页
属于 `[project.urls]`。

失败发生在 `get_requires_for_build_sdist` 阶段 —— 连 sdist 都产不出来，
不是「构建成功但元数据不全」。

修法：`authors = [{ name = "Hana-ame" }]`，另加 `[project.urls] Author = ...`。

### 错误 2：PEP 639 禁止 license 表达式与 License:: classifier 共存

```toml
license = "MIT"
classifiers = [..., "License :: OSI Approved :: MIT License"]
```

```
setuptools.errors.InvalidConfigError: License classifiers have been superseded
by license expressions (see https://peps.python.org/pep-0639/).
Please remove:

License :: OSI Approved :: MIT License
```

新版 setuptools **直接拒绝**，不是警告。`license = "MIT"` 已经是 PEP 639
的 SPDX 表达式，此时 License classifier 是冗余的旧写法。

修法：删掉 `License ::` classifier（保留 `license = "MIT"`）。

> 踩坑顺序值得记录：我先修了错误 1，重跑构建，才看到错误 2。setuptools
> 是**串行校验**的 —— 一次只报一个配置错误。所以要构建到 `Successfully
> built` 那行才算真通过，看到某个具体报错就以为「就这一个」会反复返工。

## 差点加入的虚假声明

补 classifier 时我写了 `"Typing :: Typed"`。核实后发现：

- 仓库**没有** `fpga_toolbox/py.typed` 标记文件
- 类型注解密度很低（`registry.py` 只有 2 处返回注解）

`Typing :: Typed` 的语义是「本包类型标注完整，可以直接用于静态检查」。
在没有 `py.typed` 且注解稀疏的情况下声明它，会让 mypy / pyright
把缺注解处推断成 `Any`，**静默放弃检查** —— 比不声明更有害。

已移除。这条也写进了门禁（见下）。

## 新增门禁：`test_pyproject_metadata_is_pypi_and_setuptools_valid`

测试文件：`tests/test_tooling_coverage.py`

用标准库解析 TOML 做静态校验，**不依赖 setuptools 版本**，在全部 6 个
`test` 矩阵节点上都会跑（包括 py3.10 —— 无 `tomllib` 时优雅 SKIP）。

五条断言，每条都对应一个已发生的真实缺陷：

| # | 断言 | 拦住的真实问题 |
|---|------|----------------|
| 1 | `authors` / `contributors` 只含 `name` / `email` | 错误 1（PEP 621） |
| 2 | `license` 为表达式时不得有 `License ::` classifier | 错误 2（PEP 639） |
| 3 | `name`/`version`/`description`/`readme`/`requires-python`/`urls` 非空 | PyPI 页面空白 |
| 4 | 声明 `Typing :: Typed` 必须有 `py.typed` | 上述虚假声明 |
| 5 | `package-data` 必须包含 `_data/FEATURES.md` | 安装态诊断码表变空 |

第 5 条守护一个历史缺陷：`mcp_resources.diagnostic_codes()` 在安装态只依赖
这份随包快照。漏打包时它会**静默返回空表**（不报错），MCP resource 拿不到
任何诊断码。

### 反假绿验证（逐条注入，确认真的会红）

```
注入 1: authors 加 url           -> AssertionError: project.authors[0] contains
                                    unsupported keys ['url']
注入 2: 加 License:: classifier  -> AssertionError: project.license is a PEP 639
                                    expression ('MIT') but classifiers still
                                    contain ['License :: OSI Approved :: MIT License']
注入 3: 加 Typing::Typed 无 py.typed -> AssertionError: classifier 'Typing :: Typed'
                                    requires fpga_toolbox/py.typed to be shipped
注入 4: package-data 清空        -> AssertionError: pyproject package-data must ship
                                    fpga_toolbox/_data/FEATURES.md
恢复后                          -> ALL test_tooling_coverage.py TESTS PASSED
```

## 构建与安装验证

在 venv 里（系统 Python 受 PEP 668 限制，不能 `pip install build`）：

```
$ python -m build
Successfully built fpga_toolbox-0.19.0.tar.gz and fpga_toolbox-0.19.0-py3-none-any.whl
```

装进**干净的第二个 venv** 并离开源码树验证：

```
$ pip install fpga_toolbox-0.19.0-py3-none-any.whl
$ cd /tmp && python -c "import fpga_toolbox; print(fpga_toolbox.__version__)"
0.19.0
$ python -c "from fpga_toolbox import mcp_resources; print(len(mcp_resources.diagnostic_codes()))"
90                      # package-data 生效，不是空表
$ python -c "from fpga_toolbox.registry import list_tool_schemas; print(len(list_tool_schemas()))"
29
$ fpga-toolbox --help    # 控制台入口正常
```

端到端跑一个真实工具（故意写缺陷 TB）：

```
$ python -c "from fpga_toolbox.registry import call_tool; \
             print(call_tool('lint_tb', {'target_path': '/tmp/e2e/tb.sv'}))"
ok: False
diagnostics: [('S4', 'ERROR', 'SV testbench emits $display but contains no pass/fail decisi...')]
```

准确报出植入的缺陷 —— 安装后的 wheel 是**功能完整**的，不只是「import 不报错」。
（CI 的 build job 目前只验证 import，这条比它更严。）

## README：补 `## 安装` 章节

此前 README **完全没有安装说明**，只有「快速验证」里的 `pip install pyyaml`。

也**没有**写 `uvx fpga-toolbox` —— 实测 PyPI 上不存在该包：

```
$ curl https://pypi.org/pypi/fpga-toolbox/json  ->  HTTP 404
```

写一条跑不通的 `uvx` 命令比不写更糟，所以写的是当前真实可用的方式：
`pip install "fpga-toolbox @ git+https://..."` 或 `pip install -e .`。

## README：修正 MCP 配置缺 `cwd`（真实可用性缺陷）

两个 MCP 客户端示例（Claude Desktop / Cursor）都只有：

```json
{"command": "python3", "args": ["-m", "fpga_toolbox", "serve-mcp"]}
```

**缺 `cwd`**。MCP 客户端启动子进程时不继承用户终端的当前目录，包未安装时
会立即失败。实测（从 `/tmp` 用这个配置启动）：

```
$ cd /tmp && python3 -m fpga_toolbox serve-mcp
exit: 1
stderr: /usr/bin/python3: No module named fpga_toolbox
```

补 `cwd` 后实测成功，返回正常 `initialize` 响应：

```
{"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18", ...}}
```

这个缺陷的表现形式特别坑：客户端侧只显示「工具列表为空」，**没有任何报错**，
用户会以为配置没生效而去反复改 JSON。


## py3.10 降级路径：不静默跳过

首版在无 `tomllib` 时直接 `print("SKIP")` + `return`。这**正是本仓库一路在打击的
反模式** —— `check_zero_eda.py` 抓的就是「测试被静默跳过却显示通过」。

改为降级不跳过：py3.10 走 `_pyproject_reduced_checks()` 行扫描，覆盖两个真实
踩过的 PEP 违规（621 authors / 639 license），其余字段交由 5 个 py3.11+ 矩阵
节点和 build job 覆盖。降级路径同样做了反假绿：

```
正常配置                 -> 通过
注入 authors.url         -> 抓到
注入 License::classifier -> 抓到
```

刻意只做行扫描而不写半个 TOML 解析器：降级路径宁可少覆盖，也不要引入会误报
的实现 —— 误报会让人学会忽略这个测试。

## 变更清单

- `pyproject.toml`：+`authors` / `keywords`(17) / `classifiers`(11) / `[project.urls]`(6 项)
- `tests/test_tooling_coverage.py`：+`test_pyproject_metadata_is_pypi_and_setuptools_valid`（5 条断言 + 注册）
- `tests/test_tooling_coverage.py`：+`_pyproject_reduced_checks`（py3.10 无 tomllib 时的降级路径，不静默跳过）
- `README.md`：+`## 安装` 章节；修正 2 处 MCP 配置缺 `cwd`

## 校验

- `ruff check fpga_toolbox tests scripts` → All checks passed
- `verify_invariants.py --fast` → 5 层全 PASS（90 诊断码 / 29 工具 / 159→160 changelog）
- `docs/build_docs_html.py --check` → HTML 与 markdown 同步
- `python -m build` → sdist + wheel 构建成功
- 干净 venv 安装 → 版本 / 90 诊断码 / 29 工具 / CLI / 端到端 `lint_tb` 全部正常

# 323 · changelog 改号导致 CI 校验失败：未跟踪文件的 mv 陷阱

## 来源：322 改号时引入的 CI 失败（本轮修复）

322 我把 `changelog/321-self-auditor-a1-extraction.md` 改号为 322（因为 321 已被
HTML 回退条占用）。做法是 `mv` 旧文件到新名 + 改 INDEX 链接。

**但旧文件 321 从未被 git 跟踪**——它是上上条 docs commit（321 那条）新建的，
而那条 commit 我用的是 `git add` 指定文件。`mv` 后 git 认为旧文件是 **deleted**
（未提交的删除），新文件是 untracked。

我 `git status` 只看了 `git status --short`（显示 ` D changelog/321-...`），
**误以为那是"已提交的 321 被删"**，实际是"未跟踪的 321 还没提交就被改名了"。
结果推送的代码里：321 文件不存在、但 INDEX/CHANGELOG 引用它 → CI 的
changelog 索引校验失败（6 个 job 全红）：

```
test_eda_tools.py::test_doc_tool_count_gate_catches_drift
AssertionError: changelog 索引/摘要校验失败
```

## 修复

提交那个删除：321 确实该消失（内容已改号为 322 并登记 INDEX），`git add -A
changelog/` 把删除记录提交。CI 随即全绿（run `47656631251`）。

## 验证

| 检查 | 结果 |
|---|---|
| `sync_changelog_index.py` | 编号唯一、INDEX 完整 |
| **GitHub Actions**（run `47656631251`）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **`mv` 一个未跟踪文件后，`git status` 的 `D` 是"未提交的删除"，不是
   "已提交内容的删除"。** 改名未跟踪文件必须显式提交删除记录，否则远端仍是
   旧状态（引用一个不存在的文件）。
2. **本地 `verify_invariants --fast` 说 OK ≠ CI OK。** 本地跑 sync 说"编号
   唯一 INDEX 完整"——但那是基于**本地工作树**（321 文件已物理删除）；CI 拉
   的是 **git 状态**（321 文件还在、未提交删除）。两边看的不是同一份状态。
3. **改号/changelog 重命名后，必须 `git add -A changelog/` 把删除也提交。**
   只 `git add` 新文件会漏掉删除记录，远端会引用一个不存在的文件。
4. **`git status --short` 的 ` D` 前缀要看清。** ` D`（工作树删除）vs
   `D `（已暂存删除）含义不同；` D` 表示删除还没进暂存区，推送时不会带这个
   删除。

# 331 · sandbox clean=False 拒绝目标侧符号链接逃逸（P0）

## 来源：外部代码审查 P0-3（已复现）

外部审查 P0-3：`sandbox_copier.py` 在 `clean=False` 时跟随目标符号链接覆盖
沙箱外文件。

## 复现

预置目标侧符号链接 `sandbox/a.sv -> ../outside.txt` 后调用
`copy_sandbox(..., clean=False)`，`shutil.copy2` 跟随链接覆盖了沙箱外的
`outside.txt` 且返回 `ok=True`（沙箱逃逸写）。

## 根因

阶段 1 的符号链接逃逸防护**只校验源侧**（`real_src` 解析后须落在 `root`
内，L186-195），**未校验目标侧 dst**。`clean=False` 时（不清空沙箱）若 dst
已是指向沙箱外的符号链接，阶段 2 的 `shutil.copy2(src, dst)` 会跟随链接
写到沙箱外。

## 修法

`plan.append` 前确认 dst 本身不是符号链接，否则拒绝：

```python
_dst = dst_root / rel_path
if _dst.is_symlink():
    return err_result("copy_sandbox",
        f"Refusing to stage '{rel}': destination '{_dst}' is a symlink "
        f"that may escape the sandbox root '{dst_root}' (clean=False does "
        f"not clear it first).")
plan.append((key, src, _dst))
```

## 验证

| 检查 | 结果 |
|---|---|
| 符号链接逃逸 | `ok=False`（不再覆盖沙箱外文件）|
| 沙箱外 `outside.txt` | 保持 `ORIGINAL` 未被覆盖 |
| `test_repo_and_sandbox_coverage.py` | 全 PASS |
| verify_invariants --fast | 5/5 层通过 |
| **GitHub Actions**（run `47834950366`）| **`conclusion=success`**，8/8 job 全过 |

## 沉淀

1. **符号链接逃逸防护要校验两侧。** 阶段 1 原本只校验源侧（src 解析后须在
   root 内），漏了目标侧（dst 是符号链接跟随写到 root 外）。**安全边界要
   双向校验**：进来的不能越界，出去的也不能越界。
2. **clean=False 是逃逸的触发条件。** clean=True 会清空沙箱（顺带清掉符号
   链接），clean=False 保留原有内容（含符号链接）—— 这正是逃逸的入口。
   非清空模式更要校验目标侧。
3. **P0 级沙箱逃逸的复现要按审查的精确步骤。** 我第一次复现参数不对
   （project_root/relative_files 关系），得到 `Source file missing` 而非
   逃逸。按审查的精确步骤（源在 root 根、符号链接在 sandbox）才复现成功。

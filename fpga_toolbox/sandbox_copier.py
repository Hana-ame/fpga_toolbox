"""Tool 3: Copy resolved RTL/header files into an isolated sandbox with SHA-256 checksums.

Safety contract:
  * The sandbox may never be the project root, nor an ancestor of it.
  * Cleaning is only performed on a directory carrying the sandbox marker,
    unless the caller explicitly passes ``force=True``.
  * Relative directory layout is preserved, so ``rtl/a/common.sv`` and
    ``rtl/b/common.sv`` stay distinct and ``include`` paths keep working.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

if __package__ in (None, ""):
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
    __package__ = "fpga_toolbox"

from .core.types import err_result, ok_result

MARKER_NAME = ".fpga_sandbox"

_INC_LOCAL_RE = re.compile(r'`include\s+"([^"]+)"')


def _missing_included_files(dst_root: Path, copied: List[Dict[str, Any]], root: Path) -> List[str]:
    """检测沙箱内文件的 `include "xxx"` 指向的本地文件是否未进沙箱。

    背景（真实踩坑）：copy_sandbox 按调用方给的 relative_files 复制，但调用方
    （AI agent）常只列顶层文件而漏掉被 `include 的子模块 —— 沙箱静默缺依赖，
    里面的 RTL 无法编译。这里主动扫描沙箱内文件的 `include，指向的本地文件
    存在但不在沙箱时给出告警，把「静默产生不可编译的沙箱」变成「主动提醒」。
    纯信息性（不改 ok 状态）：调用方可能有意只复制部分文件。
    """
    missing = []
    staged = {c["staged_rel"].replace("\\", "/") for c in copied}
    for c in copied:
        dst = Path(c["staged_path"])
        try:
            txt = dst.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in _INC_LOCAL_RE.finditer(txt):
            inc = m.group(1)
            # 只关心带 .v/.sv/.vh/.svh 后缀的本地 include（跳过 <> 形式）
            if not inc.endswith((".v", ".sv", ".vh", ".svh")):
                continue
            # 已在沙箱内？`staged` 存的是**相对布局**路径（如 `rtl/sub/defs.svh`），
            # 而 `inc` 是 include 指令里的裸名/相对名（如 `defs.svh` 或
            # `../common/x.svh`）。直接 `inc in staged` 只对根目录裸 include 成立，
            # 对「include 与被 include 文件同处一个子目录」的常见布局会误报缺失
            # （实测 `rtl/sub/top.sv` include `defs.svh`、两者都已 staged，仍报警）。
            # 正确判据：按 staged 文件的**同目录相对布局**拼出候选路径再看是否 staged。
            # **代码审查 F-09（P1）**：`Path("rtl/sub") / "../common/x.svh"`
            # 得到的 `rtl/sub/../common/x.svh` **不会**自动折叠 `..`，
            # 于是它无法匹配 staged 集合里的 `rtl/common/x.svh` —— 即使两个
            # 文件都已复制，也会误报「exists in project but not staged」。
            # 用 posixpath.normpath 显式折叠。
            import posixpath
            staged_rel_dir = str(Path(c["staged_rel"]).parent)
            if staged_rel_dir in (".", ""):
                cand_staged = inc
            else:
                cand_staged = posixpath.normpath(
                    posixpath.join(staged_rel_dir.replace("\\", "/"), inc))
            if inc in staged or cand_staged in staged:
                continue
            # 项目里是否存在这个被 include 的文件（按 staged 文件的相对布局找）
            proj_candidate = (root / c["source_rel"]).parent / inc
            if proj_candidate.exists():
                missing.append(
                    f"{c['staged_rel']} includes {inc} — exists in project but not staged "
                    "(sandbox RTL may not compile)")
    return missing



def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _clear_dir(target: Path) -> None:
    for entry in target.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def tool_copy_sandbox(
    project_root: str,
    relative_files: List[str],
    sandbox_dir: str,
    clean: bool = True,
    force: bool = False,
) -> Dict[str, Any]:
    root = Path(project_root).resolve()
    dst_root = Path(sandbox_dir).resolve()

    if not root.is_dir():
        return err_result("copy_sandbox", f"Project root not found: {root}")
    if not relative_files:
        return err_result("copy_sandbox", "relative_files is empty; nothing to stage.")

    if dst_root == root:
        return err_result("copy_sandbox", f"Refusing to use the project root as sandbox: {dst_root}")
    if _is_within(root, dst_root):
        return err_result(
            "copy_sandbox",
            f"Refusing to stage into '{dst_root}': it is an ancestor of the project root '{root}'.",
        )
    if dst_root.parent == dst_root:
        return err_result("copy_sandbox", f"Refusing to use a filesystem root as sandbox: {dst_root}")
    if dst_root == Path.home().resolve():
        return err_result("copy_sandbox", f"Refusing to use the home directory as sandbox: {dst_root}")

    # 「是否允许清理」的判定放在预校验之前（纯只读，不产生副作用）；
    # 真正的 `_clear_dir` 推迟到阶段 2 —— 否则预校验失败时已把旧沙箱清空，
    # 调用方拿到 ok=False 却发现原有内容没了。
    needs_clean = False
    if dst_root.exists():
        if not dst_root.is_dir():
            return err_result("copy_sandbox", f"Sandbox path exists but is not a directory: {dst_root}")
        if clean and any(dst_root.iterdir()):
            marked = (dst_root / MARKER_NAME).is_file()
            if not marked and not force:
                return err_result(
                    "copy_sandbox",
                    f"Refusing to clean '{dst_root}': it is not empty and carries no {MARKER_NAME} marker. "
                    "Pass force=True if you really intend to wipe it.",
                )
            needs_clean = True

    # ---------------------------------------------------------------
    # 阶段 1：**纯只读预校验**
    #
    # 旧实现边校验边复制：先 mkdir + 写 MARKER，然后逐项校验并立刻 copy2。
    # 中途任一项失败（符号链接逃逸、文件缺失、路径非法）就直接 return
    # err_result —— 而此时前面几项**已经写进沙箱**，留下半成品目录（还带着
    # "Safe to clean" 的标记文件），调用方看到 ok=False 却不知道沙箱里已经有
    # 一堆文件，下次运行还可能复用这些陈旧内容。实测
    #   relative_files=['good.sv', 'evil.sv']  （evil.sv -> /etc/passwd）
    # 返回 ok=False，但沙箱里已有 good.sv + .fpga_sandbox。
    #
    # 现在把所有校验（路径可移植性、存在性、是否目录、符号链接逃逸、重复项）
    # 全部前置到这一阶段，**不碰文件系统**；只有全部通过才进入阶段 2 写盘。
    # 这样失败时目标目录要么原封不动（原本不存在则仍不存在），要么保持调用前
    # 的内容，绝不会留下半成品。
    # ---------------------------------------------------------------
    plan: List[Tuple[str, Path, Path]] = []   # (relative key, src, dst)
    seen = set()
    for rel in relative_files:
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            return err_result("copy_sandbox", f"Rejected non-portable relative path: {rel}")
        src = root / rel_path
        if not src.is_file():
            # 区分「不存在」与「是目录」：`relative_files` 只接受**文件**，
            # 传目录时旧文案一律说 "Source file missing"，用户会以为路径拼错，
            # 实际是自己给了个目录。
            if src.is_dir():
                return err_result(
                    "copy_sandbox",
                    f"Source path is a directory, not a file: {src}. "
                    "relative_files must list individual files (expand the directory "
                    "first, e.g. from index_repo/resolve_deps output).",
                )
            return err_result("copy_sandbox", f"Source file missing: {src}")

        # 符号链接逃逸防护：上面只校验了相对路径字符串不含 ".."，但 ``src`` 可能
        # 是项目内的符号链接（文件或目录），``is_file()`` / ``shutil.copy2`` 都会
        # 跟随它读到项目根之外的内容，把任意文件「搬」进沙箱并算进 sha256。
        # 这里解析真实路径，确认它仍落在 root 之内；项目内部的相对符号链接
        # （如 x/alias.sv -> ../y/real.sv）解析后仍在 root 内，照常放行。
        try:
            real_src = src.resolve(strict=True)
        except OSError:
            return err_result("copy_sandbox", f"Source file missing: {src}")
        if not _is_within(real_src, root):
            return err_result(
                "copy_sandbox",
                f"Refusing to stage '{rel}': it resolves outside the project root "
                f"('{real_src}' is not within '{root}').",
            )

        key = str(rel_path).replace("\\", "/")
        if key in seen:
            continue
        seen.add(key)
        _dst = dst_root / rel_path
        # **P0 目标侧符号链接逃逸（审查 331 + 后续审计）**：阶段 1 原本只校验**源侧**
        # real_src 符号链接逃逸。clean=False 时（不清空沙箱）若沙箱内有符号链接，
        # copy2 / write_text 会跟随它覆盖沙箱外的文件。这里做三层防护：
        #   (a) `_dst` 自身是符号链接 -> 拒绝；
        #   (b) `_dst` 的任一祖先目录是符号链接 -> 拒绝（实测 sb/sub -> ../outside 时
        #       `_dst = sb/sub/a.sv` 本身不是符号链接，但 copy2 会经链接写到沙箱外）；
        #   (c) resolve 后仍必须落在 dst_root 内（兜底，覆盖 (a)/(b) 未枚举到的形态）。
        if _dst.is_symlink():
            return err_result(
                "copy_sandbox",
                f"Refusing to stage '{rel}': destination '{_dst}' is a symlink "
                f"that may escape the sandbox root '{dst_root}' (clean=False does "
                f"not clear it first).",
            )
        for _anc in _dst.parents:
            if _anc == dst_root:
                break
            if _anc.is_symlink():
                return err_result(
                    "copy_sandbox",
                    f"Refusing to stage '{rel}': an ancestor directory '{_anc}' of the "
                    f"destination '{_dst}' is a symlink that may escape the sandbox "
                    f"root '{dst_root}' (clean=False does not clear it first).",
                )
        try:
            real_dst = _dst.resolve()
        except OSError:
            return err_result("copy_sandbox", f"Cannot resolve destination for '{rel}': {_dst}")
        if not _is_within(real_dst, dst_root.resolve()):
            return err_result(
                "copy_sandbox",
                f"Refusing to stage '{rel}': destination '{_dst}' resolves to "
                f"'{real_dst}' which is outside the sandbox root '{dst_root}'.",
            )
        plan.append((key, src, _dst))

    # ---------------------------------------------------------------
    # 阶段 2：写盘（预校验已全部通过，此阶段不应再失败）
    # ---------------------------------------------------------------
    if needs_clean:
        _clear_dir(dst_root)
    dst_root.mkdir(parents=True, exist_ok=True)
    # marker 符号链接逃逸：clean=False 时沙箱内残留的 (dst_root/MARKER_NAME) 可能
    # 是指向沙箱外的符号链接，write_text 会经它覆盖外部文件。与目标侧防护一致，
    # 这里拒绝 marker 自身是符号链接的沙箱。
    _marker = dst_root / MARKER_NAME
    if _marker.is_symlink():
        return err_result(
            "copy_sandbox",
            f"Refusing to write the {MARKER_NAME} marker: '{_marker}' is a symlink "
            f"that may escape the sandbox root '{dst_root}' (clean=False does not "
            f"clear it first).",
        )
    _marker.write_text(
        "Created by fpga_toolbox.copy_sandbox. Safe to clean.\n", encoding="utf-8"
    )

    copied: List[Dict[str, Any]] = []
    for key, src, dst in plan:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append({
            "source_rel": key,
            "staged_rel": str(dst.relative_to(dst_root)).replace("\\", "/"),
            "staged_path": str(dst.resolve()),
            "filename": dst.name,
            "sha256_prefix": hashlib.sha256(dst.read_bytes()).hexdigest()[:16],
        })

    return ok_result("copy_sandbox", {
        "sandbox_dir": str(dst_root.resolve()),
        "source_project_untouched": True,
        "layout_preserved": True,
        "file_count": len(copied),
        "files": copied,
        # include 完整性检查：沙箱内文件若 `include "xxx"` 指向存在但未复制
        # 的本地文件，沙箱将无法编译。主动报告，避免静默缺依赖。
        "include_warnings": _missing_included_files(dst_root, copied, root),
    })


if __name__ == "__main__":
    import sys

    from .cli import run_single_tool

    sys.exit(run_single_tool("copy_sandbox"))

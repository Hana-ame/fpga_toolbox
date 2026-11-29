#!/usr/bin/env bash
# Install local Git pre-commit hook enforcing fpga_toolbox invariants before every commit.
set -euo pipefail

# 用 git 自己定位仓库根，而不是假设脚本被放在 <repo>/scripts/ 下。
# 旧实现 REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" 假设脚本
# 总在 scripts/ 里 —— 用户把脚本复制到别处（如仓库根、/tmp）运行时，REPO_ROOT
# 会指到错误位置，误报 "Not a git repository"（实测踩坑）。
# git rev-parse --show-toplevel 基于【当前工作目录】定位真实仓库根，任意位置
# 运行都正确。hook 里的 python3 scripts/... 也用相对仓库根的路径，一致。
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || true)"
if [ -z "$REPO_ROOT" ]; then
  echo "Not a git repository (run this from inside the fpga_toolbox repo, or 'git init' first)." >&2
  exit 1
fi
# 用 `git rev-parse --git-dir` 而不是假设 $REPO_ROOT/.git 是**目录**：
# git worktree / submodule 里 .git 是一个**文件**（指向真正的 gitdir），
# 旧判据 `[ ! -d "$REPO_ROOT/.git" ]` 会把合法仓库误判成非仓库并退出 1。
GIT_DIR="$(git -C "$REPO_ROOT" rev-parse --git-dir 2>/dev/null || true)"
if [ -z "$GIT_DIR" ]; then
  echo "Not a git repository (run this from inside the fpga_toolbox repo, or 'git init' first)." >&2
  exit 1
fi
case "$GIT_DIR" in
  /*) HOOK_BASE="$GIT_DIR" ;;
  *)  HOOK_BASE="$REPO_ROOT/$GIT_DIR" ;;
esac
# worktree 的 gitdir（.git/worktrees/<name>/）下默认**没有** hooks 目录，
# 且 git 只认主仓库的 hooks 路径。用 `git rev-parse --git-path hooks` 让 git
# 自己给出正确位置（主仓库 .git/hooks 或 worktree 对应路径）。
HOOKS_DIR="$(git -C "$REPO_ROOT" rev-parse --git-path hooks 2>/dev/null || true)"
case "$HOOKS_DIR" in
  /*) : ;;
  *)  HOOKS_DIR="$REPO_ROOT/$HOOKS_DIR" ;;
esac
[ -n "$HOOKS_DIR" ] || HOOKS_DIR="$HOOK_BASE/hooks"
HOOK="$HOOKS_DIR/pre-commit"
cat > "$HOOK" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo "[pre-commit] Running fpga_toolbox invariant & intent-drift gate..."
python3 scripts/verify_invariants.py --fast
EOF
chmod +x "$HOOK"
echo "Installed pre-commit invariant gate at $HOOK"

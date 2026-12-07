"""远端 EDA 机 SSH/SCP 运行脚本生成（csh 安全）。

从 `eda_campaign.py` 拆出（P0-2）。所有插值必须过 `shlex.quote` ——
参数直接拼进 SSH 命令行是真实的命令注入面。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict

from ..core.types import err_result, ok_result

# 带千分位逗号的数字模式（真实 VCS/DC 日志常写 `10,000`）。若只写 (\d+)，
# `delivered=10,000` 会被截成 10，导致**静默错判通过**。



# host / tag / 文件名允许的字符。生成的脚本会被 scp 到远端执行，参数若含
# shell 元字符就能注入任意命令（实测 host='x"; touch /tmp/PWNED; "' 会真的
# 执行 touch）。这里做白名单校验，从源头挡住注入。
# 注意必须用 `\Z` 而不是 `$`：Python 的 `$` 也匹配「末尾换行符之前」的位置，
# 于是 `tag='t\n'` 能通过校验，插入脚本后变成
#   TAG="t
#   "
# —— 换行把字符串字面量截断，后续内容成为独立 shell 命令（实测 host='h\n'
# 生成 HOST="host1 后接换行）。这是可用的命令注入绕道，四个白名单全部改成 \Z。
# **代码审查 F-04（P0）**：字符白名单挡不住「前导 `-`」——OpenSSH 会把
# `ssh -Fevil.cfg host` 里的 `-F` 当成命令行选项，加载攻击者指定的配置文件
# （里面可写 `ProxyCommand` 直接执行任意命令）。所以必须显式拒绝以 `-` 开头，
# 并在生成的命令里加 `--` 选项终止符（双保险）。
# 同理 `local_script_name='-Sfoo.sh'` 会被 scp 当选项解析。
_HOST_RE = re.compile(r"^[A-Za-z0-9_.@:\[\]-]+\Z")

# remote_work_dir 允许目录分隔符（~/work、/tmp/foo），但绝不允许 shell 元字符：
# 它会被原文插进**远端执行**的脚本里（use_dev_shm=False 路径的
# `mkdir -p {remote_work_dir}/{tag}`）。漏校验它会让 host/tag/script 三道白名单
# 形同虚设 —— 攻击面从另一条参数绕进来。
_REMOTE_WORK_DIR_RE = re.compile(r"^[A-Za-z0-9_./~\-]+\Z")

_TAG_RE = re.compile(r"^[A-Za-z0-9_.-]+\Z")


def generate_remote_run_script(
    host: str,
    tag: str,
    local_script_name: str,
    remote_work_dir: str = "~/work",
    use_dev_shm: bool = True,
) -> str:
    """Generate a csh-safe remote SSH/SCP launcher with /dev/shm staging & progress tracking (§0.1, §9).

    参数会被写入待执行的 shell 脚本，因此做严格白名单校验：``host`` 只允许
    主机名/用户@主机/IPv6 括号形式，``tag`` 只允许 ``[A-Za-z0-9_.-]``，
    ``local_script_name`` 必须是纯文件名（不含路径与 shell 元字符），
    ``remote_work_dir`` 允许目录分隔符但同样拒绝 shell 元字符（它会被原文插进
    远端执行的脚本）。
    非法输入抛 ``ValueError`` 而不是生成一个带注入的脚本。
    """
    if not _HOST_RE.match(host):
        raise ValueError(
            f"Invalid host {host!r}: allowed characters are [A-Za-z0-9_.@:[]-] "
            "(user@host / IPv4 / [IPv6]). Shell metacharacters are rejected "
            "because the generated script is executed on the remote side."
        )
    if not _TAG_RE.match(tag):
        raise ValueError(
            f"Invalid tag {tag!r}: allowed characters are [A-Za-z0-9_.-]. "
            "The tag is used as a /dev/shm directory name in the generated script."
        )
    # 字符白名单挡不住**语义**危险：`.` 和 `..` 都只含允许字符，但它们作为
    # 路径段会让「清理临时目录」越界。旧实现只查字符，实测：
    #   tag='..'  -> WORK="/dev/shm/.."      -> 脚本执行 rm -rf /dev/shm/..  (= /dev)
    #   tag='.'   -> WORK="/dev/shm/."       -> rm -rf /dev/shm/.  (= /dev/shm 整目录)
    # 生成脚本末尾有 `rm -rf $WORK`，所以纯点的 tag 会删掉远超预期的东西
    # （与已修的 remote_work_dir='/' 属同一类问题，只是从 tag 侧绕进来）。
    # **代码审查 F-04（P0）**：旧写法 `".." in tag.split(".")` 是**恒假死代码**
    # —— 按 `.` 切分后的元素里不可能再含有 `..`。
    #
    # 但「修死代码」有两种做法，我选择保留**原设计的语义**（允许 `a..b`）：
    # `a..b` 作为单个路径段解析成 `/dev/shm/a..b`，**不发生目录穿越**
    # （`..` 只有单独成段时才有路径语义）。过度拒绝合法 tag 同样是缺陷 ——
    # 这条原则在本仓库其他地方也反复出现（误报会让工具失去价值）。
    #
    # 真正要防的是「某个路径段恰好是 `..`」，即按 `/` 切分后存在 `..` 段。
    # tag 里不允许 `/`（白名单已保证），所以这里只需拒绝纯点与含 `..` 段。
    if tag in (".", "..") or tag.startswith("-") or any(seg == ".." for seg in tag.split("/")):
        raise ValueError(
            f"Invalid tag {tag!r}: '.' and '..' are not valid directory names. "
            "The tag names a /dev/shm directory that the generated script later "
            "removes with rm -rf, so a dot-only tag would delete the parent."
        )
    if not _REMOTE_WORK_DIR_RE.match(remote_work_dir):
        raise ValueError(
            f"Invalid remote_work_dir {remote_work_dir!r}: allowed characters are "
            "[A-Za-z0-9_./~-] (e.g. ~/work, /tmp/foo). Shell metacharacters are "
            "rejected because remote_work_dir is interpolated verbatim into the "
            "script executed on the remote side (use_dev_shm=False path)."
        )
    # 字符白名单挡不住**语义**危险：`..` 和根路径都能构造出远超预期范围的
    # 删除命令。旧实现只查字符，实测：
    #   remote_work_dir='/'                -> WORK="//t"        -> rm -rf //t  (= /t)
    #   remote_work_dir='~/work/..'        -> WORK="~/work/../t" -> rm -rf ~/t
    #   remote_work_dir='/dev/shm/..'      -> WORK="/dev/shm/../t" -> rm -rf /t
    # 生成脚本末尾是 `$SSH_CMD "bash -c 'rm -rf $WORK'"`，于是「清理临时目录」
    # 会变成删除主目录下的任意同名目录。这里显式拒绝 `..` 段与根路径。
    _wd_norm = remote_work_dir.rstrip("/")
    if ".." in remote_work_dir.split("/") or _wd_norm in ("", "~", "/") or remote_work_dir.startswith("-"):
        raise ValueError(
            f"Invalid remote_work_dir {remote_work_dir!r}: must be a concrete "
            "sub-directory, not a root/'~' or a path containing '..'. The generated "
            "script ends with `rm -rf $WORK`, so a path that escapes the intended "
            "staging directory would delete unrelated files on the remote host."
        )
    # **F-04**：前导 `-` 会被 OpenSSH/scp 当成命令行选项
    # （`-Fevil.cfg` 加载恶意配置、`-Sfoo.sh` 劫持控制 socket）。
    if host.startswith("-"):
        raise ValueError(
            f"Invalid host {host!r}: a leading '-' would be parsed as an SSH/scp "
            "command-line option (e.g. `-F config` loads an attacker-supplied "
            "config whose ProxyCommand executes arbitrary commands)."
        )
    base = Path(local_script_name).name
    if local_script_name.startswith("-"):
        raise ValueError(
            f"Invalid local_script_name {local_script_name!r}: a leading '-' would "
            "be parsed as an scp option."
        )
    if base != local_script_name or base in (".", "..") or not re.match(r"^[A-Za-z0-9_.-]+\Z", base):
        raise ValueError(
            f"Invalid local_script_name {local_script_name!r}: must be a bare file "
            "name with only [A-Za-z0-9_.-] (no directories, no shell metacharacters)."
        )
    # 远端工作目录必须与 use_dev_shm 一致：脚本头把它算成 $WORK，下面的
    # mkdir/cd 以及**打印给用户的 scp/rm -rf 提示**都用 $WORK。
    # 旧实现只改了 mkdir/cd，末尾两条提示仍硬编码 /dev/shm/$TAG ——
    # use_dev_shm=False 时用户照着提示 scp 会去 /dev/shm 找一个不存在的目录
    # （报告其实在 remote_work_dir 下），rm -rf 也删不到真正的工作目录。
    work_dir = f"/dev/shm/{tag}" if use_dev_shm else f"{remote_work_dir}/{tag}"
    shm_line = f'  mkdir -p {work_dir} && cd {work_dir}\n'
    return f"""#!/usr/bin/env bash
# Auto-generated by fpga_toolbox.eda_campaign (csh-safe + /dev/shm tmpfs discipline)
set -euo pipefail
HOST="{host}"
TAG="{tag}"
WORK="{work_dir}"
SCRIPT="{local_script_name}"
SSH_CMD="ssh -- $HOST"
# **代码审查 F-05（P1）**：`scp` 必须与 `ssh` 用**同一套**可选 RSA 标志。
# 旧实现只给 `ssh` 加了 `-oHostKeyAlgorithms=+ssh-rsa ...`，`scp` 没加 —— 于是
# 在**恰恰需要** `FPGA_TOOLBOX_ALLOW_SSH_RSA=1` 的老服务器上，`scp` 会因算法
# 协商失败而挂掉（环境变量开了也没用）。这里把 scp 命令与 ssh 并排构建。
SCP_CMD="scp --"

# **代码审查 F-04（P0）**：
# * 旧实现硬编码 `-oHostKeyAlgorithms=+ssh-rsa -oPubkeyAcceptedKeyTypes=+ssh-rsa`
#   —— 无条件把已弃用的 SHA-1 算法重新启用，是**安全降级**。现在默认不带，
#   需要连老服务器时由用户显式设置 FPGA_TOOLBOX_ALLOW_SSH_RSA=1。
#   （注：早期注释把前缀误写成 FPFA_，实际环境变量名是 FPGA_TOOLBOX_*。）
# * `ssh` / `scp` 都加 `--` 终止符：即使 host 校验被绕过，`--` 也能阻止后续
#   参数被当成选项（双保险）。
if [ "${{FPGA_TOOLBOX_ALLOW_SSH_RSA:-0}}" = "1" ]; then
  SSH_CMD="ssh -oHostKeyAlgorithms=+ssh-rsa -oPubkeyAcceptedKeyTypes=+ssh-rsa -- $HOST"
  SCP_CMD="scp -oHostKeyAlgorithms=+ssh-rsa -oPubkeyAcceptedKeyTypes=+ssh-rsa --"
fi

# **代码审查 F-06（P1）**：脚本暂存路径带 `$TAG`。旧实现用
# `/tmp/$(basename "$SCRIPT")`、**不含 TAG** —— 两个不同 TAG 的 run 若复用同名
# 脚本、又落在同一台共享 EDA 主机上会互相覆盖 / 竞态（A 刚 scp 上去、B 立刻
# 覆盖，A 实际跑的是 B 的脚本）。带 TAG 后各 run 隔离。
REMOTE_SCRIPT="/tmp/${{TAG}}_$(basename "$SCRIPT")"

$SCP_CMD "$SCRIPT" "$HOST:$REMOTE_SCRIPT"
$SSH_CMD "bash -c '
{shm_line}  nohup bash $REMOTE_SCRIPT > /tmp/${{TAG}}.nohup 2>&1 &
  echo PID=\\$!
'"
echo "Launched $TAG on $HOST. Collect reports after completion:"
echo "  scp -r $HOST:$WORK/report ./${{TAG}}_report"
echo "  $SSH_CMD \\"bash -c 'rm -rf $WORK'\\""
"""

def tool_generate_remote_run_script(
    host: str,
    tag: str,
    local_script_name: str,
    remote_work_dir: str = "~/work",
    use_dev_shm: bool = True,
) -> Dict[str, Any]:
    """Generate a csh-safe remote SSH/SCP launcher script (returns the script text)."""
    try:
        script = generate_remote_run_script(
            host=host,
            tag=tag,
            local_script_name=local_script_name,
            remote_work_dir=remote_work_dir,
            use_dev_shm=use_dev_shm,
        )
    except ValueError as exc:
        # 非法输入是**用户错误**，要给结构化错误而不是让 ValueError 冒泡成
        # MCP 传输层错误（客户端会当成 server 崩了）。
        return err_result(
            "generate_remote_run_script",
            str(exc),
            diagnostics=[{
                "severity": "ERROR",
                "code": "E024",
                "path": "remote_run_script",
                "message": "Invalid launcher parameter; refused to generate a script that could inject or delete data.",
            }],
        )
    return ok_result("generate_remote_run_script", {
        "script": script,
        "sha256_prefix": hashlib.sha256(script.encode("utf-8")).hexdigest()[:16],
        "bytes": len(script.encode("utf-8")),
        "host": host,
        "tag": tag,
        "remote_work_dir": remote_work_dir,
        "use_dev_shm": bool(use_dev_shm),
    })

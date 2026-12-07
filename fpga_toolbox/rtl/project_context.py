"""工程编译上下文（ProjectContext）：filelist / 宏定义 / include 顺序。

## 为什么需要它

工具此前只看"单个 RTL 文件 + 向上爬 2 层目录猜 package"，这在**真实工程**里
系统性失效。四个已实测的卡点（全部来自真实工程评审，逐条验证成立）：

1. **`.f` filelist 不被支持** —— 真实工程的编译文件列表由 `.f`/`.lst` 给定，
   含**顺序**、`+incdir+`、`-D`、`-f` 嵌套。靠目录猜必然漏文件。
2. **`-D` 宏不被支持** —— 真实 RTL 用 `` `ifdef SIMULATION `` / `` `ifdef FPGA ``
   切换端口与例化。缺宏时 AST 与真实综合/仿真形态**不一致**（端口数都可能不同）。
3. **`-I` include 顺序不被支持** —— 同名 header（`defs.svh`）在多 IP 目录里
   大量重名，顺序决定哪个生效。
4. **多文件不传给仿真脚本** —— 生成的 `run.sh` 只传单个 DUT 文件，DUT 例化
   子模块或 import package 时必然编译失败（见 `emitters/postprocess.py`）。

## 设计

`ProjectContext` 是**纯数据 + 纯解析**，不 fork 任何工具：

    ctx = ProjectContext.from_filelist("rtl.f")
    ctx.defines                # ['SIMULATION', 'WIDTH=32']
    ctx.include_dirs           # 按 filelist 中出现顺序（顺序敏感）
    ctx.rtl_files              # 展开后的绝对路径（含嵌套 -f）
    ctx.compile_args()         # ['-D', 'SIMULATION', ..., '-I', ...]

各工具按需取用：`slang_backend` 用 `defines`/`include_dirs`/`rtl_files`；
`postprocess` 用 `rtl_files` 生成多文件仿真命令；`repo_indexer` 用
`rtl_files` 限定索引范围（避免 rglob 全仓）。

## filelist 语法（支持主流 simulator 共用的子集）

```
# 注释（# 或 //）
rtl/top.sv
rtl/sub/*.sv            # glob
+incdir+rtl/include     # include 目录（顺序敏感）
+define+SIMULATION      # 宏
+define+WIDTH=32        # 带值宏
-D SIMULATION           # VCS 风格宏
-I rtl/include          # VCS 风格 include
-f sub.f                # 嵌套 filelist
-F sub.f                # 同 -f（VCS 的绝对路径变体）
-y libdir               # 库目录（记录但不展开）
-v lib.v                # 库文件（记录）
```

不支持的语法（如 `-sverilog`、`-timescale=1ns/1ps`）**收集到 `unknown_options`
而不是静默丢弃** —— 「没解析 = 没生效」必须可见。
"""

from __future__ import annotations

import glob as _glob
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

#: RTL/header 扩展名（用于区分"要编译的文件"与"库文件"）。
RTL_SUFFIXES = frozenset({".v", ".sv", ".vh", ".svh", ".vp", ".vs"})

#: filelist 里以这些前缀开头的行是**编译选项**，不是文件。
_OPT_PREFIXES = ("+incdir+", "+define+", "+libext+", "-D", "-I", "-f", "-F",
                 "-y", "-v", "+incdir", "+define")

#: 嵌套 filelist 的最大深度（防循环引用把内存吃满）。
_MAX_NEST_DEPTH = 16


@dataclass
class ProjectContext:
    """一个工程的编译上下文：文件列表 + 宏 + include 目录。"""

    #: 要编译的 RTL/header 文件（绝对路径，**保持 filelist 中的顺序**）。
    #: 顺序重要：SystemVerilog 的 package 必须在 importer 之前编译。
    rtl_files: List[Path] = field(default_factory=list)
    #: 宏定义，形如 ``SIMULATION`` 或 ``WIDTH=32``（用户给的原始字符串）。
    defines: List[str] = field(default_factory=list)
    #: include 目录（绝对路径，**保持出现顺序**——同名 header 靠顺序裁决）。
    include_dirs: List[Path] = field(default_factory=list)
    #: 库目录（`-y`）与库文件（`-v`）：记录但不展开成 rtl_files。
    lib_dirs: List[Path] = field(default_factory=list)
    lib_files: List[Path] = field(default_factory=list)
    #: 未能识别的编译选项（**必须保留**：静默丢弃等于让调用方以为它生效了）。
    unknown_options: List[str] = field(default_factory=list)
    #: 解析过程中的告警（非致命：缺失文件、循环 filelist 等）。
    warnings: List[str] = field(default_factory=list)
    #: 已解析过的 filelist（防循环）。
    _seen_filelists: set = field(default_factory=set, repr=False)

    # -- 构造 -----------------------------------------------------------
    @classmethod
    def from_filelist(cls, filelist: str | Path) -> "ProjectContext":
        """从 `.f` / `.xpr` / `.bd` / `.qsf` / `.core` 构建上下文。**不存在时抛 FileNotFoundError**。

        调用方应先用 `try_from_filelist` 做容错版本。
        """
        p = Path(filelist)
        if not p.is_file():
            raise FileNotFoundError(f"filelist not found: {p}")
        suf = p.suffix.lower()
        if suf == ".xpr":
            return cls.from_vivado_xpr(p)
        if suf == ".bd":
            return cls.from_vivado_bd(p)
        if suf == ".qsf":
            return cls.from_quartus_qsf(p)
        if suf == ".core":
            return cls.from_fusesoc_core(p)
        ctx = cls()
        ctx._add_filelist(p.resolve(), depth=0)
        return ctx

    @classmethod
    def from_vivado_xpr(cls, xpr_path: str | Path) -> "ProjectContext":
        """解析 Vivado `.xpr` XML 工程文件，提取 RTL/VHDL 文件、IncludeDirs 与 VerilogDefines。"""
        import xml.etree.ElementTree as ET
        p = Path(xpr_path).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Vivado .xpr not found: {p}")
        ctx = cls()
        root = ET.parse(p).getroot()
        base = p.parent
        for fnode in root.iter("File"):
            raw = fnode.attrib.get("Path") or ""
            if not raw:
                continue
            resolved_str = raw.replace("$PPRDIR", str(base)).replace("$PSRCDIR", str(base / (p.stem + ".srcs")))
            fp = Path(resolved_str)
            if not fp.is_absolute():
                fp = (base / fp).resolve()
            if fp.suffix.lower() in (RTL_SUFFIXES | {".vhd", ".vhdl"}):
                if fp.is_file():
                    if fp not in ctx.rtl_files:
                        ctx.rtl_files.append(fp)
                else:
                    ctx.warnings.append(f"Vivado .xpr file not found on disk: {raw}")
        for onode in root.iter("Option"):
            oname = onode.attrib.get("Name") or ""
            oval = (onode.attrib.get("Val") or "").strip()
            if not oval:
                continue
            if oname == "IncludeDirs":
                for part in re.split(r"[\s;]+", oval):
                    if not part:
                        continue
                    dp = Path(part.replace("$PPRDIR", str(base)))
                    if not dp.is_absolute():
                        dp = (base / dp).resolve()
                    if dp not in ctx.include_dirs:
                        ctx.include_dirs.append(dp)
            elif oname == "VerilogDefines":
                for part in re.split(r"[\s;]+", oval):
                    if part and part not in ctx.defines:
                        ctx.defines.append(part)
        return ctx

    @classmethod
    def from_vivado_bd(cls, bd_path: str | Path) -> "ProjectContext":
        """解析 Vivado Block Design `.bd` JSON，提取其中的 IP 组件名与告警提示。"""
        import json as _json
        p = Path(bd_path).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Vivado .bd not found: {p}")
        ctx = cls()
        data = _json.loads(p.read_text(encoding="utf-8", errors="ignore"))
        comps = ((data.get("design") or {}).get("components") or {})
        for cname, cinfo in comps.items():
            vlnv = (cinfo or {}).get("vlnv") or ""
            ctx.warnings.append(f"Vivado BD component '{cname}' ({vlnv or 'unknown VLNV'}) — requires Vivado generated HDL wrapper/stubs")
        return ctx

    @classmethod
    def from_quartus_qsf(cls, qsf_path: str | Path) -> "ProjectContext":
        """解析 Intel Quartus `.qsf` 工程文件，提取 Verilog/SV/VHDL 文件、SEARCH_PATH 与 VERILOG_MACRO。"""
        p = Path(qsf_path).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Quartus .qsf not found: {p}")
        ctx = cls()
        base = p.parent
        _re_assign = re.compile(
            r'^\s*set_global_assignment\s+-name\s+([A-Z0-9_]+)\s+(?:"([^"]+)"|(\S+))',
            re.IGNORECASE,
        )
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = _re_assign.match(line)
            if not m:
                continue
            key = m.group(1).upper()
            val = (m.group(2) or m.group(3) or "").strip()
            if not val:
                continue
            if key in ("VERILOG_FILE", "SYSTEMVERILOG_FILE", "VHDL_FILE"):
                fp = Path(val)
                if not fp.is_absolute():
                    fp = (base / fp).resolve()
                if fp.is_file():
                    if fp not in ctx.rtl_files:
                        ctx.rtl_files.append(fp)
                else:
                    ctx.warnings.append(f"Quartus .qsf {key} not found on disk: {val}")
            elif key == "SEARCH_PATH":
                dp = Path(val)
                if not dp.is_absolute():
                    dp = (base / dp).resolve()
                if dp not in ctx.include_dirs:
                    ctx.include_dirs.append(dp)
            elif key == "VERILOG_MACRO":
                macro = val.strip('"').strip("'")
                if macro and macro not in ctx.defines:
                    ctx.defines.append(macro)
        return ctx

    @classmethod
    def from_fusesoc_core(cls, core_path: str | Path) -> "ProjectContext":
        """解析 FuseSoC CAPI2 `.core` YAML 文件，提取 filesets 中的 RTL 与 include_dirs。"""
        import yaml as _yaml
        p = Path(core_path).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"FuseSoC .core not found: {p}")
        ctx = cls()
        base = p.parent
        raw_lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        if raw_lines and raw_lines[0].strip().startswith("CAPI="):
            raw_lines = raw_lines[1:]
        doc = _yaml.safe_load("\n".join(raw_lines)) or {}
        filesets = doc.get("filesets") or {}
        for _fs_name, fs in filesets.items():
            if not isinstance(fs, dict):
                continue
            for item in (fs.get("files") or []):
                is_inc = False
                if isinstance(item, str):
                    rel = item
                elif isinstance(item, dict) and item:
                    rel = next(iter(item.keys()))
                    meta = item[rel] or {}
                    is_inc = bool(isinstance(meta, dict) and meta.get("is_include_file"))
                else:
                    continue
                fp = (base / rel).resolve()
                if is_inc:
                    if fp.parent not in ctx.include_dirs:
                        ctx.include_dirs.append(fp.parent)
                elif fp.is_file():
                    if fp not in ctx.rtl_files:
                        ctx.rtl_files.append(fp)
                else:
                    ctx.warnings.append(f"FuseSoC .core file not found on disk: {rel}")
        return ctx

    @classmethod
    def try_from_filelist(cls, filelist: Optional[str | Path]
                          ) -> Tuple[Optional["ProjectContext"], List[str]]:
        """容错版：返回 (ctx, warnings)。文件不存在时 ctx 为 None。"""
        if not filelist:
            return None, []
        try:
            ctx = cls.from_filelist(filelist)
        except FileNotFoundError as exc:
            return None, [str(exc)]
        return ctx, list(ctx.warnings)

    @classmethod
    def from_rtl_files(cls, files: List[str | Path]) -> "ProjectContext":
        """从显式文件列表构建（`staged_rtl_files` 这类调用方已有列表的场景）。"""
        ctx = cls()
        for f in files:
            fp = Path(f)
            if fp.is_file():
                ctx._add_rtl(fp.resolve())
            else:
                ctx.warnings.append(f"file not found (ignored): {fp}")
        return ctx

    # -- 内部 -----------------------------------------------------------
    def _add_rtl(self, p: Path) -> None:
        if p not in self.rtl_files:
            self.rtl_files.append(p)

    def _add_include(self, p: Path) -> None:
        if p not in self.include_dirs:
            self.include_dirs.append(p)

    def _add_define(self, d: str) -> None:
        d = d.strip()
        # `+define+A+B` 是**一个** +define+ 后跟多个宏（VCS 支持）
        if d and d not in self.defines:
            self.defines.append(d)

    def _add_filelist(self, fl: Path, depth: int) -> None:
        """解析一个 filelist（递归处理嵌套）。"""
        if depth > _MAX_NEST_DEPTH:
            self.warnings.append(
                f"filelist nesting deeper than {_MAX_NEST_DEPTH}; stopped at {fl}")
            return
        key = str(fl)
        if key in self._seen_filelists:
            self.warnings.append(f"circular filelist reference ignored: {fl}")
            return
        self._seen_filelists.add(key)

        try:
            text = fl.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            self.warnings.append(f"cannot read filelist {fl}: {exc}")
            return

        # 行尾续行符（`\`）先合并：filelist 常用它拆长行
        text = re.sub(r"\\\r?\n", " ", text)
        base = fl.parent
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("//"):
                continue
            self._parse_line(line, base, depth)

    def _resolve(self, token: str, base: Path) -> Optional[Path]:
        """把 filelist 里的路径 token 解析成绝对路径（相对 filelist 所在目录）。"""
        token = token.strip().strip('"').strip("'")
        if not token:
            return None
        p = Path(token)
        cand = p if p.is_absolute() else (base / p)
        return cand.resolve() if cand.exists() else None

    def _parse_line(self, line: str, base: Path, depth: int) -> None:
        # ---- +incdir+ 可跟多个目录：`+incdir+a+b` ----
        if line.startswith("+incdir+"):
            for d in line[len("+incdir+"):].split("+"):
                rp = self._resolve(d, base)
                if rp and rp.is_dir():
                    self._add_include(rp)
                elif d.strip():
                    self.warnings.append(f"include dir not found: {d.strip()}")
            return

        # ---- +define+ 可跟多个宏：`+define+A+B=1` ----
        if line.startswith("+define+"):
            for d in line[len("+define+"):].split("+"):
                if d.strip():
                    self._add_define(d)
            return

        # ---- 嵌套 filelist ----
        m = re.match(r"^(?:-f|-F)\s+(\S+)$", line)
        if m:
            rp = self._resolve(m.group(1), base)
            if rp and rp.is_file():
                self._add_filelist(rp, depth + 1)
            else:
                self.warnings.append(f"nested filelist not found: {m.group(1)}")
            return

        # ---- VCS 风格 -D / -I（可带或不带空格）----
        m = re.match(r"^(-D)\s*(\S+)$", line)
        if m:
            self._add_define(m.group(2))
            return
        m = re.match(r"^(-I)\s*(\S+)$", line)
        if m:
            rp = self._resolve(m.group(2), base)
            if rp and rp.is_dir():
                self._add_include(rp)
            else:
                self.warnings.append(f"include dir not found: {m.group(2)}")
            return

        # ---- 库目录/库文件（记录，不展开）----
        m = re.match(r"^-y\s+(\S+)$", line)
        if m:
            rp = self._resolve(m.group(1), base)
            if rp:
                self.lib_dirs.append(rp)
            else:
                self.warnings.append(f"lib dir not found: {m.group(1)}")
            return
        m = re.match(r"^-v\s+(\S+)$", line)
        if m:
            rp = self._resolve(m.group(1), base)
            if rp:
                self.lib_files.append(rp)
            else:
                self.warnings.append(f"lib file not found: {m.group(1)}")
            return

        # ---- 其它选项：**保留**而不是丢弃 ----
        if line.startswith("-") or line.startswith("+"):
            if not any(line.startswith(p) for p in ("+libext+",)):
                self.unknown_options.append(line)
            return

        # ---- 文件名（可能含 glob）----
        p = Path(line)
        cand = p if p.is_absolute() else (base / p)
        if any(ch in line for ch in "*?["):
            hits = sorted(_glob.glob(str(cand), recursive=True))
            if not hits:
                self.warnings.append(f"glob matched nothing: {line}")
            for h in hits:
                hp = Path(h)
                if hp.is_file():
                    self._add_rtl(hp.resolve())
            return
        if cand.is_file():
            self._add_rtl(cand.resolve())
        else:
            self.warnings.append(f"file not found: {line}")

    # -- 输出 -----------------------------------------------------------
    def compile_args(self) -> List[str]:
        """转成 slang/iverilog 通用的编译参数：`-D` 宏 + `-I` include。

        **顺序保持**：include_dirs 的顺序决定同名 header 谁生效，不能重排。
        """
        args: List[str] = []
        for d in self.defines:
            args.extend(["-D", d])
        for inc in self.include_dirs:
            args.extend(["-I", str(inc)])
        return args

    def verilator_args(self) -> List[str]:
        """Verilator 用 `+define+` 与 `+incdir+` 前缀形式。"""
        args: List[str] = []
        for d in self.defines:
            args.append(f"+define+{d}")
        for inc in self.include_dirs:
            args.append(f"+incdir+{inc}")
        return args

    def rtl_file_strs(self) -> List[str]:
        return [str(p) for p in self.rtl_files]

    def is_empty(self) -> bool:
        return not self.rtl_files and not self.defines and not self.include_dirs

    def summary(self) -> Dict[str, Any]:
        """结构化摘要（供工具 `data` 字段回显，便于调用方确认上下文生效）。"""
        return {
            "rtl_file_count": len(self.rtl_files),
            "rtl_files": self.rtl_file_strs()[:200],
            "defines": list(self.defines),
            "include_dirs": [str(d) for d in self.include_dirs],
            "lib_dirs": [str(d) for d in self.lib_dirs],
            "lib_files": [str(p) for p in self.lib_files],
            "unknown_options": list(self.unknown_options),
            "warnings": list(self.warnings),
        }

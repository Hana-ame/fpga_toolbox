"""按职责域 × 流程阶段组织的工具目录，支持关键词搜索。

## 为什么需要

32 个工具平铺在 `TOOL_REGISTRY` 里，Agent 只能靠 `tools/list` 的英文 description
逐个猜「这个任务该用哪个」。真实使用是**按职责问**的：

    「我要看波形」       -> diagnose_waveform / trace_replay
    「我要跑综合看 QoR」 -> run_yosys_lint / parse_yosys_stat / parse_vivado_qor ...
    「前后流程」         -> 前处理 index_repo / 后处理 render_visual_report

本模块给每个工具打**职责域**（domain）+ **流程阶段**（stage）双标签，并提供
`search_tools()` 按关键词（中英文职责、域名、阶段名、工具名）检索。

## 双维度

* **domain**：职责域 —— 这个工具「和什么打交道」：
  ``rtl``（Verilog/SV 设计文件）/ ``verification``（UVM/测试台/变异/形式化）/
  ``eda``（仿真器/综合器/厂商工具）/ ``report``（波形/报告呈现）/
  ``infra``（工程索引/沙箱/远程）
* **stage**：流程阶段 —— 在验证流程的哪一段：
  ``pre``（前处理：解析/索引/提取）/ ``generate``（生成测试台/harness）/
  ``run``（执行：仿真/综合/形式化/变异）/ ``post``（后处理：解析日志/QoR/报告）/
  ``analyze``（分析：波形诊断/CDC/覆盖率）

数据是**静态表**（不是从 docstring 猜的），与 registry 的工具名对账：
`validate_catalog()` 保证目录里的名字都在 registry 里、且 registry 里的每个工具
都被分类（防止加了工具忘分类）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .registry import TOOL_REGISTRY

#: domain（职责域）标签的说明 —— 搜索结果里展示给调用方，讲清「这个域管什么」。
DOMAINS: Dict[str, str] = {
    "rtl": "Verilog/SystemVerilog 设计文件：解析、接口提取、约束 lint、CDC",
    "verification": "UVM/测试台/变异/形式化：证明设计对不对",
    "eda": "外部 EDA 工具交互：仿真器(verilator/cocotb/iverilog)、综合(Yosys)、厂商 QoR(Vivado/Quartus/DC/PT/OpenLane)",
    "report": "波形与报告呈现：把跑完的结果变成人/AI 可读的结论",
    "infra": "工程基础设施：仓库索引、依赖、沙箱隔离、远程脚本",
}

#: stage（流程阶段）标签的说明。
STAGES: Dict[str, str] = {
    "pre": "前处理：跑任何验证前，先解析 RTL、建索引、提取接口、隔离沙箱",
    "generate": "生成：产出测试台 / harness / 变异 spec",
    "run": "执行：真正跑仿真 / 综合 / 形式化 / 变异",
    "post": "后处理：解析仿真日志、厂商 QoR 报告、覆盖率",
    "analyze": "分析：波形诊断、CDC 检查、结论提炼",
}

#: 32 个工具的 (domain, stage) 双标签 + 一句话「什么时候用它」。
#:
#: 维护规则：新增工具时在这里加一行，否则 `validate_catalog()` 会报
#: 「registry 里有工具未分类」。标签是刻意冗余的（同工具可命中多个关键词），
#: 让 `search_tools("波形")` 这类模糊职责提问也能命中。
CATALOG: List[Dict[str, str]] = [
    # --- infra / pre：先建索引、隔离 ---
    {"tool": "index_repo", "domain": "infra", "stage": "pre",
     "when": "开工前把 RTL 仓库建成模块/例化/header 索引，后续工具都依赖它",
     "keywords": ["索引", "index", "仓库", "repo", "模块", "例化", "header"]},
    {"tool": "resolve_deps", "domain": "infra", "stage": "pre",
     "when": "算某模块的传递依赖闭包 / DAG（要知道编译哪些文件、依赖谁）",
     "keywords": ["依赖", "dependency", "闭包", "closure", "DAG", "编译顺序"]},
    {"tool": "copy_sandbox", "domain": "infra", "stage": "pre",
     "when": "把解析出的 RTL/头文件拷进隔离沙箱（带 SHA-256），防工具污染原工程",
     "keywords": ["沙箱", "sandbox", "隔离", "copy", "校验", "checksum"]},
    {"tool": "generate_remote_run_script", "domain": "infra", "stage": "run",
     "when": "生成 csh 安全的远程 SSH/SCP 启动脚本（把 run 投到远端机器）",
     "keywords": ["远程", "remote", "ssh", "scp", "脚本", "launcher"]},

    # --- rtl / pre：读设计、提取接口 ---
    {"tool": "extract_interfaces", "domain": "rtl", "stage": "pre",
     "when": "从 RTL 模块提取端口/接口（时钟、复位、总线、握手），生成测试台的前提",
     "keywords": ["接口", "interface", "端口", "port", "提取", "extract", "rtl", "解析"]},
    {"tool": "validate_contract", "domain": "rtl", "stage": "pre",
     "when": "校验 YAML/JSON 边界契约（含 APB、位域）合法后才能生成测试台",
     "keywords": ["契约", "contract", "校验", "validate", "yaml", "json", "边界"]},
    {"tool": "lint_constraints", "domain": "rtl", "stage": "pre",
     "when": "XDC/SDC 时序约束文件防静默通过 lint（拼错端口/重复 create_clock）",
     "keywords": ["约束", "constraint", "xdc", "sdc", "lint", "时序", "create_clock"]},

    # --- verification / generate：产出测试台、harness、变异 spec ---
    {"tool": "emit_testbench", "domain": "verification", "stage": "generate",
     "when": "把校验过的契约编译成 SV wrapper + SVA+bind 检查器",
     "keywords": ["测试台", "testbench", "sva", "bind", "生成", "emit", "契约"]},
    {"tool": "emit_harness", "domain": "verification", "stage": "generate",
     "when": "生成可组合的多端口 harness：把 DUT 每个端口都连上（零悬空）",
     "keywords": ["harness", "多端口", "multi-port", "连接", "悬空", "生成"]},
    {"tool": "suggest_mutations", "domain": "verification", "stage": "generate",
     "when": "从 RTL 源码自动生成变异 spec（比较/边界/运算符变异点）",
     "keywords": ["变异", "mutation", "建议", "suggest", "spec", "变异点"]},

    # --- verification / run：真跑验证 ---
    {"tool": "run_sim", "domain": "eda", "stage": "run",
     "when": "通过可插拔后端（verilator / cocotb / iverilog）跑一次仿真",
     "keywords": ["仿真", "simulate", "run_sim", "verilator", "cocotb", "iverilog", "跑"]},
    {"tool": "run_formal", "domain": "verification", "stage": "run",
     "when": "跑 Yosys 有界形式化验证（sat -prove-asserts），证伪时给反例",
     "keywords": ["形式化", "formal", "证明", "prove", "yosys", "sat", "反例"]},
    {"tool": "run_mutation", "domain": "verification", "stage": "run",
     "when": "跑参数化变异测试，给 killed/survived 分数（测测试台的强度）",
     "keywords": ["变异", "mutation", "killed", "survived", "分数", "测试强度"]},
    {"tool": "run_yosys_lint", "domain": "eda", "stage": "run",
     "when": "跑 Yosys 综合（read_verilog -sv + hierarchy）做可综合性检查",
     "keywords": ["综合", "synthesis", "yosys", "lint", "可综合性"]},
    {"tool": "detect_cdc", "domain": "rtl", "stage": "analyze",
     "when": "检测跨时钟域（CDC）采样冒险",
     "keywords": ["cdc", "跨时钟", "clock domain", "采样", "冒险", "hazard"]},
    {"tool": "coverage_gate", "domain": "verification", "stage": "post",
     "when": "解析 Verilator 覆盖率（coverage.dat / 文本）并设门禁",
     "keywords": ["覆盖率", "coverage", "verilator", "门禁", "gate"]},
    {"tool": "audit_harness", "domain": "verification", "stage": "analyze",
     "when": "故障注入自审：确认 lint/变异/覆盖率门禁不是假通过（反伪通过）",
     "keywords": ["自审", "audit", "假通过", "反伪", "护栏", "fault injection"]},

    # --- eda / post：解析日志、厂商 QoR ---
    {"tool": "normalize_sim_result", "domain": "eda", "stage": "post",
     "when": "把 cocotb JUnit XML / check JSON / SVA 日志 / Verilator 输出归一成统一结构",
     "keywords": ["归一", "normalize", "仿真结果", "junit", "xml", "日志", "仿真"]},
    {"tool": "parse_uvm_log", "domain": "eda", "stage": "post",
     "when": "解析 VCS/UVM 仿真日志成结构化 pass/fail",
     "keywords": ["uvm", "vcs", "日志", "log", "pass", "fail", "解析"]},
    {"tool": "parse_yosys_stat", "domain": "eda", "stage": "post",
     "when": "解析 Yosys stat 报告（资源统计，可带 nextpnr 器件报告）",
     "keywords": ["yosys", "stat", "资源", "统计", "nextpnr", "解析"]},
    {"tool": "parse_yosys_lint", "domain": "eda", "stage": "post",
     "when": "解析 Yosys 综合日志，标出可综合性隐患",
     "keywords": ["yosys", "综合", "synthesis", "日志", "隐患", "lint", "解析"]},
    {"tool": "parse_dc_pt_qor", "domain": "eda", "stage": "post",
     "when": "解析 Synopsys DC/PT QoR 报告（含原始日志）",
     "keywords": ["dc", "pt", "synopsys", "qor", "时序", "timing", "解析"]},
    {"tool": "parse_vivado_qor", "domain": "eda", "stage": "post",
     "when": "解析 Vivado 利用率报告 / 时序 summary",
     "keywords": ["vivado", "利用率", "utilization", "时序", "timing", "qor", "解析"]},
    {"tool": "parse_quartus_qor", "domain": "eda", "stage": "post",
     "when": "解析 Intel Quartus Fitter Summary（可带时序报告）",
     "keywords": ["quartus", "intel", "fitter", "qor", "时序", "解析"]},
    {"tool": "parse_openlane_qor", "domain": "eda", "stage": "post",
     "when": "解析 OpenLane/OpenROAD metrics.json 或 summary.rpt",
     "keywords": ["openlane", "openroad", "qor", "drc", "metrics", "解析"]},
    {"tool": "aggregate_seed_medians", "domain": "eda", "stage": "post",
     "when": "把多种子 QoR 跑聚合成中位数，标出离群种子",
     "keywords": ["多种子", "seed", "中位数", "median", "聚合", "qor", "离群"]},
    {"tool": "clean_pt_netlist", "domain": "eda", "stage": "post",
     "when": "剥掉 PT 网表里未解析的参数化 blackbox 例化（RDBUS/CLKBUF 等）",
     "keywords": ["网表", "netlist", "pt", "blackbox", "清理", "clean", "rdbus"]},

    # --- verification / report：波形与报告 ---
    {"tool": "compare_harness_transactions", "domain": "verification", "stage": "post",
     "when": "解析多端口 harness 仿真的 HARNESS_TXN JSON 行做事务比对",
     "keywords": ["比对", "compare", "事务", "transaction", "harness", "harness_txn"]},
    {"tool": "diagnose_waveform", "domain": "report", "stage": "analyze",
     "when": "把 VCD 波形分析成文字结论（给 AI/人看，找握手卡在哪一拍）",
     "keywords": ["波形", "waveform", "vcd", "诊断", "diagnose", "握手", "卡住"]},
    {"tool": "trace_replay", "domain": "report", "stage": "analyze",
     "when": "从 VCD 抓模块边界切片并导出回放驱动（复现某段波形）",
     "keywords": ["回放", "replay", "trace", "vcd", "切片", "复现", "跨时钟采样"]},
    {"tool": "render_visual_report", "domain": "report", "stage": "post",
     "when": "渲染独立 SVG 依赖拓扑 + HTML 报告（归档/转发）",
     "keywords": ["报告", "report", "渲染", "render", "html", "svg", "拓扑", "可视化"]},

    # --- verification / analyze：测试台质量 ---
    {"tool": "lint_tb", "domain": "verification", "stage": "analyze",
     "when": "SV 测试台/脚本静态反陷阱 lint（只 $display 不判定、握手死锁等）",
     "keywords": ["测试台", "lint_tb", "lint", "反陷阱", "判定", "死锁", "sv"]},
]

#: 按工具名建索引，O(1) 查某个工具的标签。
_BY_TOOL = {e["tool"]: e for e in CATALOG}


def validate_catalog() -> Dict[str, List[str]]:
    """目录与 registry 对账：两边名字必须完全一致。

    返回 ``{"missing": [...], "extra": [...]}``：
      * ``missing``：registry 里有、目录里没分类的工具（新增工具忘了登记）；
      * ``extra``：目录里有、registry 里没有的（工具改名/删除后目录没跟上）。
    两者都为空才算对齐。
    """
    reg = set(TOOL_REGISTRY)
    cat = set(_BY_TOOL)
    return {
        "missing": sorted(reg - cat),
        "extra": sorted(cat - reg),
    }


def search_tools(
    query: Optional[str] = None,
    *,
    domain: Optional[str] = None,
    stage: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按职责搜索工具，返回带说明的匹配列表。

    :param query: 自由文本关键词（中英文皆可），匹配工具名 / ``when`` / ``keywords``。
                  大小写不敏感。空/None 则列出全部（可被 domain/stage 过滤）。
    :param domain: 按职责域过滤（``rtl`` / ``verification`` / ``eda`` / ``report`` / ``infra``）。
    :param stage: 按流程阶段过滤（``pre`` / ``generate`` / ``run`` / ``post`` / ``analyze``）。

    返回按工具名排序的条目列表，每条含 ``tool`` / ``domain`` / ``stage`` /
    ``when``（一句话职责）/ ``description``（registry 里的英文说明）/
    ``required``（必需参数）/ ``matched_on``（命中了哪些关键词，便于解释「为什么
    搜到它」）。
    """
    q = (query or "").strip().lower()
    out: List[Dict[str, Any]] = []
    for entry in CATALOG:
        tool = entry["tool"]
        meta = TOOL_REGISTRY.get(tool)
        if meta is None:          # 目录有、registry 没有：跳过（validate_catalog 会报）
            continue
        if domain and entry["domain"] != domain:
            continue
        if stage and entry["stage"] != stage:
            continue
        matched: List[str] = []
        if q:
            haystack_name = tool.lower()
            when = entry["when"].lower()
            kws = [k.lower() for k in entry.get("keywords", [])]
            if q in haystack_name:
                matched.append(f"tool~{tool}")
            if q in when:
                matched.append("when")
            for k in kws:
                if q in k or k in q:
                    matched.append(f"kw:{k}")
            desc_l = meta["description"].lower()
            if q in desc_l:
                matched.append("description")
            if not matched:
                continue          # 有关键词但不匹配 -> 排除
        schema = meta.get("inputSchema", {})
        out.append({
            "tool": tool,
            "domain": entry["domain"],
            "domain_desc": DOMAINS.get(entry["domain"], ""),
            "stage": entry["stage"],
            "stage_desc": STAGES.get(entry["stage"], ""),
            "when": entry["when"],
            "description": meta["description"],
            "required": schema.get("required", []),
            "matched_on": matched,
        })
    out.sort(key=lambda e: e["tool"])
    return out

def tool_search_doc(query: str = "", *, domain: Optional[str] = None,
                    stage: Optional[str] = None) -> str:
    """把 search_tools 的结果渲染成 Markdown（给 MCP resource 用）。

    :param query: 职责关键词（中英文），如 ``波形`` / ``qor`` / ``cdc``。
    :param domain: 限定职责域（可选）。
    :param stage: 限定流程阶段（可选）。

    无匹配时给出「怎么改关键词」的引导，而不是空表格让调用方猜。
    """
    hits = search_tools(query, domain=domain, stage=stage)
    header = f"# 工具搜索：query={query!r}"
    filters = [f"domain={domain}" for _ in (0,) if domain] + \
              [f"stage={stage}" for _ in (0,) if stage]
    if filters:
        header += "  " + " ".join(filters)
    lines = [header, "", f"命中 {len(hits)} 个工具。", ""]
    if not hits:
        lines.append("没有匹配的工具。建议：")
        lines.append("")
        lines.append("- 换更笼统的职责词（如 `波形` / `综合` / `报告` / `覆盖率`）；")
        lines.append(f"- 或去掉关键词看某个职责域全貌：domain ∈ {sorted(DOMAINS)}；")
        lines.append(f"- 或按流程阶段看：stage ∈ {sorted(STAGES)}；")
        lines.append("- 或读 `fpga-toolbox://tools/catalog` 看按职责分组的全目录。")
        return "\n".join(lines) + "\n"
    lines.append("| 工具 | 职责域 | 流程阶段 | 什么时候用 |")
    lines.append("|---|---|---|---|")
    for e in hits:
        when = e["when"].replace("|", "\\|")
        lines.append(f"| `{e['tool']}` | {e['domain']} | {e['stage']} | {when} |")
    lines.append("")
    lines.append("调用方式：通过 `tools/call` 调用对应工具，参数见 "
                 "`tools/list` 的 inputSchema。")
    return "\n".join(lines) + "\n"

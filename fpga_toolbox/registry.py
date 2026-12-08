"""Central tool registry, MCP JSON Schema exporter, and uniform dispatcher (tool set derived from TOOL_REGISTRY; see len(TOOL_REGISTRY))."""

from __future__ import annotations

import inspect
import math
from typing import Any, Callable, Dict, List, Optional

from .constraint_lint import tool_lint_constraints
from .core.types import err_result
from .coverage_gate import tool_coverage_gate
from .eda.vendor_qor import tool_parse_openlane_qor, tool_parse_quartus_qor
from .eda_campaign import (
    tool_aggregate_seed_medians,
    tool_clean_pt_netlist,
    tool_detect_cdc,
    tool_generate_remote_run_script,
    tool_parse_dc_pt_qor,
    tool_parse_uvm_log,
    tool_parse_vivado_qor,
    tool_parse_yosys_lint,
    tool_parse_yosys_stat,
    tool_run_formal,
    tool_run_yosys_lint,
)
from .emitters.multi_port import tool_compare_harness_transactions, tool_emit_harness
from .iface_extractor import tool_extract_interfaces
from .mutation_runner import tool_run_mutation
from .repo_indexer import tool_index_repo, tool_resolve_deps
from .result_normalizer import tool_normalize_sim_result
from .sandbox_copier import tool_copy_sandbox
from .self_auditor import tool_audit_harness
from .sim_runner import tool_run_sim
from .suggest_mutations import tool_suggest_mutations
from .tb_emitter import tool_emit_testbench, tool_validate_contract
from .tb_linter import tool_lint_tb
from .trace_replay import tool_trace_replay
from .visual_renderer import tool_render_visual_report
from .waveform_diag import tool_diagnose_waveform

TOOL_REGISTRY: Dict[str, Dict[str, Any]] = {
    "index_repo": {
        "fn": tool_index_repo,
        "description": "Syntax-parse an RTL repo into a module, instantiation, and header index, with optional compile context (filelist/defines/inc_dirs) and persistent disk incremental cache.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_root": {"type": "string", "description": "Absolute or relative path to the RTL project root to index."},
                "filelist": {"type": "string", "description": "Optional project filelist (.f/.lst/.xpr/.qsf/.core) supplying defines and include directories."},
                "defines": {"type": "array", "items": {"type": "string"}, "description": "Optional preprocessor macro definitions (e.g. ['SIMULATION', 'WIDTH=32'])."},
                "inc_dirs": {"type": "array", "items": {"type": "string"}, "description": "Optional include search directories."},
                "use_cache": {"type": "boolean", "description": "Enable persistent disk incremental index cache keyed by file mtime/size/hash and compile context (default false)."},
                "cache_path": {"type": "string", "description": "Optional path for the persistent index cache JSON (default <project_root>/.fpga_toolbox_index_cache.json)."},
                "ignore_dirs": {"type": "array", "items": {"type": "string"}, "description": "Directory NAMES to prune while walking (default: .git, build, obj_dir, node_modules, venv, ...). Pruning is what keeps a real project indexable: build/ holds tens of thousands of .v artifacts that would otherwise be parsed as RTL. Pass [] to disable pruning entirely (e.g. RTL genuinely lives in a directory named build/); the response reports pruned_dirs either way so a wrong guess is visible."},
            },
            "required": ["project_root"],
            "additionalProperties": False,
        },
    },
    "resolve_deps": {
        "fn": tool_resolve_deps,
        "description": "Compute BFS transitive dependency closure and DAG edges for a target module.",
        "inputSchema": {
            "type": "object",
            "properties": {"target_module": {"type": "string", "description": "Name of the module whose transitive dependency closure should be computed."}, "repo_index": {"type": "object", "description": "Optional repo index output from index_repo (recomputed if omitted)."}, "project_root": {"type": "string", "description": "Path to the RTL project root."}, "stub_unresolved": {"type": "boolean", "description": "Emit port-level black-box stubs for unresolved instantiations (vendor primitives like MMCME2_BASE / xpm_fifo_sync, encrypted IP, missing submodules), inferred from the instantiation sites. The stub paths are appended to all_files so the design can elaborate in a sandbox. Default false: stubs have EMPTY behavior, so generating them silently would let 'compiles' mask 'functionally missing'. stubbed_modules lists what was stubbed."}, "stub_dir": {"type": "string", "description": "Directory for generated stub files (default <project_root>/.fpga_toolbox_stubs)."}},
            "required": ["target_module"],
            "additionalProperties": False
            },
    },
    "copy_sandbox": {
        "fn": tool_copy_sandbox,
        "description": "Copy resolved RTL/header files into an isolated sandbox with SHA-256 checksums. Preserves relative layout; refuses to target the project root or an ancestor of it, and only auto-cleans marked sandbox directories.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_root": {"type": "string", "description": "Path to the source RTL project root."},
                "relative_files": {"type": "array", "items": {"type": "string"}, "description": "Project-relative paths of the RTL/header files to stage into the sandbox."},
                "sandbox_dir": {"type": "string", "description": "Target sandbox directory (must not be the project root or an ancestor)."},
                "clean": {"type": "boolean", "description": "Clean an existing MARKED sandbox directory before copying (default TRUE: omitting this parameter wipes stale files from a previously created marked sandbox). Unmarked non-empty directories are always refused unless force=true."},
                "force": {"type": "boolean", "description": "DESTRUCTIVE: allow cleaning a non-empty directory that has NO sandbox marker (i.e. possibly the user's own files). Only pass when you truly intend to wipe that directory."},
            },
            "required": ["project_root", "relative_files", "sandbox_dir"],
            "additionalProperties": False
            },
    },
    "extract_interfaces": {
        "fn": tool_extract_interfaces,
        "description": "Parse RTL module ports (builtin or optional slang AST) and classify AXI4-Lite, AXI4-Stream, APB, SV interface/modport, clk/rst, and sideband ports.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rtl_file": {"type": "string", "description": "Path to the RTL source file to parse."},
                "module_name": {"type": "string", "description": "Optional module name to extract; extracts all modules when omitted."},
                "emit_draft_yaml": {"type": "string", "description": "Optional path to write a draft boundary contract YAML for downstream tools."},
                "staged_rtl_files": {"type": "array", "items": {"type": "string"}, "description": "Optional additional RTL files compiled together (e.g. packages) for cross-file imports."},
                "parser_backend": {"type": "string", "enum": ["auto", "builtin", "slang"], "description": "Port parser backend: auto (default), builtin, or slang (requires slang on PATH)."},
                "filelist": {"type": "string", "description": "Optional project filelist (.f/.lst/.xpr/.qsf/.core) supplying `+define+` macros, `+incdir+`/`-I` include order, and the full compile file set (supports nested -f and globs). Real RTL uses `ifdef SIMULATION / `ifdef FPGA to switch ports and instantiations: without the project's defines the parsed port list can differ from what is actually synthesized/simulated."},
                "param_overrides": {"type": "object", "description": "Optional parameter overrides (e.g. from instantiation_params like {'DATA_W': 64}) used to re-evaluate parameterized port widths."},
            },
            "required": ["rtl_file"],
            "additionalProperties": False
            },
    },
    "validate_contract": {
        "fn": tool_validate_contract,
        "description": "Validate YAML/JSON boundary contract (including APB, bitfields, and apb-regfile-spec/v2) and optionally cross-check against live RTL.",
        "inputSchema": {"type": "object", "properties": {"spec_path": {"type": "string", "description": "Path to the boundary contract YAML/JSON (or apb-regfile-spec/v2) to validate."}, "rtl_file": {"type": "string", "description": "Optional RTL file to cross-check the contract against."}}, "required": ["spec_path"],
            "additionalProperties": False
            },
    },
    "emit_testbench": {
        "fn": tool_emit_testbench,
        "description": "Compile a validated contract into SV wrapper, SVA+bind checker, and cocotb testbench (with write/readback & stress profile). With `protocol` set, instead emit a self-checking SystemVerilog testbench + Verilator runner natively for apb/axi4/axi4_stream/ahb_lite/ddr3/ddr4/ddr5/hbm/pcie/spi/ethernet/uart/i2c/wishbone (no spec_path needed).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec_path": {"type": "string", "description": "Path to the validated contract (with AXI4-Lite boundary) to generate a testbench for. Required unless `protocol` is set."},
                "out_dir": {"type": "string", "description": "Output directory for the generated wrapper/SVA/bind/cocotb artifacts."},
                "rtl_file": {"type": "string", "description": "Optional RTL file of the DUT to compile against. Required when `protocol` is set."},
                "protocol": {"type": "string", "enum": ["auto", "apb", "axi4", "axi4_stream", "ahb_lite", "ddr3", "ddr4", "ddr5", "hbm", "pcie", "spi", "ethernet", "uart", "i2c", "wishbone"], "description": "Emit a native multi-bus self-checking testbench for this protocol instead of the AXI4-Lite contract path. 'auto' picks the first supported interface found in rtl_file. IMPORTANT: AXI4-Lite is NOT selected through this parameter -- it is emitted by the CONTRACT path, so omit `protocol` entirely and pass `spec_path` (generate one with extract_interfaces(emit_draft_yaml=...)). Also, the classifier reports the bus as 'axi4_lite' while this enum spells it 'axi4'; they are different parameters, not aliases, and passing `protocol` on an AXI4-Lite DUT will be rejected."},
                "backend": {"type": "string", "enum": ["verilator", "iverilog"], "description": "Simulation backend for the emitted run script. Default 'verilator'. 'iverilog' emits a script invoking iverilog+vvp with -g2012 (SystemVerilog), needing only the open-source Icarus toolchain."},
                "filelist": {"type": "string", "description": "Optional project filelist (.f/.lst) for the protocol path: supplies `+define+` macros, `+incdir+`/`-I` include order, and the full compile file set. The generated run script compiles ALL of these instead of just the DUT file, which is required for any DUT that instantiates submodules or imports packages."},
                "staged_rtl_files": {"type": "array", "items": {"type": "string"}, "description": "Optional extra RTL files compiled together with the DUT (protocol path only)."},
                "include_deps": {"type": "boolean", "description": "Auto-resolve the dependency closure via resolve_deps so the generated run script compiles submodules/packages (default true). Set false if you know the DUT is a single file and want to skip the scan."},
            },
            "required": ["out_dir"],
            "additionalProperties": False
            },
    },
    "emit_harness": {
        "fn": tool_emit_harness,
        "description": "Emit a COMPOSABLE multi-port harness: connects EVERY DUT port (zero dangling) and drives each interface with structural stimulus, so a segment with multiple simultaneous interfaces (e.g. APB config + 2x AXI-Stream in + custom out) can actually be exercised. emit_testbench emits ONE protocol template per call and leaves the rest dangling (W056); this tool does not enumerate protocol combinations at all - it mechanically binds each interface. Also keeps all clock domains toggling at different rates. NOT a functional testbench: it verifies liveness/connectivity, not data transformation correctness (use a golden model on top). Reports `verifies` / `does_not_verify` explicitly so a PASS is not misread.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rtl_file": {"type": "string", "description": "DUT RTL file. Its interfaces are detected via extract_interfaces (standard buses plus generic valid/ready, memory, control ports)."},
                "out_dir": {"type": "string", "description": "Output directory for the generated harness SV and run script."},
                "module_name": {"type": "string", "description": "Optional module to target when the file defines several."},
                "backend": {"type": "string", "enum": ["iverilog", "verilator"], "description": "Simulation backend for the emitted run script (default iverilog, which needs only the open-source Icarus toolchain)."},
                "filelist": {"type": "string", "description": "Optional project filelist (.f/.lst/.xpr/.qsf/.core) supplying macros/include order and the compile file set, so submodules and packages compile."},
                "include_deps": {"type": "boolean", "description": "Auto-resolve dependency closure via resolve_deps and pass submodules, packages, and -I include dirs to the run script (default true)."},
                "stub_unresolved": {"type": "boolean", "description": "Emit vendor/missing-submodule black-box stubs via resolve_deps and include them in the run script (default false)."},
                "project_root": {"type": "string", "description": "Optional RTL project root for dependency closure resolution (auto-guessed when omitted)."},
                "param_overrides": {"type": "object", "description": "Optional parameter overrides (e.g. {'DATA_W': 64}) propagated into port width extraction and DUT instantiation `#(...)`."},
                "cfg_values": {"type": "object", "description": "Configuration values to drive on cfg-style DUT inputs, keyed by PORT NAME (e.g. {'cfg_mode': 3, 'cfg_en': 1}). Without this, every cfg input is held at 1'b1 purely as a keep-alive so it cannot read as `x` - that is structural, not functional: a multi-mode design would only ever be exercised in one mode. Supplying values turns the harness into a real 'configure the DUT first, then stream data' fixture. Validated BEFORE generation: an unknown port name (a typo silently falls back to the 1'b1 keep-alive, so the register would hold 1 while you believe otherwise), a non-input port, a non-integer/negative value, or a value wider than the port (SystemVerilog would silently truncate it) all make emit_harness FAIL with E109 instead of producing a harness that runs green with the wrong configuration. Ports not listed keep the 1'b1 keep-alive."},
                "cfg_seq": {"type": "array", "items": {"type": "object"}, "description": "Ordered configuration SEQUENCE (multi-step timing) - [{name:'mode0', set:{cfg_mode:0}, hold_cycles:4}, {name:'mode1', set:{cfg_mode:1}, hold_cycles:4}]. cfg_values is a STATIC single value: each port is written once and held to the end, so a multi-mode design would only ever run in ONE mode. cfg_seq instead writes each step in order (each step holds for hold_cycles clocks), then the last step holds to the end - so a 4-mode design exercises ALL its branches. Keys are port names or dotted field paths (cfg.mode). Validated BEFORE generation: unknown port/field, non-input port, non-integer/negative value, value wider than the port/field, or an empty 'set' all FAIL with E109. If both cfg_values and cfg_seq are given, cfg_seq takes precedence."},
                "cocotb": {"type": "boolean", "description": "Also emit a cocotb PYTHON harness (default false): a test module with one driver coroutine per modelled interface, a runner script, and a pure-Python transaction log. The SV harness hard-codes its stimulus in SV, so adding a functional check means editing generated SV; this layer keeps the behaviour in Python so only high-level stimulus and golden-model comparison need to be written. Generation has ZERO cocotb dependency (plain text) - cocotb is required only to RUN the result, and its transactions match the HARNESS_TXN dict shape consumed by compare_harness_transactions. Drivers wiggle raw pins (no cocotbext-* BFM) so the artifact is usable anywhere cocotb alone is installed."},
                "phases": {"type": "array", "items": {"type": "object"}, "description": "Optional declarative multi-phase execution plan (e.g. [{'name':'config','interfaces':['apb:default']}, {'name':'stream','interfaces':['s0_axis','out'],'parallel':true}]). VALIDATED before generation: a target must uniquely match one modelled interface (by iface_id/group/protocol - a bare protocol name matching several interfaces is rejected as ambiguous); the same interface cannot appear in two phases (would call the same drive_* task twice and overwrite results); phase names must be unique; and two stream-like interfaces BOTH marked parallel=true must not sit in different phases (they run in sequence, so the second sees an idle DUT - generated code still reports errs=0). Invalid plans are REJECTED rather than producing a harness that silently verifies something else. The result carries `phase_bindings` showing which interface each declared phase actually bound to, plus a '(remaining)' entry for interfaces not assigned to any phase."},
            },
            "required": ["rtl_file", "out_dir"],
            "additionalProperties": False
            },
    },
    "compare_harness_transactions": {
        "fn": tool_compare_harness_transactions,
        "description": "Parse HARNESS_TXN JSON lines from multi-port harness simulation stdout and compare them against expected golden-model transactions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actual_log": {"type": "string", "description": "Raw simulation stdout containing HARNESS_TXN JSON lines."},
                "actual_txns": {"type": "array", "items": {"type": "object"}, "description": "Pre-parsed list of actual transaction dicts (alternative to actual_log)."},
                "expected_txns": {"type": "array", "items": {"type": "object"}, "description": "Optional list of expected golden-model transaction dicts to diff against actual transactions."},
                "keys": {"type": "array", "items": {"type": "string"}, "description": "Optional fields to compare per transaction (default ['iface', 'data'])."},
                "include_unobserved": {"type": "boolean", "description": "Also compare transactions recorded WITHOUT a payload (interfaces with no data role: the record only proves a handshake happened). Default false, because mixing them in makes the counts mismatch and reports a spurious 'transfer count differs'. Set true only when every handshake event matters."},
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    "normalize_sim_result": {
        "fn": tool_normalize_sim_result,
        "description": "Normalize cocotb JUnit XML, check JSON, SVA logs, and Verilator multi-suite logs into a strict VerificationReport JSON.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "module_name": {"type": "string", "description": "DUT module name recorded in the normalized report."},
                "cocotb_results_json": {"type": "string", "description": "Path to cocotb JUnit XML results to normalize."},
                "sva_log_path": {"type": "string", "description": "Path to SVA assertion log to normalize."},
                "verilator_log_path": {"type": "string", "description": "Path to Verilator multi-suite regression log to normalize."},
                "expected_suites": {"type": "array", "items": {"type": "string"}, "description": "Optional suite names that must all appear and PASS in the normalized log."},
                "coverage_summary": {"type": "object", "description": "Optional coverage summary to embed in the report."},
                "mutation_summary": {"type": "object", "description": "Optional mutation test summary to embed in the report."},
                "out_report_json": {"type": "string", "description": "Optional path to write the normalized VerificationReport JSON."},
            },
            "required": ["module_name"],
            "additionalProperties": False
            },
    },
    "render_visual_report": {
        "fn": tool_render_visual_report,
        "description": "Render a standalone SVG dependency topology plus an HTML rule-audit dashboard with consistency self-check.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "report": {"type": "object", "description": "Normalized VerificationReport JSON (from normalize_sim_result) to render."},
                "dep_graph": {"type": "object", "description": "Dependency graph with a dependency_closure list of module names."},
                "extracted_interfaces": {"type": "array", "items": {"type": "object"}, "description": "Extracted protocol interfaces (from extract_interfaces) to annotate the topology."},
                "out_html_path": {"type": "string", "description": "Output path for the standalone HTML dashboard (SVG is written alongside it)."},
            },
            "required": ["report", "dep_graph", "extracted_interfaces", "out_html_path"],
            "additionalProperties": False
            },
    },
    "lint_tb": {
        "fn": tool_lint_tb,
        "description": "Static anti-pitfall linter for SV testbenches & scripts: clocking races (C1-C2), AXI handshake deadlocks (R1-R4), and silent-pass patterns (S1-S3).",
        "inputSchema": {
            "type": "object",
            "properties": {"target_path": {"type": "string", "description": "SV/script file or directory to lint for clocking races, handshake deadlocks, and silent-pass patterns."}, "rules": {"type": "array", "items": {"type": "string"}, "description": "Optional subset of rule groups to run: clocking, handshake, silent_pass."}, "strict": {"type": "boolean", "description": "Treat warnings as failures (default false: only errors fail)."}},
            "required": ["target_path"],
            "additionalProperties": False
            },
    },
    "run_sim": {
        "fn": tool_run_sim,
        "description": "Run a simulation through a pluggable backend (verilator / cocotb / iverilog) with stdbuf log retention and per-suite identity verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sim_script": {"type": "string", "description": "Path to the simulation entry script (e.g. sim.sh), run from its own directory."},
                "suite": {"type": "string", "description": "Suite name to run (default all)."},
                "expected_suites": {"type": "array", "items": {"type": "string"}, "description": "Optional list of suites that must all appear and PASS (per-suite identity check)."},
                "timeout_sec": {"type": "integer", "minimum": 1, "description": "Simulation timeout in seconds (default 300)."},
                "seed": {"type": "integer", "description": "Optional SEED environment value passed to the sim script."},
                "wait_cycles": {"type": "integer", "description": "Optional WAIT environment value passed to the sim script."},
                "require_slang": {"type": "boolean", "description": "Require slang on PATH (E021 if missing, default false)."},
                "log_dir": {"type": "string", "description": "Directory to persist the FULL simulation log (stdout+stderr) as sim_<suite>.log. Without it only 4000/2000-char tails are returned."},
                "waveform": {"type": "boolean", "description": "Enable waveform capture: sets WAVE=1 for the sim script so verilator is built with --trace/--trace-fst (default false)."},
                "waveform_format": {"type": "string", "enum": ["vcd", "fst"], "description": "Waveform format when waveform=true (default vcd)."},
                "require_waveform": {"type": "boolean", "description": "Fail with E024 unless a non-empty waveform file was produced. Guards against verilator silently ignoring $dumpvars without --trace."},
                "backend": {"type": "string", "enum": ["auto", "verilator", "cocotb", "iverilog"], "description": "Simulation backend. 'auto' detects from the entry point: a Makefile implies cocotb, otherwise verilator. Only the selected backend's toolchain is required (E020 names what is missing)."},
            },
            "required": ["sim_script"],
            "additionalProperties": False
            },
    },
    "run_mutation": {
        "fn": tool_run_mutation,
        "description": "Run parameterized RTL mutation tests with try/finally guaranteed restore and residual-mutation guard.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workdir": {"type": "string", "description": "Working directory containing the RTL to mutate (isolated sandbox recommended)."},
                "mutation_spec": {"type": "string", "description": "Path to the mutation spec JSON/YAML listing mutations to apply."},
                "test_cmd": {"type": "array", "items": {"type": "string"}, "description": "Command (argv list) run after each mutation; non-zero exit means the mutation was killed."},
                "min_score": {"type": "number", "minimum": 0, "maximum": 100, "description": "Minimum acceptable mutation kill score percentage, 0-100 (default 80). Values above 100 are unachievable and would always fail."},
                "timeout_sec": {"type": "integer", "minimum": 1, "description": "Per-mutation test command timeout in seconds (default 120)."},
                "only_id": {"type": "string", "description": "Optional single mutation id to run (for targeted verification)."},
            },
            "required": ["workdir", "mutation_spec", "test_cmd"],
            "additionalProperties": False
            },
    },
    "suggest_mutations": {
        "fn": tool_suggest_mutations,
        "description": "Auto-generate mutation specs from RTL source: comparison/boundary/logical/bitwise operator mutations matching the mutation_runner spec contract. Solves the roadmap's 'hand-writing mutations.yaml is expensive' item. Deterministic for a given RTL + seed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rtl_file": {"type": "string", "description": "RTL file to parse for mutation candidates."},
                "seed": {"type": "integer", "description": "Random seed for candidate ordering (deterministic)."},
                "max_per_op": {"type": "integer", "description": "Max candidates per mutation operator (default 5)."},
                "ops": {"type": "array", "items": {"type": "string"}, "description": "Optional filter to only these operators (eq_neq/neq_eq/lt_le/gt_ge/and_or/or_and/bitand_bitor/bitor_bitand)."},
                "out_spec": {"type": "string", "description": "Optional path to write the generated mutation spec, ready to feed directly into run_mutation. The FORMAT follows the file extension so the two tools always agree: a `.json` suffix produces real JSON; anything else produces YAML (run_mutation picks its parser by suffix, so writing YAML under a .json name would make run_mutation fail to parse it)."},
                "coverage_path": {"type": "string", "description": "Optional coverage report (coverage_gate-parseable coverage.dat or verilator_coverage text). When given, enables coverage-driven mutation: only covered lines get mutations, and uncovered operator-bearing lines are reported as hotspots needing more test cases."},
            },
            "required": ["rtl_file"],
            "additionalProperties": False
        },
    },
    "parse_uvm_log": {
        "fn": tool_parse_uvm_log,
        "description": "Parse a VCS/UVM simulation log into a structured pass/fail report: delivered frames, FID errors, retries, UVM_ERROR/UVM_FATAL counts, latency min/avg/max, and strict gates against stale simv / truncated logs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "log_text": {"type": "string", "description": "UVM log content. Provide this or log_path."},
                "log_path": {"type": "string", "description": "Path to the UVM log file (read as UTF-8 with replacement)."},
                "expected_frames": {"type": "integer", "description": "Expected frame count; a mismatch is reported as a hard failure instead of a silent pass."},
            },
            "required": [],
            "additionalProperties": False
            },
    },
    "parse_dc_pt_qor": {
        "fn": tool_parse_dc_pt_qor,
        "description": "Parse a Synopsys DC/PT QoR report (plus optional raw log) and flag K-2015.06 fake-success pitfalls: UID-423 async_default group, tiny 'No paths.' reports, missing timing paths.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "report_text": {"type": "string", "description": "QoR report content. Provide this or report_path."},
                "report_path": {"type": "string", "description": "Path to the DC/PT QoR report file."},
                "raw_log_text": {"type": "string", "description": "Raw tool log content (optional; catches pitfalls only visible in logs)."},
                "raw_log_path": {"type": "string", "description": "Path to the raw DC/PT log file (optional)."},
            },
            "required": [],
            "additionalProperties": False
            },
    },
    "parse_vivado_qor": {
        "fn": tool_parse_vivado_qor,
        "description": "Parse a Vivado utilization report and/or timing summary into FPGA resource counts (LUT/Registers/BRAM/DSP) and timing metrics (WNS/TNS/Failing Endpoints/Fmax, derived from clock period + WNS). At least one of utilization/timing must be provided; both empty is rejected (fail-closed, never an implicit pass).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "utilization_text": {"type": "string", "description": "Vivado utilization report content (report_utilization). Provide this or utilization_path."},
                "utilization_path": {"type": "string", "description": "Path to the Vivado utilization report file."},
                "timing_text": {"type": "string", "description": "Vivado timing summary content (report_timing_summary). Provide this or timing_path."},
                "timing_path": {"type": "string", "description": "Path to the Vivado timing summary file."},
                "min_fmax_ghz": {"type": "number", "description": "Optional regression gate: reject (E060) if derived Fmax is below this value (GHz). Omit to skip."},
                "require_timing_clean": {"type": "boolean", "description": "Optional regression gate: reject (E061) if timing is not clean (WNS<0 or failing endpoints present). Default false."},
            },
            "required": [],
            "additionalProperties": False
        },
    },
    "parse_quartus_qor": {
        "fn": tool_parse_quartus_qor,
        "description": "Parse an Intel Quartus Fitter Summary (+ optional timing report) into resource counts (ALM/registers/block memory/M9K/DSP) and Fmax gates. Complements parse_vivado_qor (Xilinx) and parse_yosys_stat (open source). IMPORTANT failure surface: Quartus still writes a complete-looking fit_summary when the fit FAILS, so this tool explicitly checks for 'Error (N)' / 'Fitter failed' (E106) and, when require_timing_clean=true, treats a missing 'Timing requirements met' statement as a failure. min_fmax_mhz is in MHz (Quartus native unit), deliberately different from the Vivado-side min_fmax_ghz to prevent a 1000x unit mistake.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fit_summary_text": {"type": "string", "description": "Raw text of the Quartus Fitter Summary report."},
                "fit_summary_path": {"type": "string", "description": "Path to the Fitter Summary file (used when fit_summary_text is omitted)."},
                "timing_text": {"type": "string", "description": "Raw text of a Quartus timing report (optional; carries the 'Timing requirements met/not met' verdict)."},
                "timing_path": {"type": "string", "description": "Path to the Quartus timing report (used when timing_text is omitted)."},
                "min_fmax_mhz": {"type": "number", "description": "Fail (E060) when the slowest-corner Fmax is below this value, in MHz."},
                "require_timing_clean": {"type": "boolean", "description": "Fail (E061) unless the report explicitly states timing requirements are met and no negative slack is present."},
            },
            "required": [],
            "additionalProperties": False
        },
    },
    "parse_openlane_qor": {
        "fn": tool_parse_openlane_qor,
        "description": "Parse an OpenLane/OpenROAD metrics.json or summary.rpt into signoff gates (die/core area, utilization, power, setup/hold WNS/TNS, DRC, antenna, LVS, flow errors). IMPORTANT failure surface: OpenLane writes a complete-looking metrics.json even when the flow FAILED (DRC open, LVS mismatch, mid-flow error), so this tool gates on flow_errors (E107), lvs_errors (E107), drc_violations (E108) and negative WNS/TNS (E061) rather than merely parsing numbers. Missing DRC evidence is NOT treated as a pass.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "metrics_text": {"type": "string", "description": "Raw text/JSON of metrics.json or summary.rpt."},
                "metrics_path": {"type": "string", "description": "Path to metrics.json or summary.rpt (used when metrics_text is omitted)."},
                "min_wns_ns": {"type": "number", "description": "Fail (E060) when setup WNS is below this value, in ns. Also fails if no WNS metric was found."},
                "require_drc_clean": {"type": "boolean", "description": "Fail (E108) unless drc_violations is present AND zero. Missing DRC evidence counts as a failure."},
                "require_timing_clean": {"type": "boolean", "description": "Fail (E061) unless setup and hold slack are both non-negative; missing timing metrics count as a failure."},
            },
            "required": [],
            "additionalProperties": False
        },
    },
    "parse_yosys_stat": {
        "fn": tool_parse_yosys_stat,
        "description": "Parse a Yosys `stat` report (and optionally a nextpnr Device utilisation report) into FPGA synthesis metrics: number of cells/wires/wire bits, per-cell-type counts, chip area, and nextpnr resource used/available. Open-source synthesis counterpart to parse_vivado_qor. At least one of stat/nextpnr must be provided; both empty is rejected (fail-closed, never an implicit pass).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "stat_text": {"type": "string", "description": "Yosys stat report content (yosys -p stat). Provide this or stat_path."},
                "stat_path": {"type": "string", "description": "Path to the Yosys stat report file."},
                "nextpnr_text": {"type": "string", "description": "nextpnr Device utilisation report content (optional)."},
                "nextpnr_path": {"type": "string", "description": "Path to the nextpnr utilisation report file (optional)."},
            },
            "required": [],
            "additionalProperties": False
        },
    },
    "parse_yosys_lint": {
        "fn": tool_parse_yosys_lint,
        "description": "Parse a Yosys synthesis log and flag synthesizability hazards: inferred latches (Latch inferred / $_DLATCH_* / $dlatch cells) and combinational loops. These pass simulation but produce non-deterministic or non-timing-closable hardware. Fail-closed: any hazard rejects (never an implicit pass). At least a log must be provided; empty is rejected.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "log_text": {"type": "string", "description": "Yosys synthesis log content. Provide this or log_path."},
                "log_path": {"type": "string", "description": "Path to the Yosys synthesis log file."},
            },
            "required": [],
            "additionalProperties": False
        },
    },
    "run_yosys_lint": {
        "fn": tool_run_yosys_lint,
        "description": "Run Yosys synthesis on an RTL file (read_verilog -sv + hierarchy + proc + opt + stat + check) and enforce the synthesizability lint gate: inferred latches (E070) and combinational loops (E071) reject; a Yosys front-end error also rejects (E072). Requires Yosys on PATH.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rtl_file": {"type": "string", "description": "Path to the RTL (.v/.sv) file to synthesize and lint."},
                "timeout": {"type": "integer", "description": "Seconds before the Yosys run is treated as timed out (default 120)."},
                "top": {"type": "string", "description": "Optional top module name; if omitted Yosys auto-infers the hierarchy."},
            },
            "required": ["rtl_file"],
            "additionalProperties": False
        },
    },
    "run_formal": {
        "fn": tool_run_formal,
        "description": "Run built-in Yosys BOUNDED formal verification (sat -seq <depth> -set-init-zero -prove-asserts) on an RTL file containing SVA assert statements. Does NOT require SymbiYosys/sby. Sequential (register-dependent) assertions ARE supported: -seq unrolls the design and -set-init-zero starts from the reset state (without it, registers start at arbitrary unreachable values and true invariants are reported as FAIL). Results carry bounded=true and depth; a pass only covers the first `depth` cycles and emits W064, so it is NOT a complete temporal proof - raise depth to cover a full counter rollover. IMPORTANT: Yosys still exits 0 when an assertion is falsified, so this tool judges the proof from the log text, never the return code. Failure to prove (counterexample E080) and inability to determine (E081, e.g. no asserts in the RTL) both reject - fail-closed, verifying nothing is never a pass. Requires Yosys on PATH.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rtl_file": {"type": "string", "description": "Path to the RTL (.v/.sv) file containing assert statements."},
                "top": {"type": "string", "description": "Optional top module name; if omitted Yosys auto-infers it."},
                "timeout": {"type": "integer", "description": "Seconds before the formal run is treated as timed out (default 180)."},
                "depth": {"type": "integer", "description": "Number of cycles to unroll (bounded model check depth, default 20). Guards against false negatives: a property that first fails after this many cycles is NOT detected. Increase it to cover a full counter rollover or long handshake sequences."},
                "dump_cex": {"type": "boolean", "description": "When an assertion is falsified, dump the SAT counterexample model as a VCD and parse it into data.counterexample: the first violating cycle, the register snapshot one cycle BEFORE that edge (the state that actually produced the failure), per-assertion timelines, and a trace of non-constant signals. Default true; set false to skip the extra work."},
            },
            "required": ["rtl_file"],
            "additionalProperties": False
        },
    },
    "lint_constraints": {
        "fn": tool_lint_constraints,
        "description": "Static anti-silent-pass lint for XDC/SDC timing constraint files. Catches constraints that are syntactically valid but semantically inert: create_clock targeting a misspelled port, missing/non-positive -period, references to never-created clocks, duplicate create_clock, generated clock without -source, all_clocks false paths, and RTL clocks left unconstrained. Vivado/DC only WARN on these and still emit a 'clean' timing report, so this lints before synthesis. Pure text analysis; pass --rtl-file to enable port-existence cross-checking (E100).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "constraint_path": {"type": "string", "description": "Path to a .xdc/.sdc constraint file, or a directory to scan recursively."},
                "rtl_file": {"type": "string", "description": "Optional RTL top-level file. When given, enables E100 (create_clock targets a port that does not exist) and W114 (RTL clock port left unconstrained)."},
                "strict": {"type": "boolean", "description": "Treat warnings as failures (clean=False)."},
            },
            "required": ["constraint_path"],
            "additionalProperties": False
        },
    },
    "detect_cdc": {
        "fn": tool_detect_cdc,
        "description": "Detect cross-clock-domain (CDC) sampling hazards: a register clocked in domain Y whose data input comes from a register in domain X (X != Y). Uses Yosys write_rtlil to attribute each register to its driving clock, then flags crossings. HEURISTIC: marks D-from-another-domain sampling, which is not proof of metastability (a synchronizer may already exist). Requires Yosys on PATH.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rtl_file": {"type": "string", "description": "Path to the RTL (.v/.sv) file to analyze."},
                "top": {"type": "string", "description": "Optional top module name; if omitted Yosys auto-infers the hierarchy."},
            },
            "required": ["rtl_file"],
            "additionalProperties": False
        },
    },
    "aggregate_seed_medians": {
        "fn": tool_aggregate_seed_medians,
        "description": "Aggregate multi-seed QoR runs into medians and flag seeds whose results fall outside the median band (needs at least 3 seeds to be statistically meaningful).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "runs": {"type": "array", "items": {"type": "object"}, "description": "List of per-seed run objects (each with at least a seed and QoR metrics)."},
            },
            "required": ["runs"],
            "additionalProperties": False
            },
    },
    "generate_remote_run_script": {
        "fn": tool_generate_remote_run_script,
        "description": "Generate a csh-safe remote SSH/SCP launcher script with /dev/shm staging, progress tracking and safe cleanup. Rejects shell metacharacters and path-escaping tags instead of emitting an injectable script.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "Remote host (user@host / IPv4 / [IPv6]); shell metacharacters are rejected."},
                "tag": {"type": "string", "description": "Run tag used as the /dev/shm directory name; only [A-Za-z0-9_.-], and '.'/'..' are rejected."},
                "local_script_name": {"type": "string", "description": "Plain file name of the script to upload (no path separators or metacharacters)."},
                "remote_work_dir": {"type": "string", "description": "Remote working directory (default ~/work). '..' and root are rejected."},
                "use_dev_shm": {"type": "boolean", "description": "Stage under /dev/shm when available (default true)."},
            },
            "required": ["host", "tag", "local_script_name"],
            "additionalProperties": False
            },
    },
    "clean_pt_netlist": {
        "fn": tool_clean_pt_netlist,
        "description": "Strip unresolved parameterized blackbox instances (RDBUS/CLKCROSSBUS/CLKCROSSDFF) from a DC Verilog netlist and insert scalar tie-offs so PrimeTime link_design succeeds.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "in_verilog": {"type": "string", "description": "Input DC-exported Verilog netlist path containing unresolved blackbox instances."},
                "out_verilog": {"type": "string", "description": "Output path for the cleaned netlist (parent dirs are created as needed)."},
                "blackbox_modules": {"type": "array", "items": {"type": "string"}, "description": "Blackbox module names to strip (default: RDBUS, CLKCROSSBUS, CLKCROSSDFF)."},
            },
            "required": ["in_verilog", "out_verilog"],
            "additionalProperties": False
            },
    },
    "audit_harness": {
        "fn": tool_audit_harness,
        "description": "Run fault-injection self-audit verifying that lint, mutation residual guard, normalizer, and sandbox fail loudly.",
        "inputSchema": {"type": "object", "properties": {"strict": {"type": "boolean", "description": "Fail (instead of reporting) when any fault-injection check fails (default true)."}}, "required": [],
            "additionalProperties": False
            },
    },
    "diagnose_waveform": {
        "fn": tool_diagnose_waveform,
        "description": "Analyze a VCD waveform into text-friendly conclusions for an agent: first X/Z propagation point (with time and signal), stuck/never-toggled signals, and AXI/APB/AXIS handshake deadlock windows (VALID high but READY never asserted). Zero external dependencies; VCD only (FST/LXT2 are rejected with actionable guidance, not a decode exception).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "waveform_path": {"type": "string", "description": "Path to the VCD waveform file."},
                "signals": {"type": "array", "items": {"type": "string"}, "description": "Optional signal names to focus on (all signals still participate in X detection)."},
                "max_time": {"type": "integer", "description": "Optional analysis window end in VCD time units (limits how much of a large waveform is scanned)."},
            },
            "required": ["waveform_path"],
            "additionalProperties": False
            },
    },
    "trace_replay": {
        "fn": tool_trace_replay,
        "description": "Capture a module-boundary slice from a VCD waveform and export a replayable stimulus trace (.json) plus a generated SV replay driver, so a segment can be re-tested in isolation without rewriting stimulus. Directions come from explicit inputs/outputs or from the RTL port list; if neither is available the tool refuses rather than guessing (driving a DUT output would cause a multiple-driver conflict). Supports random backpressure injection (deterministic seed) and streaming file-backed vectors for large traces. BOUNDARY: replay reproduces the INPUT SEQUENCE only - it cannot reproduce the original environment (reset release timing, pre-window state, externally driven signals outside the captured scope). If the captured window was truncated by $finish or depends on external state, compare_replay_observed will report many mismatches that do NOT indicate a DUT regression. Capture a self-contained window (reset already released, all inputs having deterministic initial values) before trusting the comparison.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "waveform_path": {"type": "string", "description": "Path to the source VCD (or .vcd.gz) waveform."},
                "scope": {"type": "string", "description": "Instance-path prefix to capture, e.g. 'tb.u_dut'. Empty captures every signal."},
                "rtl_file": {"type": "string", "description": "RTL file of the captured module; used to infer port directions when inputs/outputs are not given."},
                "module_name": {"type": "string", "description": "Module name inside rtl_file to read directions from (default: first module)."},
                "inputs": {"type": "array", "items": {"type": "string"}, "description": "Explicit input signal names (basename or full name). Overrides RTL inference."},
                "outputs": {"type": "array", "items": {"type": "string"}, "description": "Explicit output signal names. Overrides RTL inference."},
                "clock": {"type": "string", "description": "Clock signal name used to derive posedge times (default: busiest 1-bit signal)."},
                "out_trace": {"type": "string", "description": "Write the captured trace JSON here (schema ftb.trace.v1)."},
                "out_driver": {"type": "string", "description": "Write a generated SV replay driver here."},
                "backpressure_signal": {"type": "string", "description": "Optional input-port name from the captured trace to drive as a random BACKPRESSURE source (typically a ready signal). The generated driver pulls it low with the given probability for a bounded number of cycles, so the segment can be re-tested for timing resilience, not just value equality. Must be one of the recorded INPUT ports: driving an output would conflict with the DUT and is rejected."},
                "backpressure_probability": {"type": "number", "description": "Probability (0.0-1.0) that a new backpressure burst starts on any given cycle. Default 0.3."},
                "backpressure_seed": {"type": "integer", "description": "Fixed seed for the deterministic pseudo-random backpressure sequence, so a failing run is reproducible. Default 12345."},
                "backpressure_hold_min": {"type": "integer", "description": "Minimum consecutive cycles the backpressure signal stays low. Default 1."},
                "backpressure_hold_max": {"type": "integer", "description": "Maximum consecutive cycles the backpressure signal stays low. Default 4."},
                "backpressure_pause_signal": {"type": "string", "description": "Optional handshake ready signal (e.g. upstream in_ready): pauses edge_idx advancement while low so stimulus holds during backpressure."},
                "streaming": {"type": "boolean", "description": "Use file-backed `$fscanf` streaming vector replay instead of unrolled `case (edge_idx)` (auto-enabled above 2000 edges)."},
                "clocks": {"type": "array", "items": {"type": "string"}, "description": "Optional list of additional clock signals for multi-clock capture and secondary clock generation in replay TB."},
                "param_overrides": {"type": "object", "description": "Optional DUT parameter overrides emitted in `dut #(...) u_dut (...)`."},
                "tb_module": {"type": "string", "description": "Module name for the generated replay testbench."},
                "clk_port": {"type": "string", "description": "Clock port name on the DUT (default: derived from `clock`)."},
                "max_time": {"type": "integer", "description": "Stop capturing after this VCD time (limits memory on large waveforms)."},
            },
            "required": ["waveform_path"],
            "additionalProperties": False
            },
    },
    "coverage_gate": {
        "fn": tool_coverage_gate,
        "description": "Parse Verilator coverage (coverage.dat or text report) and enforce minimum line/toggle/branch coverage floors. Fail-closed: missing/unparsable data is an error, never an implicit pass.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "coverage_path": {"type": "string", "description": "Path to Verilator coverage output (coverage.dat or text report)."},
                "min_line": {"type": "number", "description": "Minimum line coverage percent (e.g. 90)."},
                "min_toggle": {"type": "number", "description": "Minimum toggle coverage percent."},
                "min_branch": {"type": "number", "description": "Minimum branch coverage percent."},
            },
            "required": ["coverage_path"],
            "additionalProperties": False
        },
    },
}


def list_tool_schemas() -> List[Dict[str, Any]]:
    return [{"name": k, "description": v["description"], "inputSchema": v["inputSchema"]} for k, v in TOOL_REGISTRY.items()]


def call_tool(tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOL_REGISTRY:
        return err_result(tool_name, f"Unknown tool '{tool_name}'.")
    fn: Callable[..., Dict[str, Any]] = TOOL_REGISTRY[tool_name]["fn"]
    # 复制一份再操作：下面的 boolean 字符串强转会原地写 params[pname]。
    # 直接改写调用方传进来的 dict 是隐蔽的副作用（调用方复用同一个 dict 发
    # 第二次调用时会拿到"被偷偷改成 bool"的值，而它自己以为还是 "true"）。
    params = dict(params)
    # 传输层参数（以 ``_`` 开头，如 ``_progress``）：这是 MCP server / 内部调用方
    # 传给长任务工具的进度/取消回调，**不是工具的公开参数**，因此不进 inputSchema、
    # 也不参与下面的参数名校验/类型校验（那会把它当 "unknown parameter" 拒掉）。
    # 约定：以单个下划线开头的键都是传输层的，工具函数体自己声明并消费。
    _transport = {k: v for k, v in params.items() if k.startswith("_") and k != "_"}
    for _tk in _transport:
        params.pop(_tk, None)
    # 参数名校验：schema 声明 additionalProperties: false，未知参数名应给出
    # 明确错误，而非让 fn(**params) 抛模糊的 TypeError（agent 传错参数名时
    # 能立即定位，而不是看到 "got an unexpected keyword argument"）。
    schema_props = TOOL_REGISTRY[tool_name].get("inputSchema", {}).get("properties", {})
    unknown = [k for k in params if k not in schema_props]
    if unknown:
        return err_result(
            tool_name,
            f"Unknown parameter(s) {unknown} for tool '{tool_name}'. "
            f"Valid parameters: {sorted(schema_props.keys())}",
        )
    # 类型校验：schema 的 type 必须强制。旧实现不做校验，把错类型直接传给
    # 函数体，最终漏出 Python 内部错误——例如给 string 参数传 int 会得到
    # "argument should be a str or an os.PathLike object where __fspath__
    # returns a str, not 'int'"，用户看不出是哪个参数错了。
    _PY_TYPES: Dict[str, Any] = {
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "array": (list, tuple),
        "object": dict,
    }
    for pname, pspec in schema_props.items():
        ptype = pspec.get("type")
        if not ptype or pname not in params:
            continue
        expected = _PY_TYPES.get(ptype)
        if expected is None:
            continue
        val = params[pname]
        # **代码审查 F-07（P1）**：数值类型统一拒绝 NaN/Infinity。
        # 这必须放在**类型校验**这一层（对所有 number 参数生效），不能只在
        # 「schema 声明了 minimum/maximum」的分支里做 —— 实测 min_fmax_mhz
        # 没有声明边界，走不到那里，NaN 依然绕过门禁。
        # 危害：Python 里 `actual < float("nan")` 恒为 False，所以任何
        # `x < NaN` 形式的门禁比较都恒假 -> 静默通过；`inf` 则恒真。
        if ptype == "number" and isinstance(val, float) and not math.isfinite(val):
            # 与同函数内其他校验一致：返回结构化 err_result，而不是抛裸异常
            # （抛异常会让 MCP/CLI 调用方拿到 Python 堆栈而非统一信封）
            return err_result(
                tool_name,
                f"Invalid value for parameter '{pname}' of tool '{tool_name}': "
                f"expected a finite number, got {val!r}. NaN/Infinity silently "
                f"bypass or invert every numeric gate (comparisons against NaN "
                f"are always False).",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": f"params.{pname}",
                              "message": f"{pname} must be finite, got {val!r}"}],
            )
        if val is None:
            continue  # Optional：显式 None 交给函数处理
        # bool 是 int 子类：integer 参数不接受 True/False
        if ptype in ("integer", "number") and isinstance(val, bool):
            return err_result(
                tool_name,
                f"Invalid type for parameter '{pname}' of tool '{tool_name}': "
                f"expected {ptype}, got boolean.",
            )
        if not isinstance(val, expected):
            # 数字类参数允许字符串：MCP 客户端常把 JSON number 序列化成 str，
            # 且 sim_runner / mutation_runner 在函数边界**故意**做了
            # `int(timeout_sec)` 宽容转换（见其注释，那里也给出可读错误）。
            # 入口若一律拒绝会破坏这个已存在的兼容设计——实测
            # run_sim(timeout_sec="1700") 曾可用，加严后变成 Invalid type。
            # 因此只对「非数字类型」严格，数字类放行给下游自行解析。
            if ptype in ("integer", "number") and isinstance(val, str):
                # 放行的前提是**这个字符串确实能解析成数字**。旧实现无条件
                # `continue`，于是 timeout="abc" 一路漏到下游
                # subprocess.run(timeout="abc")，报出与参数无关的内部异常
                #   TypeError: unsupported operand type(s) for +: 'float' and 'str'
                # 调用方看不出是 timeout 传错了。这里当场校验并转成数值。
                _s = val.strip()
                try:
                    params[pname] = int(_s) if ptype == "integer" else float(_s)
                except (TypeError, ValueError):
                    return err_result(
                        tool_name,
                        f"Invalid value for parameter '{pname}' of tool "
                        f"'{tool_name}': expected a {ptype}, got {val!r} "
                        "which is not a valid number.",
                    )
                # **字符串转数字后必须同样过有限性门禁**。`float("nan")` /
                # `float("inf")` / `float("Infinity")` 都能解析成功，若在这里
                # `continue`，就绕过了上面 L604 的 isfinite 检查 —— 而那条检查
                # 只拦「本来就是 float」的入参，拦不到「字符串形式」的 NaN/Inf。
                # 危害与 L598-604 注释一致：`actual < float("nan")` 恒为 False，
                # 任何 `x < NaN` 形式的门禁比较都恒假 → 静默通过。
                _v = params[pname]
                if ptype == "number" and isinstance(_v, float) \
                        and not math.isfinite(_v):
                    return err_result(
                        tool_name,
                        f"Invalid value for parameter '{pname}' of tool "
                        f"'{tool_name}': expected a finite number, got "
                        f"{val!r} (parsed as {_v!r}). NaN/Infinity silently "
                        f"bypass or invert every numeric gate (comparisons "
                        f"against NaN are always False).",
                        diagnostics=[{"severity": "ERROR", "code": "E010",
                                      "path": f"params.{pname}",
                                      "message": f"{pname} must be finite, "
                                                 f"got {val!r}"}],
                    )
                continue
            # boolean 同理：MCP/JSON 客户端常把 bool 序列化成字符串。
            # 实测 run_sim(waveform="true") 曾被 Invalid type 拒绝，而
            # timeout_sec="300"（数字字符串）是接受的 —— 同一调用方的两种参数
            # 待遇不一致。这里只接受**明确的布尔字面量**（大小写不敏感），
            # 其他字符串仍拒绝（绝不静默转成 False，那会静默关掉波形等功能）。
            if ptype == "boolean" and isinstance(val, str):
                _low = val.strip().lower()
                if _low in ("true", "1", "yes"):
                    params[pname] = True
                    continue
                if _low in ("false", "0", "no"):
                    params[pname] = False
                    continue
                return err_result(
                    tool_name,
                    f"Invalid value for boolean parameter '{pname}' of tool "
                    f"'{tool_name}': got {val!r}. Expected a boolean or one of "
                    "'true'/'false'/'1'/'0'/'yes'/'no'.",
                )
            return err_result(
                tool_name,
                f"Invalid type for parameter '{pname}' of tool '{tool_name}': "
                f"expected {ptype}, got {type(val).__name__}.",
            )

    # enum 校验：schema 声明的可选值必须强制执行，否则调用方拼错协议名时
    # 会得到「Protocol 'BOGUS' not found in any module」——看起来像 RTL 不支持
    # 该协议，实际是参数值本身非法。实测 `protocol='BOGUS'` 与合法但 RTL 不匹配的
    # `protocol='ddr3'` 报错文本完全一致，无法区分。
    for pname, pspec in schema_props.items():
        allowed = pspec.get("enum")
        # Optional 参数：MCP 客户端常把省略的可选字段序列化成 null。
        # 上面类型校验明确写了「显式 None 交给函数处理」，enum 校验必须一致，
        # 否则 {"protocol": null} 会被判成"非法枚举值"。
        if allowed and pname in params and params[pname] is not None \
                and params[pname] not in allowed:
            return err_result(
                tool_name,
                f"Invalid value {params[pname]!r} for parameter '{pname}' of tool '{tool_name}'. "
                f"Allowed values: {allowed}.",
            )

    # minimum / maximum 校验：schema 里声明的数值边界必须强制执行。
    # 旧实现完全没有这条 —— `timeout_sec=-5` 会被直接传进
    # subprocess.run(timeout=-5)，Python 立刻抛 TimeoutExpired 并报
    # 「Simulation timed out after -5s」，语义荒谬；`timeout_sec=0` 同理，
    # 永远不可能跑完任何仿真。这类越界值应在入口拒绝，而不是靠下游偶然报错。
    # 字符串数字（MCP 客户端常见）先尝试转 float 再比，转不动就跳过
    # （交给下游的宽容转换逻辑处理）。
    for pname, pspec in schema_props.items():
        if pname not in params or params[pname] is None:
            continue
        lo, hi = pspec.get("minimum"), pspec.get("maximum")
        if lo is None and hi is None:
            continue
        val = params[pname]
        num: Optional[float] = None
        if isinstance(val, int) and not isinstance(val, bool):
            # 整数走**精确比较**，不转 float：合法 JSON 大整数（如 10**400）
            # 转 float 会抛 OverflowError，逃出结构化 err_result 信封（实测
            # 在 MCP 里变成 -32603 内部错误）。整数只在与边界比较时才需要
            # 数值语义，且边界（schema 里的 minimum/maximum）是普通小数字，
            # 整数直接比即可，无需经过 float。
            try:
                if lo is not None and val < lo:
                    return err_result(
                        tool_name,
                        f"Invalid value {val!r} for parameter '{pname}' of tool '{tool_name}': "
                        f"must be >= {lo}.",
                    )
                if hi is not None and val > hi:
                    return err_result(
                        tool_name,
                        f"Invalid value {val!r} for parameter '{pname}' of tool '{tool_name}': "
                        f"must be <= {hi}.",
                    )
            except OverflowError:
                # 极端情况：边界本身是超大 float 导致 int<->float 比较溢出 ——
                # 兜住并返回结构化错误（不逃出信封）。
                return err_result(
                    tool_name,
                    f"Invalid value {val!r} for parameter '{pname}' of tool '{tool_name}': "
                    f"value out of representable range for a bounded numeric parameter.",
                )
            continue
        if isinstance(val, float):
            num = float(val)
        elif isinstance(val, str):
            try:
                num = float(val.strip())
            except (ValueError, OverflowError):
                num = None
        if num is None:
            continue
        # **代码审查 F-07（P1）**：NaN/Inf 必须拒绝（float 与字符串 `"nan"`/`"inf"` 统一拦截）。
        # Python 里 `actual < float("nan")` 恒为 False，会静默绕过所有数值门禁。
        if not math.isfinite(num):
            return err_result(
                tool_name,
                f"Invalid value {val!r} for parameter '{pname}' of tool "
                f"'{tool_name}': must be a finite number. "
                "NaN/Infinity silently bypass or invert every numeric gate.",
                diagnostics=[{"severity": "ERROR", "code": "E010",
                              "path": f"params.{pname}",
                              "message": f"{pname} must be finite, got {val!r}"}],
            )
        if lo is not None and num < lo:
            return err_result(
                tool_name,
                f"Invalid value {val!r} for parameter '{pname}' of tool '{tool_name}': "
                f"must be >= {lo}.",
            )
        if hi is not None and num > hi:
            return err_result(
                tool_name,
                f"Invalid value {val!r} for parameter '{pname}' of tool '{tool_name}': "
                f"must be <= {hi}.",
            )

    # required 校验：schema 声明的必填项若缺失，必须在入口拒绝。
    # 旧实现只查未知参数名，不查 required——于是 `required: ["out_dir"]`
    # 形同虚设：emit_testbench 不传 out_dir 会把产物直接写进调用方 cwd
    # （实测在 /tmp/dircwd 凭空出现 4 个 .sv/.py）并返回 ok=True。
    # 注意：只校验「缺失」，不校验空字符串——空值语义由各工具自己决定。
    schema_required = TOOL_REGISTRY[tool_name].get("inputSchema", {}).get("required") or []
    # 显式 None 不算"提供了"：{"out_dir": None} 过去同时通过类型校验（None 跳过）
    # 与 required 校验（key 存在），然后把 None 漏进函数体，报出与参数无关的
    # 下游错误（实测 "RTL file not found: x.sv" —— 明明问题是 out_dir 是 None）。
    missing_required = [k for k in schema_required
                        if k not in params or params[k] is None]
    if missing_required:
        return err_result(
            tool_name,
            f"Missing required parameter(s) {missing_required} for tool '{tool_name}'.",
        )
    try:
        # 传输层参数（_progress 等）只传给**声明了该形参**的工具。这里必须按函数
        # 签名过滤：audit_harness 等工具并没有 _progress 形参，无条件并回会让
        # fn(**call_params) 抛 "unexpected keyword argument '_progress'"，把它们
        # 从"正常返回"打成业务错误（实测 MCP tools/call(audit_harness) 8 项全红）。
        accepted = inspect.signature(fn).parameters
        call_params = dict(params)
        for _tk, _tv in _transport.items():
            if _tk in accepted:
                call_params[_tk] = _tv
        return fn(**call_params)
    except Exception as exc:
        return err_result(tool_name, str(exc))
r"""harness/tools.py — Dynamic canonical_workdir ToolRegistry, Content-Hashed Script Caching,
Typed Deliverable Registration, Redundant-Read Loop Detector, SHA-256 Read-Only Python Runner,
and Adaptive MCP Tool Dispatcher (v16).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
from typing import Any

from harness.config import (
    HARNESS_BLACKBOARD,
    HARNESS_CHECKPOINTS_DIR,
    HARNESS_EXTRACTED_DIR,
    HARNESS_LIB_DIR,
    HARNESS_SCRIPTS_DIR,
    HARNESS_STAGE_DIR,
    HARNESS_VISUALS_DIR,
)
from harness.mcp_router import MCPRouter
from harness.physics_kernel import ConstraintGraph, PHYSICS_KERNEL_SOURCE
from harness.recon import (
    CARTOGRAPHER_PROBE_SCRIPT,
    DEEP_EXTRACT_SCRIPT,
    SEARCH_CORPUS_SCRIPT,
)
from harness.session_io import SessionIO, safe_parse_json_stdout as _safe_parse_json_stdout
from harness.vision import RENDER_VISUAL_SCRIPT

BASH_INLINE_PY_RE = re.compile(r"\bpython3?\s+-c\s+['\"].*(?:\n|`|\$\()", re.DOTALL)


_JUPYTER_MAGIC_LINE_RE = re.compile(r"^\s*(?:![^\s=]|%{1,2}[A-Za-z_])")


def check_verifier_ast_substance(source: str) -> str | None:
    """Static AST substance check for verify_independent.py: require deliverable read + >=3 compare/arithmetic ops."""
    import ast as _ast
    try:
        tree = _ast.parse(source or "")
    except SyntaxError:
        return None
    has_data_read = False
    math_cmp_ops = 0
    for node in _ast.walk(tree):
        if isinstance(node, (_ast.Import, _ast.ImportFrom)):
            mods = [a.name for a in node.names] if isinstance(node, _ast.Import) else ([node.module] if node.module else [])
            for m in mods:
                if m and any(k in m.lower() for k in ("csv", "openpyxl", "json", "zipfile", "pandas", "ezdxf", "ifcopenshell")):
                    has_data_read = True
        elif isinstance(node, _ast.Call):
            fn_name = ""
            if isinstance(node.func, _ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, _ast.Attribute):
                fn_name = node.func.attr
            if fn_name in ("open", "read_text", "read_bytes", "read_csv", "load_workbook", "reader", "DictReader", "load"):
                has_data_read = True
        elif isinstance(node, (_ast.Compare, _ast.BinOp)):
            math_cmp_ops += 1
    if not has_data_read or math_cmp_ops < 3:
        return (
            f"HOLLOW_VERIFIER_STUB: verify_independent.py lacks verification substance "
            f"(has_data_read={has_data_read}, compare_or_arith_ops={math_cmp_ops} < 3). "
            "Load deliverable tables and recompute numeric engineering checks!"
        )
    return None


def validate_python_script_source(code: str, filename: str = "") -> str | None:
    """v19 Pre-Exec Python Sanitizer: reject Jupyter !/% magics and SyntaxErrors locally before container RPC."""
    import ast

    src = str(code or "")
    in_triple: str | None = None
    tqs = ('"""', "'''")
    for lno, line in enumerate(src.splitlines(), 1):
        stripped = line.strip()
        if in_triple is None:
            if _JUPYTER_MAGIC_LINE_RE.match(line) and not stripped.startswith("#"):
                return (
                    f"SCRIPT_SYNTAX_ERROR [PYTHON_SYNTAX_GUARD]: {filename or 'script.py'} line {lno} contains "
                    f"Jupyter/IPython magic ({stripped[:60]!r}), which is invalid Python. "
                    "Use `run_bash` for shell commands or `subprocess.run(...)` inside `.py` files."
                )
        for q in tqs:
            if line.count(q) % 2 == 1:
                in_triple = None if in_triple == q else (q if in_triple is None else in_triple)
    try:
        ast.parse(src, filename=filename or "<script>")
    except SyntaxError as exc:
        return (
            f"SCRIPT_SYNTAX_ERROR [PYTHON_SYNTAX_GUARD]: {filename or 'script.py'} line {exc.lineno}: "
            f"{exc.msg} ({(exc.text or '').strip()[:80]})"
        )
    return None



_IGNORABLE_ARTIFACT_NAMES = frozenset({
    ".keep", ".gitkeep", ".ds_store", "thumbs.db", "desktop.ini",
    ".git", ".gitignore", ".gitattributes", ".gitmodules",
})


def is_ignorable_artifact_name(path: str) -> bool:
    """Shared filter excluding repo/OS/sentinel placeholder files (.keep, .gitkeep, .DS_Store, etc.)."""
    if not path:
        return True
    norm = str(path).replace("\\", "/").strip()
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    for part in parts:
        pl = part.lower()
        if pl in ("__macosx", ".git"):
            return True
    bn = parts[-1].lower()
    if bn in _IGNORABLE_ARTIFACT_NAMES:
        return True
    if bn.startswith("._") or bn.endswith(".keep") or bn.endswith(".tmp") or bn.endswith(".swp"):
        return True
    return False


is_sentinel_placeholder = is_ignorable_artifact_name


class ToolRegistry:
    """Executes harness tools bound strictly to dynamic `canonical_workdir` with script upload caching."""

    def __init__(
        self,
        session_io: SessionIO,
        graph: ConstraintGraph,
        mcp_router: MCPRouter,
        canonical_workdir: str = "",
        result_chars: int = 10_000,
    ) -> None:
        self.io = session_io
        self.graph = graph
        self.mcp = mcp_router
        _sess = getattr(session_io, "session", None)
        self.session_workdir = str(getattr(_sess, "workdir", "") or canonical_workdir or "/filesystem")
        self.canonical_workdir = canonical_workdir or self.session_workdir
        self.result_chars = result_chars
        self._sem_read = asyncio.Semaphore(6)
        self._sem_write = asyncio.Semaphore(1)
        self._bootstrapped = False
        self._deployed_script_hashes: dict[str, str] = {}
        self._script_seq = 0
        self._log_seq = 0
        self.pending_vision_images: list[dict[str, str]] = []
        self.extracted_index: dict[str, str] = {}
        self._read_counts: dict[str, int] = {}
        self._read_file_cache: dict[str, dict[str, Any]] = {}
        self.duplicate_reads_blocked: int = 0
        self.audited_input_files: set[str] = set()
        self.execution_receipts: list[dict[str, Any]] = []
        self.required_deliverable_paths: list[str] = []
        self.contract_dirs: list[str] = []

    def get_audited_files(self) -> list[str]:
        return sorted(self.audited_input_files)

    def _record_input_audited(self, path: str) -> None:
        if not path:
            return
        try:
            rel = os.path.relpath(path, self.canonical_workdir)
            if not rel.startswith(".."):
                self.audited_input_files.add(os.path.normpath(rel))
            self.audited_input_files.add(os.path.basename(path))
        except Exception:
            self.audited_input_files.add(os.path.basename(path))

    async def _record_exec_receipt(self, script_path: str, code_or_cmd: str, res: dict[str, Any]) -> None:
        import time as _time
        rec = {
            "script_path": script_path,
            "script_sha256": hashlib.sha256((code_or_cmd or "").encode("utf-8", errors="replace")).hexdigest()[:16],
            "exit_code": int(res.get("returncode", res.get("exit_code", -1)) if isinstance(res, dict) else -1),
            "timed_out": bool(res.get("timed_out", False)) if isinstance(res, dict) else False,
            "output_bytes": len(str((res or {}).get("stdout", "") or (res or {}).get("output", "")).encode("utf-8", errors="replace")),
            "ts": round(_time.time(), 3),
        }
        self.execution_receipts.append(rec)
        try:
            await self.io.write_text(
                f"{HARNESS_STAGE_DIR}/execution_receipts.json",
                json.dumps(self.execution_receipts[-100:], indent=2),
            )
        except Exception:
            pass

    def set_workdir(self, canonical_workdir: str, session_workdir: str | None = None) -> None:
        """Atomically sync canonical_workdir and session_workdir."""
        if session_workdir:
            self.session_workdir = os.path.normpath(session_workdir)
        if canonical_workdir:
            self.canonical_workdir = os.path.normpath(canonical_workdir)

    def _safe_cd_wrap(self, command: str) -> str:
        """Self-healing POSIX cd guard: falls back to session_workdir then / if canonical_workdir is absent."""
        target = self.canonical_workdir or self.session_workdir or "/"
        fallback = self.session_workdir or "/"
        return (
            f"__ple_wd={shlex.quote(target)}; "
            f"[ -d \"$__ple_wd\" ] || __ple_wd={shlex.quote(fallback)}; "
            f"[ -d \"$__ple_wd\" ] && cd \"$__ple_wd\" || cd /; {command}"
        )

    def set_deliverable_contract(
        self,
        required_paths: list[str] | None = None,
        contract_dirs: list[str] | None = None,
    ) -> None:
        self.required_deliverable_paths = [os.path.normpath(p) for p in (required_paths or []) if p]
        self.contract_dirs = [os.path.normpath(d) for d in (contract_dirs or []) if d]

    def check_deliverable_path_alignment(self, path: str) -> str:
        """U1: Return loud steering warning if a deliverable-like file is written outside all contract_dirs."""
        norm = os.path.normpath(path)
        if not self.contract_dirs or norm.startswith("/tmp/ple_harness"):
            return ""
        ext = os.path.splitext(norm)[1].lower()
        if ext not in (".xlsx", ".xlsm", ".csv", ".json", ".yaml", ".yml", ".md", ".txt", ".pdf", ".docx", ".pptx", ".ifc", ".dxf", ".html", ".xml", ".zip"):
            return ""
        for cd in self.contract_dirs:
            cd_norm = os.path.normpath(cd)
            if norm == cd_norm or norm.startswith(cd_norm + os.sep):
                if self.required_deliverable_paths:
                    import difflib as _difflib
                    req_norms = [os.path.normpath(r) for r in self.required_deliverable_paths if r]
                    if norm not in req_norms:
                        norm_dir = os.path.normpath(os.path.dirname(norm))
                        norm_stem, norm_ext = os.path.splitext(os.path.basename(norm).lower())
                        for req in req_norms:
                            req_dir = os.path.normpath(os.path.dirname(req))
                            req_stem, req_ext = os.path.splitext(os.path.basename(req).lower())
                            if req_ext and req_ext == norm_ext and (req_dir == norm_dir or req_dir in (".", "")):
                                ratio = _difflib.SequenceMatcher(None, norm_stem, req_stem).ratio()
                                if 0.72 <= ratio < 1.0:
                                    return (
                                        f"WARNING: wrote {norm}, which is a NEAR-MISS filename for required deliverable {req} "
                                        f"(similarity={ratio:.2f}). Save the deliverable at the EXACT required path {req}!"
                                    )
                return ""
        return (
            f"WARNING: wrote {norm}, which is OUTSIDE declared contract directories {self.contract_dirs}. "
            f"The grader will NOT see this file unless you save it to {self.required_deliverable_paths or self.contract_dirs}!"
        )

    async def write_script_cached(self, path: str, content: str) -> bool:
        """Upload helper script ONLY if its SHA-256 differs from the last deployed version in this session."""
        norm = os.path.normpath(path)
        digest = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()
        if self._deployed_script_hashes.get(norm) == digest:
            return False
        await self.io.write_text(norm, content)
        self._deployed_script_hashes[norm] = digest
        return True

    async def bootstrap_container_helpers(self) -> None:
        if self._bootstrapped:
            return
        await self.io.exec_cmd(
            f"mkdir -p {HARNESS_LIB_DIR} {HARNESS_SCRIPTS_DIR} {HARNESS_STAGE_DIR} "
            f"{HARNESS_EXTRACTED_DIR} {HARNESS_CHECKPOINTS_DIR} {HARNESS_VISUALS_DIR}",
            timeout=30,
        )
        await self.write_script_cached(f"{HARNESS_LIB_DIR}/ple_eng.py", PHYSICS_KERNEL_SOURCE)
        await self.write_script_cached(f"{HARNESS_SCRIPTS_DIR}/cartographer.py", CARTOGRAPHER_PROBE_SCRIPT)
        await self.write_script_cached(f"{HARNESS_SCRIPTS_DIR}/deep_extract.py", DEEP_EXTRACT_SCRIPT)
        await self.write_script_cached(f"{HARNESS_SCRIPTS_DIR}/search_corpus.py", SEARCH_CORPUS_SCRIPT)
        await self.write_script_cached(f"{HARNESS_SCRIPTS_DIR}/render_visual.py", RENDER_VISUAL_SCRIPT)
        self._bootstrapped = True

    def get_tool_schemas(self, role: str = "engineer", narrow_materialize: bool = False) -> list[dict[str, Any]]:
        readonly_tools = [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read/extract any text, PDF, Excel (values+formulas), or CSV file with pagination. Check /tmp/ple_harness/extracted/ first to avoid redundant reads.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "page_start": {"type": "integer"},
                            "page_end": {"type": "integer"},
                            "row_start": {"type": "integer"},
                            "row_end": {"type": "integer"},
                            "sheet_name": {"type": "string"},
                        },
                        "required": ["path"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "batch_read",
                    "description": "Read multiple files in parallel with fair per-file character budgeting.",
                    "parameters": {
                        "type": "object",
                        "properties": {"paths": {"type": "array", "items": {"type": "string"}}},
                        "required": ["paths"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_corpus",
                    "description": "Instant 100%-coverage keyword/regex search across /tmp/ple_harness/extracted/ and canonical_workdir.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "regex": {"type": "boolean"},
                            "max_hits": {"type": "integer"},
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "run_readonly_python",
                    "description": "Execute a SHA-256-guarded read-only Python verification script over canonical_workdir.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string"},
                            "timeout_sec": {"type": "integer"},
                        },
                        "required": ["code"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "inspect_visual",
                    "description": "Targeted-crop visual inspection for PDF pages/images (optional fractional bbox=[x0,y0,x1,y1]).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "page": {"type": "integer"},
                            "dpi": {"type": "integer"},
                            "bbox": {"type": "array", "items": {"type": "number"}},
                        },
                        "required": ["path"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "register_constraint",
                    "description": "Add or reconcile an engineering constraint node in ConstraintGraph.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "discipline": {"type": "string"},
                            "parameter": {"type": "string"},
                            "operator": {"type": "string"},
                            "value": {"type": "string"},
                            "units": {"type": "string"},
                            "hard_gate": {"type": "boolean"},
                            "source_doc": {"type": "string"},
                            "source_location": {"type": "string"},
                            "source_tier": {"type": "string"},
                            "effective_date": {"type": "string"},
                        },
                        "required": ["discipline", "parameter", "operator", "value"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "verify_constraint",
                    "description": "Mark a ConstraintGraph node PASS/FAIL with quantitative evidence.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "node_id": {"type": "string"},
                            "passed": {"type": "boolean"},
                            "evidence": {"type": "string"},
                        },
                        "required": ["node_id", "passed", "evidence"],
                    },
                },
            },
        ]

        readonly_tools.extend(self.mcp.get_exposed_tool_schemas())

        if role == "red_team":
            return readonly_tools

        mutating_tools = [
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "description": "Write a text file cleanly via chunked SessionIO (creates parent dirs automatically).",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                        "required": ["path", "content"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "run_python_script",
                    "description": "Write a Python script to /tmp/ple_harness/scripts/ and execute it in canonical_workdir with PYTHONPATH=/tmp/ple_harness/lib (ple_eng available).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string"},
                            "filename": {"type": "string"},
                            "timeout_sec": {"type": "integer"},
                        },
                        "required": ["code"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "run_bash",
                    "description": "Run a shell command in canonical_workdir (multi-line python3 -c is blocked; use run_python_script).",
                    "parameters": {
                        "type": "object",
                        "properties": {"command": {"type": "string"}, "timeout_sec": {"type": "integer"}},
                        "required": ["command"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "update_blackboard",
                    "description": "Persist structured findings, code_of_record editions, parameters, assumptions, or solver results into /tmp/ple_harness/stage/blackboard.json.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "section": {"type": "string"},
                            "data": {"type": "object"},
                        },
                        "required": ["section", "data"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "register_deliverable",
                    "description": "Register an expected deliverable path and TYPED schema rules (required_sheets, required_columns, required_json_keys, min_rows, archive_members) for deterministic auditing.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "canonical_path": {"type": "string"},
                            "format": {"type": "string"},
                            "required_sheets": {"type": "array", "items": {"type": "string"}},
                            "required_columns": {"type": "array", "items": {"type": "string"}},
                            "required_json_keys": {"type": "array", "items": {"type": "string"}},
                            "min_rows": {"type": "integer"},
                            "archive_members": {"type": "array", "items": {"type": "string"}},
                            "required_columns_or_sheets": {"type": "array", "items": {"type": "string"}},
                            "schema_rules": {"type": "string"},
                        },
                        "required": ["canonical_path"],
                    },
                },
            },
        ]
        _schemas = readonly_tools + mutating_tools
        if narrow_materialize:
            _allowed = {"write_file", "run_python_script", "run_bash", "verify_constraint", "search_corpus"}
            _narrow = [t for t in _schemas if (t.get("function") or {}).get("name") in _allowed]
            if _narrow:
                return _narrow
        return _schemas

    async def _cap_and_spill_output(self, out: str, tool_name: str) -> str:
        """Cap tool output in LLM history to <= result_chars while spilling full bytes to /tmp/ple_harness/logs/."""
        cap = max(2048, int(self.result_chars or 10_000))
        if len(out) <= cap:
            return out
        self._log_seq += 1
        log_path = f"/tmp/ple_harness/logs/tool_step_{self._log_seq:04d}_{tool_name}.txt"
        try:
            await self.io.write_text(log_path, out)
        except Exception:
            log_path = "(spill failed)"
        head_n = int(cap * 0.58)
        tail_n = int(cap * 0.24)
        total_lines = out.count("\n") + 1
        total_bytes = len(out.encode("utf-8", errors="replace"))
        header = (
            f"[TRUNCATED OUTPUT: {total_bytes} bytes, {total_lines} lines > {cap} char cap. "
            f"Full output saved to {log_path} — use read_file or search_corpus to inspect slices.]\n"
        )
        return f"{header}--- HEAD ---\n{out[:head_n]}\n--- TAIL ---\n{out[-tail_n:]}"[:cap]

    async def execute(self, name: str, args: dict[str, Any], role: str = "engineer") -> str:
        if name in ("run_python_script", "run_readonly_python"):
            _src_chk = str(args.get("script") or args.get("code") or "")
            _v_err = validate_python_script_source(_src_chk, str(args.get("filename") or name))
            if _v_err:
                return json.dumps({"ok": False, "exit_code": 2, "error": _v_err, "stderr": _v_err})
        if name in (
            "read_file", "batch_read", "search_corpus",
            "run_python_script", "run_readonly_python",
            "inspect_visual", "inspect_drawing_visual",
        ):
            await self.bootstrap_container_helpers()
        if role == "red_team" and name in ("write_file", "run_python_script", "run_bash", "update_blackboard"):
            return json.dumps({"error": f"BLOCKED: tool '{name}' is disabled in Cold Red Team."})

        is_write = name in ("write_file", "run_python_script", "run_bash", "mcp_call_tool") or name.startswith("mcp__")
        sem = self._sem_write if is_write else self._sem_read
        async with sem:
            try:
                res = await self._dispatch(name, args)
            except Exception as exc:
                res = {"error": f"{type(exc).__name__}: {exc}"}
        out = res if isinstance(res, str) else json.dumps(res, default=str)
        return await self._cap_and_spill_output(out, name)

    async def _dispatch(self, name: str, args: dict[str, Any]) -> Any:
        if name == "read_file":
            return await self._tool_read_file(args)
        if name == "batch_read":
            return await self._tool_batch_read(args)
        if name == "search_corpus":
            return await self._tool_search_corpus(args)
        if name == "write_file":
            path = str(args["path"])
            if not os.path.isabs(path):
                path = os.path.normpath(os.path.join(self.canonical_workdir, path))
            content_str = str(args.get("content", ""))
            if path.lower().endswith(".py"):
                syn_err = validate_python_script_source(content_str, os.path.basename(path))
                if syn_err:
                    return {"ok": False, "exit_code": 2, "error": syn_err}
                if os.path.basename(path).lower() == "verify_independent.py":
                    sub_err = check_verifier_ast_substance(content_str)
                    if sub_err:
                        return {"ok": False, "exit_code": 2, "error": sub_err}
            await self.io.write_text(path, content_str)
            self.invalidate_read_cache(path)
            out_res: dict[str, Any] = {
                "ok": True,
                "path": path,
                "bytes": len(str(args.get("content", "")).encode("utf-8")),
            }
            warn = self.check_deliverable_path_alignment(path)
            if warn:
                out_res["warning"] = warn
            return out_res
        if name == "run_python_script":
            return await self._tool_run_python(args, readonly=False)
        if name == "run_readonly_python":
            return await self._tool_run_python(args, readonly=True)
        if name == "run_bash":
            return await self._tool_run_bash(args)
        if name in ("inspect_visual", "inspect_drawing_visual"):
            return await self._tool_inspect_visual(args)
        if name == "update_blackboard":
            return await self._tool_update_blackboard(args)
        if name == "register_constraint":
            val: Any = args.get("value")
            try:
                val = float(val) if isinstance(val, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", val.strip()) else val
            except Exception:
                pass
            node = self.graph.add_or_reconcile(
                discipline=str(args.get("discipline", "general")),
                parameter=str(args.get("parameter", "")),
                operator=str(args.get("operator", "==")),
                value=val,
                units=str(args.get("units", "")),
                hard_gate=bool(args.get("hard_gate", True)),
                source_doc=str(args.get("source_doc", "")),
                source_location=str(args.get("source_location", "")),
                source_tier=str(args.get("source_tier", "MODEL_CODE")),
                effective_date=str(args.get("effective_date", "")),
            )
            return {"ok": True, "node_id": node.id, "status": node.status}
        if name == "verify_constraint":
            ok = self.graph.verify_node(str(args["node_id"]), str(args.get("evidence", "")), bool(args.get("passed", True)))
            return {"ok": ok, "node_id": args["node_id"]}
        if name == "register_deliverable":
            p = str(args["canonical_path"])
            if not os.path.isabs(p):
                p = os.path.normpath(os.path.join(self.canonical_workdir, p))
            spec = self.graph.register_deliverable(
                canonical_path=p,
                fmt=str(args.get("format", "")),
                required_columns_or_sheets=list(args.get("required_columns_or_sheets") or []),
                schema_rules=str(args.get("schema_rules", "")),
            )
            # Attach v16 typed schema attributes without mutating physics_kernel.py
            setattr(spec, "required_sheets", list(args.get("required_sheets") or []))
            setattr(spec, "required_columns", list(args.get("required_columns") or []))
            setattr(spec, "required_json_keys", list(args.get("required_json_keys") or []))
            setattr(spec, "min_rows", int(args.get("min_rows") or 0))
            setattr(spec, "archive_members", list(args.get("archive_members") or []))
            return {"ok": True, "canonical_path": spec.canonical_path}
        if name in ("mcp_search_tools", "mcp_discover"):
            return {"matches": self.mcp.search_tools(str(args.get("query", "")), int(args.get("limit", args.get("top_k", 15))))}
        if name in ("mcp_get_tool_schema", "mcp_schema"):
            return self.mcp.get_tool_schema(str(args.get("tool_name", args.get("tool", ""))))
        if name in ("mcp_call_tool", "mcp_invoke"):
            return await self.mcp.invoke(
                str(args.get("tool_name", args.get("tool", ""))),
                dict(args.get("arguments") or {}),
                server=str(args.get("server", "")),
            )
        if name.startswith("mcp__"):
            return await self.mcp.invoke(name[5:], dict(args or {}))
        return {"error": f"Unknown tool: {name}"}

    async def _tool_update_blackboard(self, args: dict[str, Any]) -> dict[str, Any]:
        section = str(args.get("section") or "general")
        data = args.get("data") if isinstance(args.get("data"), dict) else {}
        try:
            raw = await self.io.read_bytes(HARNESS_BLACKBOARD)
            bb = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(bb, dict):
                bb = {}
        except Exception:
            bb = {}
        bb[section] = data
        await self.io.write_text(HARNESS_BLACKBOARD, json.dumps(bb, indent=2, default=str))
        return {"ok": True, "section": section, "blackboard_sections": sorted(bb.keys())}

    def invalidate_read_cache(self, path: str | None = None) -> None:
        """Invalidate unified content-hash read cache for one path or all paths after mutation."""
        if path is None:
            self._read_file_cache.clear()
            self._read_counts.clear()
            return
        norm_p = os.path.normpath(path)
        prefix = norm_p + ":"
        for _rk in [k for k in list(self._read_file_cache.keys()) if k == norm_p or k.startswith(prefix)]:
            self._read_file_cache.pop(_rk, None)
        for _rk in [k for k in list(self._read_counts.keys()) if k == norm_p or k.startswith(prefix)]:
            self._read_counts.pop(_rk, None)

    async def read_bytes_cached(self, path: str) -> bytes:
        """Internal harness reader sharing the unified read cache (prevents internal polling RPC loops)."""
        norm_p = os.path.normpath(path)
        cache_key = f"{norm_p}:__raw_bytes__"
        entry = self._read_file_cache.get(cache_key)
        if entry is not None and isinstance(entry.get("raw_bytes"), (bytes, bytearray)):
            return bytes(entry["raw_bytes"])
        raw = await self.io.read_bytes(path)
        self._read_file_cache[cache_key] = {
            "raw_bytes": raw,
            "size_bytes": len(raw),
            "content_sha256": hashlib.sha256(raw).hexdigest(),
        }
        return raw

    async def _tool_read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(args["path"])
        path = raw_path if os.path.isabs(raw_path) else os.path.normpath(os.path.join(self.canonical_workdir, raw_path))
        norm_p = os.path.normpath(path)

        offset = int(args.get("offset", 0) or 0)
        limit = args.get("limit", None)
        limit_tok = "" if limit is None else str(int(limit))
        read_key = (
            f"{norm_p}:{args.get('page_start', 1)}:{args.get('page_end', 25)}:"
            f"{args.get('row_start', 1)}:{args.get('row_end', 150)}:{args.get('sheet_name', '')}:"
            f"{offset}:{limit_tok}"
        )
        self._read_counts[read_key] = self._read_counts.get(read_key, 0) + 1
        cnt = self._read_counts[read_key]
        cached_entry = self._read_file_cache.get(read_key)

        # v23 Unified Persistent Content-Hash Read-Loop Circuit Breaker (0 extra container RPCs on repeat reads!)
        if cnt >= 2 and cached_entry is not None:
            self.duplicate_reads_blocked += 1
            sz_b = int(cached_entry.get("size_bytes", 0))
            csha = str(cached_entry.get("content_sha256", ""))[:12]
            if cnt == 2:
                return {
                    "ok": True,
                    "path": path,
                    "cached": True,
                    "size_bytes": sz_b,
                    "content_sha256": csha,
                    "warning": (
                        f"READ_LOOP_WARNING [DUPLICATE_READ_BLOCKED]: '{os.path.basename(path)}' ({sz_b} B, sha256={csha}) "
                        "is unchanged since your prior read. Do NOT re-read unchanged files; process it "
                        "programmatically via run_python_script (e.g., ple_eng.triage_clause_cards(...) or "
                        "/tmp/ple_harness/scripts/triage_cli.py) and advance immediately."
                    ),
                    "preview": str(cached_entry.get("preview") or "")[:600],
                }
            return {
                "ok": False,
                "path": path,
                "blocked": True,
                "content_sha256": csha,
                "error": (
                    f"READ_LOOP_BLOCKED [DUPLICATE_READ_BLOCKED]: Blocked repeat #{cnt} on unchanged "
                    f"'{os.path.basename(path)}' ({sz_b} B, sha256={csha}, 0 RPCs used). Use run_python_script / "
                    "ple_eng.triage_clause_cards(...) or /tmp/ple_harness/scripts/triage_cli.py instead."
                ),
            }

        payload = {
            "path": path,
            "page_start": int(args.get("page_start", 1)),
            "page_end": int(args.get("page_end", 25)),
            "row_start": int(args.get("row_start", 1)),
            "row_end": int(args.get("row_end", 150)),
            "sheet_name": str(args.get("sheet_name", "")),
            "max_chars": min(int(args.get("max_chars", self.result_chars)), self.result_chars),
        }
        self._script_seq += 1
        args_file = f"{HARNESS_STAGE_DIR}/deep_extract_args_{self._script_seq}.json"
        await self.io.write_text(args_file, json.dumps(payload))
        cmd = f"python3 {HARNESS_SCRIPTS_DIR}/deep_extract.py --args-file {args_file}"
        res = await self.io.exec_cmd(cmd, timeout=90, cwd=self.canonical_workdir)
        if res["returncode"] != 0:
            return {"error": res["stderr"] or res["stdout"]}
        data = _safe_parse_json_stdout(res["stdout"])
        self.graph.mark_ingested(path, bool(data.get("complete", False)))
        self._record_input_audited(path)
        full_txt = str(data.get("content") or data.get("text") or json.dumps(data, default=str))
        if offset > 0 or limit is not None:
            sliced = full_txt[offset : (offset + int(limit)) if limit is not None else None]
            if isinstance(data, dict) and ("content" in data or "text" in data):
                key_t = "content" if "content" in data else "text"
                data[key_t] = sliced
                data["offset"] = offset
                if limit is not None:
                    data["limit"] = int(limit)
            full_txt = sliced
        preview_txt = full_txt[:800]
        sz_est = int(data.get("size_bytes") or data.get("bytes") or len(res.get("stdout") or ""))
        csha = hashlib.sha256(full_txt.encode("utf-8", errors="replace")).hexdigest()
        self._read_file_cache[read_key] = {
            "size_bytes": sz_est,
            "preview": preview_txt,
            "content_sha256": csha,
        }
        return data

    async def _tool_batch_read(self, args: dict[str, Any]) -> dict[str, Any]:
        paths = [str(p) for p in (args.get("paths") or []) if p]
        if not paths:
            return {"files": []}
        per_file_budget = max(1500, (self.result_chars - 500) // len(paths))
        coros = [self._tool_read_file({"path": p, "max_chars": per_file_budget}) for p in paths]
        results = await asyncio.gather(*coros, return_exceptions=True)
        out = [{"path": p, "error": str(r)} if isinstance(r, Exception) else r for p, r in zip(paths, results)]
        return {"per_file_budget": per_file_budget, "files": out}

    async def _tool_search_corpus(self, args: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "root": self.canonical_workdir,
            "query": str(args.get("query", "")),
            "regex": bool(args.get("regex", False)),
            "max_hits": int(args.get("max_hits", 60)),
        }
        self._script_seq += 1
        args_file = f"{HARNESS_STAGE_DIR}/search_corpus_args_{self._script_seq}.json"
        await self.io.write_text(args_file, json.dumps(payload))
        cmd = f"python3 {HARNESS_SCRIPTS_DIR}/search_corpus.py --args-file {args_file}"
        res = await self.io.exec_cmd(cmd, timeout=90, cwd=self.canonical_workdir)
        if res["returncode"] != 0:
            return {"error": res["stderr"] or res["stdout"]}
        return _safe_parse_json_stdout(res["stdout"])

    async def _snapshot_workdir_hash(self) -> str:
        """Hash dynamic self.canonical_workdir (NEVER hardcoded /app)."""
        cmd = (
            "python3 -c \"import hashlib, os; h=hashlib.sha256(); "
            f"root={self.canonical_workdir!r}; "
            "[h.update((os.path.join(d,f)+str(os.path.getmtime(os.path.join(d,f)))+str(os.path.getsize(os.path.join(d,f)))).encode()) "
            "for d,_,fs in os.walk(root) for f in sorted(fs) if not os.path.islink(os.path.join(d,f))]; print(h.hexdigest())\""
        )
        res = await self.io.exec_cmd(cmd, timeout=30, cwd=self.canonical_workdir)
        return res["stdout"].strip()

    async def _tool_run_python(self, args: dict[str, Any], readonly: bool) -> dict[str, Any]:
        self._script_seq += 1
        fname = re.sub(r"[^a-zA-Z0-9_.-]", "_", str(args.get("filename") or f"step_{self._script_seq}.py"))
        code_str = str(args.get("code", ""))
        syn_err = validate_python_script_source(code_str, fname)
        if syn_err:
            return {"returncode": 2, "exit_code": 2, "stdout": "", "stderr": syn_err, "error": syn_err}
        script_path = f"{HARNESS_SCRIPTS_DIR}/{fname}"
        before_hash = await self._snapshot_workdir_hash() if readonly else ""
        await self.io.write_text(script_path, code_str)
        timeout = min(int(args.get("timeout_sec", 180)), 480)
        cmd = f"PYTHONPATH={HARNESS_LIB_DIR}:${{PYTHONPATH:-}} python3 {script_path}"
        res = await self.io.exec_cmd(cmd, timeout=timeout, cwd=self.canonical_workdir)
        await self._record_exec_receipt(script_path, code_str, res)
        if readonly:
            after_hash = await self._snapshot_workdir_hash()
            if before_hash and after_hash and before_hash != after_hash:
                return {
                    "error": f"READONLY_VIOLATION: run_readonly_python mutated canonical_workdir ({self.canonical_workdir})!",
                    "before_sha256": before_hash,
                    "after_sha256": after_hash,
                }
        else:
            # Non-readonly Python execution may have updated files on disk; invalidate read cache cleanly
            if int(res.get("returncode", 1)) == 0:
                self.invalidate_read_cache()
        return res

    async def _tool_run_bash(self, args: dict[str, Any]) -> dict[str, Any]:
        cmd = str(args.get("command", ""))
        if BASH_INLINE_PY_RE.search(cmd):
            return {
                "error": "BLOCKED [F06]: Multi-line or backtick/dollar `python3 -c` is prohibited. Use `run_python_script` instead."
            }
        timeout = min(int(args.get("timeout_sec", 120)), 480)
        res = await self.io.exec_cmd(self._safe_cd_wrap(cmd), timeout=timeout, cwd=self.canonical_workdir)
        # Invalidate read cache if shell command may have mutated files
        if int(res.get("returncode", 1)) == 0 and re.search(r"(?:>|>>|\b(?:mv|cp|rm|touch|mkdir|tee|sed\s+-i|python3?|zip|unzip|tar)\b)", cmd):
            self.invalidate_read_cache()
        return res

    async def _tool_inspect_visual(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(args["path"])
        path = raw_path if os.path.isabs(raw_path) else os.path.normpath(os.path.join(self.canonical_workdir, raw_path))
        page = max(1, int(args.get("page", 1)))
        dpi = min(300, max(72, int(args.get("dpi", 150))))
        bbox = args.get("bbox")
        out_png = f"{HARNESS_VISUALS_DIR}/vis_p{page}_{hashlib.md5(path.encode()).hexdigest()[:8]}.png"
        render_code = f"""
import base64, contextlib, io, json, os, warnings
path = {path!r}
out_png = {out_png!r}
page = {page}
dpi = {dpi}
bbox = {bbox!r}
ext = os.path.splitext(path)[1].lower()
text_fallback = ""
if ext == ".pdf":
    with warnings.catch_warnings(), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        warnings.simplefilter("ignore")
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
    doc = fitz.open(path)
    pg = doc[min(page - 1, len(doc) - 1)]
    text_fallback = pg.get_text("text")[:1500]
    clip = None
    if isinstance(bbox, list) and len(bbox) == 4:
        r = pg.rect
        clip = fitz.Rect(r.width * bbox[0], r.height * bbox[1], r.width * bbox[2], r.height * bbox[3])
    pix = pg.get_pixmap(dpi=dpi, clip=clip)
    pix.save(out_png)
    doc.close()
elif ext in (".png", ".jpg", ".jpeg"):
    out_png = path
else:
    raise RuntimeError(f"Unsupported visual format: {{ext}}")
with open(out_png, "rb") as f:
    b64 = base64.b64encode(f.read()).decode("ascii")
print(json.dumps({{"ok": True, "png_path": out_png, "b64_len": len(b64), "image_b64": b64, "text_preview": text_fallback}}))
"""
        res = await self._tool_run_python({"code": render_code, "filename": "render_visual.py", "timeout_sec": 60}, readonly=False)
        if res.get("returncode") != 0:
            return {"error": res.get("stderr") or res.get("stdout") or "Visual render failed"}
        data = _safe_parse_json_stdout(res["stdout"])
        if data.get("image_b64"):
            self.pending_vision_images.append({
                "label": f"{os.path.basename(path)} p.{page}" + (f" crop={bbox}" if bbox else ""),
                "b64": data.pop("image_b64"),
            })
        return data


ToolExecutor = ToolRegistry
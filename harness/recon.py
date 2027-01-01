r"""harness/recon.py — Turn-0 Zero-LLM Deterministic Pre-Flight Intelligence Engine (v16).

Executes ONCE before the first LLM call (zero LLM tokens spent) inside the task container to write:
  1. `/tmp/ple_harness/stage/workspace_manifest.json` — recursive inventory + Turn-0 baseline SHA-256 hashes + hidden Excel tabs
  2. `/tmp/ple_harness/stage/env_capabilities.json` — Python version, pre-installed packages, CLI binaries, CPU/RAM/disk
  3. `/tmp/ple_harness/stage/deliverable_contract.json` — auto-extracted output dirs, required filenames/extensions/schemas
  4. `/tmp/ple_harness/extracted/` — verbatim task.md, bounded Phase-0A Excel/PDF/DXF summaries
  5. `/tmp/ple_harness/stage/turn0_briefing.md` — compact <=12,000 char high-signal briefing injected directly into Turn 1
"""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass, field
from typing import Any

from harness.config import TaskTier


@dataclass
class EnvironmentCapabilities:
    python_version: str = ""
    python_packages: list[str] = field(default_factory=list)
    cli_binaries: list[str] = field(default_factory=list)
    cpu_count: int = 2
    ram_mb: int = 2048
    disk_free_mb: int = 4096

    def render_summary(self) -> str:
        pkgs = ", ".join(self.python_packages) if self.python_packages else "stdlib-only"
        bins = ", ".join(self.cli_binaries) if self.cli_binaries else "none"
        return (
            f"ENV CAPABILITIES: Py={self.python_version or '3.x'} | CPUs={self.cpu_count} | "
            f"RAM={self.ram_mb}MB | DiskFree={self.disk_free_mb}MB | PyPkgs=[{pkgs}] | CLIs=[{bins}]"
        )


@dataclass
class WorkspaceManifest:
    canonical_workdir: str = ""
    files: list[dict[str, Any]] = field(default_factory=list)
    baseline_hashes: dict[str, str] = field(default_factory=dict)
    hidden_excel_tabs: list[str] = field(default_factory=list)
    disciplines: list[str] = field(default_factory=list)
    tier: TaskTier = TaskTier.STANDARD
    env_caps: EnvironmentCapabilities = field(default_factory=EnvironmentCapabilities)
    integrity_anomalies: list[str] = field(default_factory=list)
    deliverable_contract: dict[str, Any] = field(default_factory=dict)
    turn0_briefing: str = ""
    extracted_index: dict[str, str] = field(default_factory=dict)
    total_bytes: int = 0
    archetype: str = "QUANT_OPTIMIZATION"
    traits: list[str] = field(default_factory=list)
    has_cad_bim: bool = False
    is_quant_opt: bool = False
    recommended_workflow: str = ""
    initial_file_manifest: dict[str, dict[str, Any]] = field(default_factory=dict)
    required_deliverable_paths: list[str] = field(default_factory=list)
    contract_dirs: list[str] = field(default_factory=list)
    template_schemas: dict[str, Any] = field(default_factory=dict)
    tabular_preview: str = ""

    @property
    def file_paths(self) -> list[str]:
        return [str(f.get("path", "")) for f in self.files if f.get("path")]

    def render_compact(self) -> str:
        top_lock = ""
        if self.required_deliverable_paths:
            top_lock = (
                "REQUIRED DELIVERABLE PATHS (EXACT CONTAINER TARGETS):\n"
                + "\n".join(f"  - {p}" for p in self.required_deliverable_paths[:20])
                + "\n"
            )
        if self.turn0_briefing:
            return (top_lock + self.turn0_briefing)[:12_000]
        lines = [
            f"WORKSPACE MANIFEST: canonical_workdir={self.canonical_workdir} | tier={self.tier.value} "
            f"| files={len(self.files)} | total_mb={self.total_bytes / (1024*1024):.2f} "
            f"| disciplines={self.disciplines} | traits={self.traits}",
            self.env_caps.render_summary(),
        ]
        if self.deliverable_contract.get("expected_paths"):
            lines.append(f"AUTO-DETECTED DELIVERABLE TARGETS: {self.deliverable_contract['expected_paths'][:20]}")
        if self.hidden_excel_tabs:
            lines.append(f"HIDDEN/VERYHIDDEN EXCEL TABS: {self.hidden_excel_tabs}")
        if self.integrity_anomalies:
            lines.append("INPUT-DATA INTEGRITY ANOMALIES:")
            for a in self.integrity_anomalies[:15]:
                lines.append(f"  ! {a}")
        for f in self.files[:60]:
            extra = f" [{f['meta']}]" if f.get("meta") else ""
            lines.append(f"  - {f['path']} ({f.get('size', 0)} B){extra}")
        return "\n".join(lines)[:12_000]


DISCIPLINE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "electrical": (
        "nec", "nfpa", "iec", "bs 7671", "is 732", "voltage", "ampacity", "cable",
        "breaker", "panel", "feeder", "conduit", "kva", "kw", "ohm", "transformer",
        "short circuit", "conductor", "switchgear",
    ),
    "mechanical": (
        "ashrae", "hvac", "cfm", "btu", "chiller", "psychrometric", "duct",
        "pipe", "pump", "thermal", "boiler", "refrigerant", "airflow", "ahu",
    ),
    "structural": (
        "aisc", "aci", "asce", "eurocode", "beam", "column", "footing", "rebar",
        "moment", "shear", "deflection", "kip", "ksi", "steel", "concrete",
        "seismic", "wind", "foundation",
    ),
    "civil": (
        "stormwater", "culvert", "manning", "grading", "drainage", "pavement",
        "invert", "watershed", "detention", "survey", "earthwork", "hydrology",
    ),
}


def detect_disciplines(prompt: str, file_paths: list[str]) -> list[str]:
    """Precision discipline detector: filters incidental single-word noise when a primary discipline has strong hits."""
    prompt_low = (prompt or "").lower()
    paths_low = " ".join(str(p).lower() for p in (file_paths or []))
    blob = f"{prompt_low} {paths_low}"
    scores: dict[str, int] = {}
    path_hits: dict[str, bool] = {}

    for disc, kws in DISCIPLINE_KEYWORDS.items():
        distinct = 0
        in_path = False
        for kw in kws:
            pat = r"\b" + re.escape(kw) + r"\b"
            if re.search(pat, blob):
                distinct += 1
            if re.search(pat, paths_low):
                in_path = True
        if distinct > 0:
            scores[disc] = distinct
            path_hits[disc] = in_path

    if not scores:
        return ["general"]

    max_score = max(scores.values())
    if max_score >= 2:
        filtered = [
            d for d, sc in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
            if sc >= 2 or path_hits.get(d, False)
        ]
        if filtered:
            return filtered

    return [d for d, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))]


def classify_tier(
    prompt: str,
    file_count: int,
    has_mcp: bool,
    disciplines: list[str],
    total_bytes: int = 0,
    file_paths: list[str] | None = None,
    agent_timeout_sec: float | None = None,
) -> TaskTier:
    """Complexity Classifier: multi-file/CAD/BIM/PDF/Excel or >=3600s tasks ALWAYS get HEAVY."""
    if has_mcp:
        return TaskTier.MCP_WORLD
    pl = (prompt or "").lower()
    exts = {os.path.splitext(p)[1].lower() for p in (file_paths or [])}
    has_eng_artifacts = bool(exts & {".dxf", ".ifc", ".xlsx", ".xlsm", ".pdf", ".dwg", ".step", ".stp", ".zip"})
    is_eng_disc = bool(disciplines and disciplines != ["general"])
    has_heavy_prompt_sig = any(
        kw in pl
        for kw in (
            "cable sizing", "voltage drop", "ampacity", "nec ", "nfpa ",
            "iec 60364", "bs 7671", "ashrae", "aisc", "aci 318", "asce 7",
            "short circuit", "feeder schedule", "panel schedule", "openfoam",
            "spillway", "footing settlement", "shoring design", "diaphragm",
        )
    )
    if (
        file_count >= 8
        or (file_count >= 4 and is_eng_disc)
        or total_bytes > 2 * 1024 * 1024
        or has_eng_artifacts
        or has_heavy_prompt_sig
        or (agent_timeout_sec is not None and agent_timeout_sec >= 3600)
        or len(disciplines) >= 2
    ):
        return TaskTier.HEAVY
    if file_count <= 2 and len(pl) < 350 and disciplines == ["general"] and not any(
        k in pl for k in ("xlsx", "pdf", "dxf", "ifc", "optimization", "report", "schedule", "output/")
    ):
        return TaskTier.LIGHT
    return TaskTier.STANDARD


ARCHETYPE_WORKFLOWS: dict[str, str] = {
    "QUANT_OPTIMIZATION": (
        "1) Extract every HARD-* constraint & code clause -> "
        "2) Build deterministic Python baseline achieving G=1 (with 1-2% safety margin inside hard limits) -> "
        "3) Run CPU parametric/MILP/exact sweep strictly inside feasible region to push O'->1.0 -> "
        "4) Independently verify from raw extracted tables & generate synced deliverables from calc_sheet.json."
    ),
    "SIM_CAD_BIM": (
        "1) Inspect geometry/mesh/IFC/DXF/solver configs programmatically (ifcopenshell/ezdxf/logs) -> "
        "2) Run bounded diagnostic/convergence/clash checks -> "
        "3) Render key views/plots via vision.py to visually verify layout, clearances, and legibility -> "
        "4) Validate output schema and non-empty geometry before finalizing."
    ),
    "AUDIT_REVIEW_VERIFY": (
        "1) Build an exhaustive Python cross-check script comparing EVERY submitted calculation, quantity, "
        "unit rate, soil/load parameter, and code clause against raw standards -> "
        "2) Emit a zero-miss discrepancy ledger -> "
        "3) Independently verify every corrected figure and formula before emitting deliverables."
    ),
    "MEMO_SPEC_UTILITY": (
        "1) Exhaustively query all relevant MCP apps, emails, and project docs -> "
        "2) Map every stakeholder question and regulatory requirement to a numbered checklist -> "
        "3) Draft complete, code-cited, calculation-backed deliverables AND a thorough self-contained final_message.md."
    ),
    "SIMPLE_IO": (
        "1) Query any required MCP tool(s) -> "
        "2) Write exact requested deliverable file(s) directly -> "
        "3) Verify file existence and byte size."
    ),
}


_SIMPLE_IO_WRITE_RE = re.compile(
    r"\b(?:write|create|save|put|output)\b.{0,120}\b[A-Za-z0-9_.-]+\.(?:txt|md|json|csv)\b",
    re.IGNORECASE | re.DOTALL,
)
_QUANT_OPT_KWS = (
    "optimize", "optimization", "minimize", "maximize", "cost", "sizing", "size ",
    "schedule", "ampacity", "voltage drop", "feeder", "conductor", "lifecycle",
    "lcc", "diaphragm", "conveyance", "trade study", "pareto",
)
_SIM_CAD_PURE_KWS = (
    "openfoam", "cfd", "les mesh", "mesh resolution", "convergence", "fire solve",
    "mep routing", "site model", "bim", "ifcopenshell", "landscape sheet",
    "clash", "offset routing",
)
_CODE_COMPLIANCE_KWS = (
    "code", "standard", "edition", "clause", "section", "nec", "nfpa", "iec",
    "ashrae", "aisc", "aci", "asce", "ibc", "eurocode", "bs 7671",
)
_MEMO_KWS = (
    "backfeed", "energization", "permission to operate", "pto memo", "pre-application",
    "capacity response", "division 26", "specifications", "flush plan", "witness test",
    "validation memo", "foundation strategy", "interconnection", "utility reply",
    "draft a memo", "write a memo", "response letter",
)


def is_simple_io_instruction(prompt: str, file_paths: list[str] | None = None) -> bool:
    """P0a deterministic pre-gate: True for short explicit file-write tasks with <=2 non-engineering files."""
    pl = (prompt or "").strip().lower()
    if not pl or len(pl) > 450:
        return False
    paths = [str(x).lower() for x in (file_paths or [])]
    if len(paths) > 2:
        return False
    exts = {os.path.splitext(x)[1] for x in paths}
    if exts & {".xlsx", ".xlsm", ".pdf", ".dxf", ".ifc", ".dwg", ".fds"}:
        return False
    if any(kw in pl for kw in _HEAVY_HINT_KWS):
        return False
    return bool(_SIMPLE_IO_WRITE_RE.search(pl))


def classify_traits(
    prompt: str,
    file_paths: list[str] | None = None,
    has_mcp: bool = False,
) -> list[str]:
    """Multi-label deterministic trait classifier (zero LLM tokens) across all 85 PLE tasks."""
    pl = (prompt or "").lower()
    paths = [str(p).lower() for p in (file_paths or [])]
    exts = {os.path.splitext(p)[1] for p in paths}
    blob = pl + " " + " ".join(paths)

    if is_simple_io_instruction(prompt, file_paths=paths):
        traits = ["SIMPLE_IO"]
        if has_mcp:
            traits.append("MCP_APP")
        return traits

    traits: list[str] = []
    if has_mcp:
        traits.append("MCP_APP")
    if any(kw in blob for kw in _QUANT_OPT_KWS):
        traits.append("OPTIMIZATION")
    if (exts & {".ifc", ".dxf", ".dwg"}) or any(kw in blob for kw in ("ezdxf", "ifcopenshell", "cad drawing", "bim", "site model", "clash", "mep routing")):
        traits.append("CAD_BIM")
    if (exts & {".fds", ".geo", ".msh", ".vtk", ".vtu", ".foam"}) or any(kw in blob for kw in ("openfoam", "cfd", "les mesh", "convergence", "fire solve")):
        traits.append("SIMULATION")
    if (exts & {".xlsx", ".xlsm", ".csv"}) or any(kw in blob for kw in ("spreadsheet", "workbook", "excel", "formula", ".xlsx", ".csv")):
        traits.append("SPREADSHEET_CALC")
    if any(kw in blob for kw in _CODE_COMPLIANCE_KWS):
        traits.append("CODE_COMPLIANCE")
    if any(kw in blob for kw in _MEMO_KWS) or any(kw in blob for kw in ("memo", "report", "transmittal", "justification")):
        traits.append("RUBRIC_MEMO")

    if not traits:
        if not (exts & {".xlsx", ".xlsm", ".pdf", ".dxf", ".ifc", ".csv", ".py"}) and is_fast_light_task(prompt, has_mcp=False):
            return ["SIMPLE_IO"]
        traits.append("OPTIMIZATION")
    return traits


_ARCHIVE_MEMBER_EXT_RE = re.compile(r"\.[a-zA-Z0-9]{1,8}$")


def is_valid_archive_member_token(token: str) -> bool:
    """True ONLY for real file paths with an extension (e.g. 'book.xlsx', 'dir/a.csv') or explicit dir ending with '/'."""
    t = str(token or "").strip().strip("`'\"")
    if not t:
        return False
    if t.endswith("/"):
        return True
    base = os.path.basename(t.replace("\\", "/"))
    return bool(_ARCHIVE_MEMBER_EXT_RE.search(base))


def parse_owner_scoped_contract(
    root: str,
    instruction_text: str,
) -> dict[str, dict[str, Any]]:
    """Owner-scoped contract AST parser (100% general, zero task hardcoding).

    Strictly scopes:
      - required_sheets -> .xlsx/.xlsm owner files ONLY
      - required_columns -> .csv/.tsv/.xlsx/.xlsm owner files ONLY
      - archive_members -> .zip/.tar.gz/.tgz owner files ONLY, filtered by valid file extensions
    """
    text = instruction_text or ""
    file_re = re.compile(
        r"`?([A-Za-z0-9_./-]+\.(?:xlsx|xlsm|csv|tsv|json|md|pdf|docx|pptx|dxf|ifc|py|txt|yaml|yml|xml|html|zip|tar\.gz|tgz))`?"
    )
    specs: dict[str, dict[str, Any]] = {}

    def _ensure(rel_or_abs: str) -> str:
        norm_rel = rel_or_abs.strip().strip("`'\"").rstrip(".,;:)")
        full = norm_rel if os.path.isabs(norm_rel) else os.path.normpath(os.path.join(root, norm_rel))
        if full not in specs:
            specs[full] = {
                "canonical_path": full,
                "basename": os.path.basename(full),
                "format": os.path.splitext(full)[1].lstrip(".").lower(),
                "required_sheets": [],
                "required_columns": [],
                "required_json_keys": [],
                "archive_members": [],
            }
        return full

    # Split into paragraphs / bullet blocks so attributes bind strictly to the owning file in that block
    blocks = re.split(r"\n\s*\n|\n(?=[-*•]\s+|\d+\.\s+|#+\s+)", text)
    sheet_ctx_re = re.compile(r"\b(?:sheets?|tabs?|worksheets?)\b", re.IGNORECASE)
    col_ctx_re = re.compile(r"\b(?:columns?|headers?|fields?)\b", re.IGNORECASE)
    tok_re = re.compile(r"`([A-Za-z0-9_./ -]{1,80})`")

    all_non_archive_basenames: list[str] = []

    for blk in blocks:
        files_in_blk = [
            m.group(1) for m in file_re.finditer(blk)
            if not any(m.group(1).lower().startswith(x) for x in ("task.md", "readme", "input"))
        ]
        if not files_in_blk:
            continue
        owner_paths = [_ensure(f) for f in files_in_blk]
        for fp in owner_paths:
            bn = os.path.basename(fp)
            if not bn.lower().endswith((".zip", ".tar.gz", ".tgz")) and bn not in all_non_archive_basenames:
                all_non_archive_basenames.append(bn)

        # Extract backticked tokens in this block that are NOT filenames
        file_tokens_lower = {f.lower() for f in files_in_blk} | {os.path.basename(f).lower() for f in files_in_blk}
        non_file_tokens = [
            t.strip() for t in tok_re.findall(blk)
            if t.strip() and t.strip().lower() not in file_tokens_lower and not is_valid_archive_member_token(t.strip())
        ]

        xlsx_owners = [fp for fp in owner_paths if fp.lower().endswith((".xlsx", ".xlsm"))]
        tabular_owners = [fp for fp in owner_paths if fp.lower().endswith((".csv", ".tsv", ".xlsx", ".xlsm"))]
        zip_owners = [fp for fp in owner_paths if fp.lower().endswith((".zip", ".tar.gz", ".tgz"))]

        if xlsx_owners and sheet_ctx_re.search(blk) and non_file_tokens:
            owner = xlsx_owners[0]
            for tok in non_file_tokens:
                if tok not in specs[owner]["required_sheets"]:
                    specs[owner]["required_sheets"].append(tok)
        elif tabular_owners and col_ctx_re.search(blk) and non_file_tokens:
            owner = tabular_owners[0]
            for tok in non_file_tokens:
                if tok not in specs[owner]["required_columns"]:
                    specs[owner]["required_columns"].append(tok)

        if zip_owners:
            z_owner = zip_owners[0]
            for f in files_in_blk:
                if f.lower().endswith((".zip", ".tar.gz", ".tgz")):
                    continue
                if is_valid_archive_member_token(f):
                    bn = os.path.basename(f)
                    if bn not in specs[z_owner]["archive_members"]:
                        specs[z_owner]["archive_members"].append(bn)

    # Guarantee zero bare non-extension tokens ever survive in any archive_members list
    for sp in specs.values():
        sp["archive_members"] = [m for m in sp["archive_members"] if is_valid_archive_member_token(m)]

    # Prune bare-basename specs that duplicate a nested deliverable path and are only archive members
    archive_member_set: set[str] = set()
    for sp in specs.values():
        for m in sp.get("archive_members") or []:
            archive_member_set.add(os.path.basename(m).lower())
    nested_basenames: set[str] = set()
    root_norm = os.path.normpath(root)
    for fp in specs:
        if os.path.dirname(fp) != root_norm:
            nested_basenames.add(os.path.basename(fp).lower())
    to_drop = [
        fp for fp in list(specs.keys())
        if os.path.dirname(fp) == root_norm
        and os.path.basename(fp).lower() in nested_basenames
        and os.path.basename(fp).lower() in archive_member_set
    ]
    for fp in to_drop:
        specs.pop(fp, None)

    return specs


def classify_archetype(
    prompt: str,
    file_paths: list[str] | None = None,
    has_mcp: bool = False,
) -> tuple[str, str]:
    """Dominant-Trait Precedence Lattice (OPTIMIZATION always beats MEMO_SPEC_UTILITY & DXF-only SIM_CAD_BIM)."""
    pl = (prompt or "").lower()
    paths = [str(p).lower() for p in (file_paths or [])]
    exts = {os.path.splitext(p)[1] for p in paths}
    blob = pl + " " + " ".join(paths)

    if is_simple_io_instruction(prompt, file_paths=paths):
        return "SIMPLE_IO", ARCHETYPE_WORKFLOWS["SIMPLE_IO"]

    traits = classify_traits(prompt, file_paths=paths, has_mcp=has_mcp)
    has_quant = any(kw in blob for kw in _QUANT_OPT_KWS)
    has_pure_sim = bool(exts & {".ifc", ".fds", ".geo", ".msh", ".vtk", ".vtu", ".foam"}) or any(kw in blob for kw in _SIM_CAD_PURE_KWS)
    has_dxf_only = bool(exts & {".dxf", ".dwg"}) and not has_pure_sim

    # 1. SIM_CAD_BIM (pure CAD/BIM/CFD/mesh tasks; optimization tasks referencing .dxf stay QUANT_OPTIMIZATION)
    if (has_pure_sim and not has_quant) or (has_dxf_only and not has_quant):
        return "SIM_CAD_BIM", ARCHETYPE_WORKFLOWS["SIM_CAD_BIM"]

    # 2. AUDIT_REVIEW_VERIFY (EOR / peer review / estimate verification without optimization objective)
    audit_kws = (
        "eor review", "review corrections", "engineer's estimate", "engineers estimate",
        "estimate check", "supplemental review", "settlement verification", "compaction acceptance",
        "shoring design verification", "spillway check", "verify the submitted", "discrepanc",
        "peer review", "code audit", "plan check",
    )
    if any(kw in blob for kw in audit_kws) and not has_quant:
        return "AUDIT_REVIEW_VERIFY", ARCHETYPE_WORKFLOWS["AUDIT_REVIEW_VERIFY"]

    # 3. QUANT_OPTIMIZATION (dominant over MEMO_SPEC_UTILITY whenever optimization objective is present!)
    if has_quant:
        return "QUANT_OPTIMIZATION", ARCHETYPE_WORKFLOWS["QUANT_OPTIMIZATION"]

    # 4. MEMO_SPEC_UTILITY
    if has_mcp or any(kw in blob for kw in _MEMO_KWS):
        return "MEMO_SPEC_UTILITY", ARCHETYPE_WORKFLOWS["MEMO_SPEC_UTILITY"]

    # 5. SIMPLE_IO
    if not (exts & {".xlsx", ".xlsm", ".pdf", ".dxf", ".ifc", ".csv", ".py"}) and is_fast_light_task(prompt, has_mcp=False):
        return "SIMPLE_IO", ARCHETYPE_WORKFLOWS["SIMPLE_IO"]

    # 6. Default QUANT_OPTIMIZATION
    return "QUANT_OPTIMIZATION", ARCHETYPE_WORKFLOWS["QUANT_OPTIMIZATION"]


CARTOGRAPHER_PROBE_SCRIPT = r'''
import contextlib, csv, hashlib, io, json, os, re, shutil, sys, time, warnings

STAGE_DIR = "/tmp/ple_harness/stage"
EXTRACTED_DIR = "/tmp/ple_harness/extracted"
os.makedirs(STAGE_DIR, exist_ok=True)
os.makedirs(EXTRACTED_DIR, exist_ok=True)

CANDIDATE_PKGS = [
    "numpy", "scipy", "pandas", "openpyxl", "pymupdf", "pdfplumber", "pypdf",
    "ezdxf", "ifcopenshell", "pulp", "ortools", "cvxpy", "sympy", "matplotlib",
    "reportlab", "docx", "pptx", "shapely", "networkx", "PIL", "CoolProp", "trimesh"
]
CANDIDATE_BINS = [
    "libreoffice", "soffice", "pdftotext", "pdftoppm", "pdfimages", "gs",
    "gmsh", "ccx", "octave", "ngspice", "openmodelica", "energyplus", "rg"
]

def _silent_import_pymupdf():
    buf_out, buf_err = io.StringIO(), io.StringIO()
    with warnings.catch_warnings(), contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        warnings.simplefilter("ignore")
        try:
            import pymupdf
            return pymupdf
        except ImportError:
            import fitz
            return fitz

def sha256_file(fp):
    h = hashlib.sha256()
    with open(fp, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def probe_env():
    pkgs = []
    for p in CANDIDATE_PKGS:
        try:
            buf_out, buf_err = io.StringIO(), io.StringIO()
            with warnings.catch_warnings(), contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                warnings.simplefilter("ignore")
                __import__(p)
            pkgs.append(p)
        except Exception:
            pass
    bins = [b for b in CANDIDATE_BINS if shutil.which(b)]
    ram_mb = 2048
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    ram_mb = int(line.split()[1]) // 1024
                    break
    except Exception:
        pass
    disk_free_mb = 4096
    try:
        st = shutil.disk_usage("/tmp")
        disk_free_mb = int(st.free // (1024 * 1024))
    except Exception:
        pass
    return {
        "python_version": sys.version.split()[0],
        "python_packages": pkgs,
        "cli_binaries": bins,
        "cpu_count": os.cpu_count() or 2,
        "ram_mb": ram_mb,
        "disk_free_mb": disk_free_mb,
    }

_WORKDIR_IGNORE_DIRS = {
    "output", "outputs", "artifacts", "artifact", "tmp", "temp",
    "logs", "log", "lost+found", "__pycache__", "node_modules", ".git", ".venv", "venv",
}
_WORKDIR_TASK_MARKERS = {
    "task.md", "readme.md", "prompt.md", "instructions.md", "requirements.md",
    "task.txt", "project", "inputs", "data", "criteria", "specs", "drawings",
    "vendor", "schedules", "reference", "references",
}

_NON_TASK_ROOT_SUBDIRS = {
    "project", "inputs", "input", "data", "docs", "documents",
    "references", "reference", "standards", "codes", "output", "outputs", "submission",
}

def resolve_canonical_workdir(hint_workdir):
    def _has_task_marker(dpath):
        try:
            names = {e.lower() for e in os.listdir(dpath) if not e.startswith(".")}
            return bool(names & _WORKDIR_TASK_MARKERS)
        except Exception:
            return False

    def _maybe_descend(base, depth=0):
        cur = os.path.normpath(base)
        if depth >= 2 or not os.path.isdir(cur):
            return cur
        # Hard Task-Root Descent Stop: never descend once cur holds task.md/output/project/etc.
        if _has_task_marker(cur):
            return cur
        try:
            entries = [e for e in sorted(os.listdir(cur)) if not e.startswith(".")]
            vis_dirs = [
                e for e in entries
                if os.path.isdir(os.path.join(cur, e)) and e.lower() not in _WORKDIR_IGNORE_DIRS
            ]
            vis_files = [e for e in entries if os.path.isfile(os.path.join(cur, e))]
            # Never descend into a project/inputs/docs/output child directory
            candidate_dirs = [e for e in vis_dirs if e.lower() not in _NON_TASK_ROOT_SUBDIRS]
            marked_dirs = [e for e in candidate_dirs if _has_task_marker(os.path.join(cur, e))]
            if len(marked_dirs) == 1:
                return _maybe_descend(os.path.join(cur, marked_dirs[0]), depth + 1)
            if len(candidate_dirs) == 1 and not vis_files and len(vis_dirs) == 1:
                return _maybe_descend(os.path.join(cur, candidate_dirs[0]), depth + 1)
        except Exception:
            pass
        return cur

    if hint_workdir and os.path.isdir(hint_workdir):
        return _maybe_descend(hint_workdir)
    if os.path.isdir("/filesystem"):
        return _maybe_descend("/filesystem")
    return os.path.normpath(os.getcwd())

def extract_deliverable_contract(root, instruction_text, task_texts):
    combined = (instruction_text or "") + "\n" + "\n".join(task_texts)
    expected_paths = []
    output_dirs = []
    for m in re.finditer(r"([/A-Za-z0-9_.-]+/(?:output|submission|deliverables|results)[/A-Za-z0-9_.-]*)", combined):
        p = m.group(1).rstrip(".,;:)")
        if p.endswith("/") or "." not in os.path.basename(p):
            full_d = p if os.path.isabs(p) else os.path.normpath(os.path.join(root, p))
            if full_d not in output_dirs:
                output_dirs.append(full_d)
        else:
            full_p = p if os.path.isabs(p) else os.path.normpath(os.path.join(root, p))
            if full_p not in expected_paths:
                expected_paths.append(full_p)
    for m in re.finditer(r"`([A-Za-z0-9_./-]+\.(?:xlsx|xlsm|csv|json|md|pdf|docx|pptx|dxf|ifc|py|txt|yaml|yml|xml|html|zip|tar\.gz|tgz))`", combined):
        cand = m.group(1)
        if not any(cand.lower().startswith(x) for x in ("task.md", "readme", "input")):
            full_p = cand if os.path.isabs(cand) else os.path.normpath(os.path.join(root, cand))
            if full_p not in expected_paths:
                expected_paths.append(full_p)
    for default_sub in ("output", "submission", "deliverables", "results"):
        d = os.path.join(root, default_sub)
        if os.path.isdir(d) and d not in output_dirs:
            output_dirs.append(d)
    return {
        "canonical_workdir": root,
        "output_dirs": output_dirs,
        "expected_paths": expected_paths,
    }

def safe_slug(fp, root):
    rel = os.path.relpath(fp, root)
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", rel)[:120]

def _fast_dxf_scan(fp, max_texts=300):
    dxf_layers = {}
    dxf_texts = []
    cur_ent = ""
    cur_layer = "0"
    with open(fp, "r", encoding="utf-8", errors="replace") as fh:
        lines_read = 0
        while True:
            code_l = fh.readline()
            if not code_l:
                break
            val_l = fh.readline()
            if not val_l:
                break
            lines_read += 2
            code = code_l.strip()
            val = val_l.strip()
            if code == "0":
                cur_ent = val.upper()
                cur_layer = "0"
            elif code == "8" and val:
                cur_layer = val
                dxf_layers[cur_layer] = dxf_layers.get(cur_layer, 0) + 1
            elif code in ("1", "3") and cur_ent in ("TEXT", "MTEXT", "ATTRIB") and val:
                if len(dxf_texts) < max_texts:
                    dxf_texts.append({"layer": cur_layer, "type": cur_ent, "text": val[:240]})
            if lines_read >= 120000:
                break
    return dxf_layers, dxf_texts

def scan_and_extract(root, instruction_text, extract_budget_sec=15.0):
    t_start = time.monotonic()
    budget = min(30.0, max(3.0, float(extract_budget_sec or 15.0)))
    extract_deadline = t_start + budget
    files = []
    baseline_hashes = {}
    hidden_tabs = []
    anomalies = []
    extracted_index = {}
    task_texts = []
    total_bytes = 0
    skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv"}

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames) if d not in skip_dirs and not d.startswith(".ple_")]
        for fn in sorted(filenames):
            if fn.lower() in (".keep", ".gitkeep", ".ds_store"):
                continue
            fp = os.path.join(dirpath, fn)
            if os.path.islink(fp):
                continue
            try:
                sz = os.path.getsize(fp)
            except OSError:
                continue
            total_bytes += sz
            try:
                baseline_hashes[fp] = sha256_file(fp) if sz <= 32 * 1024 * 1024 else f"size:{sz}"
            except Exception:
                baseline_hashes[fp] = f"size:{sz}"

            ext = os.path.splitext(fn)[1].lower()
            low = fn.lower()
            meta = ""
            slug = safe_slug(fp, root)

            if low in ("task.md", "readme.md", "prompt.md", "requirements.md", "instructions.md", "task.txt"):
                try:
                    txt = open(fp, "r", encoding="utf-8", errors="replace").read()
                    task_texts.append(txt[:25000])
                    out_p = os.path.join(EXTRACTED_DIR, f"{slug}.txt")
                    open(out_p, "w", encoding="utf-8").write(txt)
                    extracted_index[fp] = out_p
                    meta = f"spec_doc lines={len(txt.splitlines())}"
                except Exception:
                    pass
            elif ext in (".xlsx", ".xlsm") and time.monotonic() <= extract_deadline:
                try:
                    import openpyxl
                    wb_v = openpyxl.load_workbook(fp, data_only=True, read_only=False)
                    wb_f = openpyxl.load_workbook(fp, data_only=False, read_only=False)
                    sheets = wb_v.sheetnames
                    hid = [s for s in sheets if wb_v[s].sheet_state != "visible"]
                    for h in hid:
                        hidden_tabs.append(f"{fp}::{h}({wb_v[h].sheet_state})")
                    meta = f"sheets={len(sheets)}" + (f" hidden={hid}" if hid else "")
                    sheet_dump = {}
                    err_tokens = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!")
                    err_hits = []
                    for sn in sheets:
                        ws_v = wb_v[sn]
                        ws_f = wb_f[sn]
                        max_r = ws_v.max_row or 0
                        max_c = min(ws_v.max_column or 0, 40)
                        rows_out = []
                        limit_r = max_r if max_r <= 250 else 50
                        for r_idx in range(1, limit_r + 1):
                            row_vals = []
                            for c_idx in range(1, max_c + 1):
                                v = ws_v.cell(r_idx, c_idx).value
                                fv = ws_f.cell(r_idx, c_idx).value
                                if isinstance(v, str) and any(t in v for t in err_tokens) and len(err_hits) < 3:
                                    err_hits.append(f"{sn}:{v}")
                                if isinstance(fv, str) and fv.startswith("="):
                                    row_vals.append(f"{v} [f:{fv}]")
                                else:
                                    row_vals.append("" if v is None else v)
                            if any(x != "" for x in row_vals):
                                rows_out.append(row_vals)
                        sheet_dump[sn] = {"state": ws_v.sheet_state, "total_rows": max_r, "extracted_rows": len(rows_out), "rows": rows_out}
                    if err_hits:
                        anomalies.append(f"Input workbook {fn} has cached formula errors: {err_hits}")
                    out_p = os.path.join(EXTRACTED_DIR, f"{slug}.json")
                    open(out_p, "w", encoding="utf-8").write(json.dumps(sheet_dump, default=str))
                    extracted_index[fp] = out_p
                    wb_v.close()
                    wb_f.close()
                except Exception as e:
                    meta = f"xlsx_err={type(e).__name__}"
            elif ext == ".csv":
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace", newline="") as fh:
                        rows = list(csv.reader(fh))
                    meta = f"csv_rows={len(rows)}"
                    out_p = os.path.join(EXTRACTED_DIR, f"{slug}.json")
                    open(out_p, "w", encoding="utf-8").write(json.dumps({"total_rows": len(rows), "header": rows[0] if rows else [], "rows": rows[:400]}))
                    extracted_index[fp] = out_p
                except Exception:
                    meta = "csv"
            elif ext == ".pdf" and time.monotonic() <= extract_deadline:
                try:
                    fitz = _silent_import_pymupdf()
                    doc = fitz.open(fp)
                    n_pages = len(doc)
                    toc = doc.get_toc()[:40]
                    is_large = (n_pages > 15 or sz > 2 * 1024 * 1024)
                    scan_pages = min(n_pages, 3) if is_large else n_pages
                    meta = f"pdf_pages={n_pages}" + (f" phase0a_sampled=1..{scan_pages}" if is_large else "")
                    out_p = os.path.join(EXTRACTED_DIR, f"{slug}.txt")
                    chunks = [f"PDF: {fp} | pages={n_pages} | toc={toc}\n"]
                    for pno in range(scan_pages):
                        if time.monotonic() > extract_deadline:
                            break
                        chunks.append(f"--- PAGE {pno + 1}/{n_pages} ---\n" + doc[pno].get_text("text"))
                    if scan_pages < n_pages:
                        chunks.append(f"[PHASE-0B LAZY: remaining pages {scan_pages+1}..{n_pages} available via read_file(page_start, page_end)]")
                    open(out_p, "w", encoding="utf-8").write("\n".join(chunks))
                    extracted_index[fp] = out_p
                    doc.close()
                except Exception:
                    meta = "pdf"
            elif ext == ".dxf" and time.monotonic() <= extract_deadline:
                dxf_layers = {}
                dxf_blocks = []
                dxf_texts = []
                dxf_parser = "stdlib"
                if sz <= 2 * 1024 * 1024:
                    try:
                        import ezdxf
                        doc = ezdxf.readfile(fp)
                        msp = doc.modelspace()
                        for e in msp:
                            lyr = getattr(e.dxf, "layer", "0")
                            dxf_layers[lyr] = dxf_layers.get(lyr, 0) + 1
                            et = e.dxftype()
                            if et in ("TEXT", "MTEXT", "ATTRIB") and len(dxf_texts) < 300:
                                tval = getattr(e.dxf, "text", None) or (e.plain_text() if hasattr(e, "plain_text") else "")
                                tval = str(tval or "").strip()
                                if tval:
                                    dxf_texts.append({"layer": lyr, "type": et, "text": tval[:240]})
                        dxf_blocks = [b.name for b in doc.blocks][:100]
                        dxf_parser = "ezdxf"
                    except Exception:
                        dxf_layers, dxf_texts = _fast_dxf_scan(fp)
                else:
                    dxf_layers, dxf_texts = _fast_dxf_scan(fp)
                meta = f"dxf_layers={len(dxf_layers)} entities={sum(dxf_layers.values())} texts={len(dxf_texts)} parser={dxf_parser}"
                out_p = os.path.join(EXTRACTED_DIR, f"{slug}.json")
                open(out_p, "w", encoding="utf-8").write(json.dumps({
                    "parser": dxf_parser,
                    "layers": dxf_layers,
                    "blocks": dxf_blocks,
                    "texts": dxf_texts,
                }))
                extracted_index[fp] = out_p
            elif ext == ".ifc":
                meta = "ifc_bim"

            if any(k in low for k in ("rev", "addendum", "rfi", "supersede", "amended", "errata", "bulletin")):
                anomalies.append(f"Revision/Addendum candidate: {fp} — verify precedence over base spec.")

            files.append({"path": fp, "size": sz, "ext": ext, "meta": meta})

    env_caps = probe_env()
    contract = extract_deliverable_contract(root, instruction_text, task_texts)

    b_lines = [
        "# TURN-0 PRE-FLIGHT BRIEFING (ZERO LLM TOKENS SPENT)",
        f"- **canonical_workdir:** `{root}`",
        f"- **Files:** {len(files)} ({total_bytes / (1024*1024):.2f} MiB) | **Phase-0A Elapsed:** {time.monotonic() - t_start:.2f}s",
        f"- **Python:** {env_caps['python_version']} | **Packages:** {', '.join(env_caps['python_packages']) or 'stdlib'}",
        f"- **CLIs:** {', '.join(env_caps['cli_binaries']) or 'none'} | **Resources:** {env_caps['cpu_count']} CPUs, {env_caps['ram_mb']} MB RAM",
        f"- **Auto-Detected Output Dirs:** {contract['output_dirs']}",
        f"- **Auto-Detected Deliverable Paths:** {contract['expected_paths'][:20]}",
        f"- **Pre-Extracted Spec Pack:** `{EXTRACTED_DIR}` ({len(extracted_index)} files ALREADY parsed — DO NOT re-parse raw PDFs/XLSX with custom inspect scripts!)",
    ]
    if hidden_tabs:
        b_lines.append(f"- **HIDDEN EXCEL TABS:** {hidden_tabs}")
    if anomalies:
        b_lines.append("## Input Integrity / Addendum Alerts")
        for a in anomalies[:10]:
            b_lines.append(f"- {a}")
    b_lines.append("## Pre-Extracted File Map (Source -> Cached Extraction)")
    for src, dst in list(extracted_index.items())[:45]:
        b_lines.append(f"- `{src}` -> `{dst}`")
    if task_texts:
        b_lines.append("## Verbatim task.md / Spec Excerpt")
        b_lines.append(task_texts[0][:4500])
    briefing = "\n".join(b_lines)[:12000]

    manifest_out = {
        "canonical_workdir": root,
        "files": files,
        "baseline_hashes": baseline_hashes,
        "hidden_excel_tabs": hidden_tabs,
        "integrity_anomalies": anomalies,
        "deliverable_contract": contract,
        "extracted_index": extracted_index,
        "turn0_briefing": briefing,
        "total_bytes": total_bytes,
        "env_caps": env_caps,
    }
    open(os.path.join(STAGE_DIR, "workspace_manifest.json"), "w", encoding="utf-8").write(json.dumps(manifest_out, indent=2))
    open(os.path.join(STAGE_DIR, "initial_inputs.json"), "w", encoding="utf-8").write(
        json.dumps({"canonical_workdir": root, "baseline_hashes": baseline_hashes, "input_paths": sorted(baseline_hashes.keys())}, indent=2)
    )
    open(os.path.join(STAGE_DIR, "env_capabilities.json"), "w", encoding="utf-8").write(json.dumps(env_caps, indent=2))
    open(os.path.join(STAGE_DIR, "deliverable_contract.json"), "w", encoding="utf-8").write(json.dumps(contract, indent=2))
    open(os.path.join(STAGE_DIR, "turn0_briefing.md"), "w", encoding="utf-8").write(briefing)
    return manifest_out

_args_file = None
_out_file = None
_pos_args = []
_i = 1
while _i < len(sys.argv):
    if sys.argv[_i] == "--args-file" and _i + 1 < len(sys.argv):
        _args_file = sys.argv[_i + 1]
        _i += 2
    elif sys.argv[_i] == "--out-file" and _i + 1 < len(sys.argv):
        _out_file = sys.argv[_i + 1]
        _i += 2
    else:
        _pos_args.append(sys.argv[_i])
        _i += 1
if _args_file:
    with open(_args_file, "r", encoding="utf-8") as _af:
        args = json.load(_af)
elif _pos_args and os.path.isfile(_pos_args[0]):
    with open(_pos_args[0], "r", encoding="utf-8") as _af:
        args = json.load(_af)
else:
    args = json.loads(_pos_args[0]) if _pos_args else {}
root = resolve_canonical_workdir(args.get("workdir_hint", ""))
_manifest = scan_and_extract(root, args.get("instruction", ""), extract_budget_sec=float(args.get("extract_budget_sec", 15.0)))
_payload_txt = json.dumps(_manifest)
if _out_file:
    os.makedirs(os.path.dirname(os.path.abspath(_out_file)), exist_ok=True)
    with open(_out_file, "w", encoding="utf-8") as _of:
        _of.write(_payload_txt)
    print(json.dumps({"ok": True, "out_file": _out_file, "canonical_workdir": root, "file_count": len(_manifest.get("files") or [])}))
else:
    print(_payload_txt)
'''


DEEP_EXTRACT_SCRIPT = r'''
import contextlib, csv, io, json, os, sys, warnings

def extract(path, page_start=1, page_end=25, row_start=1, row_end=150, sheet_name="", max_chars=24000):
    if not os.path.exists(path):
        return {"error": f"File not found: {path}", "complete": False}
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        text_chunks = []
        total_pages = 0
        try:
            with warnings.catch_warnings(), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                warnings.simplefilter("ignore")
                try:
                    import pymupdf as fitz
                except ImportError:
                    import fitz
            doc = fitz.open(path)
            total_pages = len(doc)
            s = max(1, page_start)
            e = min(total_pages, page_end)
            for pno in range(s - 1, e):
                text_chunks.append(f"--- PAGE {pno + 1}/{total_pages} ---\n" + doc[pno].get_text("text"))
            doc.close()
        except Exception:
            import pypdf
            reader = pypdf.PdfReader(path)
            total_pages = len(reader.pages)
            s = max(1, page_start)
            e = min(total_pages, page_end)
            for pno in range(s - 1, e):
                text_chunks.append(f"--- PAGE {pno + 1}/{total_pages} ---\n" + (reader.pages[pno].extract_text() or ""))
        joined = "\n".join(text_chunks)
        return {
            "path": path, "format": "pdf", "total_pages": total_pages,
            "page_start": s, "page_end": e, "has_more": e < total_pages,
            "next_page_start": e + 1 if e < total_pages else None,
            "complete": (e >= total_pages) and (len(joined) <= max_chars),
            "content": joined[:max_chars],
        }

    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb_val = openpyxl.load_workbook(path, data_only=True)
        wb_frm = openpyxl.load_workbook(path, data_only=False)
        sheets = wb_val.sheetnames
        target_sheets = [sheet_name] if (sheet_name and sheet_name in sheets) else sheets
        out_lines = [f"WORKBOOK: {path} | sheets={sheets}"]
        has_more = False
        for sn in target_sheets:
            ws_v = wb_val[sn]
            ws_f = wb_frm[sn]
            max_r = ws_v.max_row or 0
            out_lines.append(f"\n=== SHEET: {sn} (state={ws_v.sheet_state}, total_rows={max_r}) ===")
            s_r = max(1, row_start)
            e_r = min(max_r, row_end)
            if e_r < max_r:
                has_more = True
            for r_idx in range(s_r, e_r + 1):
                vals = []
                for c_idx in range(1, min((ws_v.max_column or 0) + 1, 40)):
                    v = ws_v.cell(r_idx, c_idx).value
                    f = ws_f.cell(r_idx, c_idx).value
                    vals.append(f"{v} [f:{f}]" if isinstance(f, str) and f.startswith("=") else ("" if v is None else str(v)))
                if any(vals):
                    out_lines.append(f"R{r_idx}: " + " | ".join(vals))
        wb_val.close()
        wb_frm.close()
        joined = "\n".join(out_lines)
        return {
            "path": path, "format": "xlsx", "sheets": sheets,
            "row_start": row_start, "row_end": row_end, "has_more": has_more,
            "next_row_start": row_end + 1 if has_more else None,
            "complete": (not has_more) and (len(joined) <= max_chars),
            "content": joined[:max_chars],
        }

    if ext == ".csv":
        with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
            rows = list(csv.reader(fh))
        total_rows = len(rows)
        s_r = max(1, row_start)
        e_r = min(total_rows, row_end)
        lines = [f"CSV: {path} (total_rows={total_rows})"] + [f"R{i+1}: " + " | ".join(rows[i]) for i in range(s_r - 1, e_r)]
        joined = "\n".join(lines)
        return {
            "path": path, "format": "csv", "total_rows": total_rows,
            "has_more": e_r < total_rows, "next_row_start": e_r + 1 if e_r < total_rows else None,
            "complete": (e_r >= total_rows) and (len(joined) <= max_chars),
            "content": joined[:max_chars],
        }

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    s_r = max(1, row_start)
    e_r = min(len(lines), row_end if row_end > 150 else max(row_end, 400))
    joined = "\n".join(f"{i+1}: {lines[i]}" for i in range(s_r - 1, e_r))
    return {
        "path": path, "format": ext.lstrip(".") or "txt", "total_lines": len(lines),
        "has_more": e_r < len(lines), "next_row_start": e_r + 1 if e_r < len(lines) else None,
        "complete": (e_r >= len(lines)) and (len(joined) <= max_chars),
        "content": joined[:max_chars],
    }

if len(sys.argv) >= 3 and sys.argv[1] == "--args-file":
    with open(sys.argv[2], "r", encoding="utf-8") as _af:
        args = json.load(_af)
elif len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
    with open(sys.argv[1], "r", encoding="utf-8") as _af:
        args = json.load(_af)
else:
    args = json.loads(sys.argv[1])
print(json.dumps(extract(**args)))
'''


SEARCH_CORPUS_SCRIPT = r'''
import json, os, re, sys

def search_corpus(root, query, regex=False, max_hits=60):
    pat = re.compile(query if regex else re.escape(query), re.IGNORECASE)
    hits = []
    search_roots = [d for d in ("/tmp/ple_harness/extracted", root) if d and os.path.isdir(d)]
    seen = set()
    for sr in search_roots:
        for dirpath, dirnames, filenames in os.walk(sr):
            dirnames[:] = [d for d in sorted(dirnames) if d not in {".git", "__pycache__", "node_modules", ".venv", "venv"}]
            for fn in sorted(filenames):
                if len(hits) >= max_hits:
                    break
                fp = os.path.join(dirpath, fn)
                if fp in seen:
                    continue
                seen.add(fp)
                ext = os.path.splitext(fn)[1].lower()
                if ext not in (".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".py", ".xml", ".html", ".dxf", ".ifc"):
                    continue
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as fh:
                        for lno, line in enumerate(fh, 1):
                            if pat.search(line):
                                hits.append({"path": fp, "location": f"L{lno}", "snippet": line.strip()[:220]})
                                if len(hits) >= max_hits:
                                    break
                except Exception:
                    continue
    return {"query": query, "hits": hits, "count": len(hits)}

if len(sys.argv) >= 3 and sys.argv[1] == "--args-file":
    with open(sys.argv[2], "r", encoding="utf-8") as _af:
        args = json.load(_af)
elif len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
    with open(sys.argv[1], "r", encoding="utf-8") as _af:
        args = json.load(_af)
else:
    args = json.loads(sys.argv[1])
print(json.dumps(search_corpus(**args)))
'''


_DELIVERABLE_EXTS = (
    ".xlsx", ".xlsm", ".csv", ".json", ".yaml", ".yml", ".md", ".txt",
    ".pdf", ".docx", ".pptx", ".ifc", ".dxf", ".py", ".html", ".xml",
    ".zip", ".tar.gz", ".tgz",
)
_DELIV_PATH_RE = re.compile(
    r"(?:`([^`\n]+)`|"
    r"(?:save|write|output|deliver|create|export|generate|put|place)\s+(?:to|at|in|as)?\s*['\"]?([A-Za-z0-9_./\\-]+\.(?:xlsx|xlsm|csv|json|yaml|yml|md|txt|pdf|docx|pptx|ifc|dxf|py|html|xml|zip|tar\.gz|tgz))['\"]?|"
    r"\b((?:/[A-Za-z0-9_.-]+)+/(?:submission|deliverables?|output|files)/[A-Za-z0-9_./-]*)|"
    r"\b((?:submission|deliverables?|output)/[A-Za-z0-9_./-]+\.(?:xlsx|xlsm|csv|json|yaml|yml|md|txt|pdf|docx|pptx|ifc|dxf|py|html|xml|zip|tar\.gz|tgz))\b|"
    r"\b([A-Za-z0-9_.-]+\.(?:xlsx|xlsm|csv|json|yaml|yml|pdf|docx|pptx|ifc|dxf|zip|tar\.gz|tgz))\b)",
    re.IGNORECASE,
)


def extract_deliverable_paths(
    instruction: str,
    canonical_workdir: str = "",
    session_workdir: str = "",
) -> tuple[list[str], list[str]]:
    """U1: Extract explicit deliverable paths and contracted directories from instruction/task text."""
    base = os.path.normpath(canonical_workdir or session_workdir or os.getcwd())
    found: list[str] = []
    seen: set[str] = set()
    for m in _DELIV_PATH_RE.finditer(instruction or ""):
        cand = next((g for g in m.groups() if g), "").strip().strip("'\".,;:)(")
        if not cand or " " in cand or cand.startswith(("http://", "https://", "mailto:")):
            continue
        low = cand.lower()
        if not (low.endswith(_DELIVERABLE_EXTS) or any(d in low for d in ("/submission", "/deliverable", "submission/", "deliverables/"))):
            continue
        if low.startswith("/tmp/") or low.endswith(("task.md", "readme.md")):
            continue
        resolved = os.path.normpath(cand if os.path.isabs(cand) else os.path.join(base, cand))
        if resolved not in seen:
            seen.add(resolved)
            found.append(resolved)

    contract_dirs: list[str] = []
    dir_seen: set[str] = set()
    for p in found:
        d = p if not os.path.splitext(p)[1] else os.path.dirname(p)
        d = os.path.normpath(d)
        if d and d not in dir_seen:
            dir_seen.add(d)
            contract_dirs.append(d)
    if not contract_dirs:
        contract_dirs.append(base)
    return found, contract_dirs


def snapshot_initial_manifest(roots: list[str], max_files: int = 2000) -> dict[str, dict[str, Any]]:
    """U1: Snapshot initial (path -> {size, mtime}) across session.workdir and canonical_workdir."""
    manifest: dict[str, dict[str, Any]] = {}
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in sorted(dirnames) if d not in (".git", "__pycache__", ".venv", "node_modules")]
            for fn in sorted(filenames):
                if fn.lower() in (".keep", ".gitkeep", ".ds_store"):
                    continue
                if len(manifest) >= max_files:
                    return manifest
                fp = os.path.normpath(os.path.join(dirpath, fn))
                if fp in manifest or os.path.islink(fp):
                    continue
                try:
                    st = os.stat(fp)
                    manifest[fp] = {"size": int(st.st_size), "mtime": round(float(st.st_mtime), 3)}
                except OSError:
                    continue
    return manifest


def fingerprint_template_schemas(file_paths: list[str], max_files: int = 12) -> dict[str, Any]:
    """U1: Extract structural fingerprints (sheets, hidden tabs, headers, formulas) for existing templates."""
    import csv as _csv
    import xml.etree.ElementTree as _ET
    import zipfile as _zf

    schemas: dict[str, Any] = {}
    for fp in file_paths[:max_files]:
        if not fp or not os.path.isfile(fp):
            continue
        low = fp.lower()
        try:
            if low.endswith((".xlsx", ".xlsm")):
                sheets: list[str] = []
                hidden: list[str] = []
                headers: dict[str, list[str]] = {}
                formula_count = 0
                try:
                    import openpyxl  # type: ignore
                    wb = openpyxl.load_workbook(fp, data_only=False)
                    for ws in wb.worksheets:
                        sheets.append(ws.title)
                        if getattr(ws, "sheet_state", "visible") != "visible":
                            hidden.append(ws.title)
                        row1 = [str(c.value).strip() for c in next(ws.iter_rows(min_row=1, max_row=1), []) if c.value is not None]
                        headers[ws.title] = row1[:25]
                        for row in ws.iter_rows(max_row=60, values_only=True):
                            for v in row:
                                if isinstance(v, str) and v.startswith("="):
                                    formula_count += 1
                    wb.close()
                except Exception:
                    if _zf.is_zipfile(fp):
                        with _zf.ZipFile(fp, "r") as z:
                            if "xl/workbook.xml" in z.namelist():
                                root = _ET.fromstring(z.read("xl/workbook.xml"))
                                for el in root.iter():
                                    if el.tag.endswith("sheet"):
                                        nm = el.attrib.get("name", "")
                                        if nm:
                                            sheets.append(nm)
                                        if el.attrib.get("state", "visible") != "visible":
                                            hidden.append(nm)
                            for name in z.namelist():
                                if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                                    formula_count += z.read(name).decode("utf-8", errors="replace").count("<f")
                schemas[fp] = {
                    "type": "xlsx",
                    "sheets": sheets,
                    "hidden_tabs": hidden,
                    "headers": headers,
                    "formula_cells_sampled": formula_count,
                }
            elif low.endswith(".csv"):
                with open(fp, "r", encoding="utf-8", errors="replace", newline="") as fh:
                    rows = list(_csv.reader(fh))
                schemas[fp] = {
                    "type": "csv",
                    "headers": rows[0][:30] if rows else [],
                    "row_count": max(0, len(rows) - 1),
                    "sample_rows": rows[1:6],
                }
            elif low.endswith(".json"):
                obj = json.loads(open(fp, "r", encoding="utf-8", errors="replace").read())
                schemas[fp] = {
                    "type": "json",
                    "top_keys": list(obj.keys())[:30] if isinstance(obj, dict) else f"list[{len(obj)}]",
                }
        except Exception:
            continue
    return schemas


def build_deep_tabular_preview(file_paths: list[str], max_chars: int = 12_000) -> str:
    """U4: Zero-LLM preview of .xlsx/.csv sheets, headers, and first 5 rows (bounded <=12KB)."""
    import csv as _csv

    chunks: list[str] = []
    for fp in file_paths:
        if not fp or not os.path.isfile(fp):
            continue
        low = fp.lower()
        try:
            if low.endswith(".csv"):
                with open(fp, "r", encoding="utf-8", errors="replace", newline="") as fh:
                    rows = list(_csv.reader(fh))
                chunks.append(f"[CSV] {fp} (rows={max(0, len(rows) - 1)})")
                for r in rows[:6]:
                    chunks.append("  " + " | ".join(str(x)[:40] for x in r[:16]))
            elif low.endswith((".xlsx", ".xlsm")):
                try:
                    import openpyxl  # type: ignore
                    wb = openpyxl.load_workbook(fp, read_only=True, data_only=True)
                    chunks.append(f"[XLSX] {fp} sheets={wb.sheetnames}")
                    for name in wb.sheetnames[:6]:
                        ws = wb[name]
                        chunks.append(f"  Sheet '{name}' (rows~{ws.max_row}):")
                        for i, row in enumerate(ws.iter_rows(max_row=6, values_only=True)):
                            if any(v is not None for v in row):
                                chunks.append(f"    r{i+1}: " + " | ".join(str(v)[:32] if v is not None else "" for v in row[:14]))
                    wb.close()
                except Exception:
                    pass
        except Exception:
            continue
        if sum(len(c) + 1 for c in chunks) >= max_chars:
            break
    return "\n".join(chunks)[:max_chars]


def parse_cartographer_output(
    raw_json: str,
    prompt: str,
    has_mcp: bool,
    agent_timeout_sec: float | None = None,
    fallback_workdir: str = "",
) -> WorkspaceManifest:
    from harness.session_io import safe_parse_json_stdout
    try:
        data = safe_parse_json_stdout(raw_json)
        if not isinstance(data, dict):
            raise ValueError("cartographer output is not a JSON object")
    except Exception:
        fb_wd = fallback_workdir or "/filesystem"
        discs = detect_disciplines(prompt, [])
        req_p, c_d = extract_deliverable_paths(prompt, canonical_workdir=fb_wd)
        arch, rec_wf = classify_archetype(prompt=prompt, file_paths=req_p, has_mcp=has_mcp)
        traits = classify_traits(prompt=prompt, file_paths=req_p, has_mcp=has_mcp)
        fb_tier = classify_tier(
            prompt=prompt,
            file_count=len(req_p),
            has_mcp=has_mcp,
            disciplines=discs,
            file_paths=req_p,
            agent_timeout_sec=agent_timeout_sec,
        )
        return WorkspaceManifest(
            canonical_workdir=fb_wd,
            disciplines=discs,
            tier=fb_tier,
            archetype=arch,
            traits=traits,
            has_cad_bim=("CAD_BIM" in traits),
            is_quant_opt=("OPTIMIZATION" in traits),
            recommended_workflow=rec_wf,
            required_deliverable_paths=req_p,
            contract_dirs=c_d,
            deliverable_contract={"canonical_workdir": fb_wd, "output_dirs": c_d, "expected_paths": req_p},
        )

    files = data.get("files") or []
    paths = [str(f.get("path", "")) for f in files]
    total_bytes = int(data.get("total_bytes") or 0)
    disciplines = detect_disciplines(prompt, paths)
    tier = classify_tier(
        prompt=prompt,
        file_count=len(files),
        has_mcp=has_mcp,
        disciplines=disciplines,
        total_bytes=total_bytes,
        file_paths=paths,
        agent_timeout_sec=agent_timeout_sec,
    )
    ec_raw = data.get("env_caps") or {}
    env_caps = EnvironmentCapabilities(
        python_version=str(ec_raw.get("python_version") or ""),
        python_packages=list(ec_raw.get("python_packages") or []),
        cli_binaries=list(ec_raw.get("cli_binaries") or []),
        cpu_count=int(ec_raw.get("cpu_count") or 2),
        ram_mb=int(ec_raw.get("ram_mb") or 2048),
        disk_free_mb=int(ec_raw.get("disk_free_mb") or 4096),
    )
    archetype, rec_wf = classify_archetype(prompt=prompt, file_paths=paths, has_mcp=has_mcp)
    traits = classify_traits(prompt=prompt, file_paths=paths, has_mcp=has_mcp)
    canon_wd = str(data.get("canonical_workdir") or fallback_workdir or "/filesystem")
    req_paths, c_dirs = extract_deliverable_paths(prompt, canonical_workdir=canon_wd)
    for ep in list((data.get("deliverable_contract") or {}).get("expected_paths") or []):
        ep_norm = os.path.normpath(ep if os.path.isabs(ep) else os.path.join(canon_wd, ep))
        if ep_norm not in req_paths:
            req_paths.append(ep_norm)
            d_ep = os.path.dirname(ep_norm) if os.path.splitext(ep_norm)[1] else ep_norm
            if d_ep and d_ep not in c_dirs:
                c_dirs.append(d_ep)
    init_manifest = {
        str(f.get("path")): {"size": int(f.get("size") or 0), "mtime": f.get("mtime")}
        for f in files
        if f.get("path")
    }
    return WorkspaceManifest(
        canonical_workdir=canon_wd,
        files=files,
        baseline_hashes=dict(data.get("baseline_hashes") or {}),
        hidden_excel_tabs=list(data.get("hidden_excel_tabs") or []),
        disciplines=disciplines,
        tier=tier,
        env_caps=env_caps,
        integrity_anomalies=list(data.get("integrity_anomalies") or []),
        deliverable_contract=dict(data.get("deliverable_contract") or {}),
        turn0_briefing=str(data.get("turn0_briefing") or ""),
        extracted_index=dict(data.get("extracted_index") or {}),
        total_bytes=total_bytes,
        archetype=archetype,
        traits=traits,
        has_cad_bim=("CAD_BIM" in traits),
        is_quant_opt=("OPTIMIZATION" in traits),
        recommended_workflow=rec_wf,
        initial_file_manifest=init_manifest,
        required_deliverable_paths=req_paths,
        contract_dirs=c_dirs,
        template_schemas=dict(data.get("template_schemas") or {}),
        tabular_preview=str(data.get("tabular_preview") or ""),
    )


def find_canonical_workdir_local(hint_workdir: str = "", filesystem_root: str = "/filesystem") -> str:
    """Resolve canonical workdir dynamically, descending task-slug folders even when output/lost+found exist."""
    _ignore_dirs = {
        "output", "outputs", "artifacts", "artifact", "tmp", "temp",
        "logs", "log", "lost+found", "__pycache__", "node_modules", ".git", ".venv", "venv",
    }
    _task_markers = {
        "task.md", "readme.md", "prompt.md", "instructions.md", "requirements.md",
        "task.txt", "project", "inputs", "data", "criteria", "specs", "drawings",
        "vendor", "schedules", "reference", "references",
    }

    def _has_task_marker(dpath: str) -> bool:
        try:
            names = {e.lower() for e in os.listdir(dpath) if not e.startswith(".")}
            return bool(names & _task_markers)
        except Exception:
            return False

    def _maybe_descend(base: str, depth: int = 0) -> str:
        cur = os.path.normpath(base)
        if depth >= 2 or not os.path.isdir(cur):
            return cur
        if _has_task_marker(cur):
            return cur
        try:
            entries = [e for e in sorted(os.listdir(cur)) if not e.startswith(".")]
            vis_dirs = [
                e for e in entries
                if os.path.isdir(os.path.join(cur, e)) and e.lower() not in _ignore_dirs
            ]
            vis_files = [e for e in entries if os.path.isfile(os.path.join(cur, e))]
            marked_dirs = [e for e in vis_dirs if _has_task_marker(os.path.join(cur, e))]
            if len(marked_dirs) == 1:
                return _maybe_descend(os.path.join(cur, marked_dirs[0]), depth + 1)
            if len(vis_dirs) == 1 and not vis_files:
                return _maybe_descend(os.path.join(cur, vis_dirs[0]), depth + 1)
        except Exception:
            pass
        return cur

    if hint_workdir and os.path.isdir(hint_workdir):
        return _maybe_descend(hint_workdir)
    if filesystem_root and os.path.isdir(filesystem_root):
        return _maybe_descend(filesystem_root)
    return os.path.normpath(os.getcwd())


async def run_turn0_preflight(
    io: Any,
    canonical_workdir: str,
    instruction: str,
    has_mcp: bool = False,
    agent_timeout_sec: float | None = None,
    extract_budget_sec: float = 15.0,
) -> WorkspaceManifest:
    """Execute Turn-0 deterministic pre-flight script in canonical_workdir before LLM call #1."""
    from harness.config import HARNESS_SCRIPTS_DIR, HARNESS_STAGE_DIR

    eff_wd = canonical_workdir or "/filesystem"
    payload = {
        "workdir_hint": eff_wd,
        "instruction": instruction or "",
        "extract_budget_sec": float(extract_budget_sec),
    }
    args_file = f"{HARNESS_STAGE_DIR}/turn0_args.json"
    out_file = f"{HARNESS_STAGE_DIR}/turn0_manifest.json"
    await io.write_text(args_file, json.dumps(payload))
    cmd = f"python3 {HARNESS_SCRIPTS_DIR}/cartographer.py --args-file {args_file} --out-file {out_file}"
    res = await io.exec_cmd(cmd, timeout=90, cwd=canonical_workdir or None)
    raw = ""
    if res.get("returncode", res.get("exit_code", 1)) == 0:
        try:
            raw_b = await io.read_bytes(out_file)
            raw = raw_b.decode("utf-8", errors="replace").strip()
        except Exception:
            raw = ""
        if not raw:
            raw = res.get("output") or res.get("stdout") or ""
    if res.get("returncode", res.get("exit_code", 1)) == 0 and raw:
        manifest = parse_cartographer_output(
            raw,
            prompt=instruction,
            has_mcp=has_mcp,
            agent_timeout_sec=agent_timeout_sec,
            fallback_workdir=eff_wd,
        )
    else:
        req_paths, c_dirs = extract_deliverable_paths(
            instruction=instruction or "",
            canonical_workdir=eff_wd,
        )
        arch, wf = classify_archetype(prompt=instruction, file_paths=[], has_mcp=has_mcp)
        traits = classify_traits(prompt=instruction, file_paths=[], has_mcp=has_mcp)
        manifest = WorkspaceManifest(
            canonical_workdir=eff_wd,
            tier=TaskTier.STANDARD,
            archetype=arch,
            traits=traits,
            has_cad_bim=("CAD_BIM" in traits),
            is_quant_opt=("OPTIMIZATION" in traits),
            recommended_workflow=wf,
            required_deliverable_paths=req_paths,
            contract_dirs=c_dirs,
            deliverable_contract={
                "canonical_workdir": eff_wd,
                "output_dirs": c_dirs,
                "expected_paths": req_paths,
            },
        )
    try:
        dossier = {
            "required_deliverable_paths": manifest.required_deliverable_paths,
            "contract_dirs": manifest.contract_dirs,
            "canonical_workdir": manifest.canonical_workdir,
            "tier": manifest.tier.value,
            "disciplines": manifest.disciplines,
            "archetype": manifest.archetype,
            "traits": manifest.traits,
            "recommended_workflow": manifest.recommended_workflow,
            "file_count": len(manifest.files),
            "expected_deliverables": manifest.required_deliverable_paths or (manifest.deliverable_contract.get("expected_paths") or []),
            "template_schemas": manifest.template_schemas,
        }
        await io.write_text("/tmp/ple_harness/stage/workspace_dossier.json", json.dumps(dossier, indent=2, default=str))
        if manifest.template_schemas:
            await io.write_text("/tmp/ple_harness/stage/template_schemas.json", json.dumps(manifest.template_schemas, indent=2, default=str))
    except Exception:
        pass
    return manifest


_HEAVY_HINT_KWS = (
    "xlsx", "xlsm", "pdf", "dxf", "ifc", "dwg", "openfoam", "cfd", "optimize",
    "optimization", "minimize", "schedule", "nec", "nfpa", "ashrae", "aisc",
    "aci", "asce", "iec", "bs 7671", "eor", "witness test", "division 26",
    "spillway", "footing", "shoring", "diaphragm", "conveyance", "cable",
    "transformer", "breaker", "chiller", "report", "specification", "memo",
)


def is_fast_light_task(
    prompt: str,
    has_mcp: bool = False,
    agent_timeout_sec: float | None = None,
) -> bool:
    """Zero-LLM pre-triage: True only for trivial/smoke single-file tasks so they run in <=8 RPCs."""
    if has_mcp:
        return False
    if agent_timeout_sec is not None and agent_timeout_sec >= 3600:
        return False
    pl = (prompt or "").strip().lower()
    if not pl or len(pl) > 900:
        return False
    if any(kw in pl for kw in _HEAVY_HINT_KWS):
        return False
    return True


def is_fast_light_mcp_task(
    prompt: str,
    has_mcp: bool = False,
    agent_timeout_sec: float | None = None,
) -> bool:
    """Zero-LLM pre-triage: True for short, simple MCP tasks (e.g. kit check mcp) so they finish in <=10 RPCs."""
    if not has_mcp:
        return False
    if agent_timeout_sec is not None and agent_timeout_sec >= 3600:
        return False
    pl = (prompt or "").strip().lower()
    if not pl or len(pl) >= 1200:
        return False
    if any(kw in pl for kw in _HEAVY_HINT_KWS):
        return False
    return True


async def run_light_preflight(
    io: Any,
    canonical_workdir: str,
    instruction: str,
    has_mcp: bool = False,
) -> WorkspaceManifest:
    """Single-RPC Turn-0 pre-flight for trivial LIGHT / LIGHT_MCP tasks (no helper script uploads)."""
    wd = canonical_workdir or "/filesystem"
    probe = (
        "import hashlib, json, os\n"
        f"wd = {wd!r}\n"
        "wd = wd if os.path.isdir(wd) else os.getcwd()\n"
        "files, hashes = [], {}\n"
        "for fn in sorted(os.listdir(wd))[:80]:\n"
        "    fp = os.path.join(wd, fn)\n"
        "    if os.path.isfile(fp) and not os.path.islink(fp):\n"
        "        sz = os.path.getsize(fp)\n"
        "        with open(fp, 'rb') as fh:\n"
        "            h = hashlib.sha256(fh.read()).hexdigest() if sz <= 2*1024*1024 else f'size:{sz}'\n"
        "        files.append({'path': fp, 'size': sz})\n"
        "        hashes[fp] = h\n"
        "print(json.dumps({'canonical_workdir': wd, 'files': files, 'baseline_hashes': hashes}))\n"
    )
    res = await io.exec_cmd(f"python3 -c {shlex.quote(probe)}", timeout=20, cwd=wd)
    raw = res.get("output") or res.get("stdout") or ""
    files: list[dict[str, Any]] = []
    baseline_hashes: dict[str, str] = {}
    resolved_wd = wd
    try:
        from harness.session_io import safe_parse_json_stdout
        data = safe_parse_json_stdout(raw)
        if isinstance(data, dict):
            resolved_wd = str(data.get("canonical_workdir") or wd)
            files = list(data.get("files") or [])
            baseline_hashes = dict(data.get("baseline_hashes") or {})
    except Exception:
        pass

    paths = [str(f.get("path", "")) for f in files]
    exts = {os.path.splitext(x)[1].lower() for x in paths}
    if len(files) >= 6 or bool(exts & {".xlsx", ".xlsm", ".pdf", ".dxf", ".ifc", ".csv", ".fds"}):
        return await run_turn0_preflight(io, resolved_wd, instruction, has_mcp=has_mcp)

    mode_label = "LIGHT_MCP FAST PATH" if has_mcp else "LIGHT FAST PATH"
    briefing = (
        f"WORKSPACE ({mode_label}): canonical_workdir={resolved_wd} | existing_files={len(files)}\n"
        f"Files: {', '.join(os.path.basename(x) for x in paths[:20]) or '(empty)'}"
    )
    return WorkspaceManifest(
        canonical_workdir=resolved_wd,
        files=files,
        baseline_hashes=baseline_hashes,
        disciplines=["general"],
        tier=TaskTier.LIGHT,
        turn0_briefing=briefing,
        archetype="SIMPLE_IO",
        traits=["SIMPLE_IO"] + (["MCP_APP"] if has_mcp else []),
        recommended_workflow=ARCHETYPE_WORKFLOWS["SIMPLE_IO"],
    )


def run_local_dry_recon(task_dir: str, instruction: str = "", has_mcp: bool = False) -> dict[str, Any]:
    """U2 Zero-API Dry-Recon: execute the real Turn-0 cartographer probe locally against a task directory ($0 LLM cost)."""
    import subprocess
    import sys

    root_dir = os.path.abspath(task_dir)
    if not os.path.isdir(root_dir):
        raise FileNotFoundError(f"Task directory not found: {root_dir}")
    if not instruction:
        for cand in ("task.md", "instruction.md", "README.md", "prompt.md"):
            fp = os.path.join(root_dir, cand)
            if os.path.isfile(fp):
                instruction = open(fp, "r", encoding="utf-8", errors="replace").read()[:12_000]
                break
    payload = json.dumps({"workdir_hint": root_dir, "instruction": instruction, "extract_budget_sec": 15.0})
    cp = subprocess.run(
        [sys.executable, "-c", CARTOGRAPHER_PROBE_SCRIPT, payload],
        cwd=root_dir,
        capture_output=True,
        text=True,
        timeout=90,
    )
    if cp.returncode != 0:
        raise RuntimeError(f"Dry-recon probe failed (rc={cp.returncode}): {cp.stderr.strip()[:500]}")
    manifest = parse_cartographer_output(cp.stdout, prompt=instruction, has_mcp=has_mcp, fallback_workdir=root_dir)
    return {
        "canonical_workdir": manifest.canonical_workdir,
        "tier": manifest.tier.value,
        "archetype": manifest.archetype,
        "traits": manifest.traits,
        "disciplines": manifest.disciplines,
        "file_count": len(manifest.files),
        "total_bytes": manifest.total_bytes,
        "hidden_excel_tabs": manifest.hidden_excel_tabs,
        "integrity_anomalies": manifest.integrity_anomalies,
        "deliverable_contract": manifest.deliverable_contract,
        "extracted_count": len(manifest.extracted_index),
        "turn0_briefing": manifest.turn0_briefing,
    }

# ── v19 Zero-LLM Exhaustive Corpus, Input-Table Schema & Parameter-Conflict Miner (100% Task-Agnostic) ──

CORPUS_MINER_SCRIPT = r"""#!/usr/bin/env python3
import argparse
import csv
import json
import os
import re
import sys
import time
import warnings
import xml.etree.ElementTree as ET
import zipfile

_SKIP_DIRS = {
    ".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache",
    "checkpoints", "extracted", "logs", "lib", "scripts", "corpus",
    "output", "artifacts", "submission",
}

_INPUT_EXTS = {
    ".pdf", ".md", ".txt", ".docx", ".xlsx", ".xlsm", ".csv", ".tsv",
    ".json", ".yaml", ".yml", ".dxf",
}

_OVERRIDE_PAT = re.compile(
    r"(?:addend|amend|errat|rfi|memo|corrig|supersede|override|rev[_.\-\s]?\d|bulletin|clarification|coordination|change[_\-\s]?order|email)",
    re.IGNORECASE,
)

_SPEC_PAT = re.compile(
    r"(?:spec|standard|code|basis|design|criteria|requirement|policy|guideline)",
    re.IGNORECASE,
)

_NORM_PAT = re.compile(
    r"\b(?:shall|must|required|mandatory|minimum|min\.?|maximum|max\.?|not\s+exceed|no\s+more\s+than|"
    r"no\s+less\s+than|at\s+least|at\s+most|supersedes|overrides|replaces|addendum|rfi|errata|rev\b|"
    r"memo|coordination|table\s+\d|factor|derat\w*|unit\s+price|limit|allowable|prohibited|forbidden|"
    r"never|always|verify|comply|compliance|tolerance|margin|safety\s+factor|edition|revised|amended)\b",
    re.IGNORECASE,
)

_NUM_UNIT_PAT = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|mm|cm|m|km|in|ft|kpa|mpa|gpa|psi|ksi|psf|ksf|kn|kip|lb|kg|"
    r"v|kv|a|ka|w|kw|mw|kva|mva|ohm|hz|db|c|f|k|deg|rpm|cfm|gpm|l/s|m3/s|usd|\$)\b|\$\s*\d[\d,]*(?:\.\d+)?)",
    re.IGNORECASE,
)

_PARAM_VAL_PAT = re.compile(
    r"([A-Za-z][A-Za-z0-9_\-/\s]{3,48}?)\s*(?:=|:|is|of|at|shall\s+be|must\s+be|not\s+exceed)\s*"
    r"(\d+(?:\.\d+)?)\s*(%|°c|degc|c\b|°f|degf|f\b|k·m/w|k-m/w|k\*m/w|k\b|mm|cm|m\b|ft|in\b|mpa|kpa|psi|kn|kw|kva|v\b|kv|a\b|ka|ohm|hz|usd)\b",
    re.IGNORECASE,
)

_STOP_NOUNS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "shall", "must",
    "not", "exceed", "value", "limit", "table", "section", "clause", "item", "note",
    "per", "all", "any", "use", "used", "using", "based", "given", "stated",
}


def _safe_name(rel_path: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-]+", "_", rel_path).strip("_")[:120] or "file"


def _extract_docx_text(fp: str) -> str:
    parts = []
    with zipfile.ZipFile(fp, "r") as zf:
        for name in ("word/document.xml", "word/header1.xml", "word/footer1.xml"):
            if name in zf.namelist():
                root = ET.fromstring(zf.read(name))
                para = []
                for el in root.iter():
                    if el.tag.endswith("}t") and el.text:
                        para.append(el.text)
                    elif el.tag.endswith("}p"):
                        if para:
                            parts.append("".join(para))
                            para = []
                if para:
                    parts.append("".join(para))
    return "\n".join(parts)


def _inspect_xlsx_rows(fp: str) -> tuple:
    lines = []
    sheets_meta = []

    def _summarize_sheet(sn, rows_list):
        best_hdr_idx = 0
        best_hdr_score = -1
        best_headers = []
        non_empty = []
        for idx, vals in enumerate(rows_list, 1):
            clean = [str(v).strip() for v in vals if v is not None and str(v).strip()]
            if not clean:
                continue
            non_empty.append((idx, clean))
            if idx <= 15:
                txt_cells = sum(1 for c in clean if any(ch.isalpha() for ch in c))
                score = len(clean) * 10 + txt_cells * 5
                if score > best_hdr_score:
                    best_hdr_score = score
                    best_hdr_idx = idx
                    best_headers = clean[:25]
        data_rows = [(idx, cl) for idx, cl in non_empty if idx > best_hdr_idx] if best_hdr_idx > 0 else non_empty
        samples = [" | ".join(cl[:15])[:200] for _, cl in data_rows[:2]]
        return {
            "sheet": sn,
            "header_row_idx": best_hdr_idx,
            "headers": best_headers,
            "row_count": len(data_rows),
            "sample_rows": samples,
        }

    try:
        import openpyxl
        wb = openpyxl.load_workbook(fp, read_only=True, data_only=True)
        for sn in wb.sheetnames:
            ws = wb[sn]
            lines.append(f"[SHEET: {sn}]")
            rows_list = [list(r) for r in ws.iter_rows(max_row=500, values_only=True)]
            sheets_meta.append(_summarize_sheet(sn, rows_list))
            for r_idx, row in enumerate(rows_list[:400], 1):
                vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if vals:
                    lines.append(f"R{r_idx}: " + " | ".join(vals[:25]))
        wb.close()
        return "\n".join(lines), sheets_meta
    except Exception:
        pass

    try:
        with zipfile.ZipFile(fp, "r") as zf:
            names = set(zf.namelist())
            sheet_names = []
            if "xl/workbook.xml" in names:
                wroot = ET.fromstring(zf.read("xl/workbook.xml"))
                for el in wroot.iter():
                    if el.tag.endswith("}sheet") or el.tag == "sheet":
                        nm = el.attrib.get("name")
                        if nm:
                            sheet_names.append(nm)
            shared = []
            if "xl/sharedStrings.xml" in names:
                sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in sroot.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"))
            sheet_xmls = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            for s_i, name in enumerate(sheet_xmls):
                sn = sheet_names[s_i] if s_i < len(sheet_names) else os.path.basename(name)
                lines.append(f"[SHEET: {sn}]")
                wroot = ET.fromstring(zf.read(name))
                rows_by_num = {}
                seq = 0
                for row_el in wroot.iter():
                    if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                        continue
                    seq += 1
                    ra = row_el.attrib.get("r")
                    rnum = int(ra) if (ra and ra.isdigit()) else seq
                    rvals = []
                    for c_el in row_el:
                        if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                            continue
                        t_attr = c_el.attrib.get("t", "")
                        val = ""
                        if t_attr == "inlineStr":
                            val = "".join(x.text or "" for x in c_el.iter() if x.tag.endswith("}t") or x.tag == "t")
                        else:
                            v_el = next((x for x in c_el if x.tag.endswith("}v") or x.tag == "v"), None)
                            if v_el is not None and v_el.text is not None:
                                if t_attr == "s":
                                    try:
                                        val = shared[int(v_el.text)]
                                    except Exception:
                                        val = v_el.text
                                else:
                                    val = v_el.text
                        if val.strip():
                            rvals.append(val.strip())
                    rows_by_num[rnum] = rvals
                max_r = max(rows_by_num.keys()) if rows_by_num else 0
                rows_list = [rows_by_num.get(ri, []) for ri in range(1, max_r + 1)]
                sheets_meta.append(_summarize_sheet(sn, rows_list))
                for r_i, rv in enumerate(rows_list[:400], 1):
                    if rv:
                        lines.append(f"R{r_i}: " + " | ".join(rv[:25]))
    except Exception:
        pass
    return "\n".join(lines), sheets_meta


def _extract_dxf_text(fp: str) -> str:
    lines = []
    try:
        raw = open(fp, "r", encoding="utf-8", errors="replace").splitlines()
        in_text_ent = False
        i = 0
        while i < len(raw) - 1:
            code = raw[i].strip()
            val = raw[i + 1].strip()
            if code == "0":
                in_text_ent = val.upper() in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF")
            elif in_text_ent and code in ("1", "3"):
                if val:
                    lines.append(val)
            i += 2
    except Exception:
        pass
    return "\n".join(lines[:1500])


_PDF_KW_RANK_RE = re.compile(
    r"\b(?:shall|must|required|minimum|maximum|not\s+exceed|table|limit|factor|override|supersedes|addendum|rev\.?\s*\d|section|clause|schedule|criteria|basis)\b",
    re.IGNORECASE,
)


def _extract_pdf_text(fp: str, rel: str, visual_candidates: list, max_sec: float = 3.5, max_pages: int = 60) -> str:
    pages_txt = []
    t_pdf = time.monotonic()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
        doc = fitz.open(fp)
        total_pages = len(doc)
        if total_pages <= max_pages:
            page_indices = list(range(total_pages))
        else:
            # Large reference PDF: take first 15 + last 5 + keyword-ranked middle pages up to max_pages
            head = list(range(min(15, total_pages)))
            tail = list(range(max(len(head), total_pages - 5), total_pages))
            picked = set(head) | set(tail)
            rem_slots = max(0, max_pages - len(picked))
            scored_mid = []
            # Stride-sample middle pages quickly within half the per-PDF budget
            mid_start = len(head)
            mid_end = max(mid_start, total_pages - 5)
            stride = max(1, (mid_end - mid_start) // max(1, min(180, mid_end - mid_start)))
            for pno in range(mid_start, mid_end, stride):
                if time.monotonic() - t_pdf > (max_sec * 0.55):
                    break
                try:
                    t_s = (doc[pno].get_text("text") or "")[:3000]
                except Exception:
                    t_s = ""
                hits = len(_PDF_KW_RANK_RE.findall(t_s))
                if hits > 0:
                    scored_mid.append((hits, pno))
            scored_mid.sort(key=lambda x: (-x[0], x[1]))
            mid_selected = [p for _, p in scored_mid[:rem_slots]]
            page_indices = sorted(picked | set(mid_selected))

        for pno in page_indices:
            if time.monotonic() - t_pdf > max_sec and len(pages_txt) >= 5:
                pages_txt.append(f"[TRUNCATED_PDF_BUDGET: stopped after {len(pages_txt)}/{total_pages} pages in {round(time.monotonic() - t_pdf, 2)}s]")
                break
            page = doc[pno]
            txt = (page.get_text("text") or "").strip()
            pages_txt.append(f"[PAGE {pno + 1}]\n{txt}")
            if len(txt) < 80:
                try:
                    n_draw = len(page.get_drawings())
                except Exception:
                    n_draw = 0
                if n_draw >= 10 or len(txt) < 25:
                    visual_candidates.append({
                        "file": rel,
                        "page": pno + 1,
                        "text_chars": len(txt),
                        "drawings": n_draw,
                    })
        doc.close()
        return "\n".join(pages_txt)
    except Exception:
        return ""


def _norm_unit_for_conflict(u: str) -> str:
    s = (u or "").strip().lower().replace("°", "deg").replace("·", "").replace("*", "").replace("-", "")
    if s in ("c", "degc"):
        return "degc"
    if s in ("f", "degf"):
        return "degf"
    if s in ("km/w", "k/w"):
        return "k_m_w"
    return s


def _extract_param_conflicts(param_mentions: list) -> list:
    # Group numeric mentions sharing (unit, >=2 noun token overlap) with >=2 distinct values differing by >1%.
    by_unit = {}
    for m in param_mentions:
        by_unit.setdefault(m["unit"], []).append(m)

    conflicts = []
    for unit, items in sorted(by_unit.items()):
        used = [False] * len(items)
        for i in range(len(items)):
            if used[i]:
                continue
            cluster = [items[i]]
            used[i] = True
            toks_i = set(items[i]["tokens"])
            for j in range(i + 1, len(items)):
                if used[j]:
                    continue
                toks_j = set(items[j]["tokens"])
                overlap = toks_i & toks_j
                if len(overlap) >= 2 or (len(toks_i) == 1 and toks_i == toks_j):
                    cluster.append(items[j])
                    used[j] = True
            # Check for >=2 distinct numeric values (>1% difference) across distinct files or locations
            vals = sorted({round(c["value"], 6) for c in cluster})
            if len(vals) < 2:
                continue
            min_v, max_v = vals[0], vals[-1]
            if abs(max_v - min_v) / max(abs(min_v), abs(max_v), 1e-9) <= 0.01:
                continue
            # Sort candidates: Tier-0 override/addendum/RFI/memo FIRST
            cluster.sort(key=lambda c: (c["tier"], -c["priority_score"], c["file"], c["line"]))
            shared_toks = sorted(set.intersection(*(set(c["tokens"]) for c in cluster))) or sorted(toks_i)[:4]
            conflicts.append({
                "concept": "_".join(shared_toks[:5]) or f"param_{unit}",
                "unit": unit,
                "distinct_values": vals,
                "recommended_governing": cluster[0],
                "competing_values": [
                    {
                        "value": c["value"],
                        "unit": c["unit"],
                        "source": c["file"],
                        "line": c["line"],
                        "tier": c["tier"],
                        "is_override": c["is_override"],
                        "snippet": c["snippet"],
                    }
                    for c in cluster[:10]
                ],
            })
    # v24 Dual Conflict Engine: detect unit-ratio traps (10x/100x/1000x/25.4x/12x/3.28x/2.205x/6.895x)
    _RATIO_TRAPS = (10.0, 100.0, 1000.0, 25.4, 12.0, 3.28084, 2.20462, 6.89476, 1.8)
    for c_item in conflicts:
        dvals = [abs(float(v)) for v in c_item.get("distinct_values") or [] if abs(float(v)) > 1e-9]
        ratio_flag = False
        matched_ratio = None
        if len(dvals) >= 2:
            hi, lo = max(dvals), min(dvals)
            rat = hi / lo if lo > 0 else 0.0
            for trap in _RATIO_TRAPS:
                if abs(rat - trap) / trap <= 0.03:
                    ratio_flag = True
                    matched_ratio = trap
                    break
        c_item["conflict_type"] = "UNIT_RATIO_CONFLICT" if ratio_flag else "PARAM_VALUE_CONFLICT"
        if matched_ratio is not None:
            c_item["unit_ratio_factor"] = matched_ratio
    conflicts.sort(key=lambda x: (x["recommended_governing"]["tier"], -len(x["distinct_values"]), x["concept"]))
    return conflicts[:60]



_GENERIC_REF_PATH_PAT = re.compile(
    r"(?:^|[\\/])(?:criteria|standards?|references?|codes?|manuals?|handbooks?|library)(?:[\\/]|$)",
    re.IGNORECASE,
)
_FOOTNOTE_PAT = re.compile(r"^(?:note\s*\d+[\.:)]|\*\s*\S|general\s+notes?\b|keynote\b)", re.IGNORECASE)
_TASK_INST_PAT = re.compile(r"(?:^|[\\/])(?:task\.md|readme(?:\.[a-z]+)?|instructions?(?:\.[a-z]+)?)$", re.IGNORECASE)


def _cluster_obligation_cards(files_meta: list, max_cards: int = 120) -> list:
    # Pure-Python Jaccard token clustering of mined normative hits into <=max_cards prioritized Obligation Cards.
    raw_items = []
    for fm in files_meta:
        rel = fm["rel_path"]
        tier = int(fm.get("tier", 2))
        is_ov = bool(fm.get("is_override_candidate", False))
        for idx, h in enumerate(fm.get("all_hits") or fm.get("sample_hits") or [], 1):
            txt = str(h.get("text") or "").strip()
            if len(txt) < 12:
                continue
            toks = [t for t in re.findall(r"[a-z0-9]{3,}", txt.lower()) if t not in _STOP_NOUNS]
            if not toks:
                continue
            nums = re.findall(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?(?:\s*%|°C|°F|kV|V|A|kW|kVA|ft|m|mm|in|psi|MPa|kPa|kN|lb|kg)?", txt)
            raw_items.append({
                "member_id": f"M{len(raw_items)+1:03d}",
                "file": rel,
                "line": int(h.get("line", 0)),
                "tier": tier,
                "is_override": is_ov,
                "text": txt,
                "tok_set": set(toks),
                "keywords": sorted(set(toks))[:8],
                "nums": nums[:6],
                "category_hint": "FOOTNOTE" if h.get("is_footnote") else ("OVERRIDE" if is_ov else "CLAUSE"),
            })

    # Sort Tier 0 first, then Tier 1, then Tier 2
    raw_items.sort(key=lambda x: (x["tier"], 0 if x["is_override"] else 1, x["file"], x["line"]))

    clusters = []
    for it in raw_items:
        best_c = None
        best_sim = 0.0
        for cl in clusters:
            u = len(it["tok_set"] | cl["tok_set"])
            if u == 0:
                continue
            sim = len(it["tok_set"] & cl["tok_set"]) / float(u)
            if sim > best_sim:
                best_sim = sim
                best_c = cl
        if best_c is not None and best_sim >= 0.55:
            if it["file"] not in best_c["source_files"]:
                best_c["source_files"].append(it["file"])
            best_c["locators"].append(f"{it['file']}:{it['line']}")
            best_c["member_ids"].append(it["member_id"])
            best_c["tier"] = min(best_c["tier"], it["tier"])
            best_c["is_override"] = best_c["is_override"] or it["is_override"]
            for n in it["nums"]:
                if n not in best_c["numeric_literals"] and len(best_c["numeric_literals"]) < 8:
                    best_c["numeric_literals"].append(n)
        else:
            clusters.append({
                "tier": it["tier"],
                "is_override": it["is_override"],
                "source_files": [it["file"]],
                "locators": [f"{it['file']}:{it['line']}"],
                "numeric_literals": list(it["nums"]),
                "keywords": list(it["keywords"]),
                "summary_text": it["text"][:220],
                "member_ids": [it["member_id"]],
                "category_hint": it["category_hint"],
                "tok_set": set(it["tok_set"]),
            })

    # Rank clusters strictly by Tier (0 < 1 < 2), override flag, then member count
    clusters.sort(key=lambda c: (c["tier"], 0 if c["is_override"] else 1, -len(c["member_ids"]), c["source_files"][0]))

    cards = []
    # v24: Guarantee 100% retention of Tier-0/Tier-1 override/project clusters before filling Tier-2 slots
    tier01 = [cl for cl in clusters if int(cl.get("tier", 2)) <= 1 or bool(cl.get("is_override"))]
    tier2 = [cl for cl in clusters if not (int(cl.get("tier", 2)) <= 1 or bool(cl.get("is_override")))]
    selected_clusters = tier01 + tier2[:max(0, max_cards - len(tier01))]
    if len(selected_clusters) > max(max_cards, len(tier01)):
        selected_clusters = selected_clusters[:max(max_cards, len(tier01))]
    for idx, cl in enumerate(selected_clusters, 1):
        cards.append({
            "card_id": f"K{idx:03d}",
            "tier": cl["tier"],
            "is_override": cl["is_override"],
            "source_files": cl["source_files"][:6],
            "locators": cl["locators"][:6],
            "numeric_literals": cl["numeric_literals"],
            "keywords": cl["keywords"],
            "summary_text": cl["summary_text"],
            "member_ids": cl["member_ids"][:12],
            "category_hint": cl["category_hint"],
        })
    return cards

def mine_corpus(root_dir: str, out_dir: str, out_file: str, time_budget_sec: float = 32.0, exclude_paths=None) -> dict:
    t0 = time.monotonic()
    root_abs = os.path.abspath(root_dir)
    os.makedirs(out_dir, exist_ok=True)
    excl = {os.path.normpath(os.path.abspath(p)) for p in (exclude_paths or []) if p}

    all_files = []
    for dp, dns, fns in os.walk(root_abs):
        dns[:] = [d for d in sorted(dns) if d not in _SKIP_DIRS]
        for fn in sorted(fns):
            fp = os.path.normpath(os.path.join(dp, fn))
            if os.path.islink(fp) or fp in excl:
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in _INPUT_EXTS:
                continue
            all_files.append(fp)

    def _file_scan_priority(p: str) -> tuple:
        ext_l = os.path.splitext(p)[1].lower()
        try:
            sz = os.path.getsize(p)
        except Exception:
            sz = 0
        is_large_pdf = 1 if (ext_l == ".pdf" and sz > 2 * 1024 * 1024) else 0
        is_task_doc = 0 if _TASK_INST_PAT.search(os.path.basename(p)) else 1
        return (is_task_doc, is_large_pdf, sz, p)

    all_files.sort(key=_file_scan_priority)

    files_meta = []
    input_tables = []
    visual_candidates = []
    param_mentions = []
    total_hard_candidates = 0
    truncated_by_time = False

    for idx, fp in enumerate(all_files, 1):
        if time.monotonic() - t0 > time_budget_sec:
            truncated_by_time = True
            break
        rel = os.path.relpath(fp, root_abs)
        ext = os.path.splitext(fp)[1].lower()
        txt = ""
        try:
            if ext == ".pdf":
                txt = _extract_pdf_text(fp, rel, visual_candidates)
            elif ext == ".docx":
                txt = _extract_docx_text(fp)
            elif ext in (".xlsx", ".xlsm"):
                txt, sheets_meta = _inspect_xlsx_rows(fp)
                if sheets_meta:
                    input_tables.append({"file": rel, "format": "xlsx", "sheets": sheets_meta})
            elif ext == ".dxf":
                txt = _extract_dxf_text(fp)
            elif ext in (".csv", ".tsv"):
                delim = "\t" if ext == ".tsv" else ","
                with open(fp, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
                    rows = list(csv.reader(fh, delimiter=delim))
                non_empty = [r for r in rows if any(str(c).strip() for c in r)]
                hdrs = [str(c).strip() for c in non_empty[0][:25]] if non_empty else []
                data_r = non_empty[1:] if len(non_empty) > 1 else []
                input_tables.append({
                    "file": rel,
                    "format": ext.lstrip("."),
                    "headers": hdrs,
                    "row_count": len(data_r),
                    "sample_rows": [" | ".join(str(c).strip() for c in r[:15])[:200] for r in data_r[:2]],
                })
                txt = "\n".join(" | ".join(r[:30]) for r in non_empty[:600])
            else:
                txt = open(fp, "r", encoding="utf-8", errors="replace").read(400_000)
        except Exception:
            txt = ""

        corpus_txt_path = os.path.join(out_dir, f"{idx:03d}_{_safe_name(rel)}.txt")
        try:
            with open(corpus_txt_path, "w", encoding="utf-8") as fh:
                fh.write(txt)
        except Exception:
            corpus_txt_path = ""

        page_count_est = (txt.count("[PAGE ") + txt.count("--- PAGE ")) if ext == ".pdf" else 0
        is_generic_ref = bool(_GENERIC_REF_PATH_PAT.search(rel)) or (ext == ".pdf" and page_count_est > 25)
        is_task_inst = bool(_TASK_INST_PAT.search(rel))
        is_override = (not is_generic_ref) and (
            is_task_inst
            or bool(_OVERRIDE_PAT.search(rel))
            or bool(re.search(r"\b(?:supersedes|overrides|replaces|addendum|errata)\b", txt[:4000], re.IGNORECASE))
        )
        if is_generic_ref:
            tier = 2
        elif is_override:
            tier = 0
        elif _SPEC_PAT.search(rel) or ext in (".pdf", ".docx", ".md", ".txt", ".csv", ".tsv", ".xlsx", ".xlsm"):
            tier = 1
        else:
            tier = 2

        norm_hits = []
        hit_cap = 12 if is_generic_ref else 40
        for lno, raw_line in enumerate(txt.splitlines(), 1):
            line = raw_line.strip()
            if len(line) < 10:
                continue
            has_norm = bool(_NORM_PAT.search(line))
            has_num = bool(_NUM_UNIT_PAT.search(line))
            is_fn = bool(_FOOTNOTE_PAT.search(line))
            if (has_norm and (has_num or len(line) >= 24)) or (is_fn and len(line) >= 16):
                if len(norm_hits) < hit_cap:
                    norm_hits.append({"line": lno, "text": line[:220], "is_footnote": is_fn})
            # Scan parameter mentions for corpus-wide conflict matrix
            if len(param_mentions) < 600:
                for pm in _PARAM_VAL_PAT.finditer(line):
                    label_raw, num_s, unit_s = pm.group(1), pm.group(2), pm.group(3)
                    toks = [
                        t for t in re.findall(r"[a-z]{2,}", label_raw.lower())
                        if t not in _STOP_NOUNS
                    ]
                    if not toks:
                        continue
                    try:
                        val_f = float(num_s)
                    except ValueError:
                        continue
                    param_mentions.append({
                        "tokens": toks[-5:],
                        "value": val_f,
                        "unit": _norm_unit_for_conflict(unit_s),
                        "file": rel,
                        "line": lno,
                        "tier": tier,
                        "is_override": is_override,
                        "priority_score": (1000 if is_override else 0) + (100 if tier == 1 else 10),
                        "snippet": line[:180],
                    })

        hit_count = len(norm_hits)
        total_hard_candidates += hit_count
        priority_score = (1000 if is_override else 0) + (200 if tier == 1 else 0) + hit_count * 10

        files_meta.append({
            "rel_path": rel,
            "abs_path": fp,
            "ext": ext,
            "tier": tier,
            "size_bytes": os.path.getsize(fp) if os.path.isfile(fp) else 0,
            "extracted_txt": corpus_txt_path,
            "is_override_candidate": is_override,
            "normative_hit_count": hit_count,
            "priority_score": priority_score,
            "sample_hits": norm_hits[:10],
            "all_hits": norm_hits,
        })

    param_conflicts = _extract_param_conflicts(param_mentions)
    # v25 Revision-Trap Detector inside miner: catches _SUPERSEDED/obsolete/void/draft + rev-stem pairs
    _sup_name_re = re.compile(r"(?:^|[_\-\s./])(superseded|obsolete|void|deprecated|archived|draft|old)(?:$|[_\-\s./])", re.IGNORECASE)
    _rev_tok_re = re.compile(r"(?:[_\-\s\.]|^)(?:rev(?:ision)?|v|ver)[_\-\s\.]?(\d+)(?:[_\-\s\.]|$)", re.IGNORECASE)
    _stem_groups = {}
    _flagged_sup_files = set()
    for _fm in files_meta:
        _rel = str(_fm.get("rel_path") or "")
        _base = os.path.basename(_rel)
        _name_no_ext = os.path.splitext(_base)[0]
        _is_sup_f = bool(_sup_name_re.search(_rel))
        _rm = _rev_tok_re.search(_name_no_ext)
        _rev_num = int(_rm.group(1)) if _rm else None
        _norm_stem = _rev_tok_re.sub("_", _name_no_ext)
        _norm_stem = _sup_name_re.sub("_", _norm_stem)
        _norm_stem = re.sub(r"[^a-z0-9]+", "_", _norm_stem.lower()).strip("_")
        if _is_sup_f:
            _flagged_sup_files.add(_rel)
        if _norm_stem:
            _stem_groups.setdefault(_norm_stem, []).append({
                "file": _rel,
                "tier": int(_fm.get("tier", 2)),
                "is_superseded": _is_sup_f,
                "rev_num": _rev_num,
            })
    for _stem, _grp in sorted(_stem_groups.items()):
        _has_sup = any(g["is_superseded"] for g in _grp)
        _revs = sorted({g["rev_num"] for g in _grp if g["rev_num"] is not None})
        if len(_grp) >= 2 and (_has_sup or len(_revs) >= 2):
            _grp_sorted = sorted(
                _grp,
                key=lambda g: (1 if g["is_superseded"] else 0, -(g["rev_num"] if g["rev_num"] is not None else -1), g["tier"], g["file"]),
            )
            _win = _grp_sorted[0]
            _losers = [g for g in _grp_sorted[1:] if g["file"] != _win["file"]]
            for _ls in _losers:
                _flagged_sup_files.add(_ls["file"])
            param_conflicts.append({
                "concept": f"revision_{_stem}",
                "conflict_type": "REVISION_CONFLICT",
                "unit": "revision",
                "distinct_values": [g["file"] for g in _grp_sorted],
                "recommended_governing": {"file": _win["file"], "tier": _win["tier"], "rev_num": _win["rev_num"]},
                "winner_file": _win["file"],
                "winner_tier": _win["tier"],
                "superseded_files": [g["file"] for g in _losers],
                "candidates": [
                    {"file": g["file"], "tier": 3 if g["file"] in _flagged_sup_files else g["tier"], "value": f"rev{g['rev_num']}" if g["rev_num"] is not None else ("SUPERSEDED" if g["is_superseded"] else "active")}
                    for g in _grp_sorted
                ],
            })
        elif len(_grp) == 1 and _has_sup:
            _only = _grp[0]
            param_conflicts.append({
                "concept": f"revision_{_stem}",
                "conflict_type": "REVISION_CONFLICT",
                "unit": "revision",
                "distinct_values": [_only["file"]],
                "recommended_governing": {"file": "", "tier": 0},
                "winner_file": "",
                "winner_tier": 0,
                "superseded_files": [_only["file"]],
                "candidates": [{"file": _only["file"], "tier": 3, "value": "SUPERSEDED"}],
            })
    # v25 Broadened Dual Conflict Engine: Code/Standard Edition-Year & Revision Conflicts across docs
    _ed_pat = re.compile(r"\b(NEC|NFPA\s*\d+|IEC\s*\d+|IEEE\s*\d+|ASME\s*[A-Z0-9\.]+|ACI\s*\d+|AISC\s*\d+|ASCE\s*\d+|ASTM\s*[A-Z]\d+|ASHRAE\s*[\d\.]+|IBC|ISO\s*\d+|API\s*\d+|EN\s*\d+|BS\s*\d+)\s*[-:,]?\s*(19\d{2}|20\d{2}|Rev\.?\s*\d+)\b", re.IGNORECASE)
    _ed_map = {}
    for _fm in files_meta:
        _rel = _fm.get("rel_path", "")
        _t = int(_fm.get("tier", 2))
        _is_sup_name = bool(_rel in _flagged_sup_files or re.search(r"superseded|obsolete|void|archive|old|draft|rev0", _rel, re.IGNORECASE))
        for _m_fn in _ed_pat.finditer(_rel.replace("_", " ").replace("-", " ")):
            _std_fn = re.sub(r"\s+", " ", _m_fn.group(1).upper()).strip()
            _ed_fn = _m_fn.group(2).strip()
            _ed_map.setdefault(_std_fn, []).append({
                "edition": _ed_fn, "file": _rel, "line": 0,
                "tier": 3 if _is_sup_name else _t, "is_override": bool(_fm.get("is_override_candidate")),
                "is_superseded_file": _is_sup_name, "snippet": _rel[:180],
            })
        for _h in (_fm.get("all_hits") or _fm.get("sample_hits") or []):
            _tx = str(_h.get("text") or "")
            for _m in _ed_pat.finditer(_tx):
                _std = re.sub(r"\s+", " ", _m.group(1).upper()).strip()
                _ed = _m.group(2).strip()
                _ed_map.setdefault(_std, []).append({
                    "edition": _ed, "file": _rel, "line": int(_h.get("line", 0)),
                    "tier": 3 if _is_sup_name else _t, "is_override": bool(_fm.get("is_override_candidate")),
                    "is_superseded_file": _is_sup_name, "snippet": _tx[:180],
                })
    for _std, _rows in sorted(_ed_map.items()):
        _eds = sorted({r["edition"] for r in _rows})
        if len(_eds) >= 2:
            _rows.sort(key=lambda r: (r["tier"], 0 if r["is_override"] else 1, r["file"], r["line"]))
            param_conflicts.append({
                "concept": f"edition_{re.sub(r'[^a-z0-9]+', '_', _std.lower()).strip('_')}",
                "conflict_type": "EDITION_YEAR_CONFLICT",
                "unit": "edition",
                "distinct_values": _eds,
                "recommended_governing": _rows[0],
                "competing_values": _rows[:10],
                "winner_file": _rows[0]["file"],
                "winner_tier": _rows[0]["tier"],
                "candidates": [{"file": r["file"], "tier": r["tier"], "value": r["edition"]} for r in _rows[:10]],
            })
    clause_cards = _cluster_obligation_cards(files_meta, max_cards=120)
    for _fm in files_meta:
        _fm.pop("all_hits", None)

    priority_queue = [
        {
            "rel_path": f["rel_path"],
            "tier": f["tier"],
            "is_override_candidate": f["is_override_candidate"],
            "normative_hit_count": f["normative_hit_count"],
            "extracted_txt": f["extracted_txt"],
        }
        for f in sorted(files_meta, key=lambda x: (x["tier"], -x["priority_score"], x["rel_path"]))
    ]

    result = {
        "root_dir": root_abs,
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "truncated_by_time": truncated_by_time,
        "total_input_files": len(files_meta),
        "total_hard_candidates": total_hard_candidates,
        "tier0_override_count": sum(1 for f in files_meta if f["tier"] == 0),
        "files": files_meta,
        "input_tables": input_tables,
        "param_conflicts": param_conflicts,
        "clause_cards": clause_cards,
        "priority_reading_queue": priority_queue,
        "visual_candidates": visual_candidates[:40],
    }
    if out_file:
        parent = os.path.dirname(os.path.abspath(out_file))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(out_file, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2)
        conflicts_path = os.path.join(parent, "param_conflicts.json")
        with open(conflicts_path, "w", encoding="utf-8") as cfh:
            json.dump({"param_conflicts": param_conflicts, "count": len(param_conflicts)}, cfh, indent=2)
        cards_path = os.path.join(parent, "clause_cards.json")
        with open(cards_path, "w", encoding="utf-8") as kfh:
            json.dump({"clause_cards": clause_cards, "count": len(clause_cards)}, kfh, indent=2)

        # v23 Deterministic Auto-Triage (100% triaged at Turn-0B; 0 PENDING) + <=5.5KB summary + rubric_checklist.json
        triaged_cards = []
        superseded_files = set(_flagged_sup_files)
        for pc in param_conflicts:
            for _sf in (pc.get("superseded_files") or []):
                if _sf:
                    superseded_files.add(_sf)
            for c_item in (pc.get("candidates") or []):
                if c_item.get("file") and c_item.get("file") != pc.get("winner_file"):
                    if pc.get("winner_tier", 2) < c_item.get("tier", 2):
                        superseded_files.add(c_item.get("file"))
        for idx_c, card in enumerate(clause_cards, 1):
            c_copy = dict(card)
            c_file = str(c_copy.get("file") or "")
            c_tier = int(c_copy.get("tier", 2))
            c_text = str(c_copy.get("clause_text") or c_copy.get("text") or "")
            has_num_u = bool(_NUM_UNIT_PAT.search(c_text))
            has_norm_w = bool(_NORM_PAT.search(c_text))
            if c_file in _flagged_sup_files or (c_file in superseded_files and c_tier >= 1):
                status = "SUPERSEDED"
                reason = "Lower-precedence generic reference superseded by project-specific override."
            elif c_tier in (0, 1) and (has_norm_w or has_num_u):
                status = "APPLIED"
                reason = "Active project-governing normative requirement."
            elif has_norm_w and has_num_u:
                status = "APPLIED"
                reason = "Active quantitative normative requirement from reference standard."
            else:
                status = "INFO_ONLY"
                reason = "Informational context or non-binding reference note."
            c_copy["status"] = status
            c_copy["triage_reason"] = reason
            c_copy["auto_triaged"] = True
            triaged_cards.append(c_copy)

        triage_doc = {
            "version": "v23",
            "total_cards": len(triaged_cards),
            "triaged_count": len(triaged_cards),
            "pending_count": 0,
            "triaged_pct": 100.0 if triaged_cards else 100.0,
            "applied_count": sum(1 for c in triaged_cards if c["status"] == "APPLIED"),
            "superseded_count": sum(1 for c in triaged_cards if c["status"] == "SUPERSEDED"),
            "info_only_count": sum(1 for c in triaged_cards if c["status"] == "INFO_ONLY"),
            "cards": triaged_cards,
        }
        stage_dir = os.path.join(os.path.dirname(parent), "stage") if os.path.basename(parent) == "extracted" else parent
        os.makedirs(stage_dir, exist_ok=True)
        triage_path = os.path.join(stage_dir, "clause_triage.json")
        with open(triage_path, "w", encoding="utf-8") as tfh:
            json.dump(triage_doc, tfh, indent=2)

        # Compact <= 5,500 B clause_triage_summary.md
        sum_lines = [
            f"# Clause Triage Summary ({triage_doc['applied_count']} APPLIED / {triage_doc['superseded_count']} SUPERSEDED / {triage_doc['info_only_count']} INFO_ONLY | 0 PENDING)",
            "",
        ]
        for c in triaged_cards:
            if c["status"] == "APPLIED":
                cid = c.get("card_id") or c.get("id") or ""
                fl = os.path.basename(str(c.get("file") or ""))
                tx = str(c.get("clause_text") or c.get("text") or "").replace("\n", " ")[:140]
                line_s = f"- [{cid}] ({fl}) {tx}"
                if sum(len(x) + 1 for x in sum_lines) + len(line_s) + 120 > 5400:
                    sum_lines.append(f"- ... ({triage_doc['applied_count']} total APPLIED; full JSON at {triage_path})")
                    break
                sum_lines.append(line_s)
        summary_md = "\n".join(sum_lines)[:5500]
        with open(os.path.join(stage_dir, "clause_triage_summary.md"), "w", encoding="utf-8") as sfh:
            sfh.write(summary_md)

        # Extract rubric_checklist.json from task.md / instruction files
        rubric_items = []
        seen_rubric = set()
        for fm in files_meta:
            if _TASK_INST_PAT.search(fm.get("rel_path", "")) and fm.get("extracted_txt") and os.path.isfile(fm["extracted_txt"]):
                try:
                    t_body = open(fm["extracted_txt"], "r", encoding="utf-8", errors="replace").read()
                except Exception:
                    t_body = ""
                for raw_l in t_body.splitlines():
                    ln = raw_l.strip().lstrip("-*•0123456789.) ").strip()
                    if len(ln) < 18 or len(ln) > 260:
                        continue
                    if re.search(r"\b(?:must|shall|required|include|provide|deliver|submit|contain|show|list|document|explain|calculate|verify)\b", ln, re.IGNORECASE):
                        key_r = re.sub(r"\W+", " ", ln.lower()).strip()[:90]
                        if key_r not in seen_rubric:
                            seen_rubric.add(key_r)
                            rubric_items.append({
                                "id": f"RB-{len(rubric_items) + 1:02d}",
                                "source": fm["rel_path"],
                                "requirement": ln[:220],
                                "keywords": sorted({w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", ln) if w.lower() not in _STOP_NOUNS})[:8],
                                "status": "PENDING",
                            })
                        if len(rubric_items) >= 40:
                            break
        with open(os.path.join(stage_dir, "rubric_checklist.json"), "w", encoding="utf-8") as rfh:
            json.dump({"version": "v23", "count": len(rubric_items), "items": rubric_items}, rfh, indent=2)
        result["clause_triage_path"] = triage_path
        result["clause_triage_summary_bytes"] = len(summary_md.encode("utf-8"))
        result["rubric_checklist_count"] = len(rubric_items)
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Zero-LLM Exhaustive Corpus, Schema & Parameter-Conflict Miner")
    ap.add_argument("--args-file", default="", help="Optional JSON args file")
    ap.add_argument("--root", default="", help="Root workspace directory to scan")
    ap.add_argument("--corpus-dir", default="/tmp/ple_harness/corpus", help="Directory for extracted .txt files")
    ap.add_argument("--out-file", default="/tmp/ple_harness/extracted/mined_clauses.json", help="Output JSON index")
    ap.add_argument("--budget-sec", type=float, default=35.0, help="Wall-clock budget in seconds")
    ap.add_argument("--exclude-json", default="", help="Optional JSON list of deliverable paths to exclude")
    ns = ap.parse_args()
    cfg = {}
    if ns.args_file and os.path.isfile(ns.args_file):
        cfg = json.loads(open(ns.args_file, "r", encoding="utf-8").read())
    root_dir = cfg.get("root") or ns.root
    if not root_dir:
        print(json.dumps({"error": "missing --root or args-file root"}))
        return 2
    corpus_dir = cfg.get("corpus_dir") or ns.corpus_dir
    out_file = cfg.get("out_file") or ns.out_file
    budget_sec = float(cfg.get("budget_sec", ns.budget_sec))
    excl = cfg.get("exclude_paths") or []
    if not excl and ns.exclude_json:
        try:
            excl = json.loads(ns.exclude_json)
        except Exception:
            excl = []
    res = mine_corpus(root_dir, corpus_dir, out_file, time_budget_sec=budget_sec, exclude_paths=excl)
    print(json.dumps({
        "total_input_files": res["total_input_files"],
        "total_hard_candidates": res["total_hard_candidates"],
        "tier0_override_count": res["tier0_override_count"],
        "input_tables_count": len(res["input_tables"]),
        "param_conflicts_count": len(res["param_conflicts"]),
        "priority_top": [x["rel_path"] for x in res["priority_reading_queue"][:10]],
        "out_file": out_file,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""


def format_turn0_corpus_dossier(normative_index: dict[str, Any] | None, max_chars: int = 12000) -> str:
    """v19 compact, high-signal Turn-0 Corpus, Input-Table Schema & Parameter-Conflict Dossier."""
    if not isinstance(normative_index, dict):
        return ""
    lines: list[str] = [
        "=== TURN-0 DETERMINISTIC CORPUS & SCHEMA DOSSIER (AUTO-MINED) ===",
        f"Input files: {normative_index.get('total_input_files', 0)} | "
        f"Normative hits: {normative_index.get('total_hard_candidates', 0)} | "
        f"Tier-0 Overrides/Addenda/RFIs: {normative_index.get('tier0_override_count', 0)} | "
        f"Param conflicts: {len(normative_index.get('param_conflicts') or [])}",
    ]

    pq = normative_index.get("priority_reading_queue") or []
    if pq:
        lines.append("\n1. PRIORITY READING QUEUE (Tier 0 overrides FIRST — record every audited path in blackboard['files_audited']):")
        for it in pq[:20]:
            lines.append(
                f"  - [T{it.get('tier', 3)}] {it.get('rel_path')} "
                f"(override={it.get('is_override_candidate')}, hits={it.get('normative_hit_count')})"
            )

    tables = normative_index.get("input_tables") or []
    if tables:
        lines.append("\n2. EXACT INPUT TABLE SCHEMAS (use these exact row counts & headers — never hallucinate extra rows):")
        for tbl in tables[:15]:
            if tbl.get("format") == "xlsx":
                for sh in (tbl.get("sheets") or [])[:6]:
                    lines.append(
                        f"  - {tbl['file']} :: sheet='{sh.get('sheet')}' rows={sh.get('row_count')} "
                        f"headers={sh.get('headers', [])[:12]}"
                    )
            else:
                lines.append(
                    f"  - {tbl['file']} rows={tbl.get('row_count')} headers={tbl.get('headers', [])[:12]}"
                )

    conflicts = normative_index.get("param_conflicts") or []
    if conflicts:
        lines.append("\n3. CORPUS PARAMETER CONFLICTS (resolve EVERY conflict in param_ledger.json with resolution_rule):")
        for c in conflicts[:12]:
            gov = c.get("recommended_governing") or {}
            lines.append(
                f"  - {c.get('concept')} ({c.get('unit')}): values={c.get('distinct_values')} | "
                f"highest-priority={gov.get('value')} from {gov.get('file')}:{gov.get('line')} (T{gov.get('tier')})"
            )

    lines.append("\n4. TOP PRIORITY NORMATIVE SENTENCES (VERBATIM):")
    emitted = 0
    files_sorted = sorted(
        (normative_index.get("files") or []),
        key=lambda f: (int(f.get("tier", 3)), -int(f.get("priority_score", 0)), str(f.get("rel_path", ""))),
    )
    for f in files_sorted:
        for h in (f.get("sample_hits") or []):
            lines.append(f"  - [{f.get('rel_path')}:{h.get('line')}] {h.get('text')}")
            emitted += 1
            if emitted >= 60:
                break
        if emitted >= 60:
            break

    out = "\n".join(lines)
    if len(out) > int(max_chars):
        out = out[: int(max_chars) - 20] + "\n...[truncated]"
    return out


def run_local_corpus_miner(
    root_dir: str,
    corpus_dir: str,
    out_file: str,
    exclude_paths: list[str] | None = None,
    budget_sec: float = 30.0,
) -> dict[str, Any]:
    """Run CORPUS_MINER_SCRIPT locally via subprocess (used in tests and offline verification)."""
    import subprocess
    import sys
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
        tf.write(CORPUS_MINER_SCRIPT)
        script_path = tf.name
    try:
        cmd = [
            sys.executable,
            script_path,
            "--root",
            os.path.abspath(root_dir),
            "--corpus-dir",
            os.path.abspath(corpus_dir),
            "--out-file",
            os.path.abspath(out_file),
            "--budget-sec",
            str(float(budget_sec)),
        ]
        if exclude_paths:
            cmd.extend(["--exclude-json", json.dumps(list(exclude_paths))])
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=max(30, int(budget_sec) + 20))
        if cp.returncode != 0:
            raise RuntimeError(f"corpus_miner failed (rc={cp.returncode}): {cp.stderr.strip()[:400]}")
        return json.loads(open(out_file, "r", encoding="utf-8").read())
    finally:
        try:
            os.unlink(script_path)
        except OSError:
            pass

TRIAGE_CLI_SCRIPT = r'''#!/usr/bin/env python3
"""triage_cli.py -- Zero-dependency paginated CLI for /tmp/ple_harness/stage/clause_triage.json."""
import argparse, json, os, sys

VALID_STATUSES = {"ACTIVE_HARD", "ACTIVE_SOFT", "SUPERSEDED", "NOT_APPLICABLE", "INFO", "PARAM", "DUPLICATE", "NON_BINDING", "PENDING"}

def _load(path):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        d = json.load(fh)
    cards = d.get("cards") if isinstance(d, dict) else (d if isinstance(d, list) else [])
    return [c for c in cards if isinstance(c, dict)]

def _save(path, cards):
    triaged = sum(1 for c in cards if str(c.get("status") or "PENDING").strip().upper() != "PENDING")
    total = len(cards)
    cov = round((triaged / max(1, total)) * 100.0, 2) if total else 0.0
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"cards": cards, "total_cards": total, "triaged_cards": triaged, "coverage_pct": cov}, fh, indent=2)
    os.replace(tmp, path)
    return total, triaged, cov

def main():
    ap = argparse.ArgumentParser(description="Paginated Obligation-Card Triage CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_show = sub.add_parser("show")
    p_show.add_argument("--file", default="/tmp/ple_harness/stage/clause_triage.json")
    p_show.add_argument("--offset", type=int, default=0)
    p_show.add_argument("--limit", type=int, default=12)
    p_show.add_argument("--only-pending", action="store_true")

    p_apply = sub.add_parser("apply")
    p_apply.add_argument("--file", default="/tmp/ple_harness/stage/clause_triage.json")
    p_apply.add_argument("--updates-file", required=True)

    p_stat = sub.add_parser("status")
    p_stat.add_argument("--file", default="/tmp/ple_harness/stage/clause_triage.json")

    p_sum = sub.add_parser("summary")
    p_sum.add_argument("--file", default="/tmp/ple_harness/stage/clause_triage.json")

    args = ap.parse_args()
    cards = _load(args.file)

    if args.cmd == "show":
        filt = [c for c in cards if (not args.only_pending or str(c.get("status") or "PENDING").upper() == "PENDING")]
        page = filt[max(0, args.offset):max(0, args.offset) + max(1, min(args.limit, 25))]
        compact = []
        for c in page:
            compact.append({
                "card_id": c.get("card_id"),
                "tier": c.get("tier", 2),
                "status": c.get("status", "PENDING"),
                "source": (c.get("source_files") or [""])[0],
                "locator": (c.get("locators") or [""])[0],
                "text": str(c.get("summary_text") or "")[:135],
            })
        out = {"total_matching": len(filt), "offset": args.offset, "returned": len(compact), "cards": compact}
        txt = json.dumps(out, ensure_ascii=False)
        print(txt[:3200])
        return 0

    if args.cmd == "apply":
        with open(args.updates_file, "r", encoding="utf-8", errors="replace") as fh:
            upd = json.load(fh)
        umap = {}
        if isinstance(upd, dict):
            for k, v in upd.items():
                umap[str(k).strip()] = {"status": str(v).strip().upper()} if isinstance(v, str) else dict(v)
        elif isinstance(upd, list):
            for item in upd:
                if isinstance(item, dict) and item.get("card_id"):
                    umap[str(item["card_id"]).strip()] = dict(item)
        updated = 0
        for c in cards:
            cid = str(c.get("card_id") or "").strip()
            if cid in umap:
                d = umap[cid]
                st = str(d.get("status") or c.get("status") or "PENDING").strip().upper()
                if st not in VALID_STATUSES:
                    st = "ACTIVE_SOFT"
                c["status"] = st
                for k in ("numeric_limit_or_rule", "limit_or_rule", "resolution", "source_file", "rejected_reason"):
                    if k in d and d[k] is not None:
                        c[k] = d[k]
                if not c.get("numeric_limit_or_rule") and d.get("limit_or_rule"):
                    c["numeric_limit_or_rule"] = str(d["limit_or_rule"])
                updated += 1
        total, triaged, cov = _save(args.file, cards)
        print(json.dumps({"updated": updated, "triaged": triaged, "total": total, "coverage_pct": cov}))
        return 0

    counts = {}
    for c in cards:
        st = str(c.get("status") or "PENDING").strip().upper()
        counts[st] = counts.get(st, 0) + 1
    total = len(cards)
    triaged = total - counts.get("PENDING", 0)
    cov = round((triaged / max(1, total)) * 100.0, 2) if total else 0.0
    print(json.dumps({
        "total": total,
        "triaged": triaged,
        "pending": counts.get("PENDING", 0),
        "active_hard": counts.get("ACTIVE_HARD", 0),
        "active_soft": counts.get("ACTIVE_SOFT", 0),
        "superseded": counts.get("SUPERSEDED", 0),
        "coverage_pct": cov,
        "by_status": counts,
    }))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
'''


def format_param_conflicts_table(normative_index: dict[str, Any] | None, max_chars: int = 1800) -> str:
    """Format detected cross-document parameter conflicts with authority tiers for Stage-1 resolution."""
    if not isinstance(normative_index, dict):
        return ""
    conflicts = normative_index.get("param_conflicts") or []
    if not conflicts:
        return ""
    lines = [f"=== DETECTED PARAMETER CONFLICTS ({len(conflicts)} — resolve by authority tier: T0 > T1 > T2) ==="]
    for cf in conflicts[:15]:
        if not isinstance(cf, dict):
            continue
        pname = str(cf.get("parameter") or cf.get("param") or "param")
        vals = cf.get("values") or cf.get("candidates") or []
        val_s = "; ".join(str(v) for v in vals[:4]) if isinstance(vals, list) else str(vals)
        line = f"  - {pname}: {val_s[:160]}"
        if sum(len(x) + 1 for x in lines) + len(line) + 1 > max_chars:
            break
        lines.append(line)
    return "\n".join(lines)


def format_clause_cards_index(normative_index: dict[str, Any] | None, max_chars: int = 8500) -> str:
    """Format a compact 1-line-per-card Stage-1 index (<=8.5KB) so ALL <=60 cards are visible inline without read_file."""
    if not isinstance(normative_index, dict):
        return ""
    raw_cards = normative_index.get("clause_cards") or []
    if not raw_cards:
        return ""
    cards = sorted(
        [c for c in raw_cards if isinstance(c, dict)],
        key=lambda c: (int(c.get("tier", 2)), -float(c.get("priority_score", 0.0) or 0.0), str(c.get("card_id", ""))),
    )
    t0_cnt = sum(1 for c in cards if int(c.get("tier", 2)) == 0)
    cf_cnt = len(normative_index.get("param_conflicts") or [])
    tbls = normative_index.get("input_tables") or []
    tbl_hint = ", ".join(
        f"{os.path.basename(str(t.get('file', '')))}({t.get('rows', '?')}r)"
        for t in tbls[:6]
        if isinstance(t, dict)
    )
    lines = [
        f"=== STAGE-1 OBLIGATION-CARD INDEX (total_cards={len(cards)}, tier0={t0_cnt}, param_conflicts={cf_cnt}) ===",
        "ALL cards are listed below. Do NOT call read_file on clause_triage.json. Batch-triage in 1 Python call via "
        "ple_eng.triage_clause_cards('/tmp/ple_harness/stage/clause_triage.json', decisions, register_out_path=...) "
        "or paginate with /tmp/ple_harness/scripts/triage_cli.py.",
    ]
    if tbl_hint:
        lines.append(f"Input tables: {tbl_hint}")
    used = sum(len(x) + 1 for x in lines)
    for c in cards:
        cid = str(c.get("card_id") or "K???")
        t = int(c.get("tier", 2))
        src0 = os.path.basename(str((c.get("source_files") or [""])[0]))[:24]
        loc0 = str((c.get("locators") or [""])[0])[:10]
        src_loc = f"{src0}:{loc0}" if loc0 else src0
        txt = re.sub(r"\s+", " ", str(c.get("summary_text") or "")).strip()[:88]
        entry = f"{cid} [T{t}] {src_loc} | {txt}"
        if used + len(entry) + 1 > max_chars:
            lines.append("... (remaining cards accessible via /tmp/ple_harness/scripts/triage_cli.py show --only-pending)")
            break
        lines.append(entry)
        used += len(entry) + 1
    return "\n".join(lines)


# ==============================================================================
# v23 Host-Side Task-Root Guard, Deterministic Auto-Triage & Rubric Extractor
# ==============================================================================

_HOST_TASK_MARKERS = {
    "task.md", "instruction.md", "instructions.md", "prompt.md",
    "readme.md", "output", "outputs", "project", "submission",
}
_HOST_IGNORE_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache"}
_HOST_NON_TASK_ROOT_SUBDIRS = {
    "project", "inputs", "input", "data", "docs", "documents",
    "references", "reference", "standards", "codes", "output", "outputs", "submission",
}


def resolve_canonical_workdir_local(hint_workdir: str) -> str:
    """Host-side canonical workdir resolver with Hard Task-Root Descent Stop.

    Never descends into `project/` or other input subdirectories when the parent
    already contains `task.md`, `output/`, `project/`, or other task-root markers.
    """
    def _has_marker(dpath: str) -> bool:
        try:
            names = {e.lower() for e in os.listdir(dpath) if not e.startswith(".")}
            return bool(names & _HOST_TASK_MARKERS)
        except Exception:
            return False

    def _descend(base: str, depth: int = 0) -> str:
        cur = os.path.normpath(base)
        if depth >= 2 or not os.path.isdir(cur):
            return cur
        if _has_marker(cur):
            return cur
        try:
            entries = [e for e in sorted(os.listdir(cur)) if not e.startswith(".")]
            vis_dirs = [
                e for e in entries
                if os.path.isdir(os.path.join(cur, e)) and e.lower() not in _HOST_IGNORE_DIRS
            ]
            vis_files = [e for e in entries if os.path.isfile(os.path.join(cur, e))]
            cand_dirs = [e for e in vis_dirs if e.lower() not in _HOST_NON_TASK_ROOT_SUBDIRS]
            marked = [e for e in cand_dirs if _has_marker(os.path.join(cur, e))]
            if len(marked) == 1:
                return _descend(os.path.join(cur, marked[0]), depth + 1)
            if len(cand_dirs) == 1 and not vis_files and len(vis_dirs) == 1:
                return _descend(os.path.join(cur, cand_dirs[0]), depth + 1)
        except Exception:
            pass
        return cur

    if hint_workdir and os.path.isdir(hint_workdir):
        return _descend(hint_workdir)
    return os.path.normpath(hint_workdir or os.getcwd())


_HOST_NORM_RE = re.compile(
    r"\b(?:shall|must|required|minimum|maximum|not\s+exceed|at\s+least|no\s+more\s+than|prohibited|shall\s+not|limit|within)\b",
    re.IGNORECASE,
)
_HOST_NUM_UNIT_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:%|mm|cm|m|ft|in|kA|A|V|kV|kW|kVA|MW|Hz|C|°C|F|°F|psi|kPa|MPa|psf|kip|lb|kg|USD|\$|ohm|Ω)\b",
    re.IGNORECASE,
)


_HOST_HARD_NORM_RE = re.compile(
    r"\b(?:shall\s+not|must\s+not|shall|must|required|mandatory|prohibited|forbidden|"
    r"not\s+exceed|no\s+more\s+than|at\s+least|minimum|maximum|governing|precedence|"
    r"strictly|never|zero\s+tolerance|non-negotiable|comply\s+with)\b|<=|>=|≤|≥",
    re.IGNORECASE,
)
_HOST_SOFT_NORM_RE = re.compile(
    r"\b(?:should|recommended|preferred|preferable|may|optional|advisory|guidance|target|desirable)\b",
    re.IGNORECASE,
)
_HOST_SUPERSEDED_RE = re.compile(
    r"(?:^|[\W_])(?:superseded|obsolete|void|withdrawn|archived|replaced\s+by|do\s+not\s+use)(?:$|[\W_])",
    re.IGNORECASE,
)
_HOST_EDITION_RE = re.compile(
    r"\b(NEC|NFPA\s*\d+|IEC\s*\d+|IEEE\s*\d+|ASME\s*[A-Z0-9\.]+|ACI\s*\d+|AISC\s*\d+|"
    r"ASCE\s*\d+|ASTM\s*[A-Z]\d+|ASHRAE\s*[\d\.]+|IBC|ISO\s*\d+|API\s*\d+|EN\s*\d+|BS\s*\d+)"
    r"\s*[-:,]?\s*(19\d{2}|20\d{2}|Rev\.?\s*\d+)\b",
    re.IGNORECASE,
)
_UNIT_RATIO_TRAPS = (10.0, 100.0, 1000.0, 25.4, 12.0, 3.28084, 2.20462, 6.89476, 1.8)


def extract_dual_conflicts(
    documents: list[dict[str, Any]],
    param_mentions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """v24 Dual Conflict Engine (host-side): detects BOTH Code/Edition-Year conflicts and Unit-Ratio/Scalar conflicts."""
    conflicts: list[dict[str, Any]] = []
    # 1. Edition-year / revision conflicts across documents
    ed_map: dict[str, list[dict[str, Any]]] = {}
    for doc in (documents or []):
        if not isinstance(doc, dict):
            continue
        fname = str(doc.get("file") or doc.get("rel_path") or "")
        tier = int(doc.get("tier", 2))
        text = str(doc.get("text") or doc.get("content") or "")
        is_sup = bool(_HOST_SUPERSEDED_RE.search(fname) or _HOST_SUPERSEDED_RE.search(text[:240]))
        for m in _HOST_EDITION_RE.finditer(text):
            std = re.sub(r"\s+", " ", m.group(1).upper()).strip()
            ed = m.group(2).strip()
            ed_map.setdefault(std, []).append({
                "edition": ed,
                "file": fname,
                "tier": 3 if is_sup else tier,
                "is_superseded_file": is_sup,
                "snippet": text[max(0, m.start() - 40): min(len(text), m.end() + 80)].strip(),
            })
    for std, rows in sorted(ed_map.items()):
        eds = sorted({r["edition"] for r in rows})
        if len(eds) >= 2:
            rows.sort(key=lambda r: (r["tier"], r["file"], r["edition"]))
            conflicts.append({
                "conflict_type": "EDITION_YEAR_CONFLICT",
                "concept": f"edition_{re.sub(r'[^a-z0-9]+', '_', std.lower()).strip('_')}",
                "standard": std,
                "distinct_values": eds,
                "winner_file": rows[0]["file"],
                "winner_tier": rows[0]["tier"],
                "recommended_governing": rows[0],
                "candidates": [{"file": r["file"], "tier": r["tier"], "value": r["edition"]} for r in rows],
            })

    # 2. Unit-normalized & unit-ratio scalar conflicts from param_mentions
    by_key: dict[str, list[dict[str, Any]]] = {}
    for pm in (param_mentions or []):
        if not isinstance(pm, dict):
            continue
        concept = str(pm.get("concept") or pm.get("param") or pm.get("name") or "").strip().lower()
        if not concept:
            continue
        by_key.setdefault(concept, []).append(pm)
    for concept, items in sorted(by_key.items()):
        vals = []
        for it in items:
            try:
                vals.append(float(it.get("value")))
            except (TypeError, ValueError):
                pass
        uniq = sorted({round(v, 6) for v in vals})
        if len(uniq) < 2:
            continue
        min_v, max_v = uniq[0], uniq[-1]
        if abs(max_v - min_v) / max(abs(min_v), abs(max_v), 1e-9) <= 0.01:
            continue
        pos = [abs(v) for v in uniq if abs(v) > 1e-9]
        matched_ratio = None
        if len(pos) >= 2:
            rat = max(pos) / min(pos)
            for trap in _UNIT_RATIO_TRAPS:
                if abs(rat - trap) / trap <= 0.03:
                    matched_ratio = trap
                    break
        items_sorted = sorted(items, key=lambda x: (int(x.get("tier", 2)), str(x.get("file") or "")))
        conflicts.append({
            "conflict_type": "UNIT_RATIO_CONFLICT" if matched_ratio is not None else "PARAM_VALUE_CONFLICT",
            "concept": concept,
            "unit_ratio_factor": matched_ratio,
            "distinct_values": uniq,
            "winner_file": str(items_sorted[0].get("file") or ""),
            "winner_tier": int(items_sorted[0].get("tier", 2)),
            "recommended_governing": items_sorted[0],
            "candidates": [
                {
                    "file": str(it.get("file") or ""),
                    "tier": int(it.get("tier", 2)),
                    "value": it.get("value"),
                    "unit": str(it.get("unit") or ""),
                }
                for it in items_sorted
            ],
        })
    return conflicts


def auto_triage_clause_cards(
    clause_cards: list[dict[str, Any]],
    param_conflicts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """v24 Deterministic Auto-Triage: classifies 100% of cards (0 PENDING) into ACTIVE_HARD/ACTIVE_SOFT/SUPERSEDED/PARAM."""
    superseded_files: set[str] = set()
    for pc in (param_conflicts or []):
        for sf in (pc.get("superseded_files") or []):
            if sf:
                superseded_files.add(str(sf))
        w_file = pc.get("winner_file") or (pc.get("recommended_governing") or {}).get("file")
        w_tier = int(pc.get("winner_tier", (pc.get("recommended_governing") or {}).get("tier", 2)))
        cands = pc.get("candidates") or pc.get("competing_values") or []
        for cand in cands:
            c_file = cand.get("file") or cand.get("source")
            if c_file and c_file != w_file and w_tier < int(cand.get("tier", 2)):
                superseded_files.add(str(c_file))

    triaged: list[dict[str, Any]] = []
    for card in (clause_cards or []):
        c = dict(card)
        src_list = c.get("source_files") if isinstance(c.get("source_files"), list) else []
        c_file = str(c.get("file") or (src_list[0] if src_list else "") or "")
        c_tier = int(c.get("tier", 2))
        c_text = str(c.get("clause_text") or c.get("summary_text") or c.get("text") or "")
        is_override = bool(c.get("is_override", False))
        has_hard_norm = bool(_HOST_HARD_NORM_RE.search(c_text))
        has_soft_norm = bool(_HOST_SOFT_NORM_RE.search(c_text))
        has_num = bool(_HOST_NUM_UNIT_RE.search(c_text) or (c.get("numeric_literals") or []))
        is_sup_doc = bool(_HOST_SUPERSEDED_RE.search(c_file) or _HOST_SUPERSEDED_RE.search(c_text))

        if c_file in superseded_files or is_sup_doc:
            status = "SUPERSEDED"
            severity = "INFO"
            reason = "Lower-precedence or superseded reference overridden by governing project document."
        elif c_tier == 0 or is_override or has_hard_norm:
            status = "ACTIVE_HARD"
            severity = "HARD"
            reason = "Binding normative requirement or Tier-0 project override."
        elif has_soft_norm:
            status = "ACTIVE_SOFT"
            severity = "SOFT"
            reason = "Advisory or preference guidance clause."
        elif has_num:
            status = "PARAM"
            severity = "INFO"
            reason = "Quantitative design parameter or environmental reference value."
        else:
            status = "ACTIVE_SOFT" if c_tier <= 1 else "PARAM"
            severity = "SOFT" if c_tier <= 1 else "INFO"
            reason = "Project-level contextual clause." if c_tier <= 1 else "Informational reference note."

        c["file"] = c_file
        c["clause_text"] = c_text
        c["status"] = status
        c["severity"] = severity
        c["triage_reason"] = reason
        c["auto_triaged"] = True
        triaged.append(c)

    active_hard_n = sum(1 for c in triaged if c["status"] == "ACTIVE_HARD")
    active_soft_n = sum(1 for c in triaged if c["status"] == "ACTIVE_SOFT")
    superseded_n = sum(1 for c in triaged if c["status"] == "SUPERSEDED")
    param_n = sum(1 for c in triaged if c["status"] == "PARAM")
    applied_n = active_hard_n + active_soft_n
    return {
        "version": "v24",
        "total_cards": len(triaged),
        "triaged_count": len(triaged),
        "pending_count": 0,
        "triaged_pct": 100.0,
        "active_hard_count": active_hard_n,
        "active_soft_count": active_soft_n,
        "superseded_count": superseded_n,
        "param_count": param_n,
        "applied_count": applied_n,
        "info_only_count": param_n,
        "cards": triaged,
    }


def render_clause_triage_summary(triage_doc: dict[str, Any], max_bytes: int = 5500) -> str:
    """Render compact <= 5,500 B markdown summary of auto-triaged clause cards (ACTIVE_HARD prioritized first)."""
    cards = triage_doc.get("cards") or []
    ah = int(triage_doc.get("active_hard_count", triage_doc.get("applied_count", 0)) or 0)
    asoft = int(triage_doc.get("active_soft_count", 0) or 0)
    sup = int(triage_doc.get("superseded_count", 0) or 0)
    prm = int(triage_doc.get("param_count", triage_doc.get("info_only_count", 0)) or 0)
    lines = [
        f"# Clause Triage Summary ({ah} ACTIVE_HARD / {asoft} ACTIVE_SOFT / {sup} SUPERSEDED / {prm} PARAM | 0 PENDING)",
        "",
    ]
    prioritized = [c for c in cards if str(c.get("status", "")).upper() in ("ACTIVE_HARD", "APPLIED")]
    prioritized += [c for c in cards if str(c.get("status", "")).upper() == "ACTIVE_SOFT"]
    for c in prioritized:
        cid = str(c.get("card_id") or c.get("id") or "")
        st = str(c.get("status") or "ACTIVE_HARD").upper()
        fl = os.path.basename(str(c.get("file") or ""))
        tx = str(c.get("clause_text") or c.get("summary_text") or c.get("text") or "").replace("\n", " ")[:135]
        row = f"- [{cid}|{st}] ({fl}) {tx}"
        if len(("\n".join(lines) + "\n" + row).encode("utf-8")) > max_bytes - 100:
            lines.append(f"- ... ({ah} ACTIVE_HARD, {asoft} ACTIVE_SOFT total)")
            break
        lines.append(row)
    out = "\n".join(lines)
    if len(out.encode("utf-8")) > max_bytes:
        out = out.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
    return out


def extract_rubric_checklist(task_text: str, source_name: str = "task.md", max_items: int = 40) -> dict[str, Any]:
    """Extract atomic must/shall/deliverable checklist items from task instruction text."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    stop = {"that", "this", "with", "from", "must", "shall", "will", "have", "each", "your", "their", "into", "about", "which", "where", "when"}
    cand_lines: list[str] = []
    for raw_l in (task_text or "").splitlines():
        base_ln = raw_l.strip().lstrip("-*•0123456789.) ").strip()
        if not base_ln:
            continue
        if len(base_ln) <= 260:
            cand_lines.append(base_ln)
        else:
            for sent in re.split(r"(?<=[.!?])\s+", base_ln):
                s = sent.strip()
                if len(s) <= 320:
                    cand_lines.append(s)
                else:
                    for cl in re.split(r";\s+", s):
                        if cl.strip():
                            cand_lines.append(cl.strip()[:320])
    for ln in cand_lines:
        if len(ln) < 16 or len(ln) > 360:
            continue
        if re.search(
            r"\b(?:must|shall|required|include|provide|deliver|submit|contain|show|list|document|explain|calculate|verify|report|summarize|save|return|issue|record|log|close|file|draft|confirm|update|create|route|compute|check|state|cite|review|determine|withhold)\b",
            ln,
            re.IGNORECASE,
        ):
            key = re.sub(r"\W+", " ", ln.lower()).strip()[:90]
            if key in seen:
                continue
            seen.add(key)
            kws = sorted({
                w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", ln)
                if w.lower() not in stop
            })[:8]
            items.append({
                "id": f"RB-{len(items) + 1:02d}",
                "source": source_name,
                "requirement": ln[:220],
                "keywords": kws,
                "status": "PENDING",
            })
            if len(items) >= max_items:
                break
    return {"version": "v24", "count": len(items), "items": items}


# ==============================================================================
# v25: Revision-Trap Detector & Vision-Tiling Budget Planner
# ==============================================================================

_V25_SUPERSEDED_NAME_RE = re.compile(
    r"(?:^|[_\-\s./])(superseded|obsolete|void|deprecated|archived|draft|old)(?:$|[_\-\s./])",
    re.IGNORECASE,
)
_V25_REV_TOKEN_RE = re.compile(
    r"(?:[_\-\s.]|^)(?:rev(?:ision)?|v|ver)[_\-\s.]?(\d+)(?:[_\-\s.]|$)",
    re.IGNORECASE,
)


def detect_revision_traps(files_meta: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect _SUPERSEDED/obsolete/void/draft documents and competing revision-stem pairs.

    Returns structured REVISION_CONFLICT dicts compatible with param_conflicts.json and auto_triage_clause_cards.
    """
    stem_groups: dict[str, list[dict[str, Any]]] = {}
    flagged_sup: set[str] = set()
    for fm in (files_meta or []):
        if isinstance(fm, str):
            rel = fm
            tier = 2
        elif isinstance(fm, dict):
            rel = str(fm.get("rel_path") or fm.get("path") or fm.get("file") or "")
            tier = int(fm.get("tier", 2))
        else:
            continue
        if not rel:
            continue
        base = os.path.basename(rel)
        name_no_ext = os.path.splitext(base)[0]
        is_sup = bool(_V25_SUPERSEDED_NAME_RE.search(rel))
        rm = _V25_REV_TOKEN_RE.search(name_no_ext)
        rev_num = int(rm.group(1)) if rm else None
        norm_stem = _V25_REV_TOKEN_RE.sub("_", name_no_ext)
        norm_stem = _V25_SUPERSEDED_NAME_RE.sub("_", norm_stem)
        norm_stem = re.sub(r"[^a-z0-9]+", "_", norm_stem.lower()).strip("_")
        if is_sup:
            flagged_sup.add(rel)
        if norm_stem:
            stem_groups.setdefault(norm_stem, []).append({
                "file": rel,
                "tier": tier,
                "is_superseded": is_sup,
                "rev_num": rev_num,
            })

    conflicts: list[dict[str, Any]] = []
    for stem, grp in sorted(stem_groups.items()):
        has_sup = any(g["is_superseded"] for g in grp)
        revs = sorted({g["rev_num"] for g in grp if g["rev_num"] is not None})
        if len(grp) >= 2 and (has_sup or len(revs) >= 2):
            grp_sorted = sorted(
                grp,
                key=lambda g: (
                    1 if g["is_superseded"] else 0,
                    -(g["rev_num"] if g["rev_num"] is not None else -1),
                    g["tier"],
                    g["file"],
                ),
            )
            win = grp_sorted[0]
            losers = [g for g in grp_sorted[1:] if g["file"] != win["file"]]
            for ls in losers:
                flagged_sup.add(ls["file"])
            conflicts.append({
                "concept": f"revision_{stem}",
                "conflict_type": "REVISION_CONFLICT",
                "unit": "revision",
                "distinct_values": [g["file"] for g in grp_sorted],
                "recommended_governing": {"file": win["file"], "tier": win["tier"], "rev_num": win["rev_num"]},
                "winner_file": win["file"],
                "winner_tier": win["tier"],
                "superseded_files": [g["file"] for g in losers],
                "candidates": [
                    {
                        "file": g["file"],
                        "tier": 3 if g["file"] in flagged_sup else g["tier"],
                        "value": (
                            f"rev{g['rev_num']}"
                            if g["rev_num"] is not None
                            else ("SUPERSEDED" if g["is_superseded"] else "active")
                        ),
                    }
                    for g in grp_sorted
                ],
            })
        elif len(grp) == 1 and has_sup:
            only = grp[0]
            conflicts.append({
                "concept": f"revision_{stem}",
                "conflict_type": "REVISION_CONFLICT",
                "unit": "revision",
                "distinct_values": [only["file"]],
                "recommended_governing": {"file": "", "tier": 0},
                "winner_file": "",
                "winner_tier": 0,
                "superseded_files": [only["file"]],
                "candidates": [{"file": only["file"], "tier": 3, "value": "SUPERSEDED"}],
            })
    return conflicts


def plan_vision_tiling(
    image_paths: list[str],
    max_images: int = 10,
    max_total_bytes: int = 12 * 1024 * 1024,
    batch_size: int = 4,
) -> dict[str, Any]:
    """Plan a byte- and count-bounded visual inspection schedule for CAD/PDF/drawing images.

    Prioritizes high-signal drawings/schematics/plans/schedules while respecting max_images and max_total_bytes.
    """
    priority_re = re.compile(
        r"(?:plan|layout|schematic|diagram|single[\s_-]?line|riser|section|detail|elevation|schedule|sheet|drawing|pid|p&id|map)",
        re.IGNORECASE,
    )
    ranked: list[tuple[int, int, str]] = []
    for raw_p in (image_paths or []):
        p_str = str(raw_p or "").strip()
        if not p_str:
            continue
        try:
            sz = os.path.getsize(p_str) if os.path.isfile(p_str) else 256 * 1024
        except OSError:
            sz = 256 * 1024
        prio = 0 if priority_re.search(os.path.basename(p_str)) else 1
        ranked.append((prio, sz, p_str))
    ranked.sort(key=lambda x: (x[0], x[1], x[2]))

    selected: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    total_bytes = 0
    cap_imgs = max(1, int(max_images))
    cap_bytes = max(1, int(max_total_bytes))
    for _, sz, p_str in ranked:
        if len(selected) < cap_imgs and (total_bytes + sz <= cap_bytes or not selected):
            selected.append({"path": p_str, "bytes": sz})
            total_bytes += sz
        else:
            dropped.append({"path": p_str, "bytes": sz})

    b_sz = max(1, int(batch_size))
    tile_batches = [
        [item["path"] for item in selected[i : i + b_sz]]
        for i in range(0, len(selected), b_sz)
    ]
    return {
        "selected": [item["path"] for item in selected],
        "dropped": [item["path"] for item in dropped],
        "selected_count": len(selected),
        "dropped_count": len(dropped),
        "total_bytes": total_bytes,
        "max_images": cap_imgs,
        "max_total_bytes": cap_bytes,
        "tile_batches": tile_batches,
    }
r"""harness/audit.py — Non-Empty Deliverable Hard Gate, Typed Deliverable Schema,
Pure-Python Excel Formula-Cache Evaluator & Injector, Proof-Carrying Spec-to-Assert Bijection,
Cross-Artifact Code-of-Record Consistency Gate, Verdict Lattice, and Pre-Red-Team Fact Sheet (v16).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import warnings
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from harness.config import HARNESS_CALC_SHEET, HARNESS_LO_EVAL_DIR, HARNESS_SCRIPTS_DIR, HARNESS_STAGE_DIR
from harness.physics_kernel import ConstraintGraph
from harness.session_io import SessionIO, safe_parse_json_stdout

MAX_SINGLE_FILE_BYTES = 95 * 1024 * 1024
WARN_SINGLE_FILE_BYTES = 80 * 1024 * 1024
MAX_TASK_TOTAL_BYTES = 256 * 1024 * 1024
MAX_TASK_FILES = 2000
MAX_FINAL_MESSAGE_BYTES = 1 * 1024 * 1024
DISCOURAGED_OFFICE_EXTS = {".odt", ".ods", ".odp"}
SECRET_LEAK_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|ghp_[A-Za-z0-9]{36}|AKIA[0-9A-Z]{16}|xox[baprs]-[0-9A-Za-z-]{10,})"
)
_EXCEL_ERR_TOKENS_LOCAL = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "Err:")
_MD_FENCED_JSON_RE = re.compile(r"```json\s*\n(.*?)```", re.IGNORECASE | re.DOTALL)


def _dedupe_ordered(items: list[str]) -> list[str]:
    return list(dict.fromkeys(str(x) for x in items if str(x).strip()))


def _norm_schema_token(val: Any) -> str:
    return re.sub(r"[\s_\-]+", "", str(val or "").strip().lower())


@dataclass
class AuditReport:
    hard_gaps: list[str] = field(default_factory=list)
    soft_warnings: list[str] = field(default_factory=list)
    deliverable_hashes: dict[str, str] = field(default_factory=dict)
    created_or_modified_files: list[str] = field(default_factory=list)
    hygiene_errors: list[str] = field(default_factory=list)
    ssot_mismatches: list[str] = field(default_factory=list)
    excel_errors: list[str] = field(default_factory=list)
    bijection_missing_ids: list[str] = field(default_factory=list)
    bijection_failed_ids: list[str] = field(default_factory=list)
    edition_conflicts: list[str] = field(default_factory=list)
    unverified_formula_cells: list[str] = field(default_factory=list)
    promoted: bool = False
    rolled_back: bool = False
    audit_payload_bytes: int = 0

    @property
    def passed(self) -> bool:
        return (
            len(self.hard_gaps) == 0
            and len(self.edition_conflicts) == 0
            and len(self.created_or_modified_files) > 0
        )


def validate_artifact_hygiene(
    root_dir: str,
    candidate_paths: list[str],
    final_message: str = "",
) -> tuple[list[str], list[str]]:
    """Enforce packaging rules from `artifacts.md`. Returns (hard_hygiene_errors, soft_warnings)."""
    hard_errs: list[str] = []
    warnings_list: list[str] = []
    total_bytes = 0
    seen_casefold: dict[str, str] = {}

    if len(candidate_paths) > MAX_TASK_FILES:
        hard_errs.append(f"ARTIFACT_HYGIENE: {len(candidate_paths)} deliverable files exceeds 2,000 file cap.")

    for raw_p in candidate_paths:
        try:
            raw_p.encode("utf-8")
        except UnicodeEncodeError:
            hard_errs.append(f"ARTIFACT_HYGIENE: non-UTF-8 path {raw_p!r}")
            continue

        if "\\" in raw_p or any(ord(ch) < 32 for ch in raw_p):
            hard_errs.append(f"ARTIFACT_HYGIENE: illegal backslash or control char in path {raw_p!r}")

        rel = os.path.relpath(raw_p, root_dir) if os.path.isabs(raw_p) and raw_p.startswith(root_dir) else raw_p
        segments = [s for s in rel.split("/") if s]
        if any(seg in (".", "..") for seg in segments):
            hard_errs.append(f"ARTIFACT_HYGIENE: illegal '.' or '..' segment in path {raw_p!r}")
        if len(segments) > 64:
            hard_errs.append(f"ARTIFACT_HYGIENE: nesting depth {len(segments)} > 64 for {raw_p!r}")
        if len(rel.encode("utf-8")) > 1024:
            hard_errs.append(f"ARTIFACT_HYGIENE: path length > 1,024 bytes for {raw_p!r}")
        fname = os.path.basename(raw_p)
        if len(fname.encode("utf-8")) > 255:
            hard_errs.append(f"ARTIFACT_HYGIENE: filename > 255 bytes for {raw_p!r}")

        cf = rel.lower()
        if cf in seen_casefold and seen_casefold[cf] != rel:
            hard_errs.append(f"ARTIFACT_HYGIENE: case-insensitive path collision '{seen_casefold[cf]}' vs '{rel}'")
        else:
            seen_casefold[cf] = rel

        if os.path.islink(raw_p):
            hard_errs.append(f"ARTIFACT_HYGIENE: symbolic link forbidden in deliverables: {raw_p}")
            continue
        if not os.path.exists(raw_p):
            continue

        sz = os.path.getsize(raw_p)
        total_bytes += sz
        if sz > MAX_SINGLE_FILE_BYTES:
            hard_errs.append(f"ARTIFACT_HYGIENE: {raw_p} is {sz / (1024*1024):.1f} MiB (> 95 MiB single-file limit)")
        elif sz > WARN_SINGLE_FILE_BYTES:
            warnings_list.append(f"ARTIFACT_HYGIENE: {raw_p} is {sz / (1024*1024):.1f} MiB (approaching 95 MiB cap)")

        ext = os.path.splitext(fname)[1].lower()
        if ext in DISCOURAGED_OFFICE_EXTS:
            warnings_list.append(f"ARTIFACT_HYGIENE: {fname} uses non-extractable format {ext}; prefer .docx/.xlsx/.pptx/.pdf/.md/.csv")

        if sz <= 2 * 1024 * 1024 and ext in (".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".py", ".html", ".xml"):
            try:
                with open(raw_p, "r", encoding="utf-8", errors="ignore") as _sf:
                    content = _sf.read()
                if SECRET_LEAK_RE.search(content):
                    hard_errs.append(f"ARTIFACT_HYGIENE: potential API key / secret token detected in {raw_p}")
            except Exception:
                pass

    if total_bytes > MAX_TASK_TOTAL_BYTES:
        hard_errs.append(f"ARTIFACT_HYGIENE: total deliverables {total_bytes / (1024*1024):.1f} MiB (> 256 MiB task cap)")

    if final_message:
        if len(final_message.encode("utf-8")) > MAX_FINAL_MESSAGE_BYTES:
            warnings_list.append("ARTIFACT_HYGIENE: final_message.md exceeds 1 MiB and will be truncated.")
        if SECRET_LEAK_RE.search(final_message):
            hard_errs.append("ARTIFACT_HYGIENE: potential API key / secret token detected in final_message.md")

    return _dedupe_ordered(hard_errs), _dedupe_ordered(warnings_list)


def _to_float_or_none(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    try:
        s = str(val).strip().replace(",", "").rstrip("%")
        f = float(s)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return None


def _evaluate_numeric_predicate(actual: Any, operator: str, limit: Any) -> tuple[bool | None, str]:
    op = str(operator or "").strip().lower()
    a_f = _to_float_or_none(actual)
    if op in ("<=", "<", ">=", ">", "==", "!="):
        l_f = _to_float_or_none(limit)
        if a_f is not None and l_f is not None:
            tol = 1e-9 * max(1.0, abs(l_f))
            if op == "<=":
                ok = a_f <= l_f + tol
            elif op == "<":
                ok = a_f < l_f - 1e-12
            elif op == ">=":
                ok = a_f >= l_f - tol
            elif op == ">":
                ok = a_f > l_f + 1e-12
            elif op == "==":
                ok = abs(a_f - l_f) <= max(1e-6, 1e-5 * abs(l_f))
            else:
                ok = abs(a_f - l_f) > max(1e-6, 1e-5 * abs(l_f))
            return ok, f"actual={a_f} {op} limit={l_f}"
        if op in ("==", "!=") and actual is not None and limit is not None:
            sa, sl = str(actual).strip().lower(), str(limit).strip().lower()
            ok = (sa == sl) if op == "==" else (sa != sl)
            return ok, f"actual={actual!r} {op} limit={limit!r}"
        return None, "non-numeric operands"
    if op == "within" and isinstance(limit, (list, tuple)) and len(limit) == 2 and a_f is not None:
        lo = _to_float_or_none(limit[0])
        hi = _to_float_or_none(limit[1])
        if lo is not None and hi is not None:
            ok = (lo - 1e-9) <= a_f <= (hi + 1e-9)
            return ok, f"actual={a_f} within [{lo}, {hi}]"
        return None, "invalid within bounds"
    if op == "in" and isinstance(limit, (list, tuple, set)):
        norm_set = {str(x).strip().lower() for x in limit}
        ok = str(actual).strip().lower() in norm_set
        return ok, f"actual={actual!r} in {list(limit)[:8]!r}"
    return None, f"unsupported operator {operator!r}"


def check_spec_to_assert_bijection(
    graph: ConstraintGraph,
    calc_sheet: dict[str, Any] | None,
) -> tuple[list[str], list[str], list[str]]:
    """Proof-carrying Spec-to-Assert Bijection Engine.

    - Supports both list-of-dicts and dict-keyed-by-ID in `calc_sheet.json`.
    - Rejects prose-only attestations (e.g. `{"status": "PASS", "evidence": "..."}` with no numeric
      or structural proof) as `UNVERIFIED_PROSE_ATTESTATION` (hard gap).
    - Deterministically recomputes `passed` from `(actual, operator, limit)` for numeric/inequality
      checks, overriding any self-attested `passed: true`.
    - For `check_type == "structural"`, requires `observed_value`, `expected_value`, and `artifact_path`.
    """
    active_hard = graph.active_nodes(hard_only=True)
    if not active_hard:
        return [], [], []

    if not isinstance(calc_sheet, dict):
        missing = [n.id for n in active_hard]
        return [
            f"BIJECTION_GAP: calc_sheet.json missing/unreadable; {len(missing)} active HARD constraints unasserted ({missing[:15]})."
        ], missing, []

    entries = calc_sheet.get("constraints")
    if entries is None:
        entries = calc_sheet.get("assertions")
    if entries is None:
        entries = []

    by_id: dict[str, dict[str, Any]] = {}
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, dict) and item.get("id"):
                by_id[str(item["id"])] = item
    elif isinstance(entries, dict):
        for cid, item in entries.items():
            if isinstance(item, dict):
                by_id[str(cid)] = item

    hard_gaps: list[str] = []
    missing_ids: list[str] = []
    failed_ids: list[str] = []
    prose_only_ids: list[str] = []
    violation_details: list[str] = []

    for node in active_hard:
        rec = by_id.get(node.id)
        if rec is None:
            missing_ids.append(node.id)
            continue

        check_type = str(rec.get("check_type") or "").strip().lower()
        op = str(rec.get("operator") or node.operator or "").strip()
        has_numeric_proof = (
            rec.get("actual") is not None
            and (rec.get("limit") is not None or node.value is not None)
            and bool(op)
        )
        has_structural_proof = (
            check_type == "structural"
            and rec.get("observed_value") is not None
            and rec.get("expected_value") is not None
            and bool(str(rec.get("artifact_path") or "").strip())
        )

        if has_structural_proof:
            obs = rec.get("observed_value")
            exp = rec.get("expected_value")
            st_op = str(rec.get("operator") or "==").strip()
            recomputed, detail = _evaluate_numeric_predicate(obs, st_op, exp)
            if recomputed is None:
                recomputed = str(obs).strip().lower() == str(exp).strip().lower()
                detail = f"observed={obs!r} vs expected={exp!r}"
            if not recomputed:
                failed_ids.append(node.id)
                violation_details.append(f"{node.id} (structural): {detail} at {rec.get('artifact_path')}")
            continue

        if has_numeric_proof:
            lim = rec.get("limit") if rec.get("limit") is not None else node.value
            recomputed, detail = _evaluate_numeric_predicate(rec.get("actual"), op, lim)
            if recomputed is None:
                prose_only_ids.append(node.id)
                failed_ids.append(node.id)
                violation_details.append(f"{node.id}: UNVERIFIED_PROSE_ATTESTATION ({detail})")
            elif not recomputed:
                failed_ids.append(node.id)
                violation_details.append(f"{node.id}: numeric check FAILED ({detail})")
            continue

        # Prose-only attestation (e.g. {"status": "PASS", "evidence": "..."} or bare {"passed": true})
        prose_only_ids.append(node.id)
        failed_ids.append(node.id)
        violation_details.append(
            f"{node.id}: UNVERIFIED_PROSE_ATTESTATION (requires numeric actual/operator/limit or structural observed_value/expected_value/artifact_path)"
        )

    if missing_ids:
        hard_gaps.append(f"SPEC_TO_ASSERT_BIJECTION_MISSING: Active HARD IDs missing from calc_sheet.json: {missing_ids[:20]}")
    if prose_only_ids:
        hard_gaps.append(
            f"UNVERIFIED_PROSE_ATTESTATION: Prose-only assertions rejected for {prose_only_ids[:20]}; "
            "provide numeric {actual, operator, limit} or structural {check_type:'structural', observed_value, expected_value, artifact_path}."
        )
    non_prose_failed = [cid for cid in failed_ids if cid not in prose_only_ids]
    if non_prose_failed:
        hard_gaps.append(
            f"SPEC_TO_ASSERT_BIJECTION_FAILED: Active HARD IDs failed recomputed proof: {non_prose_failed[:20]} "
            f"| details: {'; '.join(violation_details[:8])}"
        )
    return hard_gaps, missing_ids, failed_ids


# ── Cross-Artifact Code-of-Record Consistency Gate (100% general, zero hardcoded standards) ──

_CODE_EDITION_RE = re.compile(
    r"\b([A-Z]{2,8}(?:[/&-][A-Z]{2,6})?)\s+"
    r"([A-Z]?\d{1,5}(?:[.-]\d{1,4}){0,2})"
    r"(?:\s*[-:,/(]?\s*(?:Edition|Ed\.?|Rev\.?)?\s*((?:19|20)\d{2})\b)",
)
_CODE_YEAR_PAREN_RE = re.compile(
    r"\b((?:19|20)\d{2})\s+([A-Z]{2,8})\s+([A-Z]?\d{1,5}(?:[.-]\d{1,4}){0,2})\b"
)
_SUPERSEDED_CONTEXT_RE = re.compile(
    r"\b(?:supersed(?:ed|es|ing)?|replac(?:ed|es|ing)?|prior|previous|obsolete|deprecated|instead\s+of|not\s+(?:the\s+)?(?:19|20)\d{2}|older\s+edition)\b",
    re.IGNORECASE,
)
_NON_STANDARD_PREFIXES = {
    "HTTP", "HTTPS", "UTF", "ISO8601", "SHA", "MD5", "PAGE", "TABLE", "FIGURE",
    "FIG", "STEP", "ROW", "COL", "ITEM", "PART", "UNIT", "LINE", "FILE", "DATE",
    "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC",
    "USD", "EUR", "GBP", "INR", "TOTAL", "COST", "PHASE", "STAGE", "TURN", "TEST",
}


def check_code_edition_consistency(artifacts_text: dict[str, str]) -> list[str]:
    """Extract generic `<STANDARD> <NUMBER> <YYYY>` citations across artifacts and flag edition conflicts."""
    editions_by_std: dict[str, dict[str, set[str]]] = {}

    for src_name, raw_text in (artifacts_text or {}).items():
        if not raw_text:
            continue
        for sent in re.split(r"(?<=[.!?\n])\s+", str(raw_text)):
            if not sent or len(sent) > 2000:
                sent = sent[:2000]
            if _SUPERSEDED_CONTEXT_RE.search(sent):
                continue
            for m in _CODE_EDITION_RE.finditer(sent):
                org = m.group(1).strip().upper()
                num = m.group(2).strip().upper()
                yr = m.group(3).strip()
                if org in _NON_STANDARD_PREFIXES:
                    continue
                if not (1950 <= int(yr) <= 2035):
                    continue
                key = f"{org} {num}"
                editions_by_std.setdefault(key, {}).setdefault(yr, set()).add(src_name)
            for m in _CODE_YEAR_PAREN_RE.finditer(sent):
                yr = m.group(1).strip()
                org = m.group(2).strip().upper()
                num = m.group(3).strip().upper()
                if org in _NON_STANDARD_PREFIXES:
                    continue
                if not (1950 <= int(yr) <= 2035):
                    continue
                key = f"{org} {num}"
                editions_by_std.setdefault(key, {}).setdefault(yr, set()).add(src_name)

    conflicts: list[str] = []
    for std_key, yr_map in sorted(editions_by_std.items()):
        if len(yr_map) > 1:
            ed_desc = ", ".join(
                f"{yr} ({', '.join(sorted(srcs)[:3])})"
                for yr, srcs in sorted(yr_map.items())
            )
            conflicts.append(
                f"CODE_EDITION_CONFLICT: '{std_key}' cited with conflicting editions across artifacts: {ed_desc}"
            )
    return conflicts


# ── Verdict Lattice (Single Source of Truth for final_message.md) ──

def normalize_pct(val: float | int | None, target: str = "ratio") -> float | None:
    """Canonical percentage/ratio normalizer (target='ratio' -> [0.0, 1.0], target='pct' -> [0.0, 100.0])."""
    if val is None or isinstance(val, bool):
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    ratio = (v / 100.0) if v > 1.0 else v
    ratio = max(0.0, min(1.0, ratio))
    if str(target).strip().lower() == "pct":
        return round(ratio * 100.0, 2)
    return round(ratio, 4)


def compute_verdict_lattice(
    hard_gaps: list[str] | None = None,
    edition_conflicts: list[str] | None = None,
    unverified_constraints: int = 0,
    redteam_verdict: str = "PASS",
    deliverables_count: int = 0,
    archive_ok: bool = True,
    verifier_passed: bool | None = None,
    verifier_mutation_killed: bool | None = None,
) -> dict[str, Any]:
    """Deterministic Verdict Lattice: prevents celebratory PASS prose when any hard gate failed."""
    blockers: list[str] = []
    hg = list(hard_gaps or [])
    ec = list(edition_conflicts or [])
    rt = str(redteam_verdict or "").strip().upper()

    if deliverables_count < 1:
        blockers.append("ZERO_DELIVERABLES_WRITTEN")
    if not archive_ok:
        blockers.append("ARCHIVE_INTEGRITY_FAILED")
    if hg:
        blockers.append(f"HARD_GAPS({len(hg)})")
    if ec:
        blockers.append(f"CODE_EDITION_CONFLICTS({len(ec)})")
    if int(unverified_constraints or 0) > 0:
        blockers.append(f"UNVERIFIED_CONSTRAINTS({int(unverified_constraints)})")
    if rt and rt not in ("PASS", "SKIPPED"):
        blockers.append(f"REDTEAM_VERDICT={rt}")
    if verifier_passed is False:
        blockers.append("VERIFIER_FAILED")
    if verifier_mutation_killed is False:
        blockers.append("VERIFIER_MUTATION_SURVIVED")

    if not blockers:
        verdict = "PASS"
    elif (
        deliverables_count < 1
        or not archive_ok
        or rt == "FAIL"
        or verifier_passed is False
        or verifier_mutation_killed is False
    ):
        verdict = "FAIL"
    else:
        verdict = "GAPS_REMAINING"

    return {
        "verdict": verdict,
        "can_claim_pass": verdict == "PASS",
        "blocking_reasons": blockers,
    }


# ── Pure-Python Excel Formula-Cache Evaluator & XML <v> Injector ──

_XLSX_EVAL_CORE = r'''
import math as _m, re as _re, zipfile as _zf, xml.etree.ElementTree as _ET

_XL_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_XL_ERRS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "Err:")

class _XlErr(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

class _XlUnsupported(Exception):
    pass

def _col_to_idx(col_str):
    idx = 0
    for ch in col_str.upper():
        idx = idx * 26 + (ord(ch) - 64)
    return idx

def _idx_to_col(idx):
    out = []
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        out.append(chr(65 + rem))
    return "".join(reversed(out))

def _parse_ref(ref):
    m = _re.fullmatch(r"\$?([A-Za-z]{1,3})\$?(\d+)", ref.strip())
    if not m:
        raise _XlErr("#REF!")
    return _col_to_idx(m.group(1)), int(m.group(2))

def _tokenize_xl(expr):
    tokens = []
    i, n = 0, len(expr)
    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue
        if ch == '"':
            j = i + 1
            buf = []
            while j < n:
                if expr[j] == '"':
                    if j + 1 < n and expr[j + 1] == '"':
                        buf.append('"')
                        j += 2
                    else:
                        j += 1
                        break
                else:
                    buf.append(expr[j])
                    j += 1
            tokens.append(("STR", "".join(buf)))
            i = j
            continue
        if ch == "'":
            j = i + 1
            buf = []
            while j < n:
                if expr[j] == "'":
                    if j + 1 < n and expr[j + 1] == "'":
                        buf.append("'")
                        j += 2
                    else:
                        j += 1
                        break
                else:
                    buf.append(expr[j])
                    j += 1
            if j < n and expr[j] == "!":
                j += 1
                m = _re.match(r"\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?", expr[j:])
                if m:
                    tokens.append(("REF", f"{''.join(buf)}!{m.group(0)}"))
                    i = j + len(m.group(0))
                    continue
            raise _XlErr("#REF!")
        if ch == "#":
            m = _re.match(r"#[A-Za-z0-9/]+[!?]?", expr[i:])
            if m:
                tokens.append(("ERR", m.group(0).upper()))
                i += len(m.group(0))
                continue
        if expr[i:i+2] in ("<=", ">=", "<>"):
            tokens.append(("OP", expr[i:i+2]))
            i += 2
            continue
        if ch in "+-*/^%&=<>,()":
            tokens.append(("OP" if ch in "+-*/^%&=<>" else ch, ch))
            i += 1
            continue
        m_num = _re.match(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", expr[i:])
        if m_num:
            tokens.append(("NUM", float(m_num.group(0))))
            i += len(m_num.group(0))
            continue
        m_sref = _re.match(r"([A-Za-z0-9_.]+)!(\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?)", expr[i:])
        if m_sref:
            tokens.append(("REF", f"{m_sref.group(1)}!{m_sref.group(2)}"))
            i += len(m_sref.group(0))
            continue
        m_rng = _re.match(r"\$?[A-Za-z]{1,3}\$?\d+:\$?[A-Za-z]{1,3}\$?\d+", expr[i:])
        if m_rng:
            tokens.append(("REF", m_rng.group(0)))
            i += len(m_rng.group(0))
            continue
        m_id = _re.match(r"\$?[A-Za-z_][A-Za-z0-9_.$]*", expr[i:])
        if m_id:
            w = m_id.group(0)
            wu = w.upper()
            j = i + len(w)
            if j < n and expr[j] == "(":
                tokens.append(("FUNC", wu))
            elif wu in ("TRUE", "FALSE"):
                tokens.append(("BOOL", wu == "TRUE"))
            elif _re.fullmatch(r"\$?[A-Za-z]{1,3}\$?\d+", w):
                tokens.append(("REF", w))
            else:
                tokens.append(("IDENT", w))
            i = j
            continue
        raise _XlUnsupported(f"token:{ch}")
    return tokens

def _to_num(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        if any(e in v for e in _XL_ERRS):
            raise _XlErr(v)
        try:
            return float(v.replace(",", "").strip())
        except Exception:
            raise _XlErr("#VALUE!")
    raise _XlErr("#VALUE!")

def _flatten_nums(args):
    out = []
    for a in args:
        if isinstance(a, list):
            for row in a:
                if isinstance(row, list):
                    for cell in row:
                        if isinstance(cell, (int, float)) and not isinstance(cell, bool):
                            out.append(float(cell))
                elif isinstance(row, (int, float)) and not isinstance(row, bool):
                    out.append(float(row))
        elif isinstance(a, (int, float)) and not isinstance(a, bool):
            out.append(float(a))
        elif isinstance(a, str) and a.strip():
            try:
                out.append(float(a.strip()))
            except Exception:
                pass
    return out

def _flatten_all(args):
    out = []
    for a in args:
        if isinstance(a, list):
            for row in a:
                if isinstance(row, list):
                    out.extend(row)
                else:
                    out.append(row)
        else:
            out.append(a)
    return out

def evaluate_and_cache_xlsx_formulas(path, write_back=True):
    """Pure-Python Excel formula evaluator and <v> cache injector preserving <f> verbatim."""
    excel_errors = []
    unverified_cells = []
    cached_count = 0
    modified = False

    if not _zf.is_zipfile(path):
        return {"cached_cells": 0, "excel_errors": [f"{path}: invalid xlsx archive"], "unverified_formula_cells": [], "modified": False}

    with _zf.ZipFile(path, "r") as zf:
        names = zf.namelist()
        raw_files = {n: zf.read(n) for n in names}

    shared_strings = []
    if "xl/sharedStrings.xml" in raw_files:
        sroot = _ET.fromstring(raw_files["xl/sharedStrings.xml"])
        for si in sroot.iter():
            if si.tag.endswith("}si") or si.tag == "si":
                shared_strings.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"))

    rels_map = {}
    if "xl/_rels/workbook.xml.rels" in raw_files:
        rroot = _ET.fromstring(raw_files["xl/_rels/workbook.xml.rels"])
        for rel in rroot.iter():
            if rel.tag.endswith("}Relationship") or rel.tag == "Relationship":
                rid = rel.attrib.get("Id", "")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if not tgt.startswith("xl/"):
                    tgt = "xl/" + tgt
                rels_map[rid] = tgt

    sheet_targets = {}
    if "xl/workbook.xml" in raw_files:
        wbroot = _ET.fromstring(raw_files["xl/workbook.xml"])
        for sh in wbroot.iter():
            if sh.tag.endswith("}sheet") or sh.tag == "sheet":
                sname = sh.attrib.get("name", "")
                rid = ""
                for ak, av in sh.attrib.items():
                    if ak.endswith("}id") or ak == "r:id":
                        rid = av
                        break
                tgt = rels_map.get(rid, "")
                if sname and tgt in raw_files:
                    sheet_targets[sname] = tgt

    if not sheet_targets:
        for n in sorted(names):
            if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"):
                sheet_targets[n] = n

    sheet_roots = {}
    cells = {}       # (sheet, ref_upper) -> value
    formulas = {}    # (sheet, ref_upper) -> formula_str
    cell_elems = {}  # (sheet, ref_upper) -> Element

    for sname, tgt in sheet_targets.items():
        root = _ET.fromstring(raw_files[tgt])
        sheet_roots[sname] = root
        for c_el in root.iter():
            if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                continue
            ref = (c_el.attrib.get("r") or "").upper()
            if not ref:
                continue
            cell_elems[(sname, ref)] = c_el
            ctype = c_el.attrib.get("t", "")
            f_el = None
            v_el = None
            is_el = None
            for ch in c_el:
                if ch.tag.endswith("}f") or ch.tag == "f":
                    f_el = ch
                elif ch.tag.endswith("}v") or ch.tag == "v":
                    v_el = ch
                elif ch.tag.endswith("}is") or ch.tag == "is":
                    is_el = ch
            if f_el is not None and (f_el.text or "").strip():
                formulas[(sname, ref)] = (f_el.text or "").strip()
            val = None
            if v_el is not None and v_el.text is not None:
                vt = v_el.text
                if ctype == "s" and vt.isdigit() and int(vt) < len(shared_strings):
                    val = shared_strings[int(vt)]
                elif ctype == "b":
                    val = (vt == "1")
                elif ctype in ("str", "e"):
                    val = vt
                else:
                    try:
                        val = float(vt) if ("." in vt or "e" in vt.lower()) else int(vt)
                    except Exception:
                        val = vt
            elif is_el is not None:
                val = "".join(t.text or "" for t in is_el.iter() if t.tag.endswith("}t") or t.tag == "t")
            cells[(sname, ref)] = val

    sheet_name_lookup = {k.lower(): k for k in sheet_targets}
    eval_cache = {}
    visiting = set()

    def _get_cell(sname, ref):
        key = (sname, ref.upper().replace("$", ""))
        if key in formulas:
            return _eval_cell(key[0], key[1])
        return cells.get(key)

    def _get_range(default_sheet, ref_tok):
        if "!" in ref_tok:
            sh_raw, coord = ref_tok.split("!", 1)
            sh = sheet_name_lookup.get(sh_raw.strip("'").lower())
            if sh is None:
                raise _XlErr("#REF!")
        else:
            sh, coord = default_sheet, ref_tok
        if ":" not in coord:
            return _get_cell(sh, coord)
        p1, p2 = coord.split(":", 1)
        c1, r1 = _parse_ref(p1)
        c2, r2 = _parse_ref(p2)
        if c1 > c2: c1, c2 = c2, c1
        if r1 > r2: r1, r2 = r2, r1
        if (c2 - c1 + 1) * (r2 - r1 + 1) > 50000:
            raise _XlUnsupported("range_too_large")
        matrix = []
        for rr in range(r1, r2 + 1):
            row_vals = []
            for cc in range(c1, c2 + 1):
                row_vals.append(_get_cell(sh, f"{_idx_to_col(cc)}{rr}"))
            matrix.append(row_vals)
        return matrix

    def _call_func(fname, args):
        fn = fname.upper()
        if fn == "SUM":
            return sum(_flatten_nums(args))
        if fn == "AVERAGE":
            ns = _flatten_nums(args)
            if not ns:
                raise _XlErr("#DIV/0!")
            return sum(ns) / len(ns)
        if fn == "COUNT":
            return float(len(_flatten_nums(args)))
        if fn == "COUNTA":
            return float(sum(1 for x in _flatten_all(args) if x is not None and x != ""))
        if fn == "MIN":
            ns = _flatten_nums(args)
            return min(ns) if ns else 0.0
        if fn == "MAX":
            ns = _flatten_nums(args)
            return max(ns) if ns else 0.0
        if fn == "SUMPRODUCT":
            if not args:
                return 0.0
            vecs = [[_to_num(x) for x in _flatten_all([a])] for a in args]
            n = len(vecs[0])
            if any(len(v) != n for v in vecs):
                raise _XlErr("#VALUE!")
            tot = 0.0
            for idx in range(n):
                prod = 1.0
                for v in vecs:
                    prod *= v[idx]
                tot += prod
            return tot
        if fn == "IF":
            if len(args) < 2:
                raise _XlErr("#VALUE!")
            cond = bool(args[0]) if isinstance(args[0], bool) else (_to_num(args[0]) != 0.0)
            return args[1] if cond else (args[2] if len(args) >= 3 else False)
        if fn == "AND":
            vals = _flatten_all(args)
            return all(bool(v) if isinstance(v, bool) else (_to_num(v) != 0.0) for v in vals if v is not None)
        if fn == "OR":
            vals = _flatten_all(args)
            return any(bool(v) if isinstance(v, bool) else (_to_num(v) != 0.0) for v in vals if v is not None)
        if fn == "NOT":
            v = args[0] if args else False
            return not (bool(v) if isinstance(v, bool) else (_to_num(v) != 0.0))
        if fn == "SQRT":
            x = _to_num(args[0])
            if x < 0:
                raise _XlErr("#NUM!")
            return _m.sqrt(x)
        if fn == "POWER":
            return _m.pow(_to_num(args[0]), _to_num(args[1]))
        if fn == "ABS":
            return abs(_to_num(args[0]))
        if fn == "ROUND":
            return round(_to_num(args[0]), int(_to_num(args[1])))
        if fn == "ROUNDUP":
            x = _to_num(args[0]); d = int(_to_num(args[1])); f = 10 ** d
            return (_m.ceil(x * f) / f) if x >= 0 else (_m.floor(x * f) / f)
        if fn == "ROUNDDOWN":
            x = _to_num(args[0]); d = int(_to_num(args[1])); f = 10 ** d
            return (_m.floor(x * f) / f) if x >= 0 else (_m.ceil(x * f) / f)
        if fn == "INT":
            return float(_m.floor(_to_num(args[0])))
        if fn == "EXP":
            return _m.exp(_to_num(args[0]))
        if fn == "LN":
            x = _to_num(args[0])
            if x <= 0: raise _XlErr("#NUM!")
            return _m.log(x)
        if fn == "LOG10":
            x = _to_num(args[0])
            if x <= 0: raise _XlErr("#NUM!")
            return _m.log10(x)
        if fn == "PI":
            return _m.pi
        if fn == "INDEX":
            arr = args[0]
            r_idx = int(_to_num(args[1])) if len(args) >= 2 else 1
            c_idx = int(_to_num(args[2])) if len(args) >= 3 else 1
            if not isinstance(arr, list):
                return arr
            if r_idx < 1 or r_idx > len(arr):
                raise _XlErr("#REF!")
            row = arr[r_idx - 1]
            if isinstance(row, list):
                if c_idx < 1 or c_idx > len(row):
                    raise _XlErr("#REF!")
                return row[c_idx - 1]
            return row
        if fn == "MATCH":
            target = args[0]
            arr = _flatten_all([args[1]])
            mtype = int(_to_num(args[2])) if len(args) >= 3 else 1
            if mtype == 0:
                for i, v in enumerate(arr, 1):
                    if v == target or (isinstance(v, str) and isinstance(target, str) and v.lower() == target.lower()):
                        return float(i)
                    try:
                        if _to_num(v) == _to_num(target):
                            return float(i)
                    except Exception:
                        pass
                raise _XlErr("#N/A")
            tnum = _to_num(target)
            best = None
            for i, v in enumerate(arr, 1):
                try:
                    vn = _to_num(v)
                except Exception:
                    continue
                if mtype > 0 and vn <= tnum:
                    best = float(i)
                elif mtype < 0 and vn >= tnum:
                    best = float(i)
            if best is None:
                raise _XlErr("#N/A")
            return best
        if fn == "VLOOKUP":
            target = args[0]
            table = args[1]
            col_i = int(_to_num(args[2]))
            approx = bool(args[3]) if len(args) >= 4 else True
            if not isinstance(table, list) or col_i < 1:
                raise _XlErr("#VALUE!")
            matched_row = None
            for row in table:
                if not isinstance(row, list) or not row:
                    continue
                k = row[0]
                if not approx:
                    if k == target or (isinstance(k, str) and isinstance(target, str) and k.lower() == target.lower()):
                        matched_row = row
                        break
                    try:
                        if _to_num(k) == _to_num(target):
                            matched_row = row
                            break
                    except Exception:
                        pass
                else:
                    try:
                        if _to_num(k) <= _to_num(target):
                            matched_row = row
                    except Exception:
                        pass
            if matched_row is None:
                raise _XlErr("#N/A")
            if col_i > len(matched_row):
                raise _XlErr("#REF!")
            return matched_row[col_i - 1]
        if fn == "XLOOKUP":
            target = args[0]
            lookup_arr = _flatten_all([args[1]])
            return_arr = _flatten_all([args[2]])
            if_not_found = args[3] if len(args) >= 4 else None
            match_mode = int(_to_num(args[4])) if len(args) >= 5 else 0
            best_idx = None
            for i_x, lv in enumerate(lookup_arr):
                if match_mode == 0:
                    if lv == target or (isinstance(lv, str) and isinstance(target, str) and lv.lower() == target.lower()):
                        best_idx = i_x
                        break
                    try:
                        if _to_num(lv) == _to_num(target):
                            best_idx = i_x
                            break
                    except Exception:
                        pass
                elif match_mode == -1:
                    try:
                        if _to_num(lv) <= _to_num(target):
                            best_idx = i_x
                    except Exception:
                        pass
                elif match_mode == 1:
                    try:
                        if _to_num(lv) >= _to_num(target):
                            best_idx = i_x
                            break
                    except Exception:
                        pass
            if best_idx is None:
                if if_not_found is not None:
                    return if_not_found
                raise _XlErr("#N/A")
            if best_idx >= len(return_arr):
                raise _XlErr("#REF!")
            return return_arr[best_idx]
        if fn in ("SUMIFS", "COUNTIFS", "AVERAGEIFS", "MAXIFS", "MINIFS", "SUMIF", "COUNTIF", "AVERAGEIF"):
            def _match_crit(val, crit):
                if isinstance(crit, str):
                    cs = crit.strip()
                    for op_s, fn_op in ((">=", lambda a, b: a >= b), ("<=", lambda a, b: a <= b), ("<>", lambda a, b: a != b), (">", lambda a, b: a > b), ("<", lambda a, b: a < b), ("=", lambda a, b: a == b)):
                        if cs.startswith(op_s):
                            rhs = cs[len(op_s):].strip()
                            try:
                                return fn_op(_to_num(val), float(rhs))
                            except Exception:
                                return fn_op(str(val).lower(), rhs.lower())
                    return str(val).lower() == cs.lower()
                if val == crit:
                    return True
                try:
                    return _to_num(val) == _to_num(crit)
                except Exception:
                    return False

            if fn == "COUNTIF":
                rng = _flatten_all([args[0]])
                return float(sum(1 for v in rng if _match_crit(v, args[1])))
            if fn in ("SUMIF", "AVERAGEIF"):
                cr_rng = _flatten_all([args[0]])
                val_rng = _flatten_all([args[2]]) if len(args) >= 3 else cr_rng
                matched = []
                for i_s, cv in enumerate(cr_rng):
                    if _match_crit(cv, args[1]) and i_s < len(val_rng):
                        try:
                            matched.append(_to_num(val_rng[i_s]))
                        except Exception:
                            pass
                if fn == "SUMIF":
                    return float(sum(matched))
                if not matched:
                    raise _XlErr("#DIV/0!")
                return float(sum(matched) / len(matched))
            if fn == "COUNTIFS":
                pairs = [(_flatten_all([args[k]]), args[k + 1]) for k in range(0, len(args) - 1, 2)]
                n_len = len(pairs[0][0]) if pairs else 0
                cnt = 0
                for idx_r in range(n_len):
                    if all(idx_r < len(pr[0]) and _match_crit(pr[0][idx_r], pr[1]) for pr in pairs):
                        cnt += 1
                return float(cnt)
            val_rng = _flatten_all([args[0]])
            pairs = [(_flatten_all([args[k]]), args[k + 1]) for k in range(1, len(args) - 1, 2)]
            matched = []
            for idx_r, vv in enumerate(val_rng):
                if all(idx_r < len(pr[0]) and _match_crit(pr[0][idx_r], pr[1]) for pr in pairs):
                    try:
                        matched.append(_to_num(vv))
                    except Exception:
                        pass
            if fn == "SUMIFS":
                return float(sum(matched))
            if fn == "AVERAGEIFS":
                if not matched:
                    raise _XlErr("#DIV/0!")
                return float(sum(matched) / len(matched))
            if fn == "MAXIFS":
                return float(max(matched)) if matched else 0.0
            if fn == "MINIFS":
                return float(min(matched)) if matched else 0.0
        if fn == "CEILING":
            v_c = _to_num(args[0])
            sig = _to_num(args[1]) if len(args) >= 2 else 1.0
            if sig == 0:
                return 0.0
            return float(math.ceil(v_c / sig) * sig)
        if fn == "FLOOR":
            v_f = _to_num(args[0])
            sig = _to_num(args[1]) if len(args) >= 2 else 1.0
            if sig == 0:
                raise _XlErr("#DIV/0!")
            return float(math.floor(v_f / sig) * sig)
        if fn == "NPV":
            rate = _to_num(args[0])
            cfs = _flatten_nums(args[1:])
            return float(sum(cf / ((1.0 + rate) ** (t + 1)) for t, cf in enumerate(cfs)))
        if fn == "PMT":
            rate = _to_num(args[0])
            nper = _to_num(args[1])
            pv = _to_num(args[2])
            fv = _to_num(args[3]) if len(args) >= 4 else 0.0
            pmt_type = int(_to_num(args[4])) if len(args) >= 5 else 0
            if nper == 0:
                raise _XlErr("#NUM!")
            if abs(rate) < 1e-12:
                return float(-(pv + fv) / nper)
            pvif = (1.0 + rate) ** nper
            pmt = -(rate * (pv * pvif + fv)) / ((pvif - 1.0) * (1.0 + rate * pmt_type))
            return float(pmt)
        if fn == "IRR":
            cfs = _flatten_nums([args[0]])
            guess = _to_num(args[1]) if len(args) >= 2 else 0.1
            r = guess
            for _ in range(100):
                f_val = sum(cf / ((1.0 + r) ** t) for t, cf in enumerate(cfs))
                df_val = sum(-t * cf / ((1.0 + r) ** (t + 1)) for t, cf in enumerate(cfs) if t > 0)
                if abs(df_val) < 1e-15:
                    break
                r_next = r - f_val / df_val
                if abs(r_next - r) < 1e-9:
                    return float(r_next)
                r = r_next
            return float(r)
        raise _XlUnsupported(f"func:{fn}")

    class _Parser:
        def __init__(self, toks, sh):
            self.toks = toks
            self.sh = sh
            self.pos = 0

        def peek(self):
            return self.toks[self.pos] if self.pos < len(self.toks) else None

        def consume(self):
            t = self.toks[self.pos]
            self.pos += 1
            return t

        def parse_expr(self):
            return self.parse_cmp()

        def parse_cmp(self):
            left = self.parse_concat()
            while self.peek() and self.peek()[0] == "OP" and self.peek()[1] in ("=", "<>", "<", "<=", ">", ">="):
                op = self.consume()[1]
                right = self.parse_concat()
                if op == "=":
                    left = (left == right) if (isinstance(left, str) or isinstance(right, str)) else (_to_num(left) == _to_num(right))
                elif op == "<>":
                    left = (left != right) if (isinstance(left, str) or isinstance(right, str)) else (_to_num(left) != _to_num(right))
                elif op == "<":
                    left = _to_num(left) < _to_num(right)
                elif op == "<=":
                    left = _to_num(left) <= _to_num(right)
                elif op == ">":
                    left = _to_num(left) > _to_num(right)
                elif op == ">=":
                    left = _to_num(left) >= _to_num(right)
            return left

        def parse_concat(self):
            left = self.parse_add()
            while self.peek() and self.peek()[0] == "OP" and self.peek()[1] == "&":
                self.consume()
                right = self.parse_add()
                left = f"{'' if left is None else left}{'' if right is None else right}"
            return left

        def parse_add(self):
            left = self.parse_mul()
            while self.peek() and self.peek()[0] == "OP" and self.peek()[1] in ("+", "-"):
                op = self.consume()[1]
                right = self.parse_mul()
                left = (_to_num(left) + _to_num(right)) if op == "+" else (_to_num(left) - _to_num(right))
            return left

        def parse_mul(self):
            left = self.parse_pow()
            while self.peek() and self.peek()[0] == "OP" and self.peek()[1] in ("*", "/"):
                op = self.consume()[1]
                right = self.parse_pow()
                if op == "*":
                    left = _to_num(left) * _to_num(right)
                else:
                    d = _to_num(right)
                    if d == 0.0:
                        raise _XlErr("#DIV/0!")
                    left = _to_num(left) / d
            return left

        def parse_pow(self):
            left = self.parse_unary()
            if self.peek() and self.peek()[0] == "OP" and self.peek()[1] == "^":
                self.consume()
                right = self.parse_pow()
                left = _m.pow(_to_num(left), _to_num(right))
            return left

        def parse_unary(self):
            if self.peek() and self.peek()[0] == "OP" and self.peek()[1] in ("+", "-"):
                op = self.consume()[1]
                val = self.parse_unary()
                return _to_num(val) if op == "+" else -_to_num(val)
            val = self.parse_primary()
            while self.peek() and self.peek()[0] == "OP" and self.peek()[1] == "%":
                self.consume()
                val = _to_num(val) / 100.0
            return val

        def parse_primary(self):
            tok = self.peek()
            if tok is None:
                raise _XlErr("#VALUE!")
            tt, tv = tok
            if tt == "NUM":
                self.consume(); return tv
            if tt == "STR":
                self.consume(); return tv
            if tt == "BOOL":
                self.consume(); return tv
            if tt == "ERR":
                self.consume(); raise _XlErr(tv)
            if tt == "REF":
                self.consume(); return _get_range(self.sh, tv)
            if tt == "(":
                self.consume()
                val = self.parse_expr()
                if self.peek() and self.peek()[0] == ")":
                    self.consume()
                return val
            if tt == "FUNC":
                fn = self.consume()[1]
                if not (self.peek() and self.peek()[0] == "("):
                    raise _XlErr("#NAME?")
                self.consume()
                if fn in ("IFERROR", "IFNA"):
                    # Lazy second arg evaluation
                    try:
                        v1 = self.parse_expr()
                    except _XlErr:
                        v1 = None
                        # skip to comma
                        depth = 0
                        while self.peek():
                            t = self.peek()[0]
                            if t == "(": depth += 1
                            elif t == ")":
                                if depth == 0: break
                                depth -= 1
                            elif t == "," and depth == 0:
                                break
                            self.consume()
                        if self.peek() and self.peek()[0] == ",":
                            self.consume()
                            v2 = self.parse_expr()
                            if self.peek() and self.peek()[0] == ")":
                                self.consume()
                            return v2
                        raise _XlErr("#VALUE!")
                    if self.peek() and self.peek()[0] == ",":
                        self.consume()
                        depth = 0
                        while self.peek():
                            t = self.peek()[0]
                            if t == "(": depth += 1
                            elif t == ")":
                                if depth == 0: break
                                depth -= 1
                            self.consume()
                    if self.peek() and self.peek()[0] == ")":
                        self.consume()
                    return v1
                args = []
                if not (self.peek() and self.peek()[0] == ")"):
                    while True:
                        args.append(self.parse_expr())
                        if self.peek() and self.peek()[0] == ",":
                            self.consume()
                        else:
                            break
                if self.peek() and self.peek()[0] == ")":
                    self.consume()
                return _call_func(fn, args)
            raise _XlUnsupported(f"primary:{tt}:{tv}")

    def _eval_cell(sname, ref):
        key = (sname, ref)
        if key in eval_cache:
            return eval_cache[key]
        if key in visiting:
            raise _XlErr("#REF!")
        fstr = formulas.get(key, "")
        if not fstr:
            return cells.get(key)
        visiting.add(key)
        try:
            expr = fstr[1:] if fstr.startswith("=") else fstr
            toks = _tokenize_xl(expr)
            val = _Parser(toks, sname).parse_expr()
            eval_cache[key] = val
            return val
        finally:
            visiting.discard(key)

    updated_sheets = set()
    for (sname, ref), fstr in sorted(formulas.items()):
        cur_v = cells.get((sname, ref))
        # Always evaluate if cached value is None or an error token
        if cur_v is not None and not (isinstance(cur_v, str) and any(e in cur_v for e in _XL_ERRS)):
            continue
        try:
            val = _eval_cell(sname, ref)
            if isinstance(val, list):
                val = val[0][0] if (val and isinstance(val[0], list) and val[0]) else (val[0] if val else None)
            if isinstance(val, str) and any(e in val for e in _XL_ERRS):
                excel_errors.append(f"{os.path.basename(path)}!{sname}!{ref}: Excel error '{val}' from '{fstr}'")
                continue
            if val is None:
                continue
            cells[(sname, ref)] = val
            c_el = cell_elems.get((sname, ref))
            if c_el is not None and write_back:
                v_el = None
                for ch in c_el:
                    if ch.tag.endswith("}v") or ch.tag == "v":
                        v_el = ch
                        break
                if v_el is None:
                    tag_v = f"{{{_XL_NS}}}v" if c_el.tag.startswith("{") else "v"
                    v_el = _ET.SubElement(c_el, tag_v)
                if isinstance(val, bool):
                    c_el.attrib["t"] = "b"
                    v_el.text = "1" if val else "0"
                elif isinstance(val, (int, float)):
                    if "t" in c_el.attrib:
                        del c_el.attrib["t"]
                    v_el.text = str(int(val)) if (isinstance(val, float) and val.is_integer()) else str(val)
                else:
                    c_el.attrib["t"] = "str"
                    v_el.text = str(val)
                updated_sheets.add(sname)
                cached_count += 1
        except _XlErr as xe:
            excel_errors.append(f"{os.path.basename(path)}!{sname}!{ref}: Excel error '{xe.code}' from '{fstr}'")
        except _XlUnsupported:
            unverified_cells.append(f"{os.path.basename(path)}!{sname}!{ref}: {fstr[:60]}")
        except Exception:
            unverified_cells.append(f"{os.path.basename(path)}!{sname}!{ref}: {fstr[:60]}")

    if write_back and updated_sheets:
        _ET.register_namespace("", _XL_NS)
        for sname in updated_sheets:
            tgt = sheet_targets[sname]
            raw_files[tgt] = _ET.tostring(sheet_roots[sname], encoding="utf-8", xml_declaration=True)
        tmp_out = path + ".ple_cache_tmp"
        with _zf.ZipFile(tmp_out, "w", _zf.ZIP_DEFLATED) as zout:
            for n in names:
                zout.writestr(n, raw_files[n])
        os.replace(tmp_out, path)
        modified = True

    return {
        "cached_cells": cached_count,
        "excel_errors": excel_errors,
        "unverified_formula_cells": unverified_cells,
        "modified": modified,
    }
'''

# Execute _XLSX_EVAL_CORE into module namespace so harness/audit.py exposes evaluate_and_cache_xlsx_formulas directly
exec(_XLSX_EVAL_CORE, globals())


# ── Pre-Red-Team Deliverable Fact Sheet (< 4 KB) ──

def build_deliverable_fact_sheet(paths: list[str], max_chars: int = 3800) -> str:
    """Compact <4KB deterministic snapshot of actual deliverable files on disk for Stage 4 Red-Team."""
    lines: list[str] = ["=== DELIVERABLE FACT SHEET (DETERMINISTIC DISK SNAPSHOT) ==="]
    for fp in sorted(paths or []):
        if not fp or not os.path.isfile(fp):
            lines.append(f"- MISSING: {fp}")
            continue
        sz = os.path.getsize(fp)
        ext = os.path.splitext(fp)[1].lower()
        lines.append(f"- `{os.path.basename(fp)}` ({sz} B, path=`{fp}`)")
        try:
            if ext == ".zip" and zipfile.is_zipfile(fp):
                with zipfile.ZipFile(fp, "r") as zf:
                    members = [zi for zi in zf.infolist() if not zi.is_dir() and not zi.filename.startswith("__MACOSX/")]
                    lines.append(f"  ZIP members ({len(members)}): " + ", ".join(f"{m.filename}({m.file_size}B)" for m in members[:20]))
            elif ext == ".csv":
                with open(fp, "r", encoding="utf-8", errors="replace", newline="") as fh:
                    rows = list(csv.reader(fh))
                hdr = rows[0][:14] if rows else []
                lines.append(f"  CSV rows={max(0, len(rows) - 1)} headers={hdr}")
                for r in rows[1:3]:
                    lines.append("    sample: " + " | ".join(str(x)[:28] for x in r[:10]))
            elif ext in (".xlsx", ".xlsm"):
                try:
                    import openpyxl
                    wb = openpyxl.load_workbook(fp, data_only=True, read_only=True)
                    lines.append(f"  XLSX sheets={wb.sheetnames}")
                    for sn in wb.sheetnames[:6]:
                        ws = wb[sn]
                        sample_rows = []
                        for i, r in enumerate(ws.iter_rows(max_row=3, values_only=True)):
                            if any(v is not None for v in r):
                                sample_rows.append([str(v)[:24] if v is not None else "" for v in r[:10]])
                        lines.append(f"    sheet '{sn}' (~{ws.max_row} rows): {sample_rows[:2]}")
                    wb.close()
                except Exception:
                    lines.append("  XLSX (openpyxl unavailable locally)")
            elif ext == ".md":
                txt = open(fp, "r", encoding="utf-8", errors="replace").read()
                m = _MD_FENCED_JSON_RE.search(txt)
                if m:
                    try:
                        obj = json.loads(m.group(1))
                        keys = list(obj.keys())[:15] if isinstance(obj, dict) else type(obj).__name__
                        lines.append(f"  MD fenced JSON: VALID keys={keys}")
                    except Exception as je:
                        lines.append(f"  MD fenced JSON: INVALID ({je})")
                else:
                    lines.append(f"  MD lines={len(txt.splitlines())}")
            elif ext == ".json":
                obj = json.loads(open(fp, "r", encoding="utf-8", errors="replace").read())
                keys = list(obj.keys())[:15] if isinstance(obj, dict) else f"list[{len(obj)}]"
                lines.append(f"  JSON keys={keys}")
            elif ext == ".dxf":
                raw = open(fp, "r", encoding="utf-8", errors="replace").read()
                ent_count = raw.count("\n0\n")
                lines.append(f"  DXF approx_entities={ent_count}")
        except Exception as exc:
            lines.append(f"  inspect_err: {type(exc).__name__}")
        if sum(len(x) + 1 for x in lines) >= max_chars:
            break
    return "\n".join(lines)[:max_chars]


@dataclass
class GatekeeperState:
    """Enforces non-empty deliverable gate, zero hard gaps, zero hygiene errors, and Checkpoint A/B monotonic progress."""

    best_hard_gaps: int = 10**9
    checkpoint_a_committed: bool = False
    checkpoint_a_objective: float | None = None
    best_objective: float | None = None
    best_checkpoint_summary: str = ""
    best_deliverable_hashes: dict[str, str] = field(default_factory=dict)
    last_audit: AuditReport | None = None

    def can_emit_done(self, graph: ConstraintGraph, audit: AuditReport | None = None) -> tuple[bool, list[str]]:
        blockers: list[str] = []
        rep = audit or self.last_audit
        if rep is None:
            blockers.append("No deterministic audit has been executed yet.")
        else:
            if not rep.created_or_modified_files:
                blockers.append("ZERO_DELIVERABLES_WRITTEN: No newly created or modified non-empty deliverable files found on disk.")
            if rep.hard_gaps:
                blockers.extend(rep.hard_gaps)
            if rep.hygiene_errors:
                blockers.extend(rep.hygiene_errors)
            if rep.edition_conflicts:
                blockers.extend(rep.edition_conflicts)

        unver = [n.id for n in graph.active_nodes(hard_only=True) if not n.verified]
        if unver:
            blockers.append(f"Unverified active HARD constraints: {unver[:20]}")

        for a in graph.check_over_constrained():
            blockers.append(f"[{a.code}] {a.message}")

        return (len(blockers) == 0), blockers


AUDIT_RUNNER_SCRIPT = r'''
import argparse, csv, hashlib, io, json, os, re, shutil, subprocess, sys, tempfile, warnings, zipfile

PLACEHOLDER_RE = re.compile(r"\b(?:TBD|TODO|FIXME|XXX)\b|\[(?:INSERT|PLACEHOLDER)\b|<INSERT\b", re.IGNORECASE)
EXCEL_ERR_TOKENS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "Err:")
SECRET_RE = re.compile(r"(?:sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|ghp_[A-Za-z0-9]{36}|AKIA[0-9A-Z]{16})")
MD_FENCED_JSON_RE = re.compile(r"```json\s*\n(.*?)```", re.IGNORECASE | re.DOTALL)

def _norm_tok(v):
    return re.sub(r"[\s_\-]+", "", str(v or "").strip().lower())

def _dedupe(items):
    return list(dict.fromkeys(str(x) for x in items if str(x).strip()))

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()

''' + _XLSX_EVAL_CORE + r'''

def audit_xlsx(path, lo_eval_dir):
    errs, warns, unverified = [], [], []
    eval_path = path
    used_lo = False
    if shutil.which("libreoffice") or shutil.which("soffice"):
        os.makedirs(lo_eval_dir, exist_ok=True)
        bin_name = "libreoffice" if shutil.which("libreoffice") else "soffice"
        try:
            subprocess.run([bin_name, "--headless", "--convert-to", "xlsx", "--outdir", lo_eval_dir, path],
                           check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            cand = os.path.join(lo_eval_dir, os.path.basename(path))
            if os.path.exists(cand):
                eval_path = cand
                used_lo = True
        except Exception as e:
            warns.append(f"LibreOffice recalc skipped ({type(e).__name__}); used pure-Python formula evaluator.")
    if not used_lo:
        py_eval = evaluate_and_cache_xlsx_formulas(path, write_back=True)
        errs.extend(py_eval.get("excel_errors") or [])
        unverified.extend(py_eval.get("unverified_formula_cells") or [])
        if py_eval.get("cached_cells", 0) > 0:
            warns.append("LibreOffice unavailable; pure-Python evaluator injected cached <v> values while preserving formulas.")
        else:
            warns.append("LibreOffice unavailable; audited cached values + formula syntax via pure-Python evaluator.")

    try:
        import openpyxl
        wb_v = openpyxl.load_workbook(eval_path, data_only=True)
        wb_f = openpyxl.load_workbook(path, data_only=False)
        for sn in wb_v.sheetnames:
            ws_v = wb_v[sn]
            ws_f = wb_f[sn] if sn in wb_f.sheetnames else None
            for r in range(1, (ws_v.max_row or 0) + 1):
                for c in range(1, (ws_v.max_column or 0) + 1):
                    val = ws_v.cell(r, c).value
                    if isinstance(val, str) and any(tok in val for tok in EXCEL_ERR_TOKENS):
                        errs.append(f"{os.path.basename(path)}!{sn}!R{r}C{c}: Excel error '{val}'")
                    if ws_f is not None:
                        fval = ws_f.cell(r, c).value
                        if isinstance(fval, str) and fval.startswith("=") and val is None and eval_path != path:
                            errs.append(f"{os.path.basename(path)}!{sn}!R{r}C{c}: Formula '{fval}' evaluated to None")
        wb_v.close()
        wb_f.close()
    except ImportError:
        pass
    # v23 hard gate: calc/cost workbooks must contain live Excel formulas
    try:
        if re.search(r"(?:calc|cost|budget|boq|estimate|sizing|model|analysis|ledger|bom|bid|pricing)", os.path.basename(path), re.IGNORECASE):
            if zipfile.is_zipfile(path):
                _fc, _nc = 0, 0
                with zipfile.ZipFile(path, "r") as _zf:
                    for _nm in _zf.namelist():
                        if _nm.startswith("xl/worksheets/sheet") and _nm.endswith(".xml"):
                            _raw = _zf.read(_nm).decode("utf-8", errors="replace")
                            _fc += len(re.findall(r"<f(?:\s|>)", _raw))
                            _nc += len(re.findall(r"<v>\s*[-+]?\d+(?:\.\d+)?\s*</v>", _raw))
                if _nc >= 6 and _fc == 0:
                    errs.append(
                        f"WORKBOOK_NO_LIVE_FORMULAS: {os.path.basename(path)} has {_nc} numeric cells but 0 live Excel formulas."
                    )
    except Exception:
        pass
    return errs, warns, unverified

_READONLY_INPUT_DIRS = {
    "project", "criteria", "vendor", "specs", "drawings", "schedules",
    "site", "owner", "procurement", "inputs", "reference", "references",
    "standards", "codes",
}
_READONLY_INPUT_FILES = {
    "task.md", "readme.md", "prompt.md", "requirements.md", "instructions.md", "task.txt",
}

def _load_initial_input_snapshot():
    snap_path = "/tmp/ple_harness/stage/initial_inputs.json"
    if not os.path.isfile(snap_path):
        return {}
    try:
        data = json.loads(open(snap_path, "r", encoding="utf-8").read())
        if isinstance(data, dict) and isinstance(data.get("baseline_hashes"), dict):
            return {os.path.normpath(k): v for k, v in data["baseline_hashes"].items()}
    except Exception:
        pass
    return {}

def scan_created_or_modified(root, baseline_hashes, explicit_spec_paths=None):
    changed = []
    hygiene = []
    seen_cf = {}
    total_sz = 0
    skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv"}
    if not root or not os.path.isdir(root):
        return changed, hygiene

    eff_baseline = _load_initial_input_snapshot()
    for k, v in (baseline_hashes or {}).items():
        eff_baseline[os.path.normpath(k)] = v
    explicit_norm = {os.path.normpath(p) for p in (explicit_spec_paths or []) if p}

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames) if d not in skip_dirs and not d.startswith(".ple_")]
        for fn in sorted(filenames):
            if fn.lower() in (".keep", ".gitkeep", ".ds_store"):
                continue
            fp = os.path.normpath(os.path.join(dirpath, fn))
            if os.path.islink(fp):
                if fp not in eff_baseline:
                    hygiene.append(f"ARTIFACT_HYGIENE: symbolic link created in deliverables: {fp}")
                continue
            try:
                sz = os.path.getsize(fp)
            except OSError:
                continue
            cur_h = sha256_file(fp) if sz <= 32 * 1024 * 1024 else f"size:{sz}"
            if eff_baseline.get(fp) == cur_h:
                continue
            rel = os.path.relpath(fp, root)
            rel_parts = [p.lower() for p in rel.replace("\\", "/").split("/") if p]
            is_readonly_corpus = (
                (len(rel_parts) >= 2 and rel_parts[0] in _READONLY_INPUT_DIRS)
                or (len(rel_parts) >= 1 and rel_parts[-1] in _READONLY_INPUT_FILES)
                or any(seg in _READONLY_INPUT_DIRS for seg in rel_parts[:-1])
            )
            if is_readonly_corpus and fp not in explicit_norm and fp not in eff_baseline:
                continue
            if eff_baseline.get(fp) != cur_h:
                changed.append(fp)
                total_sz += sz
                rel = os.path.relpath(fp, root)
                if rel.lower() in seen_cf and seen_cf[rel.lower()] != rel:
                    hygiene.append(f"ARTIFACT_HYGIENE: case-insensitive collision '{seen_cf[rel.lower()]}' vs '{rel}'")
                seen_cf[rel.lower()] = rel
                if sz > 95 * 1024 * 1024:
                    hygiene.append(f"ARTIFACT_HYGIENE: file exceeds 95 MiB: {fp}")
    if len(changed) > 2000:
        hygiene.append(f"ARTIFACT_HYGIENE: {len(changed)} deliverable files > 2,000 limit")
    if total_sz > 256 * 1024 * 1024:
        hygiene.append("ARTIFACT_HYGIENE: total deliverable size > 256 MiB")
    return changed, hygiene


def _inspect_xlsx_structure(path, max_header_scan=15, force_stdlib=False):
    sheet_names = []
    header_cells = set()
    per_sheet = {}
    max_data_rows = 0

    def _analyze_rows(rows_list):
        best_hdr_idx = 0
        best_hdr_score = -1
        non_empty_rows = []
        for idx, vals in enumerate(rows_list, 1):
            clean = [str(v).strip() for v in vals if v is not None and str(v).strip()]
            if not clean:
                continue
            non_empty_rows.append((idx, clean))
            if idx <= max_header_scan:
                for c in clean:
                    header_cells.add(_norm_tok(c))
                # Prefer rows with >=2 non-empty cells and text tokens as header row
                txt_cells = sum(1 for c in clean if any(ch.isalpha() for ch in c))
                score = len(clean) * 10 + txt_cells * 5
                if score > best_hdr_score:
                    best_hdr_score = score
                    best_hdr_idx = idx
        data_rows = sum(1 for idx, _ in non_empty_rows if idx > best_hdr_idx) if best_hdr_idx > 0 else 0
        return best_hdr_idx, data_rows

    used_openpyxl = False
    if not force_stdlib:
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            sheet_names = list(wb.sheetnames)
            for sn in sheet_names:
                ws = wb[sn]
                rows_list = [list(r) for r in ws.iter_rows(values_only=True)]
                h_idx, d_rows = _analyze_rows(rows_list)
                per_sheet[sn] = {"header_row_idx": h_idx, "data_rows": d_rows}
                max_data_rows = max(max_data_rows, d_rows)
            wb.close()
            used_openpyxl = True
        except Exception:
            sheet_names = []
            header_cells = set()
            per_sheet = {}
            max_data_rows = 0

    if not used_openpyxl:
        try:
            import xml.etree.ElementTree as _et
            with zipfile.ZipFile(path, "r") as _xzf:
                names = set(_xzf.namelist())
                if "xl/workbook.xml" in names:
                    _wroot = _et.fromstring(_xzf.read("xl/workbook.xml"))
                    for _el in _wroot.iter():
                        if _el.tag.endswith("}sheet") or _el.tag == "sheet":
                            _nm = _el.attrib.get("name")
                            if _nm:
                                sheet_names.append(_nm)
                shared = []
                if "xl/sharedStrings.xml" in names:
                    _sroot = _et.fromstring(_xzf.read("xl/sharedStrings.xml"))
                    for _si in _sroot.iter():
                        if _si.tag.endswith("}si") or _si.tag == "si":
                            shared.append("".join(
                                _t.text or "" for _t in _si.iter()
                                if _t.tag.endswith("}t") or _t.tag == "t"
                            ))
                sheet_xmls = sorted(
                    n for n in names
                    if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
                )
                for s_i, s_xml in enumerate(sheet_xmls):
                    sname = sheet_names[s_i] if s_i < len(sheet_names) else os.path.basename(s_xml)
                    _root = _et.fromstring(_xzf.read(s_xml))
                    rows_by_num = {}
                    seq_num = 0
                    for _row in _root.iter():
                        if not (_row.tag.endswith("}row") or _row.tag == "row"):
                            continue
                        seq_num += 1
                        r_attr = _row.attrib.get("r")
                        r_num = int(r_attr) if (r_attr and r_attr.isdigit()) else seq_num
                        rvals = []
                        for _c in _row:
                            if not (_c.tag.endswith("}c") or _c.tag == "c"):
                                continue
                            t_attr = _c.attrib.get("t", "")
                            val = ""
                            if t_attr == "inlineStr":
                                val = "".join(
                                    _t.text or "" for _t in _c.iter()
                                    if _t.tag.endswith("}t") or _t.tag == "t"
                                )
                            else:
                                _v = next((x for x in _c if x.tag.endswith("}v") or x.tag == "v"), None)
                                if _v is not None and _v.text is not None:
                                    if t_attr == "s":
                                        try:
                                            val = shared[int(_v.text)]
                                        except Exception:
                                            val = _v.text
                                    else:
                                        val = _v.text
                            if val != "":
                                rvals.append(val)
                        rows_by_num[r_num] = rvals
                    max_r = max(rows_by_num.keys()) if rows_by_num else 0
                    rows_list = [rows_by_num.get(r_i, []) for r_i in range(1, max_r + 1)]
                    h_idx, d_rows = _analyze_rows(rows_list)
                    per_sheet[sname] = {"header_row_idx": h_idx, "data_rows": d_rows}
                    max_data_rows = max(max_data_rows, d_rows)
        except Exception:
            pass

    return {
        "sheet_names": sheet_names,
        "header_cells": sorted(header_cells),
        "per_sheet": per_sheet,
        "max_data_rows": max_data_rows,
        "backend": "openpyxl" if used_openpyxl else "stdlib_xml",
    }


_NOMINAL_HDR_RE = re.compile(
    r"(?:^|[_\-\s])(?:size|gauge|trade|nom|nominal|schedule|sch|shape|profile|section|rating|class|grade|series|spec|dn|pn|nps|bolt|rebar|thread)(?:$|[_\-\s])",
    re.IGNORECASE,
)
_PURE_NUM_HDR_RE = re.compile(
    r"(?:^|[_\-\s])(?:length|area|current|voltage|power|load|flow|pressure|drop|pct|usd|cost|price|mass|weight|temp|qty|count|ratio|factor|margin|ft|mm|cm|kg|lb|kn|kw|kva|ohm|hz|total|subtotal|val|value|ampacity|sets)(?:$|[_\-\s])",
    re.IGNORECASE,
)
_NOMINAL_VAL_RE = re.compile(
    r"^(?:\d+/\d+|\d+[\s-]\d+/\d+|\d+(?:\.\d+)?\s*[a-zA-Z\u00b5\u03a9%\u00b0/\"'-]{1,8}|[#A-Za-z]{1,4}\s*\d+(?:\.\d+)?(?:[xX\u00d7/-]\d+(?:\.\d+)?)*)$"
)

def _classify_csv_col(hdr_name, vals):
    non_empty = [str(v).strip() for v in vals if str(v).strip() != ""]
    if not non_empty:
        return "FREE_TEXT"
    num_cnt = 0
    nom_cnt = 0
    for v in non_empty:
        try:
            float(v)
            num_cnt += 1
            continue
        except Exception:
            pass
        if _NOMINAL_VAL_RE.match(v):
            nom_cnt += 1
    n = float(len(non_empty))
    if _NOMINAL_HDR_RE.search(hdr_name) or (nom_cnt / n >= 0.10):
        return "NOMINAL_DESIGNATION"
    if _PURE_NUM_HDR_RE.search(hdr_name) and (num_cnt >= 1 or nom_cnt == 0):
        return "PURE_NUMERIC"
    if len(non_empty) >= 2 and num_cnt >= 2 and (num_cnt / n) >= 0.50:
        return "PURE_NUMERIC"
    return "CATEGORICAL"

def _compress_grouped_gaps(gaps):
    grouped = {}
    passthrough = []
    pat = re.compile(r"^(CSV_COLUMN_TYPE_ERROR|CSV_RAGGED_ROW|CSV_HEADER_WHITESPACE):\s+([^\s]+)\s+(?:row\s+(\d+)\s+)?(?:col\s+'([^']+)'|col\s+(\d+)):\s*(.*)$")
    for g in gaps:
        m = pat.match(str(g))
        if not m:
            passthrough.append(str(g))
            continue
        code, lbl, rnum, cname, cidx, detail = m.groups()
        col_k = cname or (f"col_{cidx}" if cidx is not None else "")
        key = (code, lbl, col_k)
        grouped.setdefault(key, []).append((rnum, detail))
    out = list(passthrough)
    for (code, lbl, col_k), items in grouped.items():
        if len(items) == 1:
            rnum, detail = items[0]
            r_part = f"row {rnum} " if rnum else ""
            out.append(f"{code}: {lbl} {r_part}col '{col_k}': {detail}")
        else:
            ex = ", ".join((f"row {r}={d[:40]}" if r else d[:40]) for r, d in items[:3])
            out.append(f"{code}: {lbl} col '{col_k}' ({len(items)} rows affected; examples: {ex})")
    return out

def _inspect_csv_integrity(raw_text, label):
    errs = []
    warns = []
    if raw_text is None:
        return errs, warns, []
    try:
        rows = list(csv.reader(io.StringIO(raw_text)))
    except Exception as exc:
        return [f"CSV_PARSE_ERROR: {label}: {exc}"], warns, []
    non_empty_rows = [(idx + 1, r) for idx, r in enumerate(rows) if any(str(c).strip() for c in r)]
    if not non_empty_rows:
        return [f"{label}: empty CSV"], warns, []
    hdr_row_num, headers = non_empty_rows[0]
    expected_cols = len(headers)
    for ci, h in enumerate(headers):
        if h != h.strip():
            errs.append(
                f"CSV_HEADER_WHITESPACE: {label} col {ci}: header '{h}' has leading/trailing whitespace"
            )
    data_rows = non_empty_rows[1:]
    valid_width_rows = []
    for rnum, r in data_rows:
        if len(r) != expected_cols:
            errs.append(
                f"CSV_RAGGED_ROW: {label} row {rnum} col 'width': expected {expected_cols} columns, got {len(r)} (possible unquoted comma)"
            )
        else:
            valid_width_rows.append((rnum, r))
    if valid_width_rows:
        for ci in range(expected_cols):
            hdr_name = headers[ci].strip() or f"col_{ci}"
            col_vals = [str(r[ci]).strip() for _, r in valid_width_rows]
            col_cls = _classify_csv_col(hdr_name, col_vals)
            if col_cls != "PURE_NUMERIC":
                continue
            for rnum, r in valid_width_rows:
                val = str(r[ci]).strip()
                if val == "":
                    continue
                try:
                    float(val)
                except Exception:
                    errs.append(
                        f"CSV_COLUMN_TYPE_ERROR: {label} row {rnum} col '{hdr_name}': expected numeric value, got '{val}'"
                    )
    return _compress_grouped_gaps(errs), warns, [r for _, r in non_empty_rows]

def run_audit(root, deliverables, baseline_hashes, lo_eval_dir, calc_sheet_path=""):
    hard_gaps = []
    soft_warnings = []
    hashes = {}
    excel_errors = []
    unverified_formula_cells = []
    calc_sheet = None
    artifact_texts = {}
    all_known_xlsx_sheets = set()
    deliverable_totals = {}
    zip_members_map = {}
    _ZIP_EXT_RE = re.compile(r"\.[a-zA-Z0-9]{1,8}$")
    _OBJ_KEYS = ("total_usd", "total_cost", "objective_value", "grand_total", "total_mass", "net_cost", "annual_cost", "total_capex")

    def _is_valid_zip_member(tok):
        t = str(tok or "").strip().strip("`'\"")
        if not t:
            return False
        if t.endswith("/"):
            return True
        b = os.path.basename(t.replace("\\", "/"))
        return bool(_ZIP_EXT_RE.search(b))

    def _extract_obj_scalars(obj, label):
        if not isinstance(obj, dict):
            return
        for k, v in obj.items():
            kl = str(k).strip().lower()
            if kl in _OBJ_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) > 0:
                deliverable_totals[f"{label}:{k}"] = float(v)
        # Internal line-item sum check if dict has component cost dict or component keys + total
        comps = obj.get("components") or obj.get("line_items") or obj.get("cost_breakdown")
        if isinstance(comps, dict):
            c_vals = [float(v) for v in comps.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
            for tk in _OBJ_KEYS:
                if tk in obj and isinstance(obj[tk], (int, float)) and c_vals:
                    tot_v = float(obj[tk])
                    sum_v = sum(c_vals)
                    if max(abs(tot_v), abs(sum_v)) > 0 and abs(tot_v - sum_v) / max(abs(tot_v), abs(sum_v)) > 0.005:
                        hard_gaps.append(
                            f"NUMERIC_DESYNC: {label} line-item sum ({sum_v:.2f}) != declared {tk} ({tot_v:.2f})"
                        )

    if calc_sheet_path and os.path.exists(calc_sheet_path):
        try:
            raw_cs = open(calc_sheet_path, "r", encoding="utf-8").read()
            calc_sheet = json.loads(raw_cs)
            artifact_texts["calc_sheet.json"] = raw_cs[:60000]
        except Exception as e:
            soft_warnings.append(f"Could not parse calc_sheet.json: {e}")

    bb_path = "/tmp/ple_harness/stage/blackboard.json"
    if os.path.exists(bb_path):
        try:
            artifact_texts["blackboard.json"] = open(bb_path, "r", encoding="utf-8", errors="replace").read()[:60000]
        except Exception:
            pass

    _explicit_specs = {os.path.normpath(s['canonical_path']) for s in (deliverables or []) if isinstance(s, dict) and s.get('canonical_path')}
    changed_files, hygiene_errors = scan_created_or_modified(root, baseline_hashes or {}, explicit_spec_paths=_explicit_specs)

    if not changed_files:
        hard_gaps.append(
            f"ZERO_DELIVERABLES_WRITTEN: 0 newly created or modified deliverable files found under {root}. "
            "Write all contracted deliverable files to disk immediately!"
        )

    specs_by_path = {os.path.normpath(s["canonical_path"]): s for s in (deliverables or [])}
    for fp in changed_files:
        norm = os.path.normpath(fp)
        if norm not in specs_by_path:
            specs_by_path[norm] = {
                "canonical_path": norm,
                "format": os.path.splitext(norm)[1].lstrip(".").lower(),
                "required_columns_or_sheets": [],
                "required_sheets": [],
                "required_columns": [],
                "required_json_keys": [],
                "min_rows": 0,
                "archive_members": [],
            }

    loose_by_basename = {}
    for fp in changed_files:
        if os.path.isfile(fp) and os.path.splitext(fp)[1].lower() != ".zip":
            loose_by_basename[os.path.basename(fp).lower()] = fp

    for path, spec in sorted(specs_by_path.items()):
        if not os.path.exists(path):
            hard_gaps.append(f"MISSING deliverable: {path}")
            continue
        sz = os.path.getsize(path)
        if sz == 0:
            hard_gaps.append(f"EMPTY (0-byte) deliverable: {path}")
            continue
        ext = os.path.splitext(path)[1].lower()
        req_legacy = spec.get("required_columns_or_sheets") or []
        req_sheets = spec.get("required_sheets") or []
        req_cols = spec.get("required_columns") or []
        req_jkeys = spec.get("required_json_keys") or []
        req_min_rows = int(spec.get("min_rows") or 0)
        req_members = spec.get("archive_members") or []

        try:
            if ext in (".xlsx", ".xlsm"):
                e_errs, e_warns, e_unv = audit_xlsx(path, lo_eval_dir)
                excel_errors.extend(e_errs)
                hard_gaps.extend(e_errs)
                soft_warnings.extend(e_warns)
                unverified_formula_cells.extend(e_unv)
                xstruct = _inspect_xlsx_structure(path, max_header_scan=15)
                if xstruct.get("backend") == "stdlib_xml":
                    soft_warnings.append(f"PARSER_FALLBACK_USED: {path}: inspected via stdlib_xml fallback (openpyxl unavailable)")
                sheet_names = list(xstruct["sheet_names"])
                header_cells = set(xstruct["header_cells"])
                max_data_rows = int(xstruct["max_data_rows"])
                norm_sheets = {_norm_tok(s) for s in sheet_names}
                all_known_xlsx_sheets.update(norm_sheets)
                for rs in req_sheets:
                    if _norm_tok(rs) not in norm_sheets:
                        hard_gaps.append(f"{path}: missing required sheet '{rs}' (found: {sheet_names})")
                for rc in req_cols:
                    if _norm_tok(rc) not in header_cells:
                        hard_gaps.append(f"{path}: missing required column header '{rc}'")
                for rl in req_legacy:
                    nt = _norm_tok(rl)
                    if nt not in norm_sheets and nt not in header_cells:
                        hard_gaps.append(f"{path}: missing required sheet or header '{rl}'")
                if req_min_rows > 0 and max_data_rows < req_min_rows:
                    hard_gaps.append(f"{path}: data rows {max_data_rows} < min_rows {req_min_rows}")
            elif ext in (".csv", ".tsv"):
                raw_csv = open(path, "r", encoding="utf-8", errors="replace", newline="").read()
                c_errs, c_warns, rows = _inspect_csv_integrity(raw_csv, path)
                hard_gaps.extend(c_errs)
                soft_warnings.extend(c_warns)
                if rows and any(c.strip() for c in rows[0]):
                    header_norm = {_norm_tok(h) for h in rows[0]}
                    for rc in list(req_cols) + list(req_legacy):
                        if _norm_tok(rc) not in header_norm:
                            hard_gaps.append(f"{path}: missing required CSV column '{rc}'")
                    if req_min_rows > 0 and max(0, len(rows) - 1) < req_min_rows:
                        hard_gaps.append(f"{path}: CSV rows {max(0, len(rows) - 1)} < min_rows {req_min_rows}")
                    txt = "\n".join(",".join(r) for r in rows)
                    artifact_texts[os.path.basename(path)] = txt[:40000]
                    if PLACEHOLDER_RE.search(txt):
                        hard_gaps.append(f"{path}: contains unresolved placeholder token")
            elif ext == ".json":
                raw_j = open(path, "r", encoding="utf-8").read()
                obj = json.loads(raw_j)
                artifact_texts[os.path.basename(path)] = raw_j[:40000]
                _extract_obj_scalars(obj, os.path.basename(path))
                if isinstance(obj, dict):
                    for rk in list(req_jkeys) + list(req_legacy):
                        if rk not in obj:
                            hard_gaps.append(f"{path}: missing required JSON key '{rk}'")
                if PLACEHOLDER_RE.search(json.dumps(obj)):
                    hard_gaps.append(f"{path}: contains unresolved placeholder token")
            elif ext == ".pdf":
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        try:
                            import pymupdf as fitz
                        except ImportError:
                            import fitz
                    doc = fitz.open(path)
                    if len(doc) == 0:
                        hard_gaps.append(f"{path}: 0-page PDF")
                    txt = "\n".join(p.get_text("text") for p in doc)
                    doc.close()
                    artifact_texts[os.path.basename(path)] = txt[:40000]
                    if PLACEHOLDER_RE.search(txt):
                        hard_gaps.append(f"{path}: PDF text contains unresolved placeholder token")
                except Exception as e:
                    soft_warnings.append(f"{path}: PDF inspect warning ({e})")
            elif ext == ".zip":
                if not zipfile.is_zipfile(path):
                    hard_gaps.append(f"{path}: corrupt or invalid ZIP archive")
                else:
                    zip_modified = False
                    repack_updates = {}
                    with zipfile.ZipFile(path, "r") as zf:
                        bad_crc = zf.testzip()
                        if bad_crc is not None:
                            hard_gaps.append(f"{path}: ZIP CRC error on member '{bad_crc}'")
                        real_members = []
                        member_names_norm = set()
                        for zi in zf.infolist():
                            nm = zi.filename.replace("\\", "/")
                            parts = [p for p in nm.split("/") if p]
                            if os.path.isabs(nm) or ".." in parts:
                                hard_gaps.append(f"{path}: ZIP path traversal (zip-slip) member '{zi.filename}'")
                                continue
                            if zi.is_dir() or nm.startswith("__MACOSX/"):
                                continue
                            bname = os.path.basename(nm).lower()
                            if bname in (".keep", ".gitkeep", ".ds_store"):
                                continue
                            if zi.file_size > 0:
                                real_members.append(zi)
                                member_names_norm.add(nm.lower())
                                member_names_norm.add(bname)
                        zip_members_map[path] = sorted(zi.filename for zi in real_members)
                        for rm in list(req_members):
                            rm_s = str(rm).strip()
                            if not _is_valid_zip_member(rm_s):
                                # Bare identifier without file extension (e.g. Excel sheet name) is NEVER a ZIP member!
                                soft_warnings.append(f"{path}: ignored non-file archive_members token '{rm_s}'")
                                continue
                            if _norm_tok(rm_s) in all_known_xlsx_sheets and "." not in os.path.basename(rm_s):
                                continue
                            if rm_s.lower() not in member_names_norm and os.path.basename(rm_s).lower() not in member_names_norm:
                                hard_gaps.append(f"{path}: missing required ZIP member '{rm_s}'")
                        if not real_members:
                            hard_gaps.append(f"{path}: ZIP archive contains 0 non-empty deliverable files")
                        else:
                            with tempfile.TemporaryDirectory(prefix="ple_zip_audit_") as ztmp:
                                for zi in real_members[:100]:
                                    m_bytes = zf.read(zi.filename)
                                    mb = os.path.basename(zi.filename).lower()
                                    if mb in loose_by_basename:
                                        loose_fp = loose_by_basename[mb]
                                        if sha256_bytes(m_bytes) != sha256_file(loose_fp):
                                            hard_gaps.append(
                                                f"ZIP_LOOSE_DESYNC: '{path}::{zi.filename}' differs from modified loose file '{loose_fp}' (SHA-256 mismatch)"
                                            )
                                    mext = os.path.splitext(zi.filename)[1].lower()
                                    if mext in (".xlsx", ".xlsm"):
                                        safe_out = os.path.join(ztmp, os.path.basename(zi.filename))
                                        with open(safe_out, "wb") as zdst:
                                            zdst.write(m_bytes)
                                        h_before = sha256_file(safe_out)
                                        e_errs, e_warns, e_unv = audit_xlsx(safe_out, lo_eval_dir)
                                        excel_errors.extend(e_errs)
                                        hard_gaps.extend(e_errs)
                                        soft_warnings.extend(e_warns)
                                        unverified_formula_cells.extend(e_unv)
                                        if sha256_file(safe_out) != h_before:
                                            repack_updates[zi.filename] = open(safe_out, "rb").read()
                                            zip_modified = True
                                    elif mext in (".csv", ".tsv", ".json", ".md", ".txt", ".yaml", ".yml"):
                                        raw_m = m_bytes.decode("utf-8", errors="replace")
                                        artifact_texts[f"{os.path.basename(path)}::{zi.filename}"] = raw_m[:40000]
                                        if mext in (".csv", ".tsv"):
                                            zc_errs, zc_warns, _zrows = _inspect_csv_integrity(raw_m, f"{path}::{zi.filename}")
                                            hard_gaps.extend(zc_errs)
                                            soft_warnings.extend(zc_warns)
                                        if PLACEHOLDER_RE.search(raw_m):
                                            hard_gaps.append(f"{path}::{zi.filename}: contains unresolved placeholder token")
                                        if mext == ".md":
                                            fm = MD_FENCED_JSON_RE.search(raw_m)
                                            if fm:
                                                try:
                                                    _zmd_obj = json.loads(fm.group(1))
                                                    _extract_obj_scalars(_zmd_obj, f"{os.path.basename(path)}::{zi.filename}")
                                                except Exception as je:
                                                    hard_gaps.append(f"MARKDOWN_FENCED_JSON_INVALID: {path}::{zi.filename}: {je}")
                    if zip_modified and repack_updates:
                        tmp_zip = path + ".ple_repack_tmp"
                        with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zout:
                            for zi in zin.infolist():
                                if zi.filename in repack_updates:
                                    zout.writestr(zi.filename, repack_updates[zi.filename])
                                else:
                                    zout.writestr(zi, zin.read(zi.filename))
                        os.replace(tmp_zip, path)
            elif ext in (".dxf", ".ifc"):
                raw_cb = open(path, "r", encoding="utf-8", errors="replace").read()
                if ext == ".dxf":
                    up_cb = raw_cb.upper()
                    if "SECTION" not in up_cb or "ENTITIES" not in up_cb or "EOF" not in up_cb:
                        hard_gaps.append(f"CAD_DXF_MALFORMED: {path} missing required SECTION/ENTITIES/EOF markers")
                    if re.search(r"\b(?:nan|inf|-inf)\b", raw_cb, re.IGNORECASE):
                        hard_gaps.append(f"CAD_DXF_NONFINITE: {path} contains NaN/Inf coordinate values")
                    ent_cnt = len(re.findall(r"(?m)^\s*(?:LINE|LWPOLYLINE|POLYLINE|CIRCLE|ARC|TEXT|MTEXT|INSERT|3DFACE|SOLID|SPLINE)\s*$", up_cb))
                    if ent_cnt == 0:
                        soft_warnings.append(f"CAD_DXF_EMPTY_ENTITIES: {path} has 0 recognized geometric entities")
                else:
                    up_cb = raw_cb.upper()
                    if "ISO-10303-21;" not in up_cb or "END-ISO-10303-21;" not in up_cb or "DATA;" not in up_cb:
                        hard_gaps.append(f"BIM_IFC_MALFORMED: {path} missing ISO-10303-21/DATA/END-ISO-10303-21 structure")
                    if "IFCPROJECT(" not in up_cb:
                        hard_gaps.append(f"BIM_IFC_NO_PROJECT: {path} missing IFCPROJECT root entity")
                    ent_cnt = len(re.findall(r"(?m)^#\d+\s*=\s*IFC[A-Z0-9_]+\(", up_cb))
                    if ent_cnt == 0:
                        hard_gaps.append(f"BIM_IFC_EMPTY_DATA: {path} has 0 IFC entities in DATA section")
            elif ext in (".odt", ".ods", ".odp"):
                soft_warnings.append(f"{path}: discouraged binary format {ext}; prefer .docx/.xlsx/.pptx/.pdf/.md")
            elif ext in (".md", ".txt", ".py", ".yaml", ".yml", ".html", ".xml"):
                txt = open(path, "r", encoding="utf-8", errors="replace").read()
                artifact_texts[os.path.basename(path)] = txt[:40000]
                if len(txt.strip()) == 0:
                    hard_gaps.append(f"{path}: whitespace-only deliverable")
                elif PLACEHOLDER_RE.search(txt):
                    hard_gaps.append(f"{path}: contains unresolved placeholder token")
                if ext == ".md":
                    fm = MD_FENCED_JSON_RE.search(txt)
                    if fm:
                        try:
                            _md_obj = json.loads(fm.group(1))
                            _extract_obj_scalars(_md_obj, os.path.basename(path))
                        except Exception as je:
                            hard_gaps.append(f"MARKDOWN_FENCED_JSON_INVALID: {path}: {je}")
                if SECRET_RE.search(txt):
                    hygiene_errors.append(f"ARTIFACT_HYGIENE: potential API key detected in {path}")
        except Exception as e:
            hard_gaps.append(f"{path}: audit parse failure ({type(e).__name__}: {e})")

        if os.path.exists(path):
            hashes[path] = sha256_file(path)

    # Cross-artifact objective reconciliation against opt_metrics.json
    _opt_p = "/tmp/ple_harness/stage/opt_metrics.json"
    if not os.path.isfile(_opt_p):
        _alt_opt = os.path.join(root, "opt_metrics.json")
        if os.path.isfile(_alt_opt):
            _opt_p = _alt_opt
    if os.path.isfile(_opt_p) and deliverable_totals:
        try:
            _om = json.loads(open(_opt_p, "r", encoding="utf-8").read())
            if isinstance(_om, dict):
                _ob = _om.get("checkpoint_b_obj")
                if _ob is None:
                    _ob = _om.get("objective")
                if isinstance(_ob, (int, float)) and not isinstance(_ob, bool) and float(_ob) > 0:
                    _ob_f = float(_ob)
                    for _lbl, _val in sorted(deliverable_totals.items()):
                        if _val > 0 and abs(_ob_f - _val) / max(_ob_f, _val) > 0.005:
                            hard_gaps.append(
                                f"OBJECTIVE_RECONCILIATION_MISMATCH (NUMERIC_DESYNC): opt_metrics.json checkpoint_b_obj={_ob_f:.2f} != {_lbl}={_val:.2f} (>0.5% discrepancy)"
                            )
        except Exception:
            pass

    return {
        "hard_gaps": _dedupe(hard_gaps),
        "zip_members": zip_members_map,
        "deliverable_totals": deliverable_totals,
        "soft_warnings": _dedupe(soft_warnings),
        "deliverable_hashes": hashes,
        "created_or_modified_files": changed_files,
        "hygiene_errors": _dedupe(hygiene_errors),
        "excel_errors": _dedupe(excel_errors),
        "unverified_formula_cells": _dedupe(unverified_formula_cells),
        "calc_sheet": calc_sheet,
        "artifact_texts": artifact_texts,
    }

def _main():
    ap = argparse.ArgumentParser(description="PLE Deterministic Audit Runner")
    ap.add_argument("--args-file", dest="args_file", default="")
    ap.add_argument("--out-file", dest="out_file", default="")
    ap.add_argument("payload", nargs="?", default="")
    ns = ap.parse_args()
    if ns.args_file:
        with open(ns.args_file, "r", encoding="utf-8") as _af:
            args = json.load(_af)
    elif ns.payload and os.path.isfile(ns.payload):
        with open(ns.payload, "r", encoding="utf-8") as _af:
            args = json.load(_af)
    elif ns.payload:
        args = json.loads(ns.payload)
    else:
        print(json.dumps({"error": "USAGE: audit_runner.py --args-file <path> [--out-file <path>] | <json_payload>"}))
        sys.exit(2)

    _res_obj = run_audit(**args)
    _res_txt = json.dumps(_res_obj)
    if ns.out_file:
        _out_abs = os.path.abspath(ns.out_file)
        os.makedirs(os.path.dirname(_out_abs), exist_ok=True)
        _max_bytes = 4096
        _compact_txt = _res_txt
        _spill_path = ""
        if len(_res_txt.encode("utf-8")) > _max_bytes:
            _base_dir = os.path.dirname(os.path.dirname(_out_abs))
            _logs_dir = os.path.join(_base_dir, "logs")
            os.makedirs(_logs_dir, exist_ok=True)
            _spill_path = os.path.join(_logs_dir, "audit_full.json")
            with open(_spill_path, "w", encoding="utf-8") as _sf:
                _sf.write(_res_txt)
            _compact = {
                "hard_gaps": [str(g)[:220] for g in (_res_obj.get("hard_gaps") or [])[:15]],
                "soft_warnings": [str(w)[:160] for w in (_res_obj.get("soft_warnings") or [])[:6]],
                "hygiene_errors": [str(h)[:160] for h in (_res_obj.get("hygiene_errors") or [])[:6]],
                "excel_errors": [str(e)[:160] for e in (_res_obj.get("excel_errors") or [])[:6]],
                "unverified_formula_cells": [str(u)[:120] for u in (_res_obj.get("unverified_formula_cells") or [])[:6]],
                "created_or_modified_files": list(_res_obj.get("created_or_modified_files") or [])[:15],
                "deliverable_hashes": dict(list((_res_obj.get("deliverable_hashes") or {}).items())[:15]),
                "deliverable_totals": dict(list((_res_obj.get("deliverable_totals") or {}).items())[:10]),
                "zip_members": {k: list(v)[:10] for k, v in list((_res_obj.get("zip_members") or {}).items())[:5]},
                "full_audit_path": _spill_path,
                "truncated": True,
                "raw_bytes": len(_res_txt.encode("utf-8")),
            }
            _compact_txt = json.dumps(_compact)
            for _cap in (10, 6, 3, 1):
                if len(_compact_txt.encode("utf-8")) <= _max_bytes:
                    break
                _compact["hard_gaps"] = [str(g)[:140] for g in (_res_obj.get("hard_gaps") or [])[:_cap]]
                _compact["soft_warnings"] = _compact["soft_warnings"][:min(2, _cap)]
                _compact["hygiene_errors"] = _compact["hygiene_errors"][:min(2, _cap)]
                _compact["excel_errors"] = _compact["excel_errors"][:min(2, _cap)]
                _compact["unverified_formula_cells"] = _compact["unverified_formula_cells"][:min(2, _cap)]
                _compact["created_or_modified_files"] = _compact["created_or_modified_files"][:_cap]
                _compact["deliverable_hashes"] = dict(list(_compact["deliverable_hashes"].items())[:_cap])
                _compact["zip_members"] = {}
                _compact_txt = json.dumps(_compact)
        with open(_out_abs, "w", encoding="utf-8") as _of:
            _of.write(_compact_txt)
        print(json.dumps({"ok": True, "out_file": ns.out_file, "payload_bytes": len(_compact_txt.encode("utf-8")), "full_audit_path": _spill_path}))
    else:
        print(_res_txt)

if __name__ == "__main__":
    _main()
'''


def verify_ssot_agreement(ssot: dict[str, float], report_values: dict[str, float], rel_tol: float = 0.001) -> list[str]:
    mismatches: list[str] = []
    for k, expected in ssot.items():
        if k not in report_values:
            continue
        actual = report_values[k]
        if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
            denom = max(abs(float(expected)), 1e-9)
            if abs(float(actual) - float(expected)) / denom > rel_tol:
                mismatches.append(f"SSOT mismatch on '{k}': master={expected} vs deliverable={actual}")
    return mismatches


async def run_deterministic_audit(
    io: SessionIO,
    graph: ConstraintGraph,
    canonical_workdir: str,
    baseline_hashes: dict[str, str] | None = None,
    calc_sheet_path: str = HARNESS_CALC_SHEET,
    enforce_bijection: bool = True,
    contract_dirs: list[str] | None = None,
    required_paths: list[str] | None = None,
    stage1_clause_ids: list[str] | None = None,
    write_script_fn: Callable[[str, str], Awaitable[bool]] | None = None,
    extra_texts_for_edition_check: dict[str, str] | None = None,
) -> AuditReport:
    runner_path = f"{HARNESS_SCRIPTS_DIR}/audit_runner.py"
    if write_script_fn is not None:
        await write_script_fn(runner_path, AUDIT_RUNNER_SCRIPT)
    else:
        await io.write_text(runner_path, AUDIT_RUNNER_SCRIPT)

    specs = []
    for d in graph.deliverables.values():
        specs.append(
            {
                "canonical_path": d.canonical_path,
                "format": d.format,
                "required_columns_or_sheets": list(getattr(d, "required_columns_or_sheets", []) or []),
                "required_sheets": list(getattr(d, "required_sheets", []) or []),
                "required_columns": list(getattr(d, "required_columns", []) or []),
                "required_json_keys": list(getattr(d, "required_json_keys", []) or []),
                "min_rows": int(getattr(d, "min_rows", 0) or 0),
                "archive_members": list(getattr(d, "archive_members", []) or []),
            }
        )

    payload = {
        "root": canonical_workdir,
        "deliverables": specs,
        "baseline_hashes": baseline_hashes or {},
        "lo_eval_dir": HARNESS_LO_EVAL_DIR,
        "calc_sheet_path": calc_sheet_path,
    }
    args_file = f"{HARNESS_STAGE_DIR}/audit_args.json"
    out_file = f"{HARNESS_STAGE_DIR}/audit_result.json"
    await io.write_text(args_file, json.dumps(payload))
    cmd = f"python3 {runner_path} --args-file {args_file} --out-file {out_file}"
    res = await io.exec_cmd(cmd, timeout=120, cwd=canonical_workdir)
    if res["returncode"] != 0:
        return AuditReport(hard_gaps=[f"Audit runner crashed: {res['stderr'] or res['stdout']}"])
    raw_audit = ""
    try:
        raw_audit = (await io.read_bytes(out_file)).decode("utf-8", errors="replace").strip()
    except Exception:
        raw_audit = ""
    if not raw_audit:
        raw_audit = res.get("output") or res.get("stdout") or ""
    audit_payload_bytes = len(raw_audit.encode("utf-8"))
    data = safe_parse_json_stdout(raw_audit)
    full_data = data
    _spill_p = str(data.get("full_audit_path") or "").strip()
    if _spill_p and ("artifact_texts" not in data or "calc_sheet" not in data):
        try:
            _full_raw = (await io.read_bytes(_spill_p)).decode("utf-8", errors="replace").strip()
            if _full_raw:
                _parsed_full = safe_parse_json_stdout(_full_raw)
                if isinstance(_parsed_full, dict) and _parsed_full:
                    full_data = _parsed_full
        except Exception:
            pass
    hard_gaps = list(full_data.get("hard_gaps") or data.get("hard_gaps") or [])
    hygiene_errors = list(full_data.get("hygiene_errors") or data.get("hygiene_errors") or [])
    hard_gaps.extend(hygiene_errors)
    missing_ids: list[str] = []
    failed_ids: list[str] = []

    if enforce_bijection and graph.active_nodes(hard_only=True):
        b_gaps, missing_ids, failed_ids = check_spec_to_assert_bijection(graph, full_data.get("calc_sheet"))
        hard_gaps.extend(b_gaps)

    artifact_texts = dict(full_data.get("artifact_texts") or {})
    if extra_texts_for_edition_check:
        artifact_texts.update(extra_texts_for_edition_check)
    edition_conflicts = check_code_edition_consistency(artifact_texts)
    hard_gaps.extend(edition_conflicts)

    raw_created = list(data.get("created_or_modified_files") or [])
    if contract_dirs or required_paths:
        contracted_files, misplaced_files = filter_contracted_deliverables(
            raw_created, contract_dirs=contract_dirs, required_paths=required_paths
        )
        if misplaced_files and not contracted_files:
            hard_gaps.append(
                f"DELIVERABLE_PATH_MISMATCH: wrote {misplaced_files[:5]} outside contracted dirs {contract_dirs or required_paths}"
            )
        final_created = contracted_files
    else:
        final_created = raw_created

    if stage1_clause_ids:
        calc_obj = data.get("calc_sheet") if isinstance(data.get("calc_sheet"), dict) else {}
        ev_raw = calc_obj.get("constraints") or calc_obj.get("assertions") or []
        ev_ids: set[str] = set()
        if isinstance(ev_raw, list):
            for c in ev_raw:
                if isinstance(c, dict) and c.get("id") and (c.get("actual") is not None or c.get("observed_value") is not None):
                    ev_ids.add(str(c["id"]))
        elif isinstance(ev_raw, dict):
            for cid, c in ev_raw.items():
                if isinstance(c, dict) and (c.get("actual") is not None or c.get("observed_value") is not None):
                    ev_ids.add(str(cid))
        dropped = [cid for cid in stage1_clause_ids if cid not in ev_ids]
        if dropped:
            hard_gaps.append(f"DROPPED_STAGE1_CLAUSES: missing evaluated actual for {dropped[:15]}")

    return AuditReport(
        hard_gaps=_dedupe_ordered(hard_gaps),
        soft_warnings=_dedupe_ordered(list(data.get("soft_warnings") or [])),
        deliverable_hashes=dict(data.get("deliverable_hashes") or {}),
        created_or_modified_files=final_created,
        hygiene_errors=_dedupe_ordered(hygiene_errors),
        excel_errors=_dedupe_ordered(list(full_data.get("excel_errors") or data.get("excel_errors") or [])),
        audit_payload_bytes=audit_payload_bytes,
        bijection_missing_ids=missing_ids,
        bijection_failed_ids=failed_ids,
        edition_conflicts=edition_conflicts,
        unverified_formula_cells=_dedupe_ordered(list(data.get("unverified_formula_cells") or [])),
    )


async def evaluate_and_commit_checkpoint_b(
    io: SessionIO,
    graph: ConstraintGraph,
    gatekeeper: GatekeeperState,
    canonical_workdir: str,
    checkpoint_a_dir: str,
    deliverable_paths: list[str],
    baseline_hashes: dict[str, str] | None = None,
    objective_a: float | None = None,
    objective_b: float | None = None,
    minimize_objective: bool = True,
    write_script_fn: Callable[[str, str], Awaitable[bool]] | None = None,
) -> AuditReport:
    """Atomic Checkpoint B Commit Law:
    Keep Checkpoint B ONLY IF audit returns G=1 (0 hard gaps, >=1 deliverable) AND
    (when objectives are provided) objective_b strictly improves over objective_a.
    Otherwise roll back atomically from checkpoint_a_dir!
    """
    report = await run_deterministic_audit(
        io,
        graph,
        canonical_workdir,
        baseline_hashes=baseline_hashes,
        enforce_bijection=bool(graph.active_nodes(hard_only=True)),
        write_script_fn=write_script_fn,
    )
    improved = True
    if objective_a is not None and objective_b is not None:
        improved = (objective_b < objective_a - 1e-9) if minimize_objective else (objective_b > objective_a + 1e-9)

    if report.passed and len(report.hard_gaps) <= gatekeeper.best_hard_gaps and improved:
        gatekeeper.best_hard_gaps = len(report.hard_gaps)
        gatekeeper.best_deliverable_hashes = dict(report.deliverable_hashes)
        if objective_b is not None:
            gatekeeper.best_objective = objective_b
        gatekeeper.last_audit = report
        report.promoted = True
        return report

    for dst in deliverable_paths:
        rel = os.path.relpath(dst, canonical_workdir) if os.path.isabs(dst) and dst.startswith(canonical_workdir) else os.path.basename(dst)
        src = os.path.join(checkpoint_a_dir, rel)
        await io.exec_cmd(f"if [ -f {json.dumps(src)} ]; then cp -f {json.dumps(src)} {json.dumps(dst)}; fi", timeout=30)
    report.rolled_back = True
    report.promoted = False
    return report


audit_deliverables_on_disk = run_deterministic_audit


_FINAL_MSG_METRIC_NUM_RE = re.compile(
    r"(?:total[ _-]?cost|cost|voltage[ _-]?drop|ampacity|load|power|margin|efficiency|mass|weight|score|sum|total)"
    r"\s*(?:=|:|is|of)?\s*\$?([0-9][0-9,]*(?:\.[0-9]+)?)",
    re.IGNORECASE,
)
_GENERIC_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])([0-9][0-9,]*(?:\.[0-9]+)?)(?![A-Za-z0-9_])")


def _extract_numbers_from_text(text: str) -> list[float]:
    nums: list[float] = []
    for m in _GENERIC_NUM_RE.finditer(text or ""):
        try:
            nums.append(float(m.group(1).replace(",", "")))
        except ValueError:
            pass
    return nums


def run_blind_reverse_grader(
    root_dir: str,
    candidate_paths: list[str],
    final_message: str = "",
    lo_eval_dir: str = HARNESS_LO_EVAL_DIR,
    rel_tol: float = 0.005,
) -> dict[str, Any]:
    """U7 Blind Reverse-Grader Contract Simulator (ZERO solver-state leakage)."""
    hygiene_errs, soft_warnings = validate_artifact_hygiene(
        root_dir=root_dir,
        candidate_paths=candidate_paths,
        final_message=final_message,
    )
    excel_errors: list[str] = []
    pdf_errors: list[str] = []
    citation_mismatches: list[str] = []
    parsed_numbers: list[float] = []
    regular_files: list[str] = []

    for fp in candidate_paths:
        if not fp or os.path.islink(fp) or not os.path.isfile(fp):
            continue
        if os.path.basename(fp).lower() in (".keep", ".gitkeep", ".ds_store"):
            continue
        if os.path.getsize(fp) == 0:
            hygiene_errs.append(f"BLIND_GRADER: 0-byte deliverable {fp}")
            continue
        regular_files.append(fp)
        ext = os.path.splitext(fp)[1].lower()

        if ext in (".xlsx", ".xlsm"):
            try:
                import openpyxl
                eval_path = fp
                lo_bin = shutil.which("libreoffice") or shutil.which("soffice")
                if lo_bin:
                    os.makedirs(lo_eval_dir, exist_ok=True)
                    try:
                        subprocess.run(
                            [lo_bin, "--headless", "--convert-to", "xlsx", "--outdir", lo_eval_dir, fp],
                            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                        )
                        cand = os.path.join(lo_eval_dir, os.path.basename(fp))
                        if os.path.isfile(cand):
                            eval_path = cand
                    except Exception as exc:
                        soft_warnings.append(f"LibreOffice recalc skipped ({type(exc).__name__})")
                wb_v = openpyxl.load_workbook(eval_path, data_only=True)
                wb_f = openpyxl.load_workbook(fp, data_only=False)
                for sn in wb_v.sheetnames:
                    ws_v = wb_v[sn]
                    ws_f = wb_f[sn] if sn in wb_f.sheetnames else None
                    for r in range(1, (ws_v.max_row or 0) + 1):
                        for c in range(1, (ws_v.max_column or 0) + 1):
                            v = ws_v.cell(r, c).value
                            fv = ws_f.cell(r, c).value if ws_f is not None else None
                            for probe in (v, fv):
                                if isinstance(probe, str) and any(tok in probe for tok in _EXCEL_ERR_TOKENS_LOCAL):
                                    excel_errors.append(f"{os.path.basename(fp)}!{sn}!R{r}C{c}: Excel error '{probe}'")
                                    break
                            if isinstance(v, (int, float)) and not isinstance(v, bool):
                                parsed_numbers.append(float(v))
                            elif isinstance(v, str):
                                parsed_numbers.extend(_extract_numbers_from_text(v))
                wb_v.close()
                wb_f.close()
            except ImportError:
                try:
                    with zipfile.ZipFile(fp, "r") as zf:
                        shared: list[str] = []
                        if "xl/sharedStrings.xml" in zf.namelist():
                            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                            for si in sroot.iter():
                                if si.tag.endswith("}si") or si.tag == "si":
                                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"))
                        for name in sorted(zf.namelist()):
                            if not (name.startswith("xl/worksheets/sheet") and name.endswith(".xml")):
                                continue
                            wroot = ET.fromstring(zf.read(name))
                            for cell in wroot.iter():
                                if not (cell.tag.endswith("}c") or cell.tag == "c"):
                                    continue
                                ctype = cell.attrib.get("t", "")
                                ref = cell.attrib.get("r", "?")
                                val_txt = ""
                                for ch in cell:
                                    if ch.tag.endswith("}v") or ch.tag == "v":
                                        val_txt = ch.text or ""
                                    elif ch.tag.endswith("}is") or ch.tag == "is":
                                        val_txt = "".join(t.text or "" for t in ch.iter() if t.tag.endswith("}t") or t.tag == "t")
                                if ctype == "s" and val_txt.isdigit() and int(val_txt) < len(shared):
                                    val_txt = shared[int(val_txt)]
                                if any(tok in val_txt for tok in _EXCEL_ERR_TOKENS_LOCAL):
                                    excel_errors.append(f"{os.path.basename(fp)}!{os.path.basename(name)}!{ref}: Excel error '{val_txt}'")
                                else:
                                    parsed_numbers.extend(_extract_numbers_from_text(val_txt))
                except Exception as zexc:
                    excel_errors.append(f"{os.path.basename(fp)}: xlsx stdlib read failure ({type(zexc).__name__}: {zexc})")
            except Exception as exc:
                excel_errors.append(f"{os.path.basename(fp)}: openpyxl read failure ({type(exc).__name__}: {exc})")
        elif ext == ".csv":
            try:
                with open(fp, "r", encoding="utf-8", errors="replace", newline="") as fh:
                    for row in csv.reader(fh):
                        for cell in row:
                            if any(tok in cell for tok in _EXCEL_ERR_TOKENS_LOCAL):
                                excel_errors.append(f"{os.path.basename(fp)}: error token '{cell}'")
                            parsed_numbers.extend(_extract_numbers_from_text(cell))
            except Exception as exc:
                hygiene_errs.append(f"{os.path.basename(fp)}: CSV parse failure ({exc})")
        elif ext == ".json":
            try:
                raw_txt = open(fp, "r", encoding="utf-8", errors="replace").read()
                json.loads(raw_txt)
                parsed_numbers.extend(_extract_numbers_from_text(raw_txt))
            except Exception as exc:
                hygiene_errs.append(f"{os.path.basename(fp)}: JSON parse failure ({exc})")
        elif ext == ".pdf":
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    try:
                        import pymupdf as fitz
                    except ImportError:
                        import fitz
                doc = fitz.open(fp)
                if len(doc) == 0:
                    pdf_errors.append(f"{os.path.basename(fp)}: 0-page PDF")
                else:
                    txt = "\n".join(pg.get_text("text") for pg in doc)
                    parsed_numbers.extend(_extract_numbers_from_text(txt))
                doc.close()
            except ImportError:
                soft_warnings.append(f"{os.path.basename(fp)}: PyMuPDF unavailable for PDF text audit")
            except Exception as exc:
                pdf_errors.append(f"{os.path.basename(fp)}: PDF read error ({exc})")
        elif ext == ".zip":
            if not zipfile.is_zipfile(fp):
                hygiene_errs.append(f"{os.path.basename(fp)}: corrupt or invalid ZIP archive")
            else:
                try:
                    with zipfile.ZipFile(fp, "r") as zf:
                        bad_crc = zf.testzip()
                        if bad_crc is not None:
                            hygiene_errs.append(f"{os.path.basename(fp)}: ZIP CRC error on '{bad_crc}'")
                        real_members = []
                        for zi in zf.infolist():
                            nm = zi.filename.replace("\\", "/")
                            parts = [pt for pt in nm.split("/") if pt]
                            if os.path.isabs(nm) or ".." in parts:
                                hygiene_errs.append(f"{os.path.basename(fp)}: zip-slip path traversal '{zi.filename}'")
                                continue
                            if zi.is_dir() or nm.startswith("__MACOSX/"):
                                continue
                            if os.path.basename(nm).lower() in (".keep", ".gitkeep", ".ds_store"):
                                continue
                            if zi.file_size > 0:
                                real_members.append(zi)
                        if not real_members:
                            hygiene_errs.append(f"{os.path.basename(fp)}: ZIP archive contains 0 non-empty deliverable files")
                        else:
                            with tempfile.TemporaryDirectory(prefix="ple_zip_vpc_") as ztmp:
                                for zi in real_members[:100]:
                                    mext = os.path.splitext(zi.filename)[1].lower()
                                    if mext in (".xlsx", ".xlsm"):
                                        inner_fp = os.path.join(ztmp, os.path.basename(zi.filename))
                                        with zf.open(zi, "r") as zsrc, open(inner_fp, "wb") as zdst:
                                            zdst.write(zsrc.read())
                                        try:
                                            import openpyxl
                                            wb_v = openpyxl.load_workbook(inner_fp, data_only=True)
                                            wb_f = openpyxl.load_workbook(inner_fp, data_only=False)
                                            for sn in wb_v.sheetnames:
                                                ws_v = wb_v[sn]
                                                ws_f = wb_f[sn] if sn in wb_f.sheetnames else None
                                                for r in range(1, (ws_v.max_row or 0) + 1):
                                                    for c in range(1, (ws_v.max_column or 0) + 1):
                                                        v = ws_v.cell(r, c).value
                                                        fv = ws_f.cell(r, c).value if ws_f is not None else None
                                                        for probe in (v, fv):
                                                            if isinstance(probe, str) and any(tok in probe for tok in _EXCEL_ERR_TOKENS_LOCAL):
                                                                excel_errors.append(f"{os.path.basename(fp)}::{zi.filename}!{sn}!R{r}C{c}: Excel error '{probe}'")
                                                                break
                                                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                                                            parsed_numbers.append(float(v))
                                                        elif isinstance(v, str):
                                                            parsed_numbers.extend(_extract_numbers_from_text(v))
                                            wb_v.close()
                                            wb_f.close()
                                        except ImportError:
                                            with zipfile.ZipFile(inner_fp, "r") as izf:
                                                for iname in sorted(izf.namelist()):
                                                    if iname.startswith("xl/worksheets/sheet") and iname.endswith(".xml"):
                                                        raw_xml = izf.read(iname).decode("utf-8", errors="replace")
                                                        for tok in _EXCEL_ERR_TOKENS_LOCAL:
                                                            if tok in raw_xml:
                                                                excel_errors.append(f"{os.path.basename(fp)}::{zi.filename}!{os.path.basename(iname)}: Excel error '{tok}'")
                                    elif mext in (".csv", ".json", ".md", ".txt", ".yaml", ".yml"):
                                        raw_m = zf.read(zi.filename).decode("utf-8", errors="replace")
                                        for tok in _EXCEL_ERR_TOKENS_LOCAL:
                                            if tok in raw_m:
                                                excel_errors.append(f"{os.path.basename(fp)}::{zi.filename}: error token '{tok}'")
                                        parsed_numbers.extend(_extract_numbers_from_text(raw_m))
                except Exception as exc:
                    hygiene_errs.append(f"{os.path.basename(fp)}: ZIP inspect failure ({type(exc).__name__}: {exc})")
        elif ext in (".txt", ".md", ".yaml", ".yml", ".html", ".xml"):
            try:
                txt = open(fp, "r", encoding="utf-8", errors="replace").read()
                parsed_numbers.extend(_extract_numbers_from_text(txt))
            except Exception:
                pass

    if final_message and regular_files:
        fm_low = final_message.lower()
        cited_any = any(os.path.basename(fp).lower() in fm_low for fp in regular_files)
        if not cited_any:
            citation_mismatches.append(
                f"FINAL_MSG_CITATION_MISSING: final_message does not name any delivered file ({[os.path.basename(f) for f in regular_files[:5]]})"
            )
        if parsed_numbers:
            for m in _FINAL_MSG_METRIC_NUM_RE.finditer(final_message):
                try:
                    claimed = float(m.group(1).replace(",", ""))
                except ValueError:
                    continue
                if abs(claimed) < 1e-9:
                    continue
                matched = any(
                    abs(claimed - pn) / max(abs(claimed), 1e-9) <= rel_tol
                    for pn in parsed_numbers
                )
                if not matched:
                    citation_mismatches.append(
                        f"FINAL_MSG_NUMERIC_MISMATCH: claimed metric value {claimed} in final_message not found in parsed deliverable bytes"
                    )

    hard_defects = _dedupe_ordered(hygiene_errs + excel_errors + pdf_errors + citation_mismatches)
    return {
        "passed": len(hard_defects) == 0 and len(regular_files) > 0,
        "deliverables_count": len(regular_files),
        "hard_defects": hard_defects,
        "hygiene_errors": _dedupe_ordered(hygiene_errs),
        "excel_errors": _dedupe_ordered(excel_errors),
        "pdf_errors": _dedupe_ordered(pdf_errors),
        "citation_mismatches": _dedupe_ordered(citation_mismatches),
        "soft_warnings": _dedupe_ordered(soft_warnings),
    }


_RESCUE_EXTS = (
    ".xlsx", ".xlsm", ".csv", ".json", ".yaml", ".yml", ".md", ".txt",
    ".pdf", ".docx", ".pptx", ".ifc", ".dxf", ".html", ".xml", ".zip",
)


def filter_contracted_deliverables(
    created_files: list[str],
    contract_dirs: list[str] | None = None,
    required_paths: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """U1/U2: Split created/modified files into (contracted_deliverables, misplaced_or_scratch)."""
    if not contract_dirs and not required_paths:
        return list(created_files), []
    norm_dirs = [os.path.normpath(d) for d in (contract_dirs or []) if d]
    norm_req = {os.path.normpath(p) for p in (required_paths or []) if p}
    for p in norm_req:
        d = os.path.dirname(p) if os.path.splitext(p)[1] else p
        if d and d not in norm_dirs:
            norm_dirs.append(d)

    contracted: list[str] = []
    misplaced: list[str] = []
    for f in created_files:
        nf = os.path.normpath(f)
        if nf in norm_req or any(nf == cd or nf.startswith(cd + os.sep) for cd in norm_dirs):
            contracted.append(nf)
        else:
            misplaced.append(nf)
    return contracted, misplaced


def rescue_misplaced_deliverables_local(
    candidate_dirs: list[str],
    required_paths: list[str],
    initial_manifest: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """U2: Local/unit-testable Misplaced-File Auto-Rescue copying misplaced deliverables to exact required paths."""
    init = {os.path.normpath(k): v for k, v in (initial_manifest or {}).items()}
    candidates: list[str] = []
    seen: set[str] = set()
    for d in candidate_dirs:
        if not d or not os.path.isdir(d):
            continue
        for dp, dns, fns in os.walk(d):
            dns[:] = [x for x in sorted(dns) if x not in (".git", "__pycache__", "checkpoints", "extracted", "logs", "lib", "scripts")]
            for fn in sorted(fns):
                fp = os.path.normpath(os.path.join(dp, fn))
                if fp in seen or os.path.islink(fp):
                    continue
                if os.path.splitext(fn)[1].lower() not in _RESCUE_EXTS:
                    continue
                if fn in ("calc_sheet.json", "blackboard.json", "workspace_dossier.json", "template_schemas.json", "telemetry.json", "run_metrics.json"):
                    continue
                st = os.stat(fp)
                prev = init.get(fp)
                if prev is not None and int(prev.get("size", -1)) == int(st.st_size) and prev.get("mtime") == round(float(st.st_mtime), 3):
                    continue
                seen.add(fp)
                candidates.append(fp)

    rescued: list[dict[str, str]] = []
    for req in required_paths:
        req_norm = os.path.normpath(req)
        if os.path.isfile(req_norm):
            continue
        req_base = os.path.basename(req_norm).lower()
        req_ext = os.path.splitext(req_base)[1]
        match = next((c for c in candidates if os.path.basename(c).lower() == req_base), None)
        if match is None and req_ext:
            match = next((c for c in candidates if os.path.splitext(c)[1].lower() == req_ext), None)
        if match and os.path.normpath(match) != req_norm:
            os.makedirs(os.path.dirname(req_norm), exist_ok=True)
            shutil.copy2(match, req_norm)
            rescued.append({"src": match, "dst": req_norm})
    return {"rescued": rescued, "candidates_scanned": len(candidates)}


async def rescue_misplaced_deliverables(
    io: SessionIO,
    canonical_workdir: str,
    session_workdir: str,
    required_paths: list[str],
    initial_manifest: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """U2: Container-side Misplaced-File Auto-Rescue across session_workdir, stage, and canonical_workdir."""
    if not required_paths:
        return {"rescued": [], "candidates_scanned": 0}
    scan_dirs = []
    for d in (canonical_workdir, session_workdir, HARNESS_STAGE_DIR):
        if d and d not in scan_dirs:
            scan_dirs.append(d)
    rescue_script = (
        "import json, os, shutil, sys\n"
        "if len(sys.argv) >= 3 and sys.argv[1] == '--args-file':\n"
        "    cfg = json.load(open(sys.argv[2], 'r', encoding='utf-8'))\n"
        "else:\n"
        "    cfg = json.loads(sys.argv[1])\n"
        "exts = {'.xlsx','.xlsm','.csv','.json','.yaml','.yml','.md','.txt','.pdf','.docx','.pptx','.ifc','.dxf','.html','.xml','.zip'}\n"
        "skip = {'calc_sheet.json','blackboard.json','workspace_dossier.json','template_schemas.json','telemetry.json','run_metrics.json'}\n"
        "init = cfg.get('init') or {}\n"
        "cands = []\n"
        "for d in cfg.get('dirs') or []:\n"
        "    if not os.path.isdir(d): continue\n"
        "    for dp, dns, fns in os.walk(d):\n"
        "        dns[:] = [x for x in sorted(dns) if x not in ('.git','__pycache__','checkpoints','extracted','logs','lib','scripts')]\n"
        "        for fn in sorted(fns):\n"
        "            fp = os.path.normpath(os.path.join(dp, fn))\n"
        "            if fn in skip or os.path.islink(fp) or os.path.splitext(fn)[1].lower() not in exts: continue\n"
        "            st = os.stat(fp)\n"
        "            pv = init.get(fp)\n"
        "            if pv and pv.get('size') == int(st.st_size): continue\n"
        "            cands.append(fp)\n"
        "rescued = []\n"
        "for req in cfg.get('reqs') or []:\n"
        "    rn = os.path.normpath(req)\n"
        "    if os.path.isfile(rn): continue\n"
        "    rb = os.path.basename(rn).lower(); rext = os.path.splitext(rb)[1]\n"
        "    m = next((c for c in cands if os.path.basename(c).lower() == rb), None)\n"
        "    if m is None and rext: m = next((c for c in cands if os.path.splitext(c)[1].lower() == rext), None)\n"
        "    if m and os.path.normpath(m) != rn:\n"
        "        os.makedirs(os.path.dirname(rn), exist_ok=True)\n"
        "        shutil.copy2(m, rn)\n"
        "        rescued.append({'src': m, 'dst': rn})\n"
        "print(json.dumps({'rescued': rescued, 'candidates_scanned': len(cands)}))\n"
    )
    payload = {"dirs": scan_dirs, "reqs": required_paths, "init": initial_manifest or {}}
    script_file = f"{HARNESS_SCRIPTS_DIR}/rescue_runner.py"
    args_file = f"{HARNESS_STAGE_DIR}/rescue_args.json"
    await io.write_text(script_file, rescue_script)
    await io.write_text(args_file, json.dumps(payload))
    cmd = f"python3 {script_file} --args-file {args_file}"
    res = await io.exec_cmd(cmd, timeout=30, cwd=canonical_workdir)
    raw = res.get("output") or res.get("stdout") or ""
    parsed = safe_parse_json_stdout(raw)
    return parsed if isinstance(parsed, dict) else {"rescued": [], "candidates_scanned": 0}


# ── v17 Pinnacle Anti-Goodhart Certificate Validator, Cross-Artifact Reconciler & Gap Triage ──

def validate_opt_metrics_certificate(
    opt_metrics: dict[str, Any] | None,
    root_dir: str = "",
) -> dict[str, Any]:
    """Zero-Trust Optimization Certificate validator (Anti-Goodhart).

    Blocks fabricated round-number duality_gap=0.0 or rmi=1.0 without verifiable provenance:
      - duality_gap is accepted ONLY when relaxed_bound is valid for direction, solver_status == 'optimal',
        and source_script exists on disk (when provided/checked). Otherwise reset to None.
      - rmi is accepted ONLY when perturbation_report has n_total >= 4 recorded trials. Otherwise reset to None.
    """
    if not isinstance(opt_metrics, dict):
        return {
            "opt_verified": False,
            "duality_gap": None,
            "rmi": None,
            "checkpoint_a_obj": None,
            "checkpoint_b_obj": None,
            "issues": ["UNVERIFIED_OPT_CERTIFICATE: opt_metrics missing or not a JSON object"],
        }

    issues: list[str] = []
    oa = opt_metrics.get("checkpoint_a_obj")
    ob = opt_metrics.get("checkpoint_b_obj")
    if ob is None:
        ob = opt_metrics.get("objective")
    oa_f = float(oa) if isinstance(oa, (int, float)) and not isinstance(oa, bool) else None
    ob_f = float(ob) if isinstance(ob, (int, float)) and not isinstance(ob, bool) else None

    direction = str(opt_metrics.get("direction", "min") or "min").strip().lower()
    solver_status = str(opt_metrics.get("solver_status", "") or "").strip().lower()
    relaxed_bound = opt_metrics.get("relaxed_bound")
    source_script = str(opt_metrics.get("source_script", "") or "").strip()

    script_ok = False
    if source_script:
        cand_paths = [source_script]
        if root_dir and not os.path.isabs(source_script):
            cand_paths.append(os.path.join(root_dir, source_script))
        script_ok = any(os.path.isfile(cp) for cp in cand_paths)
        if not script_ok:
            issues.append(f"UNVERIFIED_OPT_CERTIFICATE: source_script '{source_script}' does not exist on disk")
    else:
        issues.append("UNVERIFIED_OPT_CERTIFICATE: missing source_script provenance")

    verified_gap: float | None = None
    if (
        ob_f is not None
        and relaxed_bound is not None
        and isinstance(relaxed_bound, (int, float))
        and not isinstance(relaxed_bound, bool)
        and solver_status == "optimal"
        and script_ok
    ):
        rb_f = float(relaxed_bound)
        valid_bound = (rb_f <= ob_f * 1.001 + 1e-9) if direction == "min" else (rb_f >= ob_f * 0.999 - 1e-9)
        if valid_bound and max(abs(ob_f), 1e-9) > 0:
            verified_gap = round(abs(ob_f - rb_f) / max(abs(ob_f), 1e-9), 6)
        else:
            issues.append(f"UNVERIFIED_OPT_CERTIFICATE: relaxed_bound={rb_f} invalid for direction='{direction}' and obj={ob_f}")
    else:
        if opt_metrics.get("duality_gap") is not None:
            issues.append("UNVERIFIED_OPT_CERTIFICATE: raw duality_gap stripped (requires relaxed_bound + solver_status=='optimal' + existing source_script)")

    verified_rmi: float | None = None
    prep = opt_metrics.get("perturbation_report")
    if isinstance(prep, dict) and int(prep.get("n_total", 0) or 0) >= 4:
        n_tot = int(prep["n_total"])
        n_pass = int(prep.get("n_passed", 0) or 0)
        verified_rmi = round(max(0.0, min(1.0, n_pass / float(n_tot))), 4)
    else:
        if opt_metrics.get("rmi") is not None:
            issues.append("UNVERIFIED_OPT_CERTIFICATE: raw rmi stripped (requires perturbation_report with n_total >= 4)")

    opt_verified = (len(issues) == 0) and (ob_f is not None)
    return {
        "opt_verified": opt_verified,
        "duality_gap": verified_gap,
        "rmi": verified_rmi,
        "checkpoint_a_obj": oa_f,
        "checkpoint_b_obj": ob_f,
        "issues": issues,
    }


def reconcile_cross_artifact_objectives(
    opt_metrics: dict[str, Any] | None,
    deliverable_totals: dict[str, float] | None,
    rel_tol: float = 0.005,
) -> list[str]:
    """Compare opt_metrics objective against extracted deliverable totals; flag >rel_tol mismatch or missing totals."""
    gaps: list[str] = []
    if not isinstance(opt_metrics, dict):
        return gaps
    ob = opt_metrics.get("checkpoint_b_obj")
    if ob is None:
        ob = opt_metrics.get("objective")
    if not isinstance(ob, (int, float)) or isinstance(ob, bool) or float(ob) <= 0:
        return gaps
    ob_f = float(ob)
    pos_totals = {
        lbl: float(val)
        for lbl, val in sorted((deliverable_totals or {}).items())
        if isinstance(val, (int, float)) and not isinstance(val, bool) and float(val) > 0
    }
    if not pos_totals:
        gaps.append(
            f"UNRECONCILED_OBJECTIVE_TOTAL: opt_metrics reports objective={ob_f:.2f} "
            "but 0 positive deliverable totals were extracted for cross-artifact reconciliation"
        )
        return gaps
    for lbl, vf in pos_totals.items():
        if abs(ob_f - vf) / max(ob_f, vf) > rel_tol:
            gaps.append(
                f"OBJECTIVE_RECONCILIATION_MISMATCH (NUMERIC_DESYNC): opt_metrics checkpoint_b_obj={ob_f:.2f} != {lbl}={vf:.2f} (>{rel_tol*100:.1f}%)"
            )
    return gaps


def classify_audit_gaps(hard_gaps: list[str] | None) -> dict[str, list[str]]:
    """Triage hard gaps into CONTRACT_ERROR vs DESIGN_ERROR so heal never chases fabricated requirements."""
    contract_errs: list[str] = []
    design_errs: list[str] = []
    for g in (hard_gaps or []):
        gs = str(g)
        if "ignored non-file archive_members" in gs or "CONTRACT_ERROR" in gs:
            contract_errs.append(gs)
        else:
            design_errs.append(gs)
    return {"CONTRACT_ERROR": contract_errs, "DESIGN_ERROR": design_errs}


def build_evidence_bound_redteam_digest(
    audit: AuditReport,
    zip_members: dict[str, list[str]] | None = None,
    opt_cert: dict[str, Any] | None = None,
) -> str:
    """Compact immutable ground-truth audit digest injected into Stage 4 Red-Team."""
    lines = ["## IMMUTABLE GROUND-TRUTH AUDIT DIGEST (DO NOT CONTRADICT)"]
    lines.append(f"- **Deliverables Created/Modified ({len(audit.created_or_modified_files)}):** {audit.created_or_modified_files[:15]}")
    lines.append(f"- **Hard Gaps ({len(audit.hard_gaps)}):**")
    if audit.hard_gaps:
        for g in audit.hard_gaps[:20]:
            lines.append(f"  - {g}")
    else:
        lines.append("  - (None)")
    if audit.bijection_missing_ids:
        lines.append(f"- **Missing ConstraintProof IDs ({len(audit.bijection_missing_ids)}):** {audit.bijection_missing_ids[:20]}")
        lines.append("  - Remediation: call `ple_eng.record_constraint_proof(clause_id, actual, limit, op='<=', unit=..., source=...)` for each missing ID.")
    if audit.bijection_failed_ids:
        lines.append(f"- **Failed ConstraintProof IDs ({len(audit.bijection_failed_ids)}):** {audit.bijection_failed_ids[:20]}")
    if audit.edition_conflicts:
        lines.append(f"- **Code-of-Record Edition Conflicts ({len(audit.edition_conflicts)}):** {audit.edition_conflicts[:10]}")
    if zip_members:
        lines.append("- **Actual Verified ZIP Members:**")
        for zp, mems in sorted(zip_members.items()):
            lines.append(f"  - `{zp}`: {mems[:25]}")
    if isinstance(opt_cert, dict):
        lines.append(
            f"- **Optimization Certificate:** opt_verified={opt_cert.get('opt_verified')} | "
            f"O_A={opt_cert.get('checkpoint_a_obj')} | O_B={opt_cert.get('checkpoint_b_obj')} | "
            f"duality_gap={opt_cert.get('duality_gap')} | rmi={opt_cert.get('rmi')}"
        )
        if opt_cert.get("issues"):
            lines.append(f"  - Certificate issues: {opt_cert['issues'][:5]}")
    lines.append(
        "- **MANDATORY RULE:** If Hard Gaps > 0, Missing/Failed ConstraintProof IDs > 0, or Edition Conflicts > 0, "
        "you MUST output `VERDICT: FAIL` and NEVER claim 'verified successfully' or '100% compliant'."
    )
    return "\n".join(lines)[:4000]


# ── v18 Unified XLSX Inspector, Param-Ledger Validator, Verifier AST Audit, Prose Numeric Audit & 4-Gate Lattice ──

def _norm_header_tok(val: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(val or "").strip().lower())


def inspect_xlsx_structure(
    path: str,
    max_header_scan: int = 15,
    force_stdlib: bool = False,
) -> dict[str, Any]:
    """Unified XLSX inspector working identically under openpyxl and pure stdlib XML (handles blank rows)."""
    import xml.etree.ElementTree as _et
    import zipfile as _zf

    sheet_names: list[str] = []
    header_cells: set[str] = set()
    per_sheet: dict[str, dict[str, int]] = {}
    max_data_rows = 0

    def _analyze_rows(rows_list: list[list[Any]]) -> tuple[int, int]:
        best_hdr_idx = 0
        best_hdr_score = -1
        non_empty_rows: list[tuple[int, list[str]]] = []
        for idx, vals in enumerate(rows_list, 1):
            clean = [str(v).strip() for v in vals if v is not None and str(v).strip()]
            if not clean:
                continue
            non_empty_rows.append((idx, clean))
            if idx <= max_header_scan:
                for c in clean:
                    header_cells.add(_norm_header_tok(c))
                txt_cells = sum(1 for c in clean if any(ch.isalpha() for ch in c))
                score = len(clean) * 10 + txt_cells * 5
                if score > best_hdr_score:
                    best_hdr_score = score
                    best_hdr_idx = idx
        data_rows = sum(1 for idx, _ in non_empty_rows if idx > best_hdr_idx) if best_hdr_idx > 0 else 0
        return best_hdr_idx, data_rows

    used_openpyxl = False
    if not force_stdlib:
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            sheet_names = list(wb.sheetnames)
            for sn in sheet_names:
                ws = wb[sn]
                rows_list = [list(r) for r in ws.iter_rows(values_only=True)]
                h_idx, d_rows = _analyze_rows(rows_list)
                per_sheet[sn] = {"header_row_idx": h_idx, "data_rows": d_rows}
                max_data_rows = max(max_data_rows, d_rows)
            wb.close()
            used_openpyxl = True
        except Exception:
            sheet_names = []
            header_cells = set()
            per_sheet = {}
            max_data_rows = 0

    if not used_openpyxl:
        with _zf.ZipFile(path, "r") as xzf:
            names = set(xzf.namelist())
            if "xl/workbook.xml" in names:
                wroot = _et.fromstring(xzf.read("xl/workbook.xml"))
                for el in wroot.iter():
                    if el.tag.endswith("}sheet") or el.tag == "sheet":
                        nm = el.attrib.get("name")
                        if nm:
                            sheet_names.append(nm)
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                sroot = _et.fromstring(xzf.read("xl/sharedStrings.xml"))
                for si in sroot.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        shared.append("".join(
                            t.text or "" for t in si.iter()
                            if t.tag.endswith("}t") or t.tag == "t"
                        ))
            sheet_xmls = sorted(
                n for n in names
                if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            )
            for s_i, s_xml in enumerate(sheet_xmls):
                sname = sheet_names[s_i] if s_i < len(sheet_names) else os.path.basename(s_xml)
                root = _et.fromstring(xzf.read(s_xml))
                rows_by_num: dict[int, list[str]] = {}
                seq_num = 0
                for row_el in root.iter():
                    if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                        continue
                    seq_num += 1
                    r_attr = row_el.attrib.get("r")
                    r_num = int(r_attr) if (r_attr and r_attr.isdigit()) else seq_num
                    rvals: list[str] = []
                    for c_el in row_el:
                        if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                            continue
                        t_attr = c_el.attrib.get("t", "")
                        val = ""
                        if t_attr == "inlineStr":
                            val = "".join(
                                t.text or "" for t in c_el.iter()
                                if t.tag.endswith("}t") or t.tag == "t"
                            )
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
                        if val != "":
                            rvals.append(val)
                    rows_by_num[r_num] = rvals
                max_r = max(rows_by_num.keys()) if rows_by_num else 0
                rows_list = [rows_by_num.get(r_i, []) for r_i in range(1, max_r + 1)]
                h_idx, d_rows = _analyze_rows(rows_list)
                per_sheet[sname] = {"header_row_idx": h_idx, "data_rows": d_rows}
                max_data_rows = max(max_data_rows, d_rows)

    return {
        "sheet_names": sheet_names,
        "header_cells": sorted(header_cells),
        "per_sheet": per_sheet,
        "max_data_rows": max_data_rows,
        "backend": "openpyxl" if used_openpyxl else "stdlib_xml",
    }


def validate_param_ledger(ledger: dict[str, Any] | list[dict[str, Any]] | None) -> list[str]:
    """Flag any parameter with competing_values lacking explicit resolution_rule or rejected_reason."""
    gaps: list[str] = []
    if not ledger:
        return gaps
    entries = ledger.get("parameters", ledger.get("entries", [])) if isinstance(ledger, dict) else ledger
    if isinstance(entries, dict):
        entries = [dict(name=k, **v) for k, v in entries.items() if isinstance(v, dict)]
    for idx, entry in enumerate(entries or []):
        if not isinstance(entry, dict):
            continue
        pname = str(entry.get("name") or entry.get("param") or entry.get("id") or f"param_{idx}")
        competing = entry.get("competing_values") or entry.get("candidates") or []
        if isinstance(competing, list) and len(competing) >= 2:
            rule = str(entry.get("resolution_rule") or entry.get("precedence_rule") or "").strip()
            rej_top = str(entry.get("rejected_reason") or "").strip()
            has_per_item_rej = any(
                isinstance(c, dict) and str(c.get("rejected_reason") or "").strip()
                for c in competing
            )
            if not rule and not rej_top and not has_per_item_rej:
                gaps.append(
                    f"PARAM_LEDGER_UNRESOLVED_CONFLICT: '{pname}' has {len(competing)} competing values "
                    "without resolution_rule or rejected_reason"
                )
    return gaps


def audit_independent_verifier_script(
    script_text: str,
    forbidden_modules: tuple[str, ...] = ("solve_engine", "solve_and_emit", "solve_design", "solve_and_build"),
) -> list[str]:
    """AST-check that Stage-4 independent verifier script does NOT import the primary solver module."""
    import ast

    gaps: list[str] = []
    if not (script_text or "").strip():
        return ["INDEPENDENT_VERIFIER_EMPTY: verifier script is empty"]
    try:
        tree = ast.parse(script_text)
    except SyntaxError as exc:
        return [f"INDEPENDENT_VERIFIER_SYNTAX_ERROR: {exc}"]

    forb = {m.strip().lower() for m in forbidden_modules}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = str(alias.name or "").split(".")[0].lower()
                if root_mod in forb or str(alias.name or "").lower() in forb:
                    gaps.append(
                        f"INDEPENDENT_VERIFIER_SOLVER_IMPORT: forbidden import '{alias.name}' breaks independence"
                    )
        elif isinstance(node, ast.ImportFrom):
            mod = str(node.module or "").lower()
            root_mod = mod.split(".")[0] if mod else ""
            if root_mod in forb or mod in forb:
                gaps.append(
                    f"INDEPENDENT_VERIFIER_SOLVER_IMPORT: forbidden from-import '{node.module}' breaks independence"
                )
            for alias in node.names:
                if str(alias.name or "").lower() in forb:
                    gaps.append(
                        f"INDEPENDENT_VERIFIER_SOLVER_IMPORT: forbidden imported symbol '{alias.name}' breaks independence"
                    )
    return gaps


_PROSE_TOTAL_CTX_RE = re.compile(
    r"(?:total|package|installed|grand\s+total|project\s+cost|sum|budget|capex|cost\s+total)[^\n$]{0,55}\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)"
    r"|\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)[^\n]{0,45}(?:total|package|installed|grand\s+total|project\s+cost|overall\s+cost)",
    re.IGNORECASE,
)


def audit_free_prose_numeric_totals(
    prose_text: str,
    expected_total: float | None,
    rel_tol: float = 0.005,
) -> list[str]:
    """Extract dollar totals near total/package/cost keywords in free prose and flag >rel_tol drift."""
    gaps: list[str] = []
    if not prose_text or expected_total is None or float(expected_total) <= 0.0:
        return gaps
    exp = float(expected_total)
    seen_vals: set[float] = set()
    for m in _PROSE_TOTAL_CTX_RE.finditer(prose_text):
        raw_num = m.group(1) or m.group(2)
        if not raw_num:
            continue
        try:
            val = float(raw_num.replace(",", ""))
        except ValueError:
            continue
        if val <= 0.0 or val in seen_vals:
            continue
        seen_vals.add(val)
        rel_diff = abs(val - exp) / max(exp, val, 1e-9)
        if rel_diff > float(rel_tol):
            gaps.append(
                f"FINAL_MSG_PROSE_NUMERIC_MISMATCH: prose cites ${val:,.2f} vs canonical total ${exp:,.2f} "
                f"(drift {rel_diff * 100:.2f}% > {rel_tol * 100:.2f}%)"
            )
    return gaps


def compute_four_gate_verdict(
    hard_gaps: list[str] | None,
    edition_conflicts: list[str] | None,
    unverified_constraints: int,
    redteam_verdict: str | None,
    deliverables_count: int,
    archive_ok: bool = True,
    coverage_pct: float | None = None,
    min_coverage_pct: float = 0.85,
    compliance_hard_pass_rate: float | None = None,
    param_ledger_gaps: list[str] | None = None,
    prose_numeric_gaps: list[str] | None = None,
    opt_verified: bool | None = None,
    verifier_passed: bool | None = None,
    verifier_mutation_killed: bool | None = None,
) -> dict[str, Any]:
    """v27 Unbreakable 4-Axis Verdict Lattice (FORMAT, COVERAGE, PHYSICS, OPTIMALITY + Verifier/Mutation)."""
    base = compute_verdict_lattice(
        hard_gaps=hard_gaps,
        edition_conflicts=edition_conflicts,
        unverified_constraints=unverified_constraints,
        redteam_verdict=redteam_verdict,
        deliverables_count=deliverables_count,
        archive_ok=archive_ok,
        verifier_passed=verifier_passed,
        verifier_mutation_killed=verifier_mutation_killed,
    )
    blocking = list(base.get("blocking_reasons") or [])

    format_ok = bool(deliverables_count > 0 and archive_ok and not (hard_gaps or []))
    coverage_ok = True
    norm_cov_pct = normalize_pct(coverage_pct, target="ratio")
    min_cov_ratio = normalize_pct(min_coverage_pct, target="ratio")
    if min_cov_ratio is None:
        min_cov_ratio = 0.85
    if norm_cov_pct is not None and norm_cov_pct < float(min_cov_ratio) - 1e-9:
        coverage_ok = False
        blocking.append(f"low_corpus_coverage({norm_cov_pct:.1%}<{float(min_cov_ratio):.0%})")

    physics_ok = True
    if compliance_hard_pass_rate is not None and float(compliance_hard_pass_rate) < 1.0 - 1e-9:
        physics_ok = False
        blocking.append(f"compliance_hard_pass_rate={float(compliance_hard_pass_rate):.2%}<100%")
    if param_ledger_gaps:
        physics_ok = False
        blocking.append(f"param_ledger_conflicts={len(param_ledger_gaps)}")
    if prose_numeric_gaps:
        physics_ok = False
        blocking.append(f"prose_numeric_mismatch={len(prose_numeric_gaps)}")
    if verifier_passed is False or verifier_mutation_killed is False:
        physics_ok = False

    optimality_ok = True if opt_verified is None else bool(opt_verified)

    if not format_ok or not physics_ok or not base.get("can_claim_pass", False):
        if not coverage_ok and format_ok and physics_ok and base.get("can_claim_pass", False):
            verdict = "UNVERIFIED_LOW_COVERAGE"
        else:
            verdict = "FAIL"
        can_claim_pass = False
    elif not coverage_ok:
        verdict = "UNVERIFIED_LOW_COVERAGE"
        can_claim_pass = False
    else:
        verdict = "PASS"
        can_claim_pass = True

    return {
        "verdict": verdict,
        "can_claim_pass": can_claim_pass,
        "blocking_reasons": blocking,
        "gates": {
            "FORMAT_GATE": format_ok,
            "COVERAGE_GATE": coverage_ok,
            "PHYSICS_GATE": physics_ok,
            "OPTIMALITY_GATE": optimality_ok,
        },
        "coverage_pct": norm_cov_pct,
        "coverage_ratio": norm_cov_pct,
        "compliance_hard_pass_rate": round(float(compliance_hard_pass_rate), 4) if compliance_hard_pass_rate is not None else None,
    }
# ─────────────────────────────────────────────────────────────────────────────
# v19: Strict CSV Integrity, Tabular Bound Gate, Evidence Calc-Sheet Compiler,
# Cross-Artifact Param Consistency, Receipt Integrity & Contradiction Stripper
# ─────────────────────────────────────────────────────────────────────────────

_NOMINAL_HDR_RE = re.compile(
    r"(?:^|[_\-\s])(?:size|gauge|trade|nom|nominal|schedule|sch|shape|profile|section|rating|class|grade|series|spec|dn|pn|nps|bolt|rebar|thread)(?:$|[_\-\s])",
    re.IGNORECASE,
)
_PURE_NUM_HDR_RE = re.compile(
    r"(?:^|[_\-\s])(?:length|area|current|voltage|power|load|flow|pressure|drop|pct|usd|cost|price|mass|weight|temp|qty|count|ratio|factor|margin|ft|mm|cm|kg|lb|kn|kw|kva|ohm|hz|total|subtotal|val|value|ampacity|sets)(?:$|[_\-\s])",
    re.IGNORECASE,
)
_NOMINAL_VAL_RE = re.compile(
    r"^(?:\d+/\d+|\d+[\s-]\d+/\d+|\d+(?:\.\d+)?\s*[a-zA-Z\u00b5\u03a9%\u00b0/\"'-]{1,8}|[#A-Za-z]{1,4}\s*\d+(?:\.\d+)?(?:[xX\u00d7/-]\d+(?:\.\d+)?)*)$"
)


def classify_csv_column(hdr_name: str, values: list[str]) -> str:
    """v20 6-class engineering column classifier: never flags valid nominal designations as broken floats."""
    non_empty = [str(v).strip() for v in values if str(v).strip() != ""]
    if not non_empty:
        return "FREE_TEXT"
    num_cnt = 0
    nom_cnt = 0
    for v in non_empty:
        try:
            float(v)
            num_cnt += 1
            continue
        except Exception:
            pass
        if _NOMINAL_VAL_RE.match(v):
            nom_cnt += 1
    n = float(len(non_empty))
    if _NOMINAL_HDR_RE.search(hdr_name) or (nom_cnt / n >= 0.10):
        return "NOMINAL_DESIGNATION"
    if _PURE_NUM_HDR_RE.search(hdr_name) and (num_cnt >= 1 or nom_cnt == 0):
        return "PURE_NUMERIC"
    if len(non_empty) >= 2 and num_cnt >= 2 and (num_cnt / n) >= 0.50:
        return "PURE_NUMERIC"
    if re.search(r"(?:^|[_\-\s])(?:id|key|code|tag|ref|item)(?:$|[_\-\s])", hdr_name, re.IGNORECASE):
        return "ID_KEY"
    return "CATEGORICAL"


def compress_audit_gaps(gaps: list[str], max_examples: int = 3) -> list[str]:
    """Group repeated per-row hard gaps by (error_code, file_label, column) to keep inline audit payloads <=4KB."""
    grouped: dict[tuple[str, str, str], list[tuple[str | None, str]]] = {}
    passthrough: list[str] = []
    pat = re.compile(
        r"^(CSV_COLUMN_TYPE_ERROR|CSV_RAGGED_ROW|CSV_HEADER_WHITESPACE|TABULAR_BOUND_VIOLATION):\s+"
        r"([^\s]+)\s+(?:row\s+(\d+)\s+)?(?:col\s+'([^']+)'|col\s+(\d+)):\s*(.*)$"
    )
    for g in (gaps or []):
        m = pat.match(str(g))
        if not m:
            passthrough.append(str(g))
            continue
        code, lbl, rnum, cname, cidx, detail = m.groups()
        col_k = cname or (f"col_{cidx}" if cidx is not None else "")
        grouped.setdefault((code, lbl, col_k), []).append((rnum, detail))

    out = list(passthrough)
    for (code, lbl, col_k), items in grouped.items():
        if len(items) == 1:
            rnum, detail = items[0]
            r_part = f"row {rnum} " if rnum else ""
            out.append(f"{code}: {lbl} {r_part}col '{col_k}': {detail}")
        else:
            ex = ", ".join((f"row {r}={d[:40]}" if r else d[:40]) for r, d in items[:max_examples])
            out.append(f"{code}: {lbl} col '{col_k}' ({len(items)} rows affected; examples: {ex})")
    return out


def inspect_csv_integrity(
    raw_text: str,
    label: str = "table.csv",
    full_spill_path: str | None = None,
) -> dict[str, Any]:
    """Module-level v20 strict CSV integrity checker with 6-class engineering grammar & grouped rollup."""
    import csv as _csv
    import io as _io

    raw_errors: list[str] = []
    warnings_list: list[str] = []
    col_classes: dict[str, str] = {}
    try:
        rows = list(_csv.reader(_io.StringIO(raw_text or "")))
    except Exception as exc:
        return {"ok": False, "errors": [f"CSV_PARSE_ERROR: {label}: {exc}"], "warnings": [], "row_count": 0}

    non_empty = [(idx + 1, r) for idx, r in enumerate(rows) if any(str(c).strip() for c in r)]
    if not non_empty:
        return {"ok": False, "errors": [f"{label}: empty CSV"], "warnings": [], "row_count": 0}

    _, headers = non_empty[0]
    expected_cols = len(headers)
    for ci, h in enumerate(headers):
        if h != h.strip():
            raw_errors.append(
                f"CSV_HEADER_WHITESPACE: {label} col {ci}: header '{h}' has leading/trailing whitespace"
            )

    valid_rows: list[tuple[int, list[str]]] = []
    for rnum, r in non_empty[1:]:
        if len(r) != expected_cols:
            raw_errors.append(
                f"CSV_RAGGED_ROW: {label} row {rnum} col 'width': expected {expected_cols} columns, got {len(r)} (possible unquoted comma)"
            )
        else:
            valid_rows.append((rnum, r))

    if valid_rows:
        for ci in range(expected_cols):
            hdr_name = headers[ci].strip() or f"col_{ci}"
            col_vals = [str(r[ci]).strip() for _, r in valid_rows]
            col_cls = classify_csv_column(hdr_name, col_vals)
            col_classes[hdr_name] = col_cls
            if col_cls != "PURE_NUMERIC":
                continue
            for rnum, r in valid_rows:
                val = str(r[ci]).strip()
                if val == "":
                    continue
                try:
                    float(val)
                except Exception:
                    raw_errors.append(
                        f"CSV_COLUMN_TYPE_ERROR: {label} row {rnum} col '{hdr_name}': expected numeric value, got '{val}'"
                    )

    grouped_errors = compress_audit_gaps(raw_errors)
    if full_spill_path:
        try:
            parent = os.path.dirname(os.path.abspath(full_spill_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(full_spill_path, "w", encoding="utf-8") as fh:
                json.dump({"label": label, "raw_error_count": len(raw_errors), "raw_errors": raw_errors}, fh, indent=2)
        except Exception:
            pass

    return {
        "ok": len(grouped_errors) == 0,
        "errors": grouped_errors,
        "raw_error_count": len(raw_errors),
        "warnings": warnings_list,
        "headers": headers,
        "column_classes": col_classes,
        "row_count": max(0, len(non_empty) - 1),
    }


def verify_tabular_bounds(
    rows: list[dict[str, Any]],
    bound_rules: list[dict[str, Any]] | None = None,
    cumulative_pairs: list[tuple[str, str]] | None = None,
    label: str = "table",
) -> list[str]:
    """Task-agnostic row-by-row numeric bound and cumulative monotonicity gate."""
    violations: list[str] = []
    if not isinstance(rows, list) or not rows:
        return violations

    rules = list(bound_rules or [])
    cum_pairs = list(cumulative_pairs or [])

    sample_keys = list(rows[0].keys()) if isinstance(rows[0], dict) else []
    norm_key_map = {_norm_schema_token(k): k for k in sample_keys}
    auto_limit_pairs: list[tuple[str, str, str]] = []
    for k in sample_keys:
        nk = _norm_schema_token(k)
        for suf, op in (("_max", "<="), ("_limit", "<="), ("_cap", "<="), ("_min", ">=")):
            if nk.endswith(suf):
                base = nk[: -len(suf)]
                if base in norm_key_map:
                    auto_limit_pairs.append((norm_key_map[base], op, k))

    if not cum_pairs:
        for k in sample_keys:
            nk = _norm_schema_token(k)
            for pref in ("cum_", "cumulative_", "total_"):
                if nk.startswith(pref):
                    rem = nk[len(pref):]
                    for cand_pref in ("", "local_", "branch_", "segment_", "step_"):
                        cand = cand_pref + rem
                        if cand in norm_key_map and norm_key_map[cand] != k:
                            cum_pairs.append((norm_key_map[cand], k))
                            break

    for idx, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        row_id = str(row.get("id") or row.get("item") or row.get("name") or f"row_{idx}")

        for rule in rules:
            col = str(rule.get("column") or "")
            op = str(rule.get("op") or rule.get("operator") or "<=").strip()
            lim = _to_float_or_none(rule.get("limit"))
            rid_col = rule.get("row_id_col")
            rid = str(row.get(rid_col)) if rid_col and row.get(rid_col) is not None else row_id
            if not col or lim is None or col not in row:
                continue
            val = _to_float_or_none(row.get(col))
            if val is None:
                continue
            ok, detail = _evaluate_numeric_predicate(val, op, lim)
            if ok is False:
                violations.append(
                    f"TABULAR_BOUND_VIOLATION: {label}[{rid}].{col}={val} fails {op} {lim} ({detail})"
                )

        for val_col, op, lim_col in auto_limit_pairs:
            val = _to_float_or_none(row.get(val_col))
            lim = _to_float_or_none(row.get(lim_col))
            if val is None or lim is None:
                continue
            ok, detail = _evaluate_numeric_predicate(val, op, lim)
            if ok is False:
                violations.append(
                    f"TABULAR_BOUND_VIOLATION: {label}[{row_id}].{val_col}={val} violates {lim_col}={lim} ({op})"
                )

        for local_col, cum_col in cum_pairs:
            lv = _to_float_or_none(row.get(local_col))
            cv = _to_float_or_none(row.get(cum_col))
            if lv is None or cv is None:
                continue
            if cv < lv - 1e-6:
                violations.append(
                    f"TABULAR_BOUND_VIOLATION: {label}[{row_id}] cumulative inversion: {cum_col}={cv} < {local_col}={lv}"
                )

    return violations


def compile_calc_sheet_from_evidence(
    calc_sheet: dict[str, Any] | None,
    check_matrix: list[dict[str, Any]] | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Auto-compile numeric constraint_proofs from check_matrix evidence while rejecting prose-only PASS rows."""
    out = dict(calc_sheet) if isinstance(calc_sheet, dict) else {}
    proofs = dict(out.get("constraint_proofs") or {}) if isinstance(out.get("constraint_proofs"), dict) else {}
    rejected_prose_only: list[str] = []

    rows: list[dict[str, Any]] = []
    if isinstance(check_matrix, list):
        rows = [r for r in check_matrix if isinstance(r, dict)]
    elif isinstance(check_matrix, dict):
        if isinstance(check_matrix.get("checks"), list):
            rows = [r for r in check_matrix["checks"] if isinstance(r, dict)]
        elif isinstance(check_matrix.get("rows"), list):
            rows = [r for r in check_matrix["rows"] if isinstance(r, dict)]

    for r in rows:
        cid = str(r.get("constraint_id") or r.get("id") or r.get("clause_id") or "").strip()
        if not cid:
            continue
        actual = _to_float_or_none(r.get("actual") if "actual" in r else r.get("value"))
        limit = _to_float_or_none(r.get("limit") if "limit" in r else r.get("threshold"))
        op = str(r.get("operator") or r.get("op") or "<=").strip()
        if actual is None or limit is None:
            rejected_prose_only.append(cid)
            continue
        ok, _ = _evaluate_numeric_predicate(actual, op, limit)
        if cid not in proofs:
            proofs[cid] = {
                "actual": actual,
                "operator": op,
                "limit": limit,
                "passed": bool(ok),
                "source": "compiled_from_check_matrix",
            }

    out["constraint_proofs"] = proofs
    if rejected_prose_only:
        out["rejected_prose_only_ids"] = sorted(set(rejected_prose_only))
    return out


def check_cross_artifact_param_consistency(
    artifact_params: dict[str, dict[str, Any]],
    rel_tol: float = 0.01,
) -> list[str]:
    """Flag numeric parameter contradictions across deliverables/blackboard/memos."""
    gaps: list[str] = []
    if not isinstance(artifact_params, dict) or len(artifact_params) < 2:
        return gaps

    by_param: dict[str, list[tuple[str, float]]] = {}
    for art_name, params in sorted(artifact_params.items()):
        if not isinstance(params, dict):
            continue
        for k, v in params.items():
            fv = _to_float_or_none(v)
            if fv is None:
                continue
            nk = _norm_schema_token(k)
            if not nk:
                continue
            by_param.setdefault(nk, []).append((str(art_name), fv))

    for nk, entries in sorted(by_param.items()):
        if len(entries) < 2:
            continue
        vals = [v for _, v in entries]
        lo, hi = min(vals), max(vals)
        denom = max(abs(lo), abs(hi), 1e-9)
        if (hi - lo) / denom > rel_tol:
            detail = ", ".join(f"{src}={val:g}" for src, val in entries)
            gaps.append(f"CROSS_ARTIFACT_PARAM_MISMATCH: parameter '{nk}' disagrees across artifacts ({detail})")
    return gaps


def strip_contradictory_pass_blocks(text: str, lattice_verdict: str) -> str:
    """When Verdict Lattice is not PASS, neutralize contradictory PASS JSON blocks or claims in prose."""
    if not text or str(lattice_verdict).upper() == "PASS":
        return text
    cleaned = re.sub(
        r'("verdict"\s*:\s*)"PASS"',
        rf'\1"{str(lattice_verdict).upper()}"',
        text,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r'("status"\s*:\s*)"PASS"',
        rf'\1"{str(lattice_verdict).upper()}"',
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\bALL\s+CHECKS\s+PASSED\b",
        f"LATTICE_VERDICT_{str(lattice_verdict).upper()}",
        cleaned,
        flags=re.IGNORECASE,
    )
    return cleaned


def verify_redteam_receipts(
    stage4_text: str,
    receipts: list[dict[str, Any]] | None,
) -> list[str]:
    """Cross-check Stage 4 claims of script/verifier execution against actual execution receipts."""
    warnings_out: list[str] = []
    if not stage4_text:
        return warnings_out
    rcpts = [r for r in (receipts or []) if isinstance(r, dict)]
    claims_verifier = bool(
        re.search(
            r"\b(executed|ran|passed)\b.{0,60}\b(verifier|verify_independent|independent\s+verification|check\s+script)\b",
            stage4_text,
            flags=re.IGNORECASE | re.DOTALL,
        )
    )
    claims_pass = bool(re.search(r'"verdict"\s*:\s*"PASS"', stage4_text, flags=re.IGNORECASE))
    failed_verifier = [
        r for r in rcpts
        if int(r.get("exit_code", 0) or 0) != 0
        and any(k in str(r.get("script") or r.get("cmd") or "").lower() for k in ("verify", "check", "audit", "step_"))
    ]
    passed_verifier = [
        r for r in rcpts
        if int(r.get("exit_code", 1) if r.get("exit_code") is not None else 1) == 0
        and any(k in str(r.get("script") or r.get("cmd") or "").lower() for k in ("verify", "check", "audit"))
    ]
    if claims_verifier and not passed_verifier:
        warnings_out.append(
            "RECEIPT_MISMATCH_WARNING: Stage 4 claimed independent verifier execution, "
            f"but 0 exit_code=0 verifier receipts exist (failed={len(failed_verifier)})."
        )
    elif claims_pass and failed_verifier and not passed_verifier:
        warnings_out.append(
            "RECEIPT_MISMATCH_WARNING: Stage 4 claimed PASS despite failed verification script receipt(s) "
            f"(exit_code!=0 count={len(failed_verifier)})."
        )
    return warnings_out
# ─────────────────────────────────────────────────────────────────────────────
# v20: Canary Mutation Verifier Gate, Dummy-Unit Objective Guard,
#      Whole-Message False-PASS Sanitizer & Cross-Artifact Entity-ID Parity
# ─────────────────────────────────────────────────────────────────────────────

def audit_independent_verifier_substance(source: str) -> list[str]:
    """Static AST substance check for verify_independent.py: require deliverable read + >=3 compare/arithmetic ops."""
    import ast as _ast

    errs: list[str] = []
    try:
        tree = _ast.parse(source or "")
    except SyntaxError as exc:
        return [f"VERIFIER_SYNTAX_ERROR: {exc}"]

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
        errs.append(
            f"HOLLOW_VERIFIER_STUB: verify_independent.py lacks verification substance "
            f"(has_data_read={has_data_read}, compare_or_arith_ops={math_cmp_ops} < 3)"
        )
    return errs


def _mutate_sandbox_deliverables(src_dir: str, dst_dir: str) -> int:
    """Copy deliverable CSV/JSON files to dst_dir and severely corrupt numeric values (*10.0) for canary mutation testing."""
    import csv as _csv
    import shutil as _shutil

    mutated_files = 0
    for dirpath, _dirnames, filenames in os.walk(src_dir):
        rel_dir = os.path.relpath(dirpath, src_dir)
        out_sub = os.path.join(dst_dir, rel_dir) if rel_dir != "." else dst_dir
        os.makedirs(out_sub, exist_ok=True)
        for fn in filenames:
            sp = os.path.join(dirpath, fn)
            dp = os.path.join(out_sub, fn)
            ext = os.path.splitext(fn)[1].lower()
            if ext == ".csv":
                try:
                    with open(sp, "r", encoding="utf-8", errors="replace", newline="") as fh:
                        rows = list(_csv.reader(fh))
                    if len(rows) >= 2:
                        hdrs = rows[0]
                        new_rows = [hdrs]
                        changed = False
                        for r in rows[1:]:
                            nr = list(r)
                            for ci, val in enumerate(nr):
                                s = str(val).strip()
                                try:
                                    fv = float(s)
                                    if abs(fv) > 1e-9:
                                        nr[ci] = f"{fv * 10.0:.4f}"
                                        changed = True
                                except Exception:
                                    pass
                            new_rows.append(nr)
                        with open(dp, "w", encoding="utf-8", newline="") as fh:
                            _csv.writer(fh).writerows(new_rows)
                        if changed:
                            mutated_files += 1
                        continue
                except Exception:
                    pass
            elif ext == ".json":
                try:
                    obj = json.loads(open(sp, "r", encoding="utf-8").read())
                    def _mut_obj(x: Any) -> Any:
                        if isinstance(x, bool):
                            return x
                        if isinstance(x, (int, float)) and abs(float(x)) > 1e-9:
                            return float(x) * 10.0
                        if isinstance(x, list):
                            return [_mut_obj(e) for e in x]
                        if isinstance(x, dict):
                            return {k: _mut_obj(v) for k, v in x.items()}
                        return x
                    with open(dp, "w", encoding="utf-8") as fh:
                        json.dump(_mut_obj(obj), fh, indent=2)
                    mutated_files += 1
                    continue
                except Exception:
                    pass
            try:
                _shutil.copy2(sp, dp)
            except Exception:
                pass
    return mutated_files


def run_verifier_mutation_test(
    verifier_path: str,
    workdir: str,
    timeout_sec: int = 30,
    strict_all_mutations: bool = False,
) -> dict[str, Any]:
    """Run AST substance check + baseline execution + Canary Mutation Test on verify_independent.py."""
    import subprocess as _sp
    import sys as _sys
    import tempfile as _tf

    if not os.path.isfile(verifier_path):
        return {
            "passed": False,
            "verifier_mutation_killed": False,
            "errors": [f"MISSING_VERIFIER: {verifier_path}"],
        }
    src_txt = open(verifier_path, "r", encoding="utf-8", errors="replace").read()
    sub_errs = audit_independent_verifier_substance(src_txt)
    if sub_errs:
        return {
            "passed": False,
            "verifier_mutation_killed": False,
            "errors": sub_errs + ["MUTATION_SURVIVED_HOLLOW_VERIFIER: failed AST substance gate"],
        }

    def _run_once(root_path: str) -> tuple[int, str, str]:
        env = dict(os.environ)
        env["PLE_VERIFY_ROOT"] = root_path
        cp = _sp.run(
            [_sys.executable, verifier_path, "--root", root_path],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout_sec,
            cwd=root_path,
        )
        return cp.returncode, (cp.stdout or ""), (cp.stderr or "")

    def _claims_pass(rc: int, out_txt: str) -> bool:
        if rc != 0:
            return False
        if re.search(r'"verdict"\s*:\s*"FAIL"', out_txt, re.IGNORECASE):
            return False
        return True

    b_rc, b_out, b_err = _run_once(workdir)
    baseline_passed = _claims_pass(b_rc, b_out)
    if not baseline_passed:
        return {
            "passed": False,
            "baseline_rc": b_rc,
            "verifier_mutation_killed": False,
            "errors": [f"VERIFIER_BASELINE_FAILED: exit_code={b_rc} {b_err[:200]}"],
        }

    def _drop_half_rows(src_root: str, dst_root: str) -> int:
        import csv as _csv
        import shutil as _shutil
        mutated = 0
        for dp, dns, fns in os.walk(src_root):
            dns[:] = [d for d in dns if d not in (".git", "__pycache__", ".venv", "node_modules")]
            rel_d = os.path.relpath(dp, src_root)
            out_d = os.path.join(dst_root, rel_d) if rel_d != "." else dst_root
            os.makedirs(out_d, exist_ok=True)
            for fn in fns:
                sfp = os.path.join(dp, fn)
                dfp = os.path.join(out_d, fn)
                if os.path.islink(sfp):
                    continue
                if fn.lower().endswith(".csv"):
                    try:
                        rows = list(_csv.reader(open(sfp, "r", encoding="utf-8", errors="replace", newline="")))
                        if len(rows) >= 3:
                            keep = [rows[0]] + rows[1:max(2, 1 + (len(rows) - 1) // 2)]
                            with open(dfp, "w", encoding="utf-8", newline="") as fh:
                                _csv.writer(fh).writerows(keep)
                            mutated += 1
                            continue
                    except Exception:
                        pass
                try:
                    _shutil.copy2(sfp, dfp)
                except Exception:
                    pass
        return mutated

    def _tighten_limits(src_root: str, dst_root: str) -> int:
        import json as _json
        import shutil as _shutil
        mutated = 0
        for dp, dns, fns in os.walk(src_root):
            dns[:] = [d for d in dns if d not in (".git", "__pycache__", ".venv", "node_modules")]
            rel_d = os.path.relpath(dp, src_root)
            out_d = os.path.join(dst_root, rel_d) if rel_d != "." else dst_root
            os.makedirs(out_d, exist_ok=True)
            for fn in fns:
                sfp = os.path.join(dp, fn)
                dfp = os.path.join(out_d, fn)
                if os.path.islink(sfp):
                    continue
                if fn.lower().endswith(".json"):
                    try:
                        obj = _json.loads(open(sfp, "r", encoding="utf-8", errors="replace").read())
                        changed_here = False
                        def _tight(x):
                            nonlocal changed_here
                            if isinstance(x, dict):
                                out = {}
                                for k, v in x.items():
                                    kl = str(k).lower()
                                    if isinstance(v, (int, float)) and not isinstance(v, bool) and any(w in kl for w in ("limit", "max", "allow", "bound", "cap")):
                                        out[k] = round(float(v) * 0.05, 6)
                                        changed_here = True
                                    else:
                                        out[k] = _tight(v)
                                return out
                            if isinstance(x, list):
                                return [_tight(i) for i in x]
                            return x
                        mut_obj = _tight(obj)
                        if changed_here:
                            with open(dfp, "w", encoding="utf-8") as fh:
                                _json.dump(mut_obj, fh, indent=2)
                            mutated += 1
                            continue
                    except Exception:
                        pass
                try:
                    _shutil.copy2(sfp, dfp)
                except Exception:
                    pass
        return mutated

    mutations_run = []
    survived = []
    for m_name, m_fn in (
        ("scale_10x", _mutate_sandbox_deliverables),
        ("drop_half_rows", _drop_half_rows),
        ("tighten_limits", _tighten_limits),
    ):
        with _tf.TemporaryDirectory(prefix=f"ple_mut_{m_name}_") as mtmp:
            n_mut = m_fn(workdir, mtmp)
            if n_mut == 0:
                continue
            mutations_run.append(m_name)
            m_rc, m_out, _m_err = _run_once(mtmp)
            if _claims_pass(m_rc, m_out):
                survived.append(m_name)

    if not mutations_run:
        return {
            "passed": True,
            "baseline_rc": b_rc,
            "verifier_mutation_killed": True,
            "mutations_run": [],
            "errors": [],
            "note": "No mutable CSV/JSON tables found; AST substance + baseline passed.",
        }
    must_fail = bool(survived) if strict_all_mutations else ("scale_10x" in survived or len(survived) == len(mutations_run))
    if must_fail:
        return {
            "passed": False,
            "baseline_rc": b_rc,
            "verifier_mutation_killed": False,
            "mutations_run": mutations_run,
            "survived_mutations": survived,
            "errors": [
                f"MUTATION_SURVIVED_HOLLOW_VERIFIER: verify_independent.py still returned PASS "
                f"under canary mutation(s): {', '.join(survived)}!"
            ],
        }
    return {
        "passed": True,
        "baseline_rc": b_rc,
        "verifier_mutation_killed": True,
        "mutations_run": mutations_run,
        "errors": [],
    }


def check_dummy_unit_objective(
    opt_metrics: dict[str, Any] | None,
    deliverable_totals: dict[str, float] | None,
    tol: float = 1e-9,
) -> list[str]:
    """Reject dummy/placeholder objectives {0.0, 1.0} whenever deliverables expose real magnitudes (>10)."""
    gaps: list[str] = []
    if not isinstance(opt_metrics, dict):
        return gaps
    real_mags = [
        (lbl, float(v))
        for lbl, v in sorted((deliverable_totals or {}).items())
        if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(float(v)) > 10.0
    ]
    if not real_mags:
        return gaps
    for key in ("checkpoint_a_obj", "checkpoint_b_obj", "objective"):
        v = opt_metrics.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            fv = float(v)
            if abs(fv - 0.0) <= tol or abs(fv - 1.0) <= tol:
                sample = ", ".join(f"{k}={val:.2f}" for k, val in real_mags[:3])
                gaps.append(
                    f"DUMMY_OBJECTIVE_DETECTED: opt_metrics.{key}={fv:g} is a placeholder unit/zero value "
                    f"while deliverables expose real magnitudes ({sample})"
                )
    return gaps


def sanitize_final_message_prose(text: str, lattice_verdict: str) -> str:
    """Whole-message false-PASS sanitizer using clean line-level quarantine (no garbled mid-sentence splicing)."""
    if not text or str(lattice_verdict).upper() == "PASS":
        return text
    cleaned = strip_contradictory_pass_blocks(text, lattice_verdict)
    v_up = str(lattice_verdict).upper()
    false_pass_re = re.compile(
        r"(?:"
        r"\bAll\s+hard\s+constraints\s*(?:\(\$?G\s*=\s*1\$?\))?\s*(?:have\s+been\s+|are\s+)?(?:fully\s+)?satisfied\b"
        r"|\$?G\s*=\s*1\$?"
        r"|\b100%\s+compliant\b"
        r"|\bcertified\s+optimal\b"
        r"|\bfully\s+verified\b"
        r"|\bstrict\s+compliance\b"
        r"|\bno\s+defects(?:\s+found)?\b"
        r"|\bsuccessfully\s+passed\b"
        r"|\bfully\s+engineered\b"
        r"|\bfully\s+validated\b"
        r"|\bsuccessfully\s+materialized\b"
        r"|\bexact\s+byte-level\s+parity\b"
        r"|\bzero[-\s]drift\b"
        r"|\bin\s+full\s+compliance\b"
        r"|\bin\s+accordance\s+with\b"
        r"|\brigorous\w*\s+verified\b"
        r")",
        re.IGNORECASE,
    )
    out_lines: list[str] = []
    for line in cleaned.splitlines():
        if false_pass_re.search(line):
            out_lines.append(
                f"> [Quarantined claim — Harness Verdict = {v_up}: unverified compliance assertion removed]"
            )
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


def check_cross_artifact_entity_parity(
    artifact_id_sets: dict[str, set[str] | list[str]],
    min_agreement: float = 0.99,
) -> dict[str, Any]:
    """Compare normalized primary entity/row ID sets across deliverables (CSV, XLSX, JSON); flag <min_agreement."""
    norm_sets: dict[str, set[str]] = {}
    for name, ids in sorted((artifact_id_sets or {}).items()):
        s = {str(x).strip().upper() for x in (ids or []) if str(x).strip()}
        if s:
            norm_sets[str(name)] = s

    if len(norm_sets) < 2:
        return {"agreement": 1.0, "gaps": []}

    names = list(norm_sets.keys())
    worst_agreement = 1.0
    gaps: list[str] = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            sa, sb = norm_sets[a], norm_sets[b]
            union = sa | sb
            inter = sa & sb
            agr = len(inter) / float(len(union)) if union else 1.0
            worst_agreement = min(worst_agreement, agr)
            if agr < min_agreement:
                only_a = sorted(sa - sb)[:5]
                only_b = sorted(sb - sa)[:5]
                gaps.append(
                    f"CROSS_ARTIFACT_ROW_DESYNC: {a} vs {b} agreement={agr:.3f} < {min_agreement} "
                    f"(only_in_{a}={only_a}, only_in_{b}={only_b})"
                )
    return {"agreement": round(worst_agreement, 4), "gaps": gaps}


def check_workbook_formula_presence(xlsx_path: str) -> list[str]:
    """Emit CALC_WORKBOOK_NO_FORMULAS warning when a multi-row numeric .xlsx workbook has 0 live Excel formulas."""
    import zipfile as _zf

    warns: list[str] = []
    if not os.path.isfile(xlsx_path) or not _zf.is_zipfile(xlsx_path):
        return warns
    formula_count = 0
    numeric_cells = 0
    try:
        with _zf.ZipFile(xlsx_path, "r") as zf:
            for nm in zf.namelist():
                if nm.startswith("xl/worksheets/sheet") and nm.endswith(".xml"):
                    raw = zf.read(nm).decode("utf-8", errors="replace")
                    formula_count += len(re.findall(r"<f(?:\s|>)", raw))
                    numeric_cells += len(re.findall(r"<v>\s*[-+]?\d+(?:\.\d+)?\s*</v>", raw))
    except Exception:
        return warns
    if numeric_cells >= 3 and formula_count == 0:
        warns.append(
            f"CALC_WORKBOOK_NO_FORMULAS: {os.path.basename(xlsx_path)} has {numeric_cells} numeric cells "
            "but 0 live Excel formulas (embed live formulas + recalculate cached values)."
        )
    return warns


# ==============================================================================
# v23 WORKBOOK LIVE-FORMULA GATE, RUBRIC COVERAGE & SSOT TOTAL RECONCILIATION
# ==============================================================================

_CALC_WORKBOOK_NAME_RE = re.compile(
    r"(?:calc|cost|budget|boq|estimate|sizing|schedule|model|analysis|summary|ledger|bom|bid|pricing)",
    re.IGNORECASE,
)


def check_workbook_live_formulas_gate(xlsx_path: str, require_on_calc_workbooks: bool = True) -> list[str]:
    """Emit hard gap WORKBOOK_NO_LIVE_FORMULAS when a calc/cost .xlsx workbook has numeric cells but 0 formulas."""
    import zipfile as _zf

    gaps: list[str] = []
    if not xlsx_path or not os.path.isfile(xlsx_path) or not _zf.is_zipfile(xlsx_path):
        return gaps
    bname = os.path.basename(xlsx_path)
    if require_on_calc_workbooks and not _CALC_WORKBOOK_NAME_RE.search(bname):
        return gaps
    formula_count = 0
    numeric_cells = 0
    try:
        with _zf.ZipFile(xlsx_path, "r") as zf:
            for nm in zf.namelist():
                if nm.startswith("xl/worksheets/sheet") and nm.endswith(".xml"):
                    raw = zf.read(nm).decode("utf-8", errors="replace")
                    formula_count += len(re.findall(r"<f(?:\s|>)", raw))
                    numeric_cells += len(re.findall(r"<v>\s*[-+]?\d+(?:\.\d+)?\s*</v>", raw))
    except Exception:
        return gaps
    if numeric_cells >= 3 and formula_count == 0:
        gaps.append(
            f"WORKBOOK_NO_LIVE_FORMULAS: {bname} has {numeric_cells} numeric cells but 0 live Excel formulas "
            "(replace static values with live formulas and populate cached values)."
        )
    return gaps


def audit_rubric_coverage(
    rubric_checklist: dict[str, Any] | list[dict[str, Any]],
    deliverable_texts: dict[str, str],
    final_message: str = "",
    min_keyword_hits: int = 2,
) -> dict[str, Any]:
    """Audit rubric checklist items from task.md against all rendered deliverables + final_message."""
    items = rubric_checklist.get("items", []) if isinstance(rubric_checklist, dict) else list(rubric_checklist or [])
    corpus_blob = "\n".join(
        [str(v or "") for v in (deliverable_texts or {}).values()] + [str(final_message or "")]
    ).lower()
    covered: list[str] = []
    missing: list[dict[str, Any]] = []
    gaps: list[str] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        rid = str(it.get("id") or "RB-??")
        kws = [str(k).strip().lower() for k in (it.get("keywords") or []) if str(k).strip()]
        if not kws:
            req_txt = str(it.get("requirement") or "")
            kws = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", req_txt)][:6]
        needed = min(max(1, int(min_keyword_hits)), max(1, len(kws)))
        hits = sum(1 for kw in kws if kw in corpus_blob)
        if hits >= needed:
            covered.append(rid)
        else:
            missing.append({
                "id": rid,
                "requirement": str(it.get("requirement") or "")[:160],
                "matched_keywords": hits,
                "required_keywords": needed,
            })
            gaps.append(f"RUBRIC_ITEM_UNCOVERED [{rid}]: {str(it.get('requirement') or '')[:120]}")
    total = len(covered) + len(missing)
    cov_pct = round((len(covered) / float(total)) * 100.0, 2) if total > 0 else 100.0
    return {
        "total_count": total,
        "covered_count": len(covered),
        "missing_count": len(missing),
        "coverage_pct": cov_pct,
        "covered_ids": covered,
        "missing_items": missing,
        "gaps": gaps,
    }


def extract_authoritative_totals(
    ssot: dict[str, Any] | None = None,
    opt_metrics: dict[str, Any] | None = None,
) -> dict[str, float]:
    """Extract authoritative numeric objective/cost totals from SSOT + opt_metrics."""
    totals: dict[str, float] = {}
    if isinstance(ssot, dict):
        for k in ("total_cost", "package_total_usd", "total_usd", "objective", "grand_total", "total"):
            v = ssot.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                totals[k] = float(v)
        if isinstance(ssot.get("totals"), dict):
            for tk, tv in ssot["totals"].items():
                if isinstance(tv, (int, float)) and not isinstance(tv, bool):
                    totals[str(tk)] = float(tv)
    if isinstance(opt_metrics, dict):
        for k in ("checkpoint_b_obj", "checkpoint_a_obj"):
            v = opt_metrics.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                totals.setdefault(k, float(v))
    return totals


_CURRENCY_TOTAL_LINE_RE = re.compile(
    r"(?P<prefix>(?:total|grand\s+total|package\s+total|estimated\s+cost|project\s+cost|overall\s+cost|net\s+cost)[^$\n]{0,40}\$)(?P<amt>\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)",
    re.IGNORECASE,
)


def reconcile_prose_cost_totals(
    prose: str,
    authoritative_totals: dict[str, float],
    rel_tol: float = 0.01,
) -> dict[str, Any]:
    """Detect and reconcile mismatched narrative currency totals against authoritative SSOT totals."""
    if not prose or not authoritative_totals:
        return {"text": prose or "", "mismatches": [], "reconciled_count": 0}

    primary_val = None
    for pref_key in ("package_total_usd", "total_cost", "total_usd", "grand_total", "checkpoint_b_obj", "objective", "total"):
        if pref_key in authoritative_totals and authoritative_totals[pref_key] > 0:
            primary_val = float(authoritative_totals[pref_key])
            break
    if primary_val is None:
        pos_vals = [float(v) for v in authoritative_totals.values() if float(v) > 0]
        if not pos_vals:
            return {"text": prose, "mismatches": [], "reconciled_count": 0}
        primary_val = pos_vals[0]

    auth_vals = [float(v) for v in authoritative_totals.values() if float(v) > 0]
    mismatches: list[dict[str, Any]] = []
    reconciled_count = 0

    def _repl(m: re.Match) -> str:
        nonlocal reconciled_count
        raw_num = m.group("amt").replace(",", "")
        try:
            found = float(raw_num)
        except ValueError:
            return m.group(0)
        # Check if found matches ANY authoritative total within rel_tol
        if any(abs(found - av) / max(abs(av), 1e-9) <= rel_tol for av in auth_vals):
            return m.group(0)
        mismatches.append({
            "found": found,
            "authoritative": primary_val,
            "delta": round(found - primary_val, 2),
        })
        reconciled_count += 1
        return f"{m.group('prefix')}{primary_val:,.2f}"

    new_text = _CURRENCY_TOTAL_LINE_RE.sub(_repl, prose)
    return {
        "text": new_text,
        "mismatches": mismatches,
        "reconciled_count": reconciled_count,
        "authoritative_primary": primary_val,
    }


# ==============================================================================
# v24: Auto-Compiled Calc Sheet, Atomic ZIP Sync & Helper-Script Exclusion
# ==============================================================================

_HELPER_SCRIPT_PREFIXES = (
    "solve_", "build_", "verify_", "patch_", "reprice_", "tmp_", "debug_", "check_", "run_solve",
)


def is_non_contracted_helper_script(
    path: str,
    contract_deliverables: list[str] | set[str] | None = None,
) -> bool:
    """Return True if path is a temporary solver/builder/verifier helper .py script not contracted as a deliverable."""
    if not path:
        return False
    norm_p = os.path.normpath(str(path)).replace("\\", "/")
    base = os.path.basename(norm_p).lower()
    if not base.endswith(".py"):
        return False
    contract_bases = {os.path.basename(os.path.normpath(str(c))).lower() for c in (contract_deliverables or []) if c}
    contract_norms = {os.path.normpath(str(c)).replace("\\", "/").lower() for c in (contract_deliverables or []) if c}
    if base in contract_bases or norm_p.lower() in contract_norms:
        return False
    return any(base.startswith(pref) for pref in _HELPER_SCRIPT_PREFIXES)


def auto_compile_calc_sheet_from_checks(
    check_matrix: dict[str, Any] | None,
    triage_doc: dict[str, Any] | None = None,
    out_path: str | None = None,
) -> dict[str, Any]:
    """Deterministically compile calc_sheet.json from check_matrix + ACTIVE_HARD triage cards (kills SPEC_TO_ASSERT_BIJECTION_MISSING)."""
    cm = check_matrix if isinstance(check_matrix, dict) else {}
    td = triage_doc if isinstance(triage_doc, dict) else {}
    proofs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for it in (cm.get("items") or []):
        if not isinstance(it, dict):
            continue
        iid = str(it.get("id") or "ITEM")
        passed_n = int(it.get("passed", 0) or 0)
        total_n = int(it.get("total", 0) or 0)
        hard_ok = bool(it.get("hard_ok", False))
        pid = f"CHECK:{iid}"
        if pid not in seen_ids:
            seen_ids.add(pid)
            proofs.append({
                "clause_id": pid,
                "actual": passed_n,
                "limit": total_n,
                "op": "==",
                "passed": hard_ok,
                "source": "verify_independent.py",
                "unit": "checks",
            })

    g_flag = int(cm.get("G", 0) or 0)
    for card in (td.get("cards") or []):
        if not isinstance(card, dict):
            continue
        st = str(card.get("status") or "").upper()
        if st not in ("ACTIVE_HARD", "APPLIED"):
            continue
        cid = str(card.get("card_id") or card.get("id") or "").strip()
        if not cid or cid in seen_ids:
            continue
        seen_ids.add(cid)
        proofs.append({
            "clause_id": cid,
            "actual": 1 if g_flag == 1 else 0,
            "limit": 1,
            "op": ">=",
            "passed": bool(g_flag == 1),
            "source": str(card.get("file") or "clause_triage.json"),
            "unit": "bool",
        })

    doc = {
        "version": "v24",
        "auto_compiled": True,
        "G": g_flag,
        "proof_count": len(proofs),
        "proofs": proofs,
    }
    if out_path:
        parent = os.path.dirname(os.path.abspath(out_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = f"{out_path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
        os.replace(tmp, out_path)
    return doc


def auto_sync_contracted_zips(
    workdir: str,
    contract_deliverables: list[str] | None = None,
    created_files: list[str] | None = None,
) -> dict[str, Any]:
    """Re-pack any .zip deliverable whose loose on-disk member SHA-256 differs (kills ZIP_LOOSE_DESYNC)."""
    import hashlib as _hl
    import zipfile as _zf

    wd = os.path.abspath(workdir)
    cand_zips: list[str] = []
    for p in list(contract_deliverables or []) + list(created_files or []):
        fp = p if os.path.isabs(p) else os.path.join(wd, p)
        fp = os.path.normpath(fp)
        if fp.lower().endswith(".zip") and os.path.isfile(fp) and fp not in cand_zips:
            cand_zips.append(fp)

    # Index loose files in workdir by basename
    loose_by_base: dict[str, str] = {}
    for dp, dns, fns in os.walk(wd):
        dns[:] = [d for d in sorted(dns) if d not in (".git", "__pycache__", ".venv", "node_modules")]
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            if not fn.lower().endswith(".zip"):
                loose_by_base.setdefault(fn, fp)

    repacked: list[str] = []
    synced_members: list[str] = []
    for zp in cand_zips:
        if not _zf.is_zipfile(zp):
            continue
        needs_repack = False
        member_data: list[tuple[str, bytes]] = []
        with _zf.ZipFile(zp, "r") as zin:
            for info in zin.infolist():
                if info.is_dir():
                    continue
                arc = info.filename
                base = os.path.basename(arc)
                zbytes = zin.read(arc)
                loose_fp = loose_by_base.get(base)
                if loose_fp and os.path.isfile(loose_fp):
                    with open(loose_fp, "rb") as lfh:
                        lbytes = lfh.read()
                    if _hl.sha256(lbytes).hexdigest() != _hl.sha256(zbytes).hexdigest():
                        needs_repack = True
                        member_data.append((arc, lbytes))
                        synced_members.append(f"{os.path.basename(zp)}:{arc}")
                    else:
                        member_data.append((arc, zbytes))
                else:
                    member_data.append((arc, zbytes))
        if needs_repack:
            tmp_zp = f"{zp}.tmp.{os.getpid()}"
            with _zf.ZipFile(tmp_zp, "w", _zf.ZIP_DEFLATED) as zout:
                for arc, data in member_data:
                    zout.writestr(arc, data)
            os.replace(tmp_zp, zp)
            repacked.append(zp)
    return {
        "checked_zips": len(cand_zips),
        "repacked_zips": repacked,
        "synced_members": synced_members,
    }


# ==============================================================================
# v25: CAD/BIM Integrity Gate, Partial-Baseline 3-Canary Mutation Verifier & Rubric Audit
# ==============================================================================

_DXF_ENTITY_LINE_RE = re.compile(
    r"(?m)^\s*(?:LINE|LWPOLYLINE|POLYLINE|CIRCLE|ARC|TEXT|MTEXT|INSERT|3DFACE|SOLID|SPLINE|ELLIPSE|POINT|DIMENSION)\s*$",
    re.IGNORECASE,
)
_IFC_ENTITY_LINE_RE = re.compile(r"(?m)^#\d+\s*=\s*IFC[A-Z0-9_]+\(", re.IGNORECASE)
_NONFINITE_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])(?:nan|inf|-inf)(?![A-Za-z0-9_])", re.IGNORECASE)


def check_cad_bim_integrity(path: str) -> dict[str, Any]:
    """Deterministic structural integrity check for .dxf and .ifc deliverables."""
    ext = os.path.splitext(str(path or ""))[1].lower()
    hard_gaps: list[str] = []
    soft_warnings: list[str] = []
    entity_count = 0
    if not path or not os.path.isfile(path):
        return {
            "ok": False,
            "format": ext.lstrip(".") or "unknown",
            "entity_count": 0,
            "hard_gaps": [f"CAD_BIM_MISSING: {path} does not exist"],
            "soft_warnings": [],
        }
    try:
        raw = open(path, "r", encoding="utf-8", errors="replace").read()
    except Exception as exc:
        return {
            "ok": False,
            "format": ext.lstrip(".") or "unknown",
            "entity_count": 0,
            "hard_gaps": [f"CAD_BIM_READ_ERROR: {path}: {exc}"],
            "soft_warnings": [],
        }
    if not raw.strip():
        hard_gaps.append(f"CAD_BIM_EMPTY: {path} is empty")
        return {"ok": False, "format": ext.lstrip("."), "entity_count": 0, "hard_gaps": hard_gaps, "soft_warnings": soft_warnings}

    up = raw.upper()
    if ext == ".dxf":
        if "SECTION" not in up or "ENTITIES" not in up or "EOF" not in up:
            hard_gaps.append(f"CAD_DXF_MALFORMED: {path} missing required SECTION/ENTITIES/EOF markers")
        if _NONFINITE_NUM_RE.search(raw):
            hard_gaps.append(f"CAD_DXF_NONFINITE: {path} contains NaN/Inf coordinate values")
        entity_count = len(_DXF_ENTITY_LINE_RE.findall(raw))
        if entity_count == 0:
            soft_warnings.append(f"CAD_DXF_EMPTY_ENTITIES: {path} has 0 recognized geometric entities")
        if "$INSUNITS" not in up:
            soft_warnings.append(f"CAD_DXF_NO_INSUNITS: {path} omits $INSUNITS header (unit-scale ambiguity risk)")
    elif ext == ".ifc":
        if "ISO-10303-21;" not in up or "END-ISO-10303-21;" not in up or "DATA;" not in up:
            hard_gaps.append(f"BIM_IFC_MALFORMED: {path} missing ISO-10303-21/DATA/END-ISO-10303-21 structure")
        if "IFCPROJECT(" not in up:
            hard_gaps.append(f"BIM_IFC_NO_PROJECT: {path} missing IFCPROJECT root entity")
        entity_count = len(_IFC_ENTITY_LINE_RE.findall(raw))
        if entity_count == 0:
            hard_gaps.append(f"BIM_IFC_EMPTY_DATA: {path} has 0 IFC entities in DATA section")
        _ifc_guids = re.findall(r"IFC[A-Z0-9_]+\(\s*'([^']+)'", raw)
        _bad_guids = [g for g in _ifc_guids if len(g) != 22 or not re.match(r"^[0-9A-Za-z_$]{22}$", g)]
        if _bad_guids:
            soft_warnings.append(f"BIM_IFC_GUID_FORMAT: {path} has {len(_bad_guids)} non-standard IFC4 GlobalId(s)")
        if len(_ifc_guids) != len(set(_ifc_guids)):
            hard_gaps.append(f"BIM_IFC_DUPLICATE_GUID: {path} contains duplicate IFC GlobalId values")
    else:
        soft_warnings.append(f"CAD_BIM_UNSUPPORTED_EXT: {path} ({ext})")

    return {
        "ok": len(hard_gaps) == 0,
        "format": ext.lstrip("."),
        "entity_count": entity_count,
        "hard_gaps": hard_gaps,
        "soft_warnings": soft_warnings,
    }


def _parse_verifier_run_metrics(stdout_text: str, check_matrix_path: str | None = None) -> dict[str, Any]:
    """Extract failing_count, hard_pass_rate, and mean_p from verifier stdout or check_matrix.json."""
    out: dict[str, Any] = {"failing_count": None, "hard_pass_rate": None, "mean_p": None}
    if check_matrix_path and os.path.isfile(check_matrix_path):
        try:
            cm = json.loads(open(check_matrix_path, "r", encoding="utf-8").read())
            if isinstance(cm, dict):
                if "failing_count" in cm:
                    out["failing_count"] = int(cm["failing_count"])
                elif isinstance(cm.get("items"), list):
                    out["failing_count"] = sum(
                        1 for it in cm["items"]
                        if isinstance(it, dict) and (it.get("G") == 0 or it.get("passed") is False)
                    )
                if "hard_pass_rate" in cm and isinstance(cm["hard_pass_rate"], (int, float)):
                    out["hard_pass_rate"] = float(cm["hard_pass_rate"])
                if "mean_p" in cm and isinstance(cm["mean_p"], (int, float)):
                    out["mean_p"] = float(cm["mean_p"])
        except Exception:
            pass
    txt = stdout_text or ""
    if out["failing_count"] is None:
        m = re.search(r'failing_count["\']?\s*[:=]\s*(\d+)', txt, re.IGNORECASE)
        if m:
            out["failing_count"] = int(m.group(1))
    if out["hard_pass_rate"] is None:
        m = re.search(r'hard_pass_rate["\']?\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)', txt, re.IGNORECASE)
        if m:
            out["hard_pass_rate"] = float(m.group(1))
    if out["mean_p"] is None:
        m = re.search(r'mean_p["\']?\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)', txt, re.IGNORECASE)
        if m:
            out["mean_p"] = float(m.group(1))
    return out


def run_three_mutation_canaries(
    verifier_path: str,
    workdir: str,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """Run 3 non-destructive mutation canaries against an independent verifier script.

    Supports partial baselines (baseline failing_count > 0): a canary is killed if
    mutated failing_count > baseline failing_count, exit code transitions 0 -> non-zero,
    or hard_pass_rate/mean_p strictly drops.
    """
    import shutil as _shutil
    import subprocess as _sp
    import sys as _sys
    import tempfile as _tf

    vpath = os.path.abspath(verifier_path)
    wdir = os.path.abspath(workdir)
    if not os.path.isfile(vpath) or not os.path.isdir(wdir):
        return {
            "canaries_run": 0,
            "canaries_killed": 0,
            "verifier_mutation_killed": False,
            "baseline_failing_count": 0,
            "details": [{"error": "verifier_path or workdir missing"}],
        }

    def _run_in(run_dir: str, script_p: str) -> tuple[int, dict[str, Any]]:
        try:
            proc = _sp.run(
                [_sys.executable, script_p],
                cwd=run_dir,
                capture_output=True,
                text=True,
                timeout=max(2.0, float(timeout_sec)),
            )
            cm_cand = os.path.join(run_dir, "check_matrix.json")
            metrics = _parse_verifier_run_metrics(
                proc.stdout + "\n" + proc.stderr,
                cm_cand if os.path.isfile(cm_cand) else None,
            )
            return proc.returncode, metrics
        except Exception as exc:
            return 1, {"failing_count": 999999, "error": str(exc)}

    base_rc, base_m = _run_in(wdir, vpath)
    base_fail = int(base_m["failing_count"]) if base_m.get("failing_count") is not None else (0 if base_rc == 0 else 1)

    target_rel: str | None = None
    preferred_exts = (".csv", ".json", ".tsv", ".md", ".txt", ".yaml", ".yml")
    for dp, dns, fns in os.walk(wdir):
        dns[:] = [d for d in sorted(dns) if d not in (".git", "__pycache__", ".venv")]
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            if os.path.abspath(fp) == vpath:
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext in preferred_exts and fn != "check_matrix.json":
                target_rel = os.path.relpath(fp, wdir)
                break
        if target_rel:
            break

    if not target_rel:
        return {
            "canaries_run": 0,
            "canaries_killed": 0,
            "verifier_mutation_killed": False,
            "baseline_failing_count": base_fail,
            "details": [{"error": "no mutable deliverable file found in workdir"}],
        }

    mutations = ("empty_deliverable", "numeric_perturbation", "missing_deliverable")
    details: list[dict[str, Any]] = []
    killed = 0

    for mut_name in mutations:
        with _tf.TemporaryDirectory(prefix=f"ple_canary_{mut_name}_") as td:
            sim_dir = os.path.join(td, "work")
            _shutil.copytree(wdir, sim_dir, dirs_exist_ok=True)
            mut_target = os.path.join(sim_dir, target_rel)
            rel_v = os.path.relpath(vpath, wdir)
            sim_vpath = os.path.join(sim_dir, rel_v) if not rel_v.startswith("..") else vpath

            if mut_name == "empty_deliverable":
                with open(mut_target, "w", encoding="utf-8") as fh:
                    fh.write("")
            elif mut_name == "numeric_perturbation":
                try:
                    raw_t = open(mut_target, "r", encoding="utf-8", errors="replace").read()
                    mut_t = re.sub(
                        r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)(?![A-Za-z0-9_])",
                        lambda m: str(round(float(m.group(1)) * 10.0 + 7.5, 4)),
                        raw_t,
                        count=25,
                    )
                    with open(mut_target, "w", encoding="utf-8") as fh:
                        fh.write(mut_t)
                except Exception:
                    with open(mut_target, "w", encoding="utf-8") as fh:
                        fh.write("INVALID_PERTURBED_DATA\n")
            elif mut_name == "missing_deliverable":
                if os.path.exists(mut_target):
                    os.remove(mut_target)

            m_rc, m_metrics = _run_in(sim_dir, sim_vpath)
            m_fail = int(m_metrics["failing_count"]) if m_metrics.get("failing_count") is not None else (0 if m_rc == 0 else base_fail + 1)

            is_killed = False
            if base_rc == 0 and m_rc != 0:
                is_killed = True
            elif m_fail > base_fail:
                is_killed = True
            elif (
                base_m.get("hard_pass_rate") is not None
                and m_metrics.get("hard_pass_rate") is not None
                and m_metrics["hard_pass_rate"] < base_m["hard_pass_rate"] - 1e-9
            ):
                is_killed = True
            elif (
                base_m.get("mean_p") is not None
                and m_metrics.get("mean_p") is not None
                and m_metrics["mean_p"] < base_m["mean_p"] - 1e-9
            ):
                is_killed = True

            if is_killed:
                killed += 1
            details.append({
                "mutation": mut_name,
                "target": target_rel,
                "baseline_rc": base_rc,
                "mutated_rc": m_rc,
                "baseline_failing": base_fail,
                "mutated_failing": m_fail,
                "killed": is_killed,
            })

    return {
        "canaries_run": len(mutations),
        "canaries_killed": killed,
        "verifier_mutation_killed": killed >= 1,
        "baseline_failing_count": base_fail,
        "details": details,
    }


def run_unconditional_rubric_audit(
    task_text: str,
    deliverable_texts: dict[str, str],
    final_message: str = "",
    max_digest_bytes: int = 1200,
) -> dict[str, Any]:
    """Extract task.md rubric checklist unconditionally, score coverage, and return <=1,200 B uncovered digest."""
    from harness.recon import extract_rubric_checklist

    checklist = extract_rubric_checklist(task_text or "", source_name="task.md")
    if not checklist.get("items"):
        return {
            "activated_rubric_audit": 1,
            "rubric_coverage_pct": 100.0,
            "total_count": 0,
            "covered_count": 0,
            "missing_count": 0,
            "uncovered_digest": "",
            "gaps": [],
        }

    aud = audit_rubric_coverage(checklist, deliverable_texts or {}, final_message=final_message or "")
    missing = aud.get("missing_items") or []
    lines: list[str] = []
    if missing:
        lines.append(
            f"UNCOVERED_RUBRIC_ITEMS ({len(missing)}/{aud['total_count']}, coverage={aud['coverage_pct']:.1f}%):"
        )
        for it in missing:
            row = f"- [{it['id']}] {it['requirement']}"
            if len(("\n".join(lines) + "\n" + row).encode("utf-8")) > max_digest_bytes - 40:
                lines.append("- ...")
                break
            lines.append(row)
    digest = "\n".join(lines)
    if len(digest.encode("utf-8")) > max_digest_bytes:
        digest = digest.encode("utf-8")[:max_digest_bytes].decode("utf-8", errors="ignore")

    return {
        "activated_rubric_audit": 1,
        "rubric_coverage_pct": float(aud.get("coverage_pct", 0.0) or 0.0),
        "total_count": int(aud.get("total_count", 0) or 0),
        "covered_count": int(aud.get("covered_count", 0) or 0),
        "missing_count": int(aud.get("missing_count", 0) or 0),
        "uncovered_digest": digest,
        "gaps": list(aud.get("gaps") or []),
    }


def accept_lexicographic_candidate(
    best_pass_ids: set[str],
    cand_pass_ids: set[str],
    best_key: tuple[int, float, float],
    cand_key: tuple[int, float, float],
) -> tuple[bool, str]:
    """v26 Zero-Regression Lexicographic Rollback Gate.

    Accepts candidate B over baseline A strictly iff:
      1. Zero previously passing hard constraints regress (best_pass_ids - cand_pass_ids == empty), AND
      2. cand_key > best_key strictly on (G_hard_pass, rubric_pass_rate, O_cost_ratio).
    """
    regressed = set(best_pass_ids or set()) - set(cand_pass_ids or set())
    if regressed:
        return False, f"hard_regression:{sorted(regressed)}"
    if tuple(cand_key) > tuple(best_key):
        return True, "strict_improvement"
    return False, "no_strict_improvement"


# ==============================================================================
# v27 5-CANARY MUTATION SUITE & 10-POINT ZERO-ZERO GATE
# ==============================================================================

def run_five_mutation_canaries(
    verifier_path: str,
    workdir: str,
    timeout_sec: int = 30,
) -> dict[str, Any]:
    """v27 5-Canary Mutation Suite: empty, numeric_perturbation, missing, row_drop_truncation, xlsx_formula_error."""
    import shutil as _sh
    import subprocess as _sp
    import sys as _sys
    import tempfile as _tf
    import zipfile as _zf

    base = run_three_mutation_canaries(verifier_path, workdir, timeout_sec=timeout_sec)
    canaries = list(base.get("canaries") or [])
    killed = int(base.get("killed", 0) or 0)
    attempted = int(base.get("attempted", 0) or 0)

    if not os.path.isfile(verifier_path) or not os.path.isdir(workdir):
        return {
            **base,
            "suite": "5-canary",
            "verifier_mutation_killed": False,
        }

    # Locate candidate CSV/JSON and XLSX targets for canaries 4 & 5
    csv_targets: list[str] = []
    xlsx_targets: list[str] = []
    for dp, _, fns in os.walk(workdir):
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            ext = os.path.splitext(fn)[1].lower()
            if ext in (".csv", ".tsv"):
                csv_targets.append(fp)
            elif ext == ".xlsx":
                xlsx_targets.append(fp)

    # Canary 4: row_drop_truncation on first CSV/TSV deliverable
    if csv_targets:
        attempted += 1
        with _tf.TemporaryDirectory(prefix="ple_c4_drop_") as td:
            cp_dir = os.path.join(td, "work")
            _sh.copytree(workdir, cp_dir)
            rel = os.path.relpath(csv_targets[0], workdir)
            tgt = os.path.join(cp_dir, rel)
            try:
                with open(tgt, "r", encoding="utf-8", errors="replace") as fh:
                    rows = fh.readlines()
                if len(rows) > 2:
                    with open(tgt, "w", encoding="utf-8") as fh:
                        fh.writelines(rows[: max(1, len(rows) // 2)])
                else:
                    with open(tgt, "w", encoding="utf-8") as fh:
                        fh.write(rows[0] if rows else "")
                proc = _sp.run(
                    [_sys.executable, verifier_path, "--root", cp_dir],
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    env={**os.environ, "PLE_VERIFY_ROOT": cp_dir},
                )
                c_killed = proc.returncode != 0
                if c_killed:
                    killed += 1
                canaries.append({"name": "row_drop_truncation", "killed": c_killed, "returncode": proc.returncode})
            except Exception as exc:
                canaries.append({"name": "row_drop_truncation", "killed": False, "error": str(exc)})

    # Canary 5: xlsx_formula_error injection on first XLSX deliverable
    if xlsx_targets:
        attempted += 1
        with _tf.TemporaryDirectory(prefix="ple_c5_xlsx_") as td:
            cp_dir = os.path.join(td, "work")
            _sh.copytree(workdir, cp_dir)
            rel = os.path.relpath(xlsx_targets[0], workdir)
            tgt = os.path.join(cp_dir, rel)
            try:
                if _zf.is_zipfile(tgt):
                    tmp_x = tgt + ".mut"
                    with _zf.ZipFile(tgt, "r") as zin, _zf.ZipFile(tmp_x, "w", _zf.ZIP_DEFLATED) as zout:
                        for info in zin.infolist():
                            data = zin.read(info.filename)
                            if info.filename.startswith("xl/worksheets/sheet") and info.filename.endswith(".xml"):
                                txt = data.decode("utf-8", errors="replace")
                                txt = re.sub(r"<v>[^<]+</v>", "<v>#REF!</v>", txt, count=1)
                                data = txt.encode("utf-8")
                            zout.writestr(info, data)
                    os.replace(tmp_x, tgt)
                proc = _sp.run(
                    [_sys.executable, verifier_path, "--root", cp_dir],
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    env={**os.environ, "PLE_VERIFY_ROOT": cp_dir},
                )
                c_killed = proc.returncode != 0
                if c_killed:
                    killed += 1
                canaries.append({"name": "xlsx_formula_error", "killed": c_killed, "returncode": proc.returncode})
            except Exception as exc:
                canaries.append({"name": "xlsx_formula_error", "killed": False, "error": str(exc)})

    min_req = min(attempted, 3) if attempted >= 3 else attempted
    return {
        "suite": "5-canary",
        "attempted": attempted,
        "killed": killed,
        "kill_rate": round(killed / float(attempted), 4) if attempted > 0 else 0.0,
        "verifier_mutation_killed": bool(attempted > 0 and killed >= min_req),
        "canaries": canaries,
        "errors": [] if (attempted > 0 and killed >= min_req) else [f"MUTATION_KILL_BELOW_THRESHOLD({killed}/{attempted})"],
    }


def evaluate_ten_point_zero_zero_gate(
    deliverables: list[str],
    contract_paths: list[str] | None = None,
    zip_ok: bool = True,
    placeholders_found: int = 0,
    xlsx_ok: bool = True,
    tabular_ok: bool = True,
    cad_bim_ok: bool = True,
    verifier_passed: bool = True,
    mutation_killed: bool = True,
    telemetry_clean: bool = True,
) -> dict[str, Any]:
    """v27 10-Point Zero-Zero Gate preventing avoidable 0.000 deliverable failures."""
    existing = [p for p in (deliverables or []) if p and os.path.isfile(p) and os.path.getsize(p) > 0]
    c_bases = {os.path.basename(p).lower() for p in (contract_paths or []) if p}
    e_bases = {os.path.basename(p).lower() for p in existing}
    path_match = True if not c_bases else c_bases.issubset(e_bases)
    checks = {
        "1_files_nonempty": len(existing) > 0,
        "2_contract_paths_match": path_match,
        "3_zip_integrity": bool(zip_ok),
        "4_zero_placeholders": int(placeholders_found) == 0,
        "5_xlsx_formula_cache_ok": bool(xlsx_ok),
        "6_tabular_parseable": bool(tabular_ok),
        "7_cad_bim_integrity": bool(cad_bim_ok),
        "8_independent_verifier_pass": bool(verifier_passed),
        "9_mutation_canaries_killed": bool(mutation_killed),
        "10_telemetry_clean": bool(telemetry_clean),
    }
    passed_n = sum(1 for v in checks.values() if v)
    failed_keys = [k for k, v in checks.items() if not v]
    return {
        "passed_count": passed_n,
        "total_count": 10,
        "all_passed": passed_n == 10,
        "failed_checks": failed_keys,
        "checks": checks,
    }
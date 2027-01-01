r"""harness/orchestrator.py — Shared-State Blackboard 4-Stage Pipeline (v16).

Eliminates v15 self-sabotage & truthfulness bugs:
  1. Cached helper script deployment (`tools.write_script_cached`) — stops 5x `audit_runner.py` re-uploads.
  2. Multi-label `traits` passed into `build_role_directive` so CAD+Optimization tasks keep both playbooks.
  3. Ingests `/tmp/ple_harness/stage/opt_metrics.json` (+ `calc_sheet.json`) into `checkpoint_a_obj`,
     `checkpoint_b_obj`, `duality_gap`, and `rmi` for `[RUN_METRICS]` and transmittal.
  4. Identical-Gap Stagnation Breaker in heal loops — hashes `sorted(hard_gaps)` and exits cleanly
     after 2 consecutive identical gap signatures instead of looping 33 times.
  5. Injects deterministic Pre-Red-Team Deliverable Fact Sheet + Audit Report + Code-Edition Check
     into Stage 4 Cold Red-Team.
  6. Enforces Verdict Lattice (`compute_verdict_lattice`) using ONLY the LAST audit result so
     `final_message.md` never prints stale gaps or celebratory PASS prose when gaps remain.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import time
import traceback
from typing import Any

from harness.audit import (
    AuditReport,
    GatekeeperState,
    MAX_FINAL_MESSAGE_BYTES,
    build_deliverable_fact_sheet,
    build_evidence_bound_redteam_digest,
    classify_audit_gaps,
    audit_free_prose_numeric_totals,
    compute_four_gate_verdict,
    compute_verdict_lattice,
    validate_param_ledger,
    validate_opt_metrics_certificate,
    evaluate_and_commit_checkpoint_b,
    rescue_misplaced_deliverables,
    audit_independent_verifier_substance,
    check_dummy_unit_objective,
    run_deterministic_audit,
    run_verifier_mutation_test,
    sanitize_final_message_prose,
    strip_contradictory_pass_blocks,
    verify_redteam_receipts,
    audit_rubric_coverage,
    check_workbook_live_formulas_gate,
    extract_authoritative_totals,
    reconcile_prose_cost_totals,
    auto_compile_calc_sheet_from_checks,
    auto_sync_contracted_zips,
    evaluate_and_cache_xlsx_formulas,
    reconcile_prose_cost_totals,
    is_non_contracted_helper_script,
)
from harness.config import (
    HARNESS_BLACKBOARD,
    HARNESS_VERSION,
    HARNESS_CALC_SHEET,
    HARNESS_CHECKPOINTS_DIR,
    HARNESS_LIB_DIR,
    HARNESS_SCRIPTS_DIR,
    HARNESS_STAGE_DIR,
    PARETO_EFFORT_MODE,
    ModelConfig,
    TaskClock,
    TaskTier,
    estimate_cost_usd,
    get_tier_budget,
)
from harness.llm_client import (
    LLMClient,
    LLMResponse,
    PayloadTooLargeError,
    QuotaExhaustedError,
    compact_messages_for_payload_diet,
)
from harness.mcp_router import MCPRouter
from harness.physics_kernel import (
    ConstraintGraph,
    PHYSICS_KERNEL_SOURCE,
    VERIFY_INDEPENDENT_SCAFFOLD,
    build_repair_digest,
    discrete_coordinate_descent,
    discrete_repair_to_feasibility,
    reprice_schedule,
)
from harness.prompts import build_deliverable_contract_banner, build_mcp_first_directive, build_role_directive
from harness.recon import (
    auto_triage_clause_cards,
    extract_rubric_checklist,
    render_clause_triage_summary,
    resolve_canonical_workdir_local,
    CORPUS_MINER_SCRIPT,
    TRIAGE_CLI_SCRIPT,
    WorkspaceManifest,
    format_clause_cards_index,
    format_param_conflicts_table,
    format_turn0_corpus_dossier,
    is_fast_light_mcp_task,
    is_fast_light_task,
    parse_cartographer_output,
    run_light_preflight,
)
from harness.session_io import SessionIO, safe_parse_json_stdout as _safe_parse_json_stdout
from harness.state_machine import BlackboardStateMachine, can_finalize_with_coverage
from harness.tools import ToolRegistry, is_ignorable_artifact_name

_BULK_DATA_EXTS = {".csv", ".tsv", ".dxf", ".json", ".txt", ".xml"}


def check_bulk_inline_write(path: str, content: str, max_bytes: int = 10240) -> str | None:
    """v18 Output-Token Dataflow Guard: flag bulk (>10KB) raw data dumps via write_file; never trigger on .py scripts."""
    p = str(path or "").strip()
    ext = os.path.splitext(p)[1].lower()
    if ext == ".py" or ext not in _BULK_DATA_EXTS:
        return None
    raw_len = len((content or "").encode("utf-8", errors="replace"))
    if raw_len > int(max_bytes):
        return (
            f"TOKEN-BUDGET GUARD: Avoid writing {raw_len:,} B of raw `{ext}` data inline via `write_file` "
            f"({os.path.basename(p)}); generate bulk data files programmatically in Python instead."
        )
    return None


_CELEBRATORY_PASS_RE = re.compile(
    r"\b(?:successfully\s+completed|all\s+checks\s+passed|100%\s+compliant|ready\s+for\s+submission)\b",
    re.IGNORECASE,
)


def _estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    total_chars = 0
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "text":
                        total_chars += len(str(part.get("text", "")))
                    elif part.get("type") == "image_url":
                        total_chars += 4_000
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            total_chars += len(str(fn.get("name", ""))) + len(str(fn.get("arguments", "")))
    return max(1, total_chars // 4)


def compact_messages_preserving_signatures(
    messages: list[dict[str, Any]],
    context_limit_tokens: int,
    role: str,
    digest_text: str,
    keep_recent_turns: int = 4,
    eviction_min_chars: int = 280,
    eviction_log_dir: str = "/tmp/ple_harness/logs",
) -> list[dict[str, Any]]:
    """U6 Quadratic-Rent Signature-Safe Eviction + Current-Turn Compaction Immunity."""
    if len(messages) <= 4:
        return messages

    active_user_idx = len(messages)
    for idx in range(len(messages) - 1, 1, -1):
        if messages[idx].get("role") == "user":
            active_user_idx = idx
            break

    hist_tool_indices = [
        i for i in range(2, active_user_idx)
        if messages[i].get("role") == "tool"
    ]
    out_msgs = list(messages)
    if len(hist_tool_indices) > keep_recent_turns:
        evict_targets = set(hist_tool_indices[: len(hist_tool_indices) - keep_recent_turns])
        for i in sorted(evict_targets):
            msg = out_msgs[i]
            raw_content = msg.get("content")
            if not isinstance(raw_content, str) or len(raw_content) < eviction_min_chars:
                continue
            if raw_content.startswith("[EVICTED_OBS "):
                continue
            raw_bytes = raw_content.encode("utf-8", errors="replace")
            sha12 = hashlib.sha256(raw_bytes).hexdigest()[:12]
            obs_id = f"obs_{i:04d}_{sha12[:6]}"
            obs_path = f"{eviction_log_dir.rstrip('/')}/{obs_id}.txt"
            try:
                if eviction_log_dir and os.path.isdir(os.path.dirname(eviction_log_dir.rstrip("/")) or "/tmp"):
                    os.makedirs(eviction_log_dir, exist_ok=True)
                    with open(obs_path, "w", encoding="utf-8") as _of:
                        _of.write(raw_content)
            except Exception:
                pass
            first_line = next((ln.strip() for ln in raw_content.splitlines() if ln.strip()), "")[:120]
            tombstone = (
                f"[EVICTED_OBS id={obs_id} tool={msg.get('name', 'tool')} path={obs_path} "
                f"sha256={sha12} bytes={len(raw_bytes)} | digest: {first_line}]"
            )
            out_msgs[i] = {**msg, "content": tombstone}

    messages = out_msgs
    est = _estimate_messages_tokens(messages)
    if est < int(context_limit_tokens * 0.72) or len(messages) <= 8:
        return messages

    prefix = messages[:3]
    body = messages[3:]

    keep_from = max(0, len(body) - 6)
    for idx in range(len(body) - 1, -1, -1):
        if body[idx].get("role") == "user":
            keep_from = idx
            break

    while keep_from > 0 and body[keep_from].get("role") == "tool":
        keep_from -= 1

    if keep_from > 0 and body[keep_from - 1].get("role") == "assistant" and body[keep_from - 1].get("tool_calls"):
        keep_from -= 1

    tail = body[keep_from:]
    dropped = len(body) - len(tail)
    if dropped <= 1:
        return messages

    compaction_note = {
        "role": "user",
        "content": (
            f"[COMPACTION DIGEST — {dropped} earlier {role} messages summarized to stay within context budget; "
            f"all ground-truth state remains on disk in {HARNESS_BLACKBOARD} and {HARNESS_CALC_SHEET}]\n"
            f"{digest_text[:4_000]}"
        ),
    }
    return prefix + [compaction_note] + tail


def _extract_redteam_verdict(stage4_text: str) -> str:
    """Parse JSON verdict from Stage 4 Red-Team output (defaults to SKIPPED if Stage 4 did not run)."""
    txt = (stage4_text or "").strip()
    if not txt:
        return "SKIPPED"
    for m in re.finditer(r"\{[^{}]*\"verdict\"[^{}]*\}", txt, re.DOTALL):
        try:
            obj = json.loads(m.group(0))
            v = str(obj.get("verdict") or "").strip().upper()
            if v in ("PASS", "FAIL"):
                return v
        except Exception:
            continue
    if re.search(r'"verdict"\s*:\s*"FAIL"', txt, re.IGNORECASE):
        return "FAIL"
    if re.search(r'"verdict"\s*:\s*"PASS"', txt, re.IGNORECASE):
        return "PASS"
    return "UNKNOWN"


def _gap_signature(gaps: list[str]) -> str:
    canonical = json.dumps(sorted(str(g).strip() for g in (gaps or [])))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]




def can_finalize_run(
    verdict: str,
    hard_gaps: list[str] | None,
    remaining_sec: float,
    margin_sec: float = 180.0,
    consecutive_clean: int = 0,
    min_clean_iters: int = 2,
) -> dict[str, Any]:
    """v23 Clock-Driven Completion Predicate: never stop early on FAIL/hard_gaps while budget remains.

    Only returns can_finalize=True when either:
      (1) remaining_sec <= margin_sec (clock reserve reached), OR
      (2) verdict == 'PASS' and no open hard_gaps and consecutive_clean >= min_clean_iters.
    """
    v_up = str(verdict or "").strip().upper()
    gaps = [str(g).strip() for g in (hard_gaps or []) if str(g).strip()]
    rem = float(remaining_sec)
    margin = max(10.0, float(margin_sec))

    if rem <= margin:
        return {
            "can_finalize": True,
            "action": "FINALIZE",
            "reason": f"clock_margin_reached (remaining={rem:.1f}s <= margin={margin:.1f}s)",
        }
    if v_up == "PASS" and not gaps and int(consecutive_clean) >= int(min_clean_iters):
        return {
            "can_finalize": True,
            "action": "FINALIZE",
            "reason": f"clean_plateau_reached (consecutive_clean={consecutive_clean} >= {min_clean_iters})",
        }
    return {
        "can_finalize": False,
        "action": "CONTINUE_REPAIR",
        "reason": f"budget_available_with_open_work (verdict={v_up or 'OPEN'}, hard_gaps={len(gaps)}, remaining={rem:.1f}s)",
    }




# ==============================================================================
# v24: Zero-Dead-Capability Helpers (Package Shim, Unconditional Repricer,
# Repair-Then-Optimize, Unconditional Rubric Audit, Tournament Selector)
# ==============================================================================

async def ensure_ple_eng_package_shim(io: Any, lib_dir: str = HARNESS_LIB_DIR) -> list[str]:
    """Materialize /tmp/ple_harness/lib/ple_eng/__init__.py and utils.py so both `import ple_eng` and `from ple_eng.utils import ...` succeed."""
    pkg_dir = f"{lib_dir}/ple_eng"
    init_path = f"{pkg_dir}/__init__.py"
    utils_path = f"{pkg_dir}/utils.py"
    utils_src = (
        '"""Compatibility shim re-exporting all flat ple_eng symbols (PLE-APEX v24)."""\n'
        "from ple_eng import *  # noqa: F401,F403\n"
    )
    written: list[str] = []
    try:
        if hasattr(io, "exec_cmd"):
            await io.exec_cmd(f"mkdir -p {shlex.quote(pkg_dir)}", timeout=15)
        if hasattr(io, "write_text"):
            await io.write_text(init_path, PHYSICS_KERNEL_SOURCE)
            written.append(init_path)
            await io.write_text(utils_path, utils_src)
            written.append(utils_path)
    except Exception:
        pass
    return written


def reconcile_deliverable_totals_unconditional(
    workdir: str | None = None,
    opt_metrics: dict[str, Any] | None = None,
    prose_text: str = "",
    rows: list[dict[str, Any]] | None = None,
    price_table: dict[str, float] | None = None,
    drift_tol: float = 0.005,
) -> dict[str, Any]:
    """v24 U5: Unconditional cost repricer & prose reconciler (detects >0.5% drift between deliverables, opt_metrics, and prose)."""
    import csv as _csv

    observed_total: float | None = None
    if rows is not None and price_table is not None:
        rep = reprice_schedule(rows, price_table)
        if isinstance(rep, dict):
            _ct = rep.get("computed_total", rep.get("total_cost"))
            if _ct is not None:
                observed_total = float(_ct)
    elif workdir and os.path.isdir(workdir):
        # Sum numeric cost/total columns across top-level/output deliverable CSVs (excluding project/inputs)
        skip_dirs = {"project", "references", "standards", "criteria", "codes", "inputs", "data", ".git", "__pycache__"}
        csv_totals: list[float] = []
        for dp, dns, fns in os.walk(workdir):
            rel = os.path.relpath(dp, workdir).replace("\\", "/")
            if rel not in (".", "") and rel.split("/")[0].lower() in skip_dirs:
                dns[:] = []
                continue
            dns[:] = [d for d in sorted(dns) if d.lower() not in skip_dirs]
            for fn in sorted(fns):
                if not fn.lower().endswith(".csv"):
                    continue
                fp = os.path.join(dp, fn)
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace", newline="") as fh:
                        rdr = _csv.DictReader(fh)
                        f_sum = 0.0
                        found_col = False
                        for r in rdr:
                            for k, v in (r or {}).items():
                                kl = str(k or "").lower()
                                if any(t in kl for t in ("total_cost", "extended_cost", "line_total", "total_usd", "cost_usd")):
                                    s = str(v or "").strip().replace(",", "").lstrip("$")
                                    try:
                                        fv = float(s)
                                        if fv > 0:
                                            f_sum += fv
                                            found_col = True
                                    except ValueError:
                                        pass
                        if found_col and f_sum > 0:
                            csv_totals.append(f_sum)
                except Exception:
                    continue
        if csv_totals:
            observed_total = round(max(csv_totals), 2)

    if observed_total is not None and observed_total > 0:
        # On-disk deliverable / repriced total is authoritative over stale opt_metrics
        auth = {"package_total_usd": observed_total}
    else:
        auth = extract_authoritative_totals(opt_metrics=dict(opt_metrics or {}))

    om_reported = None
    for k in ("checkpoint_b_obj", "checkpoint_a_obj", "objective", "total_cost"):
        val = (opt_metrics or {}).get(k)
        if isinstance(val, (int, float)) and float(val) > 0:
            om_reported = float(val)
            break

    drift_pct = 0.0
    drift_detected = False
    if observed_total is not None and observed_total > 0 and om_reported is not None and om_reported > 0:
        drift_pct = abs(om_reported - observed_total) / observed_total
        drift_detected = drift_pct > drift_tol

    rec = reconcile_prose_cost_totals(prose_text or "", auth, rel_tol=drift_tol) if auth else {
        "text": prose_text or "",
        "mismatches": [],
        "reconciled_count": 0,
    }
    activated = 1 if (auth or observed_total is not None) else 0
    return {
        "activated": activated,
        "observed_total": observed_total,
        "opt_reported_total": om_reported,
        "drift_pct": round(drift_pct * 100.0, 3),
        "drift_detected": drift_detected,
        "reconciled_count": int(rec.get("reconciled_count", 0) or 0),
        "mismatches": list(rec.get("mismatches") or []),
        "reconciled_text": str(rec.get("text") or prose_text or ""),
        "authoritative_totals": auth,
    }


def run_stage3_repair_then_optimize(
    initial_state: dict[str, Any],
    eval_fn: Any,
    candidates_map: dict[str, list[Any]],
    objective_fn: Any | None = None,
    max_iters: int = 3,
) -> dict[str, Any]:
    """v24 U5: Mandatory Repair-Then-Optimize loop (runs discrete_repair_to_feasibility when G=0, then discrete_coordinate_descent once G=1)."""
    cur_state = dict(initial_state or {})

    def _unpack(res: Any) -> tuple[bool, float, int]:
        if isinstance(res, dict):
            g_ok = bool(res.get("G", res.get("feasible", False)))
            obj = float(res.get("obj", res.get("objective", 0.0)) or 0.0)
            viol = int(res.get("violations", 0 if g_ok else 1) or 0)
            return g_ok, obj, viol
        if isinstance(res, (tuple, list)) and len(res) >= 2:
            g_ok = bool(res[0])
            obj = float(res[1])
            viol = int(res[2]) if len(res) >= 3 else (0 if g_ok else 1)
            return g_ok, obj, viol
        return bool(res), 0.0, 0 if res else 1

    g0, obj0, _ = _unpack(eval_fn(cur_state))
    repaired = False
    if not g0:
        # Build step_up / feasible_fn adapter for discrete_repair_to_feasibility
        def _feasible_fn(st: dict[str, Any]) -> bool:
            return _unpack(eval_fn(st))[0]

        def _obj_fn(st: dict[str, Any]) -> float:
            if objective_fn is not None:
                return float(objective_fn(st))
            return _unpack(eval_fn(st))[1]

        # Try discrete_repair_to_feasibility across candidate grids
        try:
            items_list = [{"id": k, "val": cur_state.get(k), "candidates": list(v)} for k, v in candidates_map.items()]
            rep_res = discrete_repair_to_feasibility(
                items=items_list,
                check_fn=lambda arr: _feasible_fn({it["id"]: it["val"] for it in arr}),
                upgrade_fn=lambda arr: _upgrade_one_item(arr),
                max_steps=max(20, len(items_list) * 6),
            )
            if isinstance(rep_res, dict) and rep_res.get("feasible") and isinstance(rep_res.get("items"), list):
                cur_state = {it["id"]: it["val"] for it in rep_res["items"]}
                repaired = True
        except Exception:
            pass

        # Fallback coordinate feasibility ascent if still infeasible
        if not _feasible_fn(cur_state):
            for _ in range(max(1, max_iters * 4)):
                if _feasible_fn(cur_state):
                    repaired = True
                    break
                improved = False
                for k, cands in candidates_map.items():
                    if not cands:
                        continue
                    cur_v = cur_state.get(k)
                    best_v = cur_v
                    best_tuple = (_feasible_fn(cur_state), -_unpack(eval_fn(cur_state))[2], -_obj_fn(cur_state))
                    for cv in cands:
                        trial = dict(cur_state)
                        trial[k] = cv
                        tg, to, tv = _unpack(eval_fn(trial))
                        cand_tuple = (tg, -tv, -to)
                        if cand_tuple > best_tuple:
                            best_tuple = cand_tuple
                            best_v = cv
                            improved = True
                    cur_state[k] = best_v
                if not improved:
                    break
            if _feasible_fn(cur_state):
                repaired = True

    g1, obj1, _ = _unpack(eval_fn(cur_state))
    optimized = False
    if g1:
        def _feas_opt(st: dict[str, Any]) -> bool:
            return _unpack(eval_fn(st))[0]

        def _obj_opt(st: dict[str, Any]) -> float:
            if objective_fn is not None:
                return float(objective_fn(st))
            return _unpack(eval_fn(st))[1]

        try:
            opt_res = discrete_coordinate_descent(
                state=cur_state,
                candidates_map=candidates_map,
                feasible_fn=_feas_opt,
                objective_fn=_obj_opt,
                max_passes=max(1, max_iters),
            )
            if isinstance(opt_res, dict) and isinstance(opt_res.get("state"), dict):
                cand_st = opt_res["state"]
                if _feas_opt(cand_st):
                    cur_state = cand_st
                    optimized = True
        except Exception:
            # Direct greedy coordinate descent fallback
            best_o = _obj_opt(cur_state)
            for _ in range(max(1, max_iters)):
                moved = False
                for k, cands in candidates_map.items():
                    for cv in cands:
                        if cv == cur_state.get(k):
                            continue
                        trial = dict(cur_state)
                        trial[k] = cv
                        if _feas_opt(trial):
                            to = _obj_opt(trial)
                            if to < best_o - 1e-9:
                                cur_state = trial
                                best_o = to
                                moved = True
                                optimized = True
                if not moved:
                    break

        # Pairwise coupled-tradeoff pass (e.g., increasing one variable while decreasing a coupled variable)
        keys_list = list(candidates_map.keys())
        if 2 <= len(keys_list) <= 12:
            best_o = _obj_opt(cur_state)
            for _ in range(max(1, max_iters)):
                swapped = False
                for i in range(len(keys_list)):
                    for j in range(i + 1, len(keys_list)):
                        ki, kj = keys_list[i], keys_list[j]
                        for vi in candidates_map.get(ki) or []:
                            for vj in candidates_map.get(kj) or []:
                                if vi == cur_state.get(ki) and vj == cur_state.get(kj):
                                    continue
                                trial = dict(cur_state)
                                trial[ki] = vi
                                trial[kj] = vj
                                if _feas_opt(trial):
                                    to = _obj_opt(trial)
                                    if to < best_o - 1e-9:
                                        cur_state = trial
                                        best_o = to
                                        swapped = True
                                        optimized = True
                if not swapped:
                    break

    gf, objf, violf = _unpack(eval_fn(cur_state))
    return {
        "activated_optimizer": 1,
        "opt_verified": bool(gf),
        "G": 1 if gf else 0,
        "violations": violf,
        "initial_obj": obj0,
        "final_obj": objf,
        "repaired": repaired,
        "optimized": optimized,
        "state": cur_state,
    }


def _upgrade_one_item(arr: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Step the first upgradable discrete item up one rung in its candidate list."""
    out = [dict(x) for x in arr]
    for it in out:
        cands = it.get("candidates") or []
        if not cands:
            continue
        cur = it.get("val")
        if cur in cands:
            idx = cands.index(cur)
            if idx + 1 < len(cands):
                it["val"] = cands[idx + 1]
                return out
        else:
            it["val"] = cands[-1]
            return out
    return out


def run_unconditional_rubric_audit(
    task_text: str,
    deliverable_texts: dict[str, str] | list[str] | None = None,
    final_message: str = "",
) -> dict[str, Any]:
    """v24 U7: Unconditionally extract task.md rubric checklist and compute deliverable coverage."""
    checklist = extract_rubric_checklist(task_text or "", source_name="task.md")
    items = checklist.get("items") or []
    if not items:
        return {
            "activated": 0,
            "rubric_coverage_pct": 100.0,
            "covered_count": 0,
            "total_count": 0,
            "missing_items": [],
        }
    deliv_map: dict[str, str] = {}
    if isinstance(deliverable_texts, dict):
        deliv_map = {str(k): str(v or "") for k, v in deliverable_texts.items()}
    elif isinstance(deliverable_texts, list):
        deliv_map = {f"doc_{i}": str(x or "") for i, x in enumerate(deliverable_texts, 1)}
    aud = audit_rubric_coverage(checklist, deliv_map, final_message=final_message or "")
    return {
        "activated": 1,
        "rubric_coverage_pct": float(aud.get("coverage_pct", 0.0) or 0.0),
        "covered_count": int(aud.get("covered_count", 0) or 0),
        "total_count": int(aud.get("total_count", len(items)) or len(items)),
        "missing_items": list(aud.get("missing_items") or []),
    }


def estimate_request_tokens(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    model_name: str = "",
) -> dict[str, Any]:
    """Pre-flight request byte & token estimator (~3.8 chars/token) with Groq 8K TPM warning."""
    msg_bytes = len(json.dumps(messages or [], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    tools_bytes = len(json.dumps(tools or [], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    total_bytes = msg_bytes + tools_bytes
    est_tokens = max(1, int(round(total_bytes / 3.8)))
    ml = (model_name or "").lower()
    is_groq = "groq" in ml or "gpt-oss" in ml
    groq_warn = bool(is_groq and est_tokens > 7500)
    return {
        "message_bytes": msg_bytes,
        "tools_bytes": tools_bytes,
        "total_bytes": total_bytes,
        "est_tokens": est_tokens,
        "groq_8k_warning": groq_warn,
    }


def run_pre_done_deterministic_heal(
    workdir: str | None,
    contract_deliverables: list[str] | None = None,
    created_files: list[str] | None = None,
    task_text: str = "",
    opt_metrics: dict[str, Any] | None = None,
    ssot: dict[str, Any] | None = None,
    final_message: str = "",
) -> dict[str, Any]:
    """v25 Pre-Done Deterministic Heal: ZIP sync, pure-Python XLSX formula caching, prose total reconciliation,
    unconditional rubric audit, and tabular sheet_row_agreement verification."""
    import csv as _csv

    zip_res: dict[str, Any] = {"checked_zips": 0, "repacked_zips": [], "synced_members": []}
    xlsx_cached: list[str] = []
    deliverable_texts: dict[str, str] = {}
    csv_row_counts: list[int] = []
    xlsx_row_counts: list[int] = []
    sheet_row_agreement: float | None = None

    if workdir and os.path.isdir(workdir):
        wd = os.path.abspath(workdir)
        # 1. Pure-Python Excel formula cache injection on contracted/created .xlsx deliverables
        cand_files: list[str] = []
        for p_item in list(contract_deliverables or []) + list(created_files or []):
            fp = p_item if os.path.isabs(p_item) else os.path.join(wd, p_item)
            fp = os.path.normpath(fp)
            if os.path.isfile(fp) and fp not in cand_files:
                cand_files.append(fp)

        for fp in cand_files:
            ext = os.path.splitext(fp)[1].lower()
            if ext == ".xlsx":
                try:
                    ev = evaluate_and_cache_xlsx_formulas(fp, write_back=True)
                    if isinstance(ev, dict) and ev.get("evaluated", 0) >= 0:
                        xlsx_cached.append(os.path.basename(fp))
                except Exception:
                    pass
                try:
                    import openpyxl as _opx
                    wb = _opx.load_workbook(fp, data_only=True, read_only=True)
                    max_rows = 0
                    for ws in wb.worksheets:
                        non_empty = sum(1 for r in ws.iter_rows(values_only=True) if any(v is not None and str(v).strip() != "" for v in r))
                        if non_empty > max_rows:
                            max_rows = non_empty
                    wb.close()
                    if max_rows > 1:
                        xlsx_row_counts.append(max_rows - 1)
                except Exception:
                    pass
            elif ext == ".csv":
                try:
                    raw_c = open(fp, "r", encoding="utf-8", errors="replace").read()
                    deliverable_texts[os.path.basename(fp)] = raw_c[:30000]
                    rows_c = [r for r in _csv.reader(raw_c.splitlines()) if any(str(c).strip() for c in r)]
                    if len(rows_c) > 1:
                        csv_row_counts.append(len(rows_c) - 1)
                except Exception:
                    pass
            elif ext in (".md", ".txt", ".json", ".yaml", ".yml", ".html"):
                try:
                    deliverable_texts[os.path.basename(fp)] = open(fp, "r", encoding="utf-8", errors="replace").read()[:30000]
                except Exception:
                    pass

        # Compute sheet_row_agreement when both CSV and XLSX deliverables exist
        if csv_row_counts and xlsx_row_counts:
            best_agr = 0.0
            for cr in csv_row_counts:
                for xr in xlsx_row_counts:
                    denom = max(cr, xr, 1)
                    agr = max(0.0, 1.0 - abs(cr - xr) / float(denom))
                    if agr > best_agr:
                        best_agr = agr
            sheet_row_agreement = round(best_agr, 4)

        # 2. Atomic ZIP sync AFTER formula caching so ZIP members match updated loose .xlsx
        try:
            zip_res = auto_sync_contracted_zips(
                wd,
                contract_deliverables=contract_deliverables,
                created_files=created_files,
            )
        except Exception:
            pass

    # 3. Prose total reconciliation
    reconciled_msg = final_message or ""
    reconciled_count = 0
    auth_totals = extract_authoritative_totals(ssot=ssot, opt_metrics=opt_metrics)
    if auth_totals and reconciled_msg:
        try:
            rec = reconcile_prose_cost_totals(reconciled_msg, auth_totals)
            reconciled_count = int(rec.get("reconciled_count", 0) or 0)
            if reconciled_count > 0:
                reconciled_msg = str(rec.get("text") or reconciled_msg)
        except Exception:
            pass

    # 4. Unconditional rubric audit
    if not deliverable_texts and reconciled_msg:
        deliverable_texts["final_message"] = reconciled_msg
    rubric_res = run_unconditional_rubric_audit(
        task_text=task_text or "",
        deliverable_texts=deliverable_texts,
        final_message=reconciled_msg,
    )

    return {
        "zip_sync": zip_res,
        "xlsx_cached": xlsx_cached,
        "reconciled_count": reconciled_count,
        "reconciled_text": reconciled_msg,
        "rubric_audit": rubric_res,
        "sheet_row_agreement": sheet_row_agreement,
    }



def select_best_tournament_branch(branches: list[dict[str, Any]]) -> dict[str, Any] | None:
    """v24 U10: Select winning branch lexicographically by (G_all == 1, -violations, RMI == 1.0, obj)."""
    valid = [b for b in (branches or []) if isinstance(b, dict)]
    if not valid:
        return None

    def _key(b: dict[str, Any]) -> tuple[int, int, int, float]:
        g_ok = 1 if int(b.get("G", b.get("G_all", 0)) or 0) == 1 else 0
        viol = int(b.get("violations", 0 if g_ok else 999) or 0)
        rmi_val = float(b.get("rmi", b.get("RMI", 0.0)) or 0.0)
        rmi_ok = 1 if abs(rmi_val - 1.0) <= 1e-6 else 0
        obj = float(b.get("obj", b.get("objective", float("inf"))) or float("inf"))
        # Higher tuple wins for first 3, lower obj wins -> negate obj
        return (g_ok, -viol, rmi_ok, -obj)

    return max(valid, key=_key)


class PLEOrchestrator:
    """Shared-State Blackboard 4-Stage Orchestrator for PLE-Singularity-APEX v17."""

    MAX_HEAL_CYCLES = 2
    MAX_HEAL_CALLS = 5

    def __init__(self, session: Any, config: ModelConfig | None = None) -> None:
        self.session = session
        self.config = config or ModelConfig.from_env()
        self.io = SessionIO(session)
        self.graph = ConstraintGraph()
        self.mcp = MCPRouter()
        self.llm = LLMClient(self.config)
        self.gatekeeper = GatekeeperState()
        self.instruction: str = str(getattr(session, "instruction", "") or "")
        self.session_workdir: str = str(getattr(session, "workdir", "") or "/filesystem")
        self.canonical_workdir: str = self.session_workdir
        self.tools = ToolRegistry(
            self.io,
            self.graph,
            self.mcp,
            canonical_workdir=self.canonical_workdir,
        )
        self.manifest: WorkspaceManifest = WorkspaceManifest(canonical_workdir=self.canonical_workdir)
        self.start_time = time.monotonic()
        self.deadline_mono, self.agent_timeout_sec = self._extract_deadline()
        self.state_machine = BlackboardStateMachine(self.agent_timeout_sec)
        self.anchors = self.state_machine.anchors
        self.stage_notes: dict[str, str] = {}
        self.last_audit: AuditReport | None = None
        self.checkpoint_a_dir: str = f"{HARNESS_CHECKPOINTS_DIR}/A"
        self.checkpoint_a_locked: bool = False
        self.emergency_interrupt_fired: bool = False
        self._cached_shared_prefix: str | None = None
        self.stage3_skipped_reason: str = ""
        self.stage4_skipped_reason: str = ""
        self.latest_final_message: str = ""
        self._activated_auto_triage: bool = False
        self._activated_auto_seed_register: bool = False
        self._activated_verifier_scaffold: bool = False
        self._activated_rubric_audit: bool = False
        self._activated_total_reconciliation: bool = False
        self._rubric_coverage_pct: float | None = None
        self._light_deliverables: list[dict[str, Any]] = []
        self._is_light_mcp: bool = False
        self._checkpoint_a_obj: float | None = None
        self._checkpoint_b_obj: float | None = None
        self._duality_gap: float | None = None
        self._rmi: float | None = None
        self._opt_verified: bool = False
        self._last_opt_cert: dict[str, Any] | None = None
        self._normative_index: dict[str, Any] | None = None
        self._coverage_pct: float | None = None
        self._compliance_hard_pass_rate: float | None = None
        self._param_ledger_gaps: list[str] = []
        self._prose_numeric_gaps: list[str] = []
        self._mined_clauses_executed: bool = False
        self._verifier_passed: bool | None = None
        self._verifier_mutation_killed: bool | None = None
        self._sheet_row_agreement: float | None = None
        self._audit_payload_bytes: int | None = None
        self._clause_cards_triaged_pct: float | None = None
        self._active_hard_count: int = 0
        self._active_soft_count: int = 0
        self._superseded_count: int = 0
        self._activated_optimizer: bool = False
        self._receipt_mismatch_warnings: list[str] = []
        self._abort_verdict: str | None = None
        self._abort_reason: str | None = None
        self.clock = TaskClock(agent_timeout_sec=self.agent_timeout_sec, start_monotonic=self.start_time)
        self._budget_branches: int = int(os.environ.get('BUDGET_BRANCHES', '0') or '0')
        self._payload_diet_retries: int = 0
        self._mcp_mutations_verified: int = 0
        self._mcp_pending_mutations: set[str] = set()

    def _set_canonical_workdir(self, new_workdir: str) -> None:
        """Atomically update canonical_workdir across orchestrator + tools and invalidate cached prefix."""
        cand = (new_workdir or "").strip()
        if not cand:
            cand = self.session_workdir
        if cand == "/app" and self.session_workdir and self.session_workdir != "/app":
            cand = self.session_workdir
        self.canonical_workdir = os.path.normpath(cand)
        self.tools.set_workdir(self.canonical_workdir, self.session_workdir)
        self._cached_shared_prefix = None

    def _extract_deadline(self) -> tuple[float | None, float | None]:
        limits = getattr(self.session, "limits", None)
        timeout_sec: float | None = None
        if isinstance(limits, dict):
            raw = limits.get("agent_timeout_sec") or limits.get("timeout_sec")
            if raw is not None:
                try:
                    timeout_sec = float(raw)
                except (TypeError, ValueError):
                    timeout_sec = None
        elif limits is not None:
            raw = getattr(limits, "agent_timeout_sec", None) or getattr(limits, "timeout_sec", None)
            if raw is not None:
                try:
                    timeout_sec = float(raw)
                except (TypeError, ValueError):
                    timeout_sec = None
        if timeout_sec is not None and timeout_sec > 0:
            return self.start_time + timeout_sec, timeout_sec
        return None, None

    def elapsed_sec(self) -> float:
        return max(0.0, time.monotonic() - self.start_time)

    def time_left_sec(self) -> float | None:
        if self.deadline_mono is None:
            return None
        return max(0.0, self.deadline_mono - time.monotonic())

    def _past_checkpoint_a_deadline(self) -> bool:
        if self.anchors.checkpoint_a_deadline_sec is None:
            return False
        return self.elapsed_sec() >= self.anchors.checkpoint_a_deadline_sec

    def _past_optimize_cutoff(self) -> bool:
        if self.anchors.optimize_cutoff_sec is None:
            return False
        return self.elapsed_sec() >= self.anchors.optimize_cutoff_sec

    def _in_verify_buffer(self) -> bool:
        tl = self.time_left_sec()
        return tl is not None and tl <= (self.anchors.verify_buffer_sec + self.anchors.wrap_up_sec)

    def _should_wrap_up(self) -> bool:
        tl = self.time_left_sec()
        return tl is not None and tl <= self.anchors.wrap_up_sec

    def _safe_req_timeout(self, wrap_up: bool = False) -> float:
        tl = self.time_left_sec()
        if tl is None:
            return 600.0
        reserve = 25.0 if wrap_up else self.anchors.wrap_up_sec
        return max(30.0, min(600.0, tl - reserve))

    async def _send_heartbeat(self, note: str) -> None:
        fn = getattr(self.session, "send_progress", None)
        if callable(fn):
            try:
                await fn(note)
            except Exception:
                pass

    async def _emit_usage_frame(self, resp: LLMResponse) -> None:
        """Emit Protocol v1 `usage` frame after every LLM call."""
        fn = getattr(self.session, "send_usage", None)
        if not callable(fn):
            return
        try:
            await fn(
                model=self.config.model,
                input_tokens=int(resp.prompt_tokens),
                output_tokens=int(resp.completion_tokens),
                cache_read_tokens=int(resp.cached_tokens),
            )
        except Exception:
            pass

    async def _run_pre_done_container_heal(self) -> dict[str, Any]:
        """v26 Container-Native Pre-Done Deterministic Heal.

        In production, `self.canonical_workdir` lives inside the task container (not the harness host),
        so `os.path.isdir(self.canonical_workdir)` is False on the host. This method runs LibreOffice
        recalculation (`-env:UserInstallation`), `calc_sheet.json` compilation, and `sheet_row_agreement`
        directly inside the task container via `self.io.exec_shell` when not on the local host.
        """
        result: dict[str, Any] = {
            "container_executed": False,
            "lo_recalculated": 0,
            "calc_sheet_compiled": False,
            "missing_required": [],
            "near_miss_files": [],
            "py_errors": [],
            "suspicious_stubs": [],
            "empty_tables": [],
            "deliverable_snippets": {},
        }
        if os.path.isdir(self.canonical_workdir):
            return result
        try:
            _req_paths = list(getattr(self.manifest, "required_deliverable_paths", None) or [])
            _task_low = str(getattr(self, "instruction", "") or "")[:4000].lower()
            script = (
                f"wd = {self.canonical_workdir!r}\n"
                f"req_paths = {_req_paths!r}\n"
                f"task_low = {_task_low!r}\n"
                f"stage_dir = {HARNESS_STAGE_DIR!r}\n"
                f"calc_p = {HARNESS_CALC_SHEET!r}\n"
                + r"""import csv, difflib, json, os, py_compile, re, shutil, subprocess, tempfile, xml.etree.ElementTree as ET, zipfile
res = {
    'container_executed': True, 'lo_recalculated': 0, 'calc_sheet_compiled': False,
    'missing_required': [], 'near_miss_files': [], 'py_errors': [],
    'suspicious_stubs': [], 'empty_tables': [], 'deliverable_snippets': {},
}
lo_bin = shutil.which('libreoffice') or shutil.which('soffice')
def _read_docx_text(fp, cap=14000):
    try:
        with zipfile.ZipFile(fp) as z:
            xml_b = z.read('word/document.xml')
        root_e = ET.fromstring(xml_b)
        parts = [el.text for el in root_e.iter() if el.tag.endswith('}t') and el.text]
        return ' '.join(parts)[:cap]
    except Exception:
        return ''
is_routing = bool(re.search(r'cable[_ ]tray|busway|chw[_ ]pipe|mep[_ ]routing|\brouting\b', task_low))
snips = {}
total_snip = 0
_bare_pat = r'(?:named|called|save\s+(?:it\s+)?as|return\s+(?:it\s+)?as|deliver\s+(?:it\s+)?as|export\s+(?:it\s+)?as|write\s+(?:it\s+)?to)\s+["\'`]?([a-z0-9._-]+\.(?:docx|pdf|xlsx|xlsm|csv|json|yaml|yml|md|txt|ifc|dxf|zip|pptx|html|xml))'
_known_bases = {os.path.basename(p).lower() for p in req_paths if p}
_sdirs = [d for d in (wd, '/filesystem', '/app/output', '/app/submission') if d and os.path.isdir(d)]
for _bm in re.findall(_bare_pat, task_low):
    _cand = os.path.basename(_bm)
    if not _cand or _cand in _known_bases:
        continue
    _found_exact = False
    for _d in _sdirs:
        try:
            if any(os.path.isfile(os.path.join(_d, _fn)) and _fn.lower() == _cand for _fn in os.listdir(_d)):
                _found_exact = True
                break
        except OSError:
            pass
    if not _found_exact:
        _rstem, _rext = os.path.splitext(_cand)
        for _d in _sdirs:
            try:
                for _fn in os.listdir(_d):
                    _fp = os.path.join(_d, _fn)
                    _fstem, _fext = os.path.splitext(_fn.lower())
                    if _fext == _rext and os.path.isfile(_fp):
                        _ratio = difflib.SequenceMatcher(None, _fstem, _rstem).ratio()
                        if 0.70 <= _ratio < 1.0:
                            res['near_miss_files'].append({'found': _fp, 'expected': os.path.join(_d, _cand), 'similarity': round(_ratio, 3)})
            except OSError:
                pass
    _known_bases.add(_cand)
for rp in req_paths:
    if not rp:
        continue
    if not os.path.isfile(rp) or os.path.getsize(rp) == 0:
        res['missing_required'].append(rp)
        rdir = os.path.dirname(rp) or wd
        rstem, rext = os.path.splitext(os.path.basename(rp).lower())
        if rext and os.path.isdir(rdir):
            for fn in os.listdir(rdir):
                fstem, fext = os.path.splitext(fn.lower())
                cand_fp = os.path.join(rdir, fn)
                if fext == rext and os.path.isfile(cand_fp) and fn != os.path.basename(rp):
                    ratio = difflib.SequenceMatcher(None, fstem, rstem).ratio()
                    if ratio >= 0.70:
                        res['near_miss_files'].append({'found': cand_fp, 'expected': rp, 'similarity': round(ratio, 3)})
seen_files = []
if os.path.isdir(wd):
    for dp, dns, fns in os.walk(wd):
        dns[:] = [d for d in dns if d not in ('.git', '__pycache__', '.venv', 'node_modules')]
        for fn in sorted(fns):
            seen_files.append(os.path.join(dp, fn))
            if len(seen_files) >= 120:
                break
        if len(seen_files) >= 120:
            break
for rp in req_paths:
    if rp and os.path.isfile(rp) and rp not in seen_files:
        seen_files.append(rp)
for fp in seen_files:
    fn = os.path.basename(fp)
    low = fp.lower()
    if lo_bin and low.endswith('.xlsx') and os.path.getsize(fp) > 0:
        prof = tempfile.mkdtemp(prefix='lo_prof_')
        outd = tempfile.mkdtemp(prefix='lo_out_')
        try:
            r = subprocess.run([lo_bin, '--headless', f'-env:UserInstallation=file://{prof}', '--convert-to', 'xlsx', '--outdir', outd, fp], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
            cand = os.path.join(outd, fn)
            if r.returncode == 0 and os.path.isfile(cand) and os.path.getsize(cand) > 0:
                shutil.copy2(cand, fp)
                res['lo_recalculated'] += 1
        except Exception:
            pass
        finally:
            shutil.rmtree(prof, ignore_errors=True)
            shutil.rmtree(outd, ignore_errors=True)
    if low.endswith('.py'):
        try:
            py_compile.compile(fp, doraise=True)
        except Exception as _pe:
            res['py_errors'].append(f'{fp}: {str(_pe)[:180]}')
        if is_routing and ('/output/' in low or '/submission/' in low or fp in req_paths):
            try:
                src = open(fp, encoding='utf-8', errors='replace').read(30000).lower()
                if 'ifcopenshell' in src and not re.search(r'carrier|pipe|flowsegment|duct|fitting|busway|cabletray|cable_tray|route_segment|polyline', src):
                    res['suspicious_stubs'].append(f'{fp}: creates IFC model with zero routed MEP/carrier/pipe/segment entities')
            except Exception:
                pass
    if low.endswith('.csv') and ('/output/' in low or '/submission/' in low or fp in req_paths):
        try:
            with open(fp, encoding='utf-8', errors='replace', newline='') as cf:
                n_rows = sum(1 for row in csv.reader(cf) if any(str(c).strip() for c in row))
            if n_rows <= 1:
                res['empty_tables'].append(f'{fp}: {n_rows} non-empty row(s)')
        except Exception:
            pass
    if total_snip < 60000 and (fp in req_paths or '/output/' in low or '/submission/' in low or low.endswith('.docx')):
        txt_s = ''
        if low.endswith('.docx'):
            txt_s = _read_docx_text(fp, 14000)
        elif low.endswith(('.md', '.txt', '.csv')):
            try:
                txt_s = open(fp, encoding='utf-8', errors='replace').read(8000)
            except Exception:
                txt_s = ''
        if txt_s:
            snips[fn] = txt_s
            total_snip += len(txt_s)
res['deliverable_snippets'] = snips
cm_p = os.path.join(stage_dir, 'check_matrix.json')
if os.path.isfile(cm_p) and not os.path.isfile(calc_p):
    try:
        cm = json.loads(open(cm_p, encoding='utf-8', errors='replace').read())
        rows = cm.get('checks') if isinstance(cm, dict) else (cm if isinstance(cm, list) else [])
        if rows:
            with open(calc_p, 'w', encoding='utf-8') as cf:
                json.dump({'standards': [], 'inputs': {}, 'assumptions': [], 'summary_metrics': {}, 'constraints': rows}, cf, indent=2)
            res['calc_sheet_compiled'] = True
    except Exception:
        pass
print(json.dumps(res))
"""
            )
            _sp = f"{HARNESS_SCRIPTS_DIR}/v26_predone_heal.py"
            await self.io.write_text(_sp, script)
            _exec_res = await self.io.exec(f"python3 {_sp}", timeout=90)
            rc, out = int(_exec_res.get("exit_code", 1)), str(_exec_res.get("stdout", ""))
            if rc == 0 and out.strip():
                for line in reversed(out.strip().splitlines()):
                    if line.strip().startswith("{"):
                        parsed = json.loads(line.strip())
                        if isinstance(parsed, dict):
                            result.update(parsed)
                            break
        except Exception:
            pass
        return result

    async def _run_zero_llm_floor(self, reason: str) -> str:
        """v26 Zero-LLM Deterministic Fallback Floor.

        Guarantees that transient API outages (429/503/413) never exit with 0 deliverables if
        Checkpoint A was snapshotted or files already exist on disk in the container.
        """
        restored = 0
        if getattr(self, "checkpoint_a_locked", False) and getattr(self, "checkpoint_a_dir", ""):
            try:
                _restore_cmd = (
                    f"if [ -d {self.checkpoint_a_dir!r} ]; then "
                    f"cp -a {self.checkpoint_a_dir!r}/. {self.canonical_workdir!r}/ 2>/dev/null || true; "
                    "echo RESTORED; fi"
                )
                _exec_res = await self.io.exec(_restore_cmd, timeout=30)
                rc, out = int(_exec_res.get("exit_code", 1)), str(_exec_res.get("stdout", ""))
                if rc == 0 and "RESTORED" in (out or ""):
                    restored = 1
            except Exception:
                pass
        try:
            audit_now = await run_deterministic_audit(
                self.io,
                self.graph,
                self.canonical_workdir,
                baseline_hashes=self.manifest.baseline_hashes,
                enforce_bijection=False,
                write_script_fn=self.tools.write_script_cached,
            )
            if audit_now and audit_now.created_or_modified_files:
                self.last_audit = audit_now
                dossier = self._build_rubric_dossier(audit_now)
                note = f"\n\n> Zero-LLM Fallback Floor active ({reason}; checkpoint_restored={bool(restored)})."
                final = dossier + note
                await self._update_checkpoint_message(final)
                return final
        except Exception:
            pass
        return ""

    async def _update_checkpoint_message(self, summary: str) -> None:
        """Keep `session.checkpoint_final_message` fresh for 10s cancel grace flush."""
        clipped = summary[: MAX_FINAL_MESSAGE_BYTES - 4096]
        _auth_tots = extract_authoritative_totals(
            opt_metrics={
                "checkpoint_b_obj": self._checkpoint_b_obj,
                "checkpoint_a_obj": self._checkpoint_a_obj,
            }
        )
        if _auth_tots and clipped:
            _rec = reconcile_prose_cost_totals(clipped, _auth_tots)
            if _rec.get("reconciled_count", 0) > 0:
                clipped = str(_rec["text"])
                self._activated_total_reconciliation = True
        self.latest_final_message = clipped
        if hasattr(self.session, "final_message"):
            self.session.final_message = clipped
        if hasattr(self.session, "checkpoint_final_message"):
            self.session.checkpoint_final_message = clipped

    async def _ingest_optimization_metrics(self, stage: str = "b") -> bool:
        """Read opt_metrics.json / opt_telemetry.json / calc_sheet.json with Anti-Goodhart provenance validation."""
        stop_flag = False
        candidates = (
            f"{HARNESS_STAGE_DIR}/opt_metrics.json",
            f"{HARNESS_STAGE_DIR}/opt_telemetry.json",
            HARNESS_CALC_SHEET,
        )
        for fp in candidates:
            try:
                raw = await self.io.read_bytes(fp)
                if not raw:
                    continue
                obj = json.loads(raw.decode("utf-8", errors="replace"))
                if not isinstance(obj, dict):
                    continue
                is_opt_file = fp.endswith("opt_metrics.json") or fp.endswith("opt_telemetry.json")
                if is_opt_file:
                    cert = validate_opt_metrics_certificate(obj, root_dir=getattr(self, "canonical_workdir", ""))
                    self._last_opt_cert = cert
                    self._opt_verified = bool(cert.get("opt_verified", False))
                    if cert.get("checkpoint_a_obj") is not None:
                        self._checkpoint_a_obj = float(cert["checkpoint_a_obj"])
                    if cert.get("checkpoint_b_obj") is not None:
                        self._checkpoint_b_obj = float(cert["checkpoint_b_obj"])
                    elif stage == "a" and obj.get("objective") is not None and self._checkpoint_a_obj is None:
                        self._checkpoint_a_obj = float(obj["objective"])
                    # Enforce provenance-gated duality_gap & rmi (strips unverified 0.0 / 1.0 to None!)
                    self._duality_gap = cert.get("duality_gap")
                    self._rmi = cert.get("rmi")
                    if self._opt_verified and obj.get("stop_optimizing") is True:
                        stop_flag = True
                else:
                    sm = obj.get("summary_metrics") if isinstance(obj.get("summary_metrics"), dict) else {}
                    for src in (sm, obj):
                        if src.get("checkpoint_a_obj") is not None and self._checkpoint_a_obj is None:
                            self._checkpoint_a_obj = float(src["checkpoint_a_obj"])
                        if src.get("checkpoint_b_obj") is not None and self._checkpoint_b_obj is None:
                            self._checkpoint_b_obj = float(src["checkpoint_b_obj"])
            except Exception:
                continue
        if (
            getattr(self, "_opt_verified", False)
            and self._duality_gap is not None
            and self._duality_gap < 0.01
            and (self._rmi is None or self._rmi >= 0.95)
        ):
            stop_flag = True
        return stop_flag

    async def _is_stage1_ready(self) -> bool:
        """Deterministic Stage-1 Readiness Gate: require contract + constraints + 100% normative-file coverage."""
        has_deliv = bool(getattr(self.graph, "deliverables", None)) or bool(
            getattr(self.manifest, "required_deliverable_paths", None)
        )
        has_constraints = bool(self.graph.active_nodes(hard_only=False)) if self.graph is not None else False
        has_baseline = bool(getattr(self.manifest, "baseline_hashes", None))

        bb: dict[str, Any] = {}
        try:
            raw = await self.io.read_bytes(HARNESS_BLACKBOARD)
            if raw:
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    bb = parsed
        except Exception:
            bb = {}

        # v23 Clause-Card Triage Coverage Gate (uses cached reader & skips RPC once auto-triaged >= 85%)
        triage_blocked = False
        if (getattr(self, "_clause_cards_triaged_pct", None) or 0.0) < 85.0:
            try:
                _tools_ref = getattr(self, "tools", None)
                if _tools_ref is not None and hasattr(_tools_ref, "read_bytes_cached"):
                    tr_raw = await _tools_ref.read_bytes_cached(f"{HARNESS_STAGE_DIR}/clause_triage.json")
                else:
                    tr_raw = await self.io.read_bytes(f"{HARNESS_STAGE_DIR}/clause_triage.json")
                if tr_raw:
                    tr_obj = json.loads(tr_raw.decode("utf-8", errors="replace"))
                    tr_cards = tr_obj.get("cards") if isinstance(tr_obj, dict) else (tr_obj if isinstance(tr_obj, list) else [])
                    if isinstance(tr_cards, list) and tr_cards:
                        triaged_n = sum(
                            1 for c in tr_cards
                            if isinstance(c, dict) and str(c.get("status") or "PENDING").strip().upper() != "PENDING"
                        )
                        pct_100 = round(100.0 * triaged_n / float(len(tr_cards)), 2)
                        self._clause_cards_triaged_pct = pct_100
                        if triaged_n > 0:
                            self._coverage_pct = round(triaged_n / float(len(tr_cards)), 4)
                        if pct_100 < 85.0:
                            triage_blocked = True
            except Exception:
                pass

        # v18 Coverage Gate: if corpus_miner found normative-hit files, block premature Stage-1 exit until audited
        norm_idx = getattr(self, '_normative_index', None)
        if isinstance(norm_idx, dict):
            norm_files = [
                str(f.get("rel_path") or "").strip()
                for f in (norm_idx.get("files") or [])
                if isinstance(f, dict) and int(f.get("normative_hit_count") or 0) > 0 and f.get("rel_path")
            ]
            if norm_files:
                audited_raw = list(bb.get("files_audited") or []) if isinstance(bb.get("files_audited"), list) else []
                _tools_obj = getattr(self, "tools", None)
                if _tools_obj is not None and hasattr(_tools_obj, "get_audited_files"):
                    audited_raw.extend(_tools_obj.get_audited_files())
                audited_norm = {
                    os.path.normpath(str(x).strip()).lower()
                    for x in audited_raw
                    if str(x).strip()
                }
                audited_bases = {os.path.basename(x) for x in audited_norm}
                covered = sum(
                    1 for nf in norm_files
                    if os.path.normpath(nf).lower() in audited_norm or os.path.basename(nf).lower() in audited_bases
                )
                norm_cov = round(covered / float(len(norm_files)), 4)
                triage_cov = (
                    round(min(1.0, float(getattr(self, "_clause_cards_triaged_pct", 0.0) or 0.0) / 100.0), 4)
                    if getattr(self, "_activated_auto_triage", False)
                    else 0.0
                )
                self._coverage_pct = max(norm_cov, triage_cov)
                if covered < len(norm_files) and triage_cov < 0.85:
                    return False

        if triage_blocked:
            return False
        if has_deliv and has_constraints and has_baseline:
            return True
        bb_deliv = bool(bb.get("deliverables")) or has_deliv
        bb_std = bool(bb.get("code_of_record") or bb.get("constraints") or bb.get("parameters")) or has_constraints
        return bool(bb_deliv and bb_std)

    async def _collect_fact_sheet(self, paths: list[str]) -> str:
        """Build <4KB deterministic Deliverable Fact Sheet inside container (or locally in unit tests)."""
        if not paths:
            return ""
        if all(os.path.isfile(p) for p in paths[:3]):
            return build_deliverable_fact_sheet(paths, max_chars=3800)
        probe = (
            "import csv, json, os, re, zipfile\n"
            f"paths = {list(paths[:25])!r}\n"
            "md_re = re.compile(r'```json\\s*\\n(.*?)```', re.I | re.S)\n"
            "out = ['=== DELIVERABLE FACT SHEET (DETERMINISTIC DISK SNAPSHOT) ===']\n"
            "for fp in sorted(paths):\n"
            "    if not os.path.isfile(fp): out.append(f'- MISSING: {fp}'); continue\n"
            "    sz = os.path.getsize(fp); ext = os.path.splitext(fp)[1].lower()\n"
            "    out.append(f'- {os.path.basename(fp)} ({sz} B, path={fp})')\n"
            "    try:\n"
            "        if ext == '.zip' and zipfile.is_zipfile(fp):\n"
            "            with zipfile.ZipFile(fp, 'r') as zf:\n"
            "                ms = [z for z in zf.infolist() if not z.is_dir() and not z.filename.startswith('__MACOSX/')]\n"
            "                out.append('  ZIP members: ' + ', '.join(f'{m.filename}({m.file_size}B)' for m in ms[:15]))\n"
            "        elif ext == '.csv':\n"
            "            rows = list(csv.reader(open(fp, encoding='utf-8', errors='replace', newline='')))\n"
            "            out.append(f'  CSV rows={max(0,len(rows)-1)} headers={rows[0][:12] if rows else []}')\n"
            "        elif ext in ('.xlsx', '.xlsm'):\n"
            "            import openpyxl; wb = openpyxl.load_workbook(fp, data_only=True, read_only=True)\n"
            "            out.append(f'  XLSX sheets={wb.sheetnames}'); wb.close()\n"
            "        elif ext == '.md':\n"
            "            t = open(fp, encoding='utf-8', errors='replace').read()\n"
            "            m = md_re.search(t)\n"
            "            if m:\n"
            "                try:\n"
            "                    o = json.loads(m.group(1))\n"
            "                    out.append(f'  MD fenced JSON: VALID keys={list(o.keys())[:12] if isinstance(o, dict) else type(o).__name__}')\n"
            "                except Exception as je: out.append(f'  MD fenced JSON: INVALID ({je})')\n"
            "    except Exception: pass\n"
            "print('\\n'.join(out)[:3800])\n"
        )
        try:
            res = await self.io.exec_cmd(f"python3 -c {shlex.quote(probe)}", timeout=20, cwd=self.canonical_workdir)
            return (res.get("stdout") or res.get("output") or "").strip()[:3800]
        except Exception:
            return ""

    def _build_shared_prefix(self) -> str:
        """Static byte-identical shared prefix across stages for prompt-cache reuse."""
        mcp_note = ""
        if self._cached_shared_prefix is not None:
            return self._cached_shared_prefix
        if self.mcp.endpoints:
            mcp_dir = build_mcp_first_directive(
                sorted(self.mcp.endpoints.keys()),
                sorted(self.mcp.catalog.keys()),
            )
            mcp_note = f"\n\n{mcp_dir}"
        if self.manifest.tier == TaskTier.LIGHT:
            prefix = (
                f"CANONICAL WORKING DIRECTORY: {self.canonical_workdir}\n"
                f"TASK INSTRUCTION:\n{self.instruction}\n\n"
                f"{self.manifest.render_compact()}"
                f"{mcp_note}\n"
                f"HARD RULE: Write the requested deliverable file(s) directly inside {self.canonical_workdir}."
            )
        else:
            prefix = (
                f"CANONICAL WORKING DIRECTORY: {self.canonical_workdir}\n"
                f"TASK INSTRUCTION:\n{self.instruction}\n\n"
                f"TURN-0 PRE-FLIGHT BRIEFING:\n{self.manifest.render_compact()}"
                f"{mcp_note}\n\n"
                f"SHARED BLACKBOARD PATH: {HARNESS_BLACKBOARD}\n"
                f"SSOT CALCULATION SHEET PATH: {HARNESS_CALC_SHEET}\n"
                f"HARD RULE: Write ALL final deliverables directly into {self.canonical_workdir}. "
                f"Do NOT re-read raw input files that are already extracted under /tmp/ple_harness/extracted/."
            )
        self._cached_shared_prefix = prefix
        return prefix

    def _compact_if_needed(self, messages: list[dict[str, Any]], role: str) -> list[dict[str, Any]]:
        digest = self.graph.render_compact_digest()
        return compact_messages_preserving_signatures(
            messages=messages,
            context_limit_tokens=self.config.context_limit_tokens,
            role=role,
            digest_text=digest,
        )

    async def _run_turn0_preflight(self) -> None:
        """Turn-0 Zero-LLM Pre-Flight: fast 1-RPC path for trivial LIGHT tasks; bounded Phase-0A extraction for STANDARD/HEAVY."""
        has_mcp = bool(self.mcp.endpoints)
        is_light = is_fast_light_task(self.instruction, has_mcp=has_mcp, agent_timeout_sec=self.agent_timeout_sec)
        is_light_mcp = is_fast_light_mcp_task(self.instruction, has_mcp=has_mcp, agent_timeout_sec=self.agent_timeout_sec)
        if is_light or is_light_mcp:
            self.manifest = await run_light_preflight(
                self.io,
                self.canonical_workdir,
                self.instruction,
                has_mcp=has_mcp,
            )
            self._set_canonical_workdir(self.manifest.canonical_workdir)
            if self.manifest.tier == TaskTier.LIGHT:
                self._is_light_mcp = bool(has_mcp)
                return
        await self.tools.bootstrap_container_helpers()
        payload = {
            "workdir_hint": self.session_workdir or "",
            "instruction": self.instruction,
            "extract_budget_sec": 15.0,
        }
        args_file = f"{HARNESS_STAGE_DIR}/turn0_args.json"
        out_file = f"{HARNESS_STAGE_DIR}/turn0_manifest.json"
        await self.io.write_text(args_file, json.dumps(payload))
        cmd = f"python3 {HARNESS_SCRIPTS_DIR}/cartographer.py --args-file {args_file} --out-file {out_file}"
        res = await self.io.exec_cmd(cmd, timeout=90, cwd=self.canonical_workdir)

        async def _read_turn0_raw(exec_res: dict[str, Any]) -> str:
            if exec_res.get("returncode") != 0:
                return ""
            try:
                raw_b = await self.io.read_bytes(out_file)
                txt = raw_b.decode("utf-8", errors="replace").strip()
                if txt:
                    return txt
            except Exception:
                pass
            return (exec_res.get("stdout") or "").strip()

        raw_manifest = await _read_turn0_raw(res)
        if not raw_manifest:
            self.llm.telemetry.record_warning(
                "TURN0_RETRY",
                f"Turn-0 cartographer returned rc={res.get('returncode')}; retrying once with fresh args file.",
                {"stderr": str(res.get("stderr") or "")[:240]},
            )
            await self.tools.bootstrap_container_helpers()
            await self.io.write_text(args_file, json.dumps(payload))
            res = await self.io.exec_cmd(cmd, timeout=90, cwd=self.canonical_workdir)
            raw_manifest = await _read_turn0_raw(res)

        has_mcp = bool(self.mcp.endpoints)
        if res.get("returncode") == 0 and raw_manifest:
            self.manifest = parse_cartographer_output(
                raw_manifest,
                prompt=self.instruction,
                has_mcp=has_mcp,
                agent_timeout_sec=self.agent_timeout_sec,
                fallback_workdir=self.session_workdir,
            )
            self._set_canonical_workdir(self.manifest.canonical_workdir)
            self.tools.extracted_index = dict(self.manifest.extracted_index)
        else:
            from harness.recon import classify_archetype, classify_tier, classify_traits, detect_disciplines, extract_deliverable_paths
            self.llm.telemetry.record_warning(
                "TURN0_FALLBACK",
                f"Turn-0 cartographer failed after retry (rc={res.get('returncode')}); extracting deliverable contract locally.",
                {"stderr": str(res.get("stderr") or "")[:240]},
            )
            req_paths, c_dirs = extract_deliverable_paths(
                instruction=self.instruction,
                canonical_workdir=self.canonical_workdir,
                session_workdir=str(getattr(self.session, "workdir", "") or self.canonical_workdir),
            )
            discs = detect_disciplines(self.instruction, req_paths)
            arch, rec_wf = classify_archetype(prompt=self.instruction, file_paths=req_paths, has_mcp=has_mcp)
            traits = classify_traits(prompt=self.instruction, file_paths=req_paths, has_mcp=has_mcp)
            fb_tier = classify_tier(
                prompt=self.instruction,
                file_count=len(req_paths),
                has_mcp=has_mcp,
                disciplines=discs,
                file_paths=req_paths,
                agent_timeout_sec=self.agent_timeout_sec,
            )
            self.manifest = WorkspaceManifest(
                canonical_workdir=self.canonical_workdir,
                disciplines=discs,
                tier=fb_tier,
                archetype=arch,
                traits=traits,
                has_cad_bim=("CAD_BIM" in traits),
                is_quant_opt=("OPTIMIZATION" in traits),
                recommended_workflow=rec_wf,
                required_deliverable_paths=req_paths,
                contract_dirs=c_dirs,
                deliverable_contract={
                    "canonical_workdir": self.canonical_workdir,
                    "output_dirs": c_dirs,
                    "expected_paths": req_paths,
                },
            )

        expected_paths = (
            list(self.manifest.required_deliverable_paths)
            or list(self.manifest.deliverable_contract.get("expected_paths") or [])
        )
        self.tools.set_deliverable_contract(
            required_paths=expected_paths,
            contract_dirs=list(self.manifest.contract_dirs or [self.canonical_workdir]),
        )
        for rel_or_abs in expected_paths[:20]:
            full_path = (
                rel_or_abs
                if os.path.isabs(rel_or_abs)
                else os.path.join(self.canonical_workdir, rel_or_abs)
            )
            ext = os.path.splitext(full_path)[1].lstrip(".").lower() or "file"
            self.graph.register_deliverable(
                canonical_path=full_path,
                fmt=ext,
                required_columns_or_sheets=[],
            )

        initial_bb = {
            "canonical_workdir": self.canonical_workdir,
            "tier": self.manifest.tier.value,
            "disciplines": self.manifest.disciplines,
            "archetype": self.manifest.archetype,
            "traits": self.manifest.traits,
            "recommended_workflow": self.manifest.recommended_workflow,
            "expected_deliverables": expected_paths,
            "extracted_index": self.manifest.extracted_index,
            "stage": "turn0_complete",
        }
        await self.io.write_text(HARNESS_BLACKBOARD, json.dumps(initial_bb, indent=2))

    async def _run_corpus_miner_preflight(self) -> None:
        """v19 Phase-0B: Live-Wired Zero-LLM Corpus, Table-Schema & Param-Conflict Miner."""
        if self.manifest.tier == TaskTier.LIGHT:
            return
        script_path = f"{HARNESS_SCRIPTS_DIR}/mine_clauses.py"
        args_file = f"{HARNESS_STAGE_DIR}/mine_clauses_args.json"
        out_file = "/tmp/ple_harness/extracted/mined_clauses.json"
        corpus_dir = "/tmp/ple_harness/corpus"
        try:
            await self.io.exec_cmd(
                f"mkdir -p {HARNESS_SCRIPTS_DIR} {HARNESS_STAGE_DIR} /tmp/ple_harness/extracted {corpus_dir}",
                timeout=15,
            )
            await self.tools.write_script_cached(script_path, CORPUS_MINER_SCRIPT)
            await self.tools.write_script_cached(f'{HARNESS_SCRIPTS_DIR}/triage_cli.py', TRIAGE_CLI_SCRIPT)
            args_payload = {
                "root": self.canonical_workdir,
                "corpus_dir": corpus_dir,
                "out_file": out_file,
                "budget_sec": 30.0,
                "exclude_paths": list(self.manifest.required_deliverable_paths or []),
            }
            await self.io.write_text(args_file, json.dumps(args_payload, indent=2))
            cmd = f"python3 {shlex.quote(script_path)} --args-file {shlex.quote(args_file)}"

            last_err = ""
            for attempt in (1, 2):
                res = await self.io.exec_cmd(cmd, timeout=50, cwd=self.canonical_workdir)
                rc = int(res.get("returncode", -1))
                if rc == 0:
                    raw_b = await self.io.read_bytes(out_file)
                    if raw_b:
                        parsed = json.loads(raw_b.decode("utf-8", errors="replace"))
                        if isinstance(parsed, dict):
                            # v22 Table-Parity & Workdir-Descent Guard: if miner saw <=5 files and 0 tables,
                            # check if canonical_workdir failed to descend into a nested task-slug directory.
                            _mined_files = list(parsed.get("files") or [])
                            _mined_tables = list(parsed.get("input_tables") or [])
                            if attempt == 1 and len(_mined_tables) == 0 and len(_mined_files) <= 5:
                                _probe_code = (
                                    "import json, os\n"
                                    f"base = {self.canonical_workdir!r}\n"
                                    "ign = {'output','outputs','artifacts','artifact','tmp','temp','logs','log','lost+found','__pycache__','node_modules','.git','.venv','venv'}\n"
                                    "markers = {'task.md','readme.md','project','inputs','data','criteria','specs','vendor','schedules'}\n"
                                    "cand = ''\n"
                                    "if os.path.isdir(base):\n"
                                    "    for e in sorted(os.listdir(base)):\n"
                                    "        p = os.path.join(base, e)\n"
                                    "        if not e.startswith('.') and os.path.isdir(p) and e.lower() not in ign:\n"
                                    "            sub = {x.lower() for x in os.listdir(p) if not x.startswith('.')}\n"
                                    "            if sub & markers:\n"
                                    "                cand = os.path.normpath(p); break\n"
                                    "print(json.dumps({'descended': cand}))\n"
                                )
                                _pr = await self.io.exec_cmd(f"python3 -c {shlex.quote(_probe_code)}", timeout=15, cwd=self.canonical_workdir)
                                _po = _safe_parse_json_stdout(_pr.get("output") or _pr.get("stdout") or "")
                                _desc = str(_po.get("descended") or "").strip() if isinstance(_po, dict) else ""
                                if _desc and os.path.normpath(_desc) != os.path.normpath(self.canonical_workdir):
                                    self._set_canonical_workdir(_desc)
                                    args_payload["root"] = self.canonical_workdir
                                    await self.io.write_text(args_file, json.dumps(args_payload, indent=2))
                                    await self.io.log(f"[TURN0_WORKDIR_DESCENT_RETRY] Descended to {self.canonical_workdir}; retrying corpus miner.")
                                    continue
                            self._normative_index = parsed
                            self._mined_clauses_executed = True
                            cards = parsed.get("clause_cards") or []
                            if cards:
                                # v23 Deterministic Auto-Triage (100% triaged at Turn-0B; 0 PENDING)
                                normalized_cards = [
                                    {
                                        "card_id": c.get("card_id"),
                                        "tier": c.get("tier", 2),
                                        "file": (c.get("source_files") or [""])[0] if isinstance(c.get("source_files"), list) else str(c.get("file") or ""),
                                        "source_files": c.get("source_files") or [],
                                        "locators": c.get("locators") or [],
                                        "clause_text": c.get("summary_text") or c.get("clause_text") or "",
                                        "summary_text": c.get("summary_text") or "",
                                        "numeric_limit_or_rule": c.get("numeric_limit_or_rule") or "",
                                    }
                                    for c in cards
                                ]
                                triage_doc = auto_triage_clause_cards(normalized_cards, parsed.get("param_conflicts") or [])
                                await self.io.write_text(
                                    f"{HARNESS_STAGE_DIR}/clause_triage.json",
                                    json.dumps(triage_doc, indent=2),
                                )
                                summary_md = render_clause_triage_summary(triage_doc, max_bytes=5500)
                                await self.io.write_text(
                                    f"{HARNESS_STAGE_DIR}/clause_triage_summary.md",
                                    summary_md,
                                )
                                self._clause_cards_triaged_pct = float(triage_doc.get("triaged_pct", 100.0))
                                self._coverage_pct = round(min(1.0, self._clause_cards_triaged_pct / 100.0), 4)
                                self._active_hard_count = int(triage_doc.get("active_hard_count", 0) or 0)
                                self._active_soft_count = int(triage_doc.get("active_soft_count", 0) or 0)
                                self._superseded_count = int(triage_doc.get("superseded_count", 0) or 0)
                                self._activated_auto_triage = True
                                await ensure_ple_eng_package_shim(self.io)

                                # Append-only Auto-Seeded Compliance Register (never overwrites agent-authored register)
                                applied_rows = [
                                    {
                                        "id": c.get("card_id") or f"R{i:03d}",
                                        "source": c.get("file") or "",
                                        "locator": (c.get("locators") or [""])[0] if isinstance(c.get("locators"), list) else "",
                                        "requirement": str(c.get("clause_text") or "")[:240],
                                        "tier": c.get("tier", 1),
                                        "severity": c.get("severity", "HARD"),
                                        "status": str(c.get("status") or "ACTIVE_HARD").upper(),
                                    }
                                    for i, c in enumerate(triage_doc.get("cards") or [], 1)
                                    if str(c.get("status", "")).upper() in ("ACTIVE_HARD", "ACTIVE_SOFT", "APPLIED")
                                ]
                                if applied_rows:
                                    await self.io.write_text(
                                        f"{HARNESS_STAGE_DIR}/auto_seeded_register.json",
                                        json.dumps({"version": "v23", "count": len(applied_rows), "rows": applied_rows}, indent=2),
                                    )
                                    self._activated_auto_seed_register = True

                            # Auto-deploy verify_independent_template.py (and verify_independent.py skeleton if absent)
                            try:
                                tmpl_path = f"{HARNESS_SCRIPTS_DIR}/verify_independent_template.py"
                                await self.io.write_text(tmpl_path, VERIFY_INDEPENDENT_SCAFFOLD)
                                v_path = f"{HARNESS_SCRIPTS_DIR}/verify_independent.py"
                                existing_v = b""
                                try:
                                    existing_v = await self.io.read_bytes(v_path)
                                except Exception:
                                    existing_v = b""
                                if not existing_v or not existing_v.strip():
                                    await self.io.write_text(v_path, VERIFY_INDEPENDENT_SCAFFOLD)
                                self._activated_verifier_scaffold = True
                            except Exception:
                                pass
                            await self.io.log(
                                f"[TURN0_CORPUS_MINER] attempt={attempt} "
                                f"files={parsed.get('total_input_files', 0)} "
                                f"hard_candidates={parsed.get('total_hard_candidates', 0)} "
                                f"cards={len(cards)} "
                                f"tables={len(parsed.get('input_tables') or [])} "
                                f"param_conflicts={len(parsed.get('param_conflicts') or [])}"
                            )
                            return
                last_err = (res.get("stderr") or res.get("stdout") or f"exit_code={rc}")[:300]
            await self.io.log(f"[MINER_ERROR] mine_clauses.py failed after 2 attempts: {last_err}")
        except Exception as exc:
            await self.io.log(f"[MINER_ERROR] mine_clauses.py exception: {type(exc).__name__}: {exc}")

    def _build_uncovered_clause_escalation(self) -> str:
        """Build a compact Stage-2 escalation banner if any mined normative-hit files were not yet audited."""
        norm_idx = getattr(self, "_normative_index", None)
        if not isinstance(norm_idx, dict):
            return ""
        norm_files = [
            f for f in (norm_idx.get("files") or [])
            if isinstance(f, dict) and int(f.get("normative_hit_count") or 0) > 0 and f.get("rel_path")
        ]
        if not norm_files:
            return ""
        _tools_obj = getattr(self, "tools", None)
        audited_raw = list(_tools_obj.get_audited_files()) if (_tools_obj is not None and hasattr(_tools_obj, "get_audited_files")) else []
        audited_norm = {os.path.normpath(str(x).strip()).lower() for x in audited_raw if str(x).strip()}
        audited_bases = {os.path.basename(x) for x in audited_norm}
        uncovered = [
            f for f in norm_files
            if os.path.normpath(str(f["rel_path"])).lower() not in audited_norm
            and os.path.basename(str(f["rel_path"])).lower() not in audited_bases
        ]
        if not uncovered:
            return ""
        lines = [
            "UNCOVERED NORMATIVE FILES ESCALATION (read these before finalizing solver parameters):"
        ]
        for f in uncovered[:10]:
            lines.append(
                f"  - {f['rel_path']} (override={f.get('is_override_candidate')}, hits={f.get('normative_hit_count')})"
            )
        return "\n".join(lines) + "\n\n"

    async def _run_independent_verifier_gate(self) -> bool:
        """Check execution receipts for a clean exit_code=0 verification script; run verify_independent.py if present."""
        _tools_obj = getattr(self, "tools", None)
        rcpts = list(getattr(_tools_obj, "execution_receipts", []) or [])
        passed = any(
            int(r.get("exit_code", 1) if r.get("exit_code") is not None else 1) == 0
            and any(k in str(r.get("script") or r.get("cmd") or "").lower() for k in ("verify", "check", "audit"))
            for r in rcpts
            if isinstance(r, dict)
        )
        if passed:
            self._verifier_passed = True
            return True
        # Check if an independent verifier script was written to /tmp/ple_harness/scripts/verify_independent.py
        vpath = f"{HARNESS_SCRIPTS_DIR}/verify_independent.py"
        try:
            raw = await self.io.read_bytes(vpath)
            if raw and len(raw.strip()) > 0:
                src_txt = raw.decode("utf-8", errors="replace")
                sub_errs = audit_independent_verifier_substance(src_txt)
                if sub_errs:
                    self._verifier_passed = False
                    self._verifier_mutation_killed = False
                    await self.io.log(f"[VERIFIER_SUBSTANCE_FAIL] {sub_errs[0]}")
                    return False
                res = await self.io.exec_cmd(
                    f"PLE_VERIFY_ROOT={shlex.quote(self.canonical_workdir)} python3 {shlex.quote(vpath)} --root {shlex.quote(self.canonical_workdir)}",
                    timeout=60,
                    cwd=self.canonical_workdir,
                )
                rc = int(res.get("returncode", -1))
                _tools_obj = getattr(self, "tools", None)
                if _tools_obj is not None and hasattr(_tools_obj, "_record_exec_receipt"):
                    _tools_obj._record_exec_receipt(vpath, rc, (res.get("stdout") or "")[:400], (res.get("stderr") or "")[:400])
                self._verifier_passed = (rc == 0)
                # Run local Canary Mutation Test if verifier file is locally accessible
                if self._verifier_passed and os.path.isfile(vpath) and os.path.isdir(self.canonical_workdir):
                    mres = run_verifier_mutation_test(vpath, self.canonical_workdir, timeout_sec=30)
                    self._verifier_mutation_killed = bool(mres.get("verifier_mutation_killed", False))
                    if not self._verifier_mutation_killed:
                        self._verifier_passed = False
                        await self.io.log(f"[VERIFIER_MUTATION_SURVIVED] {mres.get('errors')}")
                return bool(self._verifier_passed)
        except Exception:
            pass
        self._verifier_passed = False
        self._verifier_mutation_killed = False
        return False

    async def _snapshot_checkpoint_a(self, created_files: list[str]) -> None:
        """Copy all Checkpoint A deliverables into `/tmp/ple_harness/checkpoints/A/` for atomic rollback."""
        await self.io.exec_cmd(f"rm -rf {self.checkpoint_a_dir} && mkdir -p {self.checkpoint_a_dir}", timeout=30)
        for path in created_files:
            rel = (
                os.path.relpath(path, self.canonical_workdir)
                if os.path.isabs(path) and path.startswith(self.canonical_workdir)
                else os.path.basename(path)
            )
            dst = os.path.join(self.checkpoint_a_dir, rel)
            dst_dir = os.path.dirname(dst)
            await self.io.exec_cmd(
                f"mkdir -p {json.dumps(dst_dir)} && cp -f {json.dumps(path)} {json.dumps(dst)}",
                timeout=30,
            )
        self.checkpoint_a_locked = True

    def _stage_reasoning_effort(self, role: str, effort_mode: str | None = None) -> str | None:
        """v24 Pareto Phase-Adaptive Reasoning Scheduler obeying docs/models.md per-model caps."""
        mode = (effort_mode or os.environ.get("HARNESS_EFFORT_MODE") or os.environ.get("PLE_EFFORT_MODE") or os.environ.get("PARETO_EFFORT_MODE") or PARETO_EFFORT_MODE or "pareto").strip().lower()
        if mode == "peak":
            return None
        ml = self.config.model.lower()
        is_heavy = self.manifest.tier in (TaskTier.HEAVY, TaskTier.MCP_WORLD)
        is_mech = role in ("miner", "cartographer", "pack", "zip_sync", "format")
        if mode == "pareto" and is_mech:
            if "helium" in ml:
                return "minimal"
            return "low"
        # Gemini 4 Neon / Hydrogen / Helium support xhigh (never thinkingBudget)
        if any(k in ml for k in ("neon", "hydrogen", "helium")):
            if role in ("miner", "cartographer"):
                return "high" if is_heavy else "medium"
            return "xhigh"
        # Claude Opus 5.5 / GLM-5.2 support max (never temperature/top_p/forced tool_choice)
        if any(k in ml for k in ("claude-opus", "opus-5", "glm-5")):
            if role in ("miner", "cartographer"):
                return "high" if is_heavy else "medium"
            return "max"
        # Gemini 4 Argon / Carbon / gpt-oss-120b / fallback: cap at high
        if role in ("miner", "cartographer", "heal"):
            return "high" if is_heavy else "medium"
        return "high"

    _ROLE_TO_PHASE: dict[str, str] = {
        "light_fast": "light_fast_path",
        "light_mcp_fast": "light_mcp_fast_path",
        "miner": "stage1_lock",
        "cartographer": "stage1_lock",
        "engineer": "stage2_baseline",
        "engineer_a": "stage2_baseline",
        "engineer_b": "stage3_optimize",
        "red_team": "stage4_redteam",
        "reviewer": "stage4_redteam",
        "visual_audit": "stage4_redteam",
        "heal": "heal",
    }

    async def _run_stage_loop(
        self,
        role: str,
        stage_prompt: str,
        max_turns: int,
        reasoning_effort: str | None = "high",
        enable_checkpoint_a_interrupt: bool = False,
        phase: str = "",
        narrow_materialize: bool = False,
    ) -> str:
        """Executes a bounded multi-turn agentic loop for one stage."""
        if max_turns <= 0:
            return ""
        system_prompt = build_role_directive(
            role=role,
            disciplines=self.manifest.disciplines,
            caps=self.config.capabilities,
            has_mcp=bool(self.mcp.endpoints),
            archetype=self.manifest.archetype,
            traits=self.manifest.traits,
        )
        shared_prefix = self._build_shared_prefix()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": shared_prefix},
            {"role": "user", "content": stage_prompt},
        ]
        tool_schemas = self.tools.get_tool_schemas(role=role, narrow_materialize=narrow_materialize)
        last_text = ""
        warn_turn = max(2, int(round(max_turns * 0.35)))
        interrupt_turn = max(warn_turn + 1, int(round(max_turns * 0.65)))
        materialization_warned = False
        consecutive_inspect_turns = 0
        inspect_cap_warned = False
        recent_exec_fail_sigs: list[str] = []

        for turn in range(1, max_turns + 1):
            if self._should_wrap_up():
                break
            _s1_min_turn = 1 if (getattr(self, "_activated_auto_triage", False) and (getattr(self, "_clause_cards_triaged_pct", 0.0) or 0.0) >= 85.0) else 2
            if role == "miner" and turn >= _s1_min_turn and await self._is_stage1_ready():
                await self.io.log(f"[STAGE1_FAST_EXIT] Blackboard & contract locked at turn {turn - 1}/{max_turns}; promoting to Stage 2.")
                break

            if (
                enable_checkpoint_a_interrupt
                and not materialization_warned
                and not self.emergency_interrupt_fired
                and turn == warn_turn
            ):
                quick_audit_35 = await run_deterministic_audit(
                    self.io,
                    self.graph,
                    self.canonical_workdir,
                    baseline_hashes=self.manifest.baseline_hashes,
                    enforce_bijection=False,
                    contract_dirs=self.manifest.contract_dirs or None,
                    required_paths=self.manifest.required_deliverable_paths or None,
                    write_script_fn=self.tools.write_script_cached,
                )
                if not quick_audit_35.created_or_modified_files:
                    materialization_warned = True
                    target_hint = self.manifest.required_deliverable_paths or [self.canonical_workdir]
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"MATERIALIZATION DIRECTIVE (35% budget, turn {turn}/{max_turns}): "
                                f"0 contracted deliverables exist on disk yet. On your VERY NEXT tool call, "
                                f"run ONE Python script to write schema-valid baseline deliverable file(s) "
                                f"directly to {target_hint} before doing any further file inspection."
                            ),
                        }
                    )

            if (
                enable_checkpoint_a_interrupt
                and not self.emergency_interrupt_fired
                and (turn >= interrupt_turn or self._past_checkpoint_a_deadline())
            ):
                quick_audit = await run_deterministic_audit(
                    self.io,
                    self.graph,
                    self.canonical_workdir,
                    baseline_hashes=self.manifest.baseline_hashes,
                    enforce_bijection=False,
                    contract_dirs=self.manifest.contract_dirs or None,
                    required_paths=self.manifest.required_deliverable_paths or None,
                    write_script_fn=self.tools.write_script_cached,
                )
                if not quick_audit.created_or_modified_files:
                    self.emergency_interrupt_fired = True
                    # v26 Tool-Immutable Contract: NEVER mutate/drop tool_schemas mid-conversation
                    # (preserves Gemini/Claude KV prefix cache and prevents tool_call_validation_failed).
                    target_hint = self.manifest.required_deliverable_paths or [self.canonical_workdir]
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "EMERGENCY DELIVERABLE SYNTHESIS INTERRUPT (65% budget — MATERIALIZE NOW): "
                                f"ZERO deliverables have been written to {target_hint} yet (turn {turn}/{max_turns}). "
                                "Stop read-only exploration immediately. Execute ONE Python script NOW "
                                f"that writes ALL required deliverable files directly to {target_hint} "
                                f"and {HARNESS_CALC_SHEET}. Checkpoint A on disk is mandatory."
                            ),
                        }
                    )

            messages = self._compact_if_needed(messages, role)
            eff_phase = phase or self._ROLE_TO_PHASE.get(role, role or "general")
            _est = estimate_request_tokens(messages, tool_schemas, model_name=self.config.model)
            if turn == 0 or _est["groq_8k_warning"]:
                await self.io.log(
                    f"[REQUEST_ESTIMATE] phase={eff_phase} turn={turn} "
                    f"total_bytes={_est['total_bytes']} est_tokens={_est['est_tokens']}"
                    + (" WARNING_GROQ_8K_TPM_EXCEEDED" if _est["groq_8k_warning"] else "")
                )
            resp = None
            for _diet_lvl in (0, 1, 2, 3):
                if _diet_lvl > 0:
                    messages = compact_messages_for_payload_diet(messages, level=_diet_lvl)
                    self._payload_diet_retries += 1
                    await self.io.log(
                        f"[PAYLOAD_DIET_RETRY] level={_diet_lvl} retry={self._payload_diet_retries} "
                        f"phase={eff_phase} turn={turn}"
                    )
                try:
                    resp = await self.llm.complete(
                        messages=messages,
                        tools=tool_schemas,
                        phase=eff_phase,
                        reasoning_effort=reasoning_effort,
                        timeout_sec=self._safe_req_timeout(wrap_up=False),
                        task_remaining_sec=self.clock.remaining_sec(),
                    )
                    break
                except PayloadTooLargeError:
                    if _diet_lvl >= 3:
                        raise
            assert resp is not None
            await self._emit_usage_frame(resp)
            if resp.content:
                last_text = resp.content

            assistant_msg: dict[str, Any] = {"role": "assistant", "content": resp.content or ""}
            if resp.raw_parts:
                assistant_msg["parts"] = resp.raw_parts
            if resp.tool_calls:
                tc_list = []
                for tc in resp.tool_calls:
                    item: dict[str, Any] = {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    }
                    if tc.extra_content:
                        item["extra_content"] = tc.extra_content
                    elif tc.thought_signature:
                        item["extra_content"] = {"google": {"thought_signature": tc.thought_signature}}
                    tc_list.append(item)
                assistant_msg["tool_calls"] = tc_list
            messages.append(assistant_msg)

            if not resp.tool_calls:
                break

            turn_had_write = False
            cd_heal_triggered = False
            repeat_fail_triggered = False
            for tc in resp.tool_calls:
                result_str = await self.tools.execute(tc.name, tc.arguments, role=role)
                if tc.name.startswith("mcp_") or "__" in tc.name:
                    _tn_low = tc.name.lower()
                    if any(k in _tn_low for k in ("create", "update", "delete", "post", "put", "patch", "set_", "write", "add_", "remove", "submit", "book", "cancel", "upload", "close", "journal", "comment", "assign", "save", "edit", "move", "send", "reply")):
                        self._mcp_pending_mutations.add(tc.name)
                    elif any(k in _tn_low for k in ("get", "list", "read", "fetch", "search", "query", "find", "show", "status", "check")):
                        if self._mcp_pending_mutations and "error" not in result_str[:200].lower():
                            self._mcp_mutations_verified += len(self._mcp_pending_mutations)
                            self._mcp_pending_mutations.clear()
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": result_str,
                    }
                )
                if tc.name in ("run_bash", "run_python_script", "run_readonly_python"):
                    r_low = result_str.lower()
                    if "cd:" in r_low and "no such file or directory" in r_low:
                        self._set_canonical_workdir(self.session_workdir)
                        cd_heal_triggered = True
                    is_fail = ('"returncode": 0' not in result_str and ('"returncode":' in result_str or '"error":' in result_str))
                    if is_fail:
                        sig = f"{tc.name}:{json.dumps(tc.arguments, sort_keys=True)[:180]}:{r_low[:160]}"
                        recent_exec_fail_sigs.append(sig)
                        if len(recent_exec_fail_sigs) >= 3 and len(set(recent_exec_fail_sigs[-3:])) == 1:
                            repeat_fail_triggered = True
                    else:
                        recent_exec_fail_sigs.clear()
                if tc.name == "write_file":
                    turn_had_write = True
                    _bulk_warn = check_bulk_inline_write(
                        str((tc.arguments or {}).get("path") or ""),
                        str((tc.arguments or {}).get("content") or ""),
                    )
                    if _bulk_warn:
                        messages.append({"role": "user", "content": _bulk_warn})
                elif tc.name == "run_python_script":
                    code_s = str((tc.arguments or {}).get("code") or "")
                    if any(tok in code_s for tok in ("to_excel", "to_csv", ".save(", "ZipFile", "output/", "submission/", "deliverables/", "write_text", "open(")):
                        if any(w in code_s for w in ("'w'", '"w"', "'wb'", '"wb"', "to_excel", "to_csv", ".save(", "ZipFile", "write_text")):
                            turn_had_write = True
                elif tc.name == "run_bash":
                    cmd_s = str((tc.arguments or {}).get("command") or "")
                    if any(tok in cmd_s for tok in (" > ", "cp ", "mv ", "zip ", "tar ")):
                        turn_had_write = True

            if cd_heal_triggered:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"SYSTEM AUTO-HEAL: Detected missing directory in shell `cd:`. "
                            f"Reset canonical_workdir back to `{self.canonical_workdir}`. "
                            f"Proceed directly in `{self.canonical_workdir}`."
                        ),
                    }
                )
            if repeat_fail_triggered:
                recent_exec_fail_sigs.clear()
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "EXEC CIRCUIT BREAKER: The exact same failing command ran 3 times consecutively. "
                            "Do NOT repeat that command. Inspect the error, change approach, or write a clean Python script."
                        ),
                    }
                )

            if role in ("engineer", "engineer_a", "engineer_b"):
                if turn_had_write:
                    consecutive_inspect_turns = 0
                else:
                    consecutive_inspect_turns += 1
                    if consecutive_inspect_turns >= 4 and not inspect_cap_warned:
                        inspect_cap_warned = True
                        target_hint = self.manifest.required_deliverable_paths or [self.canonical_workdir]
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"STAGE-2 INSPECTION CAP REACHED ({consecutive_inspect_turns} consecutive inspection turns "
                                    f"without writing a deliverable): STOP writing standalone inspection scripts. "
                                    f"On your VERY NEXT tool call, write and run ONE complete solver script that "
                                    f"materializes baseline deliverable file(s) directly to {target_hint} and {HARNESS_CALC_SHEET}."
                                ),
                            }
                        )

            if self.tools.pending_vision_images and self.config.capabilities.supports_vision:
                img_blocks: list[dict[str, Any]] = [
                    {"type": "text", "text": "Rendered visual inspection images from inspect_visual:"}
                ]
                for img in self.tools.pending_vision_images:
                    img_blocks.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{img.get('mime', 'image/png')};base64,{img['b64']}"},
                        }
                    )
                self.tools.pending_vision_images.clear()
                messages.append({"role": "user", "content": img_blocks})

            await self._send_heartbeat(f"[{role}] turn {turn}/{max_turns}")

        return last_text

    async def _run_pre_done_physical_deliverable_gate(self, audit: AuditReport | None) -> AuditReport | None:
        """U2 Pre-done Physical Deliverable Gate: Misplaced-File Auto-Rescue + Emergency Materialization Turn."""
        if self.manifest.archetype == "SIMPLE_IO":
            return audit
        if audit is not None and audit.created_or_modified_files:
            return audit

        req_paths = list(self.manifest.required_deliverable_paths or self.manifest.deliverable_contract.get("expected_paths") or [])
        c_dirs = list(self.manifest.contract_dirs or [self.canonical_workdir])

        if req_paths:
            try:
                rescued = await rescue_misplaced_deliverables(
                    io=self.io,
                    canonical_workdir=self.canonical_workdir,
                    session_workdir=self.session_workdir,
                    required_paths=req_paths,
                    initial_manifest=self.manifest.initial_file_manifest,
                )
                if rescued.get("rescued"):
                    await self.io.log(f"[PRE_DONE_RESCUE] Rescued misplaced deliverables: {rescued['rescued']}")
                    audit = await run_deterministic_audit(
                        self.io,
                        self.graph,
                        self.canonical_workdir,
                        baseline_hashes=self.manifest.baseline_hashes,
                        enforce_bijection=bool(self.graph.active_nodes(hard_only=True)),
                        contract_dirs=c_dirs,
                        required_paths=req_paths,
                        write_script_fn=self.tools.write_script_cached,
                    )
                    self.last_audit = audit
                    if audit.created_or_modified_files:
                        return audit
            except Exception:
                pass

        tl = self.time_left_sec()
        if (tl is None or tl > 45.0) and not self._should_wrap_up():
            target_hint = req_paths or [self.canonical_workdir]
            emerg_prompt = (
                f"CRITICAL PRE-DONE PHYSICAL DELIVERABLE GATE: Zero deliverable files exist at {target_hint}. "
                "Write and run ONE Python script RIGHT NOW generating every required deliverable file on disk "
                f"at its exact path in {target_hint} before finishing."
            )
            await self._run_stage_loop(
                role="heal",
                stage_prompt=emerg_prompt,
                max_turns=2,
                reasoning_effort=self._stage_reasoning_effort("heal"),
                enable_checkpoint_a_interrupt=False,
                phase="pre_done_emergency",
                narrow_materialize=True,
            )
            audit = await run_deterministic_audit(
                self.io,
                self.graph,
                self.canonical_workdir,
                baseline_hashes=self.manifest.baseline_hashes,
                enforce_bijection=bool(self.graph.active_nodes(hard_only=True)),
                contract_dirs=c_dirs if req_paths else None,
                required_paths=req_paths or None,
                write_script_fn=self.tools.write_script_cached,
            )
            self.last_audit = audit
        return audit


    def _build_tail_state_card(self, max_tokens: int = 350) -> str:
        """v27 compact tail-state card (<= ~350 tokens) for recency-grounded stage handoffs."""
        stage_lbl = str(getattr(getattr(self, "state_machine", None), "stage", "UNKNOWN"))
        audit = getattr(self, "last_audit", None)
        gaps = list(getattr(audit, "hard_gaps", []) or []) if audit is not None else []
        cov = getattr(self, "_coverage_pct", None)
        v_pass = getattr(self, "_verifier_passed", None)
        v_mut = getattr(self, "_verifier_mutation_killed", None)
        ca = getattr(self, "_checkpoint_a_obj", None)
        cb = getattr(self, "_checkpoint_b_obj", None)
        lines = [
            f"[TAIL_STATE_CARD stage={stage_lbl}]",
            f"hard_gaps={len(gaps)} top={gaps[:3]}",
            f"coverage_pct={cov} verifier_passed={v_pass} mutation_killed={v_mut}",
            f"obj_a={ca} obj_b={cb} opt_active={bool(getattr(self, '_activated_optimizer', False))}",
        ]
        text = "\n".join(lines)
        max_chars = max(120, int(max_tokens) * 4)
        return text[:max_chars]

    def _compute_final_verdict(self, audit: AuditReport | None) -> dict[str, Any]:
        created = audit.created_or_modified_files if audit else []
        hard_gaps = list(audit.hard_gaps) if audit else ["NO_AUDIT_RUN"]
        edition_conflicts = audit.edition_conflicts if audit else []
        unverified_cnt = len(audit.bijection_missing_ids) + len(audit.bijection_failed_ids) if audit else 0
        rt_verdict = _extract_redteam_verdict(self.stage_notes.get("stage4", ""))
        archive_ok = not any("ZIP" in g or "corrupt" in g.lower() for g in hard_gaps)
        prose_blob = "\n".join(filter(None, [self.stage_notes.get("stage2", ""), self.stage_notes.get("stage4", "")]))
        cb = getattr(self, "_checkpoint_b_obj", None)
        ca = getattr(self, "_checkpoint_a_obj", None)
        exp_total = cb if cb is not None else ca
        self._prose_numeric_gaps = audit_free_prose_numeric_totals(prose_blob, exp_total) if exp_total else []
        return compute_four_gate_verdict(
            hard_gaps=hard_gaps,
            edition_conflicts=edition_conflicts,
            unverified_constraints=unverified_cnt,
            redteam_verdict=rt_verdict,
            deliverables_count=len(created),
            archive_ok=archive_ok,
            coverage_pct=getattr(self, "_coverage_pct", None),
            compliance_hard_pass_rate=getattr(self, "_compliance_hard_pass_rate", None),
            param_ledger_gaps=getattr(self, "_param_ledger_gaps", None) or None,
            prose_numeric_gaps=getattr(self, "_prose_numeric_gaps", None) or None,
            opt_verified=getattr(self, "_opt_verified", None) if (ca is not None or cb is not None) else None,
            verifier_passed=getattr(self, "_verifier_passed", None),
            verifier_mutation_killed=getattr(self, "_verifier_mutation_killed", None),
        )

    def _build_rubric_dossier(self, audit: AuditReport | None) -> str:
        """Verdict-Lattice-locked engineering transmittal strictly under 1 MiB (`artifacts.md`)."""
        created = audit.created_or_modified_files if audit else []
        hard_gaps = audit.hard_gaps if audit else []
        hygiene = audit.hygiene_errors if audit else []
        edition_conflicts = audit.edition_conflicts if audit else []
        lattice = self._compute_final_verdict(audit)
        verdict = lattice["verdict"]
        can_claim_pass = lattice["can_claim_pass"]

        tel = self.llm.telemetry.to_summary_dict()
        cost_usd = estimate_cost_usd(
            self.config.model,
            tel.get("prompt_tokens", 0),
            tel.get("cached_tokens", 0),
            tel.get("completion_tokens", 0),
        )
        status_banner = "PASS (G=1)" if can_claim_pass else f"{verdict} — GAPS REMAINING ({', '.join(lattice['blocking_reasons'])})"
        lines = [
            f"# Engineering Transmittal (PLE-Singularity-APEX {HARNESS_VERSION})",
            f"- **Canonical Workdir:** `{self.canonical_workdir}`",
            f"- **Task Tier:** `{self.manifest.tier.value}` | **Disciplines:** `{self.manifest.disciplines}` | **Traits:** `{self.manifest.traits}`",
            f"- **Final Verdict (Deterministic Lattice):** `{status_banner}`",
            f"- **Deliverables Written ({len(created)}):**",
        ]
        for p in created[:50]:
            h = (audit.deliverable_hashes.get(p, "")[:12]) if audit else ""
            lines.append(f"  - `{p}`" + (f" (sha256:{h})" if h else ""))
        if not created:
            lines.append("  - *(None detected)*")
        if self._checkpoint_a_obj is not None or self._checkpoint_b_obj is not None or self._duality_gap is not None or self._rmi is not None:
            lines.append(
                f"- **Optimization Certificate:** `O_A={self._checkpoint_a_obj}` -> `O_B={self._checkpoint_b_obj}` | "
                f"`RMI={self._rmi}` | `duality_gap={self._duality_gap}`"
            )
        if hard_gaps:
            lines.append("- **Remaining Hard Gaps:**")
            for g in hard_gaps[:20]:
                lines.append(f"  - {g}")
        if edition_conflicts:
            lines.append("- **Code-of-Record Edition Conflicts:**")
            for ec in edition_conflicts[:10]:
                lines.append(f"  - {ec}")
        if hygiene:
            lines.append("- **Artifact Hygiene Notes:**")
            for h in hygiene[:10]:
                lines.append(f"  - {h}")
        if self.stage_notes.get("stage2"):
            s2_note = self.stage_notes["stage2"][:16_000]
            if not can_claim_pass:
                s2_note = sanitize_final_message_prose(s2_note, verdict)
                s2_note = _CELEBRATORY_PASS_RE.sub("generated (pending gap resolution)", s2_note)
                s2_note = re.sub(r"\bverified\s+successfully\b", "reviewed with open gaps", s2_note, flags=re.IGNORECASE)
            if not getattr(self, "_opt_verified", False):
                s2_note = re.sub(r"\bcertified\s+optimal\b", "unverified objective", s2_note, flags=re.IGNORECASE)
            lines.append("\n## Design & Verification Notes")
            lines.append(s2_note)
        if self.stage_notes.get("stage4"):
            s4_note = self.stage_notes["stage4"][:8_000]
            self._receipt_mismatch_warnings = verify_redteam_receipts(
                s4_note, getattr(getattr(self, "tools", None), "execution_receipts", [])
            )
            lines.append("\n## Independent Red-Team Review")
            if self._receipt_mismatch_warnings:
                for rw in self._receipt_mismatch_warnings:
                    lines.append(f"- **{rw}**")
            if not can_claim_pass:
                s4_note = sanitize_final_message_prose(s4_note, verdict)
                s4_note = _CELEBRATORY_PASS_RE.sub("reviewed (hard gaps remain)", s4_note)
                s4_note = re.sub(r"\bverified\s+successfully\b", "reviewed with open gaps", s4_note, flags=re.IGNORECASE)
                lines.append(f"*(Note: Deterministic Verdict Lattice = `{verdict}` supersedes any informal note below.)*")
            if not getattr(self, "_opt_verified", False):
                s4_note = re.sub(r"\bcertified\s+optimal\b", "unverified objective", s4_note, flags=re.IGNORECASE)
            lines.append(s4_note)
        lines.append(
            f"\n## Telemetry\n"
            f"- Calls: {tel.get('calls', 0)} | Prompt tokens: {tel.get('prompt_tokens', 0)} "
            f"(cached: {tel.get('cached_tokens', 0)}, hit rate: {tel.get('cache_hit_rate', 0.0):.1%}) "
            f"| Completion tokens: {tel.get('completion_tokens', 0)} | Est. cost: ${cost_usd:.4f}"
        )
        dossier = "\n".join(lines)
        encoded = dossier.encode("utf-8", errors="replace")
        if len(encoded) > MAX_FINAL_MESSAGE_BYTES - 1024:
            dossier = encoded[: MAX_FINAL_MESSAGE_BYTES - 1024].decode("utf-8", errors="ignore")
        return dossier

    async def solve(self, *args: Any, **kwargs: Any) -> str:
        """Backward-compatible entrypoint alias for `run()`."""
        return await self.run()

    async def run(self) -> str:
        """Main entrypoint executing Turn-0 Pre-Flight + 4-Stage Blackboard Pipeline."""
        try:
            self.mcp.register_from_session(self.session)
            if self.mcp.endpoints:
                await self.mcp.discover_all_tools()
                await self.io.log(f"[MCP_DISCOVERY] {json.dumps(self.mcp.discovery_log)}")
            await self._run_turn0_preflight()
            await self._run_corpus_miner_preflight()
            self._cached_shared_prefix = None

            if self.manifest.tier == TaskTier.LIGHT:
                is_mcp_fast = bool(self._is_light_mcp and self.mcp.endpoints)
                fast_role = "light_mcp_fast" if is_mcp_fast else "light_fast"
                fast_phase = "light_mcp_fast_path" if is_mcp_fast else "light_fast_path"
                if is_mcp_fast:
                    light_prompt = (
                        "Call the relevant discovered `mcp__*` tool(s) via Protocol v1 HTTP first, then write the "
                        f"exact requested deliverable file(s) inside `{self.canonical_workdir}` using `write_file`, "
                        "and respond with a concise 1-2 line confirmation naming the written file path(s)."
                    )
                else:
                    light_prompt = (
                        "Complete the task instruction directly using `write_file` (or `run_python_script` if needed) "
                        f"inside `{self.canonical_workdir}`, then respond with a concise 1-2 line confirmation."
                    )
                light_out = await self._run_stage_loop(
                    role=fast_role,
                    stage_prompt=light_prompt,
                    max_turns=6,
                    reasoning_effort="low",
                    enable_checkpoint_a_interrupt=False,
                    phase=fast_phase,
                )

                async def _scan_light_deliverables() -> list[dict[str, Any]]:
                    chk_code = (
                        "import hashlib, json, os\n"
                        f"wd = {self.canonical_workdir!r}\n"
                        f"base = {self.manifest.baseline_hashes!r}\n"
                        "changed = []\n"
                        "for fn in sorted(os.listdir(wd))[:100]:\n"
                        "    fp = os.path.join(wd, fn)\n"
                        "    if os.path.isfile(fp) and not os.path.islink(fp):\n"
                        "        with open(fp, 'rb') as fh:\n"
                        "            h = hashlib.sha256(fh.read()).hexdigest()\n"
                        "        if base.get(fp) != h:\n"
                        "            changed.append({'path': fp, 'bytes': os.path.getsize(fp)})\n"
                        "print(json.dumps({'changed': changed}))\n"
                    )
                    chk = await self.io.exec_cmd(f"python3 -c {shlex.quote(chk_code)}", timeout=20, cwd=self.canonical_workdir)
                    try:
                        raw_c = chk.get("output") or chk.get("stdout") or ""
                        parsed_c = _safe_parse_json_stdout(raw_c)
                        if isinstance(parsed_c, dict):
                            return list(parsed_c.get("changed") or [])
                    except Exception:
                        pass
                    return []

                changed_list = await _scan_light_deliverables()
                if not changed_list and not self._should_wrap_up():
                    light_out = await self._run_stage_loop(
                        role=fast_role,
                        stage_prompt=(
                            f"ZERO_DELIVERABLES_WRITTEN in `{self.canonical_workdir}`. "
                            "Write the requested deliverable file directly with `write_file` NOW."
                        ),
                        max_turns=3,
                        reasoning_effort="low",
                        phase=fast_phase,
                    )
                    changed_list = await _scan_light_deliverables()

                self._light_deliverables = list(changed_list)
                if changed_list:
                    files_str = ", ".join(f"{c['path']} ({c['bytes']} B)" for c in changed_list)
                else:
                    files_str = f"none detected in {self.canonical_workdir}"
                final_msg = f"{light_out.strip() or 'Completed.'}\nDeliverables: {files_str}"
                await self._update_checkpoint_message(final_msg)
                return final_msg

            budget = get_tier_budget(self.manifest.tier, self.time_left_sec())
            await self._update_checkpoint_message(
                f"Turn-0 pre-flight complete in {self.canonical_workdir} (tier={self.manifest.tier.value})."
            )

            # ── STAGE 1: Constraint & Deliverable Contract Lock ────────────────
            if budget.stage1_lock > 0 and not self._should_wrap_up():
                pq_note = ""
                if isinstance(self._normative_index, dict):
                    dossier_txt = format_turn0_corpus_dossier(self._normative_index, max_chars=7500)
                    cards_txt = format_clause_cards_index(self._normative_index, max_chars=8500)
                    conflicts_txt = format_param_conflicts_table(self._normative_index, max_chars=1800)
                    combined_dossier = "\n\n".join(x for x in (cards_txt, conflicts_txt, dossier_txt) if x)
                    if combined_dossier:
                        pq_note = "\n" + combined_dossier + "\n"
                    elif self._normative_index.get("priority_reading_queue"):
                        pq_items = self._normative_index["priority_reading_queue"][:15]
                        pq_lines = [
                            f"  - {it['rel_path']} (override={it.get('is_override_candidate')}, hits={it.get('normative_hit_count')})"
                            for it in pq_items
                        ]
                        pq_note = (
                            "\nPRIORITY READING QUEUE (audit 100% of normative-hit files, overrides FIRST, "
                            "and record every audited path in blackboard.json['files_audited']):\n"
                            + "\n".join(pq_lines)
                            + "\n"
                        )
                s1_prompt = (
                    "STAGE 1 (CONSTRAINT & DELIVERABLE CONTRACT LOCK):\n"
                    f"{pq_note}"
                    "1. Review the Turn-0 briefing and pre-extracted files under /tmp/ple_harness/extracted/.\n"
                    "2. Register ALL governing hard constraints via `register_constraint` and ALL required "
                    f"deliverable file paths inside `{self.canonical_workdir}` via `register_deliverable` "
                    "(using typed `required_sheets`, `required_columns`, `required_json_keys`, `archive_members`).\n"
                    f"3. Record governing `code_of_record` editions, extracted tables, and parameters into `{HARNESS_BLACKBOARD}` "
                    "using `update_blackboard` so Stage 2 never re-reads raw files.\n"
                    "4. Stop as soon as the contract and governing constraints are locked."
                )
                self.stage_notes["stage1"] = await self._run_stage_loop(
                    role="miner",
                    stage_prompt=s1_prompt,
                    max_turns=min(budget.stage1_lock, 12 if self.manifest.tier == TaskTier.HEAVY else 8),
                    reasoning_effort=self._stage_reasoning_effort("miner"),
                )

            # ── STAGE 2: Checkpoint A (Feasible Deliverables on Disk) ──────────
            if not self._should_wrap_up():
                contract_banner = build_deliverable_contract_banner(
                    canonical_workdir=self.canonical_workdir,
                    required_paths=self.manifest.required_deliverable_paths,
                    contract_dirs=self.manifest.contract_dirs,
                    template_schemas=self.manifest.template_schemas,
                )
                uncovered_note = self._build_uncovered_clause_escalation()
                s2_prompt = (
                    f"{contract_banner}\n\n"
                    f"{uncovered_note}"
                    "STAGE 2 (CHECKPOINT A — GUARANTEED FEASIBLE DELIVERABLES ON DISK):\n"
                    f"1. Read `{HARNESS_BLACKBOARD}` (do NOT re-read raw files already extracted).\n"
                    "2. Write and run a clean Python solver to compute a 100% hard-constraint-feasible (G=1) "
                    "engineering solution with full safety margins.\n"
                    f"3. Write ALL required final deliverables directly into `{self.canonical_workdir}` and "
                    f"save the SSOT calculation results + numeric/structural constraint proofs into `{HARNESS_CALC_SHEET}`.\n"
                    "4. Verify every created file exists, is non-empty, and has zero formula/schema errors."
                )
                self.stage_notes["stage2"] = await self._run_stage_loop(
                    role="engineer_a",
                    stage_prompt=s2_prompt,
                    max_turns=budget.stage2_checkpoint_a,
                    reasoning_effort=self._stage_reasoning_effort("engineer_a"),
                    enable_checkpoint_a_interrupt=True,
                )

            audit_a = await run_deterministic_audit(
                self.io,
                self.graph,
                self.canonical_workdir,
                baseline_hashes=self.manifest.baseline_hashes,
                enforce_bijection=bool(self.graph.active_nodes(hard_only=True)),
                write_script_fn=self.tools.write_script_cached,
            )
            self.last_audit = audit_a

            heal_attempt = 0
            while not audit_a.created_or_modified_files and heal_attempt < self.MAX_HEAL_CYCLES and not self._should_wrap_up():
                heal_attempt += 1
                emergency_prompt = (
                    f"CRITICAL HARD-GATE FAILURE (Attempt {heal_attempt}/{self.MAX_HEAL_CYCLES}): "
                    f"ZERO deliverable files were created or modified in `{self.canonical_workdir}`!\n"
                    f"Audit gaps: {audit_a.hard_gaps[:10]}\n"
                    f"You MUST write the required deliverable files directly to `{self.canonical_workdir}` RIGHT NOW "
                    f"using `run_python_script` or `write_file`. Do NOT stop until the files are verified on disk."
                )
                self.stage_notes["stage2"] = await self._run_stage_loop(
                    role="heal",
                    stage_prompt=emergency_prompt,
                    max_turns=max(6, budget.heal_per_cycle),
                    reasoning_effort=self._stage_reasoning_effort("heal"),
                    enable_checkpoint_a_interrupt=False,
                )
                audit_a = await run_deterministic_audit(
                    self.io,
                    self.graph,
                    self.canonical_workdir,
                    baseline_hashes=self.manifest.baseline_hashes,
                    enforce_bijection=bool(self.graph.active_nodes(hard_only=True)),
                    write_script_fn=self.tools.write_script_cached,
                )
                self.last_audit = audit_a

            if audit_a.created_or_modified_files:
                self.gatekeeper.best_hard_gaps = len(audit_a.hard_gaps)
                self.gatekeeper.best_deliverable_hashes = dict(audit_a.deliverable_hashes)
                self.gatekeeper.last_audit = audit_a
                await self._snapshot_checkpoint_a(audit_a.created_or_modified_files)
                await self._ingest_optimization_metrics(stage="a")
                await self._update_checkpoint_message(self._build_rubric_dossier(audit_a))
            else:
                rescued_audit = await self._run_pre_done_physical_deliverable_gate(audit_a)
                if rescued_audit is not None and rescued_audit.created_or_modified_files:
                    audit_a = rescued_audit
                    self.last_audit = audit_a
                    self.gatekeeper.best_hard_gaps = len(audit_a.hard_gaps)
                    self.gatekeeper.best_deliverable_hashes = dict(audit_a.deliverable_hashes)
                    self.gatekeeper.last_audit = audit_a
                    await self._snapshot_checkpoint_a(audit_a.created_or_modified_files)
                    await self._ingest_optimization_metrics(stage="a")
                    await self._update_checkpoint_message(self._build_rubric_dossier(audit_a))
                else:
                    self.stage3_skipped_reason = "BLOCKED: Zero deliverables written in Stage 2 (Checkpoint A missing)."
                    self.stage4_skipped_reason = "BLOCKED: Cold Red-Team cannot run when zero deliverables exist on disk."
                    final_msg = self._build_rubric_dossier(rescued_audit or audit_a)
                    await self._update_checkpoint_message(final_msg)
                    return final_msg

            # ── STAGE 3: Checkpoint B (Mathematical Optimization + Atomic Rollback) ─
            _certified_stop = await self._ingest_optimization_metrics(stage="a")
            if _certified_stop:
                self.stage3_skipped_reason = (
                    f"U4 certified early stop (duality_gap={self._duality_gap}, rmi={self._rmi})"
                )

            _allow_opt = self.manifest.is_quant_opt or self.manifest.archetype in ("QUANT_OPTIMIZATION", "SIM_CAD_BIM")
            if (
                _allow_opt
                and not _certified_stop
                and budget.stage3_optimize_b > 0
                and self.checkpoint_a_locked
                and not self._past_optimize_cutoff()
                and not self._in_verify_buffer()
                and not self._should_wrap_up()
            ):
                self._activated_optimizer = True
                s3_prompt = (
                    "STAGE 3 (CHECKPOINT B — MATHEMATICAL OPTIMIZATION WITH ATOMIC ROLLBACK):\n"
                    f"Checkpoint A is safely snapshotted in `{self.checkpoint_a_dir}`.\n"
                    "1. Improve the quantitative objective O' (e.g., minimize total cost/mass/loss or maximize "
                    "efficiency/margin) using exact discrete/LP/MILP/SciPy optimization while preserving G=1.\n"
                    f"2. Write `{HARNESS_STAGE_DIR}/opt_metrics.json` with "
                    "`{\"checkpoint_a_obj\": ..., \"checkpoint_b_obj\": ..., \"duality_gap\": ..., \"rmi\": ..., \"stop_optimizing\": ...}`.\n"
                    f"3. Update deliverables in `{self.canonical_workdir}` and `{HARNESS_CALC_SHEET}`.\n"
                    "4. If optimization cannot strictly improve O' while maintaining G=1, keep Checkpoint A intact."
                )
                self.stage_notes["stage3"] = await self._run_stage_loop(
                    role="engineer_b",
                    stage_prompt=s3_prompt,
                    max_turns=budget.stage3_optimize_b,
                    reasoning_effort=self._stage_reasoning_effort("engineer_b"),
                )
                await self._ingest_optimization_metrics(stage="b")
                audit_b = await evaluate_and_commit_checkpoint_b(
                    io=self.io,
                    graph=self.graph,
                    gatekeeper=self.gatekeeper,
                    canonical_workdir=self.canonical_workdir,
                    checkpoint_a_dir=self.checkpoint_a_dir,
                    deliverable_paths=list(audit_a.created_or_modified_files),
                    baseline_hashes=self.manifest.baseline_hashes,
                    objective_a=self._checkpoint_a_obj,
                    objective_b=self._checkpoint_b_obj,
                    write_script_fn=self.tools.write_script_cached,
                )
                self.last_audit = audit_b if audit_b.promoted else audit_a
                await self._update_checkpoint_message(self._build_rubric_dossier(self.last_audit))
            else:
                if not self.stage3_skipped_reason:
                    self.stage3_skipped_reason = "Skipped due to tier budget or wall-clock optimize cutoff."

            # ── STAGE 4: Cold Red-Team & Stagnation-Guarded Heal ───────────────
            if (
                budget.stage4_red_team > 0
                and self.last_audit is not None
                and len(self.last_audit.created_or_modified_files) > 0
                and not self._should_wrap_up()
            ):
                fact_sheet = await self._collect_fact_sheet(self.last_audit.created_or_modified_files)
                rt_digest = build_evidence_bound_redteam_digest(
                    self.last_audit,
                    opt_cert=getattr(self, "_last_opt_cert", None),
                )
                s4_prompt = (
                    "STAGE 4 (EPISTEMICALLY DECOUPLED BLIND SPEC AUDITOR & BLACK-BOX GRADER — ZERO AUTHOR HISTORY):\n"
                    f"{rt_digest}\n\n"
                    f"{fact_sheet}\n\n"
                    "1. Use `run_readonly_python` to independently recompute governing equations, check units, "
                    "verify Excel formula values (no #REF!/#NAME?/#VALUE!/#DIV/0!), and verify cross-file SSOT agreement.\n"
                    "2. Report exact numeric discrepancies or hard-constraint violations if any exist. "
                    "Output crisp JSON `{\"verdict\": \"PASS\"|\"FAIL\", \"critical_defects\": [...], \"warnings\": [...]}`."
                )
                self.stage_notes["stage4"] = await self._run_stage_loop(
                    role="red_team",
                    stage_prompt=s4_prompt,
                    max_turns=min(5, budget.stage4_red_team),
                    reasoning_effort=self._stage_reasoning_effort("red_team"),
                )
                await self._run_independent_verifier_gate()
                if (
                    self._verifier_passed is not True
                    and self.manifest.tier in (TaskTier.HEAVY, TaskTier.STANDARD)
                    and not self._should_wrap_up()
                ):
                    _v_followup = (
                        f"MANDATORY INDEPENDENT VERIFIER MISSING OR FAILED: Write `{HARNESS_SCRIPTS_DIR}/verify_independent.py` "
                        "accepting `--root <dir>` (or `PLE_VERIFY_ROOT` env var) with zero imports from solver scripts. "
                        "Load the deliverables from `--root`, recompute governing physics/bounds numerically, exit 0 if valid "
                        "and non-zero on violations, and execute it now via `run_python_script`."
                    )
                    await self._run_stage_loop(
                        role="red_team",
                        stage_prompt=_v_followup,
                        max_turns=2,
                        reasoning_effort=self._stage_reasoning_effort("red_team"),
                    )
                    await self._run_independent_verifier_gate()

                # Stagnation-Guarded Targeted Repair Loop (max MAX_HEAL_CYCLES, breaks on identical gap hash)
                prev_gap_sig = ""
                consecutive_same_sig = 0
                for cycle in range(1, self.MAX_HEAL_CYCLES + 1):
                    if not self.last_audit or self.last_audit.passed or self._should_wrap_up():
                        break
                    _triaged = classify_audit_gaps(self.last_audit.hard_gaps)
                    if not _triaged['DESIGN_ERROR']:
                        await self.io.log('[HEAL_TRIAGE] Only non-design contract notes remain; exiting heal cleanly.')
                        break
                    cur_sig = _gap_signature(self.last_audit.hard_gaps)
                    pivot_note = ""
                    if cur_sig == prev_gap_sig:
                        consecutive_same_sig += 1
                        if consecutive_same_sig >= 2:
                            await self.io.log(f"[HEAL_STAGNATION_BREAKER] Identical hard_gaps signature ({cur_sig}) repeated; exiting heal cleanly.")
                            break
                        pivot_note = (
                            "\nROOT-CAUSE PIVOT DIRECTIVE: The exact same hard gaps persisted after the previous heal cycle. "
                            "Do NOT repeat the previous edit; inspect the exact failing schema/proof/file and fix the root cause in ONE script.\n"
                        )
                    else:
                        prev_gap_sig = cur_sig
                        consecutive_same_sig = 0

                    heal_prompt = (
                        f"TARGETED REPAIR CYCLE {cycle}/{self.MAX_HEAL_CYCLES}:{pivot_note}\n"
                        f"Fix these exact remaining hard gaps in `{self.canonical_workdir}`:\n"
                        f"{json.dumps(self.last_audit.hard_gaps[:15], indent=2)}\n"
                        f"Reviewer findings:\n{self.stage_notes.get('stage4', '')[:2000]}"
                    )
                    await self._run_stage_loop(
                        role="heal",
                        stage_prompt=heal_prompt,
                        max_turns=max(2, min(self.MAX_HEAL_CALLS, budget.heal_per_cycle)),
                        reasoning_effort=self._stage_reasoning_effort("heal"),
                    )
                    self.last_audit = await run_deterministic_audit(
                        self.io,
                        self.graph,
                        self.canonical_workdir,
                        baseline_hashes=self.manifest.baseline_hashes,
                        enforce_bijection=bool(self.graph.active_nodes(hard_only=True)),
                        write_script_fn=self.tools.write_script_cached,
                    )
                    await self._update_checkpoint_message(self._build_rubric_dossier(self.last_audit))

            # v28 Container-Native Pre-Done Audit + Targeted Single-Pass Repair Gate
            self._last_deliverable_snippets: dict[str, str] = {}
            self._tracker_claim_unverified: bool = False
            try:
                _pd_c = await self._run_pre_done_container_heal()
                _snips = dict(_pd_c.get("deliverable_snippets") or {})
                self._last_deliverable_snippets = _snips
                _repair_items: list[str] = []
                if _pd_c.get("missing_required"):
                    _repair_items.append(f"MISSING required deliverable path(s): {_pd_c['missing_required']}")
                if _pd_c.get("near_miss_files"):
                    _repair_items.append(f"NEAR-MISS filename(s) found instead of exact required path: {_pd_c['near_miss_files']}")
                if _pd_c.get("py_errors"):
                    _repair_items.append(f"Python syntax error(s): {_pd_c['py_errors'][:5]}")
                if _pd_c.get("suspicious_stubs"):
                    _repair_items.append(f"Incomplete routing/model stub(s): {_pd_c['suspicious_stubs'][:5]}")
                if _pd_c.get("empty_tables"):
                    _repair_items.append(f"Empty/header-only CSV table(s): {_pd_c['empty_tables'][:5]}")
                _instr_low = str(getattr(self, "instruction", "") or "").lower()
                _needs_tracker = any(k in _instr_low for k in ("case tracking", "openproject", "nextcloud", "document store", "correspondence folder", "close the case", "log any follow-up"))
                if _needs_tracker and int(getattr(self, "_mcp_mutations_verified", 0)) == 0:
                    self._tracker_claim_unverified = True
                    _repair_items.append(
                        "Tracker/document-store requirement detected, but 0 MCP mutations were verified via read-back. "
                        "Execute the required updates/uploads via MCP tools and perform a read-back check before claiming Closed/Logged."
                    )
                _pre_rb = run_unconditional_rubric_audit(
                    task_text=str(getattr(self, "instruction", "") or ""),
                    deliverable_texts=_snips,
                    final_message="",
                )
                if _pre_rb.get("activated"):
                    self._activated_rubric_audit = True
                    self._rubric_coverage_pct = float(_pre_rb.get("rubric_coverage_pct", 0.0))
                    if _pre_rb.get("missing_items") and _pd_c.get("container_executed"):
                        _miss_txt = [f"- {m.get('id')}: {str(m.get('requirement',''))[:160]}" for m in _pre_rb["missing_items"][:6]]
                        _repair_items.append("Uncovered prompt checklist items (verify against evidence and deliverables):\n" + "\n".join(_miss_txt))
                if _repair_items and not getattr(self, "_abort_verdict", None) and budget.heal_per_cycle >= 2:
                    _v28_prompt = (
                        "PRE-DONE VERIFICATION FAILED (fix root causes in this final repair pass; "
                        "do NOT claim completed/closed/filed unless verified on disk or via MCP read-back):\n"
                        + "\n".join(f"* {it}" for it in _repair_items)
                    )
                    await self._run_stage_loop(
                        role="heal",
                        stage_prompt=_v28_prompt,
                        max_turns=max(2, min(6, budget.heal_per_cycle)),
                        reasoning_effort=self._stage_reasoning_effort("heal"),
                    )
                    _pd_c2 = await self._run_pre_done_container_heal()
                    if _pd_c2.get("deliverable_snippets"):
                        self._last_deliverable_snippets = dict(_pd_c2["deliverable_snippets"])
                    if int(getattr(self, "_mcp_mutations_verified", 0)) > 0:
                        self._tracker_claim_unverified = False
            except Exception as _v28_e:
                print(f"harness: [WARN] v28 pre-done gate failed: {_v28_e}", file=__import__("sys").stderr, flush=True)
            # v25 Pre-Done Deterministic Heal (ZIP sync + XLSX formula cache + prose reconciliation + rubric audit + sheet_row_agreement)
            try:
                _pd_heal = run_pre_done_deterministic_heal(
                    workdir=self.canonical_workdir if os.path.isdir(self.canonical_workdir) else None,
                    contract_deliverables=list(self.manifest.required_deliverable_paths or []),
                    created_files=list(self.last_audit.created_or_modified_files) if self.last_audit else [],
                    task_text=getattr(self, "instruction", "") or getattr(self, "prompt", "") or "",
                    opt_metrics={
                        "checkpoint_b_obj": self._checkpoint_b_obj,
                        "checkpoint_a_obj": self._checkpoint_a_obj,
                    },
                    final_message="",
                )
                if _pd_heal.get("sheet_row_agreement") is not None and self._sheet_row_agreement is None:
                    self._sheet_row_agreement = float(_pd_heal["sheet_row_agreement"])
                _pd_rb = _pd_heal.get("rubric_audit") or {}
                if _pd_rb.get("activated"):
                    self._activated_rubric_audit = True
                    self._rubric_coverage_pct = float(_pd_rb.get("rubric_coverage_pct", 0.0))
            except Exception:
                pass
            # v24 U4: Auto-compile calc_sheet.json from check_matrix.json + clause_triage.json if present
            try:
                cm_p = f"{HARNESS_STAGE_DIR}/check_matrix.json"
                tr_p = f"{HARNESS_STAGE_DIR}/clause_triage.json"
                if os.path.isfile(cm_p):
                    with open(cm_p, "r", encoding="utf-8", errors="replace") as _cfh:
                        _cm_doc = json.load(_cfh)
                    _tr_doc = {}
                    if os.path.isfile(tr_p):
                        with open(tr_p, "r", encoding="utf-8", errors="replace") as _tfh:
                            _tr_doc = json.load(_tfh)
                    auto_compile_calc_sheet_from_checks(_cm_doc, _tr_doc, out_path=HARNESS_CALC_SHEET)
            except Exception:
                pass
            final_msg = self._build_rubric_dossier(self.last_audit)
            # v24 U5: Unconditional repricer & prose total reconciliation
            try:
                _rec_u = reconcile_deliverable_totals_unconditional(
                    workdir=self.canonical_workdir if os.path.isdir(self.canonical_workdir) else None,
                    opt_metrics={
                        "checkpoint_b_obj": self._checkpoint_b_obj,
                        "checkpoint_a_obj": self._checkpoint_a_obj,
                    },
                    prose_text=final_msg,
                )
                if _rec_u.get("activated"):
                    self._activated_total_reconciliation = True
                if _rec_u.get("reconciled_count", 0) > 0:
                    final_msg = str(_rec_u["reconciled_text"])
            except Exception:
                pass
            # v24 U7 (v28): Unconditional rubric completeness audit on real deliverable text + final_message
            try:
                _rb_inputs = getattr(self, "_last_deliverable_snippets", None) or [final_msg]
                _rb_aud = run_unconditional_rubric_audit(
                    task_text=getattr(self, "instruction", "") or getattr(self, "prompt", "") or "",
                    deliverable_texts=_rb_inputs,
                    final_message=final_msg,
                )
                if _rb_aud.get("activated"):
                    self._activated_rubric_audit = True
                    self._rubric_coverage_pct = float(_rb_aud.get("rubric_coverage_pct", 0.0))
            except Exception as _rb_e:
                print(f"harness: [WARN] rubric_audit failed: {_rb_e}", file=__import__("sys").stderr, flush=True)
            if getattr(self, "_tracker_claim_unverified", False) and "verification note:" not in final_msg.lower():
                final_msg += (
                    "\n\n> **Verification Note:** Required case-tracking / document-store updates had "
                    "`0` verified MCP read-backs in this run; confirm status manually before relying on closure claims."
                )
            await self._update_checkpoint_message(final_msg)
            return final_msg
        except asyncio.CancelledError:
            raise
        except PayloadTooLargeError as pexc:
            self._abort_verdict = "ABORTED_PAYLOAD_LIMIT"
            self._abort_reason = f"payload_too_large: {str(pexc)[:240]}"
            try:
                await self.io.log(f"[PAYLOAD_TOO_LARGE] {pexc}")
            except Exception:
                pass
            _floor_msg = await self._run_zero_llm_floor(self._abort_reason)
            if _floor_msg:
                return _floor_msg
            return (
                f"Run aborted due to provider HTTP 413 Payload Too Large after {self._payload_diet_retries} "
                f"payload-diet retries: {str(pexc)[:300]}"
            )
        except QuotaExhaustedError as qexc:
            self._abort_verdict = "ABORTED_QUOTA"
            self._abort_reason = f"quota_exhausted: {str(qexc)[:240]}"
            try:
                await self.io.log(f"[QUOTA_EXHAUSTED] {qexc}")
            except Exception:
                pass
            if self.last_audit is None and not self._light_deliverables:
                try:
                    scan_roots = [d for d in dict.fromkeys([self.canonical_workdir, self.session_workdir]) if d]
                    chk_code = (
                        "import hashlib, json, os\n"
                        f"roots = {scan_roots!r}\n"
                        f"base = {self.manifest.baseline_hashes!r}\n"
                        "changed, seen = [], set()\n"
                        "for wd in roots:\n"
                        "    if not wd or not os.path.isdir(wd): continue\n"
                        "    for dp, dns, fns in os.walk(wd):\n"
                        "        dns[:] = [d for d in sorted(dns) if d not in ('.git','__pycache__','.venv','node_modules')]\n"
                        "        for fn in sorted(fns):\n"
                        "            fp = os.path.normpath(os.path.join(dp, fn))\n"
                        "            if fp in seen or os.path.islink(fp): continue\n"
                        "            seen.add(fp)\n"
                        "            try:\n"
                        "                sz = os.path.getsize(fp)\n"
                        "                with open(fp, 'rb') as fh:\n"
                        "                    h = hashlib.sha256(fh.read()).hexdigest() if sz <= 32*1024*1024 else f'size:{sz}'\n"
                        "                if base.get(fp) != h:\n"
                        "                    changed.append({'path': fp, 'bytes': sz})\n"
                        "            except OSError: pass\n"
                        "print(json.dumps({'changed': changed}))\n"
                    )
                    chk = await self.io.exec_cmd(f"python3 -c {shlex.quote(chk_code)}", timeout=15, cwd=self.canonical_workdir)
                    raw_c = chk.get("output") or chk.get("stdout") or ""
                    parsed_c = _safe_parse_json_stdout(raw_c)
                    if isinstance(parsed_c, dict):
                        self._light_deliverables = [
                            c for c in (parsed_c.get('changed') or [])
                            if isinstance(c, dict) and int(c.get('bytes') or 0) > 0
                            and not is_ignorable_artifact_name(str(c.get('path') or ''))
                        ]
                except Exception:
                    pass
            preserved_files = (
                list(self.last_audit.created_or_modified_files)
                if self.last_audit and self.last_audit.created_or_modified_files
                else [f"{c['path']} ({c['bytes']} B)" for c in self._light_deliverables]
            )
            files_note = ", ".join(preserved_files) if preserved_files else f"none detected in {self.canonical_workdir}"
            recovered_msg = (
                f"Stopped cleanly on terminal API quota exhaustion ({qexc}).\n"
                f"Preserved deliverables: {files_note}"
            )
            await self._update_checkpoint_message(recovered_msg)
            return recovered_msg
        except Exception as exc:
            self._abort_verdict = "ABORTED_ERROR"
            self._abort_reason = f"{type(exc).__name__}: {str(exc)[:240]}"
            tb_tail = traceback.format_exc()[-2000:]
            try:
                await self.io.log(f"[ORCHESTRATOR_ERROR_RECOVERED] {type(exc).__name__}: {exc}\n{tb_tail}")
            except Exception:
                pass
            if self.last_audit is None and not self._light_deliverables:
                try:
                    chk_code = (
                        "import hashlib, json, os\n"
                        f"wd = {self.canonical_workdir!r}\n"
                        f"base = {self.manifest.baseline_hashes!r}\n"
                        "changed = []\n"
                        "for fn in sorted(os.listdir(wd))[:100]:\n"
                        "    fp = os.path.join(wd, fn)\n"
                        "    if os.path.isfile(fp) and not os.path.islink(fp):\n"
                        "        with open(fp, 'rb') as fh:\n"
                        "            h = hashlib.sha256(fh.read()).hexdigest()\n"
                        "        if base.get(fp) != h:\n"
                        "            changed.append({'path': fp, 'bytes': os.path.getsize(fp)})\n"
                        "print(json.dumps({'changed': changed}))\n"
                    )
                    chk = await self.io.exec_cmd(f"python3 -c {shlex.quote(chk_code)}", timeout=15, cwd=self.canonical_workdir)
                    raw_c = chk.get("output") or chk.get("stdout") or ""
                    parsed_c = _safe_parse_json_stdout(raw_c)
                    if isinstance(parsed_c, dict):
                        self._light_deliverables = [
                            c for c in (parsed_c.get('changed') or [])
                            if isinstance(c, dict) and int(c.get('bytes') or 0) > 0
                            and not is_ignorable_artifact_name(str(c.get('path') or ''))
                        ]
                except Exception:
                    pass
            preserved_files = (
                list(self.last_audit.created_or_modified_files)
                if self.last_audit and self.last_audit.created_or_modified_files
                else [f"{c['path']} ({c['bytes']} B)" for c in self._light_deliverables]
            )
            files_note = ", ".join(preserved_files) if preserved_files else f"none detected in {self.canonical_workdir}"
            prior_note = self.latest_final_message or (
                self._build_rubric_dossier(self.last_audit) if self.last_audit else ""
            )
            recovered_msg = (
                f"Recovered cleanly from {type(exc).__name__}: {exc}\n"
                f"Preserved deliverables: {files_note}"
            )
            if prior_note:
                recovered_msg = f"{recovered_msg}\n\n--- Last Verified Checkpoint ---\n{prior_note}"
            await self._update_checkpoint_message(recovered_msg)
            return recovered_msg
        finally:
            try:
                tel_summary = self.llm.telemetry.to_summary_dict()
                raw_verified_paths = (
                    list(self.last_audit.created_or_modified_files)
                    if self.last_audit is not None
                    else [
                        c["path"] for c in self._light_deliverables
                        if isinstance(c, dict) and int(c.get("bytes") or 0) > 0
                    ]
                )
                _contract_delivs = list(self.manifest.required_deliverable_paths or [])
                filtered_verified_paths = [
                    p for p in raw_verified_paths
                    if not is_ignorable_artifact_name(str(p))
                    and not is_non_contracted_helper_script(str(p), _contract_delivs)
                ]
                deliv_count = len(filtered_verified_paths)
                if self._abort_verdict:
                    verdict_str = self._abort_verdict
                    passed_flag = False
                elif self.last_audit is not None:
                    lattice_fin = self._compute_final_verdict(self.last_audit)
                    passed_flag = bool(lattice_fin["can_claim_pass"])
                    verdict_str = str(lattice_fin["verdict"])
                elif self._is_light_mcp or self.manifest.tier.value == "LIGHT":
                    passed_flag = deliv_count > 0
                    verdict_str = "PASS" if passed_flag else "FAIL"
                else:
                    passed_flag = False
                    verdict_str = "UNVERIFIED_NO_AUDIT" if deliv_count > 0 else "FAIL"
                tier_label = "LIGHT_MCP" if self._is_light_mcp else self.manifest.tier.value
                tokens_by_phase: dict[str, int] = {}
                for ev in self.llm.telemetry.events:
                    ph = str(ev.get("phase") or "general")
                    tokens_by_phase[ph] = tokens_by_phase.get(ph, 0) + int(ev.get("prompt_tokens") or 0) + int(ev.get("completion_tokens") or 0)
                cost_usd = estimate_cost_usd(
                    self.config.model,
                    tel_summary.get("prompt_tokens", 0),
                    tel_summary.get("cached_tokens", 0),
                    tel_summary.get("completion_tokens", 0),
                )
                if self.last_audit is not None and getattr(self.last_audit, "audit_payload_bytes", 0):
                    self._audit_payload_bytes = int(self.last_audit.audit_payload_bytes)
                _capped_verified_paths = list(filtered_verified_paths[:12])
                _verified_paths_truncated = max(0, len(filtered_verified_paths) - len(_capped_verified_paths))
                tel_obj = {
                    "ts": round(time.time(), 3),
                    "version": HARNESS_VERSION,
                    "model": self.config.model,
                    "tier": tier_label,
                    "archetype": self.manifest.archetype,
                    "traits": self.manifest.traits,
                    "verdict": verdict_str,
                    "elapsed_sec": round(self.elapsed_sec(), 2),
                    "calls_by_phase": dict(tel_summary.get("phase_calls") or {}),
                    "tokens_by_phase": tokens_by_phase,
                    "mcp_http_calls": self.mcp.http_calls_made,
                    "mcp_mutations_verified": int(getattr(self, "_mcp_mutations_verified", 0)),
                    "payload_diet_retries": int(getattr(self, "_payload_diet_retries", 0)),
                    "input_tokens": tel_summary.get("prompt_tokens", 0),
                    "cache_read_tokens": tel_summary.get("cached_tokens", 0),
                    "cache_hit_pct": round(float(tel_summary.get("cache_hit_rate", 0.0)) * 100.0, 2),
                    "output_tokens": tel_summary.get("completion_tokens", 0),
                    "cost_usd": round(cost_usd, 6),
                    "deliverables_count": deliv_count,
                    "verified_deliverable_paths": _capped_verified_paths,
                    "verified_paths_truncated": _verified_paths_truncated,
                    "duplicate_reads_blocked": int(getattr(self.tools, "duplicate_reads_blocked", 0)),
                    "abort_reason": self._abort_reason,
                    "checkpoint_a_obj": self._checkpoint_a_obj,
                    "checkpoint_b_obj": self._checkpoint_b_obj,
                    "duality_gap": self._duality_gap,
                    "rmi": self._rmi,
                    "opt_verified": bool(getattr(self, "_opt_verified", False)),
                    "coverage_pct": getattr(self, "_coverage_pct", None),
                    "mined_clauses_executed": bool(getattr(self, "_mined_clauses_executed", False)),
                    "clause_cards_triaged_pct": getattr(self, "_clause_cards_triaged_pct", None),
                    "active_hard_count": int(getattr(self, "_active_hard_count", 0) or 0),
                    "active_soft_count": int(getattr(self, "_active_soft_count", 0) or 0),
                    "superseded_count": int(getattr(self, "_superseded_count", 0) or 0),
                    "verifier_passed": getattr(self, "_verifier_passed", None),
                    "verifier_mutation_killed": getattr(self, "_verifier_mutation_killed", None),
                    "sheet_row_agreement": getattr(self, "_sheet_row_agreement", None),
                    "audit_payload_bytes": getattr(self, "_audit_payload_bytes", None),
                    "budget_used_pct": round(min(100.0, (self.elapsed_sec() / float(self.agent_timeout_sec)) * 100.0), 2) if self.agent_timeout_sec else None,
                    "rubric_coverage_pct": getattr(self, "_rubric_coverage_pct", None),
                    "activated_corpus_miner": 1 if bool(getattr(self, "_mined_clauses_executed", False)) else 0,
                    "activated_auto_triage": 1 if bool(getattr(self, "_activated_auto_triage", False)) else 0,
                    "activated_auto_seed_register": 1 if bool(getattr(self, "_activated_auto_seed_register", False)) else 0,
                    "activated_verifier_scaffold": 1 if bool(getattr(self, "_activated_verifier_scaffold", False)) else 0,
                    "activated_read_loop_breaker": 1 if int(getattr(self.tools, "duplicate_reads_blocked", 0)) > 0 else 0,
                    "activated_optimizer": 1 if bool(getattr(self, "_opt_verified", False) or getattr(self, "_activated_optimizer", False)) else 0,
                    "activated_rubric_audit": 1 if bool(getattr(self, "_activated_rubric_audit", False)) else 0,
                    "activated_total_reconciliation": 1 if bool(getattr(self, "_activated_total_reconciliation", False)) else 0,
                    "passed": passed_flag,
                    "telemetry": tel_summary,
                }
                await self.io.log(f"[RUN_METRICS] {json.dumps(tel_obj)}")
                if self.manifest.tier != TaskTier.LIGHT:
                    await self.io.write_text("/tmp/ple_harness/telemetry.jsonl", json.dumps(tel_obj) + "\n")
                    await self.io.write_text("/tmp/ple_harness/stage/telemetry.json", json.dumps(tel_obj, indent=2))
                    await self.io.write_text("/tmp/ple_harness/stage/run_metrics.json", json.dumps(tel_obj, indent=2))
            except Exception:
                pass
            await self.llm.aclose()
            await self.mcp.aclose()


class SnapshotManager:
    """v27 monotonic candidate promoter backed by lexicographic (G, -violations, RMI, obj) acceptance."""

    def __init__(self, direction: str = "min") -> None:
        self.direction: str = "max" if str(direction).strip().lower() == "max" else "min"
        self.best_label: str | None = None
        self.best_candidate: dict[str, Any] | None = None
        self.history: list[dict[str, Any]] = []

    def _to_lex_key(self, cand: dict[str, Any]) -> tuple[set[str], tuple[int, float, float]]:
        pass_ids = set(cand.get("pass_ids") or [])
        g_int = 1 if bool(cand.get("g_feasible", False)) else 0
        rmi = float(cand.get("rmi", 0.0) or 0.0)
        raw_obj = float(cand.get("obj", 0.0) or 0.0)
        obj_score = raw_obj if self.direction == "max" else -raw_obj
        return pass_ids, (g_int, rmi, obj_score)

    def promote(self, label: str, candidate: dict[str, Any]) -> bool:
        """Promote `candidate` strictly iff it beats the incumbent under lexicographic G=1 rules."""
        cand = dict(candidate or {})
        if self.best_candidate is None:
            self.best_label = str(label)
            self.best_candidate = cand
            self.history.append({"label": self.best_label, "promoted": True, "reason": "initial"})
            return True
        from harness.audit import accept_lexicographic_candidate
        best_ids, best_key = self._to_lex_key(self.best_candidate)
        cand_ids, cand_key = self._to_lex_key(cand)
        accepted, reason = accept_lexicographic_candidate(best_ids, cand_ids, best_key, cand_key)
        self.history.append({
            "label": str(label),
            "promoted": bool(accepted),
            "reason": str(reason),
        })
        if accepted:
            self.best_label = str(label)
            self.best_candidate = cand
        return bool(accepted)
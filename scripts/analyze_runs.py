#!/usr/bin/env python3
r"""scripts/analyze_runs.py — Truthful PLE eval/run.py Telemetry, Grader Autopsy & 5-Bucket Attribution Analyzer (v17).

Reads `results.json`, locates Harbor logs (`serve.log`, `final_message.md`, `verifier/grade.json`,
`verifier/grade.log`, `verifier/reward.json`), extracts latest `[RUN_METRICS]` JSON, separates
`verified_deliverables` (agent-audited files) from `exported_files` (actual regular files under
`artifacts/<tid>/files/`), strips recovered `[LLM_HTTP_RETRY]` lines before checking terminal
quota/rate-limit markers, and emits `results.csv`, `results.md` (with automatic `## Grader Autopsy`),
and optional matplotlib charts.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any

BUCKETS: tuple[str, ...] = (
    "Extraction/Perception",
    "Constraint/G=0",
    "Unoptimized/O'~0",
    "Tool/Budget/MCP/429",
    "Packaging/Crash",
)

_TERMINAL_QUOTA_MARKERS: tuple[str, ...] = (
    "[quota_exhausted]",
    "[payload_too_large]",
    "quota_exhausted",
    "payload_too_large",
    "payload too large",
    "413 payload too large",
    "http 413",
    "aborted_payload_limit",
    "aborted_quota",
    "stopped cleanly on terminal api quota exhaustion",
    "http 402",
    "payment required",
    "perday",
    "free-models-per-day",
    "limit: 0",
    "temporary failure in name resolution",
    "name or service not known",
    "cd: /app",
)

_EXTRACTION_ERR_MARKERS: tuple[str, ...] = (
    "parse failure",
    "missing required sheet",
    "missing required column",
    "markdown_fenced_json_invalid",
    "extraction",
    "ocr",
)


def _last_run_metrics(log_path: Path) -> dict[str, Any] | None:
    if not log_path.is_file():
        return None
    last: dict[str, Any] | None = None
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "[RUN_METRICS]" in line:
            m = re.search(r"\{.*\}", line)
            if m:
                try:
                    last = json.loads(m.group(0))
                except json.JSONDecodeError:
                    continue
    return last


def _task_id_from_path(p: Path) -> str:
    for part in p.parts:
        if "__" in part and not part.endswith((".log", ".json")):
            return part.split("__", 1)[0]
    m = re.search(r"jobs/(?:dev|test)/([^/_]+)", str(p))
    if m:
        return m.group(1)
    if p.parent.name == "agent" and p.parent.parent.name:
        return p.parent.parent.name
    return p.parent.name


def _strip_recovered_retry_lines(text: str) -> str:
    """Remove recovered [LLM_HTTP_RETRY] lines so transient 429/503 retries are NOT misbucketed as terminal failures."""
    kept: list[str] = []
    for line in (text or "").splitlines():
        if "[LLM_HTTP_RETRY]" in line or "llm_http_retry" in line.lower():
            continue
        kept.append(line)
    return "\n".join(kept)


def _count_artifact_files(run: Path, tid: str) -> int:
    """Count ONLY regular deliverable files strictly under artifacts/<tid>/files/**."""
    files_dir = run / "artifacts" / tid / "files"
    if not files_dir.is_dir():
        return 0
    count = 0
    for p in files_dir.rglob("*"):
        if (
            p.is_file()
            and not p.is_symlink()
            and p.name.lower() not in (".keep", ".gitkeep", ".ds_store")
        ):
            count += 1
    return count


def _read_grade_json(run: Path, tid: str) -> dict[str, Any] | None:
    for pat in (
        f"**/jobs/*/{tid}__*/verifier/grade.json",
        f"**/{tid}__*/verifier/grade.json",
        f"**/{tid}/verifier/grade.json",
        f"**/jobs/*/{tid}__*/verifier/reward.json",
        f"**/{tid}__*/verifier/reward.json",
    ):
        matches = sorted(run.glob(pat))
        if matches:
            try:
                parsed = json.loads(matches[-1].read_text(encoding="utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return None
    return None


def _read_grade_log(run: Path, tid: str) -> str:
    for pat in (
        f"**/jobs/*/{tid}__*/verifier/grade.log",
        f"**/{tid}__*/verifier/grade.log",
        f"**/{tid}/verifier/grade.log",
    ):
        matches = sorted(run.glob(pat))
        if matches:
            try:
                return matches[-1].read_text(encoding="utf-8", errors="replace")[-12_000:]
            except Exception:
                return ""
    return ""


def extract_failing_checks(
    grade_obj: dict[str, Any] | None,
    grade_log: str = "",
    limit: int = 5,
) -> list[str]:
    """Extract top failing check names and concise reasons from verifier/grade.json or grade.log."""
    findings: list[str] = []
    seen: set[str] = set()

    def _add(item: str) -> None:
        cleaned = re.sub(r"\s+", " ", item).strip()
        if cleaned and cleaned not in seen and len(findings) < limit:
            seen.add(cleaned)
            findings.append(cleaned[:220])

    if isinstance(grade_obj, dict):
        # 1. Explicit list of checks/gates/criteria/failures
        for key in ("checks", "gates", "criteria", "failures", "errors", "details", "items", "results"):
            val = grade_obj.get(key)
            if isinstance(val, list):
                for entry in val:
                    if isinstance(entry, str):
                        _add(entry)
                    elif isinstance(entry, dict):
                        passed = entry.get("passed", entry.get("pass", entry.get("ok")))
                        score = entry.get("score")
                        is_fail = (
                            passed is False
                            or str(entry.get("status", "")).lower() in ("fail", "failed", "error")
                            or (isinstance(score, (int, float)) and float(score) == 0.0 and passed is not True)
                        )
                        if key in ("failures", "errors") or is_fail:
                            name = str(
                                entry.get("name")
                                or entry.get("id")
                                or entry.get("check")
                                or entry.get("gate")
                                or entry.get("criterion")
                                or "check"
                            )
                            reason = str(
                                entry.get("reason")
                                or entry.get("message")
                                or entry.get("error")
                                or entry.get("detail")
                                or ""
                            )
                            _add(f"{name}: {reason}" if reason else name)
            elif isinstance(val, dict):
                for cname, cval in val.items():
                    if isinstance(cval, bool) and not cval:
                        _add(f"{cname}: FAILED")
                    elif isinstance(cval, (int, float)) and float(cval) == 0.0:
                        _add(f"{cname}: score=0")
                    elif isinstance(cval, dict):
                        passed = cval.get("passed", cval.get("pass", cval.get("ok")))
                        if passed is False or str(cval.get("status", "")).lower() in ("fail", "failed", "error"):
                            reason = str(
                                cval.get("reason")
                                or cval.get("message")
                                or cval.get("error")
                                or cval.get("detail")
                                or "FAILED"
                            )
                            _add(f"{cname}: {reason}")
        # 2. Top-level reason/error message
        for key in ("reason", "error", "failure_reason", "message"):
            v = grade_obj.get(key)
            if isinstance(v, str) and v.strip():
                _add(f"{key}: {v.strip()}")

    if grade_log and len(findings) < limit:
        for line in grade_log.splitlines():
            low = line.lower()
            if any(tok in low for tok in ("fail", "error", "missing", "violation", "mismatch", "invalid")):
                _add(line.strip())
                if len(findings) >= limit:
                    break

    return findings


def _read_task_diagnostics(run: Path, tid: str, logs: list[Path]) -> str:
    chunks: list[str] = []
    seen: set[Path] = set()
    candidates: list[Path] = list(logs[-1:])
    for pat in (
        f"**/jobs/*/{tid}__*/agent/final_message.md",
        f"**/{tid}__*/agent/final_message.md",
        f"**/{tid}/agent/final_message.md",
        f"**/{tid}/final_message.md",
        f"**/artifacts/{tid}/final_message.md",
        f"**/jobs/*/{tid}__*/agent/*.txt",
        f"**/{tid}__*/agent/*.txt",
        f"**/{tid}/agent/*.txt",
    ):
        candidates.extend(sorted(run.glob(pat)))
    for p in candidates:
        if p in seen or not p.is_file():
            continue
        seen.add(p)
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
            chunks.append(_strip_recovered_retry_lines(txt[-24_000:]))
        except Exception:
            continue
    return "\n".join(chunks)



def extract_quantitative_grade_metrics(grade_obj: dict[str, Any] | None) -> dict[str, Any]:
    """Extract structured quantitative grader metrics and paper_score fields from verifier/grade.json."""
    if not isinstance(grade_obj, dict):
        return {}
    metrics = grade_obj.get("metrics") if isinstance(grade_obj.get("metrics"), dict) else {}
    ps = grade_obj.get("paper_score") if isinstance(grade_obj.get("paper_score"), dict) else {}
    out: dict[str, Any] = {}
    for k in (
        "grader_reward", "combined_score", "reward", "mean_p", "mean_p_squared",
        "hard_pass_rate", "full_compliance_rate", "mean_gated_objective",
        "register_recall_hard", "register_recall_all", "register_precision",
        "parseable_rate", "sheet_row_agreement", "n_items", "register_rows",
        "package_total_usd", "reference_cost_usd", "certified_bound_usd", "naive_baseline_usd",
    ):
        if k in metrics and metrics[k] is not None:
            out[k] = metrics[k]
        elif k in grade_obj and grade_obj[k] is not None:
            out[k] = grade_obj[k]
        elif k in ps and ps[k] is not None:
            out[k] = ps[k]
    if isinstance(ps.get("note"), str) and ps["note"].strip():
        out["paper_score_note"] = ps["note"].strip()
    return out


def _bucket(row: dict[str, Any], diag_text: str = "", grade_obj: dict[str, Any] | None = None) -> str:
    status_low = str(row.get("status") or "").strip().lower()
    verdict_low = str(row.get("verdict") or "").strip().lower()
    abort_low = str(row.get("abort_reason") or "").strip().lower()
    err_low = str(row.get("error") or "").strip().lower()
    clean_diag = _strip_recovered_retry_lines(diag_text or "").lower()
    grade_blob = json.dumps(grade_obj, default=str).lower() if isinstance(grade_obj, dict) else ""
    combined_err = " ".join((status_low, verdict_low, abort_low, err_low, clean_diag))

    # 1. Terminal quota / payload 413 / billing / DNS / timeout / MCP markers (NEVER triggered by recovered [LLM_HTTP_RETRY])
    if any(k in combined_err for k in _TERMINAL_QUOTA_MARKERS):
        return "Tool/Budget/MCP/429"
    if any(k in verdict_low for k in ("aborted_quota", "aborted_payload_limit", "aborted_timeout", "aborted_budget")):
        return "Tool/Budget/MCP/429"
    if status_low not in ("", "ok") and any(k in status_low for k in ("timeout", "429", "413", "402", "quota", "budget", "mcp", "dns")):
        return "Tool/Budget/MCP/429"
    if any(k in abort_low for k in ("413", "429", "402", "quota", "timeout", "dns", "payload")):
        return "Tool/Budget/MCP/429"

    # 2. Unmeasured / ERR_NO_SUBMISSION / crash / ABORTED_ERROR / zero deliverables (NEVER Constraint/G=0)
    if (
        "err_no_submission" in grade_blob
        or "err_no_submission" in combined_err
        or "aborted_error" in verdict_low
        or not row.get("measured", True)
        or "not started" in status_low
        or "crash" in status_low
        or "error" in status_low
    ):
        return "Packaging/Crash"
    deliv_n = max(
        int(row.get("verified_deliverables") or 0),
        int(row.get("exported_files") or 0),
        int(row.get("deliverables_count") or 0),
    )
    if deliv_n == 0:
        return "Packaging/Crash"

    score = row.get("score")
    score_f = float(score) if score is not None else 0.0

    # 3. Quantitative hard_pass_rate == 0.0 -> Constraint/G=0 (even when partial 0.4*p score > 0)
    q_metrics = extract_quantitative_grade_metrics(grade_obj)
    hpr = q_metrics.get("hard_pass_rate")
    if isinstance(hpr, (int, float)) and float(hpr) == 0.0:
        return "Constraint/G=0"

    # 4. Valid deliverables on disk (status=ok, deliv_n > 0) with score == 0.0 -> Constraint/G=0 (or Extraction if parse error)
    if score_f == 0.0 and status_low in ("", "ok"):
        if any(k in grade_blob for k in _EXTRACTION_ERR_MARKERS):
            return "Extraction/Perception"
        return "Constraint/G=0"

    if float(row.get("rmi") if row.get("rmi") is not None else 1.0) < 1.0:
        return "Constraint/G=0"
    if score is not None and score_f < 0.4:
        return "Extraction/Perception"
    if float(row.get("duality_gap") or 0.0) > 0.05:
        return "Unoptimized/O'~0"
    return "Constraint/G=0" if score_f < 1.0 else "Unoptimized/O'~0"


def main(run_dir: str, out_dir: str = "") -> int:
    run = Path(run_dir)
    out = Path(out_dir) if out_dir else run
    out.mkdir(parents=True, exist_ok=True)
    res_files = sorted(run.glob("**/results.json"))
    rows: list[dict[str, Any]] = []
    autopsy_by_task: list[tuple[str, list[str]]] = []
    quant_by_task: list[tuple[str, dict[str, Any]]] = []

    for rf in res_files:
        try:
            data = json.loads(rf.read_text(encoding="utf-8"))
        except Exception:
            continue
        mtime = rf.stat().st_mtime
        tasks = data.get("tasks") or data.get("results") or []
        if isinstance(tasks, dict):
            tasks = [dict(id=k, **v) for k, v in tasks.items() if isinstance(v, dict)]

        for it in tasks:
            if not isinstance(it, dict):
                continue
            tid = str(it.get("id") or it.get("task") or "?")
            logs = (
                sorted(run.glob(f"**/jobs/*/{tid}__*/agent/serve.log"))
                or sorted(run.glob(f"**/{tid}__*/agent/serve.log"))
                or sorted(run.glob(f"**/{tid}/agent/serve.log"))
                or sorted(run.glob(f"**/*{tid}*/**/serve.log"))
            )
            agent_txt_logs = (
                sorted(run.glob(f"**/jobs/*/{tid}__*/agent/*.txt"))
                or sorted(run.glob(f"**/{tid}__*/agent/*.txt"))
                or sorted(run.glob(f"**/{tid}/agent/*.txt"))
            )
            rm = None
            for cand_log in list(reversed(logs)) + list(reversed(agent_txt_logs)):
                rm = _last_run_metrics(cand_log)
                if rm is not None:
                    break
            stale = bool(rm and (mtime - float(rm.get("ts", mtime))) > 120.0)
            tel = (rm or {}).get("telemetry") or {}
            toks = it.get("tokens") if isinstance(it.get("tokens"), dict) else {}
            score_val = it.get("score", it.get("reward"))
            lost_pts = max(0.0, 1.0 - float(score_val)) if score_val is not None else 1.0

            exported_n = _count_artifact_files(run, tid)
            rm_deliv = (rm or {}).get("deliverables_count")
            if rm_deliv is None:
                vpaths = (rm or {}).get("verified_deliverable_paths")
                verified_n = len(vpaths) if isinstance(vpaths, list) else 0
            else:
                verified_n = int(rm_deliv)
            effective_deliv = verified_n if verified_n > 0 else exported_n

            grade_obj = _read_grade_json(run, tid)
            grade_log = _read_grade_log(run, tid)
            failing_checks = extract_failing_checks(grade_obj, grade_log=grade_log, limit=5)

            resolved_tid = tid if tid != "?" else (_task_id_from_path(logs[-1]) if logs else "?")
            q_metrics = extract_quantitative_grade_metrics(grade_obj)
            if q_metrics:
                quant_by_task.append((resolved_tid, q_metrics))
            if failing_checks:
                autopsy_by_task.append((resolved_tid, failing_checks))

            row: dict[str, Any] = {
                "id": resolved_tid,
                "score": score_val,
                "reward": it.get("reward"),
                "lost_points": round(lost_pts, 4),
                "measured": bool(it.get("measured", rm is not None)),
                "status": it.get("status", ""),
                "verdict": (rm or {}).get("verdict", ""),
                "error": (rm or {}).get("error", ""),
                "seconds": it.get("seconds", (rm or {}).get("elapsed_sec")),
                "input_tokens": tel.get("prompt_tokens", (rm or {}).get("input_tokens", toks.get("input", 0))),
                "output_tokens": tel.get("completion_tokens", (rm or {}).get("output_tokens", toks.get("output", 0))),
                "cache_tokens": tel.get("cached_tokens", (rm or {}).get("cache_read_tokens", 0)),
                "cache_hit_pct": (rm or {}).get("cache_hit_pct", 0.0),
                "cost_usd": (rm or {}).get("cost_usd", 0.0),
                "verified_deliverables": int(verified_n),
                "exported_files": int(exported_n),
                "deliverables_count": int(effective_deliv),
                "opt_verified": bool((rm or {}).get("opt_verified", False)),
                "passed": bool((rm or {}).get("passed", False)),
                "checkpoint_a_obj": (rm or {}).get("checkpoint_a_obj"),
                "checkpoint_b_obj": (rm or {}).get("checkpoint_b_obj"),
                "duality_gap": (rm or {}).get("duality_gap"),
                "rmi": (rm or {}).get("rmi"),
                "stale_metrics": stale,
                "hard_pass_rate": q_metrics.get("hard_pass_rate"),
                "mean_p": q_metrics.get("mean_p"),
                "register_recall_hard": q_metrics.get("register_recall_hard"),
                "package_total_usd": q_metrics.get("package_total_usd"),
                "reference_cost_usd": q_metrics.get("reference_cost_usd"),
                "duplicate_reads_blocked": (rm or {}).get("duplicate_reads_blocked", ""),
                "coverage_pct": (rm or {}).get("coverage_pct", (rm or {}).get("clause_cards_triaged_pct", "")),
                "verifier_mutation_killed": (rm or {}).get("verifier_mutation_killed", ""),
                "sheet_row_agreement": (rm or {}).get("sheet_row_agreement", q_metrics.get("sheet_row_agreement", "")),
                "audit_payload_bytes": (rm or {}).get("audit_payload_bytes", ""),
                "abort_reason": (rm or {}).get("abort_reason", ""),
                "payload_diet_retries": (rm or {}).get("payload_diet_retries", ""),
                "rubric_coverage_pct": (rm or {}).get("rubric_coverage_pct", ""),
                "activated_flags": {k: v for k, v in (rm or {}).items() if str(k).startswith("activated_")},
            }
            diag_text = _read_task_diagnostics(run, tid, logs)
            row["bucket"] = _bucket(row, diag_text=diag_text, grade_obj=grade_obj)
            rows.append(row)

    if not rows:
        print(f"No results.json found under {run}")
        return 0

    cols = list(rows[0].keys())
    with (out / "results.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)

    counts = {b: 0 for b in BUCKETS}
    lost_by_bucket = {b: 0.0 for b in BUCKETS}
    for r in rows:
        b = str(r["bucket"])
        counts[b] = counts.get(b, 0) + 1
        lost_by_bucket[b] = round(lost_by_bucket.get(b, 0.0) + float(r["lost_points"]), 4)

    measured_n = sum(1 for r in rows if r["measured"])
    stale_n = sum(1 for r in rows if r["stale_metrics"])
    mean_score = sum(float(r["score"] or 0.0) for r in rows) / max(len(rows), 1)
    md = [
        "# Run Analysis",
        "",
        f"tasks={len(rows)} measured={measured_n} mean_score={mean_score:.4f} stale_metrics_rows={stale_n}",
        "",
        "## 5-Bucket Failure Breakdown (Weighted by Lost Points)",
        "| bucket | count | lost_points |",
        "|---|---:|---:|",
    ]
    md += [f"| {b} | {counts[b]} | {lost_by_bucket[b]:.3f} |" for b in BUCKETS]
    md += [
        "",
        "## Per-Task Summary",
        "| id | score | measured | verified_deliverables | exported_files | opt_verified | stale | bucket |",
        "|---|---:|---|---:|---:|---|---|---|",
    ]
    md += [
        f"| {r['id']} | {r['score']} | {r['measured']} | {r['verified_deliverables']} | {r['exported_files']} | {r['opt_verified']} | {r['stale_metrics']} | {r['bucket']} |"
        for r in rows
    ]
    if quant_by_task:
        md += [
            "",
            "## Quantitative Grader Breakdown",
            "| id | grader_reward | mean_p | hard_pass_rate | recall_hard | recall_all | precision | pkg_usd | ref_usd | note |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
        for tid_q, qm in quant_by_task:
            md.append(
                f"| {tid_q} | {qm.get('grader_reward', qm.get('combined_score', ''))} | {qm.get('mean_p', '')} | "
                f"{qm.get('hard_pass_rate', '')} | {qm.get('register_recall_hard', '')} | {qm.get('register_recall_all', '')} | "
                f"{qm.get('register_precision', '')} | {qm.get('package_total_usd', '')} | {qm.get('reference_cost_usd', '')} | "
                f"{qm.get('paper_score_note', '')} |"
            )
    if any(
        r.get("coverage_pct") not in ("", None)
        or r.get("verifier_mutation_killed") not in ("", None)
        or r.get("audit_payload_bytes") not in ("", None)
        or r.get("duplicate_reads_blocked") not in ("", None)
        or r.get("verdict") not in ("", None)
        for r in rows
    ):
        md += [
            "",
            "## v20 Harness Diagnostics",
            "| id | verdict | dup_reads_blocked | payload_diet_retries | coverage_pct | rubric_coverage_pct | verifier_mutation_killed | sheet_row_agreement | audit_payload_bytes |",
            "|---|---|---:|---:|---:|---:|---|---:|---:|",
        ]
        for r in rows:
            md.append(
                f"| {r['id']} | {r.get('verdict', '')} | {r.get('duplicate_reads_blocked', '')} | "
                f"{r.get('payload_diet_retries', '')} | {r['coverage_pct']} | {r.get('rubric_coverage_pct', '')} | "
                f"{r['verifier_mutation_killed']} | {r['sheet_row_agreement']} | {r['audit_payload_bytes']} |"
            )
    # v23 Capability Activation Table (flags any 0 flag as DEAD)
    all_act_keys = sorted({
        k for r in rows for k in (r.get("activated_flags") or {}).keys()
    })
    if all_act_keys:
        md += [
            "",
            "## Capability Activation",
            "| capability | active_tasks | total_tasks | status |",
            "|---|---:|---:|---|",
        ]
        n_tasks = len(rows)
        for k in all_act_keys:
            active_n = sum(1 for r in rows if int((r.get("activated_flags") or {}).get(k, 0) or 0) > 0)
            status_lbl = "ACTIVE" if active_n > 0 else "DEAD"
            md.append(f"| {k} | {active_n} | {n_tasks} | {status_lbl} |")
    # v27 10-Point Zero-Zero Gate & Pareto Efficiency Table
    if rows:
        md += [
            "",
            "## 10-Point Zero-Zero Gate & Pareto Efficiency",
            "| id | score | cost_usd | elapsed_min | score_per_100k_tok | score_per_min | ten_point_gate |",
            "|---|---:|---:|---:|---:|---:|---|",
        ]
        for r in rows:
            sc = float(r.get("score") or 0.0)
            in_tok = float(r.get("input_tokens") or 0.0)
            out_tok = float(r.get("output_tokens") or 0.0)
            tot_tok = in_tok + out_tok
            el_sec = float(r.get("elapsed_sec") or 0.0)
            el_min = el_sec / 60.0 if el_sec > 0.0 else 0.0
            c_usd = r.get("cost_usd", "")
            sc_100k = round(sc / (tot_tok / 100_000.0), 4) if tot_tok > 0.0 else ""
            sc_min = round(sc / el_min, 4) if el_min > 0.0 else ""
            v_str = str(r.get("verdict") or "").upper()
            v_mut = r.get("verifier_mutation_killed")
            if v_str == "PASS" and v_mut is True and int(r.get("verified_deliverables") or 0) > 0:
                gate_lbl = "PASS"
            elif v_str in ("", "NONE"):
                gate_lbl = "UNVERIFIED"
            else:
                gate_lbl = "FAIL"
            md.append(
                f"| {r['id']} | {sc:.4f} | {c_usd} | {el_min:.2f} | {sc_100k} | {sc_min} | {gate_lbl} |"
            )
    if autopsy_by_task:
        md += ["", "## Grader Autopsy (Top Failing Checks)"]
        for tid_k, checks in autopsy_by_task:
            md.append(f"### {tid_k}")
            for chk in checks:
                md.append(f"- {chk}")
    md_text = "\n".join(md) + "\n"
    (out / "results.md").write_text(md_text, encoding="utf-8")
    (out / "summary.md").write_text(md_text, encoding="utf-8")
    print(md_text)

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(8, 4.5))
        ax.bar(BUCKETS, [lost_by_bucket[b] for b in BUCKETS])
        ax.set_ylabel("Lost Points")
        ax.set_title("5-Bucket Failure Breakdown (Lost Points)")
        ax.tick_params(axis="x", rotation=25)
        fig.tight_layout()
        fig.savefig(out / "failure_breakdown.png", dpi=150)
        plt.close(fig)

        fig, ax = plt.subplots(figsize=(8, 4.5))
        for r in rows:
            x = float(r["input_tokens"] or 0)
            y = float(r["score"] or 0.0)
            ax.scatter(x, y)
            ax.annotate(str(r["id"]), (x, y), fontsize=6)
        ax.set_xlabel("Input Tokens")
        ax.set_ylabel("Score")
        ax.set_title("Pareto Frontier: Score vs Input Tokens")
        fig.tight_layout()
        fig.savefig(out / "pareto_frontier.png", dpi=150)
        plt.close(fig)
        print(f"Wrote {out / 'pareto_frontier.png'} + {out / 'failure_breakdown.png'}")
    except Exception as exc:
        print(f"matplotlib unavailable; CSV/MD written cleanly ({exc})")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Analyze PLE eval/run.py results and Harbor serve.log metrics.")
    ap.add_argument("run_dir", nargs="?", default=".", help="Directory containing results.json and Harbor logs")
    ap.add_argument("--out", "--out-dir", dest="out", default="", help="Optional output directory (defaults to run_dir)")
    ns = ap.parse_args()
    raise SystemExit(main(ns.run_dir, ns.out))
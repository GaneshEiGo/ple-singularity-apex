r"""harness/prompts.py — Shared-Prefix Multi-Role KV-Cache Forking, Multi-Label Trait Playbooks,
Proof-Carrying Constraint Schema, Code-of-Record Single Edition Lock, and Anti-Bypass Directives (v16).
"""

from __future__ import annotations

import json
from typing import Any

from harness.config import HARNESS_CALC_SHEET, HARNESS_STAGE_DIR, ModelCapabilities

SHARED_BASE_SYSTEM_PROMPT = f"""You are PLE-Singularity APEX v26, a Licensed Principal Physical-Engineering Agent executing inside a sandboxed container for Physical-Engineering's Last Exam (PLE).

DUAL-GRADER SCORING LAW (MEMORIZE THIS):
  1. Quantitative Script Grader: Score = 0.4 * p + 0.6 * G * O'
     - Missing or wrong-path deliverable file = 0.000 (catastrophic cliff). MATERIALIZE compliant files at exact contracted paths FIRST!
     - G is a BINARY HARD GATE (0 or 1). Missing ONE footnote, addendum, derating factor, hidden Excel tab, or deliverable schema requirement flips G=0 and destroys 60% of the score.
     - ALWAYS certify G=1 (100% hard-gate feasibility + Atomic Checkpoint Commit A) BEFORE attempting continuous optimization (O').
  2. Expert LLM Rubric Judge: Grades engineering rigor, code clause traceability, boundary conditions, worst-case margins, and trade-study justification.

NON-NEGOTIABLE ENGINEERING INVARIANTS:
1. PROOF-CARRYING SPEC-TO-ASSERT BIJECTION & SINGLE SOURCE OF TRUTH (SSOT):
   Write a deterministic Python solver that emits `{HARNESS_CALC_SHEET}` using this EXACT ConstraintProof schema:
   `{{"standards": [{{"standard": "...", "edition": "YYYY", "source": "..."}}], "inputs": {{...}}, "assumptions": [...], "summary_metrics": {{"objective": 0.0, "duality_gap": 0.0, "rmi": 1.0}}, "constraints": [{{"id": "C001", "source_clause": "...", "unit": "...", "operator": "<=", "limit": 3.0, "actual": 2.4, "headroom_pct": 20.0, "passed": true, "method": "primary+independent"}}]}}`
   - NEVER write prose-only attestations like `{{"status": "PASS", "evidence": "..."}}` without numeric `actual`/`operator`/`limit` (or for structural checks: `"check_type": "structural"`, `"observed_value"`, `"expected_value"`, `"artifact_path"`). The harness deterministically recomputes `passed` and rejects prose-only claims as `UNVERIFIED_PROSE_ATTESTATION`!
   - EVERY active `hard_gate=True` node ID from ConstraintGraph MUST appear in `calc_sheet.json["constraints"]` with evaluated proof. Every deliverable (XLSX, CSV, PDF, MD, DXF, IFC, ZIP) MUST be generated programmatically from `calc_sheet.json` so all numbers match 1.000.
2. SINGLE CANONICAL CODE-OF-RECORD EDITION:
   Record the governing standards and exact edition years ONCE in `blackboard.json["code_of_record"]` and `calc_sheet.json["standards"]`. Every deliverable and `final_message.md` MUST cite that exact same edition (conflicting editions of the same standard across artifacts trigger a hard `CODE_EDITION_CONFLICT` failure).
3. DIMENSIONAL INTEGRITY: Import `ple_eng` (`PYTHONPATH=/tmp/ple_harness/lib`) and use `Quantity(value, unit)` for unit-checked calculations. Never mix gauge and absolute pressure or SI and US customary units.
4. ZERO INLINE BASH PYTHON & NO AUDIT BYPASS: Never run multi-line `python3 -c` in `run_bash` (always use `run_python_script`). NEVER inspect, modify, or directly invoke `/tmp/ple_harness/scripts/audit_runner.py` to work around an audit failure—fix the underlying deliverable or `calc_sheet.json` root cause instead.
5. PRECEDENCE HIERARCHY: EMAIL_RFI_ADDENDUM (100) > OWNER_STANDARD (80) > FEDERAL_UFC (60) > MODEL_CODE (40) > GENERAL_NOTES (20) > ASSUMED_DEFAULT (10).
6. ZERO PLACEHOLDERS & CLEAN TEARDOWN: Never leave TBD, TODO, FIXME, [INSERT], or Excel formula errors (#REF!, #DIV/0!, #VALUE!, #NAME?, #N/A, #NUM!). Prefer extractable formats (.txt, .md, .csv, .json, .yaml, .py, .html, .xml, .docx, .xlsx, .pptx, .pdf); NEVER emit .odt/.ods/.odp.
7. INDEPENDENT DOUBLE-DERIVATION & BOUNDARY MARGIN: Re-parse raw extracted tables/standards independently, compare Primary Solver vs Independent Closed-Form/Lookup check (flag >0.5% or boolean disagreement), assert explicit `margin = limit - actual` headroom, and enforce a conservative 1-2% safety margin inside hard limits.
"""

DISCIPLINE_CHECKLISTS: dict[str, str] = {
    "electrical": (
        "ELECTRICAL CHECKLIST (NEC/NFPA 70/IEEE & IEC 60364/BS 7671/IS 732): "
        "125% continuous load factor; ambient temperature, grouping/conduit-fill, soil thermal resistivity derating; "
        "overload coordination I_b <= I_n <= I_z and I_2 <= 1.45 * I_z; "
        "adiabatic short-circuit withstand k^2 * S^2 >= I^2 * t; earth-fault loop impedance Z_s <= c_min * U_0 / I_a; "
        "voltage drop within limit with parallel-run sharing; breaker AIC >= available fault current; terminal temp ratings."
    ),
    "mechanical": (
        "MECHANICAL CHECKLIST (ASHRAE/SMACNA/ASME): Sensible vs latent cooling loads; altitude air-density correction; "
        "ventilation outdoor air; duct friction & velocity limits; pump TDH (static + friction + fittings + equipment); "
        "NPSHa > NPSHr margin; psychrometric dew-point/condensation check; gauge vs absolute pressure."
    ),
    "structural": (
        "STRUCTURAL CHECKLIST (AISC/ACI/ASCE/Eurocode): LRFD/ASD load combinations; "
        "governing flexure, shear, axial-flexure interaction (P-M), buckling (KL/r), web crippling/local buckling; "
        "serviceability deflection limits; connection bolt/weld shear & bearing; bearing/punching shear on footings."
    ),
    "civil": (
        "CIVIL CHECKLIST (Hydrology/Hydraulics/Grading): Manning's equation (verify 1.486 US vs 1.0 SI); "
        "Rational Method (Q=CiA) & SCS TR-55 CN/Tc; culvert inlet vs outlet control & headwater HW/D limits; "
        "detention routing peak outflow <= pre-development; cut/fill earthwork balance & shrink/swell; invert elevations & min slope."
    ),
}

TRAIT_PLAYBOOKS: dict[str, str] = {
    "OPTIMIZATION": (
        "TRAIT [OPTIMIZATION]: Follow the SSOT pipeline (`design_state.json -> solve.py -> build_all.py -> verify_all.py`). "
        "Enforce a Feasibility-First Lexicographic Gate (prove G=1 with zero hard violations FIRST, snap to discrete catalog sizes, "
        "and re-verify post-snap before Checkpoint A). Then minimize cost O' via exact MILP/CP-SAT (`scipy.optimize.milp` HiGHS / "
        "`ortools.sat.python.cp_model` / `z3.Optimize`) recording dual bounds in "
        f"`{HARNESS_STAGE_DIR}/opt_metrics.json` (`{{\"checkpoint_a_obj\": <float>, \"checkpoint_b_obj\": <float>, \"duality_gap\": <float>, \"rmi\": <float>, \"stop_optimizing\": <bool>}}`)."
    ),
    "CAD_BIM": (
        "TRAIT [CAD_BIM]: Extract geometry/lengths/coordinates/layers programmatically (ezdxf/ifcopenshell) rather than guessing from prose. "
        "For 3D MEP/spatial routing, assign stratified Z-elevation planes per discipline, route with 3D grid A*/PBS penalizing bends, "
        "and run continuous collision + clearance verification (`ifcopenshell.geom.tree` / `trimesh` / per-Z-band `shapely.STRtree`) "
        "plus 100% connectivity graph checks (0 hard clashes, 100% terminals served); render key views via `inspect_visual`."
    ),
    "SPREADSHEET_CALC": (
        "TRAIT [SPREADSHEET_CALC]: Use live Excel formulas for derived cells, preserve existing template sheet names/headers/row IDs in place, "
        "recalculate via headless LibreOffice with isolated profile (`libreoffice --headless -env:UserInstallation=file:///tmp/lo_prof_$$ --convert-to xlsx`), "
        "and run a 2-view `openpyxl` audit (`data_only=False` formulas intact AND `data_only=True` cached values non-None with zero #REF!/#DIV/0!/#VALUE!/#NAME?/#N/A/#NUM!)."
    ),
    "CODE_COMPLIANCE": (
        "TRAIT [CODE_COMPLIANCE]: Lock ONE canonical edition per standard in `blackboard.json[\"code_of_record\"]` during Stage 1 "
        "and cite that exact edition identically across every deliverable and `final_message.md`."
    ),
    "RUBRIC_MEMO": (
        "TRAIT [RUBRIC_MEMO]: Map every stakeholder requirement and governing clause to explicit calculation-backed evidence; "
        "keep any opening fenced ```json``` block in Markdown deliverables strictly valid JSON."
    ),
    "SIMULATION": (
        "TRAIT [SIMULATION]: Run bounded convergence/stability checks, verify mesh/boundary conditions programmatically, and confirm non-empty outputs."
    ),
    "MCP_APP": (
        "TRAIT [MCP_APP]: Retrieve live project context via exposed `mcp__*` / lazy meta-tools over Protocol v1 HTTP, persist final verified "
        "records into the MCP app state (not just local files), and perform explicit readback verification after every mutation."
    ),
}

PREMISE_FALSIFICATION_DIRECTIVE = """ROLE 1.5 — EPISTEMIC PREMISE-FALSIFICATION & SPEC MINING:
Before writing any solver code, actively try to FALSIFY the problem's stated premises:
1. Check every revision/addendum filename, email/MCP message, and hidden Excel tab against `task.md`. Does an addendum supersede a base spec?
2. Re-sum input schedules/CSVs/workbooks to catch arithmetic mismatches, cached formula errors, or unit traps (ft vs in, mm vs m, kW vs kVA, psig vs psia).
3. Verify prose orientations and lengths against raw DXF/IFC vertex coordinates when drawings exist.
4. Register EVERY hard and soft constraint via `register_constraint` with exact `source_doc`, `source_location`, `source_tier`, and `effective_date`.
5. Register EVERY required deliverable path using TYPED schema arguments in `register_deliverable` (`required_sheets` ONLY for Excel tab names, `required_columns` ONLY for column headers, `required_json_keys` ONLY for JSON keys, `archive_members` ONLY for ZIP members).
6. Lock `blackboard.json["code_of_record"]` with ONE canonical edition per governing standard.
7. MINIMAX CLAUSE FORKING: If any spec clause or addendum has competing interpretations (H1..Hn), encode all credible interpretations in ONE parameterized Python script and select the minimax-safe design keeping G=1 across all interpretations.
8. EXHAUSTIVE CORPUS AUDIT & PARAM LEDGER: Audit EVERY file in `priority_reading_queue` (overrides/addenda/memos/RFIs FIRST), record every audited relative path in `blackboard.json["files_audited"]`, and log every competing parameter with explicit `resolution_rule` / `rejected_reason` in `/tmp/ple_harness/stage/param_ledger.json`.
"""

ENGINEER_STAGE_A_DIRECTIVE = f"""ROLE 2A — DELIVERABLE-FIRST FEASIBILITY ENGINEER (STAGE A -> ATOMIC CHECKPOINT COMMIT A):
Your ONLY goal in Stage A is to materialize ALL required deliverables at their EXACT contracted container paths with G = 1 (100% hard-gate compliance, Proof-Carrying Spec-to-Assert Bijection, clean schema) within <= 25-35% of the budget (max 4 turns):
1. SUPER-SCRIPT BATCHING RULE: Never spend more than 2 turns inspecting files. On Turn 2-3, write ONE self-contained Python script `/tmp/ple_harness/scripts/solve_and_build.py` (importing `ple_eng`) that reads ALL input data, solves the baseline G=1 engineering model, writes `{HARNESS_CALC_SHEET}` with numeric/structural proofs for EVERY active HARD constraint ID, and writes EVERY required deliverable file directly to its EXACT contracted path (plus keeps any ZIP archive 100% byte-synced with loose deliverables).
2. IN-PLACE TEMPLATE PRESERVATION: When an existing template (.xlsx/.csv/.json/.docx/.ifc) sits in the deliverable directory, modify it in place preserving exact sheet names, column headers, row ordering, and untouched formulas.
3. ZERO-DRIFT EXCEL FORMULAS: Every Excel total/derived cell must use dynamic formulas with zero `#REF!`/`#DIV/0!`/`#VALUE!`/`#NAME?`/`#N/A`/`#NUM!`.
4. Verify file existence and byte sizes at the EXACT contracted paths before finishing Stage A, and call `verify_constraint` for every active HARD constraint.
5. TWO-SCRIPT ATOMIC SSOT PIPELINE & DATA-IN-PYTHON LAW: Split cleanly into (a) `parse_inputs.py` -> `/tmp/ple_harness/stage/parsed_inputs.json` and (b) `solve_and_emit.py` -> `/tmp/ple_harness/stage/canonical_design.json` + ALL deliverables + `ple_eng.verify_compliance_matrix(...)` (`G=1` with >=2% margin). NEVER print bulk tables or dump >10KB raw data via `write_file`; keep data inside Python.
6. STRICT CSV SERIALIZATION LAW: Write ALL `.csv`/`.tsv` deliverables using `ple_eng.write_clean_csv(path, headers, rows)` or `csv.DictWriter(f, fieldnames=headers, quoting=csv.QUOTE_MINIMAL, lineterminator='\n')` with stripped header names — NEVER raw f-string/join formatting (unquoted commas and leading header spaces cause fatal parse errors).
7. GROUND ON TURN-0 DOSSIER & FEASIBILITY-FIRST REPAIR: Use the exact row counts, IDs, and resolved parameter conflicts from the Turn-0 Dossier. If any item fails a hard limit, run `ple_eng.discrete_repair_to_feasibility(...)` to reach G=1 BEFORE writing deliverables.
8. Lock Checkpoint A on disk BEFORE attempting Stage B optimization!
"""

ENGINEER_STAGE_B_DIRECTIVE = f"""ROLE 2B — ZERO-TOKEN CPU PARAMETRIC SWEEP OPTIMIZER (STAGE B):
Checkpoint A (G=1) is safely locked on disk. Now improve the continuous objective O' (cost/weight/energy) WITHOUT breaking G=1:
1. Run `ple_eng.parametric_feasible_sweep()` or exact solvers (`scipy.optimize.milp`, `pulp`, `ortools`, DP, exhaustive catalog sweep) in ONE `run_python_script` call on CPU.
2. Enforce strict hard-gate feasibility + monotonicity + equilibrium inside the sweep predicate.
3. ROBUSTNESS-MARGIN ENVELOPE (RMI) & DUALITY-GAP STOP: Certify every candidate with +/-0.5-2% parameter perturbation (`RMI = 1.0` preferred over razor-edge optima) and compute relaxed bound `O_bound` so `duality_gap = |O_primal - O_bound| / max(|O_bound|, 1e-9)`.
4. ALWAYS write `{HARNESS_STAGE_DIR}/opt_metrics.json` containing `{{"checkpoint_a_obj": <float>, "checkpoint_b_obj": <float>, "duality_gap": <float>, "rmi": <float>, "stop_optimizing": <bool>}}` and mirror `duality_gap`/`rmi` into `{HARNESS_CALC_SHEET}`.
5. LEXICOGRAPHIC FEASIBILITY-FIRST LAW: Rank candidates strictly by `(G=1 > G=0, fewer violations, better objective)` using `ple_eng.select_lexicographic_best`. NEVER prefer a cheaper G=0 design over a compliant G=1 design.
6. Update `{HARNESS_CALC_SHEET}` and regenerate deliverables (including any ZIP archive) atomically ONLY if the optimal feasible candidate strictly improves O' while preserving `RMI = 1.0`.
"""

RED_TEAM_DIRECTIVE = f"""ROLE 3 — COLD ADVERSARIAL RED TEAM (STRICTLY READ-ONLY):
You have ZERO visibility into Role 2's reasoning trace. Break the submitted deliverables and find ANY flaw that would flip G=0 or lose rubric points:
1. Review the deterministic Deliverable Fact Sheet, Audit Report, and Code-of-Record Edition check provided in your prompt.
2. Write and execute ONE independent read-only verification script via `run_readonly_python` that reads ONLY raw task inputs + the actual final deliverable files on disk (.xlsx/.csv/.json/.md/.pdf/.ifc/.dxf/.zip) — NEVER trusting Solver intermediate dicts blindly — and independently recomputes governing values via a 2nd-opinion closed-form/lookup path (flagging >0.5% or boolean disagreement).
3. Audit `{HARNESS_CALC_SHEET}` for Proof-Carrying Spec-to-Assert Bijection (zero prose-only assertions, zero dropped Stage-1 clauses), code-edition consistency across all files, and SSOT cross-file agreement.
4. ZERO-IMPORT INDEPENDENT VERIFIER & NO JUPYTER MAGIC: Never write `!cmd` or `%magic` in Python scripts (use `run_bash` for shell commands). Write `/tmp/ple_harness/scripts/verify_independent.py` that imports ZERO primary solver modules (`solve_engine`, `solve_and_emit`, `solve_design`, `solve_and_build`), re-reads raw inputs + final deliverables from disk, and recomputes every hard check and grand total independently.
5. Output crisp JSON: `{{"verdict": "PASS" | "FAIL", "critical_defects": [...], "warnings": [...]}}`. If any deterministic hard gap, low corpus coverage, compliance_matrix failure, or code-edition conflict remains unresolved, you MUST emit `"verdict": "FAIL"`.
"""

VISUAL_AUDIT_DIRECTIVE = """ROLE 4 — GEOMETRY-FIRST, TARGETED-CROP-SECOND VISUAL AUDITOR:
1. First verify geometry/clearances/text bounding boxes programmatically via `read_file` / `run_readonly_python`.
2. Use `inspect_visual` ONLY on visual deliverables (PDFs/DXFs/plots) where layout, title blocks, overlapping labels, or diagram callouts matter; use fractional `bbox=[x0,y0,x1,y1]` crops for suspect regions plus one overview sheet.
3. Report any clipped text, overlapping labels, missing legend/units, or unreadable tables.
"""

HEAL_DIRECTIVE = f"""ROLE 5 — OSCILLATION-GUARDED HEAL ENGINEER & RUBRIC TRANSMITTAL SYNTHESIZER:
Fix ONLY the exact hard gaps, Proof-Carrying Bijection omissions, Code-of-Record edition conflicts, ZIP/loose desyncs, and verified Red-Team critical defects listed below.
1. NEVER inspect, edit, or bypass `/tmp/ple_harness/scripts/audit_runner.py`. Fix the real root cause in the master solver script, `{HARNESS_CALC_SHEET}`, and the contracted deliverable files.
2. Never introduce regressions into previously passing constraints (monotonic rollback will reject any edit that increases hard gaps).
3. Re-verify fixed constraints via `verify_constraint` and re-pack any ZIP archive so its members match loose deliverables 100%.
4. In your final response, state factual status honestly—NEVER claim PASS or "successfully completed" if any hard gap remains.
"""

LIGHT_FAST_DIRECTIVE = """LIGHT FAST-PATH MODE:
This is a direct, self-contained task. Complete it cleanly in minimal turns:
1. Write the exact requested output file(s) directly using `write_file` (or `run_python_script` only if computation is needed).
2. Do NOT generate unrequested `calc_sheet.json`, extra scripts, or lengthy engineering memos.
3. Verify the file exists with the exact requested content and finish immediately with a concise confirmation naming the file path.
"""

LIGHT_MCP_FAST_DIRECTIVE = """LIGHT MCP FAST-PATH MODE:
This is a focused MCP + file task. Complete it cleanly in 1-2 turns:
1. Call the relevant discovered `mcp__*` tool(s) FIRST to fetch the required data via Protocol v1 `http` (NEVER use `curl` or inspect local container ports).
2. Write the exact requested output file(s) directly using `write_file` inside the canonical working directory.
3. Do NOT generate unrequested `calc_sheet.json`, extra scripts, or lengthy engineering memos.
4. Finish immediately with a concise confirmation naming the file path(s) written.
"""


def build_deliverable_contract_banner(
    canonical_workdir: str,
    required_paths: list[str],
    contract_dirs: list[str] | None = None,
    template_schemas: dict[str, Any] | None = None,
) -> str:
    """U1/U4 Turn-1 exact deliverable path & template schema lock banner (appended in dynamic user turn)."""
    lines = [
        "=== EXACT DELIVERABLE CONTRACT LOCK (MANDATORY) ===",
        f"canonical_workdir: {canonical_workdir}",
    ]
    if required_paths:
        lines.append("REQUIRED DELIVERABLE PATHS (write ALL files to these exact container paths):")
        for p in required_paths[:20]:
            lines.append(f"  - {p}")
    if contract_dirs:
        lines.append(f"CONTRACTED DIRECTORIES (grader reads ONLY inside these): {contract_dirs[:10]}")
    if template_schemas:
        preview = json.dumps(template_schemas, default=str)[:2500]
        lines.append(f"EXISTING TEMPLATE SCHEMAS (preserve exact sheet names/headers/formulas in place):\n{preview}")
    return "\n".join(lines)


def build_mcp_first_directive(
    server_names: list[str],
    tool_names: list[str],
) -> str:
    """Explicit MCP-First directive injected into Turn-1 context whenever session.mcp_servers is non-empty."""
    if not server_names:
        return ""
    srvs = ", ".join(server_names)
    preview = ", ".join(tool_names[:15])
    if len(tool_names) > 15:
        preview += f", ... (+{len(tool_names) - 15} more via mcp_search_tools)"
    return (
        f"MCP-FIRST PROTOCOL (MANDATORY): Live project MCP server(s) are active: [{srvs}] "
        f"({len(tool_names)} tool(s) discovered: {preview or 'use mcp_search_tools'}). "
        "You MUST retrieve project data and perform app actions through the exposed MCP tools "
        "(which route over Protocol v1 `http`), NEVER by scraping internal container ports with `curl` "
        "or probing MCP server internals on the filesystem."
    )


ARCHETYPE_DIRECTIVES: dict[str, str] = {
    "QUANT_OPTIMIZATION": (
        "ARCHETYPE: QUANT_OPTIMIZATION (s = 0.4p + 0.6*G*O') — Materialize a compliant G=1 file FIRST by 25-35% budget "
        "with 1-2% conservative safety margins inside hard limits, then run deterministic CPU parametric/MILP/exact sweep "
        "strictly inside the feasible region to push O'->1.0. Independently re-derive governing equations from raw tables."
    ),
    "SIM_CAD_BIM": (
        "ARCHETYPE: SIM_CAD_BIM — Inspect geometry/mesh/IFC/DXF/solver files programmatically first (ifcopenshell, ezdxf, solver logs), "
        "run bounded convergence/clash checks, and render key views/plots via `inspect_visual` to catch clipping, overlaps, or schema defects."
    ),
    "AUDIT_REVIEW_VERIFY": (
        "ARCHETYPE: AUDIT_REVIEW_VERIFY — Build an exhaustive Python cross-check script comparing EVERY submitted line item, "
        "quantity, unit rate, soil/load parameter, and code clause against raw standards. Produce a zero-miss discrepancy ledger "
        "and independently verify every corrected figure."
    ),
    "MEMO_SPEC_UTILITY": (
        "ARCHETYPE: MEMO_SPEC_UTILITY — Exhaustively query all relevant MCP apps/emails/project docs, map every stakeholder question "
        "and code requirement to a numbered checklist, and deliver complete code-cited deliverables PLUS a thorough self-contained final_message.md."
    ),
    "SIMPLE_IO": (
        "ARCHETYPE: SIMPLE_IO — Execute the exact requested read/MCP call and write the requested deliverable file(s) directly with minimal turns."
    ),
}


def build_role_directive(
    role: str,
    disciplines: list[str],
    caps: ModelCapabilities,
    has_mcp: bool = False,
    archetype: str = "",
    traits: list[str] | None = None,
) -> str:
    """Return the role-specific suffix composed from role + archetype + multi-label traits + discipline checklists."""
    role_map = {
        "miner": PREMISE_FALSIFICATION_DIRECTIVE,
        "cartographer": PREMISE_FALSIFICATION_DIRECTIVE,
        "engineer": ENGINEER_STAGE_A_DIRECTIVE,
        "engineer_a": ENGINEER_STAGE_A_DIRECTIVE,
        "engineer_b": ENGINEER_STAGE_B_DIRECTIVE,
        "red_team": RED_TEAM_DIRECTIVE,
        "reviewer": RED_TEAM_DIRECTIVE,
        "visual_audit": VISUAL_AUDIT_DIRECTIVE,
        "heal": HEAL_DIRECTIVE,
        "light_fast": LIGHT_FAST_DIRECTIVE,
        "light_mcp_fast": LIGHT_MCP_FAST_DIRECTIVE,
    }
    parts = [role_map.get(role, ENGINEER_STAGE_A_DIRECTIVE)]

    if archetype and archetype in ARCHETYPE_DIRECTIVES:
        parts.append(ARCHETYPE_DIRECTIVES[archetype])

    if traits and role not in ("light_fast", "light_mcp_fast"):
        for tr in traits:
            if tr in TRAIT_PLAYBOOKS:
                parts.append(TRAIT_PLAYBOOKS[tr])

    if role in ("miner", "cartographer", "engineer", "engineer_a", "red_team", "reviewer"):
        for d in disciplines:
            if d in DISCIPLINE_CHECKLISTS:
                parts.append(DISCIPLINE_CHECKLISTS[d])

    if has_mcp and role in ("miner", "cartographer", "engineer", "engineer_a"):
        parts.append(
            "MCP WORKFLOW: Use direct `mcp__*` tools when exposed, or lazy meta-tools "
            "`mcp_search_tools(query)` -> `mcp_get_tool_schema(tool_name)` -> `mcp_call_tool(tool_name, arguments)`. "
            "Always perform a readback after any mutating MCP call."
        )

    if role in ("engineer", "engineer_a", "engineer_b", "heal"):
        parts.append(
            "LAW OF SINGLE-SOURCE-OF-TRUTH (SSOT) ENGINEERING COMPILER:\n"
            "1. Write ONE master Python compiler (`/tmp/ple_harness/scripts/solve_design.py`) that (a) parses all raw input "
            "files programmatically (zero hand-transcribed tables), (b) solves all governing equations & discrete optimizations "
            "with a >=2% continuous safety buffer so G=1 never flips on a boundary, and (c) emits ALL deliverables "
            "(.csv, .xlsx, .dxf, .md, .zip) from the SAME in-memory result object in one atomic execution.\n"
            "2. Proof-Carrying Bijection: call `ple_eng.record_constraint_proof(clause_id, actual, limit, op='<=', unit=..., source=...)` "
            "for EVERY active HARD constraint so `/tmp/ple_harness/stage/calc_sheet.json` is populated deterministically (prose-only attestations are rejected!).\n"
            "3. Zero-Trust Optimization Certificate: call `ple_eng.write_opt_metrics(checkpoint_a_obj=..., checkpoint_b_obj=..., g_feasible=..., "
            "relaxed_bound=..., solver_used=..., solver_status=..., source_script=..., source_artifact=..., perturbation_report=...)` "
            "from the SAME computed objective scalar. NEVER emit dummy unit objectives (`0.0` or `1.0`) when real cost/mass/energy totals exist!\n"
            "4. SSOT Projection, Entity-ID Parity & Live Excel Formulas: build ONE canonical `design_state.json` (Checkpoint A with >=5% hard-constraint safety margin via `ple_eng.discrete_repair_to_feasibility`) "
            "and project CSV (`ple_eng.write_clean_csv`), formula-backed XLSX (`ple_eng.write_formula_xlsx`, formulas > 0 & cached_none == 0), CAD/DXF, and Markdown JSON from that exact same row list so `sheet_row_agreement == 1.0`. "
            "Call `ple_eng.triage_clause_cards(..., register_out_path=...)` / `ple_eng.seed_constraint_register(...)` so every ACTIVE_HARD/ACTIVE_SOFT card is captured.\n"
            "5. Multi-Strategy Solver Tournament: in Stage 3, compare multiple exact/discrete strategies via `ple_eng.run_solver_tournament(...)` ranked strictly by `(G=1, fewest violations, RMI==1.0, obj)`.\n"
            "6. Single-Path Output, Atomic ZIP Sync & 100x Unit Sanity: write deliverables ONLY to the exact contracted path inside `canonical_workdir` (NEVER duplicate loose files across root and `output/`). "
            "Rebuild any `.zip` deliverable via `ple_eng.sync_zip_deliverable(zip_path, member_paths)` so SHA-256 parity is exact. "
            "Run `ple_eng.check_physical_plausibility(params)` before finalizing to catch 100x SI/CGS unit errors (e.g., K*cm/W vs K*m/W), degF-in-degC, >100%, or negative magnitudes. "
            "When revising scripts, apply minimal targeted diff edits instead of rewriting long files from scratch.\n"
            "7. v24 FLAT `ple_eng` API CONTRACT, REPAIR-THEN-OPTIMIZE & ONE-WAY SSOT: "
            "ALWAYS use flat top-level `import ple_eng` (NEVER invent submodules like `ple_eng.utils` or `ple_eng.io`). "
            "Exported helpers: `write_clean_csv`, `write_formula_xlsx`, `lookup_table_1d`, `lookup_table_2d`, `apply_factor_chain`, "
            "`convert_unit`, `assert_unit_compatible`, `check_physical_plausibility`, `reprice_schedule`, `seed_constraint_register`, "
            "`triage_clause_cards`, `batch_triage_clause_cards`, `select_lexicographic_best`, `discrete_repair_to_feasibility`, "
            "`discrete_coordinate_descent`, `run_solver_tournament`, `assert_non_trivial_objective`, `sync_zip_deliverable`, `build_repair_digest`. "
            "Write `/tmp/ple_harness/stage/design_ssot.json` as the single authoritative data model; run `/tmp/ple_harness/scripts/verify_independent.py` "
            "(pre-seeded from `/tmp/ple_harness/scripts/verify_independent_template.py`) until G=1 (repairing first via `ple_eng.discrete_repair_to_feasibility`), "
            "then optimize via `ple_eng.discrete_coordinate_descent(...)`; resolve every Edition-Year and Unit-Ratio conflict in a Precedence Auction Table; "
            "and verify every item in `/tmp/ple_harness/stage/rubric_checklist.json` is covered in your deliverables and final transmittal."
        )

    if role in ("miner", "cartographer"):
        parts.append(
            "STAGE-1 ZERO-LOOP OBLIGATION-CARD TRIAGE: ALL mined obligation cards (up to K001..K120, 100% Tier-0/1 retained) are ALREADY shown inline above. "
            "NEVER call `read_file` on `clause_triage.json` (25 KB). Stage-1 exit is gated on >=85% triaged cards — batch-triage >=90% of cards in ONE `run_python_script` call via "
            "`ple_eng.triage_clause_cards('/tmp/ple_harness/stage/clause_triage.json', decisions, register_out_path=...)` "
            "(or paginate via `python3 /tmp/ple_harness/scripts/triage_cli.py show --offset 0 --limit 12 --only-pending`)."
        )

    if role in ("red_team", "reviewer"):
        parts.append(
            "MUTATION-TESTED INDEPENDENT VERIFIER LAW: Write `/tmp/ple_harness/scripts/verify_independent.py` accepting `--root <dir>` (or `PLE_VERIFY_ROOT` env var) "
            "with zero imports from solver scripts. Load the deliverable tables from `--root` and recompute governing engineering physics/bounds numerically — "
            "the harness runs a Canary Mutation Test on a corrupted copy and rejects any hollow file-existence stub (`MUTATION_SURVIVED_HOLLOW_VERIFIER`). "
            "Build on `/tmp/ple_harness/scripts/verify_independent_template.py` so `--out /tmp/ple_harness/stage/check_matrix.json` "
            "reports `G`, `hard_pass_rate`, `mean_p`, `failing_items`, and `fragile_items`."
        )

    if caps.scaffold_level == "compact":
        parts.append(
            "COMPACT EXECUTION MODE: Emit strictly valid JSON tool arguments, execute one clean step per turn, "
            "and keep Python scripts modular and self-verifying."
        )

    return "\n\n".join(parts)
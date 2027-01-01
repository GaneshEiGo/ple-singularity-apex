r"""harness/physics_kernel.py — Level 2 ConstraintGraph, Dimensional Physics Kernel, and Checkpoint B Convergence Helpers (v10.2).

Unifies engineering constraint tracking (`ConstraintGraph`) with the container-side dimensional physics kernel (`PHYSICS_KERNEL_SOURCE`) and Checkpoint B early-stop math.
"""

from __future__ import annotations


import os
from dataclasses import asdict, dataclass, field
from enum import IntEnum
from typing import Any


class AuthorityTier(IntEnum):
    ASSUMED_DEFAULT = 10
    GENERAL_NOTES = 20
    MODEL_CODE = 40
    FEDERAL_UFC = 60
    OWNER_STANDARD = 80
    EMAIL_RFI_ADDENDUM = 100

    @classmethod
    def parse(cls, value: str | int | None) -> "AuthorityTier":
        if isinstance(value, cls):
            return value
        if isinstance(value, int):
            for m in cls:
                if m.value == value:
                    return m
            return cls.MODEL_CODE
        s = str(value or "").strip().upper()
        table = {
            "EMAIL": cls.EMAIL_RFI_ADDENDUM, "RFI": cls.EMAIL_RFI_ADDENDUM, "ADDENDUM": cls.EMAIL_RFI_ADDENDUM,
            "EMAIL_RFI_ADDENDUM": cls.EMAIL_RFI_ADDENDUM,
            "OWNER": cls.OWNER_STANDARD, "OWNER_STANDARD": cls.OWNER_STANDARD, "EDS": cls.OWNER_STANDARD,
            "UFC": cls.FEDERAL_UFC, "FEDERAL": cls.FEDERAL_UFC, "FEDERAL_UFC": cls.FEDERAL_UFC,
            "CODE": cls.MODEL_CODE, "MODEL_CODE": cls.MODEL_CODE, "NEC": cls.MODEL_CODE, "ACI": cls.MODEL_CODE,
            "AISC": cls.MODEL_CODE, "ASHRAE": cls.MODEL_CODE, "IBC": cls.MODEL_CODE,
            "NOTES": cls.GENERAL_NOTES, "GENERAL_NOTES": cls.GENERAL_NOTES,
            "DEFAULT": cls.ASSUMED_DEFAULT, "ASSUMED_DEFAULT": cls.ASSUMED_DEFAULT,
        }
        return table.get(s, cls.MODEL_CODE)


@dataclass
class ConstraintNode:
    id: str
    discipline: str
    parameter: str
    operator: str
    value: Any
    units: str = ""
    hard_gate: bool = True
    source_doc: str = ""
    source_location: str = ""
    source_tier: AuthorityTier = AuthorityTier.MODEL_CODE
    effective_date: str = ""
    supersedes_ids: list[str] = field(default_factory=list)
    verification_expr: str = ""
    status: str = "ACTIVE"  # "ACTIVE" | "SUPERSEDED" | "CONFLICT_EQUAL_RANK"
    verified: bool = False
    verification_evidence: str = ""


@dataclass
class DeliverableSpec:
    canonical_path: str
    format: str = ""
    required_columns_or_sheets: list[str] = field(default_factory=list)
    schema_rules: str = ""
    verified_sha256: str = ""


@dataclass
class AnomalyAlert:
    code: str
    severity: str  # "HARD" | "WARNING"
    message: str
    related_ids: list[str] = field(default_factory=list)


UNIT_TRAP_RATIOS = (10.0, 1000.0, 3.28084, 25.4, 0.1, 0.001, 0.3048, 0.03937)


class ConstraintGraph:
    """Precedence-aware requirement graph with over-constraint detection and negative-space scanning."""

    def __init__(self) -> None:
        self.nodes: dict[str, ConstraintNode] = {}
        self.deliverables: dict[str, DeliverableSpec] = {}
        self.files_ingested: set[str] = set()
        self.conflicts_log: list[dict[str, Any]] = []
        self._seq = 0

    def mark_ingested(self, path: str, is_complete: bool) -> None:
        if is_complete and path:
            self.files_ingested.add(os.path.normpath(path))

    def add_or_reconcile(
        self,
        discipline: str,
        parameter: str,
        operator: str,
        value: Any,
        units: str = "",
        hard_gate: bool = True,
        source_doc: str = "",
        source_location: str = "",
        source_tier: str | int | AuthorityTier = AuthorityTier.MODEL_CODE,
        effective_date: str = "",
        verification_expr: str = "",
        node_id: str | None = None,
    ) -> ConstraintNode:
        cid = node_id or f"C{self._seq + 1:03d}"
        self._seq += 1
        node = ConstraintNode(
            id=cid,
            discipline=(discipline or "general").strip().lower(),
            parameter=(parameter or "").strip().lower(),
            operator=(operator or "==").strip(),
            value=value,
            units=(units or "").strip(),
            hard_gate=bool(hard_gate),
            source_doc=os.path.normpath(source_doc) if source_doc else "",
            source_location=(source_location or "").strip(),
            source_tier=AuthorityTier.parse(source_tier),
            effective_date=(effective_date or "").strip(),
            verification_expr=(verification_expr or "").strip(),
        )
        self.nodes[cid] = node
        if node.parameter:
            self._reconcile_group(node.discipline, node.parameter, node.operator)
        return node

    def _reconcile_group(self, discipline: str, parameter: str, operator: str) -> None:
        """Supersede lower-tier conflicts on the same (discipline, parameter, operator) while keeping <=/>= pairs."""
        group = [
            n for n in self.nodes.values()
            if n.discipline == discipline and n.parameter == parameter and n.operator == operator
        ]
        if len(group) <= 1:
            return
        max_tier = max(int(n.source_tier) for n in group)
        top = [n for n in group if int(n.source_tier) == max_tier]
        distinct_vals = {(str(n.value), n.units) for n in top}

        if len(top) > 1 and len(distinct_vals) > 1:
            dates = [n.effective_date for n in top]
            if all(dates) and len(set(dates)) == len(top):
                top.sort(key=lambda n: n.effective_date, reverse=True)
                winner = top[0]
                winner.status = "ACTIVE"
                for loser in group:
                    if loser.id != winner.id:
                        loser.status = "SUPERSEDED"
                        if loser.id not in winner.supersedes_ids:
                            winner.supersedes_ids.append(loser.id)
            else:
                for n in top:
                    n.status = "CONFLICT_EQUAL_RANK"
                for loser in group:
                    if int(loser.source_tier) < max_tier:
                        loser.status = "SUPERSEDED"
                self.conflicts_log.append({"equal_rank_ids": [n.id for n in top], "parameter": parameter})
            return

        winner = top[-1]
        winner.status = "ACTIVE"
        for loser in group:
            if loser.id != winner.id:
                loser.status = "SUPERSEDED"
                if loser.id not in winner.supersedes_ids:
                    winner.supersedes_ids.append(loser.id)

    def check_over_constrained(self) -> list[AnomalyAlert]:
        """v9.0 Mathematical Feasibility Pre-Check: detect min_val > max_val on same parameter."""
        bounds: dict[tuple[str, str, str], dict[str, tuple[float, str]]] = {}
        for n in self.active_nodes():
            if not isinstance(n.value, (int, float)):
                continue
            key = (n.discipline, n.parameter, n.units)
            slot = bounds.setdefault(key, {})
            if n.operator in (">=", ">"):
                prev = slot.get("min")
                if prev is None or float(n.value) > prev[0]:
                    slot["min"] = (float(n.value), n.id)
            elif n.operator in ("<=", "<"):
                prev = slot.get("max")
                if prev is None or float(n.value) < prev[0]:
                    slot["max"] = (float(n.value), n.id)

        alerts: list[AnomalyAlert] = []
        for (disc, param, units), slot in bounds.items():
            if "min" in slot and "max" in slot and slot["min"][0] > slot["max"][0] + 1e-9:
                alerts.append(AnomalyAlert(
                    code="OVER_CONSTRAINED_SPEC",
                    severity="HARD",
                    message=(
                        f"Over-constrained parameter {disc}.{param}: min={slot['min'][0]} {units} "
                        f"({slot['min'][1]}) > max={slot['max'][0]} {units} ({slot['max'][1]}). "
                        "Search corpus for an exception clause (e.g., NEC 240.4(B) or addendum)!"
                    ),
                    related_ids=[slot["min"][1], slot["max"][1]],
                ))
        return alerts

    def verify_node(self, node_id: str, evidence: str, passed: bool = True) -> bool:
        n = self.nodes.get(node_id)
        if not n:
            return False
        n.verified = bool(passed)
        n.verification_evidence = evidence.strip()
        return True

    def register_deliverable(
        self,
        canonical_path: str,
        fmt: str = "",
        required_columns_or_sheets: list[str] | None = None,
        schema_rules: str = "",
    ) -> DeliverableSpec:
        norm = os.path.normpath(canonical_path)
        spec = DeliverableSpec(
            canonical_path=norm,
            format=fmt or os.path.splitext(norm)[1].lstrip(".").lower(),
            required_columns_or_sheets=list(required_columns_or_sheets or []),
            schema_rules=schema_rules,
        )
        self.deliverables[norm] = spec
        return spec

    def active_nodes(self, hard_only: bool = False) -> list[ConstraintNode]:
        out = [n for n in self.nodes.values() if n.status != "SUPERSEDED"]
        return [n for n in out if n.hard_gate] if hard_only else out

    def equal_rank_conflicts(self) -> list[ConstraintNode]:
        return [n for n in self.nodes.values() if n.status == "CONFLICT_EQUAL_RANK"]

    def scan_negative_space(
        self,
        corpus_files: list[str],
        hidden_tabs: list[str] | None = None,
        mcp_threads: list[str] | None = None,
    ) -> list[str]:
        cited_full = {os.path.normpath(n.source_doc) for n in self.nodes.values() if n.source_doc}
        cited_base = {os.path.basename(n.source_doc) for n in self.nodes.values() if n.source_doc}
        cited_locs = {n.source_location.lower() for n in self.nodes.values() if n.source_location}
        uncited: list[str] = []
        for f in corpus_files:
            norm = os.path.normpath(f)
            if norm not in cited_full and os.path.basename(norm) not in cited_base:
                uncited.append(norm)
        for tab in (hidden_tabs or []):
            if not any(tab.lower() in loc for loc in cited_locs):
                uncited.append(f"HIDDEN_TAB:{tab}")
        for th in (mcp_threads or []):
            if not any(th.lower() in loc for loc in cited_locs) and th not in cited_base:
                uncited.append(f"MCP_THREAD:{th}")
        return uncited

    def detect_engineering_anomalies(self, master_solution: dict[str, Any] | None = None) -> list[AnomalyAlert]:
        alerts = list(self.check_over_constrained())
        sol = master_solution or {}

        proposed = sol.get("proposed_cost")
        reference = sol.get("reference_cost") or sol.get("baseline_cost")
        if isinstance(proposed, (int, float)) and isinstance(reference, (int, float)) and reference > 0:
            ratio = float(proposed) / float(reference)
            if ratio < 0.92:
                alerts.append(AnomalyAlert(
                    code="UNDER_DESIGN_COST_TRAP",
                    severity="WARNING",
                    message=f"Proposed cost (${proposed:,.2f}) is {(1.0 - ratio) * 100:.1f}% below reference (${reference:,.2f}). Escalate to Cold Red Team.",
                ))
            for ur in UNIT_TRAP_RATIOS:
                if abs(ratio - ur) / ur < 0.03:
                    alerts.append(AnomalyAlert(
                        code="UNIT_CONVERSION_RATIO_SUSPECT",
                        severity="WARNING",
                        message=f"Proposed/reference ratio ({ratio:.4f}) is within 3% of classic unit factor {ur}x.",
                    ))
                    break

        for elem, dc in (sol.get("utilizations") or {}).items():
            if not isinstance(dc, (int, float)):
                continue
            if dc > 1.0 + 1e-6:
                alerts.append(AnomalyAlert("HARD_DC_EXCEEDANCE", "HARD", f"Element '{elem}' D/C={dc:.4f} (>1.000 — HARD failure)."))
            elif 0.995 <= dc <= 1.0 + 1e-6:
                alerts.append(AnomalyAlert("RAZOR_THIN_BOUNDARY_DC", "WARNING", f"Element '{elem}' D/C={dc:.4f} in razor-thin band 0.995..1.000."))

        eq = self.equal_rank_conflicts()
        if eq:
            alerts.append(AnomalyAlert("UNRESOLVED_EQUAL_RANK_CONFLICT", "WARNING", f"{len(eq)} equal-rank conflict(s).", [n.id for n in eq]))

        unver = [n for n in self.active_nodes(hard_only=True) if not n.verified]
        if unver:
            alerts.append(AnomalyAlert("UNVERIFIED_HARD_GATES", "HARD", f"{len(unver)} unverified active HARD constraint(s).", [n.id for n in unver[:25]]))
        return alerts

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "nodes": [{**asdict(n), "source_tier": n.source_tier.name} for n in sorted(self.nodes.values(), key=lambda x: x.id)],
            "deliverables": [asdict(d) for d in sorted(self.deliverables.values(), key=lambda x: x.canonical_path)],
            "files_ingested": sorted(self.files_ingested),
            "conflicts_log": self.conflicts_log,
        }

    def render_compact_digest(self) -> str:
        hard = self.active_nodes(hard_only=True)
        soft = [n for n in self.active_nodes() if not n.hard_gate]
        lines = [
            f"FROZEN CONSTRAINT GRAPH SNAPSHOT: {len(hard)} HARD ({sum(1 for n in hard if n.verified)} verified), "
            f"{len(soft)} SOFT, {len(self.equal_rank_conflicts())} equal-rank conflicts, {len(self.deliverables)} deliverables."
        ]
        for n in sorted(hard, key=lambda x: x.id)[:45]:
            st = "PASS" if n.verified else n.status
            src = f" [{os.path.basename(n.source_doc)} {n.source_location}]" if n.source_doc else ""
            lines.append(f"  - [{n.id}][{st}][{n.source_tier.name}] {n.discipline}.{n.parameter} {n.operator} {n.value} {n.units}{src}")
        if self.deliverables:
            lines.append("DELIVERABLES:")
            for d in sorted(self.deliverables.values(), key=lambda x: x.canonical_path):
                lines.append(f"  - {d.canonical_path} ({d.format}) req={d.required_columns_or_sheets}")
        return "\n".join(lines)


# ==============================================================================
# CHECKPOINT B RELATIVE IMPROVEMENT & EARLY-STOP CONVERGENCE
# ==============================================================================

def relative_objective_improvement(objective_a: float, objective_b: float, minimize: bool = True) -> float:
    """Compute relative objective improvement delta_O = (O_A - O_B) / max(|O_A|, 1e-9) when minimizing."""
    denom = max(abs(float(objective_a)), 1e-9)
    delta = (float(objective_a) - float(objective_b)) if minimize else (float(objective_b) - float(objective_a))
    return delta / denom


def should_early_stop_optimization(objective_a: float, objective_b: float, minimize: bool = True, threshold: float = 0.005) -> bool:
    """Return True when optimization gain drops below 0.5% to protect Pareto-frontier cost."""
    return relative_objective_improvement(objective_a, objective_b, minimize=minimize) < threshold



PHYSICS_KERNEL_SOURCE = r'''"""ple_eng.py — Dimensional Type-Enforced Multi-Discipline PE Kernel (PLE-APEX v24)."""

from __future__ import annotations

PLE_ENG_EXPORTS = (
    "write_clean_csv", "write_formula_xlsx", "lookup_table_1d", "lookup_table_2d",
    "apply_factor_chain", "convert_unit", "assert_unit_compatible", "check_physical_plausibility",
    "reprice_schedule", "seed_constraint_register", "triage_clause_cards", "batch_triage_clause_cards",
    "select_lexicographic_best", "discrete_repair_to_feasibility", "discrete_coordinate_descent",
    "worst_item_first_schedule", "build_repair_target_digest", "run_repair_then_optimize",
    "run_solver_tournament", "assert_non_trivial_objective", "sync_zip_deliverable",
    "build_repair_digest", "check_ssot_entity_parity", "verify_compliance_matrix",
    "parametric_feasible_sweep", "Quantity", "DimensionalityError",
)

import itertools
import math
import re
import uuid
from typing import Any, Callable

# ==============================================================================
# 1. DIMENSIONAL TYPE-ENFORCED QUANTITY ENGINE (Catches Unit Bugs at Runtime!)
# ==============================================================================

class DimensionalityError(TypeError):
    """Raised when incompatible physical dimensions or gauge/absolute flags are combined."""


# Dimension tuple: (M, L, T, I, Theta) -> Mass, Length, Time, Current, Temperature
UNIT_SPECS: dict[str, tuple[tuple[int, int, int, int, int], float, bool]] = {
    # (dims, scale_to_SI, is_gauge_or_offset)
    "1": ((0, 0, 0, 0, 0), 1.0, False),
    # Length
    "m": ((0, 1, 0, 0, 0), 1.0, False),
    "mm": ((0, 1, 0, 0, 0), 1e-3, False),
    "ft": ((0, 1, 0, 0, 0), 0.3048, False),
    "kft": ((0, 1, 0, 0, 0), 304.8, False),
    "in": ((0, 1, 0, 0, 0), 0.0254, False),
    # Area
    "m2": ((0, 2, 0, 0, 0), 1.0, False),
    "mm2": ((0, 2, 0, 0, 0), 1e-6, False),
    "ft2": ((0, 2, 0, 0, 0), 0.09290304, False),
    "in2": ((0, 2, 0, 0, 0), 0.00064516, False),
    "kcmil": ((0, 2, 0, 0, 0), 0.506707479e-6, False),
    # Pressure (M L^-1 T^-2)
    "Pa": ((1, -1, -2, 0, 0), 1.0, False),
    "kPa_a": ((1, -1, -2, 0, 0), 1e3, False),
    "kPa_g": ((1, -1, -2, 0, 0), 1e3, True),
    "psia": ((1, -1, -2, 0, 0), 6894.757293, False),
    "psig": ((1, -1, -2, 0, 0), 6894.757293, True),
    "psf": ((1, -1, -2, 0, 0), 47.88025898, False),
    # Force (M L T^-2)
    "N": ((1, 1, -2, 0, 0), 1.0, False),
    "kN": ((1, 1, -2, 0, 0), 1e3, False),
    "lbf": ((1, 1, -2, 0, 0), 4.448221615, False),
    "kip": ((1, 1, -2, 0, 0), 4448.221615, False),
    # Current & Power
    "A": ((0, 0, 0, 1, 0), 1.0, False),
    "W": ((1, 2, -3, 0, 0), 1.0, False),
    "kW": ((1, 2, -3, 0, 0), 1e3, False),
    "BTU/hr": ((1, 2, -3, 0, 0), 0.29307107, False),
    "TR": ((1, 2, -3, 0, 0), 3516.85284, False),
    # Temperature
    "K": ((0, 0, 0, 0, 1), 1.0, False),
    "degR": ((0, 0, 0, 0, 1), 5.0 / 9.0, False),
    "degC": ((0, 0, 0, 0, 1), 1.0, True),
    "degF": ((0, 0, 0, 0, 1), 5.0 / 9.0, True),
    # Velocity & Flow
    "m/s": ((0, 1, -1, 0, 0), 1.0, False),
    "ft/s": ((0, 1, -1, 0, 0), 0.3048, False),
    "m3/s": ((0, 3, -1, 0, 0), 1.0, False),
    "GPM": ((0, 3, -1, 0, 0), 6.30901964e-5, False),
    "CFM": ((0, 3, -1, 0, 0), 0.000471947443, False),
}


class Quantity:
    """Type-enforced physical quantity catching unit/gauge mismatches at Python runtime."""

    def __init__(self, value: float, unit: str = "1", dims: tuple[int, int, int, int, int] | None = None, is_gauge: bool | None = None) -> None:
        self.value = float(value)
        self.unit = unit
        if unit in UNIT_SPECS:
            d, _, g = UNIT_SPECS[unit]
            self.dims = dims if dims is not None else d
            self.is_gauge = g if is_gauge is None else bool(is_gauge)
        else:
            self.dims = dims or (0, 0, 0, 0, 0)
            self.is_gauge = bool(is_gauge)

    def _check_same_unit_add(self, other: "Quantity") -> None:
        if not isinstance(other, Quantity):
            raise DimensionalityError(f"Cannot add Quantity({self.unit}) and raw {type(other).__name__}")
        if self.dims != other.dims:
            raise DimensionalityError(f"Dimension mismatch: {self.unit} {self.dims} vs {other.unit} {other.dims}")
        if self.is_gauge != other.is_gauge:
            raise DimensionalityError(f"Gauge/Absolute mismatch: cannot combine {self.unit} (gauge={self.is_gauge}) with {other.unit} (gauge={other.is_gauge})")
        if self.unit != other.unit:
            raise DimensionalityError(f"Implicit unit mixing forbidden: convert {other.unit} to {self.unit} explicitly first!")

    def __add__(self, other: "Quantity") -> "Quantity":
        self._check_same_unit_add(other)
        return Quantity(self.value + other.value, self.unit, self.dims, self.is_gauge)

    def __sub__(self, other: "Quantity") -> "Quantity":
        self._check_same_unit_add(other)
        return Quantity(self.value - other.value, self.unit, self.dims, self.is_gauge)

    def __mul__(self, other: "Quantity | float | int") -> "Quantity":
        if isinstance(other, (int, float)):
            return Quantity(self.value * float(other), self.unit, self.dims, self.is_gauge)
        if self.is_gauge or other.is_gauge:
            raise DimensionalityError(f"Cannot multiply offset/gauge units ({self.unit} * {other.unit}); convert to absolute SI first.")
        new_dims = tuple(a + b for a, b in zip(self.dims, other.dims))
        return Quantity(self.value * other.value, f"{self.unit}*{other.unit}", new_dims, False)  # type: ignore[arg-type]

    def to(self, target_unit: str, p_atm_pa: float = 101_325.0) -> "Quantity":
        return Quantity(convert_unit(self.value, self.unit, target_unit, p_atm_pa=p_atm_pa), target_unit)


def _convert_unit_core(value: float, from_unit: str, to_unit: str, p_atm_pa: float = 101_325.0) -> float:
    fu, tu = from_unit.strip(), to_unit.strip()
    if fu == tu:
        return float(value)
    temps = {"degC", "degF", "K", "degR"}
    if fu in temps or tu in temps:
        if fu not in temps or tu not in temps:
            raise DimensionalityError(f"Incompatible temperature conversion: {fu} -> {tu}")
        k = (value + 273.15) if fu == "degC" else (((value - 32.0) * 5.0 / 9.0 + 273.15) if fu == "degF" else (value if fu == "K" else value * 5.0 / 9.0))
        if k < 0.0:
            raise ValueError(f"Negative absolute temperature: {k} K")
        return k if tu == "K" else ((k - 273.15) if tu == "degC" else (((k - 273.15) * 9.0 / 5.0 + 32.0) if tu == "degF" else k * 9.0 / 5.0))

    pga = {"psig", "psia", "kPa_g", "kPa_a"}
    if fu in pga or tu in pga:
        if fu not in pga or tu not in pga:
            raise DimensionalityError(f"Incompatible gauge/abs pressure conversion: {fu} -> {tu}")
        patm_psi = p_atm_pa / 6894.757293
        pa_abs = (value + patm_psi) * 6894.757293 if fu == "psig" else (value * 6894.757293 if fu == "psia" else (value * 1e3 + p_atm_pa if fu == "kPa_g" else value * 1e3))
        if pa_abs < 0.0:
            raise ValueError(f"Negative absolute pressure: {pa_abs} Pa")
        return (pa_abs / 6894.757293) if tu == "psia" else ((pa_abs / 6894.757293 - patm_psi) if tu == "psig" else (pa_abs / 1e3 if tu == "kPa_a" else (pa_abs - p_atm_pa) / 1e3))

    if fu not in UNIT_SPECS or tu not in UNIT_SPECS:
        raise DimensionalityError(f"Unknown unit: {fu} -> {tu}")
    df, sf, _ = UNIT_SPECS[fu]
    dt, st, _ = UNIT_SPECS[tu]
    if df != dt:
        raise DimensionalityError(f"Dimension mismatch: {fu} {df} -> {tu} {dt}")
    return float(value) * sf / st


# ==============================================================================
# 2. ZERO-TOKEN PARAMETRIC FEASIBLE SWEEP & CONSERVATION / MONOTONICITY PROOFS
# ==============================================================================

def parametric_feasible_sweep(
    candidates: list[dict[str, Any]],
    hard_gate_fn: Callable[[dict[str, Any]], tuple[bool, float]],
    objective_fn: Callable[[dict[str, Any]], float],
    margin_floor: float = 0.0,
) -> dict[str, Any]:
    """Evaluate 100-10,000 discrete designs in CPU time, filtering strictly for G = 1.000."""
    feasible: list[dict[str, Any]] = []
    for cand in candidates:
        ok, min_margin = hard_gate_fn(cand)
        if ok and min_margin >= margin_floor - 1e-9:
            obj = float(objective_fn(cand))
            feasible.append({"candidate": cand, "objective": obj, "min_margin": round(min_margin, 6)})
    if not feasible:
        raise ValueError(f"Parametric sweep found 0 feasible candidates out of {len(candidates)} (G=0).")
    feasible.sort(key=lambda x: (x["objective"], -x["min_margin"]))
    return {
        "evaluated": len(candidates),
        "feasible_count": len(feasible),
        "best": feasible[0],
        "top_5": feasible[:5],
    }


def verify_monotonicity(
    solver_fn: Callable[[dict[str, float]], float],
    base_inputs: dict[str, float],
    load_keys: list[str],
    delta_frac: float = 0.01,
) -> dict[str, Any]:
    """Perturb each load upward by +1% and verify required capacity/cost is monotonically non-decreasing."""
    base_val = float(solver_fn(dict(base_inputs)))
    violations = []
    for k in load_keys:
        pert = dict(base_inputs)
        pert[k] = float(base_inputs[k]) * (1.0 + delta_frac)
        new_val = float(solver_fn(pert))
        if new_val < base_val - 1e-9:
            violations.append({"key": k, "base": base_val, "perturbed": new_val})
    return {"passed": len(violations) == 0, "base_value": base_val, "violations": violations}


def verify_equilibrium(forces: list[float], moments: list[float] | None = None, tol: float = 1e-3) -> None:
    sf = sum(forces)
    if abs(sf) > tol:
        raise AssertionError(f"Force equilibrium violated: sum(F) = {sf}")
    if moments is not None and abs(sum(moments)) > tol:
        raise AssertionError(f"Moment equilibrium violated: sum(M) = {sum(moments)}")


# ==============================================================================
# 3. ELECTRICAL (NEC / UFC)
# ==============================================================================

def nec_design_current(continuous_a: float, non_continuous_a: float = 0.0) -> float:
    return 1.25 * float(continuous_a) + float(non_continuous_a)


def nec_derated_ampacity(ampacity_90c_a: float, derating_factors: list[float], terminal_cap_a: float, parallel_sets: int = 1) -> dict[str, float]:
    prod = 1.0
    for f in derating_factors:
        prod *= float(f)
    derated = float(ampacity_90c_a) * prod
    gov = min(derated, float(terminal_cap_a))
    return {"combined_derate": round(prod, 6), "governing_per_set_a": round(gov, 3), "total_ampacity_a": round(gov * max(1, int(parallel_sets)), 3)}


def ac_voltage_drop_pct(current_a: float, one_way_ft: float, voltage_v: float, r_kft: float, x_kft: float, pf: float = 0.85, phases: int = 3, parallel_sets: int = 1) -> dict[str, float]:
    pf_c = max(0.0, min(1.0, float(pf)))
    z_eff = float(r_kft) * pf_c + float(x_kft) * math.sqrt(max(0.0, 1.0 - pf_c * pf_c))
    mult = math.sqrt(3.0) if int(phases) == 3 else 2.0
    vd_v = mult * float(current_a) * (float(one_way_ft) / 1000.0) * (z_eff / max(1, int(parallel_sets)))
    return {"z_eff": round(z_eff, 6), "vd_volts": round(vd_v, 4), "vd_pct": round((vd_v / float(voltage_v)) * 100.0, 4)}


def nec_250_122b_egc_cmil(base_egc_cmil: float, min_phase_cmil: float, actual_phase_cmil: float) -> float:
    return float(base_egc_cmil) * max(1.0, float(actual_phase_cmil) / float(min_phase_cmil))


def nec_conduit_fill(wire_areas_in2: list[float], conduit_area_in2: float) -> dict[str, Any]:
    n = len(wire_areas_in2)
    lim = 53.0 if n == 1 else (31.0 if n == 2 else 40.0)
    pct = (sum(wire_areas_in2) / float(conduit_area_in2)) * 100.0
    return {"fill_pct": round(pct, 3), "limit_pct": lim, "pass": pct <= lim + 1e-9}


# ==============================================================================
# 4. MECHANICAL (Psychrometrics, LCCA NPV, 3D MEP >= 10 mm, IFC4 GUID)
# ==============================================================================

IFC4_GUID_RE = re.compile(r"^[0-3][0-9A-Za-z_$]{21}$")
_IFC64 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"


def make_ifc4_guid(u: uuid.UUID | None = None) -> str:
    val = (u or uuid.uuid4()).int
    chars = []
    for _ in range(21):
        chars.append(_IFC64[val & 63])
        val >>= 6
    chars.append(_IFC64[val & 3])
    return "".join(reversed(chars))


def is_valid_ifc4_guid(guid: str) -> bool:
    return bool(IFC4_GUID_RE.match(str(guid or "")))


def psychrometrics_si(t_db_c: float, rh_frac: float, altitude_m: float = 0.0) -> dict[str, float]:
    p_atm = 101_325.0 * math.pow(1.0 - 2.25577e-5 * float(altitude_m), 5.2559)
    p_ws = 611.21 * math.exp((18.678 - t_db_c / 234.5) * (t_db_c / (257.14 + t_db_c)))
    p_w = max(0.0, min(1.0, float(rh_frac))) * p_ws
    w = 0.621945 * p_w / max(1.0, p_atm - p_w)
    h = 1.006 * t_db_c + w * (2501.0 + 1.86 * t_db_c)
    rho = p_atm / (287.042 * (t_db_c + 273.15) * (1.0 + 1.607858 * w))
    return {"p_atm_pa": round(p_atm, 2), "humidity_ratio": round(w, 6), "enthalpy_kj_kg": round(h, 3), "density_kg_m3": round(rho, 5)}


def lcca_npv(capex: float, annual_energy: float, annual_demand: float, annual_om: float, years: int, discount: float, e_esc: float = 0.0, om_esc: float = 0.0, salvage: float = 0.0) -> dict[str, float]:
    pv_e = sum((annual_energy + annual_demand) * math.pow(1 + e_esc, y - 1) / math.pow(1 + discount, y) for y in range(1, years + 1))
    pv_o = sum(annual_om * math.pow(1 + om_esc, y - 1) / math.pow(1 + discount, y) for y in range(1, years + 1))
    pv_s = salvage / math.pow(1 + discount, years) if years > 0 else 0.0
    return {"total_npv": round(capex + pv_e + pv_o - pv_s, 2), "pv_energy": round(pv_e, 2), "pv_om": round(pv_o, 2)}


def bbox_clearance_3d(a_min: tuple[float, float, float], a_max: tuple[float, float, float], b_min: tuple[float, float, float], b_max: tuple[float, float, float]) -> float:
    gaps = [max(0.0, max(a_min[i] - b_max[i], b_min[i] - a_max[i])) for i in range(3)]
    if all(g == 0.0 for g in gaps):
        return -min(min(a_max[i], b_max[i]) - max(a_min[i], b_min[i]) for i in range(3))
    return math.sqrt(sum(g * g for g in gaps))


def check_mep_clearances_3d(named_boxes: list[tuple[str, tuple[float, float, float], tuple[float, float, float]]], min_buffer_m: float = 0.010) -> list[dict[str, Any]]:
    clashes = []
    for (n1, a1, a2), (n2, b1, b2) in itertools.combinations(named_boxes, 2):
        clr = bbox_clearance_3d(a1, a2, b1, b2)
        if clr < min_buffer_m - 1e-9:
            clashes.append({"a": n1, "b": n2, "clearance_mm": round(clr * 1000.0, 2)})
    return clashes


# ==============================================================================
# 5. CIVIL & STRUCTURAL
# ==============================================================================

def effective_stress(sigma_total: float, pore_u: float) -> float:
    return float(sigma_total) - float(pore_u)


def weir_discharge(c_w: float, length: float, head: float) -> float:
    return float(c_w) * float(length) * math.pow(max(0.0, float(head)), 1.5)


def coordinate_geometry_and_roof_zone(vertices_xy: list[tuple[float, float]], height_h: float) -> dict[str, float]:
    xs, ys = [float(p[0]) for p in vertices_xy], [float(p[1]) for p in vertices_xy]
    lx, ly = max(xs) - min(xs), max(ys) - min(ys)
    least = min(lx, ly)
    return {"L_x": round(lx, 4), "L_y": round(ly, 4), "roof_zone_a": round(max(0.04 * least, min(0.10 * least, 0.40 * float(height_h))), 4)}


def asce7_lrfd_combos(d: float, l: float = 0.0, lr: float = 0.0, s: float = 0.0, w: float = 0.0, e: float = 0.0) -> dict[str, float]:
    rm = max(lr, s)
    return {
        "1.4D": 1.4 * d,
        "1.2D+1.6L+0.5LrS": 1.2 * d + 1.6 * l + 0.5 * rm,
        "1.2D+1.0W+1.0L+0.5LrS": 1.2 * d + 1.0 * w + 1.0 * l + 0.5 * rm,
        "0.9D+1.0W_uplift": 0.9 * d + 1.0 * w,
        "0.9D+1.0E_uplift": 0.9 * d + 1.0 * e,
    }


# ==============================================================================
# 7. INTERNATIONAL ELECTRICAL STANDARDS (IEC 60364 / BS 7671 / IS 732 / IEEE)
# ==============================================================================

def iec_overload_coordination(
    i_b_a: float,
    i_n_a: float,
    i_z_a: float,
    i_2_a: float | None = None,
) -> dict[str, Any]:
    """IEC 60364-4-43 / BS 7671 / IS 732 overload coordination:
      Rule 1: I_b <= I_n <= I_z
      Rule 2: I_2 <= 1.45 * I_z  (conventional tripping current; default I_2 = 1.45 * I_n for MCB/MCCB)
    """
    eff_i2 = float(i_2_a) if i_2_a is not None else 1.45 * float(i_n_a)
    rule1_ok = (i_b_a <= i_n_a + 1e-9) and (i_n_a <= i_z_a + 1e-9)
    rule2_limit = 1.45 * float(i_z_a)
    rule2_ok = eff_i2 <= rule2_limit + 1e-9
    margin_pct = ((i_z_a - i_b_a) / max(i_b_a, 1e-9)) * 100.0
    return {
        "passed": rule1_ok and rule2_ok,
        "rule1_ib_in_iz": rule1_ok,
        "rule2_i2_le_145iz": rule2_ok,
        "i_b_a": float(i_b_a),
        "i_n_a": float(i_n_a),
        "i_z_a": float(i_z_a),
        "i_2_a": round(eff_i2, 3),
        "i_2_limit_a": round(rule2_limit, 3),
        "ampacity_margin_pct": round(margin_pct, 3),
    }


def adiabatic_short_circuit_check(
    area_mm2: float,
    k_factor: float,
    i_sc_a: float,
    fault_time_s: float,
    let_through_i2t: float | None = None,
) -> dict[str, Any]:
    """IEC 60364-4-43 / BS 7671 adiabatic short-circuit withstand: k^2 * S^2 >= I^2 * t."""
    withstand = (float(k_factor) * float(area_mm2)) ** 2
    energy = float(let_through_i2t) if let_through_i2t is not None else (float(i_sc_a) ** 2) * float(fault_time_s)
    s_min = math.sqrt(max(energy, 0.0)) / max(float(k_factor), 1e-9)
    passed = withstand >= energy - 1e-9
    margin_pct = ((withstand - energy) / max(energy, 1e-9)) * 100.0
    return {
        "passed": passed,
        "k2_s2": round(withstand, 2),
        "i2_t": round(energy, 2),
        "s_min_mm2": round(s_min, 3),
        "area_mm2": float(area_mm2),
        "margin_pct": round(margin_pct, 3),
    }


def iec_earth_fault_loop_check(
    z_s_ohm: float,
    u_0_v: float,
    i_a_a: float,
    c_min: float = 0.95,
) -> dict[str, Any]:
    """IEC 60364-4-41 / BS 7671 automatic disconnection of supply: Z_s <= (c_min * U_0) / I_a."""
    z_max = (float(c_min) * float(u_0_v)) / max(float(i_a_a), 1e-9)
    passed = float(z_s_ohm) <= z_max + 1e-9
    margin_pct = ((z_max - float(z_s_ohm)) / max(z_max, 1e-9)) * 100.0
    return {
        "passed": passed,
        "z_s_ohm": round(float(z_s_ohm), 5),
        "z_max_ohm": round(z_max, 5),
        "margin_pct": round(margin_pct, 3),
    }


def iec_voltage_drop_3ph(
    i_b_a: float,
    length_m: float,
    r_ohm_per_km: float,
    x_ohm_per_km: float,
    cos_phi: float = 0.85,
    v_ll_v: float = 400.0,
    n_parallel: int = 1,
    limit_pct: float = 4.0,
) -> dict[str, Any]:
    """IEC 60364-5-52 / IS 732 three-phase voltage drop with parallel runs."""
    sin_phi = math.sqrt(max(0.0, 1.0 - float(cos_phi) ** 2))
    l_km = float(length_m) / 1000.0
    dv_v = math.sqrt(3.0) * float(i_b_a) * l_km * (float(r_ohm_per_km) * float(cos_phi) + float(x_ohm_per_km) * sin_phi) / max(1, int(n_parallel))
    dv_pct = (dv_v / max(float(v_ll_v), 1e-9)) * 100.0
    return {
        "passed": dv_pct <= float(limit_pct) + 1e-9,
        "delta_v_v": round(dv_v, 4),
        "delta_v_pct": round(dv_pct, 4),
        "limit_pct": float(limit_pct),
        "margin_pct": round(((float(limit_pct) - dv_pct) / max(float(limit_pct), 1e-9)) * 100.0, 3),
    }


# ── v18 Grounded Physics, Factor-Chain, Units, Repricer & N x M Compliance Matrix ──

_UNIT_DIMENSIONS = {
    # length -> m
    "m": ("L", 1.0, 0.0), "mm": ("L", 1e-3, 0.0), "cm": ("L", 1e-2, 0.0), "km": ("L", 1e3, 0.0),
    "in": ("L", 0.0254, 0.0), "ft": ("L", 0.3048, 0.0), "yd": ("L", 0.9144, 0.0),
    # area -> m2
    "m2": ("L2", 1.0, 0.0), "mm2": ("L2", 1e-6, 0.0), "cm2": ("L2", 1e-4, 0.0),
    "ft2": ("L2", 0.09290304, 0.0), "in2": ("L2", 0.00064516, 0.0),
    # mass -> kg
    "kg": ("M", 1.0, 0.0), "g": ("M", 1e-3, 0.0), "t": ("M", 1e3, 0.0), "lb": ("M", 0.45359237, 0.0),
    # force -> N
    "n": ("F", 1.0, 0.0), "kn": ("F", 1e3, 0.0), "mn": ("F", 1e6, 0.0),
    "lbf": ("F", 4.448221615, 0.0), "kip": ("F", 4448.221615, 0.0),
    # pressure/stress -> Pa
    "pa": ("P", 1.0, 0.0), "kpa": ("P", 1e3, 0.0), "mpa": ("P", 1e6, 0.0), "gpa": ("P", 1e9, 0.0),
    "bar": ("P", 1e5, 0.0), "psi": ("P", 6894.757293, 0.0), "ksi": ("P", 6894757.293, 0.0),
    "psf": ("P", 47.88025898, 0.0), "ksf": ("P", 47880.25898, 0.0),
    # electrical current -> A
    "a": ("I", 1.0, 0.0), "ma": ("I", 1e-3, 0.0), "ka": ("I", 1e3, 0.0),
    # voltage -> V
    "v": ("V", 1.0, 0.0), "mv": ("V", 1e-3, 0.0), "kv": ("V", 1e3, 0.0),
    # power -> W
    "w": ("W", 1.0, 0.0), "kw": ("W", 1e3, 0.0), "mw": ("W", 1e6, 0.0),
    "va": ("W", 1.0, 0.0), "kva": ("W", 1e3, 0.0), "mva": ("W", 1e6, 0.0), "hp": ("W", 745.699872, 0.0),
    # resistance -> ohm
    "ohm": ("R", 1.0, 0.0), "mohm": ("R", 1e-3, 0.0), "kohm": ("R", 1e3, 0.0),
    # time -> s
    "s": ("T", 1.0, 0.0), "ms": ("T", 1e-3, 0.0), "min": ("T", 60.0, 0.0), "hr": ("T", 3600.0, 0.0),
    # temperature (absolute -> K)
    "k": ("TEMP", 1.0, 0.0), "c": ("TEMP", 1.0, 273.15), "degc": ("TEMP", 1.0, 273.15),
    "f": ("TEMP", 5.0 / 9.0, 459.67 * 5.0 / 9.0), "degf": ("TEMP", 5.0 / 9.0, 459.67 * 5.0 / 9.0),
    # temperature difference -> delta K
    "deltak": ("DTEMP", 1.0, 0.0), "deltac": ("DTEMP", 1.0, 0.0), "deltaf": ("DTEMP", 5.0 / 9.0, 0.0),
    # dimensionless
    "pct": ("DIMLESS", 0.01, 0.0), "%": ("DIMLESS", 0.01, 0.0), "ratio": ("DIMLESS", 1.0, 0.0),
}


def _norm_unit_key(u: str) -> str:
    s = str(u or "").strip().lower()
    s = s.replace("\u00b0", "deg").replace("\u0394", "delta").replace(" ", "").replace("^", "")
    return s


def assert_unit_compatible(u1: str, u2: str) -> str:
    """Assert two units share the same physical dimension; raise ValueError if incompatible."""
    k1 = _norm_unit_key(u1)
    k2 = _norm_unit_key(u2)
    if k1 not in _UNIT_DIMENSIONS:
        raise ValueError(f"Unknown unit '{u1}'")
    if k2 not in _UNIT_DIMENSIONS:
        raise ValueError(f"Unknown unit '{u2}'")
    d1 = _UNIT_DIMENSIONS[k1][0]
    d2 = _UNIT_DIMENSIONS[k2][0]
    if d1 != d2:
        raise ValueError(f"Incompatible unit dimensions: '{u1}' ({d1}) vs '{u2}' ({d2})")
    return d1


_orig_convert_unit = _convert_unit_core


def convert_unit(val: float, from_u: str, to_u: str, p_atm_pa: float = 101_325.0) -> float:
    """Convert scalar value between dimensionally compatible units (delegates psig/psia to core convert_unit)."""
    try:
        return _orig_convert_unit(val, from_u, to_u, p_atm_pa=p_atm_pa)
    except Exception:
        pass
    assert_unit_compatible(from_u, to_u)
    k1 = _norm_unit_key(from_u)
    k2 = _norm_unit_key(to_u)
    _, s1, o1 = _UNIT_DIMENSIONS[k1]
    _, s2, o2 = _UNIT_DIMENSIONS[k2]
    base_val = float(val) * s1 + o1
    return (base_val - o2) / s2


def lookup_table_1d(x: float, table, mode: str = "linear") -> float:
    """Strict 1D engineering table lookup (linear/step_up/step_down/nearest); raises ValueError on out-of-bounds."""
    if isinstance(table, dict):
        pts = sorted((float(k), float(v)) for k, v in table.items())
    else:
        pts = sorted((float(k), float(v)) for k, v in table)
    if len(pts) < 1:
        raise ValueError("lookup_table_1d requires at least one (x, y) point")
    xf = float(x)
    x_min, x_max = pts[0][0], pts[-1][0]
    if xf < x_min - 1e-12 or xf > x_max + 1e-12:
        raise ValueError(f"lookup_table_1d out-of-bounds: x={xf} outside [{x_min}, {x_max}]")
    for px, py in pts:
        if abs(xf - px) <= 1e-12:
            return py
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        if x0 <= xf <= x1:
            m = str(mode or "linear").strip().lower()
            if m == "linear":
                t = (xf - x0) / (x1 - x0)
                return y0 + t * (y1 - y0)
            if m == "step_up":
                return y1
            if m == "step_down":
                return y0
            if m == "nearest":
                return y0 if abs(xf - x0) <= abs(x1 - xf) else y1
            raise ValueError(f"Unsupported lookup mode '{mode}'")
    raise ValueError(f"lookup_table_1d failed to bracket x={xf}")


def apply_factor_chain(base_val: float, factors_dict: dict, unit: str = ""):
    """Apply multiplicative derating/adjustment factors with explicit audit trace; rejects non-positive factors."""
    cur = float(base_val)
    trace = [{"step": "base", "factor": 1.0, "value": round(cur, 6), "unit": str(unit or "")}]
    for name, fval in (factors_dict or {}).items():
        ff = float(fval)
        if ff <= 0.0:
            raise ValueError(f"apply_factor_chain rejected non-positive factor '{name}'={ff}")
        cur *= ff
        trace.append({"step": str(name), "factor": ff, "value": round(cur, 6), "unit": str(unit or "")})
    return cur, trace


def reprice_schedule(
    items: list,
    rate_table: dict,
    unit_mult: float = 1.0,
    adders: float = 0.0,
    declared_total=None,
    tol: float = 0.005,
) -> dict:
    """Deterministic schedule repricer catching missing SKU/rate keys, unit-multiplier drift, and total mismatch."""
    um = float(unit_mult)
    if um <= 0.0:
        raise ValueError(f"unit_mult must be > 0, got {um}")
    line_totals = []
    missing_keys = []
    subtotal = 0.0
    for idx, it in enumerate(items or []):
        if not isinstance(it, dict):
            continue
        sku = str(it.get("sku") or it.get("rate_key") or it.get("item_code") or "").strip()
        qty = float(it.get("qty", it.get("quantity", 0.0)) or 0.0)
        item_mult = float(it.get("unit_mult", um) or um)
        if sku not in (rate_table or {}):
            missing_keys.append({"index": idx, "sku": sku})
            continue
        rate = float(rate_table[sku])
        lt = qty * item_mult * rate
        subtotal += lt
        line_totals.append({
            "index": idx,
            "id": str(it.get("id", f"row_{idx}")),
            "sku": sku,
            "qty": qty,
            "unit_mult": item_mult,
            "rate": rate,
            "line_total": round(lt, 4),
        })
    if missing_keys:
        raise KeyError(f"reprice_schedule missing rate_table keys: {[m['sku'] for m in missing_keys]}")
    computed_total = round(subtotal + float(adders or 0.0), 4)
    mismatch_pct = None
    total_ok = True
    if declared_total is not None:
        dt = float(declared_total)
        denom = max(abs(computed_total), abs(dt), 1e-9)
        mismatch_pct = abs(computed_total - dt) / denom
        total_ok = mismatch_pct <= float(tol)
    return {
        "subtotal": round(subtotal, 4),
        "adders": round(float(adders or 0.0), 4),
        "computed_total": computed_total,
        "declared_total": float(declared_total) if declared_total is not None else None,
        "mismatch_pct": round(mismatch_pct, 6) if mismatch_pct is not None else None,
        "passed": bool(total_ok),
        "line_totals": line_totals,
    }


def verify_compliance_matrix(
    items: list,
    checks: list,
    safety_buffer_pct: float = 2.0,
    path: str = "/tmp/ple_harness/stage/compliance_matrix.json",
    calc_sheet_path: str = "/tmp/ple_harness/stage/calc_sheet.json",
) -> dict:
    """Evaluate N items x M clauses compliance matrix, flag fragile boundaries, and sync worst-case clause proofs."""
    import json as _json
    import os as _os

    item_ids = [str(it.get("id") if isinstance(it, dict) else it) for it in (items or [])]
    eval_rows = []
    by_item = {iid: [] for iid in item_ids}
    by_clause = {}
    fragile_entries = []

    for chk in (checks or []):
        if not isinstance(chk, dict):
            continue
        iid = str(chk.get("item_id") or chk.get("id") or "item")
        cid = str(chk.get("clause_id") or chk.get("clause") or "C000")
        a_val = float(chk.get("actual", 0.0))
        l_val = float(chk.get("limit", 0.0))
        op = str(chk.get("operator", chk.get("op", "<=")) or "<=").strip()
        unit = str(chk.get("unit", chk.get("units", "")) or "")
        source = str(chk.get("source", "") or "")
        if op == "<=":
            passed = a_val <= l_val + 1e-9
            margin_pct = ((l_val - a_val) / max(abs(l_val), 1e-9)) * 100.0
        elif op == "<":
            passed = a_val < l_val
            margin_pct = ((l_val - a_val) / max(abs(l_val), 1e-9)) * 100.0
        elif op == ">=":
            passed = a_val >= l_val - 1e-9
            margin_pct = ((a_val - l_val) / max(abs(l_val), 1e-9)) * 100.0
        elif op == ">":
            passed = a_val > l_val
            margin_pct = ((a_val - l_val) / max(abs(l_val), 1e-9)) * 100.0
        elif op in ("==", "="):
            passed = abs(a_val - l_val) <= max(1e-6, 1e-4 * max(abs(l_val), 1.0))
            margin_pct = 0.0 if passed else -abs(a_val - l_val) / max(abs(l_val), 1e-9) * 100.0
        else:
            passed = False
            margin_pct = -100.0

        fragile = bool(passed and op in ("<=", "<", ">=", ">") and margin_pct < float(safety_buffer_pct))
        rec = {
            "item_id": iid,
            "clause_id": cid,
            "actual": a_val,
            "operator": op,
            "limit": l_val,
            "unit": unit,
            "margin_pct": round(margin_pct, 4),
            "passed": bool(passed),
            "boundary_fragile": fragile,
            "source": source,
        }
        eval_rows.append(rec)
        by_item.setdefault(iid, []).append(rec)
        by_clause.setdefault(cid, []).append(rec)
        if fragile:
            fragile_entries.append(rec)

    n_items = len(by_item)
    item_pass_fracs = []
    items_all_pass = 0
    for iid, rows in by_item.items():
        if not rows:
            item_pass_fracs.append(0.0)
            continue
        p_i = sum(1 for r in rows if r["passed"]) / float(len(rows))
        item_pass_fracs.append(p_i)
        if all(r["passed"] for r in rows):
            items_all_pass += 1

    hard_pass_rate = (items_all_pass / float(n_items)) if n_items > 0 else 0.0
    mean_p = (sum(item_pass_fracs) / float(n_items)) if n_items > 0 else 0.0
    g_all_pass = bool(n_items > 0 and items_all_pass == n_items and len(eval_rows) > 0)

    matrix_obj = {
        "n_items": n_items,
        "n_checks": len(eval_rows),
        "items_all_pass": items_all_pass,
        "hard_pass_rate": round(hard_pass_rate, 6),
        "mean_p": round(mean_p, 6),
        "g_all_pass": g_all_pass,
        "safety_buffer_pct": float(safety_buffer_pct),
        "fragile_count": len(fragile_entries),
        "fragile_entries": fragile_entries[:25],
        "failed_entries": [r for r in eval_rows if not r["passed"]][:50],
        "rows": eval_rows,
    }

    if path:
        parent = _os.path.dirname(path)
        if parent:
            _os.makedirs(parent, exist_ok=True)
        tmp = f"{path}.tmp.{_os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            _json.dump(matrix_obj, fh, indent=2)
        _os.replace(tmp, path)

    # Sync worst-case margin proof per clause into calc_sheet.json when helper is available
    if calc_sheet_path and "record_constraint_proof" in globals():
        for cid, crows in by_clause.items():
            worst = min(crows, key=lambda r: (0 if not r["passed"] else 1, r["margin_pct"]))
            try:
                globals()["record_constraint_proof"](
                    clause_id=cid,
                    actual=worst["actual"],
                    limit=worst["limit"],
                    op=worst["operator"],
                    unit=worst["unit"],
                    source=worst["source"] or f"compliance_matrix:{worst['item_id']}",
                    artifact_path=path or "",
                    path=calc_sheet_path,
                )
            except Exception:
                pass

    return matrix_obj


# ── v19 Safe CSV Writer, Lexicographic Feasibility-First Selector & Discrete Repair ──

def write_clean_csv(path: str, headers: list, rows: list) -> dict:
    """Write RFC 4180 CSV with stripped headers, rectangularity assertion, NaN/inf guard, and read-back check."""
    import csv as _csv
    import math as _math
    import os as _os

    clean_headers = [str(h).strip() for h in (headers or [])]
    if not clean_headers or any(not h for h in clean_headers):
        raise ValueError("write_clean_csv requires non-empty header names")
    if len(set(h.lower() for h in clean_headers)) != len(clean_headers):
        raise ValueError(f"write_clean_csv duplicate headers: {clean_headers}")

    n_cols = len(clean_headers)
    clean_rows = []
    for r_idx, row in enumerate(rows or [], 1):
        if isinstance(row, dict):
            vals = [row.get(h, "") for h in clean_headers]
        else:
            vals = list(row)
        if len(vals) != n_cols:
            raise ValueError(f"write_clean_csv row {r_idx} has {len(vals)} cols != {n_cols} headers")
        out_row = []
        for c_idx, v in enumerate(vals):
            if v is None:
                out_row.append("")
            elif isinstance(v, float) and (_math.isnan(v) or _math.isinf(v)):
                raise ValueError(f"write_clean_csv non-finite float at row {r_idx} col '{clean_headers[c_idx]}': {v}")
            elif isinstance(v, str):
                out_row.append(v.strip())
            else:
                out_row.append(v)
        clean_rows.append(out_row)

    parent = _os.path.dirname(_os.path.abspath(path))
    if parent:
        _os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = _csv.writer(fh, quoting=_csv.QUOTE_MINIMAL, lineterminator="\n")
        w.writerow(clean_headers)
        w.writerows(clean_rows)

    with open(path, "r", encoding="utf-8", newline="") as fh:
        readback = list(_csv.reader(fh, strict=True))
    if len(readback) != len(clean_rows) + 1:
        raise RuntimeError(f"write_clean_csv round-trip row count mismatch: {len(readback)} != {len(clean_rows) + 1}")
    for i, r in enumerate(readback):
        if len(r) != n_cols:
            raise RuntimeError(f"write_clean_csv round-trip ragged row {i + 1}: {len(r)} != {n_cols}")
    return {"path": path, "headers": clean_headers, "row_count": len(clean_rows)}


def lexicographic_candidate_key(candidate: dict, minimize: bool = True) -> tuple:
    """Strict lexicographic feasibility-first comparator: (not G_all_hard, num_violations, worst_viol_pct, obj)."""
    feasible = bool(candidate.get("feasible_all_hard", candidate.get("g_feasible", False)))
    n_viol = int(candidate.get("num_hard_violations", 0 if feasible else 1) or 0)
    worst_v = float(candidate.get("worst_violation_pct", 0.0) or 0.0)
    obj = float(candidate.get("objective_cost", candidate.get("cost", candidate.get("objective", 0.0))) or 0.0)
    return (not feasible, n_viol, worst_v, obj if minimize else -obj)


def select_lexicographic_best(candidates: list, minimize: bool = True):
    """Select the strictly best candidate under (G=1 > G=0, fewer violations, better objective)."""
    valid = [c for c in (candidates or []) if isinstance(c, dict)]
    if not valid:
        return None
    return min(valid, key=lambda c: lexicographic_candidate_key(c, minimize=minimize))


def discrete_repair_to_feasibility(
    items: list,
    catalog: list,
    check_fn,
    max_steps: int = 50,
) -> dict:
    """Step ONLY violating items upward one catalog index at a time until G=1 (0 violations) or catalog max."""
    if not catalog:
        raise ValueError("discrete_repair_to_feasibility requires a non-empty ordered catalog")
    state = [dict(it) for it in (items or [])]
    for it in state:
        if "catalog_idx" not in it:
            it["catalog_idx"] = 0
    trace = []
    steps_used = 0

    for step in range(1, int(max_steps) + 1):
        eval_res = check_fn(state)
        failing_indices = []
        if isinstance(eval_res, dict) and "failing_indices" in eval_res:
            failing_indices = list(eval_res["failing_indices"])
        elif isinstance(eval_res, list):
            for idx, r in enumerate(eval_res):
                ok = bool(r.get("passed")) if isinstance(r, dict) else bool(r)
                if not ok:
                    failing_indices.append(idx)
        if not failing_indices:
            return {
                "feasible_all_hard": True,
                "num_hard_violations": 0,
                "steps_used": steps_used,
                "items": state,
                "trace": trace,
            }
        progressed = False
        for idx in failing_indices:
            cur_i = int(state[idx].get("catalog_idx", 0))
            if cur_i + 1 < len(catalog):
                nxt_i = cur_i + 1
                state[idx]["catalog_idx"] = nxt_i
                state[idx]["catalog_item"] = catalog[nxt_i]
                trace.append({"step": step, "item_idx": idx, "item_id": state[idx].get("id", idx), "from_idx": cur_i, "to_idx": nxt_i})
                progressed = True
        steps_used = step
        if not progressed:
            break

    final_eval = check_fn(state)
    if isinstance(final_eval, dict) and "failing_indices" in final_eval:
        rem_fail = len(final_eval["failing_indices"])
    elif isinstance(final_eval, list):
        rem_fail = sum(1 for r in final_eval if not (bool(r.get("passed")) if isinstance(r, dict) else bool(r)))
    else:
        rem_fail = 0
    return {
        "feasible_all_hard": rem_fail == 0,
        "num_hard_violations": rem_fail,
        "steps_used": steps_used,
        "items": state,
        "trace": trace,
    }

# ─────────────────────────────────────────────────────────────────────────────
# v20: Obligation-Card Register Seeder, Non-Trivial Objective Guard,
#      and Multi-Strategy Lexicographic + RMI Solver Tournament
# ─────────────────────────────────────────────────────────────────────────────

def assert_non_trivial_objective(obj_val, artifact_totals=None, tol: float = 1e-9) -> dict:
    """Reject dummy/placeholder objectives in {0.0, 1.0} whenever deliverables expose real magnitudes (>10)."""
    try:
        ov = float(obj_val)
    except Exception:
        return {"ok": False, "error": "DUMMY_OBJECTIVE_DETECTED: non-numeric objective value"}
    real_mags = []
    if isinstance(artifact_totals, dict):
        for k, v in artifact_totals.items():
            try:
                fv = float(v)
                if abs(fv) > 10.0:
                    real_mags.append((str(k), fv))
            except Exception:
                continue
    elif isinstance(artifact_totals, (list, tuple)):
        for idx, v in enumerate(artifact_totals):
            try:
                fv = float(v)
                if abs(fv) > 10.0:
                    real_mags.append((f"total_{idx}", fv))
            except Exception:
                continue
    if real_mags and (abs(ov - 0.0) <= tol or abs(ov - 1.0) <= tol):
        sample = ", ".join(f"{k}={v:.2f}" for k, v in real_mags[:3])
        return {
            "ok": False,
            "error": (
                f"DUMMY_OBJECTIVE_DETECTED: objective={ov:g} is a placeholder unit/zero ratio "
                f"while deliverable totals expose real magnitudes ({sample})"
            ),
        }
    return {"ok": True, "objective": ov}


def seed_constraint_register(triage_source, out_path: str | None = None) -> dict:
    """Programmatically seed compliance register rows from all ACTIVE_HARD and ACTIVE_SOFT triaged obligation cards."""
    import csv as _csv
    import json as _json
    import os as _os

    cards = []
    if isinstance(triage_source, str):
        with open(triage_source, "r", encoding="utf-8") as fh:
            data = _json.load(fh)
        if isinstance(data, dict):
            cards = data.get("cards") or data.get("triage") or []
        elif isinstance(data, list):
            cards = data
    elif isinstance(triage_source, dict):
        cards = triage_source.get("cards") or triage_source.get("triage") or []
    elif isinstance(triage_source, list):
        cards = triage_source

    headers = [
        "req_id", "severity", "status", "source_file", "locator",
        "numeric_limit_or_rule", "summary", "verification_status",
    ]
    rows = []
    seen_ids = set()
    for c in cards:
        if not isinstance(c, dict):
            continue
        st = str(c.get("status") or "").strip().upper()
        if st not in ("ACTIVE_HARD", "ACTIVE_SOFT"):
            continue
        cid = str(c.get("card_id") or c.get("req_id") or c.get("id") or f"R{len(rows)+1:03d}").strip()
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        src_files = c.get("source_files") or ([c.get("source_file")] if c.get("source_file") else [])
        locs = c.get("locators") or ([c.get("locator")] if c.get("locator") else [])
        rows.append({
            "req_id": cid,
            "severity": "HARD" if st == "ACTIVE_HARD" else "SOFT",
            "status": st,
            "source_file": "; ".join(str(x) for x in src_files if x),
            "locator": "; ".join(str(x) for x in locs if x),
            "numeric_limit_or_rule": str(c.get("numeric_limit_or_rule") or c.get("rule") or ""),
            "summary": str(c.get("summary_text") or c.get("summary") or "")[:300],
            "verification_status": str(c.get("verification_status") or "PENDING"),
        })

    if out_path:
        parent = _os.path.dirname(_os.path.abspath(out_path))
        if parent:
            _os.makedirs(parent, exist_ok=True)
        ext = _os.path.splitext(out_path)[1].lower()
        if ext in (".xlsx", ".xlsm"):
            try:
                import openpyxl
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "Constraint_Register"
                ws.append(headers)
                for r in rows:
                    ws.append([r[h] for h in headers])
                wb.save(out_path)
            except Exception:
                with open(out_path + ".csv", "w", encoding="utf-8", newline="") as fh:
                    w = _csv.DictWriter(fh, fieldnames=headers, quoting=_csv.QUOTE_MINIMAL, lineterminator="\n")
                    w.writeheader()
                    w.writerows(rows)
        else:
            with open(out_path, "w", encoding="utf-8", newline="") as fh:
                w = _csv.DictWriter(fh, fieldnames=headers, quoting=_csv.QUOTE_MINIMAL, lineterminator="\n")
                w.writeheader()
                w.writerows(rows)

    return {"row_count": len(rows), "headers": headers, "rows": rows, "out_path": out_path}


def run_solver_tournament(
    strategies: dict | list,
    check_fn=None,
    direction: str = "min",
    perturb_fn=None,
    relaxed_bound: float | None = None,
) -> dict:
    """Run multiple solver strategies and pick winner strictly by (G=1, fewest violations, worst viol, RMI==1.0, obj)."""
    minimize = str(direction or "min").strip().lower() != "max"
    entries = []
    if isinstance(strategies, dict):
        for sname, sfn in strategies.items():
            entries.append((str(sname), sfn))
    elif isinstance(strategies, list):
        for idx, item in enumerate(strategies):
            if isinstance(item, tuple) and len(item) == 2:
                entries.append((str(item[0]), item[1]))
            elif isinstance(item, dict):
                entries.append((str(item.get("name") or item.get("strategy") or f"strategy_{idx}"), item))
            else:
                entries.append((f"strategy_{idx}", item))

    evaluated = []
    for sname, strat in entries:
        try:
            cand = strat() if callable(strat) else dict(strat)
        except Exception as exc:
            evaluated.append({
                "strategy": sname,
                "feasible_all_hard": False,
                "num_hard_violations": 999999,
                "worst_violation_pct": 1e9,
                "rmi": 0.0,
                "objective_cost": float("inf") if minimize else float("-inf"),
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue

        if not isinstance(cand, dict):
            continue
        rec = dict(cand)
        rec["strategy"] = str(rec.get("strategy") or sname)

        if check_fn is not None:
            chk = check_fn(rec)
            if isinstance(chk, dict):
                rec["feasible_all_hard"] = bool(chk.get("feasible_all_hard", chk.get("passed", False)))
                rec["num_hard_violations"] = int(chk.get("num_hard_violations", 0 if rec["feasible_all_hard"] else 1))
                rec["worst_violation_pct"] = float(chk.get("worst_violation_pct", 0.0))
            else:
                rec["feasible_all_hard"] = bool(chk)
                rec["num_hard_violations"] = 0 if rec["feasible_all_hard"] else 1
                rec["worst_violation_pct"] = float(rec.get("worst_violation_pct", 0.0))

        if perturb_fn is not None:
            p_res = perturb_fn(rec)
            if isinstance(p_res, dict):
                rec["rmi"] = float(p_res.get("rmi", 0.0))
            else:
                rec["rmi"] = float(p_res)
        else:
            rec["rmi"] = float(rec.get("rmi", 1.0 if rec.get("feasible_all_hard") else 0.0))

        obj = float(rec.get("objective_cost", rec.get("cost", rec.get("objective", 0.0))) or 0.0)
        rec["objective_cost"] = obj
        evaluated.append(rec)

    if not evaluated:
        return {"winner_strategy": None, "winner": None, "strategies_evaluated": []}

    def _tourney_key(c: dict) -> tuple:
        feas = bool(c.get("feasible_all_hard", c.get("g_feasible", False)))
        n_v = int(c.get("num_hard_violations", 0 if feas else 1) or 0)
        w_v = float(c.get("worst_violation_pct", 0.0) or 0.0)
        rmi_val = float(c.get("rmi", 0.0) or 0.0)
        obj_val = float(c.get("objective_cost", 0.0) or 0.0)
        return (not feas, n_v, w_v, rmi_val < 1.0 - 1e-9, -rmi_val, obj_val if minimize else -obj_val)

    winner = min(evaluated, key=_tourney_key)
    primal = float(winner["objective_cost"])
    d_gap = None
    if relaxed_bound is not None and abs(float(relaxed_bound)) > 1e-9:
        d_gap = abs(primal - float(relaxed_bound)) / abs(float(relaxed_bound))

    return {
        "winner_strategy": winner["strategy"],
        "winner": winner,
        "primal_obj": primal,
        "relaxed_bound": float(relaxed_bound) if relaxed_bound is not None else None,
        "duality_gap": round(d_gap, 6) if d_gap is not None else None,
        "rmi": round(float(winner.get("rmi", 0.0)), 4),
        "feasible_all_hard": bool(winner.get("feasible_all_hard", False)),
        "strategies_evaluated": [
            {
                "strategy": e["strategy"],
                "feasible_all_hard": bool(e.get("feasible_all_hard", False)),
                "num_hard_violations": int(e.get("num_hard_violations", 0)),
                "rmi": round(float(e.get("rmi", 0.0)), 4),
                "objective_cost": e.get("objective_cost"),
            }
            for e in evaluated
        ],
    }

# ==============================================================================
# 9. v21 1-CALL BATCH TRIAGE, FORMULA-BACKED XLSX & SSOT ENTITY PARITY
# ==============================================================================

def triage_clause_cards(
    triage_path: str,
    decisions,
    register_out_path: str | None = None,
    default_remaining: str | None = None,
) -> dict:
    """Apply batch triage decisions to clause_triage.json in 1 call and optionally seed constraint_register.xlsx."""
    import json as _json
    import os as _os

    if not _os.path.isfile(triage_path):
        raise FileNotFoundError(f"clause_triage.json not found: {triage_path}")
    with open(triage_path, "r", encoding="utf-8", errors="replace") as fh:
        data = _json.load(fh)
    cards = data.get("cards") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not isinstance(cards, list):
        cards = []

    dec_map: dict[str, dict] = {}
    if isinstance(decisions, dict):
        for cid, val in decisions.items():
            cid_s = str(cid).strip()
            if not cid_s:
                continue
            if isinstance(val, str):
                dec_map[cid_s] = {"status": val.strip().upper()}
            elif isinstance(val, (tuple, list)) and val:
                dec_map[cid_s] = {
                    "status": str(val[0]).strip().upper(),
                    "numeric_limit_or_rule": str(val[1]) if len(val) > 1 else "",
                }
            elif isinstance(val, dict):
                dec_map[cid_s] = dict(val)
    elif isinstance(decisions, list):
        for item in decisions:
            if isinstance(item, dict) and item.get("card_id"):
                dec_map[str(item["card_id"]).strip()] = dict(item)

    valid_statuses = {"ACTIVE_HARD", "ACTIVE_SOFT", "SUPERSEDED", "NOT_APPLICABLE", "INFO", "PENDING"}
    triaged = 0
    active_hard = 0
    active_soft = 0
    superseded = 0
    for c in cards:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("card_id") or "").strip()
        if cid in dec_map:
            d = dec_map[cid]
            st = str(d.get("status") or c.get("status") or "PENDING").strip().upper()
            if st not in valid_statuses:
                st = "ACTIVE_SOFT"
            c["status"] = st
            for k in ("numeric_limit_or_rule", "resolution", "governing_value", "source_file", "rejected_reason"):
                if k in d and d[k] is not None:
                    c[k] = d[k]
            if not c.get("numeric_limit_or_rule") and d.get("resolution"):
                c["numeric_limit_or_rule"] = str(d["resolution"])
        elif default_remaining and str(c.get("status") or "PENDING").strip().upper() == "PENDING":
            st_def = str(default_remaining).strip().upper()
            if st_def in valid_statuses and st_def != "PENDING":
                c["status"] = st_def
        cur = str(c.get("status") or "PENDING").strip().upper()
        if cur != "PENDING":
            triaged += 1
        if cur == "ACTIVE_HARD":
            active_hard += 1
        elif cur == "ACTIVE_SOFT":
            active_soft += 1
        elif cur == "SUPERSEDED":
            superseded += 1

    total = len(cards)
    cov_pct = round((triaged / max(1, total)) * 100.0, 2) if total else 0.0
    out_obj = {"cards": cards, "total_cards": total, "triaged_cards": triaged, "coverage_pct": cov_pct}
    tmp_p = f"{triage_path}.tmp"
    with open(tmp_p, "w", encoding="utf-8") as fh:
        _json.dump(out_obj, fh, indent=2)
    _os.replace(tmp_p, triage_path)

    reg_rows = 0
    if register_out_path:
        reg_res = seed_constraint_register(triage_path, out_path=register_out_path)
        reg_rows = int(reg_res.get("row_count", reg_res.get("rows_written", 0))) if isinstance(reg_res, dict) else 0

    return {
        "total_cards": total,
        "triaged_cards": triaged,
        "coverage_pct": cov_pct,
        "active_hard": active_hard,
        "active_soft": active_soft,
        "superseded": superseded,
        "register_rows": reg_rows,
    }


def _eval_simple_excel_formula(formula: str, cell_values: dict[str, float]) -> float | None:
    """Evaluate common Excel formulas (=SUM, =AVERAGE, =MIN, =MAX, =COUNT, arithmetic) for cached <v> injection."""
    import re as _re

    f = str(formula or "").strip()
    if not f.startswith("="):
        return None
    expr = f[1:].strip()

    def _col_to_idx(col: str) -> int:
        idx = 0
        for ch in col.upper():
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
        return idx

    def _idx_to_col(idx: int) -> str:
        out = ""
        while idx > 0:
            idx, rem = divmod(idx - 1, 26)
            out = chr(ord("A") + rem) + out
        return out

    def _expand_range(a: str, b: str) -> list[float]:
        m1 = _re.match(r"^\$?([A-Z]+)\$?(\d+)$", a.upper())
        m2 = _re.match(r"^\$?([A-Z]+)\$?(\d+)$", b.upper())
        if not m1 or not m2:
            return []
        c1, r1 = _col_to_idx(m1.group(1)), int(m1.group(2))
        c2, r2 = _col_to_idx(m2.group(1)), int(m2.group(2))
        vals = []
        for r in range(min(r1, r2), max(r1, r2) + 1):
            for c in range(min(c1, c2), max(c1, c2) + 1):
                ref = f"{_idx_to_col(c)}{r}"
                if ref in cell_values:
                    vals.append(float(cell_values[ref]))
        return vals

    fn_m = _re.match(r"^(SUM|AVERAGE|AVG|MIN|MAX|COUNT)\(([^()]+)\)$", expr, _re.I)
    if fn_m:
        fn = fn_m.group(1).upper()
        args_raw = [p.strip() for p in fn_m.group(2).split(",") if p.strip()]
        nums: list[float] = []
        for a in args_raw:
            if ":" in a:
                p1, p2 = a.split(":", 1)
                nums.extend(_expand_range(p1.strip(), p2.strip()))
            else:
                k = a.replace("$", "").upper()
                if k in cell_values:
                    nums.append(float(cell_values[k]))
                else:
                    try:
                        nums.append(float(a))
                    except ValueError:
                        pass
        if not nums:
            return 0.0
        if fn == "SUM":
            return sum(nums)
        if fn in ("AVERAGE", "AVG"):
            return sum(nums) / len(nums)
        if fn == "MIN":
            return min(nums)
        if fn == "MAX":
            return max(nums)
        if fn == "COUNT":
            return float(len(nums))

    def _sub_ref(m):
        k = m.group(0).replace("$", "").upper()
        if k in cell_values:
            return repr(float(cell_values[k]))
        return "0.0"

    arith = _re.sub(r"\$?[A-Z]{1,3}\$?\d+", _sub_ref, expr.upper())
    if _re.fullmatch(r"[\d\.\+\-\*\/\(\)\sEe]+", arith):
        try:
            val = eval(arith, {"__builtins__": {}}, {})  # noqa: S307
            return float(val)
        except Exception:
            return None
    return None


def write_formula_xlsx(path: str, sheets: dict, inject_cache: bool = True) -> dict:
    """Generic formula-first .xlsx writer that emits live Excel formulas AND injects cached <v> values."""
    import os as _os
    import xml.etree.ElementTree as _ET
    import zipfile as _zipfile
    import openpyxl as _openpyxl

    wb = _openpyxl.Workbook()
    default_ws = wb.active
    first = True
    sheet_names: list[str] = []
    sheet_cached_vals: dict[str, dict[str, float]] = {}
    formula_count = 0

    for sname, spec in (sheets or {}).items():
        ws = default_ws if first else wb.create_sheet(title=str(sname)[:31])
        if first:
            ws.title = str(sname)[:31]
            first = False
        sheet_names.append(ws.title)
        vals_map: dict[str, float] = {}
        headers = list(spec.get("headers") or []) if isinstance(spec, dict) else []
        rows = list(spec.get("rows") or []) if isinstance(spec, dict) else []
        summary_formulas = dict(spec.get("summary_formulas") or {}) if isinstance(spec, dict) else {}

        start_row = 1
        if headers:
            ws.append(headers)
            start_row = 2

        for r_off, row in enumerate(rows):
            r_idx = start_row + r_off
            for c_idx, cell_val in enumerate(row, start=1):
                cell = ws.cell(row=r_idx, column=c_idx, value=cell_val)
                coord = cell.coordinate.upper()
                if isinstance(cell_val, str) and cell_val.strip().startswith("="):
                    formula_count += 1
                    ev = _eval_simple_excel_formula(cell_val, vals_map)
                    if ev is not None:
                        vals_map[coord] = ev
                elif isinstance(cell_val, (int, float)) and not isinstance(cell_val, bool):
                    vals_map[coord] = float(cell_val)

        for ref, form in summary_formulas.items():
            ref_u = str(ref).strip().upper()
            f_str = str(form).strip()
            ws[ref_u] = f_str
            if f_str.startswith("="):
                formula_count += 1
                ev = _eval_simple_excel_formula(f_str, vals_map)
                if ev is not None:
                    vals_map[ref_u] = ev
        sheet_cached_vals[ws.title] = vals_map

    parent = _os.path.dirname(_os.path.abspath(path))
    if parent:
        _os.makedirs(parent, exist_ok=True)
    wb.save(path)

    cached_none = 0
    if inject_cache and formula_count > 0:
        ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        _ET.register_namespace("", ns)
        tmp_zip = f"{path}.cached.tmp"
        with _zipfile.ZipFile(path, "r") as zin, _zipfile.ZipFile(tmp_zip, "w", _zipfile.ZIP_DEFLATED) as zout:
            sheet_xml_by_idx = {}
            for idx, sname in enumerate(sheet_names, start=1):
                sheet_xml_by_idx[f"xl/worksheets/sheet{idx}.xml"] = sheet_cached_vals.get(sname, {})
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename in sheet_xml_by_idx:
                    vmap = sheet_xml_by_idx[item.filename]
                    root = _ET.fromstring(raw)
                    for c_el in root.findall(f".//{{{ns}}}c"):
                        f_el = c_el.find(f"{{{ns}}}f")
                        if f_el is not None:
                            ref_u = str(c_el.attrib.get("r") or "").upper()
                            if ref_u in vmap:
                                v_el = c_el.find(f"{{{ns}}}v")
                                if v_el is None:
                                    v_el = _ET.SubElement(c_el, f"{{{ns}}}v")
                                v_el.text = repr(round(vmap[ref_u], 8))
                                if "t" in c_el.attrib and c_el.attrib["t"] in ("str", "inlineStr"):
                                    del c_el.attrib["t"]
                            else:
                                cached_none += 1
                    raw = _ET.tostring(root, encoding="utf-8", xml_declaration=True)
                zout.writestr(item, raw)
        _os.replace(tmp_zip, path)

    return {
        "path": path,
        "sheets": sheet_names,
        "formula_count": formula_count,
        "cached_none": cached_none,
    }


def check_ssot_entity_parity(
    primary_csv: str,
    secondary_paths: list,
    id_col: str | None = None,
) -> dict:
    """Verify primary-key entity-ID parity across a primary CSV and secondary deliverables (XLSX/DXF/MD)."""
    import csv as _csv
    import os as _os
    import re as _re

    def _norm_id(val) -> str:
        s = str(val or "").strip().upper()
        return _re.sub(r"\s+", " ", s)

    primary_ids: set[str] = set()
    with open(primary_csv, "r", encoding="utf-8", errors="replace", newline="") as fh:
        rows = list(_csv.reader(fh))
    if len(rows) >= 2:
        headers = [h.strip() for h in rows[0]]
        col_i = 0
        if id_col and id_col in headers:
            col_i = headers.index(id_col)
        for r in rows[1:]:
            if col_i < len(r):
                nid = _norm_id(r[col_i])
                if nid and nid not in ("TOTAL", "SUM", "SUBTOTAL", "NOTES"):
                    primary_ids.add(nid)

    missing_in_sec: dict[str, list[str]] = {}
    extra_in_sec: dict[str, list[str]] = {}
    agreements: list[float] = []

    for sp in (secondary_paths or []):
        if not sp or not _os.path.isfile(sp):
            missing_in_sec[str(sp)] = sorted(primary_ids)
            agreements.append(0.0)
            continue
        ext = _os.path.splitext(sp)[1].lower()
        sec_ids: set[str] = set()
        if ext in (".xlsx", ".xlsm"):
            import openpyxl as _openpyxl
            wb = _openpyxl.load_workbook(sp, data_only=True, read_only=True)
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    for cell in row:
                        nid = _norm_id(cell)
                        if nid in primary_ids:
                            sec_ids.add(nid)
            wb.close()
        else:
            txt = open(sp, "r", encoding="utf-8", errors="replace").read().upper()
            for pid in primary_ids:
                if pid in txt:
                    sec_ids.add(pid)
        inter = primary_ids & sec_ids
        agr = len(inter) / max(len(primary_ids), 1)
        agreements.append(agr)
        miss = sorted(primary_ids - sec_ids)
        if miss:
            missing_in_sec[_os.path.basename(sp)] = miss[:50]

    min_agr = round(min(agreements), 4) if agreements else 1.0
    return {
        "primary_count": len(primary_ids),
        "agreement": min_agr,
        "missing_in_secondary": missing_in_sec,
        "extra_in_secondary": extra_in_sec,
        "passed": min_agr >= 0.95,
    }



# ------------------------------------------------------------------------------
# v22 UNIVERSAL PHYSICAL-UNIT PLAUSIBILITY & ATOMIC ZIP-SYNC HELPERS
# ------------------------------------------------------------------------------
def check_physical_plausibility(
    params_or_rows: Any,
    reference_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Universal physics & unit-order-of-magnitude sanity checker (100% domain-general).

    Catches:
      - 100x thermal resistivity unit traps (e.g., K*cm/W copied into K*m/W -> > 10.0)
      - degF values accidentally written into degC ambient/soil temperature fields (> 60 degC)
      - Out-of-bounds percentages (< 0% or > 100%)
      - Negative physical magnitudes (lengths, resistances, diameters, areas, costs, loads)
      - 10x / 100x / 1000x / 25.4x / 3.2808x unit-ratio discrepancies vs reference_params
    """
    violations: list[str] = []
    checked = 0

    def _as_float(v: Any) -> float | None:
        if isinstance(v, bool) or v is None:
            return None
        if isinstance(v, (int, float)):
            f = float(v)
            return None if (math.isnan(f) or math.isinf(f)) else f
        try:
            s = str(v).strip().replace(",", "")
            if not s:
                return None
            f = float(s)
            return None if (math.isnan(f) or math.isinf(f)) else f
        except Exception:
            return None

    def _inspect_mapping(mapping: dict[str, Any], prefix: str = "") -> None:
        nonlocal checked
        for raw_k, raw_v in mapping.items():
            k = str(raw_k or "").strip()
            kl = k.lower()
            label = f"{prefix}{k}" if prefix else k
            val = _as_float(raw_v)
            if val is None:
                continue
            checked += 1

            # 1. Thermal resistivity (SI K*m/W is typically 0.1 to 5.0; CGS K*cm/W is 100x larger, e.g. 60-120)
            if ("rho" in kl or "resistivity" in kl) and (
                "k_m" in kl or "km_w" in kl or "m_w" in kl or "k·m/w" in kl or "k*m/w" in kl or "thermal" in kl
            ) and "cm" not in kl:
                if val > 10.0:
                    violations.append(
                        f"UNIT_SANITY_100X: {label}={val} exceeds plausible SI thermal resistivity (<=10 K*m/W); "
                        "likely CGS K*cm/W value not divided by 100."
                    )
                elif val <= 0.0:
                    violations.append(f"UNIT_SANITY_NONPOSITIVE: {label}={val} must be > 0.")

            # 2. Ambient / soil / earth / fluid inlet temperature in degC (degF trap: e.g., 86 or 104 in a _c field)
            is_temp_c = (
                ("temp" in kl or "ambient" in kl or "soil_t" in kl or "earth_t" in kl)
                and (kl.endswith("_c") or "degc" in kl or "celsius" in kl or "°c" in kl)
                and not any(tok in kl for tok in ("max", "rating", "insul", "conductor", "boiling", "steam", "fire", "furnace", "exhaust"))
            )
            if is_temp_c and val > 60.0:
                violations.append(
                    f"UNIT_SANITY_TEMP_F_IN_C: {label}={val} degC exceeds plausible ambient/soil temperature (>60 degC); "
                    "verify degF vs degC conversion."
                )

            # 3. Percentage bounds (0..100%)
            if (kl.endswith("_pct") or "percent" in kl or "fill_pct" in kl or "efficiency_pct" in kl) and "change" not in kl:
                if val < 0.0 or val > 100.0:
                    violations.append(f"UNIT_SANITY_PCT_BOUNDS: {label}={val}% outside [0, 100].")

            # 4. Non-negative physical quantities
            if any(
                tok in kl
                for tok in (
                    "length", "distance", "resistance", "impedance", "reactance",
                    "diameter", "area", "mass", "weight", "cost", "price",
                    "ampacity", "current_a", "power_kw", "power_w", "voltage_v",
                )
            ) and "delta" not in kl and "diff" not in kl and "change" not in kl:
                if val < 0.0:
                    violations.append(f"UNIT_SANITY_NEGATIVE: {label}={val} cannot be negative.")

    if isinstance(params_or_rows, dict):
        _inspect_mapping(params_or_rows)
    elif isinstance(params_or_rows, list):
        for idx, row in enumerate(params_or_rows):
            if isinstance(row, dict):
                _inspect_mapping(row, prefix=f"row[{idx}].")

    # 5. Reference parameter ratio check (catches exact 10x, 100x, 1000x, 25.4x, 3.2808x unit mismatches)
    if isinstance(params_or_rows, dict) and isinstance(reference_params, dict):
        _UNIT_RATIOS = (
            (10.0, "10x"),
            (100.0, "100x (cm/m or %/fraction)"),
            (1000.0, "1000x (milli/kilo)"),
            (25.4, "25.4x (mm/in)"),
            (3.28084, "3.28x (ft/m)"),
        )
        ref_norm = {str(k).strip().lower(): v for k, v in reference_params.items()}
        for raw_k, raw_v in params_or_rows.items():
            kl = str(raw_k).strip().lower()
            if kl not in ref_norm:
                continue
            v_cur = _as_float(raw_v)
            v_ref = _as_float(ref_norm[kl])
            if v_cur is None or v_ref is None or v_cur <= 0.0 or v_ref <= 0.0:
                continue
            ratio = max(v_cur / v_ref, v_ref / v_cur)
            for target_r, r_label in _UNIT_RATIOS:
                if abs(ratio - target_r) / target_r <= 0.03:
                    violations.append(
                        f"UNIT_RATIO_MISMATCH: {raw_k}={v_cur} vs reference={v_ref} (~{r_label} unit error)."
                    )
                    break

    return {
        "ok": len(violations) == 0,
        "violations": violations,
        "checked_count": checked,
    }



def lookup_table_2d(
    table: dict[Any, dict[Any, float]],
    row_key: Any,
    col_key: Any,
    *,
    interpolate: bool = True,
    clamp: bool = True,
) -> float:
    """2D engineering table lookup with optional bilinear interpolation for numeric axes."""
    if not isinstance(table, dict) or not table:
        raise KeyError("lookup_table_2d: empty table")
    mode = "linear" if interpolate else "step_up"
    def _col_eval(sub_tbl):
        if col_key in sub_tbl:
            return float(sub_tbl[col_key])
        return float(lookup_table_1d(float(col_key), sub_tbl, mode=mode))

    if row_key in table and isinstance(table[row_key], dict):
        return _col_eval(table[row_key])
    num_rows = []
    for rk, rv in table.items():
        try:
            num_rows.append((float(rk), rv))
        except (TypeError, ValueError):
            continue
    if not num_rows:
        raise KeyError(f"lookup_table_2d: row_key {row_key!r} not found")
    num_rows.sort(key=lambda x: x[0])
    target_r = float(row_key)
    if target_r <= num_rows[0][0]:
        if clamp:
            return _col_eval(num_rows[0][1])
        raise KeyError(f"row_key {row_key} below min {num_rows[0][0]}")
    if target_r >= num_rows[-1][0]:
        if clamp:
            return _col_eval(num_rows[-1][1])
        raise KeyError(f"row_key {row_key} above max {num_rows[-1][0]}")
    for i in range(len(num_rows) - 1):
        r0, d0 = num_rows[i]
        r1, d1 = num_rows[i + 1]
        if r0 <= target_r <= r1:
            v0 = _col_eval(d0)
            if not interpolate or abs(r1 - r0) < 1e-12:
                return v0
            v1 = _col_eval(d1)
            t = (target_r - r0) / (r1 - r0)
            return v0 + t * (v1 - v0)
    return _col_eval(num_rows[-1][1])


batch_triage_clause_cards = triage_clause_cards

check_physical_unit_sanity = check_physical_plausibility


def sync_zip_deliverable(
    zip_path: str,
    member_paths: list[str],
    arcname_mode: str = "basename",
    base_dir: str = "",
) -> dict[str, Any]:
    """Atomically build or rebuild a ZIP deliverable from exact on-disk member files (zero ZIP_LOOSE_DESYNC)."""
    import hashlib as _hl
    import os as _os
    import zipfile as _zf

    zp = _os.path.normpath(str(zip_path))
    parent = _os.path.dirname(zp)
    if parent:
        _os.makedirs(parent, exist_ok=True)
    tmp_zp = f"{zp}.tmp.{_os.getpid()}"
    members_hashes: dict[str, str] = {}
    seen_arc: set[str] = set()
    with _zf.ZipFile(tmp_zp, "w", _zf.ZIP_DEFLATED) as zout:
        for raw_p in (member_paths or []):
            fp = _os.path.normpath(str(raw_p))
            if not _os.path.isfile(fp) or _os.path.abspath(fp) == _os.path.abspath(zp):
                continue
            if arcname_mode == "relpath" and base_dir:
                arc = _os.path.relpath(fp, base_dir).replace("\\", "/")
            else:
                arc = _os.path.basename(fp)
            if arc in seen_arc:
                continue
            seen_arc.add(arc)
            with open(fp, "rb") as _fh:
                data = _fh.read()
            zout.writestr(arc, data)
            members_hashes[arc] = _hl.sha256(data).hexdigest()
    _os.replace(tmp_zp, zp)
    return {
        "ok": True,
        "zip_path": zp,
        "member_count": len(members_hashes),
        "members": members_hashes,
    }


# ==============================================================================
# v23 INDEPENDENT VERIFIER SCAFFOLD, REPAIR DIGEST & FEASIBILITY-LOCKED OPTIMIZER
# ==============================================================================

VERIFY_INDEPENDENT_SCAFFOLD = (
    "#!/usr/bin/env python3\n"
    "\"\"\"Self-bootstrapping independent item-by-constraint verifier (PLE-APEX v24).\"\"\"\n"
    "import argparse\n"
    "import csv\n"
    "import json\n"
    "import math\n"
    "import os\n"
    "import re\n"
    "import sys\n"
    "import zipfile\n\n"
    "def _load_json(path):\n"
    "    if not path or not os.path.isfile(path):\n"
    "        return {}\n"
    "    with open(path, \"r\", encoding=\"utf-8\", errors=\"replace\") as fh:\n"
    "        return json.load(fh)\n\n"
    "def _to_float(val):\n"
    "    if val is None:\n"
    "        return None\n"
    "    s = str(val).strip().replace(\",\", \"\").lstrip(\"$\")\n"
    "    if not s or s.lower() in (\"nan\", \"inf\", \"-inf\", \"none\", \"null\", \"n/a\"):\n"
    "        return None\n"
    "    try:\n"
    "        v = float(s)\n"
    "        return v if math.isfinite(v) else None\n"
    "    except Exception:\n"
    "        return None\n\n"
    "def _discover_deliverable_csv_rows(root_dir):\n"
    "    skip_dirs = {\"project\", \"references\", \"standards\", \"criteria\", \"codes\", \"inputs\", \"data\", \".git\", \"__pycache__\"}\n"
    "    rows_out = []\n"
    "    for dp, dns, fns in os.walk(root_dir):\n"
    "        rel_dp = os.path.relpath(dp, root_dir).replace(\"\\\\\", \"/\")\n"
    "        first_seg = rel_dp.split(\"/\")[0].lower() if rel_dp not in (\".\", \"\") else \"\"\n"
    "        if first_seg in skip_dirs:\n"
    "            dns[:] = []\n"
    "            continue\n"
    "        dns[:] = [d for d in sorted(dns) if d.lower() not in skip_dirs]\n"
    "        for fn in sorted(fns):\n"
    "            if not fn.lower().endswith(\".csv\"):\n"
    "                continue\n"
    "            fp = os.path.join(dp, fn)\n"
    "            try:\n"
    "                with open(fp, \"r\", encoding=\"utf-8\", errors=\"replace\", newline=\"\") as fh:\n"
    "                    rdr = csv.DictReader(fh)\n"
    "                    for ridx, r in enumerate(rdr, 1):\n"
    "                        if isinstance(r, dict) and any(str(v or \"\").strip() for v in r.values()):\n"
    "                            rows_out.append((fn, ridx, r))\n"
    "            except Exception:\n"
    "                continue\n"
    "    return rows_out\n\n"
    "# === CUSTOM DOMAIN PHYSICS HOOKS ===\n"
    "def run_domain_checks(root_dir, items):\n"
    "    \"\"\"Optional domain-specific physics hook; returns list of extra item check dicts.\"\"\"\n"
    "    return []\n\n"
    "def _auto_build_items_from_csv(root_dir):\n"
    "    csv_rows = _discover_deliverable_csv_rows(root_dir)\n"
    "    items = []\n"
    "    cap_pats = (\"capacity\", \"ampacity\", \"rated\", \"allowable\", \"provided\", \"strength\", \"supply\")\n"
    "    dem_pats = (\"demand\", \"design_current\", \"load\", \"required\", \"applied\", \"actual_load\", \"factored\")\n"
    "    pos_pats = (\"cost\", \"price\", \"usd\", \"length\", \"area\", \"size\", \"qty\", \"quantity\", \"mass\", \"weight\", \"power\", \"current\", \"voltage\", \"flow\")\n"
    "    for fn, ridx, row in csv_rows:\n"
    "        keys = list(row.keys())\n"
    "        if not keys:\n"
    "            continue\n"
    "        first_val = str(row.get(keys[0]) or \"\").strip()\n"
    "        iid = first_val or f\"{fn}:R{ridx:03d}\"\n"
    "        checks = []\n"
    "        checks.append({\"name\": \"NON_EMPTY_ENTITY\", \"hard\": True, \"passed\": bool(first_val), \"actual\": first_val, \"limit\": \"non-empty\"})\n"
    "        num_map = {}\n"
    "        bad_num = False\n"
    "        for k, v in row.items():\n"
    "            kl = str(k or \"\").strip().lower()\n"
    "            sv = str(v or \"\").strip()\n"
    "            if sv.lower() in (\"nan\", \"inf\", \"-inf\", \"#ref!\", \"#value!\", \"#name?\", \"#div/0!\"):\n"
    "                bad_num = True\n"
    "            fv = _to_float(sv)\n"
    "            if fv is not None:\n"
    "                num_map[kl] = fv\n"
    "                if any(p in kl for p in pos_pats) and \"margin\" not in kl and \"delta\" not in kl:\n"
    "                    checks.append({\"name\": f\"POSITIVE_{kl}\", \"hard\": True, \"passed\": fv >= 0.0, \"actual\": fv, \"limit\": 0.0})\n"
    "        checks.append({\"name\": \"FINITE_NUMERICS\", \"hard\": True, \"passed\": not bad_num, \"actual\": \"bad\" if bad_num else \"ok\", \"limit\": \"finite\"})\n"
    "        cap_vals = [v for k, v in num_map.items() if any(p in k for p in cap_pats)]\n"
    "        dem_vals = [v for k, v in num_map.items() if any(p in k for p in dem_pats)]\n"
    "        if cap_vals and dem_vals:\n"
    "            cap_v, dem_v = max(cap_vals), max(dem_vals)\n"
    "            margin = ((cap_v - dem_v) / max(abs(dem_v), 1e-9)) * 100.0\n"
    "            checks.append({\"name\": \"CAPACITY_GE_DEMAND\", \"hard\": True, \"passed\": cap_v >= dem_v, \"actual\": cap_v, \"limit\": dem_v, \"margin_pct\": round(margin, 3)})\n"
    "        cum_vals = [v for k, v in num_map.items() if \"cumul\" in k or \"total_drop\" in k]\n"
    "        loc_vals = [v for k, v in num_map.items() if (\"branch\" in k or \"local\" in k or \"feeder\" in k) and (\"drop\" in k or \"loss\" in k)]\n"
    "        if cum_vals and loc_vals:\n"
    "            checks.append({\"name\": \"CUMULATIVE_GE_LOCAL\", \"hard\": True, \"passed\": max(cum_vals) + 1e-6 >= max(loc_vals), \"actual\": max(cum_vals), \"limit\": max(loc_vals)})\n"
    "        items.append({\"id\": iid, \"source\": fn, \"checks\": checks})\n"
    "    return items\n\n"
    "def evaluate_design(root_dir):\n"
    "    ssot_candidates = [\n"
    "        os.path.join(root_dir, \"design_ssot.json\"),\n"
    "        \"/tmp/ple_harness/stage/design_ssot.json\",\n"
    "    ]\n"
    "    ssot = {}\n"
    "    for sp in ssot_candidates:\n"
    "        if os.path.isfile(sp):\n"
    "            ssot = _load_json(sp)\n"
    "            break\n"
    "    items = ssot.get(\"items\") if isinstance(ssot, dict) else None\n"
    "    if not isinstance(items, list) or not items:\n"
    "        items = _auto_build_items_from_csv(root_dir)\n"
    "    extra = run_domain_checks(root_dir, items)\n"
    "    if isinstance(extra, list) and extra:\n"
    "        items = list(items) + extra\n"
    "    matrix = []\n"
    "    failing_items = []\n"
    "    fragile_items = []\n"
    "    p_scores = []\n"
    "    hard_pass_count = 0\n"
    "    checks_evaluated = 0\n"
    "    for idx, item in enumerate(items, 1):\n"
    "        if not isinstance(item, dict):\n"
    "            continue\n"
    "        iid = str(item.get(\"id\") or item.get(\"item_id\") or f\"ITEM-{idx:02d}\")\n"
    "        checks = item.get(\"checks\") or []\n"
    "        hard_ok = True\n"
    "        passed = 0\n"
    "        total = 0\n"
    "        min_margin = None\n"
    "        failed_checks = []\n"
    "        for ck in checks:\n"
    "            if not isinstance(ck, dict):\n"
    "                continue\n"
    "            total += 1\n"
    "            checks_evaluated += 1\n"
    "            ok = bool(ck.get(\"passed\", False))\n"
    "            is_hard = bool(ck.get(\"hard\", True))\n"
    "            if ok:\n"
    "                passed += 1\n"
    "            else:\n"
    "                failed_checks.append({\n"
    "                    \"constraint\": str(ck.get(\"name\") or ck.get(\"clause\") or \"check\"),\n"
    "                    \"hard\": is_hard,\n"
    "                    \"actual\": ck.get(\"actual\"),\n"
    "                    \"limit\": ck.get(\"limit\"),\n"
    "                })\n"
    "                if is_hard:\n"
    "                    hard_ok = False\n"
    "            margin = ck.get(\"margin_pct\")\n"
    "            if isinstance(margin, (int, float)) and math.isfinite(margin):\n"
    "                min_margin = margin if min_margin is None else min(min_margin, float(margin))\n"
    "        p_i = (passed / float(total)) if total > 0 else (1.0 if hard_ok else 0.0)\n"
    "        p_scores.append(p_i)\n"
    "        if hard_ok:\n"
    "            hard_pass_count += 1\n"
    "        else:\n"
    "            failing_items.append({\"id\": iid, \"p\": round(p_i, 4), \"failed_checks\": failed_checks})\n"
    "        if hard_ok and min_margin is not None and min_margin < 5.0:\n"
    "            fragile_items.append({\"id\": iid, \"min_margin_pct\": round(min_margin, 3)})\n"
    "        matrix.append({\n"
    "            \"id\": iid,\n"
    "            \"hard_ok\": hard_ok,\n"
    "            \"p\": round(p_i, 4),\n"
    "            \"passed\": passed,\n"
    "            \"total\": total,\n"
    "            \"min_margin_pct\": round(min_margin, 3) if min_margin is not None else None,\n"
    "            \"failed_checks\": failed_checks,\n"
    "        })\n"
    "    n_items = len(matrix)\n"
    "    hard_pass_rate = round(hard_pass_count / float(n_items), 4) if n_items > 0 else 0.0\n"
    "    mean_p = round(sum(p_scores) / float(n_items), 4) if n_items > 0 else 0.0\n"
    "    g_flag = 1 if (n_items > 0 and checks_evaluated > 0 and hard_pass_count == n_items) else 0\n"
    "    error_code = \"VERIFIER_NO_CHECKS_DEFINED\" if checks_evaluated == 0 else None\n"
    "    return {\n"
    "        \"version\": \"v24\",\n"
    "        \"root_dir\": root_dir,\n"
    "        \"item_count\": n_items,\n"
    "        \"checks_evaluated\": checks_evaluated,\n"
    "        \"error\": error_code,\n"
    "        \"hard_pass_count\": hard_pass_count,\n"
    "        \"hard_pass_rate\": hard_pass_rate,\n"
    "        \"mean_p\": mean_p,\n"
    "        \"G\": g_flag,\n"
    "        \"failing_items\": failing_items,\n"
    "        \"fragile_items\": fragile_items,\n"
    "        \"items\": matrix,\n"
    "    }\n\n"
    "def main():\n"
    "    ap = argparse.ArgumentParser(description=\"Independent item-by-constraint verifier\")\n"
    "    ap.add_argument(\"--root\", default=os.environ.get(\"PLE_VERIFY_ROOT\", \".\"), help=\"Canonical task root directory\")\n"
    "    ap.add_argument(\"--out\", default=\"/tmp/ple_harness/stage/check_matrix.json\", help=\"Output check_matrix.json path\")\n"
    "    ns = ap.parse_args()\n"
    "    report = evaluate_design(os.path.abspath(ns.root))\n"
    "    if ns.out:\n"
    "        parent = os.path.dirname(os.path.abspath(ns.out))\n"
    "        if parent:\n"
    "            os.makedirs(parent, exist_ok=True)\n"
    "        with open(ns.out, \"w\", encoding=\"utf-8\") as fh:\n"
    "            json.dump(report, fh, indent=2)\n"
    "    print(json.dumps({\n"
    "        \"G\": report[\"G\"],\n"
    "        \"item_count\": report[\"item_count\"],\n"
    "        \"checks_evaluated\": report[\"checks_evaluated\"],\n"
    "        \"error\": report[\"error\"],\n"
    "        \"hard_pass_rate\": report[\"hard_pass_rate\"],\n"
    "        \"mean_p\": report[\"mean_p\"],\n"
    "        \"failing_count\": len(report[\"failing_items\"]),\n"
    "        \"fragile_count\": len(report[\"fragile_items\"]),\n"
    "        \"out\": ns.out,\n"
    "    }))\n"
    "    if report[\"checks_evaluated\"] == 0:\n"
    "        print(\"VERIFIER_NO_CHECKS_DEFINED: 0 items/checks evaluated; populate design_ssot.json or tabular deliverables.\", file=sys.stderr)\n"
    "        return 2\n"
    "    return 0 if report[\"G\"] == 1 else 1\n\n"
    "if __name__ == \"__main__\":\n"
    "    raise SystemExit(main())\n"
)

def build_repair_digest(check_matrix: dict, max_bytes: int = 2048) -> str:
    """Build a compact <= max_bytes repair digest from check_matrix.json prioritizing hard failures first."""
    cm = check_matrix if isinstance(check_matrix, dict) else {}
    g_val = int(cm.get("G", 0) or 0)
    hpr = float(cm.get("hard_pass_rate", 0.0) or 0.0)
    mp = float(cm.get("mean_p", 0.0) or 0.0)
    failing = list(cm.get("failing_items") or [])
    fragile = list(cm.get("fragile_items") or [])
    if not failing and isinstance(cm.get("items"), list):
        failing = [it for it in cm["items"] if isinstance(it, dict) and not it.get("hard_ok", True)]

    lines = [
        f"REPAIR_DIGEST | G={g_val} | hard_pass_rate={hpr:.3f} | mean_p={mp:.3f} | failing={len(failing)} | fragile={len(fragile)}",
    ]
    if failing:
        lines.append("HARD_FAILURES (fix before optimizing):")
        for it in failing:
            iid = str(it.get("id") or it.get("item_id") or "?")
            fcs = it.get("failed_checks") or []
            fc_strs = []
            for fc in fcs[:3]:
                if isinstance(fc, dict):
                    cname = str(fc.get("constraint") or fc.get("name") or "check")
                    act = fc.get("actual")
                    lim = fc.get("limit")
                    fc_strs.append(f"{cname}(actual={act},limit={lim})")
                else:
                    fc_strs.append(str(fc))
            row = f"- {iid}: " + ("; ".join(fc_strs) if fc_strs else "hard constraint failed")
            if len(("\n".join(lines) + "\n" + row).encode("utf-8")) > max_bytes - 90:
                lines.append(f"- ... ({len(failing)} total failing items)")
                break
            lines.append(row)
    if fragile and len("\n".join(lines).encode("utf-8")) < max_bytes - 160:
        lines.append("FRAGILE_MARGINS (<5%):")
        for fg in fragile[:8]:
            row = f"- {fg.get('id', '?')}: min_margin={fg.get('min_margin_pct')}%"
            if len(("\n".join(lines) + "\n" + row).encode("utf-8")) > max_bytes - 60:
                break
            lines.append(row)
    out = "\n".join(lines)
    if len(out.encode("utf-8")) > max_bytes:
        out = out.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
    return out


def discrete_coordinate_descent(
    items: list,
    catalog: dict,
    eval_fn,
    objective_fn=None,
    direction: str = "min",
    max_rounds: int = 6,
    perturbation_fn=None,
) -> dict:
    """Feasibility-locked discrete coordinate descent from G=1 Checkpoint A to G=1 Checkpoint B.

    Args:
        items: list of item dicts (each with 'id' and current 'choice' or mutable fields).
        catalog: dict mapping item_id (or '*' default) -> list of candidate choices.
        eval_fn: callable(design_items) -> dict with {'g_feasible': bool, 'objective': float, ...}.
        objective_fn: optional callable(design_items) -> float if eval_fn omits 'objective'.
        direction: 'min' or 'max'.
        max_rounds: max coordinate-descent sweeps.
        perturbation_fn: optional callable(design_items) -> dict {'n_passed': int, 'n_total': int}.
    Returns:
        dict with checkpoint_a_obj, checkpoint_b_obj, g_feasible, improved, moves_accepted,
        rollbacks, rmi, perturbation_report, and best_items.
    """
    import copy as _copy

    dir_min = str(direction or "min").strip().lower() != "max"
    best_items = _copy.deepcopy(list(items or []))

    def _eval(cand_items):
        res = eval_fn(cand_items)
        if not isinstance(res, dict):
            res = {"g_feasible": bool(res)}
        obj = res.get("objective")
        if obj is None and objective_fn is not None:
            obj = float(objective_fn(cand_items))
        return bool(res.get("g_feasible", False)), float(obj if obj is not None else 0.0), res

    def _is_better(new_obj: float, old_obj: float) -> bool:
        return (new_obj < old_obj - 1e-9) if dir_min else (new_obj > old_obj + 1e-9)

    a_feas, a_obj, _ = _eval(best_items)
    cur_feas, cur_obj = a_feas, a_obj
    moves_accepted = 0
    rollbacks = 0

    if cur_feas:
        for _rd in range(max(1, int(max_rounds))):
            improved_round = False
            for idx, item in enumerate(best_items):
                iid = str(item.get("id") or item.get("item_id") or idx)
                cands = catalog.get(iid) if isinstance(catalog, dict) else None
                if cands is None and isinstance(catalog, dict):
                    cands = catalog.get("*")
                if not cands:
                    continue
                orig_item = _copy.deepcopy(item)
                best_local_item = orig_item
                best_local_obj = cur_obj
                for cand in cands:
                    trial_items = _copy.deepcopy(best_items)
                    if isinstance(cand, dict):
                        trial_items[idx].update(cand)
                    else:
                        trial_items[idx]["choice"] = cand
                    t_feas, t_obj, _ = _eval(trial_items)
                    if not t_feas:
                        continue
                    if _is_better(t_obj, best_local_obj):
                        if perturbation_fn is not None:
                            p_rep = perturbation_fn(trial_items)
                            n_tot = int((p_rep or {}).get("n_total", 0) or 0)
                            n_pass = int((p_rep or {}).get("n_passed", 0) or 0)
                            if n_tot > 0 and n_pass < n_tot:
                                rollbacks += 1
                                continue
                        best_local_obj = t_obj
                        best_local_item = _copy.deepcopy(trial_items[idx])
                if _is_better(best_local_obj, cur_obj):
                    best_items[idx] = best_local_item
                    cur_obj = best_local_obj
                    moves_accepted += 1
                    improved_round = True
            if not improved_round:
                break

    pert_report = perturbation_fn(best_items) if (perturbation_fn is not None and cur_feas) else None
    rmi = None
    if isinstance(pert_report, dict):
        nt = int(pert_report.get("n_total", 0) or 0)
        np_ = int(pert_report.get("n_passed", 0) or 0)
        if nt > 0:
            rmi = round(max(0.0, min(1.0, np_ / float(nt))), 4)

    return {
        "checkpoint_a_obj": round(a_obj, 6),
        "checkpoint_b_obj": round(cur_obj, 6),
        "g_feasible": bool(cur_feas),
        "direction": "min" if dir_min else "max",
        "improved": _is_better(cur_obj, a_obj),
        "moves_accepted": moves_accepted,
        "rollbacks": rollbacks,
        "rmi": rmi,
        "perturbation_report": pert_report,
        "best_items": best_items,
    }



def worst_item_first_schedule(check_matrix: dict) -> list:
    """Rank failing/fragile items worst-p-first to maximize mean_p_squared and reach G=1 fastest."""
    cm = check_matrix if isinstance(check_matrix, dict) else {}
    raw_items = cm.get("items") or cm.get("rows") or []
    ranked = []
    for idx, it in enumerate(raw_items):
        if not isinstance(it, dict):
            continue
        item_id = str(it.get("id") or it.get("item_id") or it.get("name") or f"item_{idx + 1}")
        checks = it.get("checks") if isinstance(it.get("checks"), list) else []
        failed_checks = [
            c for c in checks
            if isinstance(c, dict) and (c.get("passed") is False or c.get("pass") is False or c.get("ok") is False)
        ]
        if "p" in it and isinstance(it["p"], (int, float)):
            p_val = float(it["p"])
        elif checks:
            p_val = (len(checks) - len(failed_checks)) / float(len(checks))
        else:
            p_val = 1.0 if (it.get("G", 1) == 1 and it.get("passed", True)) else 0.0
        g_val = int(it.get("G")) if "G" in it and isinstance(it["G"], (int, float)) else (1 if (not failed_checks and p_val >= 0.999999) else 0)
        if g_val == 0 or failed_checks or p_val < 0.999999:
            ranked.append({
                "id": item_id,
                "p": round(p_val, 6),
                "p_squared": round(p_val * p_val, 6),
                "G": g_val,
                "failed_count": len(failed_checks) if failed_checks else (1 if g_val == 0 else 0),
                "failed_checks": [
                    {
                        "name": str(fc.get("name") or fc.get("check") or fc.get("clause_id") or "check"),
                        "actual": fc.get("actual"),
                        "limit": fc.get("limit"),
                        "margin": fc.get("margin"),
                    }
                    for fc in failed_checks[:6]
                ],
            })
    ranked.sort(key=lambda r: (r["p"], -r["failed_count"], r["id"]))
    return ranked


def build_repair_target_digest(check_matrix: dict, max_bytes: int = 1500) -> str:
    """Build a compact <= max_bytes worst-item-first repair digest from check_matrix.json."""
    sched = worst_item_first_schedule(check_matrix)
    cm = check_matrix if isinstance(check_matrix, dict) else {}
    total_items = len(cm.get("items") or cm.get("rows") or [])
    if not sched:
        return f"REPAIR_TARGET_DIGEST: ALL_PASS (0 failing items / {total_items} total; G=1)"
    lines = [
        f"REPAIR_TARGET_DIGEST ({len(sched)}/{total_items} failing items; worst-p-first for mean_p_squared):"
    ]
    cap = max(200, int(max_bytes))
    for r in sched:
        fc_parts = []
        for fc in r["failed_checks"][:3]:
            nm = fc["name"]
            if fc.get("actual") is not None and fc.get("limit") is not None:
                fc_parts.append(f"{nm}({fc['actual']} vs {fc['limit']})")
            else:
                fc_parts.append(nm)
        fc_txt = ", ".join(fc_parts) if fc_parts else "hard_check_failed"
        row = f"- {r['id']} [p={r['p']:.3f}, fails={r['failed_count']}]: {fc_txt}"
        if len(("\n".join(lines) + "\n" + row).encode("utf-8")) > cap - 48:
            lines.append(f"- ... ({len(sched)} total failing items)")
            break
        lines.append(row)
    out = "\n".join(lines)
    if len(out.encode("utf-8")) > cap:
        out = out.encode("utf-8")[:cap].decode("utf-8", errors="ignore")
    return out


def run_repair_then_optimize(
    items: list,
    catalog: dict,
    eval_fn,
    objective_fn=None,
    direction: str = "min",
    max_repair_rounds: int = 4,
    max_opt_rounds: int = 6,
    perturbation_fn=None,
) -> dict:
    """Two-stage solver: Stage A drives G=0 -> G=1 feasibility repair; Stage B runs discrete_coordinate_descent.

    Returns a single unified result dict with stage_a_repaired, g_feasible, checkpoint_a_obj,
    checkpoint_b_obj, improved, moves_accepted, rollbacks, rmi, perturbation_report, and best_items.
    """
    import copy as _copy

    work_items = _copy.deepcopy(list(items or []))

    def _eval_full(cand_items):
        res = eval_fn(cand_items)
        if not isinstance(res, dict):
            res = {"g_feasible": bool(res)}
        obj = res.get("objective")
        if obj is None and objective_fn is not None:
            obj = float(objective_fn(cand_items))
        return bool(res.get("g_feasible", False)), float(obj if obj is not None else 0.0), res

    init_feas, init_obj, init_res = _eval_full(work_items)
    stage_a_repaired = False
    repair_moves = 0

    if not init_feas:
        # Stage A: iterative coordinate feasibility repair (prioritizing failing items if eval_fn reports them)
        for _rd in range(max(1, int(max_repair_rounds))):
            made_progress = False
            for idx, it in enumerate(work_items):
                item_id = it.get("id") if isinstance(it, dict) else idx
                cands = catalog.get(item_id) if isinstance(catalog, dict) else None
                if cands is None and isinstance(catalog, dict):
                    cands = catalog.get("*")
                if not cands:
                    continue
                cur_choice = it.get("choice") if isinstance(it, dict) else it
                cur_feas, _, cur_res = _eval_full(work_items)
                if cur_feas:
                    break
                cur_fails = int(cur_res.get("failing_count", 10**6))
                best_choice = cur_choice
                best_fails = cur_fails
                best_feas = False
                for ch in cands:
                    if ch == cur_choice:
                        continue
                    trial = _copy.deepcopy(work_items)
                    if isinstance(trial[idx], dict):
                        trial[idx]["choice"] = ch
                    else:
                        trial[idx] = ch
                    t_feas, _, t_res = _eval_full(trial)
                    t_fails = int(t_res.get("failing_count", 0 if t_feas else cur_fails))
                    if t_feas and not best_feas:
                        best_feas = True
                        best_choice = ch
                        best_fails = 0
                        break
                    if t_fails < best_fails:
                        best_fails = t_fails
                        best_choice = ch
                if best_choice != cur_choice:
                    if isinstance(work_items[idx], dict):
                        work_items[idx]["choice"] = best_choice
                    else:
                        work_items[idx] = best_choice
                    repair_moves += 1
                    made_progress = True
                    if best_feas:
                        break
            cur_feas_after, _, _ = _eval_full(work_items)
            if cur_feas_after:
                stage_a_repaired = True
                break
            if not made_progress:
                break

    feas_after_a, obj_after_a, _ = _eval_full(work_items)
    if not feas_after_a:
        return {
            "stage_a_repaired": False,
            "repair_moves": repair_moves,
            "g_feasible": False,
            "checkpoint_a_obj": init_obj,
            "checkpoint_b_obj": obj_after_a,
            "improved": False,
            "moves_accepted": 0,
            "rollbacks": 0,
            "rmi": None,
            "perturbation_report": None,
            "best_items": work_items,
        }

    opt = discrete_coordinate_descent(
        items=work_items,
        catalog=catalog,
        eval_fn=eval_fn,
        objective_fn=objective_fn,
        direction=direction,
        max_rounds=max_opt_rounds,
        perturbation_fn=perturbation_fn,
    )
    opt["stage_a_repaired"] = stage_a_repaired
    opt["repair_moves"] = repair_moves
    return opt


# ==============================================================================
# v27 UNIVERSAL MULTI-DISCIPLINE ENGINEERING KERNELS (ZERO HARDCODING)
# ==============================================================================
def darcy_weisbach_headloss(
    length_m: float,
    diameter_m: float,
    velocity_m_s: float,
    roughness_m: float = 0.000045,
    kinematic_viscosity_m2_s: float = 1.004e-6,
    density_kg_m3: float = 998.2,
    g: float = 9.80665,
) -> dict[str, Any]:
    """Universal Darcy-Weisbach pipe headloss and Colebrook-White friction factor."""
    L = float(length_m)
    D = float(diameter_m)
    V = abs(float(velocity_m_s))
    eps = max(0.0, float(roughness_m))
    nu = max(1e-12, float(kinematic_viscosity_m2_s))
    if D <= 0.0 or L < 0.0:
        raise ValueError("diameter_m must be > 0 and length_m >= 0")
    if V == 0.0:
        return {
            "reynolds": 0.0,
            "friction_factor": 0.0,
            "headloss_m": 0.0,
            "pressure_drop_pa": 0.0,
            "regime": "static",
        }
    re = (V * D) / nu
    if re < 2300.0:
        ff = 64.0 / max(re, 1e-9)
        regime = "laminar"
    else:
        rel_rough = eps / D
        denom = math.log10((rel_rough / 3.7) + (5.74 / (re ** 0.9)))
        ff = 0.25 / (denom * denom)
        # 3-iteration Colebrook-White Newton refinement
        inv_sqrt_f = 1.0 / math.sqrt(max(ff, 1e-12))
        for _ in range(3):
            arg = (rel_rough / 3.7) + (2.51 * inv_sqrt_f / re)
            if arg <= 0.0:
                break
            g_val = inv_sqrt_f + 2.0 * math.log10(arg)
            dg_val = 1.0 + (2.0 / math.log(10.0)) * ((2.51 / re) / arg)
            inv_sqrt_f -= g_val / max(dg_val, 1e-12)
        ff = 1.0 / max(inv_sqrt_f * inv_sqrt_f, 1e-12)
        regime = "turbulent" if re >= 4000.0 else "transitional"
    hf = ff * (L / D) * (V * V) / (2.0 * g)
    dp = float(density_kg_m3) * g * hf
    return {
        "reynolds": round(re, 3),
        "friction_factor": round(ff, 6),
        "headloss_m": round(hf, 6),
        "pressure_drop_pa": round(dp, 3),
        "regime": regime,
    }


def manning_open_channel_flow(
    area_m2: float,
    wetted_perimeter_m: float,
    slope: float,
    manning_n: float,
) -> dict[str, Any]:
    """Universal SI Manning open-channel velocity and volumetric discharge."""
    A = float(area_m2)
    P = float(wetted_perimeter_m)
    S = float(slope)
    n = float(manning_n)
    if A <= 0.0 or P <= 0.0 or S < 0.0 or n <= 0.0:
        raise ValueError("area_m2, wetted_perimeter_m, manning_n must be > 0 and slope >= 0")
    rh = A / P
    v = (1.0 / n) * (rh ** (2.0 / 3.0)) * math.sqrt(S)
    q = v * A
    return {
        "hydraulic_radius_m": round(rh, 6),
        "velocity_m_s": round(v, 6),
        "discharge_m3_s": round(q, 6),
    }


def terzaghi_bearing_capacity(
    cohesion_kpa: float,
    gamma_kn_m3: float,
    depth_m: float,
    width_m: float,
    phi_deg: float,
    shape: str = "strip",
    fs: float = 3.0,
) -> dict[str, Any]:
    """Universal Terzaghi shallow-foundation ultimate & allowable bearing capacity."""
    c = max(0.0, float(cohesion_kpa))
    gamma = max(0.0, float(gamma_kn_m3))
    df = max(0.0, float(depth_m))
    B = float(width_m)
    phi = float(phi_deg)
    if B <= 0.0 or fs <= 0.0 or not (0.0 <= phi < 55.0):
        raise ValueError("width_m > 0, fs > 0, and 0 <= phi_deg < 55 required")
    phi_rad = math.radians(phi)
    if phi == 0.0:
        nq = 1.0
        nc = 5.7
        ng = 0.0
    else:
        a = math.exp((0.75 * math.pi - 0.5 * phi_rad) * math.tan(phi_rad))
        nq = (a * a) / (2.0 * (math.cos(math.radians(45.0 + 0.5 * phi)) ** 2))
        nc = (nq - 1.0) / math.tan(phi_rad)
        # Standard Terzaghi K_p_gamma approximation (Coduto / Das)
        ng = 2.0 * (nq + 1.0) * math.tan(phi_rad)
    shp = (shape or "strip").strip().lower()
    sc, sg = 1.0, 0.5
    if shp == "square":
        sc, sg = 1.3, 0.4
    elif shp in ("circular", "circle", "round"):
        sc, sg = 1.3, 0.3
    q_overburden = gamma * df
    q_ult = sc * c * nc + q_overburden * nq + sg * gamma * B * ng
    q_allow = q_ult / float(fs)
    return {
        "Nc": round(nc, 4),
        "Nq": round(nq, 4),
        "Ngamma": round(ng, 4),
        "q_ult_kpa": round(q_ult, 4),
        "q_allow_kpa": round(q_allow, 4),
        "shape": shp,
        "fs": float(fs),
    }


def segment_aabb_min_distance_3d(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    box_min: tuple[float, float, float],
    box_max: tuple[float, float, float],
    samples: int = 64,
) -> float:
    """Minimum Euclidean clearance between 3D segment p0-p1 and axis-aligned box [box_min, box_max]."""
    bmin = [min(float(box_min[i]), float(box_max[i])) for i in range(3)]
    bmax = [max(float(box_min[i]), float(box_max[i])) for i in range(3)]
    a = [float(p0[i]) for i in range(3)]
    b = [float(p1[i]) for i in range(3)]

    def _pt_box_dist2(pt: list[float]) -> float:
        d2 = 0.0
        for i in range(3):
            if pt[i] < bmin[i]:
                d2 += (bmin[i] - pt[i]) ** 2
            elif pt[i] > bmax[i]:
                d2 += (pt[i] - bmax[i]) ** 2
        return d2

    # Slab intersection test first (exact 0.0 if segment pierces box)
    t_lo, t_hi = 0.0, 1.0
    pierces = True
    for i in range(3):
        d = b[i] - a[i]
        if abs(d) < 1e-12:
            if a[i] < bmin[i] or a[i] > bmax[i]:
                pierces = False
                break
        else:
            t1 = (bmin[i] - a[i]) / d
            t2 = (bmax[i] - a[i]) / d
            if t1 > t2:
                t1, t2 = t2, t1
            t_lo = max(t_lo, t1)
            t_hi = min(t_hi, t2)
            if t_lo > t_hi:
                pierces = False
                break
    if pierces and t_lo <= t_hi:
        return 0.0

    # Golden-section refinement on unimodal convex distance^2(t) over [0, 1]
    n_s = max(16, int(samples))
    best_t = 0.0
    best_d2 = _pt_box_dist2(a)
    for k in range(1, n_s + 1):
        t = k / float(n_s)
        pt = [a[i] + t * (b[i] - a[i]) for i in range(3)]
        d2 = _pt_box_dist2(pt)
        if d2 < best_d2:
            best_d2 = d2
            best_t = t
    lo = max(0.0, best_t - 1.0 / n_s)
    hi = min(1.0, best_t + 1.0 / n_s)
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    for _ in range(32):
        m1 = hi - phi * (hi - lo)
        m2 = lo + phi * (hi - lo)
        d1 = _pt_box_dist2([a[i] + m1 * (b[i] - a[i]) for i in range(3)])
        d2 = _pt_box_dist2([a[i] + m2 * (b[i] - a[i]) for i in range(3)])
        if d1 < d2:
            hi = m2
            best_d2 = min(best_d2, d1)
        else:
            lo = m1
            best_d2 = min(best_d2, d2)
    return round(math.sqrt(max(0.0, best_d2)), 6)


def check_graph_reachability(
    nodes: list[str],
    edges: list[tuple[str, str]],
    source: str,
    targets: list[str] | None = None,
    directed: bool = False,
) -> dict[str, Any]:
    """Universal BFS connectivity/reachability checker for networks, circuits, and piping."""
    node_set = {str(n) for n in nodes}
    adj: dict[str, list[str]] = {n: [] for n in node_set}
    for u, v in edges:
        su, sv = str(u), str(v)
        node_set.add(su)
        node_set.add(sv)
        adj.setdefault(su, []).append(sv)
        if not directed:
            adj.setdefault(sv, []).append(su)
        else:
            adj.setdefault(sv, [])
    src = str(source)
    visited: set[str] = set()
    if src in node_set:
        q = [src]
        visited.add(src)
        while q:
            cur = q.pop(0)
            for nxt in adj.get(cur, ()):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
    check_targets = [str(t) for t in targets] if targets is not None else sorted(node_set)
    reachable = [t for t in check_targets if t in visited]
    unreachable = [t for t in check_targets if t not in visited]
    # Undirected connected components count
    undir: dict[str, set[str]] = {n: set() for n in node_set}
    for u, v in edges:
        su, sv = str(u), str(v)
        undir[su].add(sv)
        undir[sv].add(su)
    seen_cc: set[str] = set()
    cc_count = 0
    for n in sorted(node_set):
        if n in seen_cc:
            continue
        cc_count += 1
        stack = [n]
        seen_cc.add(n)
        while stack:
            cur = stack.pop()
            for nxt in undir[cur]:
                if nxt not in seen_cc:
                    seen_cc.add(nxt)
                    stack.append(nxt)
    return {
        "source": src,
        "reachable": reachable,
        "unreachable": unreachable,
        "all_reachable": len(unreachable) == 0 and src in node_set,
        "components_count": cc_count,
    }


def branch_and_bound_discrete_min_cost(
    items: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
    eval_fn: Any,
    objective_fn: Any,
    max_nodes: int = 25000,
    perturbation_pct: float = 0.0025,
) -> dict[str, Any]:
    """Exact Branch-and-Bound discrete catalog optimizer with lower-bound pruning & RMI check.

    For each item, filters locally feasible catalog options, orders them by incremental
    objective, computes an additive lower bound for remaining items, and explores exact
    combinations up to `max_nodes` with branch pruning. Verifies `+-perturbation_pct`
    robustness on the winning solution.
    """
    n_items = len(items)
    if n_items == 0 or not catalog:
        return {
            "g_feasible": False,
            "best_obj": None,
            "best_items": [],
            "lower_bound": None,
            "duality_gap": None,
            "nodes_explored": 0,
            "pruned_nodes": 0,
            "rmi": 0.0,
            "optimal_certified": False,
        }

    # Build per-item candidate lists sorted by marginal cost
    per_item_cands: list[list[tuple[float, dict[str, Any]]]] = []
    min_costs: list[float] = []
    for item in items:
        cands: list[tuple[float, dict[str, Any]]] = []
        for opt in catalog:
            cand = dict(item)
            cand.update(opt)
            try:
                ok = bool(eval_fn(cand))
            except Exception:
                ok = False
            if ok:
                try:
                    c_val = float(objective_fn([cand]))
                except Exception:
                    c_val = float("inf")
                cands.append((c_val, cand))
        cands.sort(key=lambda x: x[0])
        if not cands:
            return {
                "g_feasible": False,
                "best_obj": None,
                "best_items": [],
                "lower_bound": None,
                "duality_gap": None,
                "nodes_explored": 0,
                "pruned_nodes": 0,
                "rmi": 0.0,
                "optimal_certified": False,
            }
        per_item_cands.append(cands)
        min_costs.append(cands[0][0])

    # Suffix sum of per-item lower bounds
    suffix_lb = [0.0] * (n_items + 1)
    for idx in range(n_items - 1, -1, -1):
        suffix_lb[idx] = suffix_lb[idx + 1] + min_costs[idx]
    global_lb = suffix_lb[0]

    best_obj = float("inf")
    best_choice: list[dict[str, Any]] | None = None
    nodes_explored = 0
    pruned_nodes = 0
    exhausted = True

    def _dfs(idx: int, cur_items: list[dict[str, Any]], cur_sum: float) -> None:
        nonlocal best_obj, best_choice, nodes_explored, pruned_nodes, exhausted
        if nodes_explored >= max_nodes:
            exhausted = False
            return
        if cur_sum + suffix_lb[idx] >= best_obj - 1e-12:
            pruned_nodes += 1
            return
        if idx == n_items:
            nodes_explored += 1
            try:
                tot = float(objective_fn(cur_items))
            except Exception:
                return
            if tot < best_obj:
                best_obj = tot
                best_choice = [dict(x) for x in cur_items]
            return
        for c_val, cand in per_item_cands[idx]:
            if nodes_explored >= max_nodes:
                exhausted = False
                return
            if cur_sum + c_val + suffix_lb[idx + 1] >= best_obj - 1e-12:
                pruned_nodes += 1
                break
            nodes_explored += 1
            cur_items.append(cand)
            _dfs(idx + 1, cur_items, cur_sum + c_val)
            cur_items.pop()

    _dfs(0, [], 0.0)
    if best_choice is None:
        return {
            "g_feasible": False,
            "best_obj": None,
            "best_items": [],
            "lower_bound": round(global_lb, 6),
            "duality_gap": None,
            "nodes_explored": nodes_explored,
            "pruned_nodes": pruned_nodes,
            "rmi": 0.0,
            "optimal_certified": False,
        }

    # Verify +-perturbation_pct robustness across numeric item parameters
    rmi_trials = 0
    rmi_passed = 0
    eps = abs(float(perturbation_pct))
    for mult in (1.0 - eps, 1.0 + eps):
        for sign_mode in ("all", "demand"):
            rmi_trials += 1
            ok_all = True
            for it in best_choice:
                pert = dict(it)
                for k, v in it.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        if sign_mode == "all" or any(tok in k.lower() for tok in ("load", "current", "flow", "demand", "length", "force", "power")):
                            pert[k] = float(v) * mult
                try:
                    if not bool(eval_fn(pert)):
                        ok_all = False
                        break
                except Exception:
                    ok_all = False
                    break
            if ok_all:
                rmi_passed += 1
    rmi_val = round(rmi_passed / max(rmi_trials, 1), 4)
    d_gap = round(max(0.0, (best_obj - global_lb) / max(abs(best_obj), 1e-12)), 6)
    return {
        "g_feasible": True,
        "best_obj": round(best_obj, 6),
        "best_items": best_choice,
        "lower_bound": round(global_lb, 6),
        "duality_gap": d_gap,
        "nodes_explored": nodes_explored,
        "pruned_nodes": pruned_nodes,
        "rmi": rmi_val,
        "optimal_certified": bool(exhausted or d_gap < 1e-6),
    }

'''


def solve_discrete_min_cost(
    items: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
    hard_constraints_fn: Any,
    cost_fn: Any,
    parallel_runs: tuple[int, ...] = (1, 2, 3, 4),
    safety_margin_pct: float = 0.0,
    cliff_threshold_pct: float = 0.15,
) -> dict[str, Any]:
    """Provably globally minimum-cost G=1 discrete catalog + parallel-run optimizer with Rounding-Cliff Guard.

    Args:
        items: List of engineering design items (e.g. circuits, beams, ducts), each with an "id".
        catalog: List of discrete catalog entries (sorted or unsorted).
        hard_constraints_fn: Callable(item, entry, n_parallel) -> dict[str, float] mapping
            constraint_name -> margin_pct (where margin_pct >= safety_margin_pct means PASS).
        cost_fn: Callable(item, entry, n_parallel) -> float total cost for that item.
        parallel_runs: Candidate parallel-run multipliers (default 1x..4x).
        safety_margin_pct: Minimum required percentage headroom above hard limit (default 0.0%).
        cliff_threshold_pct: Flag any binding margin within this % of the hard limit (default 0.15%).

    Returns:
        Dict with `feasible`, `optimal_cost`, `naive_baseline_cost`, `savings_pct`,
        `selections`, `rounding_cliff_flags`, and `infeasible_items`.
    """
    selections: list[dict[str, Any]] = []
    rounding_cliff_flags: list[dict[str, Any]] = []
    infeasible_items: list[str] = []
    optimal_cost = 0.0
    naive_baseline_cost = 0.0

    for idx, item in enumerate(items):
        item_id = str(item.get("id") or f"item_{idx + 1}")
        feasible_candidates: list[tuple[float, float, str, int, dict[str, Any], dict[str, float]]] = []
        for entry in catalog:
            for n_par in parallel_runs:
                margins = hard_constraints_fn(item, entry, n_par) or {}
                if not margins:
                    continue
                min_name, min_margin = min(margins.items(), key=lambda kv: float(kv[1]))
                if float(min_margin) >= float(safety_margin_pct):
                    c = float(cost_fn(item, entry, n_par))
                    # Sort key: minimize cost, tie-break toward higher safety margin
                    feasible_candidates.append((c, -float(min_margin), str(min_name), int(n_par), entry, dict(margins)))

        if not feasible_candidates:
            infeasible_items.append(item_id)
            continue

        feasible_candidates.sort(key=lambda t: (t[0], t[1]))
        best_cost, neg_margin, bind_name, best_n, best_entry, best_margins = feasible_candidates[0]
        # Naive compliant baseline: median feasible cost (or first conservative catalog hit)
        naive_cost = feasible_candidates[len(feasible_candidates) // 2][0]
        best_margin = -neg_margin
        optimal_cost += best_cost
        naive_baseline_cost += naive_cost

        rec = {
            "item_id": item_id,
            "entry": best_entry,
            "parallel_runs": best_n,
            "cost": round(best_cost, 6),
            "binding_constraint": bind_name,
            "min_margin_pct": round(best_margin, 4),
            "margins": {k: round(float(v), 4) for k, v in best_margins.items()},
        }
        selections.append(rec)
        if best_margin < float(cliff_threshold_pct):
            rounding_cliff_flags.append({
                "item_id": item_id,
                "binding_constraint": bind_name,
                "min_margin_pct": round(best_margin, 4),
                "warning": f"Margin {best_margin:.4f}% is within {cliff_threshold_pct}% rounding-cliff threshold",
            })

    savings_pct = (
        ((naive_baseline_cost - optimal_cost) / naive_baseline_cost * 100.0)
        if naive_baseline_cost > 0
        else 0.0
    )
    return {
        "feasible": len(infeasible_items) == 0,
        "optimal_cost": round(optimal_cost, 6),
        "naive_baseline_cost": round(naive_baseline_cost, 6),
        "savings_pct": round(savings_pct, 4),
        "selections": selections,
        "rounding_cliff_flags": rounding_cliff_flags,
        "infeasible_items": infeasible_items,
    }


def compute_duality_gap(o_primal: float, o_bound: float) -> float:
    """U4 Duality-Gap metric: gamma = |O_primal - O_bound| / max(|O_bound|, 1e-9)."""
    return abs(float(o_primal) - float(o_bound)) / max(abs(float(o_bound)), 1e-9)


def certify_robustness_envelope(
    design: Any,
    nominal_params: dict[str, float],
    evaluate_margins_fn: Any,
    tolerances: dict[str, float] | None = None,
    n_trials: int = 256,
    seed: int = 42,
    default_rel_tol: float = 0.01,
) -> dict[str, Any]:
    """U3 Robustness-Margin Envelope Certifier + Counterfactual G-Flip Ablation.

    Perturbs uncertain numeric parameters across deterministic corner cases (+/- tol) and
    seeded Monte Carlo samples (<0.5s) to compute:
      - rmi: Robustness Margin Index = fraction of perturbed scenarios keeping G=1 (all margins >= 0).
      - fragile: True if rmi < 1.0 (design sits on a rounding/table cliff).
      - worst_case_margin_pct & worst_case_constraint.
      - counterfactual_g_flip_subset: minimal sorted set of constraint IDs that flipped G=0.
    """
    import random

    rng = random.Random(int(seed))
    keys = sorted(nominal_params.keys())
    tols = {
        k: abs(float((tolerances or {}).get(k, default_rel_tol)))
        for k in keys
    }

    nom_margins = evaluate_margins_fn(design, dict(nominal_params)) or {}
    if not nom_margins:
        return {
            "rmi": 0.0,
            "fragile": True,
            "nominal_passed": False,
            "nominal_min_margin_pct": -100.0,
            "worst_case_margin_pct": -100.0,
            "worst_case_constraint": "none",
            "n_trials": 0,
            "counterfactual_g_flip_subset": [],
        }

    nom_min_name, nom_min_val = min(nom_margins.items(), key=lambda kv: float(kv[1]))
    nom_passed = float(nom_min_val) >= 0.0

    # Build deterministic worst-case corners + seeded uniform perturbation trials
    scenarios: list[dict[str, float]] = [dict(nominal_params)]
    if keys:
        # All-up and all-down global corners
        scenarios.append({k: float(nominal_params[k]) * (1.0 + tols[k]) for k in keys})
        scenarios.append({k: float(nominal_params[k]) * (1.0 - tols[k]) for k in keys})
        # One-at-a-time +/- corners for counterfactual sensitivity
        for k in keys:
            up = dict(nominal_params)
            up[k] = float(nominal_params[k]) * (1.0 + tols[k])
            dn = dict(nominal_params)
            dn[k] = float(nominal_params[k]) * (1.0 - tols[k])
            scenarios.append(up)
            scenarios.append(dn)

    target_total = max(len(scenarios), int(n_trials))
    while len(scenarios) < target_total:
        scenarios.append({
            k: float(nominal_params[k]) * (1.0 + rng.uniform(-tols[k], tols[k]))
            for k in keys
        })

    passed_trials = 0
    worst_val = float(nom_min_val)
    worst_name = str(nom_min_name)
    flipped_constraints: set[str] = set()

    for params in scenarios:
        m = evaluate_margins_fn(design, params) or {}
        if not m:
            continue
        b_name, b_val = min(m.items(), key=lambda kv: float(kv[1]))
        b_f = float(b_val)
        if b_f < worst_val:
            worst_val = b_f
            worst_name = str(b_name)
        if b_f >= 0.0:
            passed_trials += 1
        else:
            for ck, cv in m.items():
                if float(cv) < 0.0:
                    flipped_constraints.add(str(ck))

    rmi = passed_trials / max(len(scenarios), 1)
    return {
        "rmi": round(rmi, 6),
        "fragile": rmi < 1.0,
        "nominal_passed": nom_passed,
        "nominal_min_margin_pct": round(float(nom_min_val), 4),
        "worst_case_margin_pct": round(worst_val, 4),
        "worst_case_constraint": worst_name,
        "n_trials": len(scenarios),
        "counterfactual_g_flip_subset": sorted(flipped_constraints),
    }


def evaluate_minimax_hypotheses(
    candidates: list[dict[str, Any]],
    hypotheses: list[dict[str, Any]],
    evaluate_fn: Any,
    cost_fn: Any,
) -> dict[str, Any]:
    """U5 Single-Pass Minimax Clause Forking across competing spec interpretations H1..Hn.

    Picks the lowest-cost candidate keeping G=1 across ALL credible hypotheses.
    If interpretations are strictly mutually exclusive, selects the lowest-cost candidate
    passing the highest-precedence hypothesis and emits governing precedence documentation.
    """
    if not candidates or not hypotheses:
        return {
            "selected": None,
            "mode": "empty",
            "satisfies_all_hypotheses": False,
            "precedence_note": "No candidates or hypotheses supplied.",
        }

    universal: list[tuple[float, float, dict[str, Any], dict[str, float]]] = []
    per_cand_scores: list[dict[str, Any]] = []

    for cand in candidates:
        c_cost = float(cost_fn(cand))
        h_margins: dict[str, float] = {}
        all_ok = True
        for h in hypotheses:
            hid = str(h.get("id") or "H")
            res = evaluate_fn(cand, h)
            if isinstance(res, dict):
                min_m = min((float(v) for v in res.values()), default=-1.0)
            else:
                min_m = 1.0 if bool(res) else -1.0
            h_margins[hid] = round(min_m, 4)
            if min_m < 0.0:
                all_ok = False
        per_cand_scores.append({
            "id": cand.get("id"),
            "cost": round(c_cost, 6),
            "all_ok": all_ok,
            "margins_by_hypothesis": h_margins,
        })
        if all_ok:
            min_across = min(h_margins.values()) if h_margins else 0.0
            universal.append((c_cost, -min_across, cand, h_margins))

    if universal:
        universal.sort(key=lambda t: (t[0], t[1]))
        best_cost, _, best_cand, best_hm = universal[0]
        return {
            "selected": best_cand,
            "mode": "minimax_universal",
            "satisfies_all_hypotheses": True,
            "cost": round(best_cost, 6),
            "margins_by_hypothesis": best_hm,
            "precedence_note": (
                f"Minimax-safe design '{best_cand.get('id')}' satisfies G=1 across all "
                f"{len(hypotheses)} competing interpretations simultaneously."
            ),
            "evaluations": per_cand_scores,
        }

    # Mutually exclusive hypotheses -> pick highest-precedence hypothesis
    sorted_h = sorted(hypotheses, key=lambda h: float(h.get("precedence", 0.0)), reverse=True)
    governing = sorted_h[0]
    gov_id = str(governing.get("id") or "H_gov")
    gov_cands: list[tuple[float, dict[str, Any]]] = []
    for cand in candidates:
        res = evaluate_fn(cand, governing)
        ok = (min((float(v) for v in res.values()), default=-1.0) >= 0.0) if isinstance(res, dict) else bool(res)
        if ok:
            gov_cands.append((float(cost_fn(cand)), cand))
    gov_cands.sort(key=lambda t: t[0])
    chosen = gov_cands[0][1] if gov_cands else candidates[0]
    chosen_cost = gov_cands[0][0] if gov_cands else float(cost_fn(chosen))
    return {
        "selected": chosen,
        "mode": "governing_precedence",
        "satisfies_all_hypotheses": False,
        "governing_hypothesis": gov_id,
        "cost": round(chosen_cost, 6),
        "precedence_note": (
            f"Hypotheses {[h.get('id') for h in sorted_h]} are mutually exclusive; "
            f"selected '{chosen.get('id')}' under governing precedence '{gov_id}' "
            f"(precedence={governing.get('precedence', 0)})."
        ),
        "evaluations": per_cand_scores,
    }


def validate_clause_ledger_zero_drop(
    stage1_clauses: list[dict[str, Any]],
    evaluated_constraints: list[dict[str, Any]],
) -> dict[str, Any]:
    """U5: Typed Clause Assertion Ledger zero-drop audit.

    Every clause registered in Stage 1 must have an evaluated `actual` and `passed` status
    in `evaluated_constraints` with zero silent omissions before Stage 2->3 or Stage 4->done.
    """
    eval_by_id: dict[str, dict[str, Any]] = {}
    for c in evaluated_constraints or []:
        if isinstance(c, dict) and c.get("id"):
            eval_by_id[str(c["id"])] = c

    dropped_ids: list[str] = []
    missing_actual_ids: list[str] = []
    failed_ids: list[str] = []
    for cl in stage1_clauses or []:
        cid = str(cl.get("id") or "")
        if not cid:
            continue
        ev = eval_by_id.get(cid)
        if ev is None:
            dropped_ids.append(cid)
            continue
        if "actual" not in ev or ev.get("actual") is None:
            missing_actual_ids.append(cid)
        if ev.get("passed") is not True:
            failed_ids.append(cid)

    passed = not (dropped_ids or missing_actual_ids or failed_ids)
    return {
        "passed": passed,
        "total_stage1_clauses": len([c for c in (stage1_clauses or []) if c.get("id")]),
        "dropped_ids": dropped_ids,
        "missing_actual_ids": missing_actual_ids,
        "failed_ids": failed_ids,
    }


def verify_differential_consensus(
    primary_results: dict[str, float | bool],
    independent_results: dict[str, float | bool],
    rel_tol: float = 0.005,
) -> dict[str, Any]:
    """U6: Differential Double-Derivation Consensus check.

    Compares primary solver values against an independent closed-form/lookup check and flags
    any relative discrepancy > rel_tol (default 0.5%) or any boolean feasibility disagreement.
    """
    discrepancies: list[dict[str, Any]] = []
    checked = 0
    for key, p_val in (primary_results or {}).items():
        if key not in (independent_results or {}):
            continue
        i_val = independent_results[key]
        checked += 1
        if isinstance(p_val, bool) or isinstance(i_val, bool):
            if bool(p_val) != bool(i_val):
                discrepancies.append({
                    "key": key,
                    "primary": bool(p_val),
                    "independent": bool(i_val),
                    "reason": "boolean_feasibility_disagreement",
                })
        else:
            pf, ifl = float(p_val), float(i_val)
            denom = max(abs(pf), abs(ifl), 1e-9)
            rel_err = abs(pf - ifl) / denom
            if rel_err > float(rel_tol):
                discrepancies.append({
                    "key": key,
                    "primary": pf,
                    "independent": ifl,
                    "rel_error": round(rel_err, 6),
                    "reason": f"rel_error {rel_err:.4%} > {rel_tol:.2%}",
                })
    return {
        "passed": len(discrepancies) == 0,
        "checked_keys": checked,
        "rel_tol": float(rel_tol),
        "discrepancies": discrepancies,
    }


def record_constraint_proof(
    clause_id: str,
    actual: float,
    limit: float,
    op: str = "<=",
    unit: str = "",
    source: str = "",
    artifact_path: str = "",
    path: str = "/tmp/ple_harness/stage/calc_sheet.json",
) -> dict[str, Any]:
    """Deterministically compute pass/margin and atomically merge a ConstraintProof into calc_sheet.json."""
    import json as _json
    import os as _os

    cid = str(clause_id).strip()
    a_val = float(actual)
    l_val = float(limit)
    op_clean = str(op or "<=").strip()

    if op_clean == "<=":
        passed = a_val <= l_val + 1e-9
        margin_pct = ((l_val - a_val) / max(abs(l_val), 1e-9)) * 100.0
    elif op_clean == "<":
        passed = a_val < l_val
        margin_pct = ((l_val - a_val) / max(abs(l_val), 1e-9)) * 100.0
    elif op_clean == ">=":
        passed = a_val >= l_val - 1e-9
        margin_pct = ((a_val - l_val) / max(abs(l_val), 1e-9)) * 100.0
    elif op_clean == ">":
        passed = a_val > l_val
        margin_pct = ((a_val - l_val) / max(abs(l_val), 1e-9)) * 100.0
    elif op_clean in ("==", "="):
        passed = abs(a_val - l_val) <= max(1e-6, 1e-4 * max(abs(l_val), 1.0))
        margin_pct = 0.0 if passed else -abs(a_val - l_val) / max(abs(l_val), 1e-9) * 100.0
    else:
        passed = False
        margin_pct = 0.0

    entry: dict[str, Any] = {
        "id": cid,
        "check_type": "numeric",
        "actual": a_val,
        "operator": op_clean,
        "limit": l_val,
        "units": str(unit or ""),
        "margin_pct": round(margin_pct, 4),
        "passed": bool(passed),
        "source": str(source or ""),
        "artifact_path": str(artifact_path or ""),
    }

    existing: dict[str, Any] = {"constraints": []}
    if path and _os.path.isfile(path):
        try:
            loaded = _json.loads(open(path, "r", encoding="utf-8").read())
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {"constraints": []}

    items = existing.get("constraints")
    if isinstance(items, dict):
        items[cid] = entry
        existing["constraints"] = items
    else:
        lst = list(items) if isinstance(items, list) else []
        replaced = False
        for i, it in enumerate(lst):
            if isinstance(it, dict) and str(it.get("id", "")).strip() == cid:
                lst[i] = entry
                replaced = True
                break
        if not replaced:
            lst.append(entry)
        existing["constraints"] = lst

    if path:
        parent = _os.path.dirname(path)
        if parent:
            _os.makedirs(parent, exist_ok=True)
        tmp = f"{path}.tmp.{_os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            _json.dump(existing, fh, indent=2)
        _os.replace(tmp, path)

    return entry


def write_opt_metrics(
    checkpoint_a_obj: float,
    checkpoint_b_obj: float,
    g_feasible: bool = True,
    objective_key: str = "total_cost",
    direction: str = "min",
    relaxed_bound: float | None = None,
    solver_used: str = "",
    solver_status: str = "feasible",
    source_script: str = "",
    source_artifact: str = "",
    perturbation_report: dict[str, Any] | None = None,
    path: str = "/tmp/ple_harness/stage/opt_metrics.json",
) -> dict[str, Any]:
    """Write provenance-backed opt_metrics.json (never fabricating 0.0 duality_gap or 1.0 RMI)."""
    import json as _json
    import os as _os

    oa = float(checkpoint_a_obj)
    ob = float(checkpoint_b_obj)
    dir_clean = str(direction or "min").strip().lower()
    st_clean = str(solver_status or "feasible").strip().lower()

    duality_gap: float | None = None
    if relaxed_bound is not None and st_clean == "optimal":
        rb = float(relaxed_bound)
        valid_bound = (rb <= ob * 1.001 + 1e-9) if dir_clean == "min" else (rb >= ob * 0.999 - 1e-9)
        if valid_bound and max(abs(ob), 1e-9) > 0:
            duality_gap = round(abs(ob - rb) / max(abs(ob), 1e-9), 6)

    rmi: float | None = None
    if isinstance(perturbation_report, dict):
        n_tot = int(perturbation_report.get("n_total", 0) or 0)
        n_pass = int(perturbation_report.get("n_passed", 0) or 0)
        if n_tot >= 4:
            rmi = round(max(0.0, min(1.0, n_pass / float(n_tot))), 4)

    payload: dict[str, Any] = {
        "objective_key": str(objective_key or "total_cost"),
        "direction": dir_clean,
        "checkpoint_a_obj": oa,
        "checkpoint_b_obj": ob,
        "g_feasible": bool(g_feasible),
        "relaxed_bound": float(relaxed_bound) if relaxed_bound is not None else None,
        "duality_gap": duality_gap,
        "rmi": rmi,
        "solver_used": str(solver_used or ""),
        "solver_status": st_clean,
        "source_script": str(source_script or ""),
        "source_artifact": str(source_artifact or ""),
        "perturbation_report": perturbation_report if isinstance(perturbation_report, dict) else None,
        "stop_optimizing": bool(g_feasible and duality_gap is not None and duality_gap < 0.01),
    }

    if path:
        parent = _os.path.dirname(path)
        if parent:
            _os.makedirs(parent, exist_ok=True)
        tmp = f"{path}.tmp.{_os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            _json.dump(payload, fh, indent=2)
        _os.replace(tmp, path)

    return payload

# ==============================================================================
# SINGLE-SOURCE-OF-TRUTH RE-EXPORT FROM PHYSICS_KERNEL_SOURCE (ZERO DUPLICATION)
# ==============================================================================
_PLE_ENG_NS: dict[str, Any] = dict(globals())
exec(compile(PHYSICS_KERNEL_SOURCE, "<ple_eng>", "exec"), _PLE_ENG_NS)
for _k, _v in _PLE_ENG_NS.items():
    if not _k.startswith("__") and _k not in globals():
        globals()[_k] = _v
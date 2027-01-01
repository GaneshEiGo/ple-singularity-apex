r"""harness/state_machine.py — Level 3 Deliverable-First Anytime Blackboard State Machine (v13).

Manages execution stage transitions, HEAVY turn budgets, wall-clock PhaseAnchors,
35% Materialization Directive + 65% Narrow-Tool Emergency Deliverable Synthesis Interrupt,
HARD GATE blocking Stage 3 & Stage 4 when 0 contracted deliverables exist on disk,
and Primal-Dual DualityGapController early-stop convergence (gamma < 0.01 or < 0.5% gain).
"""

from __future__ import annotations

import time
from enum import Enum
from typing import Any

from harness.config import HARNESS_CHECKPOINTS_DIR, PhaseAnchors, TaskTier, TierBudget, get_tier_budget


class ExecutionStage(str, Enum):
    STAGE_1_LOCK = "STAGE_1_LOCK"
    STAGE_2_CHECKPOINT_A = "STAGE_2_CHECKPOINT_A"
    STAGE_3_OPTIMIZE_B = "STAGE_3_OPTIMIZE_B"
    STAGE_4_RED_TEAM = "STAGE_4_RED_TEAM"
    DONE = "DONE"


class BlackboardStateMachine:
    """Explicit 4-stage Deliverable-First Anytime state machine with Checkpoint A/B gates."""

    def __init__(self, agent_timeout_sec: float | None = None) -> None:
        self.start_time: float = time.monotonic()
        self.agent_timeout_sec: float | None = agent_timeout_sec
        self.deadline_mono: float | None = (
            self.start_time + float(agent_timeout_sec)
            if agent_timeout_sec is not None and agent_timeout_sec > 0
            else None
        )
        self.anchors: PhaseAnchors = PhaseAnchors.from_timeout(agent_timeout_sec)
        self.stage: ExecutionStage = ExecutionStage.STAGE_1_LOCK
        self.tier: TaskTier = TaskTier.STANDARD
        self.budget: TierBudget = get_tier_budget(self.tier, self.time_left_sec())
        self.turns_by_stage: dict[str, int] = {}
        self.checkpoint_a_dir: str = f"{HARNESS_CHECKPOINTS_DIR}/A"
        self.checkpoint_a_locked: bool = False
        self.objective_a: float | None = None
        self.objective_b: float | None = None
        self.materialization_warning_fired: bool = False
        self.emergency_synthesis_triggered: bool = False
        self.narrow_tool_mode_active: bool = False
        self.stage3_skipped_reason: str = ""
        self.stage4_skipped_reason: str = ""
        self.duality_controller: DualityGapController = DualityGapController()

    def configure_tier(self, tier: TaskTier) -> TierBudget:
        self.tier = tier
        self.budget = get_tier_budget(tier, self.time_left_sec())
        return self.budget

    def elapsed_sec(self) -> float:
        return max(0.0, time.monotonic() - self.start_time)

    def time_left_sec(self) -> float | None:
        if self.deadline_mono is None:
            return None
        return max(0.0, self.deadline_mono - time.monotonic())

    def past_checkpoint_a_deadline(self) -> bool:
        if self.anchors.checkpoint_a_deadline_sec is None:
            return False
        return self.elapsed_sec() >= self.anchors.checkpoint_a_deadline_sec

    def past_optimize_cutoff(self) -> bool:
        if self.anchors.optimize_cutoff_sec is None:
            return False
        return self.elapsed_sec() >= self.anchors.optimize_cutoff_sec

    def in_verify_buffer(self) -> bool:
        tl = self.time_left_sec()
        return tl is not None and tl <= (self.anchors.verify_buffer_sec + self.anchors.wrap_up_sec)

    def should_wrap_up(self) -> bool:
        tl = self.time_left_sec()
        return tl is not None and tl <= self.anchors.wrap_up_sec

    def safe_req_timeout(self, wrap_up: bool = False) -> float:
        tl = self.time_left_sec()
        if tl is None:
            return 600.0
        reserve = 25.0 if wrap_up else self.anchors.wrap_up_sec
        return max(30.0, min(600.0, tl - reserve))

    def should_fire_materialization_directive(self, stage2_turn: int, stage2_max_turns: int) -> bool:
        """U3 25-35% Materialization Law: prompt early schema-valid file creation before analysis paralysis."""
        if self.materialization_warning_fired or self.checkpoint_a_locked:
            return False
        warn_turn = max(2, int(round(stage2_max_turns * 0.35)))
        time_trigger = (
            self.anchors.checkpoint_a_deadline_sec is not None
            and self.elapsed_sec() >= 0.35 * self.anchors.checkpoint_a_deadline_sec
        )
        return stage2_turn >= warn_turn or time_trigger

    def should_fire_emergency_interrupt(self, stage2_turn: int, stage2_max_turns: int) -> bool:
        """U2/U3 65% Hard Escalation: narrow tools and force immediate Checkpoint A materialization."""
        if self.emergency_synthesis_triggered or self.checkpoint_a_locked:
            return False
        interrupt_turn = max(2, int(round(stage2_max_turns * 0.65)))
        time_trigger = (
            self.anchors.checkpoint_a_deadline_sec is not None
            and self.elapsed_sec() >= 0.65 * self.anchors.checkpoint_a_deadline_sec
        )
        return stage2_turn >= interrupt_turn or time_trigger or self.past_checkpoint_a_deadline()

    def record_turn(self, stage: ExecutionStage) -> None:
        key = stage.value
        self.turns_by_stage[key] = self.turns_by_stage.get(key, 0) + 1

    def enforce_post_stage2_gate(self, created_or_modified_files: list[str]) -> bool:
        """HARD GATE: Block Stage 3 & Stage 4 if 0 contracted deliverables exist on disk."""
        if not created_or_modified_files:
            self.stage3_skipped_reason = "BLOCKED: ZERO_DELIVERABLES_WRITTEN"
            self.stage4_skipped_reason = "BLOCKED: ZERO_DELIVERABLES_WRITTEN"
            self.stage = ExecutionStage.DONE
            return False
        return True

    def can_enter_stage3(self) -> bool:
        if self.stage == ExecutionStage.DONE:
            return False
        if self.budget.stage3_optimize_b <= 0:
            self.stage3_skipped_reason = "Skipped: tier budget allocates 0 turns to Stage 3."
            return False
        if not self.checkpoint_a_locked:
            self.stage3_skipped_reason = "BLOCKED: Checkpoint A is not locked on disk."
            return False
        if self.past_optimize_cutoff() or self.in_verify_buffer() or self.should_wrap_up():
            self.stage3_skipped_reason = "Skipped: wall-clock optimize cutoff reached."
            return False
        self.stage = ExecutionStage.STAGE_3_OPTIMIZE_B
        return True

    def can_enter_stage4(self, created_or_modified_files: list[str]) -> bool:
        if self.stage == ExecutionStage.DONE:
            return False
        if not created_or_modified_files:
            self.stage4_skipped_reason = "BLOCKED: ZERO_DELIVERABLES_WRITTEN"
            return False
        if self.budget.stage4_red_team <= 0 or self.should_wrap_up():
            self.stage4_skipped_reason = "Skipped: tier budget or wrap-up deadline."
            return False
        self.stage = ExecutionStage.STAGE_4_RED_TEAM
        return True

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage.value,
            "tier": self.tier.value,
            "elapsed_sec": round(self.elapsed_sec(), 2),
            "turns_by_stage": dict(self.turns_by_stage),
            "checkpoint_a_locked": self.checkpoint_a_locked,
            "materialization_warning_fired": self.materialization_warning_fired,
            "emergency_synthesis_triggered": self.emergency_synthesis_triggered,
            "narrow_tool_mode_active": self.narrow_tool_mode_active,
            "stage3_skipped_reason": self.stage3_skipped_reason,
            "stage4_skipped_reason": self.stage4_skipped_reason,
        }


class DualityGapController:
    """U7 Pareto-Frontier Stopping Controller tracking primal-dual gap gamma, RMI, and token-rent."""

    def __init__(
        self,
        gamma_threshold: float = 0.01,
        min_rel_improvement: float = 0.005,
        stall_passes_limit: int = 2,
    ) -> None:
        self.gamma_threshold = float(gamma_threshold)
        self.min_rel_improvement = float(min_rel_improvement)
        self.stall_passes_limit = int(stall_passes_limit)
        self.best_primal: float | None = None
        self.best_bound: float | None = None
        self.last_gamma: float | None = None
        self.last_rmi: float | None = None
        self.small_improvement_streak: int = 0
        self.pass_history: list[dict[str, Any]] = []

    def record_pass(
        self,
        o_primal: float,
        o_bound: float | None = None,
        rmi: float = 1.0,
        minimize: bool = True,
        tokens_spent: int = 0,
    ) -> dict[str, Any]:
        primal = float(o_primal)
        rel_imp: float | None = None
        if self.best_primal is not None:
            denom = max(abs(self.best_primal), 1e-9)
            raw_imp = (self.best_primal - primal) if minimize else (primal - self.best_primal)
            rel_imp = raw_imp / denom
            if rel_imp < self.min_rel_improvement:
                self.small_improvement_streak += 1
            else:
                self.small_improvement_streak = 0
            if raw_imp > 0.0:
                self.best_primal = primal
        else:
            self.best_primal = primal

        gamma: float | None = None
        if o_bound is not None:
            self.best_bound = float(o_bound)
            gamma = abs(primal - float(o_bound)) / max(abs(float(o_bound)), 1e-9)
            self.last_gamma = gamma

        self.last_rmi = float(rmi)
        stop = False
        reason = "continue"
        if gamma is not None and gamma < self.gamma_threshold and float(rmi) >= 1.0:
            stop = True
            reason = f"duality_gap_certified (gamma={gamma:.4f} < {self.gamma_threshold}, rmi={rmi:.2f})"
        elif self.small_improvement_streak >= self.stall_passes_limit and float(rmi) >= 1.0:
            stop = True
            reason = f"marginal_improvement_stalled ({self.small_improvement_streak} passes < {self.min_rel_improvement:.3%})"

        rec = {
            "o_primal": round(primal, 6),
            "o_bound": round(float(o_bound), 6) if o_bound is not None else None,
            "gamma": round(gamma, 6) if gamma is not None else None,
            "rmi": round(float(rmi), 4),
            "rel_improvement": round(rel_imp, 6) if rel_imp is not None else None,
            "tokens_spent": int(tokens_spent),
            "stop": stop,
            "reason": reason,
        }
        self.pass_history.append(rec)
        return rec


def can_finalize_with_coverage(
    coverage_pct: float,
    hard_pass_rate: float,
    remaining_budget_frac: float,
    objective_reconciled: bool = True,
    mined_clauses_executed: bool = True,
    verifier_passed: bool = True,
    verifier_mutation_killed: bool = True,
) -> tuple[bool, str]:
    """v19 Grader-Shaped Completion & Budget-Spending Guard: refuse early finalization while >25% budget remains."""
    cov = float(coverage_pct)
    hpr = float(hard_pass_rate)
    rem = float(remaining_budget_frac)
    if rem > 0.25:
        reasons: list[str] = []
        if not mined_clauses_executed:
            reasons.append("mined_clauses_not_executed")
        if cov < 1.0 - 1e-9:
            reasons.append(f"coverage_pct={cov:.2%} < 100%")
        if hpr < 1.0 - 1e-9:
            reasons.append(f"hard_pass_rate={hpr:.2%} < 100%")
        if not objective_reconciled:
            reasons.append("objective_not_reconciled")
        if not verifier_passed:
            reasons.append("independent_verifier_not_passed")
        if not verifier_mutation_killed:
            reasons.append("verifier_mutation_not_killed")
        if reasons:
            return (
                False,
                f"REFUSE_EARLY_FINALIZE (remaining_budget={rem:.0%} > 25%): " + "; ".join(reasons),
            )
    return True, "ok"
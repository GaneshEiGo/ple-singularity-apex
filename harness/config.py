"""harness/config.py — ModelConfig, Stage-2 Model Protocol Capabilities (models.md),
Dynamic HEAVY Turn Budgets (120-180 turns), Wall-Clock Phase Anchors, and Single-Model 403 Guard (v10.0).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from datetime import date
from enum import Enum

HARNESS_VERSION = "v27"
PARETO_EFFORT_MODE = os.environ.get("PLE_EFFORT_MODE", os.environ.get("PARETO_EFFORT_MODE", "auto")).strip().lower()
HARNESS_TMP_DIR = "/tmp/ple_harness"
HARNESS_LIB_DIR = f"{HARNESS_TMP_DIR}/lib"
HARNESS_SCRIPTS_DIR = f"{HARNESS_TMP_DIR}/scripts"
HARNESS_STAGE_DIR = f"{HARNESS_TMP_DIR}/stage"
HARNESS_EXTRACTED_DIR = f"{HARNESS_TMP_DIR}/extracted"
HARNESS_CHECKPOINTS_DIR = f"{HARNESS_TMP_DIR}/checkpoints"
HARNESS_CALC_SHEET = f"{HARNESS_STAGE_DIR}/calc_sheet.json"
HARNESS_BLACKBOARD = f"{HARNESS_STAGE_DIR}/blackboard.json"
HARNESS_CONTRACT = f"{HARNESS_STAGE_DIR}/deliverable_contract.json"
HARNESS_VISUALS_DIR = f"{HARNESS_TMP_DIR}/visuals"
HARNESS_LO_EVAL_DIR = f"{HARNESS_TMP_DIR}/lo_eval"

MAX_WRITE_CHUNK_BYTES = 7 * 1024 * 1024  # <= 7 MiB raw bytes -> base64 < 9.4 MiB (below 10 MiB write & 16 MiB WS cap)
MAX_WS_FRAME_BYTES = int(15.5 * 1024 * 1024)  # Strictly under 16 MiB frame limit
REQUEST_BODY_MAX_BYTES = int(os.environ.get("REQUEST_BODY_MAX_BYTES", "200000"))
FIRST_TURN_BRIEF_MAX_BYTES = 18_000
REPAIR_DIGEST_MAX_BYTES = 2_048

RETRY_BASE_WAITS = (2.0, 5.0, 12.0, 28.0, 55.0)
MAX_5XX_RETRIES = int(os.environ.get("MAX_5XX_RETRIES", "18"))
TOKEN_CAP_FALLBACK_CHAIN = (65_536, 32_000, 16_384, 8_192)

PRICING_USD_PER_M: dict[str, tuple[float, float, float]] = {
    "gemini-4-neon": (3.00, 0.15, 15.00),
    "gemini-4-carbon": (4.00, 0.20, 20.00),
    "gemini-4-argon": (4.00, 0.20, 20.00),
    "gemini-4-hydrogen": (1.50, 0.075, 7.50),
    "gemini-helium": (1.50, 0.075, 7.50),
    "gemini-3.1-pro": (1.25, 0.125, 10.00),
    "gemini-3.8-flash": (0.75, 0.075, 3.75),
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
    "gemini-3.5-flash": (0.30, 0.03, 2.50),
    "claude-opus-5-5": (4.00, 0.20, 20.00),
    "claude-opus": (15.00, 1.50, 75.00),
    "claude-sonnet": (3.00, 0.30, 15.00),
    "glm-5.3": (0.0, 0.0, 0.0),
    "intellect-4": (0.0, 0.0, 0.0),
    "glm-5.2": (0.80, 0.08, 3.20),
    "gpt-oss-120b": (0.40, 0.04, 1.60),
    "gemma-4-26b": (0.15, 0.015, 0.60),
    "llama-4-maverick": (0.25, 0.025, 1.00),
    "default": (1.50, 0.15, 8.00),
}

# Allowed reasoning levels per Gemini 4 / Helium model (models.md)
GEMINI_ALLOWED_LEVELS: dict[str, tuple[str, ...]] = {
    "argon": ("low", "medium", "high"),       # NEVER send MAX to Argon!
    "carbon": ("low", "medium", "high"),
    "neon": ("low", "medium", "high", "xhigh"),
    "hydrogen": ("low", "medium", "high", "xhigh"),
    "helium": ("minimal", "low", "medium", "high", "xhigh"),
}


class SingleModelViolationError(RuntimeError):
    """Raised before network egress if any call attempts a model != configured model (Stage-2 403 guard)."""


def assert_single_model(requested_model: str | None, allowed_model: str) -> str:
    target = (requested_model or allowed_model).strip()
    expected = (allowed_model or "").strip()
    if not expected:
        raise SingleModelViolationError("Allowed model is empty; cannot verify single-model lock.")
    if target != expected:
        raise SingleModelViolationError(
            f"Stage-2 single-model violation: requested '{target}' != locked '{expected}'"
        )
    return expected


class TaskTier(str, Enum):
    LIGHT = "LIGHT"
    STANDARD = "STANDARD"
    HEAVY = "HEAVY"
    MCP_WORLD = "MCP_WORLD"


@dataclass
class PhaseAnchors:
    """Dynamic wall-clock phase deadlines derived from limits.agent_timeout_sec."""

    total_sec: float | None
    checkpoint_a_deadline_sec: float | None  # Elapsed seconds by which Checkpoint A MUST exist on disk
    optimize_cutoff_sec: float | None        # Elapsed seconds after which Stage 3 optimization stops
    verify_buffer_sec: float                 # Remaining seconds reserved for Stage 4 audit & repair
    wrap_up_sec: float                       # Remaining seconds reserved for final synthesis & flush

    @classmethod
    def from_timeout(cls, agent_timeout_sec: float | None) -> "PhaseAnchors":
        if agent_timeout_sec is None or agent_timeout_sec <= 0:
            return cls(None, None, None, 300.0, 150.0)
        t = float(agent_timeout_sec)
        wrap_up = max(30.0, min(150.0, 0.08 * t))
        verify_buf = max(60.0, min(300.0, 0.15 * t))
        ckpt_a = min(0.45 * t, max(60.0, t - 900.0)) if t > 1200 else 0.55 * t
        opt_cut = max(ckpt_a + 30.0, t - 480.0) if t > 900 else max(ckpt_a, t - verify_buf - wrap_up)
        return cls(
            total_sec=t,
            checkpoint_a_deadline_sec=ckpt_a,
            optimize_cutoff_sec=opt_cut,
            verify_buffer_sec=verify_buf,
            wrap_up_sec=wrap_up,
        )


@dataclass
class ModelCapabilities:
    """Runtime model capability profile enforcing every rule in official models.md."""

    is_claude: bool = False
    is_gemini_4_or_helium: bool = False
    is_gemini_argon: bool = False
    supports_vision: bool = True
    omit_reasoning_by_default: bool = True  # Gateway applies peak setting automatically (models.md)
    reasoning_effort: str = ""
    token_param_name: str = "max_tokens"
    max_output_tokens: int = 32_000
    use_claude_ephemeral_cache: bool = False
    scaffold_level: str = "frontier"
    max_context_tokens: int = 200_000
    flatten_tool_schemas: bool = False
    requires_thought_signature: bool = False

    @classmethod
    def infer(cls, model_name: str, provider: str) -> "ModelCapabilities":
        ml = (model_name or "").lower()
        is_claude = ("claude" in ml) or (provider == "anthropic_native")
        is_g4_hel = any(k in ml for k in ("gemini-4", "argon", "carbon", "neon", "hydrogen", "helium"))
        is_argon = "argon" in ml
        is_small_open = any(k in ml for k in ("gemma", "llama", "gpt-oss", "glm", "qwen", "mistral", "flash-lite"))
        is_text_only = any(k in ml for k in ("gpt-oss", "deepseek-r1"))
        use_max_comp = any(k in ml for k in ("o1", "o3", "o4", "gpt-5", "gpt-6"))
        req_sig = ("gemini-3" in ml) or is_g4_hel or (provider == "gemini_native")

        if is_claude:
            max_out = 32_000
            ctx = 200_000
        elif is_g4_hel:
            max_out = 65_536  # Streaming unlocks full 65,536 output tokens on Gemini 4 / Helium
            ctx = 900_000
        elif is_small_open:
            max_out = 16_384
            ctx = 128_000
        else:
            max_out = 32_000
            ctx = 200_000

        return cls(
            is_claude=is_claude,
            is_gemini_4_or_helium=is_g4_hel,
            is_gemini_argon=is_argon,
            supports_vision=not is_text_only,
            omit_reasoning_by_default=True,
            reasoning_effort="",
            token_param_name="max_completion_tokens" if use_max_comp else "max_tokens",
            max_output_tokens=max_out,
            use_claude_ephemeral_cache=is_claude,
            scaffold_level="compact" if is_small_open else "frontier",
            max_context_tokens=int(os.environ.get("MODEL_CONTEXT_TOKENS", str(ctx))),
            flatten_tool_schemas=is_small_open,
            requires_thought_signature=req_sig,
        )


@dataclass(frozen=True)
class TierBudget:
    """Turn allocations across the 4-stage Blackboard pipeline (HEAVY = 120-180 turns)."""

    stage1_lock: int
    stage2_checkpoint_a: int
    stage3_optimize_b: int
    stage4_red_team: int
    heal_per_cycle: int

    def scale_for_time_left(self, time_left_sec: float | None) -> "TierBudget":
        if self.stage1_lock == 0 and self.stage4_red_team == 0:
            return self
        if time_left_sec is not None and time_left_sec < 600:
            factor = 0.40
        elif time_left_sec is not None and time_left_sec < 1200:
            factor = 0.65
        else:
            factor = 1.0

        def _s(v: int, lo: int, hi: int) -> int:
            return 0 if v <= 0 else max(lo, min(hi, int(round(v * factor))))

        return TierBudget(
            stage1_lock=_s(self.stage1_lock, 4, 24),
            stage2_checkpoint_a=_s(self.stage2_checkpoint_a, 18, 75),
            stage3_optimize_b=_s(self.stage3_optimize_b, 8, 35),
            stage4_red_team=_s(self.stage4_red_team, 6, 20),
            heal_per_cycle=_s(self.heal_per_cycle, 6, 18),
        )


BASE_TIER_BUDGETS: dict[TaskTier, TierBudget] = {
    TaskTier.LIGHT: TierBudget(0, 12, 0, 0, 4),
    TaskTier.STANDARD: TierBudget(10, 35, 15, 10, 10),
    TaskTier.HEAVY: TierBudget(20, 68, 32, 16, 14),      # Total up to ~178 turns with heal cycles
    TaskTier.MCP_WORLD: TierBudget(20, 68, 32, 16, 14),
}


def get_tier_budget(tier: TaskTier, time_left_sec: float | None) -> TierBudget:
    return BASE_TIER_BUDGETS.get(tier, BASE_TIER_BUDGETS[TaskTier.STANDARD]).scale_for_time_left(time_left_sec)


@dataclass
class ModelConfig:
    model: str
    model_api: str
    provider: str  # "openai_compat" | "anthropic_native" | "gemini_native"
    base_url: str = ""
    api_key: str = ""
    max_output_tokens: int = 32_000
    abort_llm_sec: int = 20
    result_chars: int = 28_000
    max_fix_cycles: int = 3
    enable_red_team: bool = True
    enable_visual_audit: bool = True
    stream: bool = True
    heartbeat_sec: float = 45.0
    stage_b_max_usd: float = 6.0
    capabilities: ModelCapabilities = field(default_factory=ModelCapabilities)

    @property
    def context_limit_tokens(self) -> int:
        return self.capabilities.max_context_tokens

    @classmethod
    def from_env(cls) -> "ModelConfig":
        model_api = os.environ.get("MODEL_API", "").strip()
        model = os.environ.get("MODEL_NAME", "").strip() or model_api or "gemini/gemini-3.5-flash-lite"

        openai_base = (os.environ.get("OPENAI_BASE_URL") or os.environ.get("MODEL_BASE_URL") or "").strip()
        openai_key = (os.environ.get("OPENAI_API_KEY") or os.environ.get("MODEL_API_KEY") or "").strip()
        anth_base = os.environ.get("ANTHROPIC_BASE_URL", "").strip()
        anth_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        gem_base = os.environ.get("GOOGLE_GEMINI_BASE_URL", "").strip()
        gem_key = os.environ.get("GEMINI_API_KEY", "").strip()

        # Honor explicit native provider when ANTHROPIC_BASE_URL or GOOGLE_GEMINI_BASE_URL is preferred
        if anth_base and "claude" in model.lower() and not openai_base:
            provider, base_url, api_key = "anthropic_native", anth_base.rstrip("/"), anth_key
        elif openai_base or openai_key:
            provider, base_url, api_key = "openai_compat", openai_base.rstrip("/"), openai_key
        elif anth_base or anth_key:
            provider, base_url, api_key = "anthropic_native", (anth_base or "https://api.anthropic.com").rstrip("/"), anth_key
        elif gem_base or gem_key:
            provider, base_url, api_key = "gemini_native", (gem_base or "https://generativelanguage.googleapis.com").rstrip("/"), gem_key
        else:
            provider, base_url, api_key = "openai_compat", "", ""

        caps = ModelCapabilities.infer(model, provider)
        max_out = int(os.environ.get("MAX_OUTPUT_TOKENS", str(caps.max_output_tokens)))

        return cls(
            model=model,
            model_api=model_api or model,
            provider=provider,
            base_url=base_url,
            api_key=api_key,
            max_output_tokens=max_out,
            abort_llm_sec=int(os.environ.get("ABORT_LLM_SEC", "180")),
            result_chars=int(os.environ.get("RESULT_CHARS", "28000")),
            max_fix_cycles=int(os.environ.get("HARNESS_FIX_CYCLES", "3")),
            enable_red_team=(os.environ.get("HARNESS_RED_TEAM", "1") == "1"),
            enable_visual_audit=(os.environ.get("HARNESS_VISUAL_AUDIT", "1") == "1"),
            stream=(os.environ.get("HARNESS_STREAM", "1") != "0"),
            heartbeat_sec=float(os.environ.get("HEARTBEAT_SEC", "45.0")),
            stage_b_max_usd=float(os.environ.get("STAGE_B_MAX_USD", "6.0")),
            capabilities=caps,
        )


GEMINI_38_FLASH_ROLLOVER_DATE = date(2027, 1, 1)
GEMINI_38_FLASH_PRICING_2026: tuple[float, float, float] = (0.75, 0.075, 3.75)
GEMINI_38_FLASH_PRICING_2027: tuple[float, float, float] = (1.50, 0.15, 7.50)


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    cached_tokens: int,
    completion_tokens: int,
    as_of: date | None = None,
) -> float:
    ml = (model or "").lower().strip()
    if ml.endswith(":free"):
        return 0.0
    if "gemini-3.8-flash" in ml:
        eff_date = as_of or date.today()
        rates = (
            GEMINI_38_FLASH_PRICING_2027
            if eff_date >= GEMINI_38_FLASH_ROLLOVER_DATE
            else GEMINI_38_FLASH_PRICING_2026
        )
    else:
        rates = PRICING_USD_PER_M["default"]
        for key, val in PRICING_USD_PER_M.items():
            if key != "default" and key in ml:
                rates = val
                break
    uncached = max(0, prompt_tokens - cached_tokens)
    return round((uncached * rates[0] + cached_tokens * rates[1] + completion_tokens * rates[2]) / 1_000_000.0, 6)


@dataclass
class TaskClock:
    """Single monotonic task clock governed strictly by Protocol v1 limits.agent_timeout_sec."""

    agent_timeout_sec: float | None = None
    start_monotonic: float = field(default_factory=time.monotonic)
    wrap_up_sec: float | None = None

    @property
    def effective_wrap_up_sec(self) -> float:
        if self.wrap_up_sec is not None:
            return max(0.0, float(self.wrap_up_sec))
        if self.agent_timeout_sec is None:
            return 60.0
        return min(60.0, max(5.0, 0.05 * float(self.agent_timeout_sec)))

    def elapsed_sec(self, now: float | None = None) -> float:
        t = time.monotonic() if now is None else float(now)
        return max(0.0, t - float(self.start_monotonic))

    def remaining_sec(self, now: float | None = None) -> float | None:
        if self.agent_timeout_sec is None:
            return None
        return max(0.0, float(self.agent_timeout_sec) - self.elapsed_sec(now=now))

    def effective_budget_sec(self, now: float | None = None) -> float | None:
        rem = self.remaining_sec(now=now)
        if rem is None:
            return None
        return max(0.0, rem - self.effective_wrap_up_sec)

    def clamp_exec_timeout(
        self,
        requested_sec: float,
        exec_timeout_sec: float = 600.0,
        now: float | None = None,
    ) -> int:
        cap = min(float(requested_sec), float(exec_timeout_sec))
        rem = self.remaining_sec(now=now)
        if rem is not None:
            cap = min(cap, max(1.0, rem - 2.0))
        return max(1, int(cap))

    def budget_used_pct(self, now: float | None = None) -> float | None:
        if not self.agent_timeout_sec:
            return None
        return round(min(100.0, (self.elapsed_sec(now=now) / float(self.agent_timeout_sec)) * 100.0), 2)


_TEXT_ONLY_MODEL_TOKENS = (
    "glm-5.3",
    "glm-5.2",
    "intellect-4",
    "gpt-oss-120b",
    "gpt-oss",
    "llama-4-maverick",
)


def is_text_only_model(model_name: str) -> bool:
    """Return True for text-only endpoints where image blocks must be stripped automatically."""
    ml = (model_name or "").lower()
    if any(v in ml for v in ("gemini-4", "gemini-helium", "gemini-3", "claude-opus", "claude-sonnet")):
        return False
    return any(tok in ml for tok in _TEXT_ONLY_MODEL_TOKENS)
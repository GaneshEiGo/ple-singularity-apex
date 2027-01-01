"""harness/llm_client.py — Stage-2 Compliant Universal Streaming LLM Client (PLE-Singularity-APEX v10.0).

Strictly enforces EVERY rule from models.md, local-models.md, and Gemini 3/4 thoughtSignature specs:
  1. Claude Opus 5.5: strips temperature/top_p/top_k/budget_tokens/thinking.disabled/forced tool_choice;
     allows ONLY tool_choice="auto" or "none"; injects up to 4 ephemeral cache_control breakpoints.
  2. Gemini 4 & Helium: NEVER sends thinkingBudget (even 0); omits reasoning params by default;
     NEVER sends MAX to Argon (clamps to high); always streams (65,536 output tokens on Argon/Carbon).
  3. Zero Provider-Hosted Tools: strips Google Search, URL context, code execution, web_search_options, etc.
  4. All 6 Gemini 3/4 thoughtSignature laws (unbounded opaque storage, per-part, parallel [FC1+sig,FC2]->[FR1,FR2],
     empty-text SSE trailing capture, active-turn compaction immunity, audited skip fallback only).
  5. Strict Partial-Response Discard: streams without a non-empty finish_reason are DISCARDED & retried.
  6. Bounded httpx.AsyncClient connection pool (max_connections=8, max_keepalive=4) protecting 256 MiB egress proxy.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import random
import re
import ssl
import time
from email.utils import parsedate_to_datetime
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

from harness.config import (
    GEMINI_ALLOWED_LEVELS,
    REQUEST_BODY_MAX_BYTES,
    RETRY_BASE_WAITS,
    MAX_5XX_RETRIES,
    TOKEN_CAP_FALLBACK_CHAIN,
    ModelConfig,
    assert_single_model,
    estimate_cost_usd,
    is_text_only_model,
)

logger = logging.getLogger("ple.llm_client")

SKIP_SIGNATURE_SENTINEL = "skip_thought_signature_validator"

CLAUDE_FORBIDDEN_FIELDS = ("temperature", "top_p", "top_k", "budget_tokens")
HOSTED_TOOL_KEYS = (
    "google_search", "googleSearch", "url_context", "urlContext",
    "code_execution", "codeExecution", "web_search_options",
    "web_search", "web_fetch", "file_search", "computer_use",
)


class IncompleteStreamError(RuntimeError):
    """Raised when an SSE stream terminates without a valid finish_reason (triggers partial discard + retry)."""


class QuotaExhaustedError(RuntimeError):
    """Raised immediately on terminal billing/plan/daily HTTP 429 quota exhaustion (never retries)."""

    def __init__(self, message: str, status_code: int = 429, retry_delay_sec: float | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_delay_sec = retry_delay_sec


class PayloadTooLargeError(RuntimeError):
    """Raised immediately on HTTP 413 Payload Too Large so orchestrator can apply payload-diet compaction."""

    def __init__(
        self,
        message: str,
        status_code: int = 413,
        body: str = "",
        payload_bytes: int = 0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        self.payload_bytes = payload_bytes


_HARD_TERMINAL_QUOTA_MARKERS: tuple[str, ...] = (
    "perday",
    "per_day",
    "daily limit",
    "free-models-per-day",
    "insufficient_quota",
    "billing_hard_limit_reached",
    "limit: 0",
    "payment required",
    "credits exhausted",
    "out of credits",
)

_TRANSIENT_RATE_LIMIT_MARKERS: tuple[str, ...] = (
    "perminute",
    "per_minute",
    "tokens per min",
    "requests per min",
    "free_tier_input_token",
    "generate_content_free_tier_input_token",
    "input_token_count",
    "rate_limit_exceeded",
)

_TERMINAL_QUOTA_MARKERS: tuple[str, ...] = (
    "exceeded your current quota",
    "check your plan and billing",
    "billing details",
    "perday",
    "per_day",
    "daily limit",
    "quota_exceeded",
    "insufficient_quota",
    "billing_hard_limit_reached",
)


def parse_google_quota_details(body: str) -> dict[str, Any]:
    """Structured parser for Google RPC QuotaFailure / RetryInfo payloads (distinguishes RPM vs RPD vs limit:0)."""
    info: dict[str, Any] = {
        "quota_ids": [],
        "quota_metrics": [],
        "quota_values": [],
        "has_per_day": False,
        "has_per_minute": False,
        "has_zero_limit": False,
        "retry_delay_sec": None,
    }
    raw = (body or "").strip()
    if not raw:
        return info
    parsed: Any = None
    try:
        parsed = json.loads(raw)
    except Exception:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(raw[start : end + 1])
            except Exception:
                parsed = None
    if isinstance(parsed, list) and parsed:
        parsed = parsed[0]
    if not isinstance(parsed, dict):
        return info
    err_obj = parsed.get("error") if isinstance(parsed.get("error"), dict) else parsed
    details = err_obj.get("details") if isinstance(err_obj, dict) else None
    if not isinstance(details, list):
        return info

    for det in details:
        if not isinstance(det, dict):
            continue
        dtype = str(det.get("@type") or "")
        if dtype.endswith("QuotaFailure") or "violations" in det:
            for v in det.get("violations") or []:
                if not isinstance(v, dict):
                    continue
                qid = str(v.get("quotaId") or "")
                qmetric = str(v.get("quotaMetric") or "")
                qval = v.get("quotaValue")
                if qid:
                    info["quota_ids"].append(qid)
                    ql = qid.lower()
                    if "perday" in ql or "per_day" in ql or "daily" in ql:
                        info["has_per_day"] = True
                    if "perminute" in ql or "per_minute" in ql:
                        info["has_per_minute"] = True
                if qmetric:
                    info["quota_metrics"].append(qmetric)
                if qval is not None:
                    qval_s = str(qval).strip()
                    info["quota_values"].append(qval_s)
                    if qval_s in ("0", "0.0"):
                        info["has_zero_limit"] = True
        if dtype.endswith("RetryInfo") or "retryDelay" in det:
            rd = str(det.get("retryDelay") or "").strip()
            m = re.match(r"^([0-9]+(?:\.[0-9]+)?)s$", rd)
            if m:
                try:
                    info["retry_delay_sec"] = max(0.0, float(m.group(1)))
                except ValueError:
                    pass
    return info


def is_terminal_quota_429(
    body: str,
    retry_delay_sec: float | None = None,
    remaining_time_sec: float | None = None,
    wrap_up_sec: float = 25.0,
) -> tuple[bool, str]:
    """Distinguish terminal billing/daily/zero-quota 429 from transient per-minute RPM/TPM 429."""
    bl = (body or "").lower()
    qinfo = parse_google_quota_details(body)
    eff_delay = retry_delay_sec if retry_delay_sec is not None else qinfo.get("retry_delay_sec")
    if eff_delay is not None and remaining_time_sec is not None:
        avail = max(0.0, float(remaining_time_sec) - float(wrap_up_sec))
        if float(eff_delay) > avail and float(eff_delay) > 5.0:
            return True, f"retryDelay {eff_delay:.1f}s exceeds remaining budget {avail:.1f}s"

    # Structured Google RPC QuotaFailure takes highest precedence over text heuristics
    if qinfo["has_zero_limit"] or "limit: 0" in bl:
        return True, f"terminal zero-quota limit (quotaId={qinfo['quota_ids']}, limit=0)"
    if qinfo["has_per_day"] and not qinfo["has_per_minute"]:
        return True, f"terminal daily quota (quotaId={qinfo['quota_ids']}, quotaValue={qinfo['quota_values']})"
    if qinfo["has_per_minute"] and not qinfo["has_per_day"]:
        return False, ""

    for marker in _HARD_TERMINAL_QUOTA_MARKERS:
        if marker in bl:
            return True, f"terminal quota/billing marker '{marker}'"
    if any(tm in bl for tm in _TRANSIENT_RATE_LIMIT_MARKERS):
        return False, ""
    for marker in _TERMINAL_QUOTA_MARKERS:
        if marker in bl:
            return True, f"terminal quota/billing marker '{marker}'"
    return False, ""


HTTP_5XX_STATUS_CODES: frozenset[int] = frozenset({500, 502, 503, 504, 524, 529})
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429}) | HTTP_5XX_STATUS_CODES
MAX_429_RETRIES = 12
MAX_TRANSIENT_RETRIES = max(5, len(RETRY_BASE_WAITS))
BACKOFF_BASE_SEC = 2.0
BACKOFF_CAP_SEC = 60.0
_GOOGLE_RETRY_DELAY_RE = re.compile(r'"retryDelay"\s*:\s*"([0-9]+(?:\.[0-9]+)?)s"')
_JSON_RETRY_AFTER_RE = re.compile(r'"retry_after"\s*:\s*([0-9]+(?:\.[0-9]+)?)')


def _parse_retry_after_sec(response: httpx.Response | None, body: str = "") -> float | None:
    """Parse wait duration (seconds) from HTTP Retry-After header (numeric or HTTP-date) or Google RPC retryDelay JSON."""
    if response is not None:
        raw_hdr = response.headers.get("retry-after") or response.headers.get("Retry-After")
        if raw_hdr:
            val = raw_hdr.strip()
            try:
                return max(0.0, float(val))
            except ValueError:
                try:
                    dt = parsedate_to_datetime(val)
                    return max(0.0, dt.timestamp() - time.time())
                except Exception:
                    pass
    if body:
        m = _GOOGLE_RETRY_DELAY_RE.search(body)
        if m:
            try:
                return max(0.0, float(m.group(1)))
            except ValueError:
                pass
        m2 = _JSON_RETRY_AFTER_RE.search(body)
        if m2:
            try:
                return max(0.0, float(m2.group(1)))
            except ValueError:
                pass
    return None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""
    repaired: bool = False
    thought_signature: str | None = None
    extra_content: dict[str, Any] | None = None


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_sec: float = 0.0
    reasoning_content: str = ""
    thought_signature: str | None = None
    extra_content: dict[str, Any] | None = None
    raw_parts: list[dict[str, Any]] = field(default_factory=list)
    retries: int = 0


@dataclass
class TelemetryTracker:
    model: str
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    total_cost_usd: float = 0.0
    call_count: int = 0
    phase_costs: dict[str, float] = field(default_factory=dict)
    phase_calls: dict[str, int] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    def record_warning(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        entry = {"ts": round(time.time(), 2), "code": code, "message": message, "detail": detail or {}}
        self.warnings.append(entry)
        logger.warning("[%s] %s", code, message)

    def record(self, phase: str, resp: LLMResponse) -> None:
        self.prompt_tokens += resp.prompt_tokens
        self.cached_tokens += resp.cached_tokens
        self.completion_tokens += resp.completion_tokens
        self.total_cost_usd = round(self.total_cost_usd + resp.cost_usd, 6)
        self.call_count += 1
        self.phase_costs[phase] = round(self.phase_costs.get(phase, 0.0) + resp.cost_usd, 6)
        self.phase_calls[phase] = self.phase_calls.get(phase, 0) + 1
        sig_present = bool(
            resp.thought_signature
            or any(tc.thought_signature or _extract_openai_sig(tc.extra_content) for tc in resp.tool_calls)
        )
        self.events.append({
            "ts": round(time.time(), 2),
            "phase": phase,
            "prompt_tokens": resp.prompt_tokens,
            "cached_tokens": resp.cached_tokens,
            "completion_tokens": resp.completion_tokens,
            "cost_usd": resp.cost_usd,
            "latency_sec": round(resp.latency_sec, 3),
            "tool_calls": [tc.name for tc in resp.tool_calls],
            "signature_present": sig_present,
            "retries": resp.retries,
        })

    @property
    def cache_hit_rate(self) -> float:
        return round(self.cached_tokens / max(1, self.prompt_tokens), 4)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "calls": self.call_count,
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_hit_rate": self.cache_hit_rate,
            "completion_tokens": self.completion_tokens,
            "total_cost_usd": round(self.total_cost_usd, 4),
            "phase_costs": dict(self.phase_costs),
            "phase_calls": dict(self.phase_calls),
            "warnings_count": len(self.warnings),
        }


def _extract_openai_sig(extra_content: dict[str, Any] | None) -> str | None:
    if not isinstance(extra_content, dict):
        return None
    google_obj = extra_content.get("google")
    if isinstance(google_obj, dict):
        sig = google_obj.get("thought_signature") or google_obj.get("thoughtSignature")
        if isinstance(sig, str) and sig:
            return sig
    sig = extra_content.get("thought_signature") or extra_content.get("thoughtSignature")
    return sig if isinstance(sig, str) and sig else None


def _merge_extra_content(existing: dict[str, Any] | None, incoming: dict[str, Any] | None) -> dict[str, Any] | None:
    if not incoming:
        return existing
    if not existing:
        return copy.deepcopy(incoming)
    merged = copy.deepcopy(existing)
    for k, v in incoming.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            sub = merged[k]
            for sk, sv in v.items():
                if sk in ("thought_signature", "thoughtSignature") and sub.get(sk):
                    continue
                sub[sk] = copy.deepcopy(sv)
        elif k in ("thought_signature", "thoughtSignature") and merged.get(k):
            continue
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def sanitize_payload_for_model(payload: dict[str, Any], model_name: str, api_kind: str = "openai_compat") -> dict[str, Any]:
    """Enforce EVERY models.md constraint before network egress (Claude Opus 5.5, Gemini 4/Helium, zero hosted tools)."""
    out = copy.deepcopy(payload)
    ml = (model_name or "").lower()

    # 1. Strip ALL provider-hosted tools (HTTP 400 + competition rule violation)
    for hk in HOSTED_TOOL_KEYS:
        out.pop(hk, None)
    if isinstance(out.get("tools"), list):
        clean_tools = []
        for t in out["tools"]:
            if not isinstance(t, dict):
                continue
            ttype = str(t.get("type") or "").lower()
            if any(ttype.startswith(p) for p in ("web_search", "file_search", "code_interpreter", "computer_use", "text_editor", "bash_", "mcp", "google_search")):
                continue
            if any(hk in t for hk in HOSTED_TOOL_KEYS):
                continue
            clean_tools.append(t)
        if clean_tools:
            out["tools"] = clean_tools
        else:
            out.pop("tools", None)

    # 2. Claude Opus 5.5 strict rules
    if "claude" in ml or api_kind == "anthropic_native":
        for fk in CLAUDE_FORBIDDEN_FIELDS:
            out.pop(fk, None)
        if isinstance(out.get("thinking"), dict):
            if out["thinking"].get("type") == "disabled":
                out.pop("thinking", None)
            else:
                out["thinking"].pop("budget_tokens", None)
        # Allow ONLY tool_choice = "auto" or "none" (or {"type": "auto"|"none"} on Anthropic)
        tc = out.get("tool_choice")
        if tc is not None:
            if api_kind == "anthropic_native":
                if isinstance(tc, str):
                    out["tool_choice"] = {"type": "none" if tc == "none" else "auto"}
                elif isinstance(tc, dict) and tc.get("type") not in ("auto", "none"):
                    out["tool_choice"] = {"type": "auto"}
            else:
                if tc not in ("auto", "none"):
                    out["tool_choice"] = "auto"

    # 3. Gemini 4 & Helium strict rules
    is_g4_hel = any(k in ml for k in ("gemini-4", "argon", "carbon", "neon", "hydrogen", "helium"))
    if is_g4_hel:
        # NEVER send thinkingBudget (even 0) — all 5 reject with HTTP 400
        out.pop("thinkingBudget", None)
        gen_cfg = out.get("generationConfig")
        if isinstance(gen_cfg, dict):
            t_cfg = gen_cfg.get("thinkingConfig")
            if isinstance(t_cfg, dict):
                t_cfg.pop("thinkingBudget", None)
                lvl = t_cfg.get("thinkingLevel")
                if isinstance(lvl, str) and "argon" in ml and lvl.lower() in ("max", "xhigh"):
                    t_cfg["thinkingLevel"] = "HIGH"
                if not t_cfg:
                    gen_cfg.pop("thinkingConfig", None)

        # Validate reasoning_effort if explicitly provided (Argon/Carbon NEVER get max/xhigh)
        if "reasoning_effort" in out:
            eff = str(out["reasoning_effort"] or "").lower()
            allowed = next((v for k, v in GEMINI_ALLOWED_LEVELS.items() if k in ml), ("low", "medium", "high"))
            if not eff:
                out.pop("reasoning_effort", None)
            elif eff not in allowed:
                if "argon" in ml or "carbon" in ml:
                    out["reasoning_effort"] = "high"
                else:
                    out["reasoning_effort"] = allowed[-1]

    return out


def _apply_reasoning_effort(
    payload: dict[str, Any],
    model: str,
    api_kind: str,
    reasoning_effort: str | None,
    reasoning_disabled: bool = False,
) -> dict[str, Any]:
    """Strict models.md reasoning-effort router across all 12 google-cloud/* + local dev models.

    - Default (`reasoning_effort is None` or `reasoning_disabled=True`): OMIT so gateway applies peak level.
    - Gemini 4 Argon & Carbon: allowed `low|medium|high` (clamp `xhigh`/`max` -> `high`; Argon reasons LESS at MAX).
    - Gemini 4 Neon & Hydrogen: allowed `low|medium|high|xhigh` (clamp `max` -> `xhigh`).
    - Gemini Helium: allowed `minimal|low|medium|high|xhigh` (clamp `max` -> `xhigh`).
    - Local dev Gemini (`gemini-3.5-flash-lite`, `gemini-3.8-flash`, `gemini-3.1-pro-preview`): omit to prevent HTTP 400.
    - Claude Opus 5.5: omit raw `reasoning_effort` (gateway defaults to `max`; never send `budget_tokens` or `thinking: disabled`).
    - Open models: send `reasoning_effort` only for reasoning-capable models (`gpt-oss`, `glm`).
    """
    if not reasoning_effort or reasoning_disabled:
        return payload
    eff = str(reasoning_effort).strip().lower()
    if not eff:
        return payload

    ml = model.lower()
    if "claude" in ml or api_kind == "anthropic_native":
        return payload

    is_g4_hel = any(k in ml for k in ("gemini-4", "argon", "carbon", "neon", "hydrogen", "helium"))
    if is_g4_hel:
        allowed = next((v for k, v in GEMINI_ALLOWED_LEVELS.items() if k in ml), ("low", "medium", "high"))
        if eff not in allowed:
            mapped = "high" if ("argon" in ml or "carbon" in ml) else allowed[-1]
        else:
            mapped = eff
        if api_kind == "gemini_native":
            gen_cfg = payload.setdefault("generationConfig", {})
            t_cfg = gen_cfg.setdefault("thinkingConfig", {})
            t_cfg.pop("thinkingBudget", None)
            t_cfg["thinkingLevel"] = mapped.upper()
        else:
            payload["reasoning_effort"] = mapped
        return payload

    # Local dev Gemini models (gemini-3.5-flash-lite, gemini-3.8-flash, gemini-3.1-pro-preview, etc.):
    # omit cleanly so AI Studio / local endpoints never return HTTP 400
    if "gemini" in ml or api_kind == "gemini_native":
        return payload

    # OpenRouter / open always-on reasoning models with low|high|max levels (glm-5.3, intellect-4)
    if any(k in ml for k in ("glm-5.3", "intellect-4")):
        if eff in ("xhigh", "max"):
            mapped = "max"
        elif eff in ("medium", "high"):
            mapped = "high"
        else:
            mapped = "low"
        payload["reasoning_effort"] = mapped
        return payload

    # OpenAI-compatible reasoning-capable open models (gpt-oss-120b, glm-5.2, o1/o3/o4)
    if any(k in ml for k in ("gpt-oss", "glm-5", "glm-4", "o1", "o3", "o4")):
        mapped = "high" if eff in ("xhigh", "max") and "gpt-oss" in ml else eff
        payload["reasoning_effort"] = mapped
    return payload


def inject_claude_ephemeral_cache_openai(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Inject up to 4 ephemeral cache_control breakpoints on OpenAI-compat Claude requests (models.md)."""
    if not messages:
        return messages
    out = copy.deepcopy(messages)
    # Breakpoints: system prompt (0), Turn-0 briefing (1), and latest 2 non-empty messages
    candidate_indices: list[int] = []
    for idx in (0, 1, len(out) - 2, len(out) - 1):
        if 0 <= idx < len(out) and idx not in candidate_indices:
            candidate_indices.append(idx)

    placed = 0
    for idx in candidate_indices:
        if placed >= 4:
            break
        m = out[idx]
        c = m.get("content")
        if isinstance(c, str) and c.strip():
            m["content"] = [{"type": "text", "text": c, "cache_control": {"type": "ephemeral"}}]
            placed += 1
        elif isinstance(c, list) and c and isinstance(c[-1], dict) and c[-1].get("type") == "text":
            c[-1]["cache_control"] = {"type": "ephemeral"}
            placed += 1
    return out


def repair_tool_json(raw: str) -> tuple[dict[str, Any], bool]:
    if not raw or not raw.strip():
        return {}, False
    s = raw.strip()
    try:
        parsed = json.loads(s)
        return (parsed if isinstance(parsed, dict) else {"value": parsed}), False
    except Exception:
        pass

    cleaned = re.sub(r"^```(?:json)?\s*", "", s)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidate = cleaned[first_brace : last_brace + 1]
    elif first_brace != -1:
        candidate = cleaned[first_brace:]
    else:
        return {"_raw_unparsed": s}, True

    candidate = candidate.rstrip().rstrip(",")
    open_braces = candidate.count("{") - candidate.count("}")
    open_brackets = candidate.count("[") - candidate.count("]")
    if open_brackets > 0:
        candidate += "]" * open_brackets
    if open_braces > 0:
        candidate += "}" * open_braces
    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)

    try:
        parsed = json.loads(candidate)
        return (parsed if isinstance(parsed, dict) else {"value": parsed}), True
    except Exception:
        return {"_raw_unparsed": s}, True


def _strip_vision_blocks(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if not isinstance(block, dict):
                    parts.append(str(block))
                elif block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
                elif block.get("type") in ("image_url", "image"):
                    parts.append("[Image omitted: text-only model capability fallback]")
            new_msg = dict(msg)
            new_msg["content"] = "\n".join(p for p in parts if p)
            out.append(new_msg)
        else:
            out.append(msg)
    return out


def _trim_head_tail(text: str, max_chars: int) -> str:
    if len(text) <= max_chars or max_chars < 80:
        return text
    head = int(max_chars * 0.65)
    tail = max(40, max_chars - head - 48)
    omitted = len(text) - head - tail
    return f"{text[:head]}\n...[payload-diet trimmed {omitted} chars]...\n{text[-tail:]}"


def compact_messages_for_payload_diet(
    messages: list[dict[str, Any]],
    level: int = 1,
) -> list[dict[str, Any]]:
    """3-level payload-diet compactor for HTTP 413 recovery & pre-send byte caps.

    Invariants preserved at all levels:
      1. messages[0] (static system prefix) stays byte-immutable.
      2. Assistant tool_calls <-> tool response pairing is never broken.
      3. thought_signature / extra_content on retained assistant messages is preserved verbatim.
    """
    if not messages:
        return []
    lvl = max(1, min(3, int(level)))
    # Strip vision image blocks immediately on payload diet
    work = _strip_vision_blocks(copy.deepcopy(messages))

    # Tool-output and Turn-0 briefing caps per diet level
    tool_cap = {1: 2400, 2: 900, 3: 450}[lvl]
    brief_cap = {1: 12000, 2: 6500, 3: 3200}[lvl]
    user_cap = {1: 6000, 2: 2400, 3: 1200}[lvl]

    # Identify safe tail window (keep last 2 full exchanges on level 2, last 1 exchange on level 3)
    def _find_tail_start(msgs: list[dict[str, Any]], keep_exchanges: int) -> int:
        # Walk backwards from end, never splitting an assistant(tool_calls) + following tool messages
        idx = len(msgs)
        exchanges = 0
        while idx > 2 and exchanges < keep_exchanges:
            idx -= 1
            role = msgs[idx].get("role")
            if role == "tool":
                # Pull back to the owning assistant message
                while idx > 2 and msgs[idx].get("role") == "tool":
                    idx -= 1
                exchanges += 1
            elif role in ("assistant", "user"):
                exchanges += 1
        # Ensure we don't start on an orphan tool message
        while idx > 2 and idx < len(msgs) and msgs[idx].get("role") == "tool":
            idx -= 1
        return max(2, idx)

    if lvl >= 2 and len(work) > 5:
        tail_start = _find_tail_start(work, keep_exchanges=(2 if lvl == 2 else 1))
        if tail_start > 2:
            dropped = work[2:tail_start]
            summary_note = {
                "role": "user",
                "content": (
                    f"[PAYLOAD_DIET_L{lvl}] Compacted {len(dropped)} earlier turns to satisfy provider payload limits. "
                    "Continue strictly from the current workspace files and most recent verification results."
                ),
            }
            work = work[:2] + [summary_note] + work[tail_start:]

    # Trim message payloads without touching messages[0] or thought_signature/extra_content
    for i, m in enumerate(work):
        if i == 0 and m.get("role") == "system":
            continue
        role = m.get("role")
        content = m.get("content")
        if not isinstance(content, str):
            continue
        if i == 1 and role == "user":
            if len(content) > brief_cap:
                m["content"] = _trim_head_tail(content, brief_cap)
        elif role == "tool":
            if len(content) > tool_cap:
                m["content"] = _trim_head_tail(content, tool_cap)
        elif role == "user":
            if len(content) > user_cap:
                m["content"] = _trim_head_tail(content, user_cap)
        elif role == "assistant" and not m.get("tool_calls"):
            if len(content) > user_cap:
                m["content"] = _trim_head_tail(content, user_cap)
    return work


def enforce_request_body_budget(
    payload: dict[str, Any],
    max_bytes: int | None = None,
) -> tuple[dict[str, Any], int, bool]:
    """Pre-send JSON byte budget gate (default 200 KiB via REQUEST_BODY_MAX_BYTES).

    Returns (possibly_compacted_payload, serialized_bytes, was_compacted).
    """
    limit = int(REQUEST_BODY_MAX_BYTES) if max_bytes is None else int(max_bytes)

    def _measure(obj: dict[str, Any]) -> int:
        return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    # v27 unconditional max_tokens / maxOutputTokens provider ceiling clamp
    _model_low = str(payload.get("model") or "").lower()
    _clamped = False
    _work = payload
    if isinstance(payload.get("generationConfig"), dict) and "maxOutputTokens" in payload["generationConfig"]:
        _cap = 65536
        if int(payload["generationConfig"]["maxOutputTokens"] or 0) > _cap:
            _work = copy.deepcopy(payload)
            _work["generationConfig"]["maxOutputTokens"] = _cap
            _clamped = True
    if "max_tokens" in payload and payload.get("max_tokens") is not None:
        _cap_mt = 32000 if ("claude" in _model_low or "anthropic" in _model_low) else 65536
        if int(payload["max_tokens"] or 0) > _cap_mt:
            if _work is payload:
                _work = copy.deepcopy(payload)
            _work["max_tokens"] = _cap_mt
            _clamped = True

    size = _measure(_work)
    if limit <= 0 or size <= limit or not isinstance(_work.get("messages"), list):
        return _work, size, _clamped

    cur = copy.deepcopy(_work)
    orig_tools = _work.get("tools")
    for lvl in (1, 2, 3):
        cur["messages"] = compact_messages_for_payload_diet(cur["messages"], level=lvl)
        if orig_tools is not None:
            cur["tools"] = orig_tools
        size = _measure(cur)
        if size <= limit:
            return cur, size, True
    if orig_tools is not None:
        cur["tools"] = orig_tools
    return cur, size, True


def _flatten_tool_schemas(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def _clean_schema(node: Any) -> Any:
        if not isinstance(node, dict):
            return node
        cleaned: dict[str, Any] = {}
        for k, v in node.items():
            if k in ("$defs", "definitions", "additionalProperties", "title"):
                continue
            if k in ("anyOf", "oneOf") and isinstance(v, list) and v:
                first_non_null = next((x for x in v if isinstance(x, dict) and x.get("type") != "null"), v[0])
                if isinstance(first_non_null, dict):
                    cleaned.update(_clean_schema(first_non_null))
                continue
            if k == "properties" and isinstance(v, dict):
                cleaned[k] = {pk: _clean_schema(pv) for pk, pv in v.items()}
            elif k == "items" and isinstance(v, dict):
                cleaned[k] = _clean_schema(v)
            else:
                cleaned[k] = v
        return cleaned

    flattened: list[dict[str, Any]] = []
    for t in tools:
        t_copy = json.loads(json.dumps(t))
        fn = t_copy.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("parameters"), dict):
            fn["parameters"] = _clean_schema(fn["parameters"])
        flattened.append(t_copy)
    return flattened


def serialize_messages_for_openai_compat(
    messages: list[dict[str, Any]],
    requires_thought_signature: bool = False,
    telemetry: TelemetryTracker | None = None,
) -> list[dict[str, Any]]:
    last_user_idx = -1
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            last_user_idx = i

    serialized: list[dict[str, Any]] = []
    for idx, m in enumerate(messages):
        role = m.get("role", "user")
        if role == "assistant" and m.get("tool_calls"):
            new_m: dict[str, Any] = {"role": "assistant", "content": m.get("content") or ""}
            raw_tcs = m["tool_calls"]
            in_current_turn = idx > last_user_idx
            has_any_sig = any(
                bool(tc.get("thought_signature") or _extract_openai_sig(tc.get("extra_content")))
                for tc in raw_tcs
            )
            out_tcs: list[dict[str, Any]] = []
            for tc_idx, tc in enumerate(raw_tcs):
                fn = tc.get("function") or {}
                tc_obj: dict[str, Any] = {
                    "id": tc.get("id") or f"call_{tc_idx}",
                    "type": "function",
                    "function": {
                        "name": fn.get("name", ""),
                        "arguments": fn.get("arguments", "{}") if isinstance(fn.get("arguments"), str) else json.dumps(fn.get("arguments", {})),
                    },
                }
                extra = copy.deepcopy(tc.get("extra_content")) if isinstance(tc.get("extra_content"), dict) else None
                sig = tc.get("thought_signature") or _extract_openai_sig(extra)
                if sig:
                    if extra is None:
                        extra = {"google": {"thought_signature": sig}}
                    tc_obj["extra_content"] = extra
                elif extra:
                    tc_obj["extra_content"] = extra
                elif requires_thought_signature and in_current_turn and not has_any_sig and tc_idx == 0:
                    tc_obj["extra_content"] = {"google": {"thought_signature": SKIP_SIGNATURE_SENTINEL}}
                    if telemetry is not None:
                        telemetry.record_warning(
                            "THOUGHT_SIGNATURE_FALLBACK_OPENAI",
                            "Injected skip_thought_signature_validator on current-turn first tool_call lacking signature.",
                            {"msg_index": idx, "tool_name": fn.get("name", "")},
                        )
                out_tcs.append(tc_obj)
            new_m["tool_calls"] = out_tcs
            serialized.append(new_m)
        elif role == "assistant":
            new_m = {"role": "assistant", "content": m.get("content") or ""}
            if isinstance(m.get("extra_content"), dict):
                new_m["extra_content"] = copy.deepcopy(m["extra_content"])
            serialized.append(new_m)
        elif role == "tool":
            serialized.append({
                "role": "tool",
                "tool_call_id": m.get("tool_call_id", "call_0"),
                "content": str(m.get("content", "")),
            })
        else:
            serialized.append({"role": role, "content": m.get("content", "")})
    return serialized


def serialize_messages_for_gemini(
    messages: list[dict[str, Any]],
    telemetry: TelemetryTracker | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    last_user_idx = -1
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            last_user_idx = i

    sys_parts: list[dict[str, Any]] = []
    contents: list[dict[str, Any]] = []
    call_id_to_name: dict[str, str] = {}
    i = 0
    n = len(messages)

    while i < n:
        m = messages[i]
        role = m.get("role", "user")

        if role == "system":
            sys_parts.append({"text": str(m.get("content", ""))})
            i += 1
            continue

        if role == "assistant":
            parts: list[dict[str, Any]] = []
            text = m.get("content") or ""
            raw_tcs = m.get("tool_calls") or []
            if text:
                text_part: dict[str, Any] = {"text": str(text)}
                if not raw_tcs and m.get("thought_signature"):
                    text_part["thoughtSignature"] = m["thought_signature"]
                parts.append(text_part)
            elif not raw_tcs and m.get("thought_signature"):
                parts.append({"text": "", "thoughtSignature": m["thought_signature"]})

            if raw_tcs:
                in_current_turn = i > last_user_idx
                has_any_sig = any(
                    bool(tc.get("thought_signature") or _extract_openai_sig(tc.get("extra_content")))
                    for tc in raw_tcs
                )
                expected_call_order: list[tuple[str, str]] = []
                for tc_idx, tc in enumerate(raw_tcs):
                    fn = tc.get("function") or {}
                    t_id = str(tc.get("id") or f"call_{tc_idx}")
                    t_name = str(fn.get("name") or "")
                    raw_args = fn.get("arguments", "{}")
                    args_obj = raw_args if isinstance(raw_args, dict) else repair_tool_json(str(raw_args))[0]
                    call_id_to_name[t_id] = t_name
                    expected_call_order.append((t_id, t_name))

                    fc_part: dict[str, Any] = {"functionCall": {"name": t_name, "args": args_obj}}
                    sig = tc.get("thought_signature") or _extract_openai_sig(tc.get("extra_content"))
                    if sig:
                        fc_part["thoughtSignature"] = sig
                    elif in_current_turn and not has_any_sig and tc_idx == 0:
                        fc_part["thoughtSignature"] = SKIP_SIGNATURE_SENTINEL
                        if telemetry is not None:
                            telemetry.record_warning(
                                "THOUGHT_SIGNATURE_FALLBACK_GEMINI",
                                "Injected skip_thought_signature_validator on current-turn FC1 lacking signature.",
                                {"msg_index": i, "tool_name": t_name},
                            )
                    parts.append(fc_part)

                contents.append({"role": "model", "parts": parts})
                i += 1
                tool_msgs_by_id: dict[str, str] = {}
                extra_tool_msgs: list[tuple[str, str]] = []
                while i < n and messages[i].get("role") == "tool":
                    tm = messages[i]
                    tid = str(tm.get("tool_call_id") or "")
                    tcontent = str(tm.get("content") or "")
                    if tid:
                        tool_msgs_by_id[tid] = tcontent
                    else:
                        extra_tool_msgs.append((tid, tcontent))
                    i += 1

                if tool_msgs_by_id or extra_tool_msgs:
                    fr_parts: list[dict[str, Any]] = []
                    for tid, tname in expected_call_order:
                        if tid in tool_msgs_by_id:
                            raw_res = tool_msgs_by_id.pop(tid)
                            try:
                                parsed_res = json.loads(raw_res)
                                resp_obj = parsed_res if isinstance(parsed_res, dict) else {"result": parsed_res}
                            except Exception:
                                resp_obj = {"result": raw_res}
                            fr_parts.append({"functionResponse": {"name": tname, "response": resp_obj}})
                    for tid, raw_res in list(tool_msgs_by_id.items()) + extra_tool_msgs:
                        tname = call_id_to_name.get(tid, "tool")
                        fr_parts.append({"functionResponse": {"name": tname, "response": {"result": raw_res}}})
                    if fr_parts:
                        contents.append({"role": "user", "parts": fr_parts})
                continue

            if parts:
                contents.append({"role": "model", "parts": parts})
            i += 1
            continue

        if role == "tool":
            tid = str(m.get("tool_call_id") or "")
            tname = call_id_to_name.get(tid, "tool")
            contents.append({
                "role": "user",
                "parts": [{"functionResponse": {"name": tname, "response": {"result": str(m.get("content", ""))}}}],
            })
            i += 1
            continue

        content = m.get("content", "")
        if isinstance(content, list):
            u_parts: list[dict[str, Any]] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    u_parts.append({"text": str(block.get("text", ""))})
                elif isinstance(block, dict) and block.get("type") == "image_url":
                    url_val = str((block.get("image_url") or {}).get("url", ""))
                    if url_val.startswith("data:") and ";base64," in url_val:
                        header, b64 = url_val.split(";base64,", 1)
                        mime = header.replace("data:", "") or "image/png"
                        u_parts.append({"inlineData": {"mimeType": mime, "data": b64}})
            contents.append({"role": "user", "parts": u_parts or [{"text": ""}]})
        else:
            contents.append({"role": "user", "parts": [{"text": str(content)}]})
        i += 1

    return sys_parts, contents


def parse_gemini_response_parts(data: dict[str, Any]) -> LLMResponse:
    cands = data.get("candidates") or []
    parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
    text_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    trailing_sig: str | None = None

    for idx, p in enumerate(parts):
        if not isinstance(p, dict):
            continue
        part_sig = p.get("thoughtSignature") or p.get("thought_signature")
        if "functionCall" in p:
            fc = p["functionCall"] or {}
            args = fc.get("args")
            if not isinstance(args, dict):
                args, repaired = repair_tool_json(str(args or "{}"))
            else:
                repaired = False
            tool_calls.append(ToolCall(
                id=str(fc.get("id") or f"gem_call_{idx}"),
                name=str(fc.get("name", "")),
                arguments=args,
                raw_arguments=json.dumps(args),
                repaired=repaired,
                thought_signature=part_sig if isinstance(part_sig, str) and part_sig else None,
            ))
        elif "text" in p:
            t_val = str(p.get("text") or "")
            if t_val:
                text_parts.append(t_val)
            if isinstance(part_sig, str) and part_sig:
                trailing_sig = part_sig
        elif isinstance(part_sig, str) and part_sig:
            trailing_sig = part_sig

    meta = data.get("usageMetadata") or {}
    return LLMResponse(
        content="".join(text_parts),
        tool_calls=tool_calls,
        finish_reason=str(cands[0].get("finishReason", "STOP") if cands else "STOP"),
        prompt_tokens=int(meta.get("promptTokenCount") or 0),
        cached_tokens=int(meta.get("cachedContentTokenCount") or 0),
        completion_tokens=int(meta.get("candidatesTokenCount") or 0),
        thought_signature=trailing_sig,
        raw_parts=copy.deepcopy(parts),
    )


def parse_gemini_sse_stream_lines(lines: list[str], require_finish_reason: bool = True) -> LLMResponse:
    text_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    raw_parts: list[dict[str, Any]] = []
    trailing_sig: str | None = None
    finish_reason = ""
    prompt_t = cached_t = comp_t = 0
    fc_seq = 0

    for line in lines:
        if not line or not line.startswith("data:"):
            continue
        payload_str = line[5:].strip()
        if not payload_str or payload_str == "[DONE]":
            continue
        try:
            chunk = json.loads(payload_str)
        except Exception:
            continue
        if "error" in chunk:
            raise IncompleteStreamError(f"Mid-stream Gemini error event: {chunk['error']}")
        meta = chunk.get("usageMetadata") or {}
        if meta:
            prompt_t = int(meta.get("promptTokenCount") or prompt_t)
            cached_t = int(meta.get("cachedContentTokenCount") or cached_t)
            comp_t = int(meta.get("candidatesTokenCount") or comp_t)
        cands = chunk.get("candidates") or []
        if not cands:
            continue
        c0 = cands[0]
        if c0.get("finishReason"):
            finish_reason = str(c0["finishReason"])
        parts = (c0.get("content") or {}).get("parts") or []
        for p in parts:
            if not isinstance(p, dict):
                continue
            raw_parts.append(copy.deepcopy(p))
            part_sig = p.get("thoughtSignature") or p.get("thought_signature")
            if "functionCall" in p:
                fc = p["functionCall"] or {}
                args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                tool_calls.append(ToolCall(
                    id=str(fc.get("id") or f"gem_call_{fc_seq}"),
                    name=str(fc.get("name", "")),
                    arguments=args,
                    raw_arguments=json.dumps(args),
                    thought_signature=part_sig if isinstance(part_sig, str) and part_sig else None,
                ))
                fc_seq += 1
            elif "text" in p:
                t_val = str(p.get("text") or "")
                if t_val:
                    text_parts.append(t_val)
                if isinstance(part_sig, str) and part_sig:
                    trailing_sig = part_sig
            elif isinstance(part_sig, str) and part_sig:
                trailing_sig = part_sig

    if require_finish_reason and not finish_reason:
        raise IncompleteStreamError("Gemini SSE stream ended without finishReason; discarding partial response.")

    return LLMResponse(
        content="".join(text_parts),
        tool_calls=tool_calls,
        finish_reason=finish_reason or "STOP",
        prompt_tokens=prompt_t,
        cached_tokens=cached_t,
        completion_tokens=comp_t,
        thought_signature=trailing_sig,
        raw_parts=raw_parts,
    )


def parse_openai_sse_stream_lines(lines: list[str], require_finish_reason: bool = True) -> LLMResponse:
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tc_acc: dict[int, dict[str, Any]] = {}
    finish_reason = ""
    prompt_t = cached_t = comp_t = 0
    trailing_extra: dict[str, Any] | None = None
    trailing_sig: str | None = None

    for line in lines:
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except Exception:
            continue
        if "error" in chunk:
            raise IncompleteStreamError(f"Mid-stream OpenAI-compat error event: {chunk['error']}")
        usage = chunk.get("usage")
        if isinstance(usage, dict):
            prompt_t = int(usage.get("prompt_tokens") or prompt_t)
            comp_t = int(usage.get("completion_tokens") or comp_t)
            details = usage.get("prompt_tokens_details") or {}
            if isinstance(details, dict):
                cached_t = int(details.get("cached_tokens") or cached_t)
        choices = chunk.get("choices") or []
        if not choices:
            continue
        c0 = choices[0]
        if c0.get("finish_reason"):
            finish_reason = str(c0["finish_reason"])
        delta = c0.get("delta") or {}
        if delta.get("content"):
            content_parts.append(str(delta["content"]))
        if delta.get("reasoning_content"):
            reasoning_parts.append(str(delta["reasoning_content"]))
        if isinstance(delta.get("extra_content"), dict):
            trailing_extra = _merge_extra_content(trailing_extra, delta["extra_content"])
            sig_d = _extract_openai_sig(trailing_extra)
            if sig_d:
                trailing_sig = sig_d

        for tc in delta.get("tool_calls") or []:
            idx = int(tc.get("index", 0))
            slot = tc_acc.setdefault(idx, {
                "id": "", "name": "", "arguments": "", "extra_content": None, "thought_signature": None,
            })
            if tc.get("id"):
                slot["id"] = str(tc["id"])
            fn = tc.get("function") or {}
            if fn.get("name"):
                slot["name"] += str(fn["name"])
            if fn.get("arguments"):
                slot["arguments"] += str(fn["arguments"])
            if isinstance(tc.get("extra_content"), dict):
                slot["extra_content"] = _merge_extra_content(slot["extra_content"], tc["extra_content"])
                s_tc = _extract_openai_sig(slot["extra_content"])
                if s_tc and not slot["thought_signature"]:
                    slot["thought_signature"] = s_tc
            raw_sig = tc.get("thought_signature") or tc.get("thoughtSignature")
            if isinstance(raw_sig, str) and raw_sig and not slot["thought_signature"]:
                slot["thought_signature"] = raw_sig

    if require_finish_reason and not finish_reason:
        raise IncompleteStreamError("OpenAI-compat SSE stream ended without finish_reason; discarding partial response.")

    tool_calls: list[ToolCall] = []
    for idx in sorted(tc_acc):
        slot = tc_acc[idx]
        args, repaired = repair_tool_json(slot["arguments"])
        tool_calls.append(ToolCall(
            id=slot["id"] or f"call_{idx}",
            name=slot["name"],
            arguments=args,
            raw_arguments=slot["arguments"],
            repaired=repaired,
            thought_signature=slot["thought_signature"],
            extra_content=slot["extra_content"],
        ))

    return LLMResponse(
        content="".join(content_parts),
        tool_calls=tool_calls,
        finish_reason=finish_reason or "stop",
        prompt_tokens=prompt_t,
        cached_tokens=cached_t,
        completion_tokens=comp_t,
        reasoning_content="".join(reasoning_parts),
        thought_signature=trailing_sig,
        extra_content=trailing_extra,
    )



def select_reasoning_effort(
    model_name: str,
    phase: str,
    effort_mode: str | None = None,
) -> str | None:
    """Dynamic Phase-Aware Reasoning-Effort Scheduler (models.md compliant, Pareto optimal).

    Supports HARNESS_EFFORT_MODE in {'pareto' (default), 'peak', 'low'}:
    - Gemini 4 Neon / Hydrogen / Helium:
        pareto: xhigh in stage1_lock & stage3_optimize, high in stage2_baseline/heal/emergency_materialize,
                medium in stage4_redteam/light_mcp_fast_path, low in light_fast_path.
        peak:   xhigh across all core stages; low in light_fast_path.
        low:    low across all phases.
    - Gemini 4 Argon / Carbon: capped at high (NEVER MAX or xhigh); medium in stage4_redteam/heal; low in light paths.
    - OpenRouter glm-5.3 / intellect-4: low|high|max (max in stage1_lock & stage3_optimize, high in stage2/heal/stage4, low in light paths).
    - Claude Opus 5.5 & local/unknown models (e.g. gemini-3.5-flash-lite): None (400-safe).
    """
    m = (model_name or "").strip().lower()
    if "/" in m:
        m = m.split("/", 1)[1]
    ph = (phase or "").strip().lower()
    if not ph or ph == "general":
        return None
    if "claude" in m or "flash-lite" in m:
        return None

    if effort_mode is None and os.environ.get("DYNAMIC_EFFORT", "1").strip().lower() in ("0", "false", "no"):
        return None
    mode = (effort_mode or os.environ.get("HARNESS_EFFORT_MODE", "pareto")).strip().lower()
    if mode not in ("pareto", "peak", "low"):
        mode = "pareto"

    is_xhigh_family = any(k in m for k in ("gemini-4-neon", "gemini-4-hydrogen", "gemini-helium"))
    is_high_only_family = any(k in m for k in ("gemini-4-argon", "gemini-4-carbon"))
    is_openrouter_max_family = any(k in m for k in ("glm-5.3", "intellect-4"))

    if is_xhigh_family:
        if mode == "low":
            return "low"
        if mode == "peak":
            return "low" if ph == "light_fast_path" else "xhigh"
        if ph in ("stage1_lock", "stage3_optimize"):
            return "xhigh"
        if ph in ("stage2_baseline", "heal", "emergency_materialize"):
            return "high"
        if ph in ("stage4_redteam", "light_mcp_fast_path"):
            return "medium"
        if ph in ("light_fast_path",):
            return "low"
        return None

    if is_high_only_family:
        if mode == "low":
            return "low"
        if mode == "peak":
            return "low" if ph == "light_fast_path" else "high"
        if ph in ("stage1_lock", "stage3_optimize", "stage2_baseline", "emergency_materialize"):
            return "high"
        if ph in ("stage4_redteam", "heal"):
            return "medium"
        if ph in ("light_fast_path", "light_mcp_fast_path"):
            return "low"
        return None

    if is_openrouter_max_family:
        if mode == "low":
            return "low"
        if mode == "peak":
            return "low" if ph == "light_fast_path" else "max"
        if ph in ("stage1_lock", "stage3_optimize"):
            return "max"
        if ph in ("stage2_baseline", "heal", "emergency_materialize", "stage4_redteam"):
            return "high"
        if ph in ("light_fast_path", "light_mcp_fast_path"):
            return "low"
        return None

    return None


class LLMClient:
    """Universal streaming LLM client enforcing every models.md & local-models.md invariant."""

    def __init__(
        self,
        config: ModelConfig,
        telemetry: TelemetryTracker | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self.telemetry = telemetry or TelemetryTracker(model=config.model)
        self._reasoning_disabled: bool = False
        self._owns_client = http_client is None
        env_interval = os.environ.get("LLM_MIN_INTERVAL_SEC", "").strip()
        try:
            self._base_min_interval_sec: float = max(0.0, float(env_interval)) if env_interval else 0.0
        except ValueError:
            self._base_min_interval_sec = 0.0
        self._min_call_interval_sec: float = self._base_min_interval_sec
        self._consecutive_ok: int = 0
        self._last_call_mono: float = 0.0
        self._rate_limit_hits: int = 0
        self._pool_recycles: int = 0
        self._client = http_client or self._build_http_client()

    @staticmethod
    def _build_http_client() -> httpx.AsyncClient:
        """v14: Proxy-preserving httpx.AsyncClient (trust_env=True) with bounded keepalive limits."""
        return httpx.AsyncClient(
            timeout=httpx.Timeout(connect=30.0, read=1800.0, write=60.0, pool=30.0),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            trust_env=True,
        )

    async def _recycle_http_client(self, reason: str) -> None:
        """U8: Recycle httpx connection pool on TLS EOF / RemoteProtocolError / ConnectError."""
        self._pool_recycles += 1
        self.telemetry.record_warning(
            "LLM_POOL_RECYCLE",
            f"Recycling httpx connection pool (#{self._pool_recycles}) after {reason}",
            {"pool_recycles": self._pool_recycles, "reason": reason},
        )
        if self._owns_client:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = self._build_http_client()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _adapt_on_400(self, err_text: str, current_max_tokens: int) -> tuple[bool, int]:
        el = (err_text or "").lower()
        caps = self.config.capabilities
        self.telemetry.record_warning("LLM_HTTP_400_ADAPT", f"HTTP 400 received: {err_text[:280]}")

        if "thought_signature" in el or "thoughtsignature" in el:
            if not caps.requires_thought_signature:
                caps.requires_thought_signature = True
                return True, current_max_tokens
            return False, current_max_tokens
        if "max_completion_tokens" in el and caps.token_param_name != "max_completion_tokens":
            caps.token_param_name = "max_completion_tokens"
            return True, current_max_tokens
        if "max_tokens" in el and "unsupported" in el and caps.token_param_name == "max_tokens":
            caps.token_param_name = "max_completion_tokens"
            return True, current_max_tokens
        if any(k in el for k in ("reasoning_effort", "thinkinglevel", "thinkingconfig", "thinking_budget", "thinkingbudget")) and not self._reasoning_disabled:
            self._reasoning_disabled = True
            return True, current_max_tokens
        if any(k in el for k in ("image", "vision", "multimodal", "image_url")) and caps.supports_vision:
            caps.supports_vision = False
            return True, current_max_tokens
        if any(k in el for k in ("tool", "schema", "anyof", "oneof", "parameters")) and not caps.flatten_tool_schemas:
            caps.flatten_tool_schemas = True
            return True, current_max_tokens
        for cap_val in TOKEN_CAP_FALLBACK_CHAIN:
            if cap_val < current_max_tokens:
                return True, cap_val
        return False, current_max_tokens

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        phase: str = "general",
        requested_model: str | None = None,
        timeout_sec: float | None = None,
        on_heartbeat: Callable[[], Awaitable[None]] | None = None,
        tool_choice: str = "auto",
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
        task_remaining_sec: float | None = None,
    ) -> LLMResponse:
        model = assert_single_model(requested_model, self.config.model)
        caps = self.config.capabilities
        if reasoning_effort is None:
            reasoning_effort = select_reasoning_effort(model, phase)
        max_tokens = int(max_tokens) if max_tokens is not None else self.config.max_output_tokens
        _ml_cap = model.lower()
        if any(k in _ml_cap for k in ("gemini-4", "helium")):
            max_tokens = min(max_tokens, 65_536)
        elif "claude" in _ml_cap:
            max_tokens = min(max_tokens, 32_000)
        last_err: Exception | None = None
        _call_start_mono = time.monotonic()
        deadline_mono = (_call_start_mono + float(timeout_sec)) if timeout_sec else None

        # Adaptive RPM pacer between distinct complete() calls (decays after 5 consecutive 200 OKs)
        if self._min_call_interval_sec > 0.0 and self._last_call_mono > 0.0:
            gap = self._min_call_interval_sec - (time.monotonic() - self._last_call_mono)
            if gap > 0.0:
                if deadline_mono is not None:
                    rem = deadline_mono - time.monotonic()
                    gap = min(gap, max(0.0, rem - 1.0))
                if gap > 0.0:
                    await asyncio.sleep(gap)

        max_attempts = max(MAX_429_RETRIES, MAX_5XX_RETRIES, MAX_TRANSIENT_RETRIES) + 1
        for attempt in range(max_attempts):
            t0 = time.monotonic()
            self._last_call_mono = t0
            eff_messages = messages if (caps.supports_vision and not is_text_only_model(model)) else _strip_vision_blocks(messages)
            eff_tools = _flatten_tool_schemas(tools) if (tools and caps.flatten_tool_schemas) else tools

            heartbeat_task: asyncio.Task[None] | None = None
            if on_heartbeat is not None and self.config.heartbeat_sec > 0:
                async def _hb_loop() -> None:
                    while True:
                        await asyncio.sleep(self.config.heartbeat_sec)
                        try:
                            await on_heartbeat()
                        except Exception:
                            pass
                heartbeat_task = asyncio.create_task(_hb_loop())

            eff_reasoning = reasoning_effort
            if os.environ.get("DYNAMIC_EFFORT", "0") == "1" and eff_reasoning is None:
                eff_reasoning = select_reasoning_effort(model, phase)
            try:
                attempt_timeout = max(0.5, deadline_mono - time.monotonic()) if deadline_mono is not None else None
                coro = self._dispatch(model, eff_messages, eff_tools, max_tokens, tool_choice=tool_choice, reasoning_effort=eff_reasoning)
                resp = await (asyncio.wait_for(coro, timeout=attempt_timeout) if attempt_timeout is not None else coro)
                resp.latency_sec = time.monotonic() - t0
                resp.retries = attempt
                resp.cost_usd = estimate_cost_usd(model, resp.prompt_tokens, resp.cached_tokens, resp.completion_tokens)
                self._consecutive_ok += 1
                if self._consecutive_ok >= 5 and self._min_call_interval_sec > self._base_min_interval_sec:
                    self._min_call_interval_sec = self._base_min_interval_sec
                self.telemetry.record(phase, resp)
                return resp
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                body = ""
                try:
                    body = exc.response.text[:4000]
                except Exception:
                    pass
                if status == 402:
                    self.telemetry.record_warning(
                        "LLM_QUOTA_EXHAUSTED",
                        "Terminal HTTP 402 Payment Required / Credits Exhausted; failing fast without retry.",
                        {"status": 402},
                    )
                    raise QuotaExhaustedError(
                        f"LLM terminal HTTP 402 (payment required / credits exhausted): {body[:600]}",
                        status_code=402,
                        retry_delay_sec=None,
                    ) from exc
                if status == 413:
                    self.telemetry.record_warning(
                        "LLM_HTTP_413_PAYLOAD_TOO_LARGE",
                        f"HTTP 413 Payload Too Large from provider: {body[:400]}",
                        {"status": 413},
                    )
                    raise PayloadTooLargeError(
                        f"LLM HTTP 413 Payload Too Large: {body[:1200]}",
                        status_code=413,
                        body=body,
                    ) from exc
                if status in (401, 403, 404):
                    raise RuntimeError(f"LLM fatal HTTP {status}: {body[:600]}") from exc
                if status == 400:
                    adapted, max_tokens = self._adapt_on_400(body, max_tokens)
                    if adapted:
                        continue
                    _bl = (body or "").lower()
                    if (
                        ("tool_use_failed" in _bl or "tool call validation failed" in _bl or "not in request.tools" in _bl)
                        and attempt < 2
                    ):
                        self.telemetry.record_warning(
                            "LLM_TOOL_VALIDATION_RETRY",
                            f"HTTP 400 tool_call_validation_failed on attempt {attempt + 1}; retrying with immutable tools list.",
                            {"attempt": attempt + 1},
                        )
                        await asyncio.sleep(0.5)
                        continue
                    raise RuntimeError(f"LLM HTTP 400 (exhausted fallbacks): {body}") from exc
                last_err = exc
                if status in RETRYABLE_STATUS_CODES:
                    parsed_wait = _parse_retry_after_sec(exc.response, body) if status in (429, 503) else None
                    if status == 429:
                        if task_remaining_sec is not None:
                            rem_now = max(0.0, float(task_remaining_sec) - (time.monotonic() - _call_start_mono))
                        else:
                            rem_now = (deadline_mono - time.monotonic()) if deadline_mono is not None else None
                        is_term, term_reason = is_terminal_quota_429(
                            body=body,
                            retry_delay_sec=parsed_wait,
                            remaining_time_sec=rem_now,
                        )
                        if is_term:
                            self.telemetry.record_warning(
                                "LLM_QUOTA_EXHAUSTED",
                                f"Terminal HTTP 429 ({term_reason}); failing fast without retry.",
                                {"reason": term_reason, "retry_delay_sec": parsed_wait},
                            )
                            raise QuotaExhaustedError(
                                f"LLM terminal HTTP 429 ({term_reason}): {body[:600]}",
                                status_code=429,
                                retry_delay_sec=parsed_wait,
                            ) from exc
                        self._rate_limit_hits += 1
                        self._consecutive_ok = 0
                        self._min_call_interval_sec = max(self._min_call_interval_sec, 2.0)
                    retry_limit = MAX_429_RETRIES if status == 429 else (MAX_5XX_RETRIES if status in HTTP_5XX_STATUS_CODES else MAX_TRANSIENT_RETRIES)
                    if attempt < retry_limit:
                        if parsed_wait is not None:
                            if parsed_wait < 1.0:
                                # Preserve sub-second Retry-After for fast unit/mock tests
                                wait = min(BACKOFF_CAP_SEC, parsed_wait)
                            else:
                                exp_w = min(60.0, 2.0 * (2 ** min(max(0, attempt - 1), 5)))
                                wait = min(BACKOFF_CAP_SEC, max(parsed_wait, exp_w) + random.uniform(0.0, 1.5))
                        else:
                            exp_w = min(60.0, 2.0 * (2 ** min(max(0, attempt - 1), 5)))
                            if attempt < len(RETRY_BASE_WAITS) and RETRY_BASE_WAITS[attempt] < 1.0:
                                wait = RETRY_BASE_WAITS[attempt]
                            else:
                                wait = min(BACKOFF_CAP_SEC, exp_w + random.uniform(0.0, 1.5))
                        if deadline_mono is not None:
                            rem = deadline_mono - time.monotonic()
                            if rem <= 0.05:
                                raise
                            wait = min(wait, max(0.0, rem - 0.5) if rem > 1.0 else rem * 0.5)
                        self.telemetry.record_warning(
                            "LLM_HTTP_RETRY",
                            f"HTTP {status} on attempt {attempt + 1}/{retry_limit + 1}; sleeping {wait:.2f}s (pacer={self._min_call_interval_sec:.1f}s)",
                            {"status": status, "attempt": attempt + 1, "wait_sec": round(wait, 3)},
                        )
                        await asyncio.sleep(wait)
                        continue
                raise
            except (httpx.TransportError, ssl.SSLError, asyncio.TimeoutError, IncompleteStreamError) as exc:
                last_err = exc
                err_low = f"{type(exc).__name__} {exc}".lower()
                if isinstance(exc, (httpx.ConnectError, httpx.RemoteProtocolError, ssl.SSLError)) or "eof" in err_low:
                    await self._recycle_http_client(f"{type(exc).__name__}: {str(exc)[:120]}")
                if attempt < MAX_TRANSIENT_RETRIES:
                    base_w = (
                        RETRY_BASE_WAITS[attempt]
                        if attempt < len(RETRY_BASE_WAITS)
                        else min(BACKOFF_CAP_SEC, BACKOFF_BASE_SEC * (2 ** attempt))
                    )
                    wait = min(BACKOFF_CAP_SEC, base_w) * (0.85 + 0.3 * random.random())
                    if deadline_mono is not None:
                        rem = deadline_mono - time.monotonic()
                        if rem <= 0.05:
                            raise
                        wait = min(wait, max(0.0, rem - 0.5) if rem > 1.0 else rem * 0.5)
                    self.telemetry.record_warning(
                        "LLM_TRANSIENT_RETRY",
                        f"{type(exc).__name__} on attempt {attempt + 1}/{MAX_TRANSIENT_RETRIES + 1}; discarding partial and sleeping {wait:.2f}s",
                        {"error": type(exc).__name__, "attempt": attempt + 1, "wait_sec": round(wait, 3)},
                    )
                    await asyncio.sleep(wait)
                    continue
                raise
            finally:
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except asyncio.CancelledError:
                        pass

        raise RuntimeError(f"LLM request failed after retries: {last_err}")

    async def _dispatch(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        tool_choice: str = "auto",
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        if self.config.provider == "anthropic_native":
            return await self._call_anthropic(model, messages, tools, max_tokens, tool_choice=tool_choice, reasoning_effort=reasoning_effort)
        if self.config.provider == "gemini_native":
            return await self._call_gemini(model, messages, tools, max_tokens, reasoning_effort=reasoning_effort)
        return await self._call_openai_compat(model, messages, tools, max_tokens, tool_choice=tool_choice, reasoning_effort=reasoning_effort)

    async def _call_openai_compat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        tool_choice: str = "auto",
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        caps = self.config.capabilities
        base = self.config.base_url or "https://api.openai.com/v1"
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        if "openrouter.ai" in base.lower() or ":free" in model.lower():
            headers["X-Title"] = "ple-singularity-apex"

        out_messages = serialize_messages_for_openai_compat(
            messages,
            requires_thought_signature=caps.requires_thought_signature,
            telemetry=self.telemetry,
        )
        if caps.use_claude_ephemeral_cache:
            out_messages = inject_claude_ephemeral_cache_openai(out_messages)

        payload: dict[str, Any] = {
            "model": model,
            "messages": out_messages,
            caps.token_param_name: max_tokens,
            "stream": bool(self.config.stream),
        }
        if self.config.stream:
            payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "none" if tool_choice == "none" else "auto"
        eff_re = reasoning_effort if reasoning_effort is not None else (
            caps.reasoning_effort if not caps.omit_reasoning_by_default else None
        )
        payload = _apply_reasoning_effort(payload, model, "openai_compat", eff_re, self._reasoning_disabled)
        payload = sanitize_payload_for_model(payload, model, api_kind="openai_compat")
        payload, _req_bytes, _was_compacted = enforce_request_body_budget(payload)
        if _was_compacted:
            self.telemetry.record_warning(
                "LLM_PRE_SEND_PAYLOAD_DIET",
                f"Pre-send payload diet compacted request to {_req_bytes} bytes (limit={REQUEST_BODY_MAX_BYTES}).",
                {"payload_bytes": _req_bytes, "limit_bytes": REQUEST_BODY_MAX_BYTES},
            )

        if not self.config.stream:
            r = await self._client.post(url, headers=headers, json=payload)
            r.raise_for_status()
            return self._parse_openai_json(r.json())

        lines: list[str] = []
        async with self._client.stream("POST", url, headers=headers, json=payload) as r:
            if r.status_code >= 400:
                await r.aread()
                r.raise_for_status()
            async for line in r.aiter_lines():
                lines.append(line)
        return parse_openai_sse_stream_lines(lines, require_finish_reason=True)

    def _parse_openai_json(self, data: dict[str, Any]) -> LLMResponse:
        choices = data.get("choices") or []
        if not choices:
            raise httpx.TransportError("Empty choices array in OpenAI-compatible response.")
        c0 = choices[0]
        msg = c0.get("message") or {}
        usage = data.get("usage") or {}
        details = usage.get("prompt_tokens_details") or {}
        tool_calls: list[ToolCall] = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw = str(fn.get("arguments") or "")
            args, repaired = repair_tool_json(raw)
            extra = copy.deepcopy(tc.get("extra_content")) if isinstance(tc.get("extra_content"), dict) else None
            sig = tc.get("thought_signature") or tc.get("thoughtSignature") or _extract_openai_sig(extra)
            tool_calls.append(ToolCall(
                id=str(tc.get("id") or f"call_{i}"),
                name=str(fn.get("name") or ""),
                arguments=args,
                raw_arguments=raw,
                repaired=repaired,
                thought_signature=sig if isinstance(sig, str) and sig else None,
                extra_content=extra,
            ))
        msg_extra = copy.deepcopy(msg.get("extra_content")) if isinstance(msg.get("extra_content"), dict) else None
        msg_sig = _extract_openai_sig(msg_extra)
        return LLMResponse(
            content=str(msg.get("content") or ""),
            tool_calls=tool_calls,
            finish_reason=str(c0.get("finish_reason") or "stop"),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            cached_tokens=int(details.get("cached_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            reasoning_content=str(msg.get("reasoning_content") or ""),
            thought_signature=msg_sig,
            extra_content=msg_extra,
        )

    async def _call_anthropic(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        tool_choice: str = "auto",
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        base = self.config.base_url or "https://api.anthropic.com"
        url = base if base.endswith("/v1/messages") else f"{base}/v1/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.config.api_key,
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "prompt-caching-2024-07-31",
        }

        sys_blocks: list[dict[str, Any]] = []
        anth_msgs: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role", "user")
            content = m.get("content", "")
            if role == "system":
                sys_blocks.append({"type": "text", "text": str(content)})
            elif role == "tool":
                anth_msgs.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": m.get("tool_call_id", "call_0"),
                        "content": str(content),
                    }],
                })
            elif role == "assistant" and m.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if content:
                    blocks.append({"type": "text", "text": str(content)})
                for tc in m["tool_calls"]:
                    fn = tc.get("function", {})
                    args, _ = repair_tool_json(str(fn.get("arguments", "{}")))
                    blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id", "call_0"),
                        "name": fn.get("name", ""),
                        "input": args,
                    })
                anth_msgs.append({"role": "assistant", "content": blocks})
            else:
                anth_msgs.append({"role": role, "content": content})

        if sys_blocks:
            sys_blocks[-1]["cache_control"] = {"type": "ephemeral"}

        anth_tools: list[dict[str, Any]] = []
        for t in tools or []:
            fn = t.get("function", {})
            anth_tools.append({
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
            })
        if anth_tools:
            anth_tools[-1]["cache_control"] = {"type": "ephemeral"}

        if anth_msgs and anth_msgs[-1]["role"] == "user":
            c = anth_msgs[-1]["content"]
            if isinstance(c, str):
                anth_msgs[-1]["content"] = [{"type": "text", "text": c, "cache_control": {"type": "ephemeral"}}]
            elif isinstance(c, list) and c and isinstance(c[-1], dict):
                c[-1]["cache_control"] = {"type": "ephemeral"}

        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": min(max_tokens, 32_000),
            "messages": anth_msgs,
        }
        if sys_blocks:
            payload["system"] = sys_blocks
        if anth_tools:
            payload["tools"] = anth_tools
            payload["tool_choice"] = {"type": "none" if tool_choice == "none" else "auto"}

        payload = sanitize_payload_for_model(payload, model, api_kind="anthropic_native")

        r = await self._client.post(url, headers=headers, json=payload)
        r.raise_for_status()
        data = r.json()
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for b in data.get("content") or []:
            if b.get("type") == "text":
                text_parts.append(str(b.get("text", "")))
            elif b.get("type") == "tool_use":
                tool_calls.append(ToolCall(
                    id=str(b.get("id", "")),
                    name=str(b.get("name", "")),
                    arguments=b.get("input") if isinstance(b.get("input"), dict) else {},
                ))
        usage = data.get("usage") or {}
        prompt_t = int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0)
        return LLMResponse(
            content="".join(text_parts),
            tool_calls=tool_calls,
            finish_reason=str(data.get("stop_reason") or "end_turn"),
            prompt_tokens=prompt_t,
            cached_tokens=int(usage.get("cache_read_input_tokens") or 0),
            completion_tokens=int(usage.get("output_tokens") or 0),
        )

    async def _call_gemini(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        base = self.config.base_url or "https://generativelanguage.googleapis.com"
        clean_model = model.split("/", 1)[-1]
        sys_parts, contents = serialize_messages_for_gemini(messages, telemetry=self.telemetry)

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        if sys_parts:
            payload["systemInstruction"] = {"parts": sys_parts}
        if tools:
            decls = []
            for t in tools:
                fn = t.get("function", {})
                decls.append({
                    "name": fn.get("name", ""),
                    "description": fn.get("description", ""),
                    "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
                })
            payload["tools"] = [{"functionDeclarations": decls}]

        payload = _apply_reasoning_effort(payload, model, "gemini_native", reasoning_effort, self._reasoning_disabled)
        payload = sanitize_payload_for_model(payload, model, api_kind="gemini_native")

        if self.config.stream:
            url = f"{base}/v1beta/models/{clean_model}:streamGenerateContent?alt=sse&key={self.config.api_key}"
            lines: list[str] = []
            async with self._client.stream("POST", url, json=payload) as r:
                if r.status_code >= 400:
                    await r.aread()
                    r.raise_for_status()
                async for line in r.aiter_lines():
                    lines.append(line)
            return parse_gemini_sse_stream_lines(lines, require_finish_reason=True)

        url = f"{base}/v1beta/models/{clean_model}:generateContent?key={self.config.api_key}"
        r = await self._client.post(url, json=payload)
        r.raise_for_status()
        return parse_gemini_response_parts(r.json())
"""tests/test_thought_signatures.py — Standalone Offline Protocol Verification Suite for
Gemini 3/4 `thoughtSignature` and OpenAI-Compat `extra_content.google.thought_signature` (v9.1).

Verifies all 6 official Gemini 3/4 `thoughtSignature` protocol laws:
  1. Unbounded opaque payload integrity (zero truncation or modification).
  2. Exact part-level storage on ToolCall / LLMResponse (never merged or duplicated).
  3. Parallel function calls ordering law: [FC1+sig, FC2] followed by [FR1, FR2] in exact order.
  4. Streaming empty-text trailing part signature capture right before finishReason.
  5. Current-turn compaction immunity: never drops/strips signatures after the last standard user message.
  6. Audited emergency fallback ONLY (`skip_thought_signature_validator` + structured telemetry warning).
"""

from __future__ import annotations

import json
import os
import sys
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from harness.llm_client import (
    SKIP_SIGNATURE_SENTINEL,
    TelemetryTracker,
    parse_gemini_response_parts,
    parse_gemini_sse_stream_lines,
    parse_openai_sse_stream_lines,
    serialize_messages_for_gemini,
    serialize_messages_for_openai_compat,
)
from harness.orchestrator import compact_messages_preserving_signatures


class TestThoughtSignatureProtocol(unittest.TestCase):
    def test_01_single_fc_roundtrip_unbounded_payload(self) -> None:
        """Law 1 & 2: Single functionCall round-trip preserves unbounded opaque thoughtSignature verbatim."""
        huge_sig = "CiQB" + ("A1b2C3d4E5f6G7h8" * 400) + "=="  # > 6 KB opaque payload
        raw_gemini = {
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "role": "model",
                    "parts": [{
                        "functionCall": {"name": "run_bash", "args": {"command": "ls -la"}},
                        "thoughtSignature": huge_sig,
                    }],
                },
            }],
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 45},
        }
        resp = parse_gemini_response_parts(raw_gemini)
        self.assertEqual(len(resp.tool_calls), 1)
        self.assertEqual(resp.tool_calls[0].thought_signature, huge_sig)

        messages = [
            {"role": "system", "content": "You are an engineer."},
            {"role": "user", "content": "Inspect /app."},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": resp.tool_calls[0].id,
                    "type": "function",
                    "function": {"name": resp.tool_calls[0].name, "arguments": json.dumps(resp.tool_calls[0].arguments)},
                    "thought_signature": resp.tool_calls[0].thought_signature,
                }],
            },
            {"role": "tool", "tool_call_id": resp.tool_calls[0].id, "content": '{"returncode": 0, "stdout": "ok"}'},
        ]
        telem = TelemetryTracker("gemini/gemini-3.5-flash-lite")
        _, contents = serialize_messages_for_gemini(messages, telemetry=telem)
        self.assertEqual(len(telem.warnings), 0)
        model_turn = contents[1]
        self.assertEqual(model_turn["role"], "model")
        self.assertEqual(model_turn["parts"][0]["thoughtSignature"], huge_sig)
        self.assertEqual(contents[2]["role"], "user")
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], "run_bash")

    def test_02_parallel_fc_ordering_and_first_part_only_signature(self) -> None:
        """Law 3: Parallel calls keep signature ONLY on FC1 and emit [FC1+sig, FC2] then [FR1, FR2] in exact order."""
        sig_fc1 = "SIG_PARALLEL_FIRST_CALL_ONLY_999"
        raw_gemini = {
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "role": "model",
                    "parts": [
                        {"functionCall": {"name": "read_file", "args": {"path": "/app/a.csv"}}, "thoughtSignature": sig_fc1},
                        {"functionCall": {"name": "read_file", "args": {"path": "/app/b.csv"}}},
                    ],
                },
            }],
        }
        resp = parse_gemini_response_parts(raw_gemini)
        self.assertEqual(len(resp.tool_calls), 2)
        self.assertEqual(resp.tool_calls[0].thought_signature, sig_fc1)
        self.assertIsNone(resp.tool_calls[1].thought_signature)

        tc1, tc2 = resp.tool_calls
        # Intentionally place tool response for tc2 before tc1 in internal history to verify serializer reorders to [FR1, FR2]
        messages = [
            {"role": "user", "content": "Read both files."},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": tc1.id, "type": "function", "function": {"name": tc1.name, "arguments": json.dumps(tc1.arguments)}, "thought_signature": tc1.thought_signature},
                    {"id": tc2.id, "type": "function", "function": {"name": tc2.name, "arguments": json.dumps(tc2.arguments)}},
                ],
            },
            {"role": "tool", "tool_call_id": tc2.id, "content": '{"file": "b"}'},
            {"role": "tool", "tool_call_id": tc1.id, "content": '{"file": "a"}'},
        ]
        _, contents = serialize_messages_for_gemini(messages)
        self.assertEqual(len(contents), 3)  # user, model([FC1, FC2]), user([FR1, FR2])
        model_parts = contents[1]["parts"]
        self.assertEqual(len(model_parts), 2)
        self.assertEqual(model_parts[0]["thoughtSignature"], sig_fc1)
        self.assertNotIn("thoughtSignature", model_parts[1])  # Never duplicated onto FC2

        fr_parts = contents[2]["parts"]
        self.assertEqual(len(fr_parts), 2)
        self.assertEqual(fr_parts[0]["functionResponse"]["response"]["file"], "a")
        self.assertEqual(fr_parts[1]["functionResponse"]["response"]["file"], "b")

    def test_03_streaming_gemini_empty_text_trailing_signature(self) -> None:
        """Law 4: Streaming SSE empty-text part carrying thoughtSignature right before finishReason is captured."""
        sse_lines = [
            'data: {"candidates":[{"content":{"role":"model","parts":[{"text":"Design verified."}]}}]}',
            'data: {"candidates":[{"finishReason":"STOP","content":{"role":"model","parts":[{"text":"","thoughtSignature":"SIG_EMPTY_TEXT_TAIL_777"}]}}],"usageMetadata":{"promptTokenCount":50,"candidatesTokenCount":10}}',
        ]
        resp = parse_gemini_sse_stream_lines(sse_lines)
        self.assertEqual(resp.content, "Design verified.")
        self.assertEqual(resp.thought_signature, "SIG_EMPTY_TEXT_TAIL_777")

    def test_04_openai_compat_streaming_extra_content_roundtrip(self) -> None:
        """OpenAI-compat streaming captures extra_content.google.thought_signature across chunks and re-serializes verbatim."""
        sig = "OPENAI_COMPAT_GOOGLE_SIG_XYZ123"
        sse_lines = [
            'data: {"choices":[{"index":0,"delta":{"role":"assistant","tool_calls":[{"index":0,"id":"call_abc","type":"function","function":{"name":"run_python_script","arguments":"{\\"code\\": "},"extra_content":{"google":{"thought_signature":"' + sig + '"}}}]}}]}',
            'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"print(1)\\"}"}}]}}]}',
            'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":100,"completion_tokens":20}}',
            "data: [DONE]",
        ]
        resp = parse_openai_sse_stream_lines(sse_lines)
        self.assertEqual(len(resp.tool_calls), 1)
        tc = resp.tool_calls[0]
        self.assertEqual(tc.name, "run_python_script")
        self.assertEqual(tc.arguments, {"code": "print(1)"})
        self.assertEqual(tc.thought_signature, sig)
        self.assertEqual(tc.extra_content, {"google": {"thought_signature": sig}})

        history = [
            {"role": "user", "content": "Run calc"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    "thought_signature": tc.thought_signature,
                    "extra_content": tc.extra_content,
                }],
            },
            {"role": "tool", "tool_call_id": tc.id, "content": '{"returncode": 0}'},
        ]
        telem = TelemetryTracker("gemini/gemini-3.5-flash-lite")
        wire_msgs = serialize_messages_for_openai_compat(history, requires_thought_signature=True, telemetry=telem)
        self.assertEqual(len(telem.warnings), 0)
        self.assertEqual(wire_msgs[1]["tool_calls"][0]["extra_content"]["google"]["thought_signature"], sig)

    def test_05_current_turn_compaction_immunity(self) -> None:
        """Law 5: Multi-step turns after the most recent standard user message keep EVERY signature through compaction."""
        filler = "X" * 4000
        messages = [
            {"role": "system", "content": "BASE_PREFIX"},
            {"role": "user", "content": "TASK_MANIFEST"},
            {"role": "user", "content": "ROLE_DIRECTIVE"},
            # Older completed turn (eligible for compaction)
            {"role": "assistant", "content": filler, "tool_calls": [{"id": "old_1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}, "thought_signature": "OLD_SIG"}]},
            {"role": "tool", "tool_call_id": "old_1", "content": filler},
            {"role": "assistant", "content": "Older turn complete. " + filler},
            # Most recent standard user message -> EVERYTHING from here onward is indivisible & signature-protected
            {"role": "user", "content": "Now execute final verification steps."},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "cur_1", "type": "function", "function": {"name": "run_bash", "arguments": "{}"}, "thought_signature": "CUR_SIG_STEP_1"}]},
            {"role": "tool", "tool_call_id": "cur_1", "content": "step1_ok"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "cur_2", "type": "function", "function": {"name": "run_bash", "arguments": "{}"}, "thought_signature": "CUR_SIG_STEP_2"}]},
            {"role": "tool", "tool_call_id": "cur_2", "content": "step2_ok"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "cur_3", "type": "function", "function": {"name": "run_bash", "arguments": "{}"}, "thought_signature": "CUR_SIG_STEP_3"}]},
            {"role": "tool", "tool_call_id": "cur_3", "content": "step3_ok"},
        ]
        # Force compaction with a small context limit
        compacted = compact_messages_preserving_signatures(
            messages=messages,
            context_limit_tokens=1000,
            role="engineer_a",
            digest_text="DIGEST",
        )
        # Prefix preserved byte-identically
        self.assertEqual(compacted[:3], messages[:3])
        # All 3 active-turn signatures preserved verbatim
        sigs = [
            tc.get("thought_signature")
            for m in compacted
            for tc in (m.get("tool_calls") or [])
            if tc.get("thought_signature")
        ]
        self.assertEqual(sigs, ["CUR_SIG_STEP_1", "CUR_SIG_STEP_2", "CUR_SIG_STEP_3"])

    def test_06_audited_emergency_fallback_only_when_missing(self) -> None:
        """Law 6: Inject skip_thought_signature_validator on current-turn FC1 ONLY when missing, and emit warning telemetry."""
        history = [
            {"role": "user", "content": "Do work"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "run_bash", "arguments": "{}"}},
                    {"id": "c2", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "ok1"},
            {"role": "tool", "tool_call_id": "c2", "content": "ok2"},
        ]
        telem_g = TelemetryTracker("gemini/gemini-3.5-flash-lite")
        _, contents = serialize_messages_for_gemini(history, telemetry=telem_g)
        self.assertEqual(contents[1]["parts"][0]["thoughtSignature"], SKIP_SIGNATURE_SENTINEL)
        self.assertNotIn("thoughtSignature", contents[1]["parts"][1])
        self.assertEqual(len(telem_g.warnings), 1)
        self.assertEqual(telem_g.warnings[0]["code"], "THOUGHT_SIGNATURE_FALLBACK_GEMINI")

        telem_o = TelemetryTracker("gemini/gemini-3.5-flash-lite")
        wire_o = serialize_messages_for_openai_compat(history, requires_thought_signature=True, telemetry=telem_o)
        self.assertEqual(wire_o[1]["tool_calls"][0]["extra_content"]["google"]["thought_signature"], SKIP_SIGNATURE_SENTINEL)
        self.assertNotIn("extra_content", wire_o[1]["tool_calls"][1])
        self.assertEqual(len(telem_o.warnings), 1)
        self.assertEqual(telem_o.warnings[0]["code"], "THOUGHT_SIGNATURE_FALLBACK_OPENAI")


if __name__ == "__main__":
    unittest.main(verbosity=2)
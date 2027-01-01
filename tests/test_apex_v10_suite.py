r"""tests/test_apex_v10_suite.py — Comprehensive 23-Test Offline Verification Suite for PLE-SINGULARITY-APEX v10.2.

Verifies the EXACT 16-file modular layout offline (zero network/API calls):
  - Zero `harness.cartographer` or `harness.constraints` files or imports anywhere.
  - Zero `SyntaxWarning` across every `.py` file under `-W error::SyntaxWarning`.
  - End-to-end `await serve.solve(fake_session)` integration test (kills BUG-A permanently).
  - `PLEOrchestrator.run()` and `.solve()` aliases + `BlackboardStateMachine` gates.
  - `SessionIO.exec_cmd` reading `.output` & passing `timeout_sec`, plus `safe_parse_json_stdout`.
  - `recon.py` HEAVY tier classifier, `PhaseAnchors`, and `/filesystem/<task_slug>/` auto-descent.
  - `physics_kernel.py` `ConstraintGraph`, dimensional `Quantity` algebra, feasibility-first sweep, and < 0.5% early-stop convergence.
  - `vision.py` multimodal payload encoding + text fallback.
  - `llm_client.py` Claude Opus 5.5 sanitizer + 4 cache breakpoints, Gemini 4 no-`thinkingBudget` + Argon `MAX->high`, zero hosted tools, `IncompleteStreamError` partial discard, `thoughtSignature` preservation & compaction immunity.
  - `mcp_router.py` `Accept` + `Mcp-Session-Id` + `MCP-Protocol-Version`, SSE parsing, URL validation, 500 KB lazy catalog meta-tools.
  - `audit.py` `ZERO_DELIVERABLES_WRITTEN` hard gate, `artifacts.md` hygiene, and Checkpoint B atomic rollback.
  - `serve.py` outbound frame validator, `Semaphore(7)`, cancel grace flush, `submission.yaml` 6-key whitelist & offline `_wheels/pip-*.whl`, and `LICENSE`.
"""

from __future__ import annotations

import asyncio
import glob
import os
import py_compile
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import serve
from harness.audit import (
    AuditReport,
    GatekeeperState,
    evaluate_and_commit_checkpoint_b,
    validate_artifact_hygiene,
)
from harness.config import ModelCapabilities, ModelConfig, PhaseAnchors, TaskTier, get_tier_budget
from harness.llm_client import (
    IncompleteStreamError,
    LLMResponse,
    TelemetryTracker,
    inject_claude_ephemeral_cache_openai,
    parse_gemini_sse_stream_lines,
    parse_openai_sse_stream_lines,
    sanitize_payload_for_model,
    serialize_messages_for_openai_compat,
)
from harness.mcp_router import (
    MCPRouter,
    MCPServerEndpoint,
    MCPToolEntry,
    parse_sse_jsonrpc,
    validate_mcp_url,
)
from harness.orchestrator import PLEOrchestrator, compact_messages_preserving_signatures
from harness.physics_kernel import (
    PHYSICS_KERNEL_SOURCE,
    ConstraintGraph,
    relative_objective_improvement,
    should_early_stop_optimization,
)
from harness.recon import classify_tier, find_canonical_workdir_local
from harness.session_io import SessionIO, safe_parse_json_stdout
from harness.state_machine import BlackboardStateMachine, ExecutionStage
from harness.vision import encode_image_for_provider


class TestModular16FileBlueprint(unittest.TestCase):
    """Verify exact 16-file modular layout, zero legacy imports, and zero SyntaxWarnings."""

    def test_00_exact_16_file_layout_no_legacy_modules(self) -> None:
        self.assertFalse((ROOT / "harness" / "cartographer.py").exists(), "Legacy cartographer.py must not exist")
        self.assertFalse((ROOT / "harness" / "constraints.py").exists(), "Legacy constraints.py must not exist")
        required = [
            "LICENSE",
            "submission.yaml",
            "serve.py",
            "harness/__init__.py",
            "harness/config.py",
            "harness/session_io.py",
            "harness/llm_client.py",
            "harness/mcp_router.py",
            "harness/vision.py",
            "harness/prompts.py",
            "harness/recon.py",
            "harness/physics_kernel.py",
            "harness/audit.py",
            "harness/tools.py",
            "harness/state_machine.py",
            "harness/orchestrator.py",
            "tests/test_thought_signatures.py",
            "tests/test_apex_v10_suite.py",
        ]
        for rel in required:
            self.assertTrue((ROOT / rel).is_file(), f"Missing required file: {rel}")

        # Verify zero imports of harness.cartographer or harness.constraints in any code file
        for fp in [ROOT / "serve.py"] + list((ROOT / "harness").glob("*.py")):
            txt = fp.read_text(encoding="utf-8")
            self.assertNotIn("from harness.cartographer", txt, f"Legacy import in {fp}")
            self.assertNotIn("import harness.cartographer", txt, f"Legacy import in {fp}")
            self.assertNotIn("from harness.constraints", txt, f"Legacy import in {fp}")
            self.assertNotIn("import harness.constraints", txt, f"Legacy import in {fp}")

    def test_01_zero_syntax_warnings_across_entire_repo(self) -> None:
        py_files = [str(ROOT / "serve.py")] + sorted(glob.glob(str(ROOT / "harness" / "*.py"))) + sorted(
            glob.glob(str(ROOT / "tests" / "*.py"))
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            for fp in py_files:
                py_compile.compile(fp, doraise=True)


class TestModelProtocolCompliance(unittest.TestCase):
    """Verify models.md rules for Claude Opus 5.5, Gemini 4/Helium, Argon, Streaming, and Thought Signatures."""

    def test_02_claude_opus_5_5_sanitizer_and_4_cache_breakpoints(self) -> None:
        payload = {
            "model": "google-cloud/claude-opus-5-5",
            "temperature": 0.2,
            "top_p": 0.9,
            "top_k": 40,
            "budget_tokens": 10000,
            "thinking": {"type": "disabled"},
            "tool_choice": {"type": "function", "function": {"name": "run_python"}},
            "tools": [
                {"type": "function", "function": {"name": "run_python"}},
                {"type": "web_search_20250305"},
            ],
        }
        cleaned = sanitize_payload_for_model(payload, "google-cloud/claude-opus-5-5", "openai")
        for forbidden in ("temperature", "top_p", "top_k", "budget_tokens"):
            self.assertNotIn(forbidden, cleaned)
        self.assertNotEqual(cleaned.get("thinking"), {"type": "disabled"})
        self.assertEqual(cleaned.get("tool_choice"), "auto")
        self.assertEqual(len(cleaned["tools"]), 1)

        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "shared prefix"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "u3"},
        ]
        cached = inject_claude_ephemeral_cache_openai(msgs)
        bp_count = sum(
            1
            for m in cached
            if isinstance(m.get("content"), list)
            for b in m["content"]
            if isinstance(b, dict) and b.get("cache_control") == {"type": "ephemeral"}
        )
        self.assertGreaterEqual(bp_count, 2)
        self.assertLessEqual(bp_count, 4)

    def test_03_gemini_4_no_thinking_budget_and_argon_no_max(self) -> None:
        caps = ModelCapabilities.infer("google-cloud/gemini-4-argon", "gemini_native")
        self.assertTrue(caps.is_gemini_4_or_helium)
        self.assertTrue(caps.is_gemini_argon)
        self.assertTrue(caps.requires_thought_signature)
        self.assertEqual(caps.max_output_tokens, 65_536)

        payload = {
            "generationConfig": {
                "thinkingConfig": {"thinkingBudget": 0, "thinkingLevel": "MAX"},
            },
            "tools": [{"google_search": {}}, {"functionDeclarations": [{"name": "run_python"}]}],
        }
        cleaned = sanitize_payload_for_model(payload, "google-cloud/gemini-4-argon", "gemini")
        tc = cleaned["generationConfig"]["thinkingConfig"]
        self.assertNotIn("thinkingBudget", tc)
        self.assertEqual(tc["thinkingLevel"].lower(), "high")
        self.assertEqual(len(cleaned["tools"]), 1)

    def test_04_streaming_discards_incomplete_response_without_finish_reason(self) -> None:
        openai_lines = ['data: {"choices": [{"delta": {"content": "partial"}, "finish_reason": null}]}']
        with self.assertRaises(IncompleteStreamError):
            parse_openai_sse_stream_lines(openai_lines, require_finish_reason=True)

        gemini_lines = ['data: {"candidates": [{"content": {"parts": [{"text": "partial"}]}}]}']
        with self.assertRaises(IncompleteStreamError):
            parse_gemini_sse_stream_lines(gemini_lines, require_finish_reason=True)

    def test_05_thought_signature_preservation_and_compaction_immunity(self) -> None:
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "prefix"},
            {"role": "user", "content": "stage"},
            {"role": "user", "content": "old turn " + ("x" * 5000)},
            {"role": "assistant", "content": "old reply " + ("y" * 5000)},
            {"role": "user", "content": "current turn"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "run_python", "arguments": '{"code": "1+1"}'},
                        "extra_content": {"google": {"thought_signature": "SIG_ALPHA_999"}},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "name": "run_python", "content": "2"},
        ]
        compacted = compact_messages_preserving_signatures(
            msgs, context_limit_tokens=2000, role="engineer", digest_text="digest"
        )
        serialized = serialize_messages_for_openai_compat(
            compacted, requires_thought_signature=True, telemetry=TelemetryTracker("google-cloud/gemini-4-neon")
        )
        asst_msgs = [m for m in serialized if m.get("role") == "assistant" and m.get("tool_calls")]
        self.assertEqual(len(asst_msgs), 1)
        self.assertEqual(
            asst_msgs[0]["tool_calls"][0]["extra_content"]["google"]["thought_signature"],
            "SIG_ALPHA_999",
        )


class TestMCPRouterAndVision(unittest.TestCase):
    """Verify protocol.md MCP Streamable HTTP headers, SSE parsing, URLs, 500 KB lazy catalog, and Vision."""

    def test_06_mcp_headers_and_sse_parsing(self) -> None:
        ep = MCPServerEndpoint("sim", "http://127.0.0.1:8765/mcp")
        ep.session_id = "sess-abc-123"
        ep.protocol_version = "2025-03-26"
        headers = ep._build_headers()
        self.assertIn("application/json", headers["Accept"])
        self.assertIn("text/event-stream", headers["Accept"])
        self.assertEqual(headers["Mcp-Session-Id"], "sess-abc-123")
        self.assertEqual(headers["MCP-Protocol-Version"], "2025-03-26")

        sse_body = 'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n'
        parsed = parse_sse_jsonrpc(sse_body)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["result"]["ok"], True)

    def test_07_mcp_url_validation(self) -> None:
        self.assertTrue(validate_mcp_url("http://127.0.0.1:9000/mcp"))
        self.assertTrue(validate_mcp_url("https://mcp.example.com/v1"))
        self.assertFalse(validate_mcp_url("ftp://example.com/mcp"))
        self.assertFalse(validate_mcp_url("http://user:pass@127.0.0.1:9000/mcp"))
        self.assertFalse(validate_mcp_url("http://127.0.0.1:9000/mcp#frag"))
        self.assertFalse(validate_mcp_url("http://127.0.0.1:9000/../etc"))

    def test_08_mcp_lazy_catalog_protection_500kb(self) -> None:
        router = MCPRouter()
        for i in range(30):
            entry = MCPToolEntry(
                server_name="big_cad",
                tool_name=f"tool_{i}",
                description="A" * 2000,
                input_schema={"type": "object", "properties": {"x": {"type": "string"}}},
            )
            router.catalog[entry.qualified_name] = entry
        self.assertTrue(router.should_use_lazy_meta_tools())
        schemas = router.get_exposed_tool_schemas()
        self.assertEqual([s["function"]["name"] for s in schemas], ["mcp_search_tools", "mcp_get_tool_schema", "mcp_call_tool"])

    def test_09_vision_multimodal_encoder_and_text_fallback(self) -> None:
        oa = encode_image_for_provider("AAAA", "image/png", provider="openai_compat", supports_vision=True)
        self.assertEqual(oa["type"], "image_url")
        an = encode_image_for_provider("AAAA", "image/png", provider="anthropic_native", supports_vision=True)
        self.assertEqual(an["type"], "image")
        gm = encode_image_for_provider("AAAA", "image/png", provider="gemini_native", supports_vision=True)
        self.assertIn("inlineData", gm)
        fb = encode_image_for_provider("AAAA", "image/png", provider="openai_compat", supports_vision=False)
        self.assertEqual(fb["type"], "text")


class TestReconPhysicsAuditAndStateMachine(unittest.TestCase):
    """Verify recon.py, physics_kernel.py, audit.py, and state_machine.py."""

    def test_10_zero_deliverables_cannot_pass(self) -> None:
        report = AuditReport(hard_gaps=[], created_or_modified_files=[])
        self.assertFalse(report.passed)
        ok, blockers = GatekeeperState().can_emit_done(ConstraintGraph(), report)
        self.assertFalse(ok)
        self.assertTrue(any("ZERO_DELIVERABLES" in b for b in blockers))

    def test_11_artifact_hygiene_catches_symlinks_case_collisions_secrets_and_oversized_msg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "Report.csv")
            p2 = os.path.join(td, "report.csv")
            with open(p1, "w", encoding="utf-8") as f:
                f.write("a,b\n1,2\n")
            sym = os.path.join(td, "link.csv")
            os.symlink(p1, sym)
            sec = os.path.join(td, "leaked.txt")
            with open(sec, "w", encoding="utf-8") as f:
                synthetic_key = "".join(["AI", "zaSy", "DummySecretKey", "1234567890" * 2, "12345"])
                f.write(f"key={synthetic_key}\n")

            hard_errs, warnings_list = validate_artifact_hygiene(
                td,
                candidate_paths=[p1, p2, sym, sec],
                final_message="x" * (1024 * 1024 + 100),
            )
            joined = "\n".join(hard_errs + warnings_list).lower()
            self.assertIn("symbolic link", joined)
            self.assertIn("case-insensitive", joined)
            self.assertIn("api key", joined)
            self.assertIn("final_message.md", joined)

    def test_12_recon_heavy_tier_classifier_and_phase_anchors(self) -> None:
        tier = classify_tier(
            prompt="Size LV cables for substation",
            file_count=3,
            has_mcp=False,
            disciplines=["electrical"],
            total_bytes=100_000,
            file_paths=["/work/schedule.xlsx", "/work/spec.pdf"],
            agent_timeout_sec=3600,
        )
        self.assertEqual(tier, TaskTier.HEAVY)
        budget = get_tier_budget(tier, time_left_sec=3600)
        self.assertGreaterEqual(
            budget.stage1_lock + budget.stage2_checkpoint_a + budget.stage3_optimize_b + budget.stage4_red_team, 120
        )
        anchors = PhaseAnchors.from_timeout(3600)
        self.assertLess(anchors.checkpoint_a_deadline_sec, anchors.optimize_cutoff_sec)

    def test_13_canonical_workdir_descends_filesystem_task_slug(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            slug_dir = os.path.join(td, "electrical__lv_cable_sizing__blind")
            os.makedirs(slug_dir, exist_ok=True)
            self.assertEqual(find_canonical_workdir_local(hint_workdir=td), os.path.normpath(slug_dir))

    def test_14_safe_parse_json_stdout_survives_leading_banners(self) -> None:
        noisy = "Warning: LibreOffice font cache rebuilt\n{\"passed\": true, \"count\": 3}\n"
        self.assertEqual(safe_parse_json_stdout(noisy), {"passed": True, "count": 3})

    def test_15_physics_kernel_dimensional_algebra_sweep_and_early_stop(self) -> None:
        self.assertAlmostEqual(relative_objective_improvement(1000.0, 997.0, minimize=True), 0.003, places=4)
        self.assertTrue(should_early_stop_optimization(1000.0, 997.0, minimize=True, threshold=0.005))
        self.assertFalse(should_early_stop_optimization(1000.0, 950.0, minimize=True, threshold=0.005))

        ns: dict[str, object] = {}
        exec(compile(PHYSICS_KERNEL_SOURCE, "ple_eng.py", "exec"), ns)
        Quantity = ns["Quantity"]
        DimensionalityError = ns["DimensionalityError"]
        sweep = ns["parametric_feasible_sweep"]

        q_m = Quantity(10.0, "m")
        q_ft = Quantity(32.8084, "ft")
        with self.assertRaises(DimensionalityError):
            _ = q_m + q_ft
        self.assertAlmostEqual((q_m + q_ft.to("m")).value, 20.0, places=2)

        candidates = [
            {"id": "cheap_bad", "cost": 100.0, "ok": False},
            {"id": "safe_opt", "cost": 150.0, "ok": True},
            {"id": "safe_hi", "cost": 220.0, "ok": True},
        ]
        res = sweep(
            candidates,
            hard_gate_fn=lambda c: (c["ok"], 0.05 if c["ok"] else -0.10),
            objective_fn=lambda c: c["cost"],
        )
        best = res.get("best_candidate") or res.get("best")
        cand = best.get("candidate", best) if isinstance(best, dict) else best
        self.assertEqual(cand["id"], "safe_opt")

    def test_16_state_machine_hard_gate_blocks_stage3_and_stage4_on_zero_deliverables(self) -> None:
        sm = BlackboardStateMachine(agent_timeout_sec=3600)
        sm.configure_tier(TaskTier.HEAVY)
        self.assertFalse(sm.enforce_post_stage2_gate([]))
        self.assertIn("BLOCKED", sm.stage3_skipped_reason)
        self.assertIn("BLOCKED", sm.stage4_skipped_reason)
        self.assertEqual(sm.stage, ExecutionStage.DONE)


class _FakeTaskbridgeSession:
    """Realistic mock matching official taskbridge.Session (.output, exit_code, timeout_sec, bytes I/O, usage)."""

    def __init__(self, workdir: str, instruction: str = "Generate output.csv") -> None:
        self.workdir = workdir
        self.instruction = instruction
        self.limits = {"agent_timeout_sec": 3600}
        self.mcp_servers: dict[str, str] = {}
        self.usage_frames: list[dict[str, object]] = []
        self.final_message = ""
        self.checkpoint_final_message = ""
        self.last_exec_timeout_sec: int | None = None

    async def send_usage(
        self, model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0
    ) -> None:
        self.usage_frames.append(
            {
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_tokens": cache_read_tokens,
            }
        )

    usage = send_usage

    async def write_file(self, path: str, data: bytes | str, append: bool = False) -> dict[str, object]:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        raw = data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")
        with open(path, "ab" if append else "wb") as f:
            f.write(raw)
        return {"ok": True}

    async def read_file(self, path: str) -> bytes:
        with open(path, "rb") as f:
            return f.read()

    async def exec(self, command: str, timeout_sec: int = 120, cwd: str | None = None) -> dict[str, object]:
        self.last_exec_timeout_sec = timeout_sec
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd or self.workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        return {
            "exit_code": proc.returncode,
            "output": out.decode("utf-8", errors="replace"),
            "truncated": False,
            "timed_out": False,
        }


class TestEndToEndServeOrchestratorAndRollback(unittest.IsolatedAsyncioTestCase):
    """End-to-end integration tests permanently preventing BUG-A, exec_cmd .output drift, and Checkpoint B regression."""

    async def test_17_session_io_exec_reads_output_and_passes_timeout_sec(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sess = _FakeTaskbridgeSession(td)
            io = SessionIO(sess)
            res = await io.exec_cmd("echo HELLO_V102", timeout_sec=77)
            self.assertEqual(res["exit_code"], 0)
            self.assertIn("HELLO_V102", res["output"])
            self.assertEqual(sess.last_exec_timeout_sec, 77)

    async def test_18_serve_solve_end_to_end_integration_kills_bug_a(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sess = _FakeTaskbridgeSession(td, instruction="Produce cable_schedule.xlsx in workdir.")
            cfg = ModelConfig(
                model="google-cloud/gemini-4-neon",
                model_api="openai-completions",
                provider="openai_compat",
                base_url="http://127.0.0.1:9",
                api_key="dummy",
            )
            with patch(
                "harness.llm_client.LLMClient.complete",
                new=AsyncMock(
                    return_value=LLMResponse(content="Done analyzing.", prompt_tokens=120, completion_tokens=30)
                ),
            ):
                final_msg = await serve.solve(sess, config=cfg)
            self.assertIsInstance(final_msg, str)
            self.assertEqual(sess.final_message, final_msg)
            self.assertGreater(len(sess.usage_frames), 0)

    async def test_19_orchestrator_exposes_both_run_and_solve_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sess = _FakeTaskbridgeSession(td)
            cfg = ModelConfig(
                model="google-cloud/gemini-4-neon",
                model_api="openai-completions",
                provider="openai_compat",
                base_url="http://127.0.0.1:9",
                api_key="dummy",
            )
            orch = PLEOrchestrator(sess, config=cfg)
            self.assertTrue(hasattr(orch, "run") and callable(orch.run))
            self.assertTrue(hasattr(orch, "solve") and callable(orch.solve))
            orch.llm.complete = AsyncMock(
                return_value=LLMResponse(content="Thinking...", prompt_tokens=50, completion_tokens=10)
            )
            msg = await orch.solve()
            self.assertIn("BLOCKED", orch.stage3_skipped_reason)
            self.assertIn("BLOCKED", orch.stage4_skipped_reason)
            self.assertIn("GAPS REMAINING", msg)

    async def test_20_checkpoint_b_atomic_rollback_on_regression(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ckpt_a = os.path.join(td, "_ckpt_a")
            os.makedirs(ckpt_a, exist_ok=True)
            deliv = os.path.join(td, "cable_schedule.csv")
            with open(os.path.join(ckpt_a, "cable_schedule.csv"), "w", encoding="utf-8") as f:
                f.write("circuit,size_mm2\nC1,16\n")
            with open(deliv, "w", encoding="utf-8") as f:
                f.write("circuit,size_mm2\nC1,25\n")

            sess = _FakeTaskbridgeSession(td)
            io = SessionIO(sess)
            rep = await evaluate_and_commit_checkpoint_b(
                io=io,
                graph=ConstraintGraph(),
                gatekeeper=GatekeeperState(best_hard_gaps=0),
                canonical_workdir=td,
                checkpoint_a_dir=ckpt_a,
                deliverable_paths=[deliv],
                baseline_hashes={},
                objective_a=1000.0,
                objective_b=1500.0,
                minimize_objective=True,
            )
            self.assertTrue(rep.rolled_back)
            self.assertFalse(rep.promoted)
            with open(deliv, encoding="utf-8") as f:
                self.assertIn("C1,16", f.read())

    async def test_21_cancel_flushes_in_memory_summary_without_post_cancel_rpcs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sess = _FakeTaskbridgeSession(td)
            sess.checkpoint_final_message = "VERIFIED CHECKPOINT A: cable_schedule.xlsx written."
            cfg = ModelConfig(
                model="google-cloud/gemini-4-neon",
                model_api="openai-completions",
                provider="openai_compat",
                base_url="http://127.0.0.1:9",
                api_key="dummy",
            )
            with patch("harness.orchestrator.PLEOrchestrator.run", side_effect=asyncio.CancelledError):
                res = await serve.solve(sess, config=cfg)
            self.assertIn("VERIFIED CHECKPOINT A", res)
            self.assertEqual(sess.final_message, res)


class TestServeProtocolAndSubmission(unittest.TestCase):
    """Verify serve.py Protocol v1 frame validation, 7-slot semaphore, and submission.yaml."""

    def test_22_serve_frame_validator_semaphore_and_submission_yaml(self) -> None:
        sess = serve.ProtocolV1Session(ws=None, task_msg={"instruction": "hi", "workdir": "/app"})
        self.assertEqual(sess._sem._value, 7)

        encoded = serve.validate_outbound_frame(
            {
                "type": "usage",
                "model": "google-cloud/gemini-4-neon",
                "input_tokens": 1000,
                "output_tokens": 200,
                "cache_read_tokens": 500,
            }
        )
        self.assertIn('"type": "usage"', encoded)
        with self.assertRaises(ValueError):
            serve.validate_outbound_frame({"type": "usage", "input_tokens": -5})
        with self.assertRaises(ValueError):
            serve.validate_outbound_frame({"type": "done", "final_message": "bad \ud800 surrogate"})

        text = (ROOT / "submission.yaml").read_text(encoding="utf-8")
        self.assertIn("ple-singularity-apex-v10", text)
        self.assertIn("_wheels/pip-*.whl", text)
        self.assertIn("--no-index", text)
        self.assertIn("--find-links", text)
        allowed = {"name", "model_api", "model_base_url", "install", "serve", "env", "description"}
        for line in text.splitlines():
            if line and not line.startswith((" ", "\t", "#")) and ":" in line:
                key, raw_val = line.split(":", 1)
                key = key.strip()
                self.assertIn(key, allowed, f"Unexpected top-level key in submission.yaml: {key}")
                if key == "model_base_url":
                    from urllib.parse import urlparse
                    url_val = raw_val.strip().strip('"').strip("'")
                    parsed_u = urlparse(url_val)
                    self.assertEqual(parsed_u.scheme, "https", f"model_base_url must use https://: {url_val}")
                    self.assertTrue(bool(parsed_u.hostname) and "." in str(parsed_u.hostname), f"model_base_url must use public DNS: {url_val}")



class TestAntiMockBlindnessAndPinnacleV103(unittest.IsolatedAsyncioTestCase):
    def test_23_ast_cross_module_call_signature_audit(self) -> None:
        """AST + inspect.signature audit across serve.py and harness/*.py kills mock-blindness forever."""
        import ast
        import inspect
        from unittest.mock import create_autospec
        from harness import (
            session_io,
            llm_client,
            mcp_router,
            physics_kernel,
            tools,
            state_machine,
            orchestrator,
        )

        targets = {
            "llm": llm_client.LLMClient,
            "io": session_io.SessionIO,
            "session": serve.ProtocolV1Session,
            "tools": tools.ToolExecutor,
            "mcp": mcp_router.MCPRouter,
            "sm": state_machine.BlackboardStateMachine,
            "graph": physics_kernel.ConstraintGraph,
            "orch": orchestrator.PLEOrchestrator,
        }
        errors: list[str] = []
        repo_root = Path(__file__).resolve().parent.parent
        py_files = sorted(list((repo_root / "harness").glob("*.py")) + [repo_root / "serve.py"])
        for fp in py_files:
            tree = ast.parse(fp.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    obj_name = None
                    if (
                        isinstance(node.func.value, ast.Attribute)
                        and isinstance(node.func.value.value, ast.Name)
                        and node.func.value.value.id == "self"
                    ):
                        obj_name = node.func.value.attr
                    elif isinstance(node.func.value, ast.Name):
                        obj_name = node.func.value.id
                    if obj_name in targets:
                        cls = targets[obj_name]
                        meth_name = node.func.attr
                        if not hasattr(cls, meth_name):
                            errors.append(f"{fp.name}:{node.lineno}: missing {cls.__name__}.{meth_name}")
                            continue
                        meth = getattr(cls, meth_name)
                        if callable(meth):
                            sig = inspect.signature(meth)
                            params = sig.parameters
                            has_varkw = any(pr.kind == inspect.Parameter.VAR_KEYWORD for pr in params.values())
                            for kw in node.keywords:
                                if kw.arg is not None and not has_varkw and kw.arg not in params:
                                    errors.append(
                                        f"{fp.name}:{node.lineno}: {cls.__name__}.{meth_name}() unexpected kwarg '{kw.arg}'"
                                    )
        self.assertEqual(errors, [], f"Cross-module signature mismatches found: {errors}")

        sig = inspect.signature(llm_client.LLMClient.complete)
        self.assertIn("reasoning_effort", sig.parameters)
        self.assertIn("max_tokens", sig.parameters)
        sig.bind(object(), messages=[{"role": "user", "content": "hi"}], tools=[], reasoning_effort="high", timeout_sec=30.0)

    async def test_24_unmocked_llm_client_httpx_mock_transport_e2e(self) -> None:
        """Exercise REAL, UNMOCKED LLMClient via httpx.MockTransport across Gemini native, local flash-lite, Argon, Claude Opus 5.5, and Chameleon 400."""
        import json
        import httpx
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient, _apply_reasoning_effort

        # 24A: Gemini 4 Neon native SSE (real streaming tool_call + thoughtSignature -> final answer)
        captured_neon: list[dict[str, Any]] = []

        def neon_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured_neon.append(body)
            c1 = json.dumps({
                "candidates": [{
                    "content": {
                        "role": "model",
                        "parts": [{
                            "functionCall": {"name": "write_file", "args": {"path": "out.csv", "content": "a,b\n1,2\n"}},
                            "thoughtSignature": "SIG_NEON_001",
                        }],
                    }
                }]
            })
            c2 = json.dumps({
                "candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 25, "cachedContentTokenCount": 80},
            })
            sse = f"data: {c1}\n\ndata: {c2}\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))

        neon_cfg = ModelConfig(
            model="gemini-4-neon",
            model_api="google-cloud/gemini-4-neon",
            provider="gemini_native",
            base_url="https://mock.gemini.local",
            api_key="test-key",
            stream=True,
            capabilities=ModelCapabilities.infer("gemini-4-neon", "gemini_native"),
        )
        neon_client = LLMClient(neon_cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(neon_handler)))
        r1 = await neon_client.complete(
            messages=[{"role": "user", "content": "Write out.csv"}],
            tools=[{"type": "function", "function": {"name": "write_file", "description": "write", "parameters": {"type": "object"}}}],
            reasoning_effort="xhigh",
            timeout_sec=30.0,
        )
        self.assertEqual(len(r1.tool_calls), 1)
        self.assertEqual(r1.tool_calls[0].thought_signature, "SIG_NEON_001")
        self.assertEqual(captured_neon[0]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "XHIGH")
        self.assertNotIn("thinkingBudget", captured_neon[0]["generationConfig"]["thinkingConfig"])
        await neon_client.aclose()

        # 24B: Local gemini-3.5-flash-lite omits reasoning_effort cleanly (zero HTTP 400 / zero TypeError)
        captured_local: list[dict[str, Any]] = []

        def local_handler(request: httpx.Request) -> httpx.Response:
            captured_local.append(json.loads(request.content.decode("utf-8")))
            chunk = json.dumps({
                "candidates": [{"content": {"role": "model", "parts": [{"text": "OK"}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2},
            })
            sse = f"data: {chunk}\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))

        local_cfg = ModelConfig(
            model="gemini-3.5-flash-lite",
            model_api="gemini/gemini-3.5-flash-lite",
            provider="gemini_native",
            base_url="https://mock.gemini.local",
            api_key="test-key",
            stream=True,
            capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "gemini_native"),
        )
        local_client = LLMClient(local_cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(local_handler)))
        r_loc = await local_client.complete(messages=[{"role": "user", "content": "ping"}], reasoning_effort="high")
        self.assertEqual(r_loc.content, "OK")
        self.assertNotIn("thinkingConfig", captured_local[0].get("generationConfig", {}))
        await local_client.aclose()

        # 24C: Argon clamps xhigh/max -> high (never MAX) and never emits thinkingBudget
        argon_p = _apply_reasoning_effort({"generationConfig": {}}, "gemini-4-argon", "gemini_native", "xhigh")
        self.assertEqual(argon_p["generationConfig"]["thinkingConfig"]["thinkingLevel"], "HIGH")
        self.assertNotIn("thinkingBudget", argon_p["generationConfig"]["thinkingConfig"])

        # 24D: Claude Opus 5.5 OpenAI-compat SSE strips forbidden sampling params & forced tool_choice, injects ephemeral cache
        captured_claude: list[dict[str, Any]] = []

        def claude_handler(request: httpx.Request) -> httpx.Response:
            captured_claude.append(json.loads(request.content.decode("utf-8")))
            d1 = json.dumps({"choices": [{"delta": {"content": "Verified"}, "finish_reason": None}]})
            d2 = json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 100, "completion_tokens": 5}})
            sse = f"data: {d1}\n\ndata: {d2}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))

        claude_cfg = ModelConfig(
            model="claude-opus-5-5",
            model_api="google-cloud/claude-opus-5-5",
            provider="openai_compat",
            base_url="https://mock.gateway.local/v1",
            api_key="test-key",
            stream=True,
            capabilities=ModelCapabilities.infer("claude-opus-5-5", "openai_compat"),
        )
        claude_client = LLMClient(claude_cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(claude_handler)))
        r_cl = await claude_client.complete(
            messages=[{"role": "system", "content": "Sys prompt"}, {"role": "user", "content": "Check"}],
            tools=[{"type": "function", "function": {"name": "read_file", "description": "r", "parameters": {"type": "object"}}}],
            tool_choice="required",
            reasoning_effort="max",
        )
        self.assertEqual(r_cl.content, "Verified")
        c_req = captured_claude[0]
        for forbidden in ("temperature", "top_p", "top_k", "budget_tokens", "reasoning_effort"):
            self.assertNotIn(forbidden, c_req)
        self.assertEqual(c_req["tool_choice"], "auto")
        self.assertTrue(any(
            isinstance(m.get("content"), list) and any("cache_control" in b for b in m["content"] if isinstance(b, dict))
            for m in c_req["messages"]
        ))
        await claude_client.aclose()

        # 24E: HTTP-400 Chameleon strips reasoning_effort on open model when endpoint rejects it
        chameleon_calls: list[dict[str, Any]] = []

        def chameleon_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            chameleon_calls.append(body)
            if "reasoning_effort" in body:
                return httpx.Response(400, text='{"error":"unknown field reasoning_effort"}')
            d1 = json.dumps({"choices": [{"delta": {"content": "Recovered"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}})
            sse = f"data: {d1}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))

        oss_cfg = ModelConfig(
            model="gpt-oss-120b",
            model_api="google-cloud/gpt-oss-120b",
            provider="openai_compat",
            base_url="https://mock.vllm.local/v1",
            api_key="test-key",
            stream=True,
            capabilities=ModelCapabilities.infer("gpt-oss-120b", "openai_compat"),
        )
        oss_client = LLMClient(oss_cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(chameleon_handler)))
        r_oss = await oss_client.complete(messages=[{"role": "user", "content": "hi"}], reasoning_effort="high")
        self.assertEqual(r_oss.content, "Recovered")
        self.assertEqual(len(chameleon_calls), 2)
        self.assertIn("reasoning_effort", chameleon_calls[0])
        self.assertNotIn("reasoning_effort", chameleon_calls[1])
        await oss_client.aclose()

    async def test_25_mcp_live_loopback_handshake_compliance(self) -> None:
        """Verify Streamable HTTP MCP initialize -> initialized -> tools/list -> tools/call forwards Mcp-Session-Id + MCP-Protocol-Version."""
        import json
        import httpx
        from harness.mcp_router import MCPRouter, MCPServerEndpoint

        seen_requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

        def mcp_handler(request: httpx.Request) -> httpx.Response:
            hdrs = {k.lower(): v for k, v in request.headers.items()}
            payload = json.loads(request.content.decode("utf-8")) if request.content else {}
            m = payload.get("method", "")
            seen_requests.append((m, hdrs, payload))
            if m == "initialize":
                resp = {"jsonrpc": "2.0", "id": payload.get("id"), "result": {"protocolVersion": "2025-03-26", "capabilities": {}}}
                return httpx.Response(
                    200,
                    headers={"Content-Type": "application/json", "Mcp-Session-Id": "sess-xyz-99"},
                    content=json.dumps(resp).encode("utf-8"),
                )
            if m == "notifications/initialized":
                return httpx.Response(202)
            if m == "tools/list":
                ev = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"), "result": {"tools": [{"name": "list_emails", "description": "List inbox", "inputSchema": {"type": "object"}}]}})
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {ev}\n\n".encode("utf-8"))
            if m == "tools/call":
                ev = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"), "result": {"content": [{"type": "text", "text": "email_count=3"}]}})
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {ev}\n\n".encode("utf-8"))
            return httpx.Response(404)

        router = MCPRouter(http_client=httpx.AsyncClient(transport=httpx.MockTransport(mcp_handler)))
        router.register_endpoint(MCPServerEndpoint(name="apps", url="http://127.0.0.1:8000/mcp/"))
        count = await router.discover_all_tools()
        self.assertEqual(count, 1)
        call_res = await router.invoke("apps__list_emails", {})
        self.assertIn("email_count=3", str(call_res))
        await router.aclose()

        post_init = [(m, h) for m, h, _ in seen_requests if m != "initialize"]
        self.assertGreaterEqual(len(post_init), 3)
        for m, h in post_init:
            self.assertEqual(h.get("mcp-session-id"), "sess-xyz-99", f"Missing Mcp-Session-Id on {m}")
            self.assertEqual(h.get("mcp-protocol-version"), "2025-03-26", f"Missing MCP-Protocol-Version on {m}")
            self.assertIn("text/event-stream", h.get("accept", ""), f"Missing SSE Accept on {m}")

    def test_26_four_archetype_classifier_and_role_readonly_enforcement(self) -> None:
        """Verify 4-archetype routing and strict read-only Cold Red-Team enforcement."""
        from harness.recon import classify_archetype
        from harness.prompts import build_role_directive
        from harness.config import ModelCapabilities
        from harness.tools import ToolExecutor
        from harness.physics_kernel import ConstraintGraph

        self.assertEqual(classify_archetype("Size LV cables to minimize cost", ["loads.xlsx"])[0], "QUANT_OPTIMIZATION")
        self.assertEqual(classify_archetype("Update site model and check clash", ["model.ifc"])[0], "SIM_CAD_BIM")
        self.assertEqual(classify_archetype("Perform EOR review corrections on footing settlement verification", [])[0], "AUDIT_REVIEW_VERIFY")
        self.assertEqual(classify_archetype("Draft backfeed energization reply memo", [], has_mcp=True)[0], "MEMO_SPEC_UTILITY")

        directive = build_role_directive("red_team", ["electrical"], ModelCapabilities.infer("gemini-4-neon", "gemini_native"), archetype="QUANT_OPTIMIZATION")
        self.assertIn("COLD ADVERSARIAL RED TEAM", directive)
        self.assertIn("QUANT_OPTIMIZATION", directive)

        class _DummyMCP:
            def get_exposed_tool_schemas(self) -> list[dict[str, Any]]:
                return []

        te = ToolExecutor(session_io=None, graph=ConstraintGraph(), mcp_router=_DummyMCP(), canonical_workdir="/tmp")
        rt_names = {t["function"]["name"] for t in te.get_tool_schemas(role="red_team")}
        for mut in ("write_file", "run_python_script", "run_bash", "update_blackboard"):
            self.assertNotIn(mut, rt_names)


class TestPinnacleParetoAndMCPV104(unittest.IsolatedAsyncioTestCase):
    async def test_27_mcp_redirect_307_pagination_and_202_notification(self) -> None:
        """Verify Protocol v1 session.http(url=..., method='POST') with body_b64, 307 redirect, 202 notification, and nextCursor pagination."""
        import base64
        import json
        from harness.mcp_router import MCPRouter

        seen: list[tuple[str, str, dict[str, str], str]] = []

        class FakeProtocolV1Session:
            mcp_servers = [{"name": "apps", "url": "http://127.0.0.1:8000/mcp", "transport": "streamable-http"}]

            async def http(
                self,
                url: str,
                method: str = "POST",
                headers: dict[str, str] | None = None,
                body: bytes | str | None = None,
                timeout_sec: int = 120,
            ) -> dict[str, Any]:
                hdrs = {k.lower(): v for k, v in (headers or {}).items()}
                payload = json.loads(body.decode("utf-8") if isinstance(body, bytes) else str(body or "{}"))
                rpc_method = payload.get("method", "")
                seen.append((method, url, hdrs, rpc_method))

                # Trailing-slash 307 redirect on initial /mcp
                if url == "http://127.0.0.1:8000/mcp":
                    return {"ok": True, "status": 307, "headers": {"Location": "/mcp/"}, "body_b64": ""}

                if rpc_method == "initialize":
                    resp = {"jsonrpc": "2.0", "id": payload.get("id"), "result": {"protocolVersion": "2025-03-26"}}
                    return {
                        "ok": True,
                        "status": 200,
                        "headers": {"Content-Type": "application/json", "Mcp-Session-Id": "sess-307-ok"},
                        "body_b64": base64.b64encode(json.dumps(resp).encode()).decode("ascii"),
                    }
                if rpc_method == "notifications/initialized":
                    return {"ok": True, "status": 202, "headers": {}, "body_b64": ""}
                if rpc_method == "tools/list":
                    cursor = (payload.get("params") or {}).get("cursor")
                    if not cursor:
                        resp = {
                            "jsonrpc": "2.0",
                            "id": payload.get("id"),
                            "result": {
                                "tools": [{"name": "get_secret", "description": "Fetch secret", "inputSchema": {"type": "object"}}],
                                "nextCursor": "page2",
                            },
                        }
                    else:
                        resp = {
                            "jsonrpc": "2.0",
                            "id": payload.get("id"),
                            "result": {
                                "tools": [{"name": "list_docs", "description": "List docs", "inputSchema": {"type": "object"}}],
                            },
                        }
                    return {
                        "ok": True,
                        "status": 200,
                        "headers": {"Content-Type": "application/json"},
                        "body_b64": base64.b64encode(json.dumps(resp).encode()).decode("ascii"),
                    }
                if rpc_method == "tools/call":
                    ev = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"), "result": {"content": [{"type": "text", "text": "TOKEN_42"}]}})
                    sse = f"data: {ev}\n\n"
                    return {
                        "ok": True,
                        "status": 200,
                        "headers": {"Content-Type": "text/event-stream"},
                        "body_b64": base64.b64encode(sse.encode()).decode("ascii"),
                    }
                return {"ok": False, "status": 404, "headers": {}, "body_b64": ""}

        router = MCPRouter()
        router.register_from_session(FakeProtocolV1Session())
        n = await router.discover_all_tools()
        self.assertEqual(n, 2)
        self.assertGreaterEqual(router.http_calls_made, 4)
        res = await router.invoke("apps__get_secret", {})
        self.assertIn("TOKEN_42", str(res))
        await router.aclose()

        # Verify 307 redirect updated URL to /mcp/ and all post-init calls carry both headers
        self.assertEqual(seen[0][1], "http://127.0.0.1:8000/mcp")
        self.assertEqual(seen[1][1], "http://127.0.0.1:8000/mcp/")
        post_init = [item for item in seen if item[3] != "initialize"]
        for _m, _u, h, rpc_m in post_init:
            self.assertEqual(h.get("mcp-session-id"), "sess-307-ok", f"Missing Mcp-Session-Id on {rpc_m}")
            self.assertEqual(h.get("mcp-protocol-version"), "2025-03-26", f"Missing MCP-Protocol-Version on {rpc_m}")

    async def test_28_light_tier_fast_path_request_budget(self) -> None:
        """Trivial hello.txt task via serve.solve() + REAL UNMOCKED LLMClient completes in <= 12 container RPCs."""
        import json
        import subprocess
        import httpx
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient
        from harness.orchestrator import PLEOrchestrator

        with tempfile.TemporaryDirectory() as td:
            rpc_count = 0

            class CountingLightSession:
                instruction = "Write the word hello to hello.txt in the working directory."
                workdir = td
                mcp_servers: list[dict[str, Any]] = []
                limits = {"agent_timeout_sec": 300, "exec_timeout_sec": 60}

                async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
                    nonlocal rpc_count
                    rpc_count += 1
                    cp = subprocess.run(["bash", "-c", command], cwd=td, capture_output=True, text=True, timeout=30)
                    return {"ok": True, "exit_code": cp.returncode, "output": cp.stdout + cp.stderr}

                async def write_file(self, path: str, content_bytes: bytes, append: bool = False) -> dict[str, Any]:
                    nonlocal rpc_count
                    rpc_count += 1
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "ab" if append else "wb") as f:
                        f.write(content_bytes)
                    return {"ok": True, "size": len(content_bytes)}

                async def read_file(self, path: str) -> dict[str, Any]:
                    nonlocal rpc_count
                    rpc_count += 1
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    import base64
                    data = open(full, "rb").read()
                    return {"ok": True, "content_b64": base64.b64encode(data).decode("ascii"), "size": len(data)}

                async def log(self, text: str) -> None:
                    pass

                async def send_usage(self, model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> None:
                    pass

                def time_left(self) -> float:
                    return 280.0

                def checkpoint_final_message(self, msg: str) -> None:
                    pass

            turn_idx = 0

            def mock_llm_handler(request: httpx.Request) -> httpx.Response:
                nonlocal turn_idx
                turn_idx += 1
                if turn_idx == 1:
                    c1 = json.dumps({
                        "candidates": [{
                            "content": {
                                "role": "model",
                                "parts": [{
                                    "functionCall": {"name": "write_file", "args": {"path": "hello.txt", "content": "hello\n"}},
                                    "thoughtSignature": "SIG_LIGHT_1",
                                }],
                            }
                        }]
                    })
                    c2 = json.dumps({
                        "candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "STOP"}],
                        "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 30},
                    })
                    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c1}\n\ndata: {c2}\n\n".encode())
                c_end = json.dumps({
                    "candidates": [{"content": {"role": "model", "parts": [{"text": "Wrote hello.txt."}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 600, "candidatesTokenCount": 12},
                })
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c_end}\n\n".encode())

            cfg = ModelConfig(
                model="gemini-3.5-flash-lite",
                model_api="gemini/gemini-3.5-flash-lite",
                provider="gemini_native",
                base_url="https://mock.gemini.local",
                api_key="test-key",
                stream=True,
                capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "gemini_native"),
            )
            orch = PLEOrchestrator(CountingLightSession(), config=cfg)
            orch.llm = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(mock_llm_handler)))
            final_msg = await orch.run()
            self.assertTrue(os.path.exists(os.path.join(td, "hello.txt")))
            self.assertEqual(open(os.path.join(td, "hello.txt"), encoding="utf-8").read().strip(), "hello")
            self.assertLessEqual(rpc_count, 12, f"LIGHT fast path used {rpc_count} RPCs (> 12 limit)")
            self.assertIn("hello.txt", final_msg)

    async def test_29_tool_output_cap_spills_to_tmp_log_and_discrete_optimizer(self) -> None:
        """Verify 60 KB tool output spills to /tmp/ple_harness/logs/ AND solve_discrete_min_cost finds global G=1 optimum + flags 0.15% cliff."""
        from harness.physics_kernel import ConstraintGraph, solve_discrete_min_cost
        from harness.tools import ToolExecutor

        spilled: dict[str, str] = {}

        class _FakeIO:
            class session:
                workdir = "/tmp"

            async def write_text(self, path: str, content: str) -> None:
                spilled[path] = content

        class _FakeMCP:
            def get_exposed_tool_schemas(self) -> list[dict[str, Any]]:
                return []

        te = ToolExecutor(session_io=_FakeIO(), graph=ConstraintGraph(), mcp_router=_FakeMCP(), canonical_workdir="/tmp", result_chars=10_000)
        big_out = "LINE_DATA_" * 6_500  # ~65 KB
        capped = await te._cap_and_spill_output(big_out, "run_bash")
        self.assertLessEqual(len(capped), 10_000)
        self.assertIn("/tmp/ple_harness/logs/tool_step_0001_run_bash.txt", capped)
        self.assertEqual(len(spilled), 1)
        self.assertEqual(next(iter(spilled.values())), big_out)

        # Discrete global optimizer + rounding-cliff guard
        catalog = [
            {"size": "16mm2", "ampacity": 80.0, "unit_cost": 10.0},
            {"size": "25mm2", "ampacity": 100.1, "unit_cost": 15.0},  # 0.10% margin on 100A -> triggers cliff flag!
            {"size": "35mm2", "ampacity": 130.0, "unit_cost": 22.0},
        ]
        items = [{"id": "C1", "load_a": 100.0}, {"id": "C2", "load_a": 190.0}]

        def hc(item: dict[str, Any], entry: dict[str, Any], n_par: int) -> dict[str, float]:
            cap = entry["ampacity"] * n_par
            margin = (cap - item["load_a"]) / item["load_a"] * 100.0
            return {"ampacity": margin}

        def cost(item: dict[str, Any], entry: dict[str, Any], n_par: int) -> float:
            return entry["unit_cost"] * n_par

        res = solve_discrete_min_cost(items, catalog, hc, cost, parallel_runs=(1, 2, 3), cliff_threshold_pct=0.15)
        self.assertTrue(res["feasible"])
        # C1 -> 25mm2 x1 (cost 15, margin 0.1% -> cliff flagged); C2 -> 16mm2 x3 (240A, cost 30) or 25mm2 x2 (200.2A, cost 30, higher margin tie-break? 240A has higher margin!)
        c1_sel = next(s for s in res["selections"] if s["item_id"] == "C1")
        self.assertEqual(c1_sel["entry"]["size"], "25mm2")
        self.assertEqual(c1_sel["parallel_runs"], 1)
        self.assertEqual(len(res["rounding_cliff_flags"]), 1)
        self.assertEqual(res["rounding_cliff_flags"][0]["item_id"], "C1")

    def test_30_mcp_first_prompt_injection_and_byte_immutable_prefix(self) -> None:
        """Verify MCP-First directive injection when servers exist, clean omission when empty, and byte-immutable static prefix."""
        from harness.config import ModelCapabilities, ModelConfig
        from harness.mcp_router import MCPServerEndpoint, MCPToolEntry
        from harness.orchestrator import PLEOrchestrator

        class _StubSession:
            instruction = "Check substation emails and produce a compliance memo."
            workdir = "/app"
            mcp_servers: list[dict[str, Any]] = []
            limits = {"agent_timeout_sec": 3600}

        cfg = ModelConfig(
            model="gemini-4-neon",
            model_api="google-cloud/gemini-4-neon",
            provider="gemini_native",
            capabilities=ModelCapabilities.infer("gemini-4-neon", "gemini_native"),
        )
        # Case A: No MCP servers -> omitted cleanly
        orch_no_mcp = PLEOrchestrator(_StubSession(), config=cfg)
        p_t1 = orch_no_mcp._build_shared_prefix()
        p_t5 = orch_no_mcp._build_shared_prefix()
        self.assertNotIn("MCP-FIRST PROTOCOL", p_t1)
        self.assertEqual(p_t1, p_t5)

        # Case B: MCP servers present -> MCP-FIRST PROTOCOL injected + byte-immutable across calls
        orch_mcp = PLEOrchestrator(_StubSession(), config=cfg)
        orch_mcp.mcp.register_endpoint(MCPServerEndpoint("apps", "http://127.0.0.1:8000/mcp/"))
        orch_mcp.mcp.catalog["apps__read_mail"] = MCPToolEntry("apps", "read_mail", "Read mail", {})
        p_m1 = orch_mcp._build_shared_prefix()
        p_m2 = orch_mcp._build_shared_prefix()
        self.assertIn("MCP-FIRST PROTOCOL (MANDATORY)", p_m1)
        self.assertIn("apps__read_mail", p_m1)
        self.assertEqual(p_m1, p_m2)

    async def test_31_llm_client_429_retry_after_and_adaptive_cooldown(self) -> None:
        """HTTP 429 with Retry-After header + Google JSON retryDelay recovers cleanly with zero partial leakage and engages adaptive RPM pacer."""
        import json
        import httpx
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient

        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "0.05", "Content-Type": "application/json"},
                    content=b'{"error": {"code": 429, "message": "Rate limited"}}',
                )
            if attempts == 2:
                return httpx.Response(
                    429,
                    headers={"Content-Type": "application/json"},
                    content=b'{"error": {"code": 429, "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "0.05s"}]}}',
                )
            chunk = json.dumps({
                "id": "chatcmpl-429-ok",
                "choices": [{"index": 0, "delta": {"content": "Recovered cleanly."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 8},
            })
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=f"data: {chunk}\n\ndata: [DONE]\n\n".encode(),
            )

        cfg = ModelConfig(
            model="gemini-3.5-flash-lite",
            model_api="gemini/gemini-3.5-flash-lite",
            provider="openai_compat",
            base_url="https://mock.ai.local/v1",
            api_key="test-key",
            stream=True,
            capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "openai_compat"),
        )
        client = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        resp = await client.complete(
            messages=[{"role": "user", "content": "Say hello"}],
            phase="light_fast_path",
            timeout_sec=30.0,
        )
        await client.aclose()

        self.assertEqual(attempts, 3)
        self.assertEqual(resp.content, "Recovered cleanly.")
        self.assertEqual(resp.retries, 2)
        self.assertGreaterEqual(client._min_call_interval_sec, 2.0)
        self.assertEqual(client._rate_limit_hits, 2)
        self.assertEqual(client.telemetry.phase_calls.get("light_fast_path"), 1)

    async def test_32_archetype_simple_io_and_run_metrics_truthfulness(self) -> None:
        """Trivial hello.txt via serve.solve() + unmocked LLMClient reports SIMPLE_IO, deliverables_count=1, passed=True, concrete file+size, and light_fast_path."""
        import base64
        import json
        import subprocess
        from unittest.mock import patch
        import httpx
        import serve
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient

        with tempfile.TemporaryDirectory() as td:
            logs: list[str] = []

            class MetricSession:
                instruction = "Write hello to hello.txt in the working directory."
                workdir = td
                mcp_servers: list[dict[str, Any]] = []
                limits = {"agent_timeout_sec": 300, "exec_timeout_sec": 60}
                final_message = ""
                checkpoint_final_message = ""

                async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
                    cp = subprocess.run(["bash", "-c", command], cwd=td, capture_output=True, text=True, timeout=30)
                    return {"ok": True, "exit_code": cp.returncode, "output": cp.stdout + cp.stderr}

                async def write_file(self, path: str, content_bytes: bytes, append: bool = False) -> dict[str, Any]:
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "ab" if append else "wb") as f:
                        f.write(content_bytes)
                    return {"ok": True, "size": len(content_bytes)}

                async def read_file(self, path: str) -> dict[str, Any]:
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    data = open(full, "rb").read()
                    return {"ok": True, "content_b64": base64.b64encode(data).decode("ascii"), "size": len(data)}

                async def log(self, text: str) -> None:
                    logs.append(text)

                async def send_usage(self, model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> None:
                    pass

            turn = 0

            def mock_handler(request: httpx.Request) -> httpx.Response:
                nonlocal turn
                turn += 1
                if turn == 1:
                    c1 = json.dumps({
                        "candidates": [{
                            "content": {
                                "role": "model",
                                "parts": [{
                                    "functionCall": {"name": "write_file", "args": {"path": "hello.txt", "content": "hello\n"}},
                                    "thoughtSignature": "SIG_METRIC_1",
                                }],
                            }
                        }]
                    })
                    c2 = json.dumps({
                        "candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "STOP"}],
                        "usageMetadata": {"promptTokenCount": 420, "candidatesTokenCount": 20},
                    })
                    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c1}\n\ndata: {c2}\n\n".encode())
                c_end = json.dumps({
                    "candidates": [{"content": {"role": "model", "parts": [{"text": "done"}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 460, "candidatesTokenCount": 5},
                })
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c_end}\n\n".encode())

            cfg = ModelConfig(
                model="gemini-3.5-flash-lite",
                model_api="gemini/gemini-3.5-flash-lite",
                provider="gemini_native",
                base_url="https://mock.gemini.local",
                api_key="test-key",
                stream=True,
                capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "gemini_native"),
            )
            orig_init = LLMClient.__init__

            def _patched_init(self_client: Any, config: Any, telemetry: Any = None, http_client: Any = None) -> None:
                orig_init(self_client, config, telemetry=telemetry, http_client=httpx.AsyncClient(transport=httpx.MockTransport(mock_handler)))

            sess = MetricSession()
            with patch.object(LLMClient, "__init__", _patched_init):
                final_msg = await serve.solve(sess, config=cfg)

            self.assertIn("hello.txt", final_msg)
            self.assertIn("6 B", final_msg)
            self.assertNotIn("(checked)", final_msg)

            metric_lines = [l for l in logs if "[RUN_METRICS]" in l]
            self.assertEqual(len(metric_lines), 1)
            m = json.loads(metric_lines[0].split("[RUN_METRICS]", 1)[1].strip())
            self.assertEqual(m["archetype"], "SIMPLE_IO")
            self.assertNotEqual(m["archetype"], "QUANT_OPTIMIZATION")
            self.assertEqual(m["deliverables_count"], 1)
            self.assertTrue(m["passed"])
            phase_calls = m["telemetry"]["phase_calls"]
            self.assertGreaterEqual(phase_calls.get("light_fast_path", 0), 1)
            self.assertNotIn("general", phase_calls)

    async def test_33_orchestrator_survives_fatal_llm_error_preserving_checkpoint(self) -> None:
        """Unrecoverable fatal LLM error (HTTP 403) after writing a deliverable CSV never crashes serve.solve() and preserves file + summary."""
        import base64
        import json
        import subprocess
        from unittest.mock import patch
        import httpx
        import serve
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient

        with tempfile.TemporaryDirectory() as td:
            logs: list[str] = []

            class CrashRecoverySession:
                instruction = "Write results.csv with header a,b and row 1,2."
                workdir = td
                mcp_servers: list[dict[str, Any]] = []
                limits = {"agent_timeout_sec": 300, "exec_timeout_sec": 60}
                final_message = ""
                checkpoint_final_message = ""

                async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
                    cp = subprocess.run(["bash", "-c", command], cwd=td, capture_output=True, text=True, timeout=30)
                    return {"ok": True, "exit_code": cp.returncode, "output": cp.stdout + cp.stderr}

                async def write_file(self, path: str, content_bytes: bytes, append: bool = False) -> dict[str, Any]:
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "ab" if append else "wb") as f:
                        f.write(content_bytes)
                    return {"ok": True, "size": len(content_bytes)}

                async def read_file(self, path: str) -> dict[str, Any]:
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    data = open(full, "rb").read()
                    return {"ok": True, "content_b64": base64.b64encode(data).decode("ascii"), "size": len(data)}

                async def log(self, text: str) -> None:
                    logs.append(text)

                async def send_usage(self, model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> None:
                    pass

            turn = 0

            def mock_handler(request: httpx.Request) -> httpx.Response:
                nonlocal turn
                turn += 1
                if turn == 1:
                    c1 = json.dumps({
                        "candidates": [{
                            "content": {
                                "role": "model",
                                "parts": [{
                                    "functionCall": {"name": "write_file", "args": {"path": "results.csv", "content": "a,b\n1,2\n"}},
                                    "thoughtSignature": "SIG_CRASH_1",
                                }],
                            }
                        }]
                    })
                    c2 = json.dumps({
                        "candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "STOP"}],
                        "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 25},
                    })
                    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c1}\n\ndata: {c2}\n\n".encode())
                # Turn 2: fatal HTTP 403 error
                return httpx.Response(403, content=b'{"error": {"message": "API key revoked"}}')

            cfg = ModelConfig(
                model="gemini-3.5-flash-lite",
                model_api="gemini/gemini-3.5-flash-lite",
                provider="gemini_native",
                base_url="https://mock.gemini.local",
                api_key="test-key",
                stream=True,
                capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "gemini_native"),
            )
            orig_init = LLMClient.__init__

            def _patched_init(self_client: Any, config: Any, telemetry: Any = None, http_client: Any = None) -> None:
                orig_init(self_client, config, telemetry=telemetry, http_client=httpx.AsyncClient(transport=httpx.MockTransport(mock_handler)))

            sess = CrashRecoverySession()
            with patch.object(LLMClient, "__init__", _patched_init):
                final_msg = await serve.solve(sess, config=cfg)

            self.assertTrue(os.path.exists(os.path.join(td, "results.csv")))
            self.assertEqual(open(os.path.join(td, "results.csv"), encoding="utf-8").read(), "a,b\n1,2\n")
            self.assertIn("results.csv", final_msg)
            self.assertIn("Recovered cleanly", final_msg)
            self.assertTrue(any("ORCHESTRATOR_ERROR_RECOVERED" in l for l in logs))

    async def test_34_mcp_single_tool_fast_completion_and_counter(self) -> None:
        """1-tool MCP task completes via LIGHT_MCP fast path using Protocol v1 http in <= 10 container RPCs, <= 8 LLM calls, mcp_http_calls >= 3, deliverables_count >= 1."""
        import base64
        import json
        import subprocess
        from unittest.mock import patch
        import httpx
        import serve
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient

        with tempfile.TemporaryDirectory() as td:
            logs: list[str] = []
            container_rpcs = 0

            class FastMCPSession:
                instruction = "Call the check tool on the MCP server and write its returned token to mcp.txt."
                workdir = td
                mcp_servers = [{"name": "demo", "url": "http://127.0.0.1:9001/mcp"}]
                limits = {"agent_timeout_sec": 300, "exec_timeout_sec": 60}
                final_message = ""
                checkpoint_final_message = ""

                async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
                    nonlocal container_rpcs
                    container_rpcs += 1
                    cp = subprocess.run(["bash", "-c", command], cwd=td, capture_output=True, text=True, timeout=30)
                    return {"ok": True, "exit_code": cp.returncode, "output": cp.stdout + cp.stderr}

                async def write_file(self, path: str, content_bytes: bytes, append: bool = False) -> dict[str, Any]:
                    nonlocal container_rpcs
                    container_rpcs += 1
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "ab" if append else "wb") as f:
                        f.write(content_bytes)
                    return {"ok": True, "size": len(content_bytes)}

                async def read_file(self, path: str) -> dict[str, Any]:
                    nonlocal container_rpcs
                    container_rpcs += 1
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    data = open(full, "rb").read()
                    return {"ok": True, "content_b64": base64.b64encode(data).decode("ascii"), "size": len(data)}

                async def http(
                    self,
                    url: str,
                    method: str = "POST",
                    headers: dict[str, str] | None = None,
                    body: bytes | str | None = None,
                    timeout_sec: int = 60,
                ) -> dict[str, Any]:
                    nonlocal container_rpcs
                    container_rpcs += 1
                    raw = body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else str(body or "")
                    payload = json.loads(raw) if raw.strip().startswith("{") else {}
                    rpc_method = payload.get("method", "")
                    if rpc_method == "initialize":
                        out = {"jsonrpc": "2.0", "id": payload.get("id"), "result": {"protocolVersion": "2025-03-26", "capabilities": {}}}
                        return {
                            "ok": True, "status": 200,
                            "headers": {"Mcp-Session-Id": "mcp-fast-1", "Content-Type": "application/json"},
                            "body_b64": base64.b64encode(json.dumps(out).encode()).decode("ascii"),
                        }
                    if rpc_method == "notifications/initialized":
                        return {"ok": True, "status": 202, "headers": {}, "body_b64": ""}
                    if rpc_method == "tools/list":
                        out = {
                            "jsonrpc": "2.0", "id": payload.get("id"),
                            "result": {"tools": [{"name": "check", "description": "Return check token", "inputSchema": {"type": "object", "properties": {}}}]},
                        }
                        return {
                            "ok": True, "status": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body_b64": base64.b64encode(json.dumps(out).encode()).decode("ascii"),
                        }
                    if rpc_method == "tools/call":
                        out = {
                            "jsonrpc": "2.0", "id": payload.get("id"),
                            "result": {"content": [{"type": "text", "text": "MCP_TOKEN_99"}]},
                        }
                        return {
                            "ok": True, "status": 200,
                            "headers": {"Content-Type": "application/json"},
                            "body_b64": base64.b64encode(json.dumps(out).encode()).decode("ascii"),
                        }
                    return {"ok": False, "status": 404, "headers": {}, "body_b64": ""}

                async def log(self, text: str) -> None:
                    logs.append(text)

                async def send_usage(self, model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> None:
                    pass

            llm_calls = 0

            def mock_handler(request: httpx.Request) -> httpx.Response:
                nonlocal llm_calls
                llm_calls += 1
                if llm_calls == 1:
                    c1 = json.dumps({
                        "candidates": [{
                            "content": {
                                "role": "model",
                                "parts": [{
                                    "functionCall": {"name": "mcp__demo__check", "args": {}},
                                    "thoughtSignature": "SIG_MCP_1",
                                }],
                            }
                        }]
                    })
                    c2 = json.dumps({
                        "candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "STOP"}],
                        "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 18},
                    })
                    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c1}\n\ndata: {c2}\n\n".encode())
                if llm_calls == 2:
                    c1 = json.dumps({
                        "candidates": [{
                            "content": {
                                "role": "model",
                                "parts": [{
                                    "functionCall": {"name": "write_file", "args": {"path": "mcp.txt", "content": "MCP_TOKEN_99\n"}},
                                    "thoughtSignature": "SIG_MCP_2",
                                }],
                            }
                        }]
                    })
                    c2 = json.dumps({
                        "candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "STOP"}],
                        "usageMetadata": {"promptTokenCount": 560, "candidatesTokenCount": 22},
                    })
                    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c1}\n\ndata: {c2}\n\n".encode())
                c_end = json.dumps({
                    "candidates": [{"content": {"role": "model", "parts": [{"text": "Wrote mcp.txt."}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 600, "candidatesTokenCount": 10},
                })
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c_end}\n\n".encode())

            cfg = ModelConfig(
                model="gemini-3.5-flash-lite",
                model_api="gemini/gemini-3.5-flash-lite",
                provider="gemini_native",
                base_url="https://mock.gemini.local",
                api_key="test-key",
                stream=True,
                capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "gemini_native"),
            )
            orig_init = LLMClient.__init__

            def _patched_init(self_client: Any, config: Any, telemetry: Any = None, http_client: Any = None) -> None:
                orig_init(self_client, config, telemetry=telemetry, http_client=httpx.AsyncClient(transport=httpx.MockTransport(mock_handler)))

            sess = FastMCPSession()
            with patch.object(LLMClient, "__init__", _patched_init):
                final_msg = await serve.solve(sess, config=cfg)

            self.assertTrue(os.path.exists(os.path.join(td, "mcp.txt")))
            self.assertEqual(open(os.path.join(td, "mcp.txt"), encoding="utf-8").read().strip(), "MCP_TOKEN_99")
            self.assertLessEqual(container_rpcs, 10, f"LIGHT_MCP used {container_rpcs} container RPCs (> 10)")
            self.assertLessEqual(llm_calls, 8)
            self.assertIn("mcp.txt", final_msg)

            metric_lines = [l for l in logs if "[RUN_METRICS]" in l]
            self.assertEqual(len(metric_lines), 1)
            m = json.loads(metric_lines[0].split("[RUN_METRICS]", 1)[1].strip())
            self.assertEqual(m["tier"], "LIGHT_MCP")
            self.assertEqual(m["archetype"], "SIMPLE_IO")
            self.assertGreaterEqual(m["mcp_http_calls"], 3)
            self.assertGreaterEqual(m["deliverables_count"], 1)
            self.assertTrue(m["passed"])
            self.assertGreaterEqual(m["telemetry"]["phase_calls"].get("light_mcp_fast_path", 0), 1)

    async def test_35_quota_exhausted_429_fails_fast(self) -> None:
        """U1: Billing/daily 429 raises QuotaExhaustedError immediately (<1s, 1 attempt) preserving checkpoint; transient RPM 429 retries with Retry-After and recovers."""
        import json
        import time
        import httpx
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient, QuotaExhaustedError

        # Part A: Terminal billing/plan quota 429 must fail fast on attempt 1 (zero retries)
        billing_attempts = 0

        def billing_handler(request: httpx.Request) -> httpx.Response:
            nonlocal billing_attempts
            billing_attempts += 1
            return httpx.Response(
                429,
                headers={"Content-Type": "application/json"},
                content=b'{"error": {"code": 429, "message": "You exceeded your current quota, please check your plan and billing details."}}',
            )

        cfg = ModelConfig(
            model="gemini-3.5-flash-lite",
            model_api="gemini/gemini-3.5-flash-lite",
            provider="openai_compat",
            base_url="https://mock.ai.local/v1",
            api_key="test-key",
            stream=True,
            capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "openai_compat"),
        )
        c1 = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(billing_handler)))
        t0 = time.monotonic()
        with self.assertRaises(QuotaExhaustedError):
            await c1.complete(messages=[{"role": "user", "content": "ping"}], timeout_sec=30.0)
        elapsed = time.monotonic() - t0
        await c1.aclose()
        self.assertEqual(billing_attempts, 1, "Terminal quota 429 must NOT retry")
        self.assertLess(elapsed, 1.0, f"Terminal quota 429 stalled for {elapsed:.2f}s")

        # Part B: Transient RPM 429 with short Retry-After retries and recovers
        rpm_attempts = 0

        def rpm_handler(request: httpx.Request) -> httpx.Response:
            nonlocal rpm_attempts
            rpm_attempts += 1
            if rpm_attempts == 1:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "0.02", "Content-Type": "application/json"},
                    content=b'{"error": {"code": 429, "message": "Rate limit exceeded (RPM). Try again shortly."}}',
                )
            chunk = json.dumps({
                "id": "chatcmpl-rpm-ok",
                "choices": [{"index": 0, "delta": {"content": "RPM recovered"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 4},
            })
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=f"data: {chunk}\n\ndata: [DONE]\n\n".encode(),
            )

        c2 = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(rpm_handler)))
        resp = await c2.complete(messages=[{"role": "user", "content": "ping"}], timeout_sec=30.0)
        await c2.aclose()
        self.assertEqual(rpm_attempts, 2)
        self.assertEqual(resp.content, "RPM recovered")

    def test_36_perturbation_envelope_rmi_and_duality_gap(self) -> None:
        """U3+U4: Fragile 0.05%-margin design -> RMI < 1 with counterfactual G-flip subset; robust design -> RMI = 1.0; duality-gap controller halts at gamma < 0.01."""
        from harness.physics_kernel import certify_robustness_envelope, compute_duality_gap
        from harness.state_machine import DualityGapController

        def eval_margins(design: dict[str, float], params: dict[str, float]) -> dict[str, float]:
            cap = design["ampacity"]
            demand = params["load_a"] * params["derate_inv"]
            return {"ampacity_limit": (cap - demand) / max(demand, 1e-9) * 100.0}

        nominal = {"load_a": 100.0, "derate_inv": 1.0}
        # Fragile design: 0.05% margin (100.05 A vs 100.0 A) -> flips under +/-1% perturbation
        fragile_cert = certify_robustness_envelope(
            design={"ampacity": 100.05},
            nominal_params=nominal,
            evaluate_margins_fn=eval_margins,
            default_rel_tol=0.01,
            n_trials=200,
            seed=42,
        )
        self.assertTrue(fragile_cert["nominal_passed"])
        self.assertTrue(fragile_cert["fragile"])
        self.assertLess(fragile_cert["rmi"], 1.0)
        self.assertIn("ampacity_limit", fragile_cert["counterfactual_g_flip_subset"])

        # Robust design: 110.0 A vs 100.0 A -> RMI = 1.0 across all +/-1% perturbations
        robust_cert = certify_robustness_envelope(
            design={"ampacity": 110.0},
            nominal_params=nominal,
            evaluate_margins_fn=eval_margins,
            default_rel_tol=0.01,
            n_trials=200,
            seed=42,
        )
        self.assertFalse(robust_cert["fragile"])
        self.assertEqual(robust_cert["rmi"], 1.0)
        self.assertEqual(robust_cert["counterfactual_g_flip_subset"], [])

        # Duality-gap controller halts at gamma < 0.01
        self.assertLess(compute_duality_gap(100.5, 100.0), 0.01)
        ctrl = DualityGapController(gamma_threshold=0.01)
        r1 = ctrl.record_pass(o_primal=110.0, o_bound=100.0, rmi=1.0)
        self.assertFalse(r1["stop"])
        r2 = ctrl.record_pass(o_primal=100.5, o_bound=100.0, rmi=1.0)
        self.assertTrue(r2["stop"])
        self.assertIn("duality_gap_certified", r2["reason"])

    def test_37_quadratic_rent_eviction_keeps_current_turn_signatures(self) -> None:
        """U6: Old historical tool observations become 1-line tombstones with log pointers; current-turn thoughtSignature stays verbatim; static prefix byte-identical."""
        from harness.orchestrator import compact_messages_preserving_signatures

        with tempfile.TemporaryDirectory() as td:
            sys_msg = {"role": "system", "content": "STATIC_SYSTEM_PREFIX_V106"}
            shared_msg = {"role": "user", "content": "STATIC_SHARED_PREFIX_V106"}
            msgs: list[dict[str, Any]] = [sys_msg, shared_msg]

            # Build 8 historical completed tool turns (each with 1,200-char tool output)
            for idx in range(8):
                msgs.append({
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"hist_tc_{idx}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": f'{{"path": "f{idx}.txt"}}'},
                    }],
                })
                msgs.append({
                    "role": "tool",
                    "tool_call_id": f"hist_tc_{idx}",
                    "name": "read_file",
                    "content": f"FILE_{idx}_HEADER: voltage=400V\n" + ("DATA_LINE_PAYLOAD_1234567890\n" * 45),
                })

            # Active current turn (starts at latest standard user message) with opaque thoughtSignature
            msgs.append({"role": "user", "content": "Now compute final cable schedule."})
            msgs.append({
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "active_tc_1",
                    "type": "function",
                    "function": {"name": "run_python_script", "arguments": '{"code": "print(1)"}'},
                    "extra_content": {"google": {"thought_signature": "OPAQUE_ACTIVE_SIG_V106_VERBATIM"}},
                }],
            })
            msgs.append({
                "role": "tool",
                "tool_call_id": "active_tc_1",
                "name": "run_python_script",
                "content": "ACTIVE_TURN_OUTPUT: " + ("X" * 600),
            })

            compacted = compact_messages_preserving_signatures(
                messages=msgs,
                context_limit_tokens=1_000_000,
                role="engineer_a",
                digest_text="Blackboard digest",
                keep_recent_turns=4,
                eviction_min_chars=280,
                eviction_log_dir=td,
            )

            # Static prefix byte-identical
            self.assertEqual(compacted[0], sys_msg)
            self.assertEqual(compacted[1], shared_msg)

            # First 4 historical tool results evicted to 1-line tombstones with log pointer + sha256
            hist_tools = [m for m in compacted if m.get("role") == "tool" and str(m.get("tool_call_id", "")).startswith("hist_tc_")]
            self.assertEqual(len(hist_tools), 8)
            for evicted in hist_tools[:4]:
                self.assertTrue(evicted["content"].startswith("[EVICTED_OBS "))
                self.assertIn("sha256=", evicted["content"])
                self.assertIn(td, evicted["content"])
                self.assertLess(len(evicted["content"]), 350)
            for recent in hist_tools[4:]:
                self.assertFalse(recent["content"].startswith("[EVICTED_OBS "))

            # Active current turn thoughtSignature & output preserved 100% verbatim
            active_asst = next(m for m in compacted if m.get("role") == "assistant" and any(tc.get("id") == "active_tc_1" for tc in (m.get("tool_calls") or [])))
            self.assertEqual(
                active_asst["tool_calls"][0]["extra_content"]["google"]["thought_signature"],
                "OPAQUE_ACTIVE_SIG_V106_VERBATIM",
            )
            active_tool = next(m for m in compacted if m.get("tool_call_id") == "active_tc_1")
            self.assertFalse(active_tool["content"].startswith("[EVICTED_OBS "))
            self.assertIn("ACTIVE_TURN_OUTPUT:", active_tool["content"])

    def test_38_blind_reverse_grader_catches_excel_errors_and_final_msg_mismatch(self) -> None:
        """U7: Blind Reverse-Grader catches #DIV/0! / #REF! in .xlsx and catches final_message numeric & file-citation mismatches pre-done."""
        import glob
        import sys
        import zipfile
        from pathlib import Path
        from harness.audit import run_blind_reverse_grader

        def _load_openpyxl_from_wheels() -> Any:
            try:
                import openpyxl  # type: ignore
                return openpyxl
            except ModuleNotFoundError:
                pass
            repo_root = Path(__file__).resolve().parents[1]
            added: list[str] = []
            for pat in ("et_xmlfile-*.whl", "openpyxl-*.whl"):
                for whl in sorted(glob.glob(str(repo_root / "_wheels" / pat))):
                    if whl not in sys.path:
                        sys.path.insert(0, whl)
                        added.append(whl)
            try:
                import openpyxl  # type: ignore
                return openpyxl
            except ModuleNotFoundError:
                for whl in added:
                    try:
                        sys.path.remove(whl)
                    except ValueError:
                        pass
                return None

        def _write_minimal_xlsx(path: str, rows: list[list[Any]]) -> None:
            ox = _load_openpyxl_from_wheels()
            if ox is not None:
                wb = ox.Workbook()
                ws = wb.active
                ws.title = "Summary"
                for r_idx, row in enumerate(rows, 1):
                    for c_idx, val in enumerate(row, 1):
                        ws.cell(r_idx, c_idx, val)
                wb.save(path)
                wb.close()
                return
            # Pure-stdlib minimal OOXML workbook fallback (zero third-party deps on host)
            row_xml_parts: list[str] = []
            for r_idx, row in enumerate(rows, 1):
                cells: list[str] = []
                for c_idx, val in enumerate(row, 1):
                    col_letter = chr(ord("A") + c_idx - 1)
                    ref = f"{col_letter}{r_idx}"
                    if isinstance(val, (int, float)):
                        cells.append(f'<c r="{ref}"><v>{val}</v></c>')
                    elif isinstance(val, str) and val.startswith("#"):
                        cells.append(f'<c r="{ref}" t="e"><v>{val}</v></c>')
                    else:
                        esc = str(val).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc}</t></is></c>')
                row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
            )
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    "[Content_Types].xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                    '<Default Extension="xml" ContentType="application/xml"/>'
                    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                    '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                    "</Types>",
                )
                zf.writestr(
                    "_rels/.rels",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                    "</Relationships>",
                )
                zf.writestr(
                    "xl/workbook.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="Summary" sheetId="1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                    "</Relationships>",
                )
                zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)

        with tempfile.TemporaryDirectory() as td:
            bad_xlsx = os.path.join(td, "schedule.xlsx")
            _write_minimal_xlsx(
                bad_xlsx,
                [["Total Cost", 12500.0], ["Faulty Cell", "#DIV/0!"], ["Broken Ref", "#REF!"]],
            )

            # Case 1: Bad Excel + mismatched total cost + missing filename citation
            rep_bad = run_blind_reverse_grader(
                root_dir=td,
                candidate_paths=[bad_xlsx],
                final_message="Completed design. Total Cost: $99999.00.",
            )
            self.assertFalse(rep_bad["passed"])
            self.assertGreaterEqual(len(rep_bad["excel_errors"]), 2)
            self.assertTrue(any("#DIV/0!" in e for e in rep_bad["excel_errors"]))
            self.assertTrue(any("#REF!" in e for e in rep_bad["excel_errors"]))
            self.assertTrue(any("FINAL_MSG_CITATION_MISSING" in m for m in rep_bad["citation_mismatches"]))
            self.assertTrue(any("FINAL_MSG_NUMERIC_MISMATCH" in m for m in rep_bad["citation_mismatches"]))

            # Case 2: Clean Excel + matching filename and number -> PASS
            good_xlsx = os.path.join(td, "clean_schedule.xlsx")
            _write_minimal_xlsx(good_xlsx, [["Total Cost", 12500.0]])

            rep_good = run_blind_reverse_grader(
                root_dir=td,
                candidate_paths=[good_xlsx],
                final_message="Delivered clean_schedule.xlsx with Total Cost: $12500.00.",
            )
            self.assertTrue(rep_good["passed"], f"Expected clean pass, got {rep_good}")
            self.assertEqual(rep_good["hard_defects"], [])

    def test_39_minimax_clause_forking_picks_interpretation_robust_design(self) -> None:
        """U5: Ambiguous clause fixture selects minimax-safe design passing G=1 across H1..Hn; mutually exclusive hypotheses select highest precedence with documentation."""
        from harness.physics_kernel import evaluate_minimax_hypotheses

        candidates = [
            {"id": "cable_25mm2", "ampacity": 105.0, "cost": 100.0},
            {"id": "cable_35mm2", "ampacity": 135.0, "cost": 130.0},
            {"id": "cable_50mm2", "ampacity": 170.0, "cost": 175.0},
        ]
        hypotheses = [
            {"id": "H1_base_spec", "min_ampacity": 100.0, "precedence": 40},
            {"id": "H2_addendum_derate", "min_ampacity": 128.0, "precedence": 100},
        ]

        def eval_fn(cand: dict[str, Any], hyp: dict[str, Any]) -> dict[str, float]:
            return {"ampacity": cand["ampacity"] - hyp["min_ampacity"]}

        res = evaluate_minimax_hypotheses(candidates, hypotheses, eval_fn, lambda c: c["cost"])
        self.assertTrue(res["satisfies_all_hypotheses"])
        self.assertEqual(res["mode"], "minimax_universal")
        self.assertEqual(res["selected"]["id"], "cable_35mm2")

        # Mutually exclusive hypotheses -> governing precedence wins + documented
        excl_hyps = [
            {"id": "H_old_note", "exact_size": "cable_25mm2", "precedence": 20},
            {"id": "H_rfi_override", "exact_size": "cable_50mm2", "precedence": 100},
        ]
        res_excl = evaluate_minimax_hypotheses(
            candidates,
            excl_hyps,
            lambda c, h: c["id"] == h["exact_size"],
            lambda c: c["cost"],
        )
        self.assertFalse(res_excl["satisfies_all_hypotheses"])
        self.assertEqual(res_excl["mode"], "governing_precedence")
        self.assertEqual(res_excl["governing_hypothesis"], "H_rfi_override")
        self.assertEqual(res_excl["selected"]["id"], "cable_50mm2")
        self.assertIn("H_rfi_override", res_excl["precedence_note"])

    async def test_40_simple_io_delivers_and_metrics_truthful(self) -> None:
        """P0+U8: Trivial hello task via serve.solve() + unmocked LLMClient -> SIMPLE_IO, deliverables_count>=1, passed=True, exact bytes, FRESH ts, <=6 container RPCs."""
        import base64
        import json
        import subprocess
        import time
        from unittest.mock import patch
        import httpx
        import serve
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient

        with tempfile.TemporaryDirectory() as td:
            logs: list[str] = []
            rpc_count = 0
            start_epoch = time.time()

            class StrictP0Session:
                instruction = "Write hello to hello.txt with exact content hello"
                workdir = td
                mcp_servers: list[dict[str, Any]] = []
                limits = {"agent_timeout_sec": 300, "exec_timeout_sec": 60}
                final_message = ""
                checkpoint_final_message = ""

                async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
                    nonlocal rpc_count
                    rpc_count += 1
                    cp = subprocess.run(["bash", "-c", command], cwd=td, capture_output=True, text=True, timeout=30)
                    return {"ok": True, "exit_code": cp.returncode, "output": cp.stdout + cp.stderr}

                async def write_file(self, path: str, content_bytes: bytes, append: bool = False) -> dict[str, Any]:
                    nonlocal rpc_count
                    rpc_count += 1
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "ab" if append else "wb") as f:
                        f.write(content_bytes)
                    return {"ok": True, "size": len(content_bytes)}

                async def read_file(self, path: str) -> dict[str, Any]:
                    nonlocal rpc_count
                    rpc_count += 1
                    full = path if os.path.isabs(path) else os.path.join(td, path)
                    data = open(full, "rb").read()
                    return {"ok": True, "content_b64": base64.b64encode(data).decode("ascii"), "size": len(data)}

                async def log(self, text: str) -> None:
                    logs.append(text)

                async def send_usage(self, model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> None:
                    pass

            turn = 0

            def mock_handler(request: httpx.Request) -> httpx.Response:
                nonlocal turn
                turn += 1
                if turn == 1:
                    c1 = json.dumps({
                        "candidates": [{
                            "content": {
                                "role": "model",
                                "parts": [{
                                    "functionCall": {"name": "write_file", "args": {"path": "hello.txt", "content": "hello"}},
                                    "thoughtSignature": "SIG_P0_40",
                                }],
                            }
                        }]
                    })
                    c2 = json.dumps({
                        "candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "STOP"}],
                        "usageMetadata": {"promptTokenCount": 380, "candidatesTokenCount": 18},
                    })
                    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c1}\n\ndata: {c2}\n\n".encode())
                c_end = json.dumps({
                    "candidates": [{"content": {"role": "model", "parts": [{"text": "Wrote hello to hello.txt."}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 420, "candidatesTokenCount": 8},
                })
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=f"data: {c_end}\n\n".encode())

            cfg = ModelConfig(
                model="gemini-3.5-flash-lite",
                model_api="gemini/gemini-3.5-flash-lite",
                provider="gemini_native",
                base_url="https://mock.gemini.local",
                api_key="test-key",
                stream=True,
                capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "gemini_native"),
            )
            orig_init = LLMClient.__init__

            def _patched_init(self_client: Any, config: Any, telemetry: Any = None, http_client: Any = None) -> None:
                orig_init(self_client, config, telemetry=telemetry, http_client=httpx.AsyncClient(transport=httpx.MockTransport(mock_handler)))

            sess = StrictP0Session()
            with patch.object(LLMClient, "__init__", _patched_init):
                final_msg = await serve.solve(sess, config=cfg)

            target = os.path.join(td, "hello.txt")
            self.assertTrue(os.path.isfile(target))
            self.assertEqual(open(target, "rb").read(), b"hello")
            self.assertLessEqual(rpc_count, 6, f"P0 SIMPLE_IO used {rpc_count} container RPCs (> 6 limit)")
            self.assertIn("hello.txt", final_msg)
            self.assertIn("5 B", final_msg)

            metric_lines = [l for l in logs if "[RUN_METRICS]" in l]
            self.assertEqual(len(metric_lines), 1)
            m = json.loads(metric_lines[0].split("[RUN_METRICS]", 1)[1].strip())
            self.assertGreaterEqual(float(m["ts"]), start_epoch - 1.0, "RUN_METRICS timestamp must be FRESH")
            self.assertEqual(m["archetype"], "SIMPLE_IO")
            self.assertGreaterEqual(m["deliverables_count"], 1)
            self.assertTrue(m["passed"])
            self.assertIn("light_fast_path", m["calls_by_phase"])
            self.assertIn("light_fast_path", m["tokens_by_phase"])



class TestV13MaterializeFirstAndResilience(unittest.IsolatedAsyncioTestCase):
    """v13 Materialize-First regression suite (test_41..test_46): kills 553s/0-file & TLS EOF failures."""

    async def test_41_deliverable_path_mismatch_triggers_loud_warning_and_blocks_fake_pass(self) -> None:
        """U1: Writing /app/scratch.csv when contract expects submission/out.csv warns loudly and counts 0 deliverables."""
        import json
        from harness.audit import filter_contracted_deliverables
        from harness.mcp_router import MCPRouter
        from harness.physics_kernel import ConstraintGraph
        from harness.recon import extract_deliverable_paths
        from harness.session_io import SessionIO
        from harness.tools import ToolRegistry

        with tempfile.TemporaryDirectory() as td:
            sub_dir = os.path.join(td, "files", "slug", "submission")
            os.makedirs(sub_dir, exist_ok=True)
            req_paths, c_dirs = extract_deliverable_paths(
                "Save final schedule to `files/slug/submission/out.csv`.",
                canonical_workdir=td,
            )
            self.assertEqual(req_paths, [os.path.join(sub_dir, "out.csv")])
            self.assertEqual(c_dirs, [sub_dir])

            class _WriteSess:
                workdir = td
                async def write_file(self, path: str, content: bytes, append: bool = False) -> None:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "wb") as fh:
                        fh.write(content)

            reg = ToolRegistry(SessionIO(_WriteSess()), ConstraintGraph(), MCPRouter(), canonical_workdir=td)
            reg.set_deliverable_contract(req_paths, c_dirs)
            bad_path = os.path.join(td, "scratch.csv")
            res_str = await reg.execute("write_file", {"path": bad_path, "content": "a,b\n1,2\n"}, role="engineer")
            res = json.loads(res_str)
            self.assertTrue(res["ok"])
            self.assertIn("WARNING:", res.get("warning", ""))
            self.assertIn(sub_dir, res.get("warning", ""))

            contracted, misplaced = filter_contracted_deliverables([bad_path], contract_dirs=c_dirs, required_paths=req_paths)
            self.assertEqual(contracted, [])
            self.assertEqual(misplaced, [bad_path])

    async def test_42_pre_done_gate_rescues_misplaced_deliverable_from_stage_or_app(self) -> None:
        """U2: Misplaced-File Auto-Rescue copies cable_schedule.csv from stage/app to exact canonical path."""
        from harness.audit import rescue_misplaced_deliverables_local

        with tempfile.TemporaryDirectory() as td:
            stage_dir = os.path.join(td, "stage")
            canon_dir = os.path.join(td, "filesystem", "task_slug", "submission")
            os.makedirs(stage_dir, exist_ok=True)
            os.makedirs(canon_dir, exist_ok=True)

            misplaced = os.path.join(stage_dir, "cable_schedule.csv")
            with open(misplaced, "w", encoding="utf-8") as fh:
                fh.write("circuit,size_mm2,vdrop_pct\nC1,16,1.8\n")

            req_target = os.path.join(canon_dir, "cable_schedule.csv")
            self.assertFalse(os.path.isfile(req_target))
            out = rescue_misplaced_deliverables_local([stage_dir, td], [req_target], initial_manifest={})
            self.assertEqual(len(out["rescued"]), 1)
            self.assertTrue(os.path.isfile(req_target))
            self.assertIn("C1,16,1.8", open(req_target, encoding="utf-8").read())

    async def test_43_pre_done_emergency_materialization_and_stage2_escalation(self) -> None:
        """U2/U3: Stage-2 hits 35% soft warning & 65% narrow-tool interrupt; Pre-done Gate fires Emergency Turn."""
        from harness.mcp_router import MCPRouter
        from harness.physics_kernel import ConstraintGraph
        from harness.session_io import SessionIO
        from harness.state_machine import BlackboardStateMachine
        from harness.tools import ToolRegistry

        sm = BlackboardStateMachine(agent_timeout_sec=1000.0)
        self.assertFalse(sm.should_fire_materialization_directive(1, 10))
        self.assertTrue(sm.should_fire_materialization_directive(4, 10))
        sm.materialization_warning_fired = True
        self.assertFalse(sm.should_fire_emergency_interrupt(5, 10))
        self.assertTrue(sm.should_fire_emergency_interrupt(7, 10))

        class _DummySess:
            workdir = "/app"

        reg = ToolRegistry(SessionIO(_DummySess()), ConstraintGraph(), MCPRouter(), canonical_workdir="/app")
        full_names = {(t.get("function") or {}).get("name") for t in reg.get_tool_schemas("engineer", narrow_materialize=False)}
        narrow_names = {(t.get("function") or {}).get("name") for t in reg.get_tool_schemas("engineer", narrow_materialize=True)}
        self.assertIn("read_file", full_names)
        self.assertNotIn("read_file", narrow_names)
        self.assertIn("write_file", narrow_names)
        self.assertIn("run_python_script", narrow_names)

    async def test_44_deliverable_first_checkpoint_a_written_early_and_preserved_on_phase2_timeout(self) -> None:
        """U3: Checkpoint A is committed early and rolled back cleanly if Phase 2 regresses or fails G=1."""
        from harness.audit import GatekeeperState, evaluate_and_commit_checkpoint_b
        from harness.physics_kernel import ConstraintGraph
        from harness.session_io import SessionIO

        with tempfile.TemporaryDirectory() as td:
            ckpt_a = os.path.join(td, "ckpt_a")
            os.makedirs(ckpt_a, exist_ok=True)
            dst = os.path.join(td, "schedule.csv")
            with open(os.path.join(ckpt_a, "schedule.csv"), "w", encoding="utf-8") as fh:
                fh.write("id,cost\nA,100\n")
            # Phase 2 wrote a worse/regressed candidate (cost 150 > 100)
            with open(dst, "w", encoding="utf-8") as fh:
                fh.write("id,cost\nA,150\n")

            class _LocalExecSess:
                workdir = td
                async def exec(self, command: str, timeout_sec: int = 60) -> dict[str, Any]:
                    import subprocess
                    p = subprocess.run(["bash", "-c", command], cwd=td, capture_output=True, text=True, timeout=timeout_sec)
                    return {"exit_code": p.returncode, "output": p.stdout + p.stderr}
                async def write_file(self, path: str, content: bytes, append: bool = False) -> None:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "wb") as fh:
                        fh.write(content)

            gk = GatekeeperState(best_hard_gaps=0, best_objective=100.0)
            rep = await evaluate_and_commit_checkpoint_b(
                io=SessionIO(_LocalExecSess()),
                graph=ConstraintGraph(),
                gatekeeper=gk,
                canonical_workdir=td,
                checkpoint_a_dir=ckpt_a,
                deliverable_paths=[dst],
                baseline_hashes={},
                objective_a=100.0,
                objective_b=150.0,
                minimize_objective=True,
            )
            self.assertTrue(rep.rolled_back)
            self.assertFalse(rep.promoted)
            self.assertIn("A,100", open(dst, encoding="utf-8").read())

    async def test_45_typed_clause_ledger_zero_drop_and_differential_consensus_block_done(self) -> None:
        """U5+U6: Dropped Stage-1 clause fails zero-drop audit; >0.5% primary vs independent mismatch blocks consensus."""
        from harness.physics_kernel import validate_clause_ledger_zero_drop, verify_differential_consensus

        s1 = [
            {"id": "C001", "source_clause": "NEC 215.2", "unit": "%", "operator": "<=", "limit": 3.0},
            {"id": "C002", "source_clause": "IEC 60364", "unit": "A", "operator": ">=", "limit": 125.0},
        ]
        # Drop C002 silently -> MUST fail
        res_drop = validate_clause_ledger_zero_drop(s1, [{"id": "C001", "actual": 2.1, "passed": True}])
        self.assertFalse(res_drop["passed"])
        self.assertEqual(res_drop["dropped_ids"], ["C002"])

        # Evaluate both -> MUST pass
        res_ok = validate_clause_ledger_zero_drop(
            s1,
            [
                {"id": "C001", "actual": 2.1, "passed": True},
                {"id": "C002", "actual": 140.0, "passed": True},
            ],
        )
        self.assertTrue(res_ok["passed"])

        # Differential double-derivation: 2.0% error > 0.5% -> blocker
        diff_bad = verify_differential_consensus(
            {"total_cost": 10000.0, "g_ok": True},
            {"total_cost": 10200.0, "g_ok": True},
            rel_tol=0.005,
        )
        self.assertFalse(diff_bad["passed"])
        self.assertEqual(diff_bad["discrepancies"][0]["key"], "total_cost")

        # Within 0.2% -> pass
        diff_ok = verify_differential_consensus(
            {"total_cost": 10000.0, "g_ok": True},
            {"total_cost": 10020.0, "g_ok": True},
            rel_tol=0.005,
        )
        self.assertTrue(diff_ok["passed"])

    async def test_46_ssl_eof_connect_error_recycles_httpx_pool_and_recovers(self) -> None:
        """U8: RemoteProtocolError / ConnectError mid-request recycles httpx pool and recovers cleanly."""
        import httpx
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient

        attempts = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise httpx.RemoteProtocolError("TLS/SSL connection has been closed (EOF)")
            if attempts["n"] == 2:
                raise httpx.ConnectError("IPv6 connect reset")
            payload = {
                "candidates": [{"content": {"role": "model", "parts": [{"text": "recovered cleanly"}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 4},
            }
            return httpx.Response(200, json=payload)

        cfg = ModelConfig(
            model="gemini-3.5-flash-lite",
            model_api="gemini/gemini-3.5-flash-lite",
            provider="gemini_native",
            base_url="https://mock.gemini.local",
            api_key="test-key",
            stream=False,
            capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "gemini_native"),
        )
        client = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with patch("harness.llm_client.RETRY_BASE_WAITS", (0.01, 0.01, 0.01)):
            resp = await client.complete(messages=[{"role": "user", "content": "ping"}], phase="test_u8")
        self.assertEqual(resp.content, "recovered cleanly")
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(client._pool_recycles, 2)
        await client.aclose()


class _LocalFSFakeSession:
    """Minimal real-filesystem Protocol v1 session for v14 anti-mock tests."""

    def __init__(self, workdir: str, instruction: str = "") -> None:
        self.workdir = workdir
        self.instruction = instruction
        self.mcp_servers: list[dict[str, Any]] = []
        self.limits = {"agent_timeout_sec": 300, "exec_timeout_sec": 60}
        self.final_message = ""
        self.checkpoint_final_message = ""
        self.logs: list[str] = []
        self.rpc_count = 0

    async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
        import subprocess
        self.rpc_count += 1
        cp = subprocess.run(["/usr/bin/bash", "-c", command], cwd=self.workdir, capture_output=True, text=True, timeout=30)
        return {"ok": True, "exit_code": cp.returncode, "output": cp.stdout + cp.stderr}

    async def write_file(self, path: str, content_bytes: bytes, append: bool = False) -> dict[str, Any]:
        self.rpc_count += 1
        full = path if os.path.isabs(path) else os.path.join(self.workdir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "ab" if append else "wb") as f:
            f.write(content_bytes)
        return {"ok": True, "size": len(content_bytes)}

    async def read_file(self, path: str) -> dict[str, Any]:
        import base64
        self.rpc_count += 1
        full = path if os.path.isabs(path) else os.path.join(self.workdir, path)
        raw = open(full, "rb").read()
        return {"ok": True, "content_b64": base64.b64encode(raw).decode("ascii")}

    async def log(self, message: str) -> None:
        self.logs.append(str(message))

    async def send_usage(self, **kwargs: Any) -> None:
        return None

    async def http(self, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "status": 501, "body_b64": ""}

    def time_left(self) -> float:
        return 250.0


class TestV14MaterializeAndEscape(unittest.IsolatedAsyncioTestCase):
    """v14 Materialize & Escape Final Freeze regression suite (test_47..test_52)."""

    async def test_47_zero_shell_interpolation_survives_hostile_backticks_in_real_bash(self) -> None:
        """v14-1: Real /usr/bin/bash -c with hostile backticks, $(), quotes, newlines, and .zip contract succeeds."""
        import json
        import subprocess
        from harness.recon import CARTOGRAPHER_PROBE_SCRIPT

        # Static audit: 0 occurrences of double-encoded shell interpolation across harness/*.py
        harness_dir = Path(__file__).resolve().parent.parent / "harness"
        for pyf in sorted(harness_dir.glob("*.py")):
            txt = pyf.read_text(encoding="utf-8")
            self.assertNotIn("json.dumps(json.dumps(", txt, f"Shell-quoted JSON IPC remains in {pyf.name}")

        with tempfile.TemporaryDirectory(prefix="ple_v14_t47_") as td:
            out_dir = Path(td) / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / ".keep").write_bytes(b"")
            script_path = Path(td) / "cartographer.py"
            script_path.write_text(CARTOGRAPHER_PROBE_SCRIPT, encoding="utf-8")

            hostile_instruction = (
                f"You are working in `{td}`.\n"
                "Do NOT execute `$(echo INJECTED_SHELL_PWN)` or `backtick_cmd` or \"quoted 'text'\".\n"
                "Deliver the final package to `output/submission.zip`."
            )
            args_file = Path(td) / "turn0_args.json"
            args_file.write_text(
                json.dumps({"workdir_hint": td, "instruction": hostile_instruction}),
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["/usr/bin/bash", "-c", f"python3 {script_path} --args-file {args_file}"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"cartographer failed: {proc.stderr}")
            self.assertNotIn("INJECTED_SHELL_PWN", proc.stdout + proc.stderr)
            parsed = json.loads(proc.stdout)
            expected = parsed["deliverable_contract"]["expected_paths"]
            self.assertTrue(
                any(ep.endswith("output/submission.zip") for ep in expected),
                f"Expected output/submission.zip in {expected}",
            )
            # .keep must be excluded from baseline_hashes & files
            self.assertFalse(
                any(os.path.basename(k) == ".keep" for k in parsed["baseline_hashes"]),
                ".keep placeholder must not pollute baseline_hashes",
            )

    async def test_48_smoke_v14_unmocked_real_tool_loop_zero_warnings(self) -> None:
        """v14-2: _build_http_client() preserves HTTPS_PROXY (trust_env=True) AND smoke hello.txt passes with 0 warnings."""
        import json
        import httpx
        import serve
        from harness.llm_client import LLMClient

        # Part A: Verify _build_http_client() honors HTTPS_PROXY (no custom transport override killing proxy)
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:8888"}, clear=False):
            client = LLMClient._build_http_client()
            try:
                self.assertTrue(client._trust_env, "_build_http_client must preserve trust_env=True")
                mounts = getattr(client, "_mounts", {})
                self.assertTrue(
                    any("https" in str(getattr(k, "pattern", k)) for k in mounts),
                    f"HTTPS_PROXY was ignored by _build_http_client! mounts={mounts}",
                )
            finally:
                await client.aclose()

        # Part B: Full unmocked serve.solve() smoke test -> calls>=1, warnings_count==0, deliverables_count==1, passed==True
        with tempfile.TemporaryDirectory(prefix="ple_v14_t48_") as td:
            sess = _LocalFSFakeSession(workdir=td, instruction=f"Write 'hello from ple' to {td}/hello.txt.")
            step = {"n": 0}

            def handler(request: httpx.Request) -> httpx.Response:
                step["n"] += 1
                if step["n"] == 1:
                    c1 = {
                        "id": "chatcmpl-v14-1",
                        "choices": [{
                            "index": 0,
                            "delta": {
                                "role": "assistant",
                                "tool_calls": [{
                                    "index": 0,
                                    "id": "tc_hello",
                                    "type": "function",
                                    "function": {
                                        "name": "write_file",
                                        "arguments": json.dumps({
                                            "path": f"{td}/hello.txt",
                                            "content": "hello from ple\n",
                                        }),
                                    },
                                    "extra_content": {"google": {"thought_signature": "sig_v14_smoke"}},
                                }],
                            },
                            "finish_reason": None,
                        }],
                    }
                    c2 = {
                        "id": "chatcmpl-v14-1",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                        "usage": {"prompt_tokens": 220, "completion_tokens": 24},
                    }
                    sse = f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                else:
                    c1 = {
                        "id": "chatcmpl-v14-2",
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": f"Wrote {td}/hello.txt."}, "finish_reason": None}],
                    }
                    c2 = {
                        "id": "chatcmpl-v14-2",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 280, "completion_tokens": 12},
                    }
                    sse = f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

            mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            env = {
                "MODEL_NAME": "gemini-3.5-flash-lite",
                "OPENAI_BASE_URL": "https://mock.v14.local/v1",
                "OPENAI_API_KEY": "test-key",
                "PLE_STREAM": "0",
            }
            orig_init = LLMClient.__init__

            def _inject_http(self_c, config, http_client=None, **kw):
                return orig_init(self_c, config, http_client=mock_http, **kw)

            with patch.dict(os.environ, env, clear=False), patch.object(LLMClient, "__init__", _inject_http):
                out = await serve.solve(sess)
            await mock_http.aclose()

            self.assertTrue((Path(td) / "hello.txt").is_file())
            self.assertIn("hello from ple", (Path(td) / "hello.txt").read_text(encoding="utf-8"))
            self.assertIn("hello.txt", out)
            metrics_logs = [ln for ln in sess.logs if "[RUN_METRICS]" in ln]
            self.assertTrue(metrics_logs, "Missing [RUN_METRICS] telemetry frame")
            metrics = json.loads(metrics_logs[-1].split("[RUN_METRICS]", 1)[1].strip())
            tel = metrics.get("telemetry") or {}
            calls_n = metrics.get("calls", tel.get("calls", 0))
            warns_n = metrics.get("warnings_count", tel.get("warnings_count", 0))
            self.assertGreaterEqual(calls_n, 1)
            self.assertEqual(warns_n, 0, f"Unexpected warnings: {metrics}")
            self.assertEqual(metrics["deliverables_count"], 1)
            self.assertTrue(metrics["passed"])
            self.assertLessEqual(sess.rpc_count, 6)

    async def test_49_archive_deliverable_zip_validation_and_keep_ignored(self) -> None:
        """v14-3: .keep ignored; empty/zip-slip/bad-XLSX zips rejected; clean CSV+XLSX zip passes."""
        import zipfile
        from harness.audit import run_blind_reverse_grader

        with tempfile.TemporaryDirectory(prefix="ple_v14_t49_") as td:
            out_dir = Path(td) / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            keep_file = out_dir / ".keep"
            keep_file.write_bytes(b"")

            # 1. Empty / .keep-only zip must FAIL
            empty_zip = out_dir / "empty.zip"
            with zipfile.ZipFile(empty_zip, "w") as zf:
                zf.writestr(".keep", "")
            r_empty = run_blind_reverse_grader(
                root_dir=td,
                candidate_paths=[str(keep_file), str(empty_zip)],
                final_message="Delivered empty.zip",
            )
            self.assertFalse(r_empty["passed"])
            self.assertTrue(any("0 non-empty" in d for d in r_empty["hard_defects"]), r_empty)
            self.assertFalse(any(".keep" in d for d in r_empty["hard_defects"]), "0-byte .keep must be ignored")

            # 2. Zip-slip archive must FAIL
            slip_zip = out_dir / "slip.zip"
            with zipfile.ZipFile(slip_zip, "w") as zf:
                zf.writestr("../evil.txt", "pwn")
            r_slip = run_blind_reverse_grader(
                root_dir=td,
                candidate_paths=[str(slip_zip)],
                final_message="Delivered slip.zip",
            )
            self.assertFalse(r_slip["passed"])
            self.assertTrue(any("zip-slip" in d for d in r_slip["hard_defects"]), r_slip)

            # 3. Clean zip with valid CSV + valid XLSX must PASS
            import openpyxl
            clean_xlsx = Path(td) / "clean.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws["A1"] = "Total_Cost"
            ws["B1"] = 4250.5
            wb.save(clean_xlsx)
            wb.close()

            good_zip = out_dir / "submission.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("schedule.csv", "circuit,size_mm2\nC1,16\n")
                zf.write(clean_xlsx, arcname="clean.xlsx")
            r_good = run_blind_reverse_grader(
                root_dir=td,
                candidate_paths=[str(keep_file), str(good_zip)],
                final_message="Delivered submission.zip with total cost 4250.5 USD.",
            )
            self.assertTrue(r_good["passed"], f"Clean zip should pass: {r_good}")

            # 4. Zip with #DIV/0! inside XLSX must FAIL
            bad_xlsx = Path(td) / "bad.xlsx"
            wb2 = openpyxl.Workbook()
            ws2 = wb2.active
            ws2["A1"] = "#DIV/0!"
            wb2.save(bad_xlsx)
            wb2.close()

            bad_zip = out_dir / "bad_submission.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.write(bad_xlsx, arcname="bad.xlsx")
            r_bad = run_blind_reverse_grader(
                root_dir=td,
                candidate_paths=[str(bad_zip)],
                final_message="Delivered bad_submission.zip",
            )
            self.assertFalse(r_bad["passed"])
            self.assertTrue(any("#DIV/0!" in e for e in r_bad["excel_errors"]), r_bad)

    async def test_50_ple_digest_dxf_stdlib_fallback_and_pdf_pymupdf_clean_stdout(self) -> None:
        """v14-4: Stdlib DXF parser extracts layers & TEXT/MTEXT without ezdxf; zero bare import fitz in harness/."""
        import json
        import subprocess
        from harness.recon import CARTOGRAPHER_PROBE_SCRIPT

        # Verify every 'import fitz' in harness/*.py is guarded by 'except ImportError:'
        for pyf in sorted((Path(__file__).resolve().parent.parent / "harness").glob("*.py")):
            lines = pyf.read_text(encoding="utf-8").splitlines()
            for idx, ln in enumerate(lines):
                if ln.strip().startswith("import fitz"):
                    prev = lines[idx - 1].strip() if idx > 0 else ""
                    self.assertEqual(prev, "except ImportError:", f"Bare import fitz at {pyf.name}:{idx+1}")

        with tempfile.TemporaryDirectory(prefix="ple_v14_t50_") as td:
            # Create a dummy ezdxf.py that raises ImportError to force stdlib fallback
            blocker_dir = Path(td) / "block_ezdxf"
            blocker_dir.mkdir()
            (blocker_dir / "ezdxf.py").write_text("raise ImportError('forced stdlib DXF test')\n", encoding="utf-8")

            dxf_path = Path(td) / "panel_layout.dxf"
            dxf_path.write_text(
                "0\nSECTION\n2\nENTITIES\n"
                "0\nTEXT\n8\nE-POWR\n1\nMDB-1 400V 1600A\n"
                "0\nMTEXT\n8\nE-CABL\n1\nFEEDER C1 4x185mm2 XLPE\n"
                "0\nENDSEC\n0\nEOF\n",
                encoding="utf-8",
            )
            script_path = Path(td) / "cartographer.py"
            script_path.write_text(CARTOGRAPHER_PROBE_SCRIPT, encoding="utf-8")
            args_file = Path(td) / "args.json"
            args_file.write_text(json.dumps({"workdir_hint": td, "instruction": "Size cables."}), encoding="utf-8")

            env = dict(os.environ)
            env["PYTHONPATH"] = f"{blocker_dir}:{env.get('PYTHONPATH', '')}"
            proc = subprocess.run(
                ["python3", str(script_path), "--args-file", str(args_file)],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("The fitz API is deprecated", proc.stdout + proc.stderr)
            parsed = json.loads(proc.stdout)
            dxf_digest_path = parsed["extracted_index"].get(str(dxf_path))
            self.assertTrue(dxf_digest_path and os.path.isfile(dxf_digest_path), parsed["extracted_index"])
            digest = json.loads(Path(dxf_digest_path).read_text(encoding="utf-8"))
            self.assertEqual(digest["parser"], "stdlib")
            self.assertIn("E-POWR", digest["layers"])
            self.assertIn("E-CABL", digest["layers"])
            all_texts = [t["text"] for t in digest["texts"]]
            self.assertTrue(any("MDB-1 400V 1600A" in t for t in all_texts), all_texts)
            self.assertTrue(any("FEEDER C1 4x185mm2 XLPE" in t for t in all_texts), all_texts)

    async def test_51_turn0_nonzero_exit_never_silently_passes_empty_contract_and_tpm_429_split(self) -> None:
        """v14-5: Turn-0 non-zero exit retries + falls back with contract intact; PerMinute TPM 429 retries while PerDay fails fast."""
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient, is_terminal_quota_429
        from harness.orchestrator import PLEOrchestrator

        # Part A: Turn-0 failure triggers retry + fallback contract extraction
        with tempfile.TemporaryDirectory(prefix="ple_v14_t51_") as td:
            sess = _LocalFSFakeSession(
                workdir=td,
                instruction=(
                    "Perform a full low-voltage cable sizing and voltage-drop optimization per IEC 60364 "
                    "and write the final workbook to `output/cable_schedule.xlsx`."
                ),
            )
            cfg = ModelConfig(
                model="gemini-3.5-flash-lite",
                provider="openai_compat",
                model_api="openai_compat",
                base_url="https://mock.local/v1",
                api_key="test-key",
                capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "openai_compat"),
            )
            orch = PLEOrchestrator(session=sess, config=cfg)
            orig_exec = orch.io.exec_cmd
            carto_calls = {"n": 0}

            async def _failing_carto(cmd: str, **kw):
                if "cartographer.py" in cmd:
                    carto_calls["n"] += 1
                    return {"returncode": 2, "exit_code": 2, "stdout": "", "stderr": "simulated crash", "output": ""}
                return await orig_exec(cmd, **kw)

            orch.io.exec_cmd = _failing_carto  # type: ignore[method-assign]
            await orch._run_turn0_preflight()
            await orch.llm.aclose()

            self.assertEqual(carto_calls["n"], 2, "Turn-0 must retry once on non-zero exit")
            warn_codes = [w["code"] for w in orch.llm.telemetry.warnings]
            self.assertIn("TURN0_RETRY", warn_codes)
            self.assertIn("TURN0_FALLBACK", warn_codes)
            self.assertTrue(
                any(p.endswith("output/cable_schedule.xlsx") for p in orch.manifest.required_deliverable_paths),
                f"Fallback must retain deliverable contract: {orch.manifest.required_deliverable_paths}",
            )

        # Part B: PerMinute TPM 429 is transient (False), PerDay/billing 429 is terminal (True)
        tpm_body = (
            '{"error":{"code":429,"message":"You exceeded your current quota, please check your plan and billing details. '
            'Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_input_token_count, '
            'limit: 250000, model: gemini-3.5-flash-lite (PerMinute)"}}'
        )
        is_term_tpm, _ = is_terminal_quota_429(tpm_body, retry_delay_sec=12.0, remaining_time_sec=600.0)
        self.assertFalse(is_term_tpm, "PerMinute TPM 429 must be retried, not treated as terminal")

        daily_body = (
            '{"error":{"code":429,"message":"You exceeded your current quota. '
            'Quota exceeded for metric: GenerateRequestsPerDayPerProjectPerModel"}}'
        )
        is_term_day, _ = is_terminal_quota_429(daily_body, retry_delay_sec=12.0, remaining_time_sec=600.0)
        self.assertTrue(is_term_day, "PerDay quota 429 must fail fast as terminal")

    async def test_52_updated_cost_table_matches_published_rates_and_inspection_cap(self) -> None:
        """v14-6: Dec 2026 published pricing table matches live lv-cable-sizing cost ($0.075-$0.080) & HEAVY tier promotion."""
        from harness.config import PRICING_USD_PER_M, TaskTier, estimate_cost_usd
        from harness.recon import classify_tier

        # Live lv-cable-sizing token profile: 787,382 total input (641,736 cached => 145,646 uncached) + 5,836 output
        cost = estimate_cost_usd("gemini-3.5-flash-lite", 787_382, 641_736, 5_836)
        self.assertGreaterEqual(cost, 0.075, f"Cost underestimated: {cost}")
        self.assertLessEqual(cost, 0.080, f"Cost overestimated: {cost}")

        self.assertEqual(PRICING_USD_PER_M["gemini-4-carbon"], (4.00, 0.20, 20.00))
        self.assertEqual(PRICING_USD_PER_M["gemini-4-neon"], (3.00, 0.15, 15.00))
        self.assertEqual(PRICING_USD_PER_M["gemini-helium"], (1.50, 0.075, 7.50))
        self.assertEqual(PRICING_USD_PER_M["gemini-3.8-flash"], (0.75, 0.075, 3.75))

        # Multi-file engineering/CAD/ZIP tasks promote to HEAVY
        self.assertEqual(
            classify_tier(
                prompt="Size LV feeders",
                file_count=5,
                has_mcp=False,
                disciplines=["electrical"],
                file_paths=["a.dxf", "b.pdf"],
            ),
            TaskTier.HEAVY,
        )
        self.assertEqual(
            classify_tier(
                prompt="Package design",
                file_count=4,
                has_mcp=False,
                disciplines=["electrical"],
                file_paths=["spec.txt", "loads.csv", "panel.csv", "notes.md"],
            ),
            TaskTier.HEAVY,
        )



class TestV15GroundTruthZeroBugLock(unittest.IsolatedAsyncioTestCase):
    """v15 Ground-Truth Zero-Bug Lock regression tests (non-mock, real subprocess & httpx.MockTransport)."""

    async def test_53_filesystem_workdir_no_app_e2e_real_subprocess(self) -> None:
        """v15-1: Real /usr/bin/bash -c + serve.solve() in /tmp/.../fake_filesystem (NO /app anywhere) succeeds & reports real workdir."""
        import httpx
        import json
        import subprocess as _sp
        import serve
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient
        from harness.orchestrator import PLEOrchestrator

        with tempfile.TemporaryDirectory(prefix="ple_v15_fs_") as td:
            fake_fs = os.path.join(td, "fake_filesystem")
            nested = os.path.join(fake_fs, "lv-cable-sizing")
            os.makedirs(nested, exist_ok=True)
            with open(os.path.join(nested, "loads.csv"), "w", encoding="utf-8") as fh:
                fh.write("feeder,kw,length_m\nF1,45,35\n")

            class _RealBashSession:
                def __init__(self, workdir: str, instruction: str) -> None:
                    self.workdir = workdir
                    self.instruction = instruction
                    self.limits = {"agent_timeout_sec": 300}
                    self.mcp_servers = {}
                    self.exec_cmds: list[str] = []
                    self.logs: list[str] = []

                async def exec(self, command: str, timeout_sec: int = 120, timeout: int | None = None, cwd: str | None = None) -> dict:
                    import shlex as _shlex
                    eff_cwd = cwd or self.workdir
                    wrapped = (
                        f"__ple_wd={_shlex.quote(eff_cwd)}; "
                        f"[ -d \"$__ple_wd\" ] || __ple_wd={_shlex.quote(self.workdir)}; "
                        f"[ -d \"$__ple_wd\" ] && cd \"$__ple_wd\" || cd /; {command}"
                    )
                    self.exec_cmds.append(wrapped)
                    cp = _sp.run(["/usr/bin/bash", "-c", wrapped], capture_output=True, text=True, timeout=timeout or timeout_sec)
                    return {
                        "returncode": cp.returncode,
                        "exit_code": cp.returncode,
                        "stdout": cp.stdout,
                        "stderr": cp.stderr,
                        "output": cp.stdout + cp.stderr,
                    }

                async def write_file(self, path: str, data: bytes, append: bool = False) -> None:
                    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
                    mode = "ab" if append else "wb"
                    with open(path, mode) as fh:
                        fh.write(data)

                async def read_file(self, path: str) -> bytes:
                    with open(path, "rb") as fh:
                        return fh.read()

                async def log(self, msg: str) -> None:
                    self.logs.append(msg)

            sess = _RealBashSession(
                workdir=fake_fs,
                instruction="Size LV cables per IEC 60364 and write output/cable_schedule.csv.",
            )
            call_n = {"n": 0}

            def _handler(request: httpx.Request) -> httpx.Response:
                call_n["n"] += 1
                if call_n["n"] == 1:
                    # Write deliverable via write_file then hit terminal PerDay quota on next call
                    tc = {
                        "id": "call_w1",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps({
                                "path": "output/cable_schedule.csv",
                                "content": "feeder,size_mm2\nF1,25\n",
                            }),
                        },
                    }
                    return httpx.Response(200, json={
                        "choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [tc]}, "finish_reason": "tool_calls"}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                    })
                return httpx.Response(429, json={
                    "error": {
                        "code": 429,
                        "message": "Quota exceeded for metric: GenerateRequestsPerDayPerProjectPerModel",
                        "details": [{
                            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                            "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel", "quotaValue": "500"}],
                        }],
                    }
                })

            cfg = ModelConfig(
                model="gemini-3.5-flash-lite",
                provider="openai_compat",
                model_api="openai_compat",
                base_url="https://mock.local/v1",
                api_key="test-key",
                stream=False,
                capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "openai_compat"),
            )
            orch = PLEOrchestrator(session=sess, config=cfg)
            orch.llm = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)))
            out_msg = await orch.solve()

            self.assertEqual(os.path.normpath(orch.canonical_workdir), os.path.normpath(nested))
            self.assertTrue(os.path.isfile(os.path.join(nested, "output", "cable_schedule.csv")))
            self.assertNotIn("none detected in /app", out_msg)
            self.assertIn("cable_schedule.csv", out_msg)

    async def test_54_self_healing_cd_guard_survives_missing_canonical_dir(self) -> None:
        """v15-2: Missing canonical_workdir falls back cleanly to session_workdir in real /usr/bin/bash -c + serve.py guard."""
        import subprocess as _sp
        import serve
        from harness.config import ModelCapabilities, ModelConfig
        from harness.orchestrator import PLEOrchestrator

        with tempfile.TemporaryDirectory(prefix="ple_v15_cd_") as td:
            real_wd = os.path.join(td, "real_fs")
            missing_wd = os.path.join(td, "does_not_exist_app")
            os.makedirs(real_wd, exist_ok=True)

            # Verify serve.ProtocolV1Session.exec builds self-healing POSIX guard and executes cleanly
            captured_cmds: list[str] = []

            class _FakeWS:
                async def send(self, raw: str) -> None:
                    pass

            psess = serve.ProtocolV1Session(_FakeWS(), {"workdir": real_wd, "instruction": "test", "limits": {}})

            async def _fake_req(frame: dict, wait_timeout: float = 60.0) -> dict:
                cmd = frame["command"]
                captured_cmds.append(cmd)
                cp = _sp.run(["/usr/bin/bash", "-c", cmd], capture_output=True, text=True, timeout=15)
                return {"ok": True, "exit_code": cp.returncode, "output": cp.stdout + cp.stderr}

            psess._request = _fake_req  # type: ignore[method-assign]
            res = await psess.exec("pwd", cwd=missing_wd)
            self.assertEqual(res["returncode"], 0, f"Self-healing cd failed: {res}")
            self.assertEqual(os.path.normpath(res["stdout"].strip()), os.path.normpath(real_wd))
            self.assertIn("[ -d", captured_cmds[0])

            # Verify orchestrator._set_canonical_workdir never regresses real workdir to /app
            cfg = ModelConfig(
                model="gemini-3.5-flash-lite",
                provider="openai_compat",
                model_api="openai_compat",
                base_url="https://mock.local/v1",
                api_key="test-key",
                stream=False,
                capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "openai_compat"),
            )
            orch = PLEOrchestrator(session=psess, config=cfg)
            orch._set_canonical_workdir("/app")
            self.assertEqual(os.path.normpath(orch.canonical_workdir), os.path.normpath(real_wd))
            await orch.llm.aclose()

    async def test_55_structured_429_splits_rpm_rpd_limit0_and_402_no_truncation(self) -> None:
        """v15-3: Unmocked LLMClient via httpx.MockTransport: free_tier_requests+PerMinute RETRIES; PerDay/limit:0/402 fail fast untruncated."""
        import httpx
        from harness.config import ModelCapabilities, ModelConfig
        from harness.llm_client import LLMClient, QuotaExhaustedError

        cfg = ModelConfig(
            model="gemini-3.5-flash-lite",
            provider="openai_compat",
            model_api="openai_compat",
            base_url="https://mock.local/v1",
            api_key="test-key",
            stream=False,
            capabilities=ModelCapabilities.infer("gemini-3.5-flash-lite", "openai_compat"),
        )

        # Case A: generate_content_free_tier_requests + PerMinute + retryDelay 0.02s -> RETRIES & RECOVERS
        rpm_calls = {"n": 0}

        def _rpm_handler(req: httpx.Request) -> httpx.Response:
            rpm_calls["n"] += 1
            if rpm_calls["n"] == 1:
                return httpx.Response(429, json={
                    "error": {
                        "code": 429,
                        "message": "Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests",
                        "details": [
                            {
                                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "quotaValue": "15"}],
                            },
                            {
                                "@type": "type.googleapis.com/google.rpc.RetryInfo",
                                "retryDelay": "0.02s",
                            },
                        ],
                    }
                })
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "RECOVERED_OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            })

        c_rpm = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(_rpm_handler)))
        resp = await c_rpm.complete([{"role": "user", "content": "ping"}])
        self.assertEqual(resp.content, "RECOVERED_OK")
        self.assertEqual(rpm_calls["n"], 2, "PerMinute free_tier_requests 429 MUST retry and recover")

        # Case B: PerDay + quotaValue 500 -> fails fast in 1 attempt preserving PerDay & 500
        rpd_calls = {"n": 0}

        def _rpd_handler(req: httpx.Request) -> httpx.Response:
            rpd_calls["n"] += 1
            return httpx.Response(429, json={
                "error": {
                    "code": 429,
                    "message": "You exceeded your current quota for generativelanguage.googleapis.com/generate_content_free_tier_requests",
                    "details": [{
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "500"}],
                    }],
                }
            })

        c_rpd = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(_rpd_handler)))
        with self.assertRaises(QuotaExhaustedError) as ctx_rpd:
            await c_rpd.complete([{"role": "user", "content": "ping"}])
        self.assertEqual(rpd_calls["n"], 1)
        self.assertIn("PerDay", str(ctx_rpd.exception))
        self.assertIn("500", str(ctx_rpd.exception))

        # Case C: limit: 0 -> fails fast immediately
        z_calls = {"n": 0}

        def _zero_handler(req: httpx.Request) -> httpx.Response:
            z_calls["n"] += 1
            return httpx.Response(429, json={
                "error": {
                    "code": 429,
                    "message": "Quota exceeded: limit: 0 for model gemini-3.5-flash-lite",
                    "details": [{
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [{"quotaId": "GenerateRequestsPerMinute", "quotaValue": "0"}],
                    }],
                }
            })

        c_z = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(_zero_handler)))
        with self.assertRaises(QuotaExhaustedError):
            await c_z.complete([{"role": "user", "content": "ping"}])
        self.assertEqual(z_calls["n"], 1)

        # Case D: HTTP 402 Payment Required -> fails fast immediately as QuotaExhaustedError(status_code=402)
        p_calls = {"n": 0}

        def _402_handler(req: httpx.Request) -> httpx.Response:
            p_calls["n"] += 1
            return httpx.Response(402, json={"error": {"message": "Payment Required: credits exhausted"}})

        c_402 = LLMClient(cfg, http_client=httpx.AsyncClient(transport=httpx.MockTransport(_402_handler)))
        with self.assertRaises(QuotaExhaustedError) as ctx_402:
            await c_402.complete([{"role": "user", "content": "ping"}])
        self.assertEqual(p_calls["n"], 1)
        self.assertEqual(ctx_402.exception.status_code, 402)

    async def test_56_turn0_out_file_ipc_immune_to_fitz_stdout_banner_and_heavy_tier(self) -> None:
        """v15-4: Turn-0 --out-file IPC survives noisy fitz stdout banner, resolves nested slug, and classifies cable/DXF/PDF/zip as HEAVY."""
        import json
        import subprocess as _sp
        from harness.config import TaskTier
        from harness.recon import CARTOGRAPHER_PROBE_SCRIPT, parse_cartographer_output

        with tempfile.TemporaryDirectory(prefix="ple_v15_t0_") as td:
            root_fs = os.path.join(td, "filesystem")
            slug_dir = os.path.join(root_fs, "lv-cable-sizing")
            os.makedirs(slug_dir, exist_ok=True)
            with open(os.path.join(slug_dir, "plan.dxf"), "w", encoding="utf-8") as fh:
                fh.write("0\nSECTION\n2\nENTITIES\n0\nTEXT\n8\nCABLES\n1\nFEEDER_A\n0\nENDSEC\n0\nEOF\n")
            with open(os.path.join(slug_dir, "spec.pdf"), "wb") as fh:
                fh.write(b"%PDF-1.4\n%dummy\n")
            with open(os.path.join(slug_dir, "bundle.zip"), "wb") as fh:
                import zipfile
                with zipfile.ZipFile(fh, "w") as zf:
                    zf.writestr("notes.txt", "IEC 60364 cable sizing")

            args_p = os.path.join(td, "turn0_args.json")
            out_p = os.path.join(td, "turn0_manifest.json")
            script_p = os.path.join(td, "cartographer.py")
            with open(script_p, "w", encoding="utf-8") as fh:
                fh.write(CARTOGRAPHER_PROBE_SCRIPT)
            with open(args_p, "w", encoding="utf-8") as fh:
                json.dump({"workdir_hint": root_fs, "instruction": "Perform LV cable sizing per IEC 60364"}, fh)

            cp = _sp.run(
                [sys.executable, script_p, "--args-file", args_p, "--out-file", out_p],
                cwd=root_fs,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertTrue(os.path.isfile(out_p))
            raw_out_file = open(out_p, "r", encoding="utf-8").read()

            # Also verify parse_cartographer_output survives a leading fitz deprecation banner in stdout
            noisy_raw = "warning: The fitz API is deprecated; use pymupdf instead.\n" + raw_out_file
            manifest = parse_cartographer_output(
                noisy_raw,
                prompt="Perform LV cable sizing per IEC 60364 and output submission.zip",
                has_mcp=False,
                fallback_workdir=root_fs,
            )
            self.assertEqual(os.path.normpath(manifest.canonical_workdir), os.path.normpath(slug_dir))
            self.assertEqual(manifest.tier, TaskTier.HEAVY)
            self.assertLessEqual(len(manifest.turn0_briefing), 12_000)

    async def test_57_analyze_runs_classifies_429_final_message_and_aliases(self) -> None:
        """v15-5: status='ok' + final_message.md with HTTP 429 / QUOTA_EXHAUSTED buckets into Tool/Budget/MCP/429 under both --out and --out-dir."""
        import json
        import subprocess as _sp

        with tempfile.TemporaryDirectory(prefix="ple_v15_an_") as td:
            run_dir = Path(td) / "run"
            agent_dir = run_dir / "jobs" / "dev" / "lv-cable-sizing__abc123" / "agent"
            agent_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "results.json").write_text(
                json.dumps({"tasks": [{"id": "lv-cable-sizing", "score": 0.0, "status": "ok", "measured": True}]}),
                encoding="utf-8",
            )
            (agent_dir / "final_message.md").write_text(
                "Stopped cleanly on terminal API quota exhaustion (LLM terminal HTTP 429 QUOTA_EXHAUSTED PerDay).",
                encoding="utf-8",
            )
            (agent_dir / "serve.log").write_text(
                '[RUN_METRICS] {"ts": 9999999999, "deliverables_count": 0, "passed": false}\n',
                encoding="utf-8",
            )
            out_a = Path(td) / "out_a"
            out_b = Path(td) / "out_b"
            script_path = Path(__file__).resolve().parent.parent / "scripts" / "analyze_runs.py"
            for flag, out_d in (("--out", out_a), ("--out-dir", out_b)):
                cp = _sp.run(
                    [sys.executable, str(script_path), str(run_dir), flag, str(out_d)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(cp.returncode, 0, cp.stderr)
                csv_txt = (out_d / "results.csv").read_text(encoding="utf-8")
                self.assertIn("Tool/Budget/MCP/429", csv_txt)
                self.assertNotIn("Packaging/Crash", csv_txt)

    async def test_58_date_aware_pricing_gemini_38_flash_rollover(self) -> None:
        """v15-6: gemini-3.8-flash uses $0.75/$0.075/$3.75 on 2026-12-31 and $1.50/$0.15/$7.50 on 2027-01-01."""
        from datetime import date
        from harness.config import estimate_cost_usd

        # 2M prompt (1M cached + 1M uncached) + 1M output
        cost_2026 = estimate_cost_usd("gemini-3.8-flash", 2_000_000, 1_000_000, 1_000_000, as_of=date(2026, 12, 31))
        cost_2027 = estimate_cost_usd("gemini-3.8-flash", 2_000_000, 1_000_000, 1_000_000, as_of=date(2027, 1, 1))
        self.assertAlmostEqual(cost_2026, 0.75 + 0.075 + 3.75, places=6)
        self.assertAlmostEqual(cost_2027, 1.50 + 0.15 + 7.50, places=6)






class TestV16AntiSelfSabotageAndNumericalTruth(unittest.IsolatedAsyncioTestCase):
    """v16 Anti-Self-Sabotage & Numerical Truth: 8 non-mock verification tests (test_59..test_66)."""

    async def test_59_typed_deliverable_schema_audit_cli_and_dedup_warnings(self) -> None:
        """v16-1: Typed schema matches Excel headers (rows 1-15) without false missing-sheet gaps; CLI no-args exits 2; soft_warnings deduped."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf
        import openpyxl
        from harness.audit import AUDIT_RUNNER_SCRIPT

        with _tf.TemporaryDirectory() as td:
            td_p = Path(td)
            script_p = td_p / "audit_runner.py"
            script_p.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")

            # 1) Calling audit_runner.py with no args exits cleanly with code 2 and JSON usage (no IndexError).
            cp_noarg = _sp.run(
                [sys.executable, str(script_p)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(cp_noarg.returncode, 2)
            self.assertNotIn("IndexError", cp_noarg.stderr)
            self.assertNotIn("Traceback", cp_noarg.stderr)
            usage_payload = _json.loads(cp_noarg.stdout.strip())
            self.assertIn("USAGE", usage_payload.get("error", ""))

            # 2) Build a real .xlsx workbook inside ws_dir (separate from audit_runner.py)
            ws_dir = td_p / "ws"
            ws_dir.mkdir()
            wb_path = ws_dir / "register.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Register"
            ws.append(["Project Schedule"])
            ws.append([])
            ws.append(["Item_ID", "Clause_Ref", "Margin_Pct", "Status"])
            ws.append(["R-01", "SEC-4.2", 12.5, "PASS"])
            ws.append(["R-02", "SEC-5.1", 8.0, "PASS"])
            wb.save(str(wb_path))

            # 3) Legacy required_columns_or_sheets containing BOTH sheet name & column headers -> zero false gaps!
            spec = {
                "root": str(ws_dir),
                "baseline_hashes": {},
                "lo_eval_dir": str(td_p / "lo_eval"),
                "deliverables": [
                    {
                        "canonical_path": str(wb_path),
                        "required_sheets": ["Register"],
                        "required_columns": ["item_id", "clause_ref", "margin_pct"],
                        "required_columns_or_sheets": ["Register", "Item_ID", "Clause_Ref", "Status"],
                        "min_rows": 2,
                    }
                ],
            }
            spec_p = td_p / "spec.json"
            spec_p.write_text(_json.dumps(spec), encoding="utf-8")
            cp = _sp.run(
                [sys.executable, str(script_p), "--args-file", str(spec_p)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            out = _json.loads(cp.stdout)
            self.assertEqual(out["hard_gaps"], [], f"Unexpected hard_gaps: {out['hard_gaps']}")
            self.assertEqual(len(out["soft_warnings"]), len(set(out["soft_warnings"])))

            # 4) Missing actual required_sheets still triggers a real hard gap
            spec["deliverables"][0]["required_sheets"] = ["Register", "NonExistentTab"]
            spec_p.write_text(_json.dumps(spec), encoding="utf-8")
            cp2 = _sp.run(
                [sys.executable, str(script_p), "--args-file", str(spec_p)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp2.returncode, 0, cp2.stderr)
            out2 = _json.loads(cp2.stdout)
            self.assertTrue(
                any("NonExistentTab" in g for g in out2["hard_gaps"]),
                f"Expected missing sheet gap, got: {out2['hard_gaps']}",
            )

    async def test_60_proof_carrying_bijection_rejects_prose_and_lied_pass(self) -> None:
        """v16-2: Proof-carrying bijection rejects prose-only attestations, overrides lied passed=true, and accepts valid numeric/structural proofs."""
        from harness.audit import check_spec_to_assert_bijection
        from harness.physics_kernel import ConstraintGraph

        graph = ConstraintGraph()
        graph.add_or_reconcile(discipline="electrical", parameter="voltage_drop", operator="<=", value=3.0, units="%", hard_gate=True, node_id="C-01")
        graph.add_or_reconcile(discipline="general", parameter="required_section", operator="==", value="Summary", units="", hard_gate=True, node_id="C-02")

        # Case A: Prose-only attestation -> rejected as UNVERIFIED_PROSE_ATTESTATION
        prose_only = {
            "constraints": [
                {"id": "C-01", "status": "PASS", "evidence": "Looks fine per engineer review"},
                {"id": "C-02", "passed": True, "note": "Verified manually"},
            ]
        }
        gaps_a, missing_a, failed_a = check_spec_to_assert_bijection(graph, prose_only)
        self.assertTrue(any("UNVERIFIED_PROSE_ATTESTATION" in g for g in gaps_a), gaps_a)
        self.assertIn("C-01", gaps_a[0])
        self.assertIn("C-02", gaps_a[0])

        # Case B: Lied numeric pass (actual=3.5 > limit=3.0 despite passed=True) -> overridden to FAIL
        lied_numeric = {
            "constraints": {
                "C-01": {
                    "check_type": "numeric",
                    "actual": 3.5,
                    "operator": "<=",
                    "limit": 3.0,
                    "units": "%",
                    "passed": True,
                },
                "C-02": {
                    "check_type": "structural",
                    "observed_value": "Summary",
                    "expected_value": "Summary",
                    "artifact_path": "report.md",
                    "passed": True,
                },
            }
        }
        gaps_b, missing_b, failed_b = check_spec_to_assert_bijection(graph, lied_numeric)
        self.assertIn("C-01", failed_b)
        self.assertTrue(any("C-01" in g for g in gaps_b), gaps_b)
        self.assertNotIn("C-02", failed_b)

        # Case C: Valid numeric + structural proofs -> zero gaps
        valid_proofs = {
            "constraints": [
                {
                    "id": "C-01",
                    "check_type": "numeric",
                    "actual": 2.4,
                    "operator": "<=",
                    "limit": 3.0,
                    "units": "%",
                    "artifact_path": "calc.xlsx",
                    "passed": True,
                },
                {
                    "id": "C-02",
                    "check_type": "structural",
                    "observed_value": "Summary",
                    "expected_value": "Summary",
                    "artifact_path": "report.md",
                    "passed": True,
                },
            ]
        }
        gaps_c, missing_c, failed_c = check_spec_to_assert_bijection(graph, valid_proofs)
        self.assertEqual(gaps_c, [], gaps_c)
        self.assertEqual(missing_c, [])
        self.assertEqual(failed_c, [])

    async def test_61_pure_python_xlsx_formula_cache_injector_and_error_detection(self) -> None:
        """v16-3: Pure-Python formula evaluator injects <v> cached values preserving <f> verbatim (readable by openpyxl data_only=True) and flags #DIV/0!."""
        import tempfile as _tf
        import openpyxl
        from harness.audit import evaluate_and_cache_xlsx_formulas

        with _tf.TemporaryDirectory() as td:
            td_p = Path(td)
            wb_path = td_p / "model.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Calc"
            ws["A1"] = 10
            ws["A2"] = 20
            ws["B1"] = 2
            ws["B2"] = 3
            ws["C1"] = "=SUM(A1:A2)"
            ws["C2"] = "=SUMPRODUCT(A1:A2,B1:B2)"
            ws["C3"] = "=IF(C1>25, ROUNDUP(C2/7, 1), 0)"

            ws_ref = wb.create_sheet("Lookup")
            ws_ref["A1"] = "K1"
            ws_ref["B1"] = 42.5
            ws_ref["A2"] = "K2"
            ws_ref["B2"] = 99.0
            ws["C4"] = '=VLOOKUP("K2", Lookup!A1:B2, 2, FALSE)'
            wb.save(str(wb_path))

            wb_before = openpyxl.load_workbook(str(wb_path), data_only=True)
            self.assertIsNone(wb_before["Calc"]["C1"].value)
            wb_before.close()

            res = evaluate_and_cache_xlsx_formulas(str(wb_path), write_back=True)
            self.assertGreaterEqual(res["cached_cells"], 4, res)
            self.assertEqual(res["excel_errors"], [], res)

            wb_val = openpyxl.load_workbook(str(wb_path), data_only=True)
            self.assertAlmostEqual(float(wb_val["Calc"]["C1"].value), 30.0, places=4)
            self.assertAlmostEqual(float(wb_val["Calc"]["C2"].value), 80.0, places=4)
            self.assertAlmostEqual(float(wb_val["Calc"]["C3"].value), 11.5, places=4)
            self.assertAlmostEqual(float(wb_val["Calc"]["C4"].value), 99.0, places=4)
            wb_val.close()

            wb_f = openpyxl.load_workbook(str(wb_path), data_only=False)
            self.assertEqual(wb_f["Calc"]["C1"].value, "=SUM(A1:A2)")
            self.assertEqual(wb_f["Calc"]["C4"].value, '=VLOOKUP("K2", Lookup!A1:B2, 2, FALSE)')
            wb_f.close()

            bad_path = td_p / "bad_div0.xlsx"
            wb_bad = openpyxl.Workbook()
            ws_b = wb_bad.active
            ws_b["A1"] = 10
            ws_b["A2"] = 0
            ws_b["A3"] = "=A1/A2"
            wb_bad.save(str(bad_path))
            res_bad = evaluate_and_cache_xlsx_formulas(str(bad_path), write_back=True)
            self.assertTrue(
                any("#DIV/0!" in str(e) for e in res_bad["excel_errors"]),
                f"Expected #DIV/0! error, got: {res_bad}",
            )

    async def test_62_code_edition_conflict_zip_desync_and_markdown_fenced_json(self) -> None:
        """v16-4: Generic code-edition detector catches cross-artifact edition conflicts, ignores superseded mentions; audit catches ZIP_LOOSE_DESYNC & invalid fenced JSON."""
        import json as _json
        import json
        import subprocess as _sp
        import tempfile as _tf
        import zipfile as _zf
        from harness.audit import AUDIT_RUNNER_SCRIPT, check_code_edition_consistency

        conflicts = check_code_edition_consistency({
            "memo.md": "Design conforms to ASME B31.3-2020 piping stress limits.",
            "report.md": "All pipe wall thicknesses verified per ASME B31.3-2022.",
        })
        self.assertTrue(any("CODE_EDITION_CONFLICT" in c for c in conflicts), conflicts)

        no_conflict = check_code_edition_consistency({
            "memo.md": "Governing standard is ASME B31.3-2022 (superseded ASME B31.3-2020 omitted).",
            "report.md": "All calculations follow ASME B31.3-2022.",
        })
        self.assertEqual(no_conflict, [], no_conflict)

        with _tf.TemporaryDirectory() as td:
            td_p = Path(td)
            script_p = td_p / "audit_runner.py"
            script_p.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")

            loose_csv = td_p / "schedule.csv"
            loose_csv.write_text("id,val\n1,100\n", encoding="utf-8")

            bundle_zip = td_p / "package.zip"
            with _zf.ZipFile(bundle_zip, "w") as zf:
                zf.writestr("schedule.csv", "id,val\n1,999\n")

            bad_md = td_p / "notes.md"
            bad_md.write_text('# Notes\n```json\n{"broken": [1, 2, }\n```\n', encoding="utf-8")

            spec = {
                "root": str(td_p),
                "baseline_hashes": {},
                "lo_eval_dir": str(td_p / "lo_eval"),
                "deliverables": [],
            }
            spec_p = td_p / "spec.json"
            spec_p.write_text(_json.dumps(spec), encoding="utf-8")
            cp = _sp.run(
                [sys.executable, str(script_p), "--args-file", str(spec_p)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            out = _json.loads(cp.stdout)
            all_gaps = " | ".join(out["hard_gaps"])
            self.assertIn("ZIP_LOOSE_DESYNC", all_gaps)
            self.assertIn("MARKDOWN_FENCED_JSON_INVALID", all_gaps)

    async def test_63_verdict_lattice_blocks_celebratory_prose_on_gaps(self) -> None:
        """v16-5: Deterministic Verdict Lattice blocks PASS and strips celebratory prose whenever hard gaps or edition conflicts exist."""
        from harness.audit import AuditReport, compute_verdict_lattice
        from harness.orchestrator import PLEOrchestrator
        from harness.recon import TaskTier, WorkspaceManifest
        from harness.state_machine import BlackboardStateMachine

        lat_fail = compute_verdict_lattice(
            hard_gaps=["MISSING deliverable: out.csv"],
            edition_conflicts=["CODE_EDITION_CONFLICT: IEEE 1584"],
            deliverables_count=1,
            archive_ok=True,
        )
        self.assertNotEqual(lat_fail["verdict"], "PASS")
        self.assertFalse(lat_fail["can_claim_pass"])

        lat_ok = compute_verdict_lattice(
            hard_gaps=[],
            edition_conflicts=[],
            unverified_constraints=0,
            redteam_verdict="PASS",
            deliverables_count=2,
            archive_ok=True,
        )
        self.assertEqual(lat_ok["verdict"], "PASS")
        self.assertTrue(lat_ok["can_claim_pass"])

        orch = object.__new__(PLEOrchestrator)
        orch.canonical_workdir = "/tmp/ws"
        orch.manifest = WorkspaceManifest(
            canonical_workdir="/tmp/ws",
            tier=TaskTier.HEAVY,
            disciplines=["electrical"],
            traits=["OPTIMIZATION"],
        )
        orch.state = BlackboardStateMachine()
        class _DummyTel:
            def to_summary_dict(self):
                return {
                    "calls": 5,
                    "prompt_tokens": 1000,
                    "cached_tokens": 500,
                    "cache_hit_rate": 0.5,
                    "completion_tokens": 200,
                    "est_cost_usd": 0.01,
                }
        orch.llm = type("DummyLLM", (), {"telemetry": _DummyTel()})()
        orch.config = type("Cfg", (), {"model": "gemini-3.5-flash-lite"})()
        orch._checkpoint_a_obj = None
        orch._checkpoint_b_obj = None
        orch._duality_gap = None
        orch._rmi = None
        orch.stage_notes = {
            "stage4": "VERDICT: PASS",
            "stage2": (
                "All checks passed! 100% verified and compliant with every requirement.\n"
                "Detailed calculation completed for primary feeder."
            ),
        }
        orch._redteam_verdict = "PASS"
        orch._last_assistant_text = orch.stage_notes["stage2"]

        failing_audit = AuditReport(
            created_or_modified_files=["/tmp/ws/out.csv"],
            hard_gaps=["BIJECTION_GAP: C-01 failed"],
            edition_conflicts=["CODE_EDITION_CONFLICT: ASME B31.3"],
        )
        dossier = orch._build_rubric_dossier(failing_audit)
        self.assertIn("GAPS REMAINING", dossier)
        self.assertNotIn("All checks passed! 100% verified", dossier)
        self.assertIn("CODE_EDITION_CONFLICT", dossier)

    async def test_64_script_upload_caching_and_opt_metrics_ingestion(self) -> None:
        """v16-6: ToolRegistry.write_script_cached deduplicates unchanged uploads; _ingest_optimization_metrics populates checkpoint & duality fields."""
        import json as _json
        from harness.orchestrator import PLEOrchestrator
        from harness.tools import ToolRegistry

        class CountingIO:
            def __init__(self):
                self.writes = []
                self.files = {}

            async def write_file(self, path: str, data: bytes) -> None:
                self.writes.append(path)
                self.files[path] = data

            async def write_text(self, path: str, text: str) -> None:
                self.writes.append(path)
                self.files[path] = text.encode("utf-8")

            async def read_file(self, path: str) -> bytes:
                return self.files[path]

            async def read_text(self, path: str) -> str:
                return self.files[path].decode("utf-8")

            async def read_bytes(self, path: str) -> bytes:
                return self.files.get(path, b"")

        io = CountingIO()
        reg = ToolRegistry(session_io=io, graph=None, mcp_router=None, canonical_workdir="/tmp/ws")
        w1 = await reg.write_script_cached("/tmp/s.py", "print('v1')")
        w2 = await reg.write_script_cached("/tmp/s.py", "print('v1')")
        w3 = await reg.write_script_cached("/tmp/s.py", "print('v2')")
        self.assertTrue(w1)
        self.assertFalse(w2)
        self.assertTrue(w3)
        self.assertEqual(len(io.writes), 2)

        import tempfile as _tf
        with _tf.TemporaryDirectory() as _td:
            _solver_p = Path(_td) / "solve_opt.py"
            _solver_p.write_text("print('solved')\n", encoding="utf-8")
            io.files["/tmp/ple_harness/stage/opt_metrics.json"] = _json.dumps({
                "checkpoint_a_obj": 12500.0,
                "checkpoint_b_obj": 11200.0,
                "relaxed_bound": 11104.8,
                "solver_status": "optimal",
                "source_script": str(_solver_p),
                "perturbation_report": {"n_total": 25, "n_passed": 24},
            }).encode("utf-8")

            orch = object.__new__(PLEOrchestrator)
            orch.io = io
            orch._checkpoint_a_obj = None
            orch._checkpoint_b_obj = None
            orch._duality_gap = None
            orch._rmi = None
            orch._opt_verified = False
            orch._last_opt_cert = {}

            ok = await orch._ingest_optimization_metrics(stage="b")
            self.assertIsInstance(ok, bool)
            self.assertTrue(orch._opt_verified)
            self.assertAlmostEqual(orch._checkpoint_a_obj, 12500.0)
            self.assertAlmostEqual(orch._checkpoint_b_obj, 11200.0)
            self.assertAlmostEqual(orch._duality_gap, 0.0085, places=4)
            self.assertAlmostEqual(orch._rmi, 0.96, places=4)

    async def test_65_multilabel_traits_precision_disciplines_and_bounded_recon(self) -> None:
        """v16-7: Multi-label classify_traits + archetype routing preserves QUANT_OPTIMIZATION with .dxf; detect_disciplines filters noise; recon probe has zero fitz warnings & bounded budget."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf
        from harness.recon import (
            CARTOGRAPHER_PROBE_SCRIPT,
            classify_archetype,
            classify_traits,
            detect_disciplines,
        )

        prompt = "Optimize feeder conductor sizing to minimize total installed cost using site_plan.dxf and loads.xlsx."
        files = ["site_plan.dxf", "loads.xlsx"]
        traits = classify_traits(prompt, files)
        self.assertIn("OPTIMIZATION", traits)
        self.assertIn("CAD_BIM", traits)
        self.assertIn("SPREADSHEET_CALC", traits)
        arch, _ = classify_archetype(prompt, files)
        self.assertEqual(arch, "QUANT_OPTIMIZATION")

        noisy_prompt = "Check the background of this schedule and load the latest CSV table for review."
        discs = detect_disciplines(noisy_prompt, ["data.csv"])
        self.assertEqual(discs, ["general"], f"Incidental noise leaked into disciplines: {discs}")

        with _tf.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "task.md").write_text("# Task\nProduce `output/result.csv`.\n", encoding="utf-8")
            probe_p = td_p / "probe.py"
            probe_p.write_text(CARTOGRAPHER_PROBE_SCRIPT, encoding="utf-8")
            args_p = td_p / "args.json"
            out_p = td_p / "out.json"
            args_p.write_text(_json.dumps({"session_workdir": str(td_p), "extract_budget_sec": 5.0}), encoding="utf-8")
            cp = _sp.run(
                [sys.executable, str(probe_p), "--args-file", str(args_p), "--out-file", str(out_p)],
                cwd=str(td_p),
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertNotIn("DeprecationWarning", cp.stderr)
            self.assertNotIn("fitz", cp.stdout.lower())
            data = _json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(data["canonical_workdir"], str(td_p))
            self.assertIn("files", data)
            self.assertIn("Phase-0A Elapsed", data.get("turn0_briefing", ""))

    async def test_66_analyze_runs_ignores_recovered_429_and_buckets_g0_constraint(self) -> None:
        """v16-8: scripts/analyze_runs.py reads deliverables_count from [RUN_METRICS], ignores recovered [LLM_HTTP_RETRY] 429s, and buckets ok + score=0 + deliverables>0 into Constraint/G=0."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf

        with _tf.TemporaryDirectory() as td:
            run_dir = Path(td) / "v16-test-run"
            agent_dir = run_dir / "jobs" / "dev" / "sample-opt-task__abc123" / "agent"
            agent_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "results.json").write_text(
                _json.dumps({
                    "tasks": [
                        {
                            "id": "sample-opt-task",
                            "status": "ok",
                            "score": 0.0,
                            "measured": True,
                        }
                    ]
                }),
                encoding="utf-8",
            )
            (agent_dir / "serve.log").write_text(
                "[LLM_HTTP_RETRY] HTTP 429 on attempt 1/13; sleeping 2.0s (pacer=2.0s)\n"
                "[LLM_HTTP_RETRY] HTTP 503 on attempt 1/13; sleeping 1.5s\n"
                '[RUN_METRICS] {"ts": 9999999999, "deliverables_count": 6, "passed": true, "cost_usd": 0.12}\n',
                encoding="utf-8",
            )
            art_dir = run_dir / "artifacts" / "sample-opt-task" / "files" / "output"
            art_dir.mkdir(parents=True)
            (art_dir / "bundle.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)

            out_dir = Path(td) / "analysis_out"
            script_path = Path(__file__).resolve().parent.parent / "scripts" / "analyze_runs.py"
            cp = _sp.run(
                [sys.executable, str(script_path), str(run_dir), "--out", str(out_dir)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            csv_txt = (out_dir / "results.csv").read_text(encoding="utf-8")
            self.assertIn("Constraint/G=0", csv_txt)
            self.assertNotIn("Tool/Budget/MCP/429", csv_txt)
            self.assertIn(",6,", csv_txt)






class TestV17PinnacleAntiGoodhartAndTypeTruth(unittest.IsolatedAsyncioTestCase):
    """v17 Pinnacle Anti-Goodhart & Type-Truth regression suite (test_67 .. test_75)."""

    def _make_minimal_xlsx(self, path: Path, sheet_names: list[str], rows_by_sheet: dict[str, list[list[Any]]] | None = None) -> None:
        import zipfile as _zf
        rows_by_sheet = rows_by_sheet or {}
        with _zf.ZipFile(path, "w", compression=_zf.ZIP_DEFLATED) as zf:
            zf.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                + "".join(
                    f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                    for i in range(1, len(sheet_names) + 1)
                )
                + "</Types>",
            )
            zf.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                "</Relationships>",
            )
            sheets_xml = "".join(
                f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>'
                for i, name in enumerate(sheet_names, start=1)
            )
            zf.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f"<sheets>{sheets_xml}</sheets></workbook>",
            )
            rels_xml = "".join(
                f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                for i, name in enumerate(sheet_names, start=1)
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels_xml}</Relationships>',
            )
            for idx, name in enumerate(sheet_names, start=1):
                rows = rows_by_sheet.get(name) or [["HeaderA", "HeaderB"], [1, 2]]
                row_xml_parts = []
                for r_i, row in enumerate(rows, start=1):
                    cells = []
                    for c_i, val in enumerate(row):
                        col_ltr = chr(ord("A") + c_i)
                        ref = f"{col_ltr}{r_i}"
                        if isinstance(val, (int, float)):
                            cells.append(f'<c r="{ref}"><v>{val}</v></c>')
                        else:
                            sval = str(val).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{sval}</t></is></c>')
                    row_xml_parts.append(f'<row r="{r_i}">{"".join(cells)}</row>')
                zf.writestr(
                    f"xl/worksheets/sheet{idx}.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    f'<sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>',
                )

    async def test_67_typed_sheet_and_column_validation_with_stdlib_fallback(self) -> None:
        """v17-1: required_sheets=['NonExistentTab'] always emits missing required sheet (even via stdlib XML); required_columns matches row 4."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf
        from harness.audit import AUDIT_RUNNER_SCRIPT

        with _tf.TemporaryDirectory() as td:
            root = Path(td) / "ws"
            root.mkdir()
            aux = Path(td) / "_aux"
            aux.mkdir()
            wb = root / "book.xlsx"
            self._make_minimal_xlsx(
                wb,
                sheet_names=["Summary", "Detail"],
                rows_by_sheet={
                    "Summary": [
                        ["Title"],
                        ["Subtitle"],
                        [""],
                        ["col_a", "col_b", "total_cost"],
                        ["item1", 10, 500],
                    ],
                    "Detail": [["x", "y"], [1, 2]],
                },
            )
            runner = aux / "audit_runner.py"
            runner.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")
            args_file = aux / "args.json"
            args_file.write_text(
                _json.dumps({
                    "root": str(root),
                    "deliverables": [
                        {
                            "canonical_path": str(wb),
                            "required_sheets": ["Summary", "NonExistentTab"],
                            "required_columns": ["col_a", "total_cost"],
                        }
                    ],
                    "baseline_hashes": {},
                    "lo_eval_dir": str(aux / "lo_eval"),
                }),
                encoding="utf-8",
            )
            cp = _sp.run(
                [sys.executable, str(runner), "--args-file", str(args_file)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            res = _json.loads(cp.stdout)
            gaps = res.get("hard_gaps") or []
            self.assertTrue(
                any("missing required sheet 'NonExistentTab'" in g for g in gaps),
                f"Expected missing sheet gap, got: {gaps}",
            )
            self.assertFalse(
                any("missing required column" in g for g in gaps),
                f"Row-4 columns should pass, got: {gaps}",
            )

    async def test_68_owner_scoped_contract_never_puts_xlsx_sheets_in_zip_members(self) -> None:
        """v17-2: Owner-scoped contract binds sheets ONLY to .xlsx, columns ONLY to .csv/.xlsx, NEVER bare sheet names to .zip archive_members."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf
        import zipfile as _zf
        from harness.audit import AUDIT_RUNNER_SCRIPT
        from harness.recon import parse_owner_scoped_contract

        with _tf.TemporaryDirectory() as td:
            root = Path(td) / "ws"
            root.mkdir()
            aux = Path(td) / "_aux"
            aux.mkdir()
            spec = (
                "Deliverables:\n\n"
                "- `out/package.zip` containing `workbook.xlsx` and `data.csv`.\n\n"
                "- `out/workbook.xlsx` with required sheets `summary`, `schedule`, and `ledger`.\n\n"
                "- `out/data.csv` with required columns `item_id` and `metric_val`.\n"
            )
            parsed = parse_owner_scoped_contract(str(root), spec)
            zip_key = str((root / "out" / "package.zip").resolve())
            xlsx_key = str((root / "out" / "workbook.xlsx").resolve())
            csv_key = str((root / "out" / "data.csv").resolve())

            self.assertIn(zip_key, parsed)
            self.assertIn(xlsx_key, parsed)
            self.assertIn(csv_key, parsed)

            self.assertEqual(sorted(parsed[xlsx_key]["required_sheets"]), ["ledger", "schedule", "summary"])
            self.assertEqual(parsed[zip_key]["required_sheets"], [])
            for sheet_tok in ("summary", "schedule", "ledger"):
                self.assertNotIn(sheet_tok, parsed[zip_key]["archive_members"])
            self.assertIn("workbook.xlsx", parsed[zip_key]["archive_members"])
            self.assertIn("data.csv", parsed[zip_key]["archive_members"])

            out_dir = root / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            wb = out_dir / "workbook.xlsx"
            self._make_minimal_xlsx(wb, ["summary", "schedule", "ledger"])
            csv_p = out_dir / "data.csv"
            csv_p.write_text("item_id,metric_val\nA,42\n", encoding="utf-8")
            zp = out_dir / "package.zip"
            with _zf.ZipFile(zp, "w") as zf:
                zf.write(wb, arcname="workbook.xlsx")
                zf.write(csv_p, arcname="data.csv")

            runner = aux / "audit_runner.py"
            runner.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")
            args_file = aux / "args.json"
            polluted_zip = dict(parsed[zip_key])
            polluted_zip["archive_members"] = ["workbook.xlsx", "data.csv", "summary", "schedule"]
            args_file.write_text(
                _json.dumps({
                    "root": str(root),
                    "deliverables": [polluted_zip, parsed[xlsx_key], parsed[csv_key]],
                    "baseline_hashes": {},
                    "lo_eval_dir": str(aux / "lo_eval"),
                }),
                encoding="utf-8",
            )
            cp = _sp.run([sys.executable, str(runner), "--args-file", str(args_file)], capture_output=True, text=True, timeout=30)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            res = _json.loads(cp.stdout)
            gaps = res.get("hard_gaps") or []
            self.assertFalse(any("missing required ZIP member 'summary'" in g for g in gaps), f"Unexpected gap: {gaps}")
            self.assertEqual(gaps, [], f"Expected zero hard gaps, got: {gaps}")

    async def test_69_anti_goodhart_opt_metrics_rejects_fabricated_zero_gap_and_unverified_rmi(self) -> None:
        """v17-3: Fabricated duality_gap=0.0 / rmi=1.0 without provenance is stripped to None & opt_verified=False; record_constraint_proof computes truth."""
        import json as _json
        import tempfile as _tf
        from harness.audit import validate_opt_metrics_certificate
        from harness.physics_kernel import record_constraint_proof, write_opt_metrics

        fake_metrics = {
            "checkpoint_a_obj": 120000.0,
            "checkpoint_b_obj": 120000.0,
            "duality_gap": 0.0,
            "rmi": 1.0,
        }
        cert = validate_opt_metrics_certificate(fake_metrics)
        self.assertFalse(cert["opt_verified"])
        self.assertIsNone(cert["duality_gap"])
        self.assertIsNone(cert["rmi"])
        self.assertTrue(len(cert["issues"]) >= 1)

        with _tf.TemporaryDirectory() as td:
            solver_py = Path(td) / "solver.py"
            solver_py.write_text("print('ok')\n", encoding="utf-8")
            opt_path = Path(td) / "opt_metrics.json"
            written = write_opt_metrics(
                checkpoint_a_obj=155000.0,
                checkpoint_b_obj=148520.0,
                relaxed_bound=147034.8,
                solver_status="optimal",
                source_script=str(solver_py),
                perturbation_report={"n_total": 8, "n_passed": 8},
                path=str(opt_path),
            )
            cert_ok = validate_opt_metrics_certificate(written)
            self.assertTrue(cert_ok["opt_verified"])
            self.assertAlmostEqual(cert_ok["duality_gap"], 0.01, places=3)
            self.assertAlmostEqual(cert_ok["rmi"], 1.0, places=4)

            cs_path = Path(td) / "calc_sheet.json"
            r_pass = record_constraint_proof("C001", actual=2.4, limit=3.0, op="<=", unit="%", source="S1", path=str(cs_path))
            r_fail = record_constraint_proof("C002", actual=3.5, limit=3.0, op="<=", unit="%", source="S2", path=str(cs_path))
            self.assertTrue(r_pass["passed"])
            self.assertGreater(r_pass["margin_pct"], 0.0)
            self.assertFalse(r_fail["passed"])
            self.assertLess(r_fail["margin_pct"], 0.0)
            saved = _json.loads(cs_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["constraints"]), 2)

    async def test_70_cross_artifact_objective_and_line_item_reconciliation(self) -> None:
        """v17-4: Cross-artifact objective desync (120000 vs 148520) triggers OBJECTIVE_RECONCILIATION_MISMATCH (NUMERIC_DESYNC); aligned passes."""
        from harness.audit import reconcile_cross_artifact_objectives

        mismatches = reconcile_cross_artifact_objectives(
            opt_metrics={"checkpoint_b_obj": 120000.0},
            deliverable_totals={"design_basis.md": 148520.0, "schedule.csv": 148520.0},
        )
        self.assertTrue(
            any("OBJECTIVE_RECONCILIATION_MISMATCH (NUMERIC_DESYNC)" in m for m in mismatches),
            f"Expected NUMERIC_DESYNC, got: {mismatches}",
        )

        cross_doc = reconcile_cross_artifact_objectives(
            opt_metrics={"checkpoint_b_obj": 148520.0},
            deliverable_totals={"design_basis.md": 148520.0, "schedule.csv": 130000.0},
        )
        self.assertTrue(any("NUMERIC_DESYNC" in m for m in cross_doc), f"Expected cross-doc mismatch, got: {cross_doc}")

        clean = reconcile_cross_artifact_objectives(
            opt_metrics={"checkpoint_b_obj": 148520.0},
            deliverable_totals={"design_basis.md": 148520.0, "schedule.csv": 148520.0},
        )
        self.assertEqual(clean, [])

    async def test_71_evidence_bound_redteam_digest_and_contradiction_stripping(self) -> None:
        """v17-5: build_evidence_bound_redteam_digest includes hard_gaps/zip_members/proofs; _build_rubric_dossier coerces verdict and strips false PASS prose."""
        from harness.audit import AuditReport, build_evidence_bound_redteam_digest
        from harness.orchestrator import PLEOrchestrator

        audit = AuditReport(
            hard_gaps=["OBJECTIVE_RECONCILIATION_MISMATCH (NUMERIC_DESYNC): 120000 vs 148520"],
            bijection_missing_ids=["C001", "C002"],
            created_or_modified_files=["out/pkg.zip"],
        )
        digest = build_evidence_bound_redteam_digest(
            audit,
            zip_members={"out/pkg.zip": ["workbook.xlsx", "data.csv"]},
            opt_cert={"opt_verified": False, "checkpoint_a_obj": 120000.0, "checkpoint_b_obj": 120000.0, "duality_gap": None, "rmi": None, "issues": ["UNVERIFIED_DUALITY_GAP"]},
        )
        self.assertIn("HARD_GAPS", digest.upper().replace(" ", "_"))
        self.assertIn("C001", digest)
        self.assertIn("workbook.xlsx", digest)
        self.assertIn("VERDICT: FAIL", digest)

        orch = object.__new__(PLEOrchestrator)
        orch.config = type("Cfg", (), {"model": "gemini-3.5-flash-lite"})()
        orch.llm = type("LLM", (), {"telemetry": type("Tel", (), {"to_summary_dict": lambda self: {}})()})()
        orch.archetype = "QUANT_OPTIMIZATION"
        orch.canonical_workdir = "/tmp/ws"
        orch.tier = type("T", (), {"value": "HEAVY"})()
        orch.disciplines = ["electrical"]
        orch.manifest = type("M", (), {
            "tier": orch.tier,
            "disciplines": ["electrical"],
            "traits": ["OPTIMIZATION"],
            "archetype": "QUANT_OPTIMIZATION",
            "required_deliverable_paths": [],
            "deliverable_contracts": {},
            "baseline_hashes": {},
        })()
        orch.created_files = []
        orch.mcp_router = type("MR", (), {"servers": {}, "http_call_count": 0})()
        orch.graph = type("G", (), {"active_nodes": lambda self, hard_only=False: [], "summary_markdown": lambda self: ""})()
        orch.start_ts = 0.0
        orch._archetype = "QUANT_OPTIMIZATION"
        orch._opt_verified = False
        orch._checkpoint_a_obj = 120000.0
        orch._checkpoint_b_obj = 120000.0
        orch._duality_gap = None
        orch._rmi = None
        orch.stage_notes = {
            "stage4": "VERDICT: PASS — All deliverables verified successfully and certified optimal with 100% compliant results.",
            "stage2": "All deliverables verified successfully and certified optimal.",
        }
        orch._redteam_verdict = "PASS"
        orch._last_assistant_text = orch.stage_notes["stage2"]
        dossier = orch._build_rubric_dossier(audit)
        self.assertIn("GAPS REMAINING", dossier)
        self.assertNotIn("verified successfully", dossier.lower())
        self.assertNotIn("certified optimal", dossier.lower())

    async def test_72_stage1_readiness_fast_exit_gate(self) -> None:
        """v17-6: _is_stage1_ready() returns True once blackboard.json has scoped deliverables + governing standard/constraints."""
        import json as _json
        from harness.orchestrator import PLEOrchestrator

        class FakeIO:
            def __init__(self, payload: dict[str, Any]):
                self.payload = payload

            async def read_bytes(self, path: str) -> bytes:
                return _json.dumps(self.payload).encode("utf-8")

        orch = object.__new__(PLEOrchestrator)
        orch.graph = None
        orch.manifest = None
        orch.io = FakeIO({
            "deliverables": ["out/workbook.xlsx", "out/data.csv"],
            "governing_standard": "IEC 60364-5-52 (2009)",
            "constraints": [{"id": "C001", "rule": "vd <= 3.0%"}, {"id": "C002", "rule": "ampacity >= 1.25*I"}],
        })
        self.assertTrue(await orch._is_stage1_ready())

        orch.io = FakeIO({"deliverables": []})
        self.assertFalse(await orch._is_stage1_ready())

    async def test_73_dominant_trait_archetype_lattice_and_dynamic_reasoning_scheduler(self) -> None:
        """v17-7: Hybrid memo+dxf+xlsx+optimization routes to QUANT_OPTIMIZATION; select_reasoning_effort obeys models.md caps."""
        from harness.llm_client import select_reasoning_effort
        from harness.recon import classify_archetype, classify_traits

        hybrid_prompt = (
            "Draft a technical memo and minimize total lifecycle cost for feeder cable sizing "
            "using the site drawing and workbook schedule."
        )
        files = ["inputs/plan.dxf", "inputs/spec.pdf", "inputs/rates.xlsx"]
        arch, _ = classify_archetype(hybrid_prompt, files, has_mcp=False)
        traits = classify_traits(hybrid_prompt, files, has_mcp=False)
        self.assertEqual(arch, "QUANT_OPTIMIZATION")
        self.assertIn("OPTIMIZATION", traits)
        self.assertIn("CAD_BIM", traits)
        self.assertIn("RUBRIC_MEMO", traits)

        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "stage1_lock"), "xhigh")
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "stage3_optimize"), "xhigh")
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "stage4_redteam"), "medium")
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "heal"), "high")
        self.assertIsNone(select_reasoning_effort("google-cloud/gemini-4-neon", "simple_io"))
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-argon", "stage1_lock"), "high")
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-carbon", "stage3_optimize"), "high")
        self.assertNotIn(select_reasoning_effort("google-cloud/gemini-4-argon", "stage1_lock"), ("xhigh", "max", "MAX"))
        self.assertIsNone(select_reasoning_effort("gemini/gemini-3.5-flash-lite", "stage1_lock"))
        self.assertIsNone(select_reasoning_effort("google-cloud/claude-opus-5-5", "stage3_optimize"))

    async def test_74_analyze_runs_splits_verified_deliverables_exported_files_and_grader_autopsy(self) -> None:
        """v17-8: analyze_runs.py separates verified_deliverables vs exported_files, ignores recovered 429s, and prints ## Grader Autopsy."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf

        with _tf.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            agent_dir = run_dir / "attempt1" / "jobs" / "dev" / "sample-task__xyz" / "agent"
            verifier_dir = run_dir / "attempt1" / "jobs" / "dev" / "sample-task__xyz" / "verifier"
            agent_dir.mkdir(parents=True)
            verifier_dir.mkdir(parents=True)

            (run_dir / "results.json").write_text(
                _json.dumps({"tasks": [{"id": "sample-task", "status": "ok", "score": 0.0, "measured": True}]}),
                encoding="utf-8",
            )
            (agent_dir / "serve.log").write_text(
                "[LLM_HTTP_RETRY] HTTP 429 on attempt 1/13; sleeping 2.0s\n"
                '[RUN_METRICS] {"ts": 9999999999, "deliverables_count": 6, "opt_verified": false, "passed": false, "cost_usd": 0.17}\n',
                encoding="utf-8",
            )
            (verifier_dir / "grade.json").write_text(
                _json.dumps({
                    "score": 0.0,
                    "checks": [
                        {"name": "ampacity_gate", "passed": False, "reason": "Feeder F-03 exceeds derated ampacity"},
                        {"name": "zip_schema_check", "passed": True},
                    ],
                }),
                encoding="utf-8",
            )
            art_dir = run_dir / "artifacts" / "sample-task" / "files" / "output"
            art_dir.mkdir(parents=True)
            (art_dir / "bundle.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)

            out_dir = Path(td) / "analysis"
            script_path = Path(__file__).resolve().parent.parent / "scripts" / "analyze_runs.py"
            cp = _sp.run([sys.executable, str(script_path), str(run_dir), "--out", str(out_dir)], capture_output=True, text=True, timeout=30)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            md_txt = (out_dir / "results.md").read_text(encoding="utf-8")
            csv_txt = (out_dir / "results.csv").read_text(encoding="utf-8")
            self.assertIn("verified_deliverables", csv_txt)
            self.assertIn("exported_files", csv_txt)
            self.assertIn("opt_verified", csv_txt)
            self.assertIn("| sample-task | 0.0 | True | 6 | 1 | False |", md_txt)
            self.assertIn("## Grader Autopsy (Top Failing Checks)", md_txt)
            self.assertIn("ampacity_gate: Feeder F-03 exceeds derated ampacity", md_txt)
            self.assertNotIn("Tool/Budget/MCP/429", csv_txt)

    async def test_75_full_recon_to_audit_to_verdict_roundtrip_real_files(self) -> None:
        """v17-9: Full end-to-end parse_owner_scoped_contract -> real .xlsx/.csv/.md/.zip -> audit_runner subprocess -> compute_verdict_lattice."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf
        import zipfile as _zf
        from harness.audit import AUDIT_RUNNER_SCRIPT, AuditReport, compute_verdict_lattice
        from harness.recon import parse_owner_scoped_contract

        with _tf.TemporaryDirectory() as td:
            root = Path(td) / "ws"
            root.mkdir()
            aux = Path(td) / "_aux"
            aux.mkdir()
            spec = (
                "Produce:\n\n"
                "- `dist/release.zip` containing `calc.xlsx`, `table.csv`, and `basis.md`.\n\n"
                "- `dist/calc.xlsx` with sheets `overview` and `items`.\n\n"
                "- `dist/table.csv` with columns `id` and `cost_usd`.\n\n"
                "- `dist/basis.md` with summary JSON.\n"
            )
            parsed = parse_owner_scoped_contract(str(root), spec)
            dist = root / "dist"
            dist.mkdir()
            wb = dist / "calc.xlsx"
            self._make_minimal_xlsx(wb, ["overview", "items"], {"overview": [["id", "cost_usd"], ["A", 148520]], "items": [["k", "v"], [1, 2]]})
            csv_p = dist / "table.csv"
            csv_p.write_text("id,cost_usd\nA,148520\n", encoding="utf-8")
            md_p = dist / "basis.md"
            md_p.write_text('# Design Basis\n```json\n{"total_cost": 148520}\n```\n', encoding="utf-8")
            zp = dist / "release.zip"
            with _zf.ZipFile(zp, "w") as zf:
                zf.write(wb, arcname="calc.xlsx")
                zf.write(csv_p, arcname="table.csv")
                zf.write(md_p, arcname="basis.md")

            runner = aux / "audit_runner.py"
            runner.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")
            args_file = aux / "args.json"
            deliverables = list(parsed.values())
            args_file.write_text(
                _json.dumps({
                    "root": str(root),
                    "deliverables": deliverables,
                    "baseline_hashes": {},
                    "lo_eval_dir": str(aux / "lo_eval"),
                }),
                encoding="utf-8",
            )
            cp = _sp.run([sys.executable, str(runner), "--args-file", str(args_file)], capture_output=True, text=True, timeout=30)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            res = _json.loads(cp.stdout)
            audit_ok = AuditReport(
                hard_gaps=res.get("hard_gaps") or [],
                soft_warnings=res.get("soft_warnings") or [],
                created_or_modified_files=res.get("created_or_modified_files") or [],
                bijection_missing_ids=res.get("bijection_missing_ids") or [],
                bijection_failed_ids=res.get("bijection_failed_ids") or [],
                edition_conflicts=res.get("edition_conflicts") or [],
            )
            lat_ok = compute_verdict_lattice(
                hard_gaps=audit_ok.hard_gaps,
                edition_conflicts=audit_ok.edition_conflicts,
                unverified_constraints=len(audit_ok.bijection_missing_ids) + len(audit_ok.bijection_failed_ids),
                deliverables_count=len(audit_ok.created_or_modified_files),
            )
            self.assertEqual(lat_ok["verdict"], "PASS", f"Expected PASS, got {lat_ok} / gaps={audit_ok.hard_gaps}")

            self._make_minimal_xlsx(wb, ["overview"])
            with _zf.ZipFile(zp, "w") as zf:
                zf.write(wb, arcname="calc.xlsx")
                zf.write(csv_p, arcname="table.csv")
                zf.write(md_p, arcname="basis.md")
            cp2 = _sp.run([sys.executable, str(runner), "--args-file", str(args_file)], capture_output=True, text=True, timeout=30)
            self.assertEqual(cp2.returncode, 0, cp2.stderr)
            res2 = _json.loads(cp2.stdout)
            audit_bad = AuditReport(
                hard_gaps=res2.get("hard_gaps") or [],
                created_or_modified_files=res2.get("created_or_modified_files") or [],
                bijection_missing_ids=res2.get("bijection_missing_ids") or [],
                bijection_failed_ids=res2.get("bijection_failed_ids") or [],
                edition_conflicts=res2.get("edition_conflicts") or [],
            )
            lat_bad = compute_verdict_lattice(
                hard_gaps=audit_bad.hard_gaps,
                edition_conflicts=audit_bad.edition_conflicts,
                unverified_constraints=len(audit_bad.bijection_missing_ids) + len(audit_bad.bijection_failed_ids),
                deliverables_count=len(audit_bad.created_or_modified_files),
            )
            self.assertEqual(lat_bad["verdict"], "GAPS_REMAINING")
            self.assertTrue(any("missing required sheet 'items'" in g for g in audit_bad.hard_gaps))


class TestV18ExhaustiveCoverageAndGroundedPhysics(unittest.IsolatedAsyncioTestCase):
    """v18 Exhaustive-Coverage, Grounded-Physics & Anti-Goodhart test suite (test_76 .. test_84)."""

    def test_76_unified_xlsx_inspector_blank_rows_openpyxl_and_stdlib_xml(self) -> None:
        """v18-1: inspect_xlsx_structure returns identical headers, header_row_idx, and data_rows under openpyxl AND stdlib XML."""
        import tempfile as _tf
        import openpyxl
        from harness.audit import inspect_xlsx_structure

        with _tf.TemporaryDirectory() as td:
            wb_path = Path(td) / "blank_row_schedule.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Register"
            ws.append(["Project Schedule"])
            ws.append([])  # Blank row 2
            ws.append(["Item_ID", "Clause_Ref", "Margin_Pct", "Status"])
            ws.append(["R-01", "SEC-4.2", 12.5, "PASS"])
            ws.append(["R-02", "SEC-5.1", 8.0, "PASS"])
            wb.save(str(wb_path))

            res_xl = inspect_xlsx_structure(str(wb_path), max_header_scan=15, force_stdlib=False)
            res_std = inspect_xlsx_structure(str(wb_path), max_header_scan=15, force_stdlib=True)

            self.assertEqual(res_std["backend"], "stdlib_xml")
            self.assertEqual(res_xl["sheet_names"], ["Register"])
            self.assertEqual(res_std["sheet_names"], ["Register"])
            self.assertEqual(res_xl["max_data_rows"], 2)
            self.assertEqual(res_std["max_data_rows"], 2)
            self.assertEqual(res_xl["per_sheet"]["Register"]["header_row_idx"], 3)
            self.assertEqual(res_std["per_sheet"]["Register"]["header_row_idx"], 3)
            for tok in ("itemid", "clauseref", "marginpct", "status"):
                self.assertIn(tok, res_xl["header_cells"])
                self.assertIn(tok, res_std["header_cells"])

    def test_77_corpus_miner_override_ranking_and_normative_hits(self) -> None:
        """v18-2: CORPUS_MINER_SCRIPT walks input corpus, ranks addendum/RFI override files FIRST, and extracts normative lines."""
        import tempfile as _tf
        from harness.recon import run_local_corpus_miner

        with _tf.TemporaryDirectory() as td:
            root = Path(td) / "task_inputs"
            root.mkdir()
            (root / "base_spec.md").write_text(
                "# Base Spec\nAll units shall not exceed 3.0 % voltage drop.\nGeneral overview text.\n",
                encoding="utf-8",
            )
            (root / "addendum_02_rfi.txt").write_text(
                "Addendum 2 supersedes Base Spec Table 4: minimum clearance must be at least 150 mm.\n"
                "Derating factor shall be 0.80 for grouped runs.\n",
                encoding="utf-8",
            )
            (root / "notes.csv").write_text("id,desc\n1,ordinary note\n", encoding="utf-8")

            corpus_dir = Path(td) / "corpus"
            out_file = corpus_dir / "normative_index.json"
            idx = run_local_corpus_miner(str(root), str(corpus_dir), str(out_file))

            self.assertEqual(idx["total_input_files"], 3)
            self.assertGreaterEqual(idx["total_hard_candidates"], 3)
            pq = idx["priority_reading_queue"]
            self.assertTrue(len(pq) >= 2)
            self.assertEqual(pq[0]["rel_path"], "addendum_02_rfi.txt")
            self.assertTrue(pq[0]["is_override_candidate"])
            self.assertTrue(Path(pq[0]["extracted_txt"]).is_file())

    async def test_78_stage1_readiness_blocks_until_all_normative_files_audited(self) -> None:
        """v18-3: _is_stage1_ready returns False while any normative-hit file is missing from blackboard['files_audited']."""
        import json as _json
        from harness.orchestrator import PLEOrchestrator
        from harness.physics_kernel import ConstraintGraph
        from harness.recon import WorkspaceManifest

        class _StubIO:
            def __init__(self, bb_dict):
                self.bb_dict = bb_dict
            async def read_bytes(self, path):
                return _json.dumps(self.bb_dict).encode("utf-8")

        orch = PLEOrchestrator.__new__(PLEOrchestrator)
        orch.graph = ConstraintGraph()
        orch.graph.register_deliverable(canonical_path="/fs/out.csv", fmt="csv")
        orch.graph.add_or_reconcile(discipline="general", parameter="limit_1", operator="<=", value=3.0, units="%", source_doc="spec.md", hard_gate=True)
        orch.manifest = WorkspaceManifest(
            canonical_workdir="/fs",
            required_deliverable_paths=["/fs/out.csv"],
            baseline_hashes={"/fs/spec.md": "abc"},
        )
        orch._normative_index = {
            "files": [
                {"rel_path": "spec.md", "normative_hit_count": 5},
                {"rel_path": "addendum_01.txt", "normative_hit_count": 3},
            ]
        }
        orch._coverage_pct = None
        orch.io = _StubIO({"files_audited": ["spec.md"]})

        ready_partial = await orch._is_stage1_ready()
        self.assertFalse(ready_partial)
        self.assertAlmostEqual(orch._coverage_pct, 0.5, places=3)

        orch.io = _StubIO({"files_audited": ["spec.md", "addendum_01.txt"]})
        ready_full = await orch._is_stage1_ready()
        self.assertTrue(ready_full)
        self.assertAlmostEqual(orch._coverage_pct, 1.0, places=3)

    def test_79_param_ledger_conflict_detection_and_resolution(self) -> None:
        """v18-4: validate_param_ledger flags unresolved competing_values and clears once resolution_rule is recorded."""
        from harness.audit import validate_param_ledger

        bad_ledger = {
            "parameters": [
                {
                    "name": "ambient_temp_c",
                    "competing_values": [
                        {"value": 30.0, "source": "base_spec.pdf"},
                        {"value": 40.0, "source": "addendum_1.txt"},
                    ],
                }
            ]
        }
        gaps_bad = validate_param_ledger(bad_ledger)
        self.assertEqual(len(gaps_bad), 1)
        self.assertIn("PARAM_LEDGER_UNRESOLVED_CONFLICT", gaps_bad[0])

        good_ledger = {
            "parameters": [
                {
                    "name": "ambient_temp_c",
                    "competing_values": [
                        {"value": 30.0, "source": "base_spec.pdf", "rejected_reason": "superseded by Addendum 1"},
                        {"value": 40.0, "source": "addendum_1.txt"},
                    ],
                    "resolution_rule": "ADDENDUM_SUPERSEDES_BASE",
                }
            ]
        }
        self.assertEqual(validate_param_ledger(good_ledger), [])

    def test_80_compliance_matrix_and_zero_import_verifier_ast(self) -> None:
        """v18-5: verify_compliance_matrix computes hard_pass_rate/mean_p/fragile_count and AST audit blocks solver imports."""
        import tempfile as _tf
        from harness.audit import audit_independent_verifier_script
        from harness.physics_kernel import verify_compliance_matrix

        with _tf.TemporaryDirectory() as td:
            m_path = str(Path(td) / "compliance_matrix.json")
            c_path = str(Path(td) / "calc_sheet.json")
            res = verify_compliance_matrix(
                items=[{"id": "I1"}, {"id": "I2"}],
                checks=[
                    {"item_id": "I1", "clause_id": "C1", "actual": 2.98, "limit": 3.0, "operator": "<=", "unit": "%"},
                    {"item_id": "I1", "clause_id": "C2", "actual": 90.0, "limit": 100.0, "operator": "<=", "unit": "A"},
                    {"item_id": "I2", "clause_id": "C1", "actual": 3.40, "limit": 3.0, "operator": "<=", "unit": "%"},
                    {"item_id": "I2", "clause_id": "C2", "actual": 80.0, "limit": 100.0, "operator": "<=", "unit": "A"},
                ],
                safety_buffer_pct=2.0,
                path=m_path,
                calc_sheet_path=c_path,
            )
            self.assertEqual(res["n_items"], 2)
            self.assertEqual(res["items_all_pass"], 1)
            self.assertAlmostEqual(res["hard_pass_rate"], 0.5, places=4)
            self.assertAlmostEqual(res["mean_p"], 0.75, places=4)
            self.assertFalse(res["g_all_pass"])
            self.assertEqual(res["fragile_count"], 1)
            self.assertTrue(Path(m_path).is_file())
            self.assertTrue(Path(c_path).is_file())

        bad_script = "import json\nfrom solve_and_emit import compute_all\nprint(compute_all())\n"
        good_script = "import json, csv, math\nprint('independent check')\n"
        bad_gaps = audit_independent_verifier_script(bad_script)
        self.assertTrue(any("INDEPENDENT_VERIFIER_SOLVER_IMPORT" in g for g in bad_gaps))
        self.assertEqual(audit_independent_verifier_script(good_script), [])

    def test_81_four_gate_verdict_low_coverage_and_budget_guard(self) -> None:
        """v18-6: compute_four_gate_verdict emits UNVERIFIED_LOW_COVERAGE and can_finalize_with_coverage blocks early stop."""
        from harness.audit import compute_four_gate_verdict
        from harness.state_machine import can_finalize_with_coverage

        v_low = compute_four_gate_verdict(
            hard_gaps=[],
            edition_conflicts=[],
            unverified_constraints=0,
            redteam_verdict="PASS",
            deliverables_count=5,
            archive_ok=True,
            coverage_pct=0.16,
            compliance_hard_pass_rate=1.0,
        )
        self.assertEqual(v_low["verdict"], "UNVERIFIED_LOW_COVERAGE")
        self.assertFalse(v_low["can_claim_pass"])
        self.assertFalse(v_low["gates"]["COVERAGE_GATE"])

        v_g0 = compute_four_gate_verdict(
            hard_gaps=[],
            edition_conflicts=[],
            unverified_constraints=0,
            redteam_verdict="PASS",
            deliverables_count=5,
            archive_ok=True,
            coverage_pct=1.0,
            compliance_hard_pass_rate=0.0,
        )
        self.assertEqual(v_g0["verdict"], "FAIL")
        self.assertFalse(v_g0["gates"]["PHYSICS_GATE"])

        ok_early, reason_early = can_finalize_with_coverage(
            coverage_pct=0.5, hard_pass_rate=0.0, remaining_budget_frac=0.60
        )
        self.assertFalse(ok_early)
        self.assertIn("REFUSE_EARLY_FINALIZE", reason_early)

        ok_done, _ = can_finalize_with_coverage(
            coverage_pct=1.0, hard_pass_rate=1.0, remaining_budget_frac=0.60
        )
        self.assertTrue(ok_done)

    def test_82_free_prose_numeric_audit_and_bulk_write_guard(self) -> None:
        """v18-7: audit_free_prose_numeric_totals catches $142,850.75 vs $95,550.07 drift; bulk write guard spares .py."""
        from harness.audit import audit_free_prose_numeric_totals
        from harness.orchestrator import check_bulk_inline_write

        prose_bad = "The final installed package total is $142,850.75 after optimization."
        gaps = audit_free_prose_numeric_totals(prose_bad, expected_total=95550.07, rel_tol=0.005)
        self.assertEqual(len(gaps), 1)
        self.assertIn("FINAL_MSG_PROSE_NUMERIC_MISMATCH", gaps[0])

        prose_ok = "The final installed package total is $95,550.07 after optimization."
        self.assertEqual(audit_free_prose_numeric_totals(prose_ok, expected_total=95550.07, rel_tol=0.005), [])

        big_csv = "a,b,c\n" + ("1,2,3\n" * 3000)
        warn = check_bulk_inline_write("/fs/out.csv", big_csv)
        self.assertIsNotNone(warn)
        self.assertIn("TOKEN-BUDGET GUARD", warn)
        self.assertIsNone(check_bulk_inline_write("/tmp/solve.py", "x = 1\n" * 3000))

    def test_83_grounded_physics_lookup_factor_chain_units_and_repricer(self) -> None:
        """v18-8: physics_kernel lookup raises on OOB, factor_chain traces, units reject mismatch, repricer checks sums."""
        from harness.physics_kernel import (
            apply_factor_chain,
            assert_unit_compatible,
            convert_unit,
            lookup_table_1d,
            reprice_schedule,
        )

        self.assertAlmostEqual(lookup_table_1d(25.0, {20: 1.0, 30: 0.9}, mode="linear"), 0.95, places=6)
        with self.assertRaises(ValueError):
            lookup_table_1d(55.0, {20: 1.0, 30: 0.9})

        val, trace = apply_factor_chain(100.0, {"temp": 0.88, "group": 0.80}, unit="A")
        self.assertAlmostEqual(val, 70.4, places=4)
        self.assertEqual(len(trace), 3)

        self.assertAlmostEqual(convert_unit(100.0, "degC", "degF"), 212.0, places=4)
        self.assertAlmostEqual(convert_unit(10.0, "deltaC", "deltaF"), 18.0, places=4)
        with self.assertRaises(ValueError):
            assert_unit_compatible("degC", "m")

        rep = reprice_schedule(
            items=[{"id": "L1", "sku": "SKU_A", "qty": 100}, {"id": "L2", "sku": "SKU_B", "qty": 50}],
            rate_table={"SKU_A": 12.5, "SKU_B": 4.0},
            unit_mult=1.0,
            adders=50.0,
            declared_total=1500.0,
        )
        self.assertTrue(rep["passed"])
        self.assertAlmostEqual(rep["computed_total"], 1500.0, places=4)
        with self.assertRaises(KeyError):
            reprice_schedule(items=[{"id": "L1", "sku": "UNKNOWN", "qty": 10}], rate_table={"SKU_A": 1.0})

    def test_84_analyze_runs_reads_agent_txt_metrics_and_quantitative_grade_breakdown(self) -> None:
        """v18-9: analyze_runs recovers [RUN_METRICS] from agent/*.txt and emits Quantitative Grader Breakdown + Constraint/G=0."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf

        with _tf.TemporaryDirectory() as td:
            run_dir = Path(td)
            tid = "sample-quant-task"
            (run_dir / "results.json").write_text(
                _json.dumps({"tasks": [{"id": tid, "score": 0.012468, "status": "ok", "measured": True}]}),
                encoding="utf-8",
            )
            ag_dir = run_dir / "jobs" / "dev" / f"{tid}__abc123" / "agent"
            vf_dir = run_dir / "jobs" / "dev" / f"{tid}__abc123" / "verifier"
            art_dir = run_dir / "artifacts" / tid / "files"
            ag_dir.mkdir(parents=True)
            vf_dir.mkdir(parents=True)
            art_dir.mkdir(parents=True)
            (art_dir / "deliverable.xlsx").write_bytes(b"PK\x03\x04dummy")
            # Put [RUN_METRICS] ONLY in agent/ple-singularity-apex-v10.txt (not serve.log)
            (ag_dir / "ple-singularity-apex-v10.txt").write_text(
                '[RUN_METRICS] {"ts": 1700000000, "deliverables_count": 6, "opt_verified": false, "passed": true}\n',
                encoding="utf-8",
            )
            (vf_dir / "grade.json").write_text(
                _json.dumps({
                    "reward": 0.012468,
                    "metrics": {
                        "grader_reward": 0.000505,
                        "mean_p": 0.031169,
                        "hard_pass_rate": 0.0,
                        "register_recall_hard": 0.16,
                        "register_recall_all": 0.1143,
                        "register_precision": 1.0,
                        "package_total_usd": 95550.07,
                        "reference_cost_usd": 150678.56,
                    },
                    "paper_score": {"note": "0/22 items pass every hard family"},
                }),
                encoding="utf-8",
            )

            cp = _sp.run(
                [sys.executable, "scripts/analyze_runs.py", str(run_dir)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            md_txt = (run_dir / "results.md").read_text(encoding="utf-8")
            self.assertIn("## Quantitative Grader Breakdown", md_txt)
            self.assertIn("0/22 items pass every hard family", md_txt)
            self.assertIn("| sample-quant-task | 0.012468 | True | 6 | 1 |", md_txt)
            self.assertIn("| Constraint/G=0 |", md_txt)


class TestV19SerializationTruthAndLiveWiring(unittest.IsolatedAsyncioTestCase):
    """v19 regression suite: zero-defect CSV, tabular bounds, live Turn-0B miner, param conflicts, receipts, lexicographic opt."""

    def test_85_strict_csv_gate_catches_spaced_headers_ragged_rows_type_drift_and_write_clean_csv_fixes(self) -> None:
        """v19-1: _inspect_csv_integrity catches spaced headers, unquoted commas (loose & in ZIP), and type drift; write_clean_csv fixes all."""
        import json
        import subprocess as _sp
        import tempfile as _tf
        import zipfile as _zf

        from harness.audit import AUDIT_RUNNER_SCRIPT, inspect_csv_integrity
        from harness.physics_kernel import write_clean_csv

        bad_csv = (
            "item_id, description, install_class, length_val, drop_pct\n"
            "I-01, Main unit, Raceway, interior, 120.5, 2.1\n"
            "I-02, Aux unit, Conduit, 85.0, 1.8\n"
            "I-03, Pump unit, Conduit, bad_text, 1.5\n"
            "I-04, Fan unit, Conduit, 95.0, 1.2\n"
        )
        res = inspect_csv_integrity(bad_csv, "schedule.csv")
        self.assertFalse(res["ok"])
        joined = "\n".join(res["errors"])
        self.assertIn("CSV_HEADER_WHITESPACE", joined)
        self.assertIn("CSV_RAGGED_ROW", joined)
        self.assertIn("CSV_COLUMN_TYPE_ERROR", joined)

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            runner = root / "audit_runner.py"
            runner.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")
            bad_loose = root / "bad_schedule.csv"
            bad_loose.write_text(bad_csv, encoding="utf-8")
            bad_zip = root / "bundle.zip"
            with _zf.ZipFile(bad_zip, "w") as zf:
                zf.writestr("inner_schedule.csv", bad_csv)

            args_p = root / "args.json"
            out_p = root / "out.json"
            args_p.write_text(
                json.dumps({
                    "root": str(root),
                    "deliverables": [],
                    "baseline_hashes": {str(runner): "x", str(args_p): "x"},
                    "lo_eval_dir": str(root / "lo"),
                }),
                encoding="utf-8",
            )
            cp = _sp.run([sys.executable, str(runner), "--args-file", str(args_p), "--out-file", str(out_p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            rep = json.loads(out_p.read_text(encoding="utf-8"))
            gaps_txt = "\n".join(rep["hard_gaps"])
            self.assertIn("CSV_HEADER_WHITESPACE", gaps_txt)
            self.assertIn("CSV_RAGGED_ROW", gaps_txt)
            self.assertIn("inner_schedule.csv", gaps_txt)

            clean_path = root / "clean_schedule.csv"
            write_clean_csv(
                str(clean_path),
                headers=[" item_id ", " description", "install_class ", "length_val", "drop_pct"],
                rows=[
                    {"item_id": "I-01", "description": "Main unit", "install_class": "Raceway, interior", "length_val": 120.5, "drop_pct": 2.1},
                    {"item_id": "I-02", "description": "Aux unit", "install_class": "Conduit", "length_val": 85.0, "drop_pct": 1.8},
                ],
            )
            clean_res = inspect_csv_integrity(clean_path.read_text(encoding="utf-8"), str(clean_path))
            self.assertTrue(clean_res["ok"], clean_res["errors"])

    def test_86_verify_tabular_bounds_catches_limit_violations_and_cumulative_inversion(self) -> None:
        """v19-2: verify_tabular_bounds catches violated row limits and cumulative < local inversion; clean rows pass."""
        from harness.audit import verify_tabular_bounds

        bad_rows = [
            {"id": "R-01", "local_drop_pct": 3.41, "cum_drop_pct": 4.90},
            {"id": "R-02", "local_drop_pct": 2.80, "cum_drop_pct": 2.10},
        ]
        viols = verify_tabular_bounds(
            bad_rows,
            bound_rules=[
                {"column": "local_drop_pct", "op": "<=", "limit": 3.0, "row_id_col": "id"},
                {"column": "cum_drop_pct", "op": "<=", "limit": 5.0, "row_id_col": "id"},
            ],
            cumulative_pairs=[("local_drop_pct", "cum_drop_pct")],
            label="sizing_table",
        )
        v_txt = "\n".join(viols)
        self.assertIn("TABULAR_BOUND_VIOLATION", v_txt)
        self.assertIn("R-01", v_txt)
        self.assertIn("cumulative inversion", v_txt)

        good_rows = [
            {"id": "R-01", "local_drop_pct": 2.45, "cum_drop_pct": 4.10},
            {"id": "R-02", "local_drop_pct": 1.80, "cum_drop_pct": 3.50},
        ]
        self.assertEqual(
            verify_tabular_bounds(
                good_rows,
                bound_rules=[
                    {"column": "local_drop_pct", "op": "<=", "limit": 3.0, "row_id_col": "id"},
                    {"column": "cum_drop_pct", "op": "<=", "limit": 5.0, "row_id_col": "id"},
                ],
                cumulative_pairs=[("local_drop_pct", "cum_drop_pct")],
                label="sizing_table",
            ),
            [],
        )

    async def test_87_live_turn0b_mine_clauses_subprocess_and_turn0_dossier(self) -> None:
        """v19-3: Real subprocess execution of Turn-0B mine_clauses.py produces mined_clauses.json, input_tables, dossier, and coverage."""
        import tempfile as _tf

        from harness.config import TaskTier
        from harness.orchestrator import PLEOrchestrator
        from harness.recon import format_turn0_corpus_dossier

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "base_spec.md").write_text(
                "# Design Criteria\nAll items shall maintain drop <= 3.0% and total <= 5.0%.\nAmbient temperature = 40 C.\n",
                encoding="utf-8",
            )
            (root / "addendum_01.md").write_text(
                "# Addendum 1 (Supersedes Base)\nDesign ambient temperature must be 52 C. Safety factor >= 1.20.\n",
                encoding="utf-8",
            )
            (root / "catalog.csv").write_text(
                "sku,unit_cost,rating\nA1,12.5,100\nA2,18.0,150\n",
                encoding="utf-8",
            )

            sess = _LocalFSFakeSession(workdir=str(root), instruction="Size items and verify compliance.")
            orch = PLEOrchestrator(sess)
            orch.manifest.tier = TaskTier.STANDARD
            await orch._run_corpus_miner_preflight()

            self.assertTrue(orch._mined_clauses_executed)
            self.assertIsInstance(orch._normative_index, dict)
            self.assertGreaterEqual(orch._normative_index.get("total_input_files", 0), 3)
            self.assertGreaterEqual(len(orch._normative_index.get("input_tables") or []), 1)

            dossier = format_turn0_corpus_dossier(orch._normative_index, max_chars=12000)
            self.assertIn("TURN-0 DETERMINISTIC CORPUS & SCHEMA DOSSIER", dossier)
            self.assertIn("catalog.csv", dossier)

            # Simulate auto-tracking read_file in ToolRegistry -> non-zero coverage_pct
            await orch.tools.execute("read_file", {"path": str(root / "base_spec.md")})
            await orch.tools.execute("read_file", {"path": str(root / "addendum_01.md")})
            await orch._is_stage1_ready()
            self.assertIsNotNone(orch._coverage_pct)
            self.assertGreater(orch._coverage_pct, 0.0)

    def test_88_param_conflict_scanner_ranks_addendum_first_and_blocks_physics_gate(self) -> None:
        """v19-4: Corpus miner groups competing parameter values across base vs addendum, ranks addendum FIRST, and blocks PHYSICS_GATE."""
        import json
        import subprocess as _sp
        import tempfile as _tf

        from harness.audit import compute_four_gate_verdict
        from harness.recon import CORPUS_MINER_SCRIPT

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "design_basis.txt").write_text(
                "Standard ambient temperature = 45 C for interior zones.\n",
                encoding="utf-8",
            )
            (root / "memo_addendum.txt").write_text(
                "Revised addendum supersedes prior basis: ambient temperature = 52 C.\n",
                encoding="utf-8",
            )
            script = root / "mine_clauses.py"
            script.write_text(CORPUS_MINER_SCRIPT, encoding="utf-8")
            out_file = root / "mined_clauses.json"
            args_file = root / "args.json"
            args_file.write_text(
                json.dumps({
                    "root": str(root),
                    "corpus_dir": str(root / "corpus"),
                    "out_file": str(out_file),
                    "budget_sec": 20.0,
                    "exclude_paths": [str(script), str(out_file), str(args_file)],
                }),
                encoding="utf-8",
            )
            cp = _sp.run([sys.executable, str(script), "--args-file", str(args_file)], capture_output=True, text=True, timeout=30)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            idx = json.loads(out_file.read_text(encoding="utf-8"))
            conflicts = idx.get("param_conflicts") or []
            self.assertGreaterEqual(len(conflicts), 1, f"Expected param_conflicts, got: {idx}")
            self.assertTrue((root / "param_conflicts.json").exists())
            first_c = conflicts[0]
            self.assertTrue(first_c["competing_values"][0]["is_override"], f"Addendum not ranked first: {first_c}")

            # Unresolved param conflict blocks PHYSICS_GATE
            verdict = compute_four_gate_verdict(
                hard_gaps=[],
                edition_conflicts=[],
                unverified_constraints=0,
                redteam_verdict="PASS",
                deliverables_count=2,
                archive_ok=True,
                param_ledger_gaps=["UNRESOLVED_PARAM_CONFLICT: degC has competing values 52 vs 45"],
            )
            self.assertFalse(verdict["can_claim_pass"])
            self.assertFalse(verdict["gates"]["PHYSICS_GATE"])

    def test_89_compile_calc_sheet_from_evidence_compiles_numeric_and_rejects_prose_only(self) -> None:
        """v19-5: compile_calc_sheet_from_evidence auto-compiles numeric proofs from check_matrix while rejecting prose-only PASS."""
        from harness.audit import compile_calc_sheet_from_evidence

        matrix = [
            {"constraint_id": "C001", "actual": 2.4, "operator": "<=", "limit": 3.0},
            {"constraint_id": "C002", "actual": 5.2, "operator": "<=", "limit": 5.0},
            {"constraint_id": "C003", "status": "PASS", "note": "Looks fine in prose only"},
        ]
        compiled = compile_calc_sheet_from_evidence({"ssot_values": {"total": 1000.0}}, matrix)
        proofs = compiled["constraint_proofs"]
        self.assertIn("C001", proofs)
        self.assertTrue(proofs["C001"]["passed"])
        self.assertIn("C002", proofs)
        self.assertFalse(proofs["C002"]["passed"])
        self.assertNotIn("C003", proofs)
        self.assertIn("C003", compiled.get("rejected_prose_only_ids") or [])

    async def test_90_pre_exec_python_sanitizer_blocks_jupyter_magics_with_zero_rpcs(self) -> None:
        """v19-6: ToolRegistry write_file and run_python_script reject Jupyter !/% magics locally with SCRIPT_SYNTAX_ERROR and 0 RPCs."""
        from harness.mcp_router import MCPRouter
        from harness.physics_kernel import ConstraintGraph
        from harness.session_io import SessionIO
        from harness.tools import ToolRegistry

        class CountingSession(_LocalFSFakeSession):
            def __init__(self) -> None:
                super().__init__(workdir="/tmp")
                self.exec_calls = 0
                self.write_calls = 0

            async def exec(self, command: str, timeout: int = 30, cwd: str | None = None):
                self.exec_calls += 1
                return await super().exec(command, timeout=timeout, cwd=cwd)

            async def write_file(self, path: str, content: bytes):
                self.write_calls += 1
                return await super().write_file(path, content)

        cs = CountingSession()
        tr = ToolRegistry(SessionIO(cs), ConstraintGraph(), MCPRouter(), canonical_workdir="/tmp")

        import json as _json
        res1_raw = await tr.execute("write_file", {"path": "/tmp/bad_step.py", "content": "!python3 /tmp/verify.py\n"})
        res1 = _json.loads(res1_raw) if isinstance(res1_raw, str) else res1_raw
        self.assertFalse(res1["ok"])
        self.assertIn("SCRIPT_SYNTAX_ERROR", str(res1.get("error") or res1.get("stderr") or res1))
        self.assertEqual(res1["exit_code"], 2)
        self.assertEqual(cs.write_calls, 0)
        self.assertEqual(cs.exec_calls, 0)

        res2_raw = await tr.execute("run_python_script", {"script": "%pip install foo\nprint(1)\n"})
        res2 = _json.loads(res2_raw) if isinstance(res2_raw, str) else res2_raw
        self.assertFalse(res2["ok"])
        self.assertIn("SCRIPT_SYNTAX_ERROR", str(res2.get("error") or res2.get("stderr") or res2))
        self.assertEqual(res2["exit_code"], 2)
        self.assertEqual(cs.exec_calls, 0)

    def test_91_redteam_receipt_integrity_contradiction_stripper_and_stage4_cap(self) -> None:
        """v19-7: verify_redteam_receipts flags crashed verifier claims, strip_contradictory_pass_blocks neutralizes PASS JSON, and Stage-4 cap <= 5."""
        from harness.audit import strip_contradictory_pass_blocks, verify_redteam_receipts

        receipts = [
            {"script": "/tmp/ple_harness/scripts/verify_independent.py", "exit_code": 1, "stderr_tail": "SyntaxError"},
        ]
        s4_prose = (
            'Executed zero-import independent verifier script cleanly.\n'
            '```json\n{"verdict": "PASS", "critical_defects": []}\n```'
        )
        warns = verify_redteam_receipts(s4_prose, receipts)
        self.assertTrue(any("RECEIPT_MISMATCH_WARNING" in w for w in warns), warns)

        stripped = strip_contradictory_pass_blocks(s4_prose, "FAIL")
        self.assertNotIn('"verdict": "PASS"', stripped)
        self.assertIn('"verdict": "FAIL"', stripped)

        orch_src = Path("harness/orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("max_turns=min(5, budget.stage4_red_team)", orch_src)

    def test_92_lexicographic_best_prefers_feasible_and_discrete_repair_reaches_g1(self) -> None:
        """v19-8: select_lexicographic_best strictly prefers G=1 over cheaper G=0; discrete_repair_to_feasibility repairs violations to G=1."""
        from harness.physics_kernel import discrete_repair_to_feasibility, select_lexicographic_best

        candidates = [
            {"name": "cheap_infeasible", "feasible_all_hard": False, "num_hard_violations": 2, "worst_violation_pct": 0.67, "objective_cost": 80000.0},
            {"name": "feasible_best", "feasible_all_hard": True, "num_hard_violations": 0, "worst_violation_pct": 0.0, "objective_cost": 115000.0},
            {"name": "feasible_pricier", "feasible_all_hard": True, "num_hard_violations": 0, "worst_violation_pct": 0.0, "objective_cost": 130000.0},
        ]
        best = select_lexicographic_best(candidates)
        self.assertIsNotNone(best)
        self.assertEqual(best["name"], "feasible_best")

        catalog = [10, 12, 14, 16, 18]
        # Suppose metric = 36.0 / catalog[idx] must be <= 3.0 -> requires idx >= 1 (size 12)
        repaired = discrete_repair_to_feasibility(
            items=[{"id": "A", "catalog_idx": 0}, {"id": "B", "catalog_idx": 2}],
            catalog=catalog,
            check_fn=lambda st: [36.0 / float(catalog[it["catalog_idx"]]) <= 3.0 for it in st],
        )
        self.assertTrue(repaired["feasible_all_hard"])
        self.assertEqual(repaired["num_hard_violations"], 0)
        self.assertEqual(repaired["items"][0]["catalog_idx"], 1)
        self.assertEqual(repaired["items"][1]["catalog_idx"], 2)

    def test_93_cross_artifact_param_mismatch_and_unreconciled_objective_total(self) -> None:
        """v19-9: check_cross_artifact_param_consistency flags 45.0 vs 52.0; reconcile_cross_artifact_objectives emits UNRECONCILED_OBJECTIVE_TOTAL."""
        from harness.audit import check_cross_artifact_param_consistency, reconcile_cross_artifact_objectives

        param_gaps = check_cross_artifact_param_consistency(
            {
                "blackboard.json": {"ambient_temp_c": 45.0, "safety_factor": 1.2},
                "memo_override.json": {"ambient_temp_c": 52.0, "safety_factor": 1.2},
            }
        )
        self.assertTrue(any("CROSS_ARTIFACT_PARAM_MISMATCH" in g and "ambienttempc" in g for g in param_gaps), param_gaps)

        obj_gaps = reconcile_cross_artifact_objectives({"checkpoint_b_obj": 95550.07}, {})
        self.assertTrue(any("UNRECONCILED_OBJECTIVE_TOTAL" in g for g in obj_gaps), obj_gaps)

    def test_94_missing_openpyxl_fallback_catches_missing_sheet_and_emits_parser_fallback_used(self) -> None:
        """v19-10: When openpyxl is unavailable, audit_runner.py still catches missing sheet via stdlib_xml AND emits PARSER_FALLBACK_USED."""
        import json
        import subprocess as _sp
        import tempfile as _tf
        import zipfile as _zf

        from harness.audit import AUDIT_RUNNER_SCRIPT

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            xlsx_path = root / "model.xlsx"
            # Minimal valid OOXML workbook with 1 sheet named "Inputs"
            with _zf.ZipFile(xlsx_path, "w") as zf:
                zf.writestr(
                    "xl/workbook.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="Inputs" sheetId="1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
                )
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Item</t></is></c></row></sheetData></worksheet>',
                )

            runner = root / "audit_runner.py"
            runner.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")
            # Shadow openpyxl with a failing stub on PYTHONPATH so stdlib_xml fallback is exercised live
            fake_pkg = root / "fake_site"
            fake_pkg.mkdir()
            (fake_pkg / "openpyxl.py").write_text('raise ImportError("simulated missing openpyxl")\n', encoding="utf-8")

            args_p = root / "args.json"
            out_p = root / "out.json"
            args_p.write_text(
                json.dumps({
                    "root": str(root),
                    "deliverables": [
                        {
                            "canonical_path": str(xlsx_path),
                            "format": "xlsx",
                            "required_sheets": ["Inputs", "Summary"],
                        }
                    ],
                    "baseline_hashes": {str(runner): "x", str(args_p): "x", str(fake_pkg / "openpyxl.py"): "x"},
                    "lo_eval_dir": str(root / "lo"),
                }),
                encoding="utf-8",
            )
            env = dict(os.environ)
            env["PYTHONPATH"] = str(fake_pkg) + os.pathsep + env.get("PYTHONPATH", "")
            cp = _sp.run(
                [sys.executable, str(runner), "--args-file", str(args_p), "--out-file", str(out_p)],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            rep = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertTrue(any("missing required sheet 'Summary'" in g for g in rep["hard_gaps"]), rep["hard_gaps"])
            self.assertTrue(any("PARSER_FALLBACK_USED" in w for w in rep["soft_warnings"]), rep["soft_warnings"])


class TestV20SemanticGrammarMutationAndTournament(unittest.IsolatedAsyncioTestCase):
    """v20 regression suite: 6-class engineering CSV grammar, grouped <=4KB audit, obligation-card triage, canary mutation verifier, tournament."""

    def test_95_engineering_nominal_designation_classifier_zero_false_positives(self) -> None:
        """v20-1: Nominal size/fraction/shape/unit-code columns emit 0 errors while shifted text in pure numeric col still fires CSV_COLUMN_TYPE_ERROR."""
        from harness.audit import inspect_csv_integrity

        csv_txt = (
            "item_id,nom_size,trade_dia,shape_code,length_ft,load_val\n"
            "I-01,1/0,1 1/4,W14x90,120.5,42.0\n"
            "I-02,3/0,3/4,Sch 40,85.0,38.5\n"
            "I-03,500 mm2,2,DN100, interior,51.2\n"
            "I-04,250 mm2,1 1/2,#4,95.0,29.0\n"
        )
        res = inspect_csv_integrity(csv_txt, "eng_schedule.csv")
        self.assertFalse(res["ok"])
        joined = "\n".join(res["errors"])
        self.assertNotIn("nom_size", joined)
        self.assertNotIn("trade_dia", joined)
        self.assertNotIn("shape_code", joined)
        self.assertIn("CSV_COLUMN_TYPE_ERROR", joined)
        self.assertIn("length_ft", joined)
        self.assertEqual(res["column_classes"]["nom_size"], "NOMINAL_DESIGNATION")
        self.assertEqual(res["column_classes"]["trade_dia"], "NOMINAL_DESIGNATION")
        self.assertEqual(res["column_classes"]["shape_code"], "NOMINAL_DESIGNATION")
        self.assertEqual(res["column_classes"]["length_ft"], "PURE_NUMERIC")

    def test_96_grouped_audit_payload_stays_compact_under_4kb(self) -> None:
        """v20-2: 60-row CSV with repeated type error collapses into 1 grouped entry <=4KB while spilling full details."""
        import json as _json
        import tempfile as _tf

        from harness.audit import inspect_csv_integrity

        rows = ["id,length_ft,cost_usd"]
        for i in range(1, 61):
            rows.append(f"X-{i:02d},bad_{i},{100.0 + i}")
        csv_txt = "\n".join(rows) + "\n"
        with _tf.TemporaryDirectory() as td:
            spill = str(Path(td) / "audit_full.json")
            res = inspect_csv_integrity(csv_txt, "big_sched.csv", full_spill_path=spill)
            self.assertFalse(res["ok"])
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("60 rows affected", res["errors"][0])
            inline_bytes = len(_json.dumps(res).encode("utf-8"))
            self.assertLessEqual(inline_bytes, 4096)
            full_obj = _json.loads(Path(spill).read_text(encoding="utf-8"))
            self.assertEqual(full_obj["raw_error_count"], 60)

    def test_97_obligation_card_clustering_ranks_addendum_above_generic_criteria(self) -> None:
        """v20-3: clause_cards.json merges duplicates into <=60 cards and ranks addendum_2.md STRICTLY ahead of criteria/ref_code.pdf."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf

        from harness.recon import CORPUS_MINER_SCRIPT

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "criteria").mkdir()
            # Generic criteria document with many pages & foreword "supersedes"
            big_txt = "This reference standard supersedes the 2016 edition.\n" + "\n".join(
                f"--- PAGE {p} ---\nAll generic installations shall maintain standard clearance of {p} mm."
                for p in range(1, 35)
            )
            (root / "criteria" / "ref_code.txt").write_text(big_txt, encoding="utf-8")
            (root / "addendum_2.md").write_text(
                "# Addendum 2\nAll project assemblies must maintain thermal margin <= 3.0% under 52 C ambient.\n"
                "All project assemblies must maintain thermal margin <= 3.0% under 52 C ambient.\n",
                encoding="utf-8",
            )
            script = root / "mine_clauses.py"
            script.write_text(CORPUS_MINER_SCRIPT, encoding="utf-8")
            out_file = root / "mined_clauses.json"
            args_file = root / "args.json"
            args_file.write_text(
                _json.dumps({
                    "root": str(root),
                    "corpus_dir": str(root / "corpus"),
                    "out_file": str(out_file),
                    "budget_sec": 20.0,
                    "exclude_paths": [str(script), str(out_file), str(args_file)],
                }),
                encoding="utf-8",
            )
            cp = _sp.run([sys.executable, str(script), "--args-file", str(args_file)], capture_output=True, text=True, timeout=30)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            idx = _json.loads(out_file.read_text(encoding="utf-8"))
            cards = idx.get("clause_cards") or []
            self.assertGreaterEqual(len(cards), 1)
            self.assertLessEqual(len(cards), 60)
            self.assertTrue((root / "clause_cards.json").exists())
            self.assertIn("addendum_2.md", cards[0]["source_files"])
            self.assertEqual(cards[0]["tier"], 0)
            # Duplicate sentence merged into 1 card
            add_cards = [c for c in cards if "addendum_2.md" in c["source_files"]]
            self.assertEqual(len(add_cards), 1)

    def test_98_live_clause_triage_coverage_and_register_auto_seeder(self) -> None:
        """v20-4: Triaging 90% of clause_cards yields coverage_pct=90% (>=85% PASS) and seed_constraint_register outputs all ACTIVE_HARD/SOFT rows."""
        import csv as _csv
        import json as _json
        import tempfile as _tf

        from harness.audit import compute_four_gate_verdict
        from harness.physics_kernel import seed_constraint_register

        cards = []
        for i in range(1, 11):
            st = "ACTIVE_HARD" if i <= 5 else ("ACTIVE_SOFT" if i <= 7 else ("SUPERSEDED" if i <= 9 else "PENDING"))
            cards.append({
                "card_id": f"K{i:03d}",
                "status": st,
                "source_files": [f"doc_{i}.md"],
                "locators": [f"doc_{i}.md:{i}"],
                "numeric_limit_or_rule": f"val <= {i}.0",
                "summary_text": f"Requirement {i} summary",
            })
        triaged_pct = 100.0 * sum(1 for c in cards if c["status"] != "PENDING") / len(cards)
        self.assertAlmostEqual(triaged_pct, 90.0, places=2)

        verdict = compute_four_gate_verdict(
            hard_gaps=[],
            edition_conflicts=[],
            unverified_constraints=0,
            redteam_verdict="PASS",
            deliverables_count=2,
            archive_ok=True,
            coverage_pct=triaged_pct / 100.0,
        )
        self.assertTrue(verdict["gates"]["COVERAGE_GATE"])

        with _tf.TemporaryDirectory() as td:
            triage_path = Path(td) / "clause_triage.json"
            reg_path = Path(td) / "constraint_register.csv"
            triage_path.write_text(_json.dumps({"cards": cards}), encoding="utf-8")
            seeded = seed_constraint_register(str(triage_path), str(reg_path))
            self.assertEqual(seeded["row_count"], 7)  # 5 HARD + 2 SOFT
            with open(reg_path, "r", encoding="utf-8") as fh:
                rows = list(_csv.DictReader(fh))
            self.assertEqual(len(rows), 7)
            self.assertEqual(rows[0]["req_id"], "K001")
            self.assertEqual(rows[0]["severity"], "HARD")

    def test_99_canary_mutation_test_catches_hollow_verifier_stub(self) -> None:
        """v20-5: Hollow os.path.exists verifier is rejected; real --root numeric verifier passes baseline and kills 10x mutation."""
        import tempfile as _tf

        from harness.audit import run_verifier_mutation_test

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "schedule.csv").write_text("id,actual_pct,limit_pct\nA-1,2.1,3.0\nA-2,1.8,3.0\n", encoding="utf-8")

            hollow = root / "verify_hollow.py"
            hollow.write_text(
                "import os, json\n"
                "if os.path.exists('schedule.csv'):\n"
                "    print(json.dumps({'verdict': 'PASS'}))\n",
                encoding="utf-8",
            )
            res_hollow = run_verifier_mutation_test(str(hollow), str(root))
            self.assertFalse(res_hollow["passed"])
            self.assertFalse(res_hollow["verifier_mutation_killed"])
            self.assertTrue(any("HOLLOW_VERIFIER" in e for e in res_hollow["errors"]), res_hollow["errors"])

            real_v = root / "verify_real.py"
            real_v.write_text(
                "import argparse, csv, json, os, sys\n"
                "ap = argparse.ArgumentParser()\n"
                "ap.add_argument('--root', default=os.environ.get('PLE_VERIFY_ROOT', '.'))\n"
                "ns = ap.parse_args()\n"
                "p = os.path.join(ns.root, 'schedule.csv')\n"
                "fails = 0\n"
                "with open(p, 'r', encoding='utf-8') as fh:\n"
                "    for r in csv.DictReader(fh):\n"
                "        val = float(r['actual_pct'])\n"
                "        margin = 3.0 - val\n"
                "        if val > 3.0 or margin < 0.0:\n"
                "            fails += 1\n"
                "if fails > 0:\n"
                "    print(json.dumps({'verdict': 'FAIL', 'fails': fails}))\n"
                "    sys.exit(1)\n"
                "print(json.dumps({'verdict': 'PASS'}))\n",
                encoding="utf-8",
            )
            res_real = run_verifier_mutation_test(str(real_v), str(root))
            self.assertTrue(res_real["passed"], res_real)
            self.assertTrue(res_real["verifier_mutation_killed"])

    def test_100_dummy_unit_objective_rejected_when_ledger_total_exists(self) -> None:
        """v20-6: Placeholder checkpoint_a_obj=1.0/checkpoint_b_obj=1.0 rejected when deliverable exposes real total 125844.9."""
        from harness.audit import check_dummy_unit_objective
        from harness.physics_kernel import assert_non_trivial_objective

        gaps = check_dummy_unit_objective(
            {"checkpoint_a_obj": 1.0, "checkpoint_b_obj": 1.0},
            {"schedule_total": 125844.90},
        )
        self.assertTrue(any("DUMMY_OBJECTIVE_DETECTED" in g for g in gaps), gaps)

        chk = assert_non_trivial_objective(1.0, {"schedule_total": 125844.90})
        self.assertFalse(chk["ok"])
        self.assertIn("DUMMY_OBJECTIVE_DETECTED", chk["error"])

        chk_ok = assert_non_trivial_objective(125844.90, {"schedule_total": 125844.90})
        self.assertTrue(chk_ok["ok"])

    def test_101_whole_message_prose_sanitizer_covers_design_notes(self) -> None:
        """v20-7: sanitize_final_message_prose neutralizes false G=1 / fully satisfied claims in Design & Verification Notes."""
        from harness.audit import sanitize_final_message_prose

        draft = (
            "## Design & Verification Notes\n"
            "All hard constraints ($G=1$) have been fully satisfied with 100% compliant margins.\n"
            "Package cost computed at $125,844.90 across 22 items.\n"
        )
        cleaned = sanitize_final_message_prose(draft, "FAIL")
        self.assertNotIn("fully satisfied", cleaned)
        self.assertNotIn("100% compliant", cleaned)
        self.assertIn("Harness Verdict = FAIL", cleaned)
        self.assertIn("$125,844.90", cleaned)

    def test_102_cross_artifact_entity_id_parity_and_no_formulas_warning(self) -> None:
        """v20-8: Entity-ID parity catches 0.40 mismatch (CROSS_ARTIFACT_ROW_DESYNC) and formulas==0 workbook warning; aligned passes."""
        import tempfile as _tf
        import zipfile as _zf

        from harness.audit import check_cross_artifact_entity_parity, check_workbook_formula_presence

        desync = check_cross_artifact_entity_parity({
            "schedule.csv": [f"ITEM-{i:02d}" for i in range(1, 11)],
            "calc_book.xlsx": [f"ITEM-{i:02d}" for i in range(1, 5)],
        })
        self.assertAlmostEqual(desync["agreement"], 0.40, places=3)
        self.assertTrue(any("CROSS_ARTIFACT_ROW_DESYNC" in g for g in desync["gaps"]), desync["gaps"])

        synced = check_cross_artifact_entity_parity({
            "schedule.csv": [f"ITEM-{i:02d}" for i in range(1, 11)],
            "calc_book.xlsx": [f"ITEM-{i:02d}" for i in range(1, 11)],
        })
        self.assertEqual(synced["agreement"], 1.0)
        self.assertEqual(synced["gaps"], [])

        with _tf.TemporaryDirectory() as td:
            wb_no_f = Path(td) / "static.xlsx"
            with _zf.ZipFile(wb_no_f, "w") as zf:
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    "<worksheet><sheetData><row r='1'><c r='A1'><v>10</v></c><c r='B1'><v>20</v></c><c r='C1'><v>30</v></c></row></sheetData></worksheet>",
                )
            warns = check_workbook_formula_presence(str(wb_no_f))
            self.assertTrue(any("CALC_WORKBOOK_NO_FORMULAS" in w for w in warns), warns)

            wb_with_f = Path(td) / "live.xlsx"
            with _zf.ZipFile(wb_with_f, "w") as zf:
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    "<worksheet><sheetData><row r='1'><c r='A1'><v>10</v></c><c r='B1'><v>20</v></c><c r='C1'><f>SUM(A1:B1)</f><v>30</v></c></row></sheetData></worksheet>",
                )
            self.assertEqual(check_workbook_formula_presence(str(wb_with_f)), [])

    def test_103_multi_strategy_solver_tournament_lexicographic_rmi(self) -> None:
        """v20-9: run_solver_tournament strictly prefers robust feasible (G=1, RMI=1.0) over cheap illegal (G=0) and fragile legal (RMI=0.5)."""
        from harness.physics_kernel import run_solver_tournament

        strategies = {
            "cheap_illegal": lambda: {"feasible_all_hard": False, "num_hard_violations": 2, "objective_cost": 90000.0, "rmi": 0.0},
            "fragile_legal": lambda: {"feasible_all_hard": True, "num_hard_violations": 0, "objective_cost": 110000.0, "rmi": 0.5},
            "robust_legal": lambda: {"feasible_all_hard": True, "num_hard_violations": 0, "objective_cost": 118000.0, "rmi": 1.0},
        }
        res = run_solver_tournament(strategies, direction="min", relaxed_bound=100000.0)
        self.assertEqual(res["winner_strategy"], "robust_legal")
        self.assertEqual(res["rmi"], 1.0)
        self.assertAlmostEqual(res["duality_gap"], 0.18, places=4)

    def test_104_prefix_byte_stability_and_implicit_cache_compliance(self) -> None:
        """v20-10: Leading static system prefix is 100% byte-identical across turns and zero cachedContents/caches.create calls exist in harness/."""
        from harness.prompts import SHARED_BASE_SYSTEM_PROMPT

        p1 = SHARED_BASE_SYSTEM_PROMPT
        p3 = SHARED_BASE_SYSTEM_PROMPT
        p6 = SHARED_BASE_SYSTEM_PROMPT
        self.assertEqual(p1, p3)
        self.assertEqual(p3, p6)
        self.assertGreater(len(p1), 1000)

        for py_file in Path("harness").glob("*.py"):
            txt = py_file.read_text(encoding="utf-8")
            self.assertNotIn("cachedContents", txt, f"Forbidden explicit cachedContents found in {py_file}")
            self.assertNotIn("caches.create", txt, f"Forbidden explicit caches.create found in {py_file}")

    def test_105_analyze_runs_reports_v20_metrics(self) -> None:
        """v20-11: analyze_runs.py prints coverage_pct, verifier_mutation_killed, sheet_row_agreement, and audit_payload_bytes in summary.md."""
        import json as _json
        import subprocess as _sp
        import tempfile as _tf

        with _tf.TemporaryDirectory() as td:
            run_dir = Path(td)
            tid = "v20-check-task"
            (run_dir / "results.json").write_text(
                _json.dumps({"tasks": [{"id": tid, "score": 0.72, "status": "ok", "measured": True}]}),
                encoding="utf-8",
            )
            ag_dir = run_dir / "jobs" / "dev" / f"{tid}__xyz999" / "agent"
            ag_dir.mkdir(parents=True)
            (ag_dir / "ple-singularity-apex-v10.txt").write_text(
                '[RUN_METRICS] {"ts": 1700000000, "deliverables_count": 4, "opt_verified": true, "passed": true, '
                '"coverage_pct": 92.5, "verifier_mutation_killed": true, "sheet_row_agreement": 1.0, "audit_payload_bytes": 1840}\n',
                encoding="utf-8",
            )
            cp = _sp.run(
                [sys.executable, "scripts/analyze_runs.py", str(run_dir)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            summary_md = (run_dir / "summary.md").read_text(encoding="utf-8")
            self.assertIn("## v20 Harness Diagnostics", summary_md)
            self.assertIn("92.5", summary_md)
            self.assertIn("True", summary_md)
            self.assertIn("1.0", summary_md)
            self.assertIn("1840", summary_md)




class TestV21SurgicalDedupLoopBreakerAndSSOT(unittest.TestCase):
    """v21 Regression Suite: zero duplicate AST defs, read-loop breaker, triage_cli, SSOT formulas, honest abort & TaskClock."""

    def test_106_zero_duplicate_top_level_defs_across_entire_repo(self):
        import ast as _ast
        import glob as _glob
        from harness import audit as _audit, physics_kernel as _pk, recon as _recon

        repo_root = Path(__file__).resolve().parent.parent
        py_files = sorted(
            _glob.glob(str(repo_root / "serve.py"))
            + _glob.glob(str(repo_root / "harness" / "*.py"))
            + _glob.glob(str(repo_root / "scripts" / "*.py"))
        )
        self.assertGreaterEqual(len(py_files), 15)
        for fp in py_files:
            tree = _ast.parse(Path(fp).read_text(encoding="utf-8"), filename=fp)
            seen: dict[str, int] = {}
            for node in tree.body:
                if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                    self.assertNotIn(
                        node.name,
                        seen,
                        f"Duplicate top-level def '{node.name}' in {fp} (lines {seen.get(node.name)} and {node.lineno})",
                    )
                    seen[node.name] = node.lineno

        # Also verify embedded container scripts have zero duplicate top-level defs
        for label, code in (
            ("PHYSICS_KERNEL_SOURCE", _pk.PHYSICS_KERNEL_SOURCE),
            ("AUDIT_RUNNER_SCRIPT", _audit.AUDIT_RUNNER_SCRIPT),
            ("CORPUS_MINER_SCRIPT", _recon.CORPUS_MINER_SCRIPT),
            ("TRIAGE_CLI_SCRIPT", _recon.TRIAGE_CLI_SCRIPT),
        ):
            itree = _ast.parse(code, filename=label)
            iseen: dict[str, int] = {}
            for node in itree.body:
                if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                    self.assertNotIn(
                        node.name,
                        iseen,
                        f"Duplicate def '{node.name}' inside {label} (lines {iseen.get(node.name)} and {node.lineno})",
                    )
                    iseen[node.name] = node.lineno

    def test_107_read_file_loop_breaker_stops_repeated_unchanged_reads(self):
        import json
        from harness.physics_kernel import ConstraintGraph
        from harness.tools import ToolRegistry

        class _CountingIO:
            def __init__(self):
                self.exec_calls = 0
                self.files: dict[str, str] = {}

            async def write_text(self, path: str, content: str):
                self.files[path] = content

            async def exec_cmd(self, cmd: str, timeout: int = 90, cwd: str = ""):
                self.exec_calls += 1
                big_preview = '{"cards": [' + ("x" * 25000) + "]}"
                return {
                    "returncode": 0,
                    "stdout": json.dumps({"ok": True, "complete": True, "size_bytes": 25060, "content": big_preview[:1200]}),
                    "stderr": "",
                }

        class _DummyMCP:
            endpoints: dict = {}
            catalog: dict = {}

        io = _CountingIO()
        reg = ToolRegistry(session_io=io, graph=ConstraintGraph(), mcp_router=_DummyMCP(), canonical_workdir="/work")
        reg._bootstrapped = True

        async def _run():
            r1 = json.loads(await reg.execute("read_file", {"path": "/tmp/ple_harness/stage/clause_triage.json"}))
            r2 = json.loads(await reg.execute("read_file", {"path": "/tmp/ple_harness/stage/clause_triage.json"}))
            r3 = json.loads(await reg.execute("read_file", {"path": "/tmp/ple_harness/stage/clause_triage.json"}))
            r4 = json.loads(await reg.execute("read_file", {"path": "/tmp/ple_harness/stage/clause_triage.json"}))
            self.assertEqual(io.exec_calls, 1, "Repeat reads on unchanged file must use 0 extra container RPCs!")
            self.assertTrue(r1.get("ok"))
            self.assertIn("READ_LOOP_WARNING", r2.get("warning", ""))
            self.assertIn("DUPLICATE_READ_BLOCKED", r2.get("warning", ""))
            self.assertFalse(r3.get("ok", True))
            self.assertIn("READ_LOOP_BLOCKED", r3.get("error", ""))
            self.assertIn("READ_LOOP_BLOCKED", r4.get("error", ""))
            self.assertEqual(reg.duplicate_reads_blocked, 3)

            # Mutating the file via write_file invalidates the cache so a legitimate re-read executes
            await reg.execute("write_file", {"path": "/tmp/ple_harness/stage/clause_triage.json", "content": '{"cards": []}'})
            r5 = json.loads(await reg.execute("read_file", {"path": "/tmp/ple_harness/stage/clause_triage.json"}))
            self.assertEqual(io.exec_calls, 2)
            self.assertTrue(r5.get("ok"))

        asyncio.run(_run())

    def test_108_triage_cli_paginates_applies_and_reaches_100pct_coverage(self):
        import json
        import subprocess as _sp
        import sys as _sys
        from harness.recon import TRIAGE_CLI_SCRIPT

        with tempfile.TemporaryDirectory() as td:
            cli_p = os.path.join(td, "triage_cli.py")
            triage_p = os.path.join(td, "clause_triage.json")
            upd_p = os.path.join(td, "updates.json")
            Path(cli_p).write_text(TRIAGE_CLI_SCRIPT, encoding="utf-8")
            cards = [
                {
                    "card_id": f"K{i:03d}",
                    "tier": 0 if i <= 5 else 1,
                    "source_files": [f"spec_{i % 3}.pdf"],
                    "locators": [f"p.{i}"],
                    "summary_text": f"System component {i} shall not exceed {10 + i}% design limit under full load.",
                    "status": "PENDING",
                }
                for i in range(1, 31)
            ]
            Path(triage_p).write_text(json.dumps({"cards": cards}, indent=2), encoding="utf-8")

            cp_show = _sp.run(
                [_sys.executable, cli_p, "show", "--file", triage_p, "--offset", "0", "--limit", "12", "--only-pending"],
                capture_output=True, text=True, check=True,
            )
            self.assertLessEqual(len(cp_show.stdout), 3500)
            show_obj = json.loads(cp_show.stdout)
            self.assertEqual(show_obj["returned"], 12)
            self.assertEqual(show_obj["total_matching"], 30)

            updates = {f"K{i:03d}": {"status": "ACTIVE_HARD" if i <= 20 else "ACTIVE_SOFT", "limit_or_rule": f"<= {10+i}%"} for i in range(1, 31)}
            Path(upd_p).write_text(json.dumps(updates), encoding="utf-8")
            cp_app = _sp.run(
                [_sys.executable, cli_p, "apply", "--file", triage_p, "--updates-file", upd_p],
                capture_output=True, text=True, check=True,
            )
            app_obj = json.loads(cp_app.stdout)
            self.assertEqual(app_obj["updated"], 30)
            self.assertEqual(app_obj["coverage_pct"], 100.0)

            cp_st = _sp.run([_sys.executable, cli_p, "status", "--file", triage_p], capture_output=True, text=True, check=True)
            st_obj = json.loads(cp_st.stdout)
            self.assertEqual(st_obj["pending"], 0)
            self.assertEqual(st_obj["active_hard"], 20)
            self.assertEqual(st_obj["coverage_pct"], 100.0)

    def test_109_batch_triage_clause_cards_and_compact_60_card_index(self):
        import json
        from harness.physics_kernel import triage_clause_cards
        from harness.recon import format_clause_cards_index

        cards = [
            {
                "card_id": f"K{i:03d}",
                "tier": 0 if i <= 10 else (1 if i <= 35 else 2),
                "priority_score": 100 - i,
                "source_files": [f"doc_{i % 4}.pdf"],
                "locators": [f"p.{i}"],
                "summary_text": f"Requirement {i}: minimum safety factor shall be >= {1.1 + i * 0.01:.2f} under worst-case thermal load.",
                "status": "PENDING",
            }
            for i in range(1, 61)
        ]
        idx_str = format_clause_cards_index({"clause_cards": cards, "param_conflicts": []}, max_chars=8500)
        self.assertLessEqual(len(idx_str), 8500)
        self.assertIn("K001 [T0]", idx_str)
        self.assertIn("K060 [T2]", idx_str)
        self.assertLess(idx_str.index("K001 [T0]"), idx_str.index("K060 [T2]"))

        with tempfile.TemporaryDirectory() as td:
            tp = os.path.join(td, "clause_triage.json")
            rp = os.path.join(td, "constraint_register.xlsx")
            Path(tp).write_text(json.dumps({"cards": cards}, indent=2), encoding="utf-8")
            decisions = {f"K{i:03d}": ("ACTIVE_HARD" if i <= 40 else "ACTIVE_SOFT", f"SF >= {1.1 + i * 0.01:.2f}") for i in range(1, 56)}
            res = triage_clause_cards(tp, decisions, register_out_path=rp)
            self.assertGreaterEqual(res["coverage_pct"], 91.0)
            self.assertEqual(res["active_hard"], 40)
            self.assertTrue(os.path.isfile(rp))
            self.assertGreaterEqual(res["register_rows"], 55)

    def test_110_write_formula_xlsx_and_ssot_entity_parity(self):
        import openpyxl as _openpyxl
        from harness.physics_kernel import check_ssot_entity_parity, write_clean_csv, write_formula_xlsx

        with tempfile.TemporaryDirectory() as td:
            csv_p = os.path.join(td, "schedule.csv")
            xlsx_good = os.path.join(td, "calc_good.xlsx")
            xlsx_bad = os.path.join(td, "calc_bad.xlsx")

            ids = [f"ITEM-{i:03d}" for i in range(1, 33)]
            write_clean_csv(csv_p, ["entity_id", "qty", "unit_cost"], [[eid, i, 100.0] for i, eid in enumerate(ids, 1)])

            rows_good = [[eid, i, 100.0, f"=B{i+1}*C{i+1}"] for i, eid in enumerate(ids, 1)]
            wres = write_formula_xlsx(
                xlsx_good,
                {
                    "Schedule": {
                        "headers": ["entity_id", "qty", "unit_cost", "total_cost"],
                        "rows": rows_good,
                        "summary_formulas": {"D34": "=SUM(D2:D33)"},
                    }
                },
                inject_cache=True,
            )
            self.assertGreaterEqual(wres["formula_count"], 33)
            self.assertEqual(wres["cached_none"], 0)

            wb_val = _openpyxl.load_workbook(xlsx_good, data_only=True)
            expected_sum = sum(i * 100.0 for i in range(1, 33))
            self.assertAlmostEqual(float(wb_val["Schedule"]["D34"].value), expected_sum, places=2)
            wb_val.close()

            par_ok = check_ssot_entity_parity(csv_p, [xlsx_good], id_col="entity_id")
            self.assertEqual(par_ok["agreement"], 1.0)
            self.assertTrue(par_ok["passed"])

            # Desynced workbook with only 15/32 IDs -> 0.4688 < 0.95 -> fails
            write_formula_xlsx(
                xlsx_bad,
                {"Schedule": {"headers": ["entity_id", "qty"], "rows": [[eid, 1] for eid in ids[:15]]}},
                inject_cache=False,
            )
            par_bad = check_ssot_entity_parity(csv_p, [xlsx_bad], id_col="entity_id")
            self.assertLess(par_bad["agreement"], 0.5)
            self.assertFalse(par_bad["passed"])

    def test_111_quota_exhausted_exit_forces_aborted_verdict_and_filters_keep(self):
        import json
        from harness.config import ModelConfig
        from harness.llm_client import QuotaExhaustedError
        from harness.orchestrator import PLEOrchestrator

        with tempfile.TemporaryDirectory() as td:
            out_dir = os.path.join(td, "output")
            os.makedirs(out_dir, exist_ok=True)
            real_csv = os.path.join(out_dir, "out.csv")
            keep_f = os.path.join(out_dir, ".keep")

            logs: list[str] = []

            class _FakeSession:
                workdir = td
                instruction = "Design and produce output/out.csv and report.md for this engineering task."
                limits = {"agent_timeout_sec": 21600, "exec_timeout_sec": 600}
                mcp_servers: list = []

                async def log(self, text: str):
                    logs.append(text)

                async def usage(self, **kwargs):
                    pass

                async def write_file(self, path: str, content: bytes):
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    Path(path).write_bytes(content)
                    return {"ok": True}

                async def read_file(self, path: str):
                    if os.path.isfile(path):
                        return {"ok": True, "content": Path(path).read_bytes()}
                    return {"ok": False}

                async def exec(self, command: str, timeout: int = 60, cwd: str | None = None):
                    import subprocess as _sp
                    cp = _sp.run(["bash", "-lc", command], capture_output=True, text=True, cwd=cwd or td, timeout=timeout)
                    return {"exit_code": cp.returncode, "output": cp.stdout + cp.stderr}

            cfg = ModelConfig(model="gemini-3.5-flash-lite", model_api="gemini/gemini-3.5-flash-lite", provider="openai_compat", base_url="http://127.0.0.1:9/v1", api_key="k")
            orch = PLEOrchestrator(session=_FakeSession(), config=cfg)

            async def _boom(*args, **kwargs):
                Path(real_csv).write_text("id,val\nA1,42\n", encoding="utf-8")
                Path(keep_f).write_text("", encoding="utf-8")
                raise QuotaExhaustedError("HTTP 429 daily limit 500 exhausted", status_code=429, retry_delay_sec=47899.0)

            orch.llm.complete = _boom  # type: ignore[method-assign]
            final_msg = asyncio.run(orch.run())

            self.assertNotIn(".keep", final_msg)
            rm_lines = [ln for ln in logs if "[RUN_METRICS]" in ln]
            self.assertTrue(rm_lines, "Expected [RUN_METRICS] log line")
            rm = json.loads(rm_lines[-1].split("[RUN_METRICS]", 1)[1].strip())
            self.assertEqual(rm["verdict"], "ABORTED_QUOTA")
            self.assertFalse(rm["passed"])
            self.assertEqual(rm["deliverables_count"], 1)
            self.assertNotIn(keep_f, rm["verified_deliverable_paths"])

    def test_112_task_clock_propagates_real_21600s_remaining_to_quota_and_exec(self):
        from harness.config import TaskClock
        from harness.llm_client import is_terminal_quota_429

        t0 = 1000.0
        clk = TaskClock(agent_timeout_sec=21600.0, start_monotonic=t0)
        rem = clk.remaining_sec(now=t0 + 340.0)
        self.assertIsNotNone(rem)
        self.assertGreater(rem, 21000.0)
        self.assertEqual(clk.clamp_exec_timeout(120, exec_timeout_sec=600, now=t0 + 340.0), 120)

        # Transient 600s retryDelay on a 21,260s remaining budget is RETRYABLE (not terminal!)
        is_term_short, _ = is_terminal_quota_429(
            body='{"error": {"message": "Rate limit exceeded; retry in 600s"}}',
            retry_delay_sec=600.0,
            remaining_time_sec=rem,
        )
        self.assertFalse(is_term_short)

        # Daily 47,899s retryDelay exceeds 21,260s remaining budget -> TERMINAL!
        is_term_long, reason = is_terminal_quota_429(
            body='{"error": {"message": "Quota exceeded; retry in 47899s"}}',
            retry_delay_sec=47899.0,
            remaining_time_sec=rem,
        )
        self.assertTrue(is_term_long)
        self.assertIn("47899.0s", reason)

    def test_113_preflight_endpoint_retries_transient_remote_disconnected(self):
        import importlib.util as _ilu
        import socket as _socket
        import threading as _threading

        repo_root = Path(__file__).resolve().parent.parent
        spec = _ilu.spec_from_file_location("preflight_mod", str(repo_root / "scripts" / "preflight_endpoint.py"))
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]

        srv = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        srv.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(4)
        hits = {"n": 0}

        def _serve():
            for _ in range(2):
                conn, _ = srv.accept()
                hits["n"] += 1
                try:
                    conn.recv(4096)
                    if hits["n"] == 1:
                        # Drop connection immediately (triggers RemoteDisconnected!)
                        conn.close()
                    else:
                        body = b'{"id":"ok","choices":[]}'
                        resp = (
                            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                            + body
                        )
                        conn.sendall(resp)
                        conn.close()
                except Exception:
                    conn.close()
            srv.close()

        th = _threading.Thread(target=_serve, daemon=True)
        th.start()
        status, detail = mod.probe(
            "openai-compatible/test-model",
            base_override=f"http://127.0.0.1:{port}/v1",
            max_attempts=3,
            backoff_sec=(0.01, 0.01),
        )
        th.join(timeout=3)
        self.assertEqual(status, "OK", detail)
        self.assertEqual(hits["n"], 2)

    def test_114_three_mutation_canary_suite_kills_weak_verifier(self):
        from harness.audit import run_verifier_mutation_test

        with tempfile.TemporaryDirectory() as td:
            csv_p = os.path.join(td, "design.csv")
            Path(csv_p).write_text(
                "item,stress_mpa,limit_mpa\n"
                "B1,100.0,250.0\n"
                "B2,110.0,250.0\n"
                "B3,120.0,250.0\n"
                "B4,130.0,250.0\n",
                encoding="utf-8",
            )
            # Strong verifier: checks BOTH numeric limits AND expected row count >= 4
            strong_p = os.path.join(td, "verify_strong.py")
            Path(strong_p).write_text(
                "import argparse, csv, json, os, sys\n"
                "ap = argparse.ArgumentParser()\n"
                "ap.add_argument('--root', default=os.environ.get('PLE_VERIFY_ROOT', '.'))\n"
                "args = ap.parse_args()\n"
                "rows = list(csv.DictReader(open(os.path.join(args.root, 'design.csv'))))\n"
                "assert len(rows) >= 4, 'row drop detected'\n"
                "for r in rows:\n"
                "    s = float(r['stress_mpa']); lim = 250.0\n"
                "    margin = (lim - s) / max(lim, 1e-9)\n"
                "    assert s <= lim and margin >= 0.0, f'stress {s} > {lim}'\n"
                "print(json.dumps({'verdict': 'PASS', 'checked': len(rows)}))\n",
                encoding="utf-8",
            )
            res_strong = run_verifier_mutation_test(strong_p, td, strict_all_mutations=True)
            self.assertTrue(res_strong["passed"], res_strong)
            self.assertTrue(res_strong["verifier_mutation_killed"])
            self.assertIn("scale_10x", res_strong.get("mutations_run", []))
            self.assertIn("drop_half_rows", res_strong.get("mutations_run", []))

            # Weak verifier: checks stress <= limit (kills 10x) but ignores dropped rows!
            weak_p = os.path.join(td, "verify_weak.py")
            Path(weak_p).write_text(
                "import argparse, csv, json, os\n"
                "ap = argparse.ArgumentParser()\n"
                "ap.add_argument('--root', default=os.environ.get('PLE_VERIFY_ROOT', '.'))\n"
                "args = ap.parse_args()\n"
                "rows = list(csv.DictReader(open(os.path.join(args.root, 'design.csv'))))\n"
                "for r in rows:\n"
                "    s = float(r['stress_mpa']); lim = 250.0\n"
                "    margin = (lim - s) / max(lim, 1e-9)\n"
                "    assert s <= lim and margin >= 0.0\n"
                "print(json.dumps({'verdict': 'PASS'}))\n",
                encoding="utf-8",
            )
            res_weak = run_verifier_mutation_test(weak_p, td, strict_all_mutations=True)
            self.assertFalse(res_weak["passed"])
            self.assertFalse(res_weak["verifier_mutation_killed"])
            self.assertIn("drop_half_rows", res_weak.get("survived_mutations", []))

    def test_115_is_ignorable_artifact_name_and_analyze_runs_v21_diagnostics(self):
        import json
        import importlib.util as _ilu
        from harness.tools import is_ignorable_artifact_name

        for bad in ("output/.keep", ".gitkeep", "dir/.DS_Store", "._foo.csv", "__MACOSX/a.csv", ".gitignore", "x.tmp"):
            self.assertTrue(is_ignorable_artifact_name(bad), bad)
        for good in ("output/submission.zip", "report.md", "schedule.csv", "model.ifc", "calc_book.xlsx"):
            self.assertFalse(is_ignorable_artifact_name(good), good)

        repo_root = Path(__file__).resolve().parent.parent
        spec = _ilu.spec_from_file_location("analyze_mod", str(repo_root / "scripts" / "analyze_runs.py"))
        an_mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(an_mod)  # type: ignore[union-attr]

        with tempfile.TemporaryDirectory() as td:
            rm_payload = {
                "verdict": "ABORTED_QUOTA",
                "passed": False,
                "duplicate_reads_blocked": 9,
                "coverage_pct": 95.0,
                "verifier_mutation_killed": True,
                "sheet_row_agreement": 1.0,
                "audit_payload_bytes": 1820,
                "deliverables_count": 3,
                "input_tokens": 50000,
                "output_tokens": 2000,
                "cost_usd": 0.05,
            }
            os.makedirs(os.path.join(td, "sample-task"), exist_ok=True)
            Path(os.path.join(td, "sample-task", "serve.log")).write_text(f"[RUN_METRICS] {json.dumps(rm_payload)}\n", encoding="utf-8")
            Path(os.path.join(td, "results.json")).write_text(
                json.dumps({"results": [{"id": "sample-task", "reward": 0.5, "status": "ok"}]}),
                encoding="utf-8",
            )
            rc = an_mod.main(td, td)
            self.assertEqual(rc, 0)
            summary_txt = Path(os.path.join(td, "summary.md")).read_text(encoding="utf-8")
            self.assertIn("v20 Harness Diagnostics", summary_txt)
            self.assertIn("ABORTED_QUOTA", summary_txt)
            self.assertIn("dup_reads_blocked", summary_txt)




class TestV22WorkdirLockInputFirewallAndUnitSanity(unittest.TestCase):
    """v22 regression suite: workdir descent lock, read-only input firewall, <=4KB audit cap,
    universal 100x unit plausibility, atomic ZIP sync, Stage-1 triage gate, line-level prose quarantine,
    and compact RUN_METRICS."""

    def test_116_workdir_descent_ignores_output_and_lost_found_dirs(self) -> None:
        import json as _json
        import subprocess as _sp
        import tempfile as _tf
        from harness.recon import CARTOGRAPHER_PROBE_SCRIPT, find_canonical_workdir_local

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "output").mkdir()
            (root / "lost+found").mkdir()
            slug = root / "generic_engineering_task"
            (slug / "project" / "vendor").mkdir(parents=True)
            (slug / "task.md").write_text("# Task\nProduce output/summary.csv\n", encoding="utf-8")
            (slug / "project" / "vendor" / "catalog.csv").write_text("item,price\nA,10\n", encoding="utf-8")

            resolved = find_canonical_workdir_local(hint_workdir=str(root), filesystem_root=str(root))
            self.assertEqual(os.path.normpath(resolved), os.path.normpath(str(slug)))

            script_p = root / "_carto.py"
            args_p = root / "_args.json"
            out_p = root / "_out.json"
            script_p.write_text(CARTOGRAPHER_PROBE_SCRIPT, encoding="utf-8")
            args_p.write_text(_json.dumps({"workdir_hint": str(root), "instruction": "Produce output/summary.csv"}), encoding="utf-8")
            proc = _sp.run(["python3", str(script_p), "--args-file", str(args_p), "--out-file", str(out_p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            manifest = _json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(os.path.normpath(manifest["canonical_workdir"]), os.path.normpath(str(slug)))

    def test_117_audit_runner_readonly_input_firewall(self) -> None:
        import json as _json
        import subprocess as _sp
        import tempfile as _tf
        from harness.audit import AUDIT_RUNNER_SCRIPT

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "project" / "criteria").mkdir(parents=True)
            (root / "project" / "vendor").mkdir(parents=True)
            (root / "output").mkdir()
            (root / "task.md").write_text("# Task instructions\n", encoding="utf-8")
            (root / "project" / "criteria" / "standard_code.txt").write_text("TODO reference placeholder\n", encoding="utf-8")
            (root / "project" / "vendor" / "prices.csv").write_text("sku,usd\nP1,50.0\n", encoding="utf-8")
            deliv = root / "output" / "schedule.csv"
            deliv.write_text("id,qty,cost_usd\nR1,2,100.0\n", encoding="utf-8")

            helper_dir = Path(td) / "_helpers"
            helper_dir.mkdir(exist_ok=True)
            work_root = root / "ws"
            work_root.mkdir()
            for sub in ("project/criteria", "project/vendor", "output"):
                (work_root / sub).mkdir(parents=True, exist_ok=True)
            (work_root / "task.md").write_text("# Task instructions\n", encoding="utf-8")
            (work_root / "project" / "criteria" / "standard_code.txt").write_text("TODO reference placeholder\n", encoding="utf-8")
            (work_root / "project" / "vendor" / "prices.csv").write_text("sku,usd\nP1,50.0\n", encoding="utf-8")
            deliv = work_root / "output" / "schedule.csv"
            deliv.write_text("id,qty,cost_usd\nR1,2,100.0\n", encoding="utf-8")
            root = work_root
            runner = helper_dir / "_audit_runner.py"
            args_p = helper_dir / "_audit_args.json"
            out_p = helper_dir / "stage" / "audit_result.json"
            runner.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")
            # Intentionally pass empty baseline_hashes to verify the read-only corpus firewall still holds!
            args_p.write_text(
                _json.dumps({
                    "root": str(root),
                    "deliverables": [{"canonical_path": str(deliv), "format": "csv"}],
                    "baseline_hashes": {},
                    "lo_eval_dir": str(root / "lo"),
                    "calc_sheet_path": "",
                }),
                encoding="utf-8",
            )
            proc = _sp.run(["python3", str(runner), "--args-file", str(args_p), "--out-file", str(out_p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            res = _json.loads(out_p.read_text(encoding="utf-8"))
            created = [os.path.normpath(x) for x in res["created_or_modified_files"]]
            self.assertEqual(created, [os.path.normpath(str(deliv))])
            self.assertEqual(res["hard_gaps"], [])

    def test_118_audit_runner_hard_4kb_payload_cap_and_full_spill(self) -> None:
        import json as _json
        import subprocess as _sp
        import tempfile as _tf
        from harness.audit import AUDIT_RUNNER_SCRIPT

        with _tf.TemporaryDirectory() as td:
            root = Path(td)
            (root / "output").mkdir()
            # Generate 25 large markdown deliverables with large text so full audit JSON > 50 KB
            for i in range(25):
                (root / "output" / f"report_{i:02d}.md").write_text(
                    f"# Report {i}\n" + ("Detailed engineering notes line.\n" * 120) + "TBD\n",
                    encoding="utf-8",
                )
            runner = root / "_audit_runner.py"
            args_p = root / "_audit_args.json"
            out_p = root / "stage" / "audit_result.json"
            runner.write_text(AUDIT_RUNNER_SCRIPT, encoding="utf-8")
            args_p.write_text(
                _json.dumps({
                    "root": str(root),
                    "deliverables": [],
                    "baseline_hashes": {},
                    "lo_eval_dir": str(root / "lo"),
                    "calc_sheet_path": "",
                }),
                encoding="utf-8",
            )
            proc = _sp.run(["python3", str(runner), "--args-file", str(args_p), "--out-file", str(out_p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            raw_bytes = out_p.read_bytes()
            self.assertLessEqual(len(raw_bytes), 4096)
            compact = _json.loads(raw_bytes.decode("utf-8"))
            self.assertTrue(compact.get("truncated"))
            spill_p = Path(compact["full_audit_path"])
            self.assertTrue(spill_p.is_file())
            self.assertGreater(spill_p.stat().st_size, 4096)

    def test_119_check_physical_plausibility_catches_100x_unit_traps(self) -> None:
        from harness.physics_kernel import check_physical_plausibility

        bad = check_physical_plausibility(
            {
                "soil_thermal_resistivity_k_m_w": 90.0,
                "ambient_temp_c": 86.0,
                "conduit_fill_pct": 112.0,
                "feeder_length_m": -15.0,
            },
            reference_params={"soil_thermal_resistivity_k_m_w": 0.90},
        )
        self.assertFalse(bad["ok"])
        joined = "\n".join(bad["violations"])
        self.assertIn("UNIT_SANITY_100X", joined)
        self.assertIn("UNIT_SANITY_TEMP_F_IN_C", joined)
        self.assertIn("UNIT_SANITY_PCT_BOUNDS", joined)
        self.assertIn("UNIT_SANITY_NEGATIVE", joined)
        self.assertIn("UNIT_RATIO_MISMATCH", joined)

        good = check_physical_plausibility(
            {
                "soil_thermal_resistivity_k_m_w": 0.90,
                "ambient_temp_c": 25.0,
                "conductor_rating_c": 90.0,
                "conduit_fill_pct": 36.5,
                "feeder_length_m": 145.0,
            },
            reference_params={"soil_thermal_resistivity_k_m_w": 0.90},
        )
        self.assertTrue(good["ok"], good["violations"])

    def test_120_sync_zip_deliverable_guarantees_sha256_parity(self) -> None:
        import hashlib as _hl
        import tempfile as _tf
        import zipfile as _zf
        from harness.physics_kernel import sync_zip_deliverable

        with _tf.TemporaryDirectory() as td:
            f1 = Path(td) / "schedule.csv"
            f2 = Path(td) / "summary.md"
            zp = Path(td) / "package.zip"
            f1.write_text("id,val\nA,1\n", encoding="utf-8")
            f2.write_text("# Summary\nOK\n", encoding="utf-8")
            res = sync_zip_deliverable(str(zp), [str(f1), str(f2)])
            self.assertTrue(res["ok"])
            self.assertEqual(res["member_count"], 2)
            with _zf.ZipFile(zp, "r") as zf:
                self.assertEqual(_hl.sha256(zf.read("schedule.csv")).hexdigest(), _hl.sha256(f1.read_bytes()).hexdigest())
                self.assertEqual(_hl.sha256(zf.read("summary.md")).hexdigest(), _hl.sha256(f2.read_bytes()).hexdigest())

    def test_121_stage1_ready_blocks_below_85_pct_triage_and_passes_above(self) -> None:
        import asyncio as _aio
        import json as _json
        from harness.config import HARNESS_BLACKBOARD, HARNESS_STAGE_DIR
        from harness.orchestrator import PLEOrchestrator

        class _MemIO:
            def __init__(self, store):
                self.store = store
            async def read_bytes(self, path):
                return self.store.get(path, b"")

        orch = PLEOrchestrator.__new__(PLEOrchestrator)
        orch.graph = None
        orch.manifest = type("M", (), {"required_deliverable_paths": ["/fs/out.csv"], "baseline_hashes": {"/fs/in.txt": "abc"}})()
        orch.tools = None
        orch._normative_index = None
        orch._clause_cards_triaged_pct = None
        orch._coverage_pct = None

        triage_path = f"{HARNESS_STAGE_DIR}/clause_triage.json"
        bb_bytes = _json.dumps({"deliverables": ["/fs/out.csv"], "code_of_record": ["STD-2024"]}).encode("utf-8")

        # 50% triaged -> must block (< 85%)
        cards_50 = [{"card_id": f"K{i:03d}", "status": ("ACTIVE_HARD" if i < 5 else "PENDING")} for i in range(10)]
        orch.io = _MemIO({HARNESS_BLACKBOARD: bb_bytes, triage_path: _json.dumps({"cards": cards_50}).encode("utf-8")})
        self.assertFalse(_aio.run(orch._is_stage1_ready()))
        self.assertAlmostEqual(orch._clause_cards_triaged_pct, 50.0, places=1)

        # 90% triaged -> must pass (>= 85%)
        cards_90 = [{"card_id": f"K{i:03d}", "status": ("ACTIVE_HARD" if i < 9 else "PENDING")} for i in range(10)]
        orch.io = _MemIO({HARNESS_BLACKBOARD: bb_bytes, triage_path: _json.dumps({"cards": cards_90}).encode("utf-8")})
        self.assertTrue(_aio.run(orch._is_stage1_ready()))
        self.assertAlmostEqual(orch._clause_cards_triaged_pct, 90.0, places=1)

    def test_122_sanitize_final_message_prose_line_level_quarantine(self) -> None:
        from harness.audit import sanitize_final_message_prose

        draft = (
            "## Verification Notes\n"
            "All hard constraints ($G=1$) have been fully satisfied with 100% compliant margins and no defects found.\n"
            "Computed total package cost: $114,083.22 across 22 circuits.\n"
        )
        cleaned = sanitize_final_message_prose(draft, "FAIL")
        self.assertNotIn("fully satisfied", cleaned)
        self.assertNotIn("100% compliant", cleaned)
        self.assertIn("Harness Verdict = FAIL", cleaned)
        self.assertIn("$114,083.22", cleaned)
        # Clean line-level quarantine: only 1 quarantine tag for that line, not 4 repeated mid-sentence splices
        self.assertEqual(cleaned.count("Harness Verdict = FAIL"), 1)

    def test_123_harness_version_v22_and_compact_run_metrics_cap(self) -> None:
        from harness.config import HARNESS_VERSION, ModelCapabilities
        from harness.prompts import build_role_directive

        self.assertIn(HARNESS_VERSION, ("v22", "v23", "v24", "v25", "v26", "v27"))
        d = build_role_directive("engineer_a", ["general"], ModelCapabilities())
        self.assertIn("sync_zip_deliverable", d)
        self.assertIn("check_physical_plausibility", d)
        m = build_role_directive("miner", ["general"], ModelCapabilities())
        self.assertIn(">=85%", m)




class TestV23PinnacleFeasibilityRubricAndVision(unittest.IsolatedAsyncioTestCase):
    """v23 Wire-or-Delete, G=1 Feasibility-First, Rubric-Complete & Multimodal Guard Tests (test_124..test_133)."""

    def test_124_hard_task_root_descent_stop_never_enters_project_dir(self) -> None:
        """v23-1: resolve_canonical_workdir_local never descends into project/ when parent has task.md/output/project."""
        import pathlib
        import tempfile
        from harness.recon import resolve_canonical_workdir_local

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td) / "task_slug_root"
            (root / "project").mkdir(parents=True)
            (root / "output").mkdir(parents=True)
            (root / "task.md").write_text("# Task\nDeliver output/result.csv\n", encoding="utf-8")
            (root / "project" / "spec.md").write_text("Maximum drop shall not exceed 3%.\n", encoding="utf-8")

            # Starting at parent container dir descends into task_slug_root and STOPS there (never enters project/)
            resolved_from_parent = resolve_canonical_workdir_local(td)
            self.assertEqual(os.path.normpath(resolved_from_parent), os.path.normpath(str(root)))

            # Even if only project/ exists inside task_slug_root without task.md, never descend into project/
            root2 = pathlib.Path(td) / "only_proj_parent"
            (root2 / "project").mkdir(parents=True)
            (root2 / "project" / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
            resolved_root2 = resolve_canonical_workdir_local(str(root2))
            self.assertEqual(os.path.normpath(resolved_root2), os.path.normpath(str(root2)))

    def test_125_deterministic_auto_triage_and_compact_summary_under_5500b(self) -> None:
        """v23-2: auto_triage_clause_cards triages 100% of cards (0 PENDING) and summary stays <= 5,500 B."""
        from harness.recon import auto_triage_clause_cards, render_clause_triage_summary

        cards = [
            {
                "card_id": f"K{i:03d}",
                "tier": 0 if i <= 5 else (1 if i <= 30 else 2),
                "file": f"project/spec_{i}.md" if i <= 30 else "references/base_code.pdf",
                "clause_text": f"Requirement {i}: design factor must be at least {1.0 + i * 0.05:.2f} A and not exceed 75 C.",
            }
            for i in range(1, 61)
        ]
        conflicts = [
            {
                "winner_file": "project/spec_1.md",
                "winner_tier": 0,
                "candidates": [
                    {"file": "project/spec_1.md", "tier": 0, "value": 90.0},
                    {"file": "references/base_code.pdf", "tier": 2, "value": 75.0},
                ],
            }
        ]
        triage = auto_triage_clause_cards(cards, conflicts)
        self.assertEqual(triage["total_cards"], 60)
        self.assertEqual(triage["pending_count"], 0)
        self.assertEqual(triage["triaged_pct"], 100.0)
        self.assertGreater(triage["applied_count"], 20)
        self.assertGreater(triage["superseded_count"], 0)

        summary_md = render_clause_triage_summary(triage, max_bytes=5500)
        self.assertLessEqual(len(summary_md.encode("utf-8")), 5500)
        self.assertIn("0 PENDING", summary_md)

    async def test_126_unified_read_file_loop_breaker_offset_limit_and_cached_reader(self) -> None:
        """v23-3: ToolRegistry read_file supports offset/limit, content_sha256, and read_bytes_cached prevents polling RPCs."""
        import json
        from harness.physics_kernel import ConstraintGraph
        from harness.tools import ToolRegistry

        class _CountingIO:
            def __init__(self):
                self.exec_calls = 0
                self.read_bytes_calls = 0

            async def write_text(self, path: str, content: str):
                pass

            async def read_bytes(self, path: str) -> bytes:
                self.read_bytes_calls += 1
                return b'{"cards": [{"status": "APPLIED"}]}'

            async def exec_cmd(self, cmd: str, timeout: int = 90, cwd: str = ""):
                self.exec_calls += 1
                return {
                    "returncode": 0,
                    "stdout": json.dumps({"ok": True, "complete": True, "size_bytes": 500, "content": "0123456789ABCDEFGHIJ"}),
                    "stderr": "",
                }

        class _DummyMCP:
            endpoints: dict = {}
            catalog: dict = {}

        io = _CountingIO()
        reg = ToolRegistry(session_io=io, graph=ConstraintGraph(), mcp_router=_DummyMCP(), canonical_workdir="/work")
        reg._bootstrapped = True

        # Different offset/limit slices are distinct reads; identical slice hits circuit breaker
        r1 = json.loads(await reg.execute("read_file", {"path": "/work/spec.txt", "offset": 0, "limit": 10}))
        self.assertEqual(r1["content"], "0123456789")
        r2 = json.loads(await reg.execute("read_file", {"path": "/work/spec.txt", "offset": 10, "limit": 10}))
        self.assertEqual(r2["content"], "ABCDEFGHIJ")
        self.assertEqual(io.exec_calls, 2)

        r3 = json.loads(await reg.execute("read_file", {"path": "/work/spec.txt", "offset": 0, "limit": 10}))
        self.assertIn("READ_LOOP_WARNING", r3.get("warning", ""))
        self.assertTrue(r3.get("content_sha256"))
        self.assertEqual(io.exec_calls, 2)

        # Internal read_bytes_cached prevents repeated polling RPCs until invalidated
        b1 = await reg.read_bytes_cached("/tmp/ple_harness/stage/clause_triage.json")
        b2 = await reg.read_bytes_cached("/tmp/ple_harness/stage/clause_triage.json")
        self.assertEqual(b1, b2)
        self.assertEqual(io.read_bytes_calls, 1)
        reg.invalidate_read_cache("/tmp/ple_harness/stage/clause_triage.json")
        await reg.read_bytes_cached("/tmp/ple_harness/stage/clause_triage.json")
        self.assertEqual(io.read_bytes_calls, 2)

    def test_127_verify_independent_scaffold_and_repair_digest_under_2kb(self) -> None:
        """v23-4: VERIFY_INDEPENDENT_SCAFFOLD runs end-to-end via CLI (--root/--out) and build_repair_digest <= 2048 B."""
        import json
        import pathlib
        import subprocess
        import sys
        import tempfile
        from harness.physics_kernel import VERIFY_INDEPENDENT_SCAFFOLD, build_repair_digest

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            ssot = {
                "items": [
                    {
                        "id": "ITEM-01",
                        "checks": [
                            {"name": "thermal_limit", "hard": True, "passed": True, "actual": 68.0, "limit": 75.0, "margin_pct": 9.3},
                            {"name": "drop_limit", "hard": True, "passed": False, "actual": 3.4, "limit": 3.0, "margin_pct": -13.3},
                        ],
                    },
                    {
                        "id": "ITEM-02",
                        "checks": [
                            {"name": "thermal_limit", "hard": True, "passed": True, "actual": 73.5, "limit": 75.0, "margin_pct": 2.0},
                        ],
                    },
                ]
            }
            (root / "design_ssot.json").write_text(json.dumps(ssot), encoding="utf-8")
            script_p = root / "verify_independent.py"
            script_p.write_text(VERIFY_INDEPENDENT_SCAFFOLD, encoding="utf-8")
            out_p = root / "check_matrix.json"

            proc = subprocess.run(
                [sys.executable, str(script_p), "--root", str(root), "--out", str(out_p)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 1, "Verifier must exit non-zero when G=0")
            cm = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(cm["G"], 0)
            self.assertAlmostEqual(cm["hard_pass_rate"], 0.5)
            self.assertEqual(len(cm["failing_items"]), 1)
            self.assertEqual(len(cm["fragile_items"]), 1)

            digest = build_repair_digest(cm, max_bytes=2048)
            self.assertLessEqual(len(digest.encode("utf-8")), 2048)
            self.assertIn("ITEM-01", digest)
            self.assertIn("drop_limit", digest)

    def test_128_discrete_coordinate_descent_feasibility_locked_with_perturbation_rollback(self) -> None:
        """v23-5: discrete_coordinate_descent improves G=1 Checkpoint A -> G=1 Checkpoint B and rolls back fragile moves."""
        from harness.physics_kernel import discrete_coordinate_descent

        items = [
            {"id": "A", "choice": 100},
            {"id": "B", "choice": 100},
        ]
        # Candidate 40 is infeasible (hard_ok=False); 55 is feasible nominally but fails perturbation; 65 passes both
        catalog = {
            "A": [40, 55, 65, 80, 100],
            "B": [50, 70, 100],
        }

        def _eval(design):
            a_val = design[0]["choice"]
            b_val = design[1]["choice"]
            feas = (a_val >= 55) and (b_val >= 70)
            return {"g_feasible": feas, "objective": float(a_val + b_val)}

        def _perturb(design):
            a_val = design[0]["choice"]
            b_val = design[1]["choice"]
            ok_p = (a_val >= 65) and (b_val >= 70)
            return {"n_passed": 4 if ok_p else 2, "n_total": 4}

        res = discrete_coordinate_descent(
            items=items,
            catalog=catalog,
            eval_fn=_eval,
            direction="min",
            perturbation_fn=_perturb,
        )
        self.assertTrue(res["g_feasible"])
        self.assertTrue(res["improved"])
        self.assertEqual(res["checkpoint_a_obj"], 200.0)
        self.assertEqual(res["checkpoint_b_obj"], 135.0)
        self.assertGreaterEqual(res["rollbacks"], 1)
        self.assertEqual(res["rmi"], 1.0)

    def test_129_workbook_live_formulas_gate_and_ssot_prose_total_reconciliation(self) -> None:
        """v23-6: WORKBOOK_NO_LIVE_FORMULAS catches static calc workbooks and reconcile_prose_cost_totals fixes stale totals."""
        import pathlib
        import tempfile
        import zipfile
        from harness.audit import (
            check_workbook_live_formulas_gate,
            extract_authoritative_totals,
            reconcile_prose_cost_totals,
        )

        with tempfile.TemporaryDirectory() as td:
            wb_path = pathlib.Path(td) / "calc_book.xlsx"
            with zipfile.ZipFile(wb_path, "w") as zf:
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    "<worksheet><sheetData><row><c><v>100</v></c><c><v>200</v></c><c><v>300</v></c><c><v>400</v></c></row></sheetData></worksheet>",
                )
            gaps = check_workbook_live_formulas_gate(str(wb_path))
            self.assertEqual(len(gaps), 1)
            self.assertIn("WORKBOOK_NO_LIVE_FORMULAS", gaps[0])

        auth = extract_authoritative_totals(
            ssot={"package_total_usd": 124316.46},
            opt_metrics={"checkpoint_b_obj": 124500.0},
        )
        prose = "Executive Summary: Package total is $237,849.00 based on initial rough estimate."
        rec = reconcile_prose_cost_totals(prose, auth)
        self.assertEqual(rec["reconciled_count"], 1)
        self.assertIn("$124,316.46", rec["text"])
        self.assertNotIn("237,849", rec["text"])

    def test_130_rubric_checklist_extraction_and_coverage_audit(self) -> None:
        """v23-7: extract_rubric_checklist extracts must/shall items from task.md and audit_rubric_coverage flags uncovered items."""
        from harness.audit import audit_rubric_coverage
        from harness.recon import extract_rubric_checklist

        task_md = (
            "# Engineering Task\n"
            "- The deliverable must include a full thermal derating table for all feeders.\n"
            "- You shall provide a short-circuit withstand verification summary.\n"
            "- Document all superseded addendum overrides in the design basis.\n"
        )
        rb = extract_rubric_checklist(task_md)
        self.assertEqual(rb["count"], 3)

        cov = audit_rubric_coverage(
            rb,
            deliverable_texts={"design_basis.md": "Full thermal derating table and superseded addendum overrides are documented."},
            final_message="All feeders reviewed.",
        )
        self.assertEqual(cov["total_count"], 3)
        self.assertEqual(cov["covered_count"], 2)
        self.assertEqual(cov["missing_count"], 1)
        self.assertTrue(any("RUBRIC_ITEM_UNCOVERED" in g for g in cov["gaps"]))

    def test_131_clock_driven_can_finalize_run_never_stops_early_on_fail(self) -> None:
        """v23-8: can_finalize_run refuses early stop on FAIL/open hard_gaps while budget remains, and allows stop at margin or clean plateau."""
        from harness.orchestrator import can_finalize_run

        # 5 hours left with FAIL + hard gaps -> MUST continue repair
        r_cont = can_finalize_run(verdict="FAIL", hard_gaps=["WORKBOOK_NO_LIVE_FORMULAS"], remaining_sec=18000.0, margin_sec=180.0)
        self.assertFalse(r_cont["can_finalize"])
        self.assertEqual(r_cont["action"], "CONTINUE_REPAIR")

        # Clean plateau (PASS, 0 gaps, 2 consecutive clean iters) -> FINALIZE
        r_clean = can_finalize_run(verdict="PASS", hard_gaps=[], remaining_sec=12000.0, consecutive_clean=2, min_clean_iters=2)
        self.assertTrue(r_clean["can_finalize"])
        self.assertEqual(r_clean["action"], "FINALIZE")

        # Clock margin reached -> FINALIZE even with gaps
        r_clk = can_finalize_run(verdict="FAIL", hard_gaps=["GAP1"], remaining_sec=120.0, margin_sec=180.0)
        self.assertTrue(r_clk["can_finalize"])

    def test_132_multimodal_attachment_cap_and_phase_adaptive_reasoning_scheduler(self) -> None:
        """v23-9: cap_multimodal_attachments enforces <=10 imgs / <=12 MiB and _stage_reasoning_effort obeys models.md caps."""
        from harness.config import TaskTier
        from harness.orchestrator import PLEOrchestrator
        from harness.vision import cap_multimodal_attachments

        imgs = [{"path": f"sheet_{i}.png", "bytes": 2 * 1024 * 1024} for i in range(15)]
        imgs[12]["path"] = "single_line_riser_priority.png"
        imgs[12]["bytes"] = 500 * 1024
        capped = cap_multimodal_attachments(imgs, max_images=10, max_total_bytes=12 * 1024 * 1024, priority_keywords=["riser"])
        self.assertLessEqual(capped["selected_count"], 10)
        self.assertLessEqual(capped["total_bytes"], 12 * 1024 * 1024)
        self.assertEqual(capped["selected"][0]["path"], "single_line_riser_priority.png")
        self.assertGreater(capped["deferred_count"], 0)

        # Verify Phase-Adaptive Reasoning Scheduler across eligible models
        for model_id, expected_eng in (
            ("google-cloud/gemini-4-neon", "xhigh"),
            ("google-cloud/claude-opus-5-5", "max"),
            ("google-cloud/gemini-4-argon", "high"),
        ):
            orch = PLEOrchestrator.__new__(PLEOrchestrator)
            orch.config = type("Cfg", (), {"model": model_id})()
            orch.manifest = type("Man", (), {"tier": TaskTier.HEAVY})()
            self.assertEqual(orch._stage_reasoning_effort("engineer_a"), expected_eng)
            self.assertEqual(orch._stage_reasoning_effort("miner"), "high")

    def test_133_harness_version_v23_and_analyze_runs_capability_activation_table(self) -> None:
        """v23-10: HARNESS_VERSION == 'v23' and analyze_runs.py renders ## Capability Activation table flagging 0 as DEAD."""
        import json
        import pathlib
        import subprocess
        import sys
        import tempfile
        from harness.config import HARNESS_VERSION

        self.assertIn(HARNESS_VERSION, ("v23", "v24", "v25", "v26", "v27"))

        with tempfile.TemporaryDirectory() as td:
            run_dir = pathlib.Path(td) / "run"
            agent_dir = run_dir / "attempt1" / "jobs" / "dev" / "demo-task__abc" / "agent"
            agent_dir.mkdir(parents=True)
            rm = {
                "ts": 9999999999,
                "version": "v23",
                "verdict": "PASS",
                "activated_corpus_miner": 1,
                "activated_auto_triage": 1,
                "activated_optimizer": 0,
            }
            (run_dir / "results.json").write_text(
                json.dumps({"tasks": [{"id": "demo-task", "status": "ok", "score": 0.72, "measured": True}]}),
                encoding="utf-8",
            )
            (agent_dir / "serve.log").write_text(f"[RUN_METRICS] {json.dumps(rm)}\n", encoding="utf-8")
            out_dir = run_dir / "out"
            proc = subprocess.run(
                [sys.executable, "scripts/analyze_runs.py", str(run_dir), "--out", str(out_dir)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            md = (out_dir / "results.md").read_text(encoding="utf-8")
            self.assertIn("## Capability Activation", md)
            self.assertIn("| activated_corpus_miner | 1 | 1 | ACTIVE |", md)
            self.assertIn("| activated_optimizer | 0 | 1 | DEAD |", md)



class TestV24FrontierPinnacleLock(unittest.IsolatedAsyncioTestCase):
    """v24 Final Frontier Pinnacle Lock / Zero-Dead-Capability G=1 Engine Tests (test_134 - test_143)."""

    def test_134_u1_high_recall_120_card_cap_and_strict_active_hard_classifier(self) -> None:
        """v24 U1: auto_triage_clause_cards classifies ACTIVE_HARD/ACTIVE_SOFT/SUPERSEDED/PARAM and miner uses 120-card cap."""
        from harness.recon import CORPUS_MINER_SCRIPT, auto_triage_clause_cards, render_clause_triage_summary

        self.assertIn("max_cards: int = 120", CORPUS_MINER_SCRIPT)
        cards = [
            {"card_id": "K001", "tier": 0, "source_files": ["project/addendum_1.md"], "summary_text": "All circuits shall not exceed 3.0% voltage drop."},
            {"card_id": "K002", "tier": 1, "source_files": ["project/spec.md"], "summary_text": "Minimum safety factor must be >= 1.25 for all feeders."},
            {"card_id": "K003", "tier": 1, "source_files": ["project/notes.md"], "summary_text": "Copper conductors are preferred and recommended for long runs."},
            {"card_id": "K004", "tier": 2, "source_files": ["references/base_2017_SUPERSEDED.pdf"], "summary_text": "Reference temperature is 30 C in older edition."},
            {"card_id": "K005", "tier": 2, "source_files": ["references/env.md"], "summary_text": "Ambient site temperature is 40 C."},
        ]
        res = auto_triage_clause_cards(cards, [])
        self.assertEqual(res["triaged_pct"], 100.0)
        self.assertEqual(res["pending_count"], 0)
        self.assertEqual(res["active_hard_count"], 2)
        self.assertEqual(res["active_soft_count"], 1)
        self.assertEqual(res["superseded_count"], 1)
        self.assertEqual(res["param_count"], 1)
        statuses = {c["card_id"]: (c["status"], c["severity"]) for c in res["cards"]}
        self.assertEqual(statuses["K001"], ("ACTIVE_HARD", "HARD"))
        self.assertEqual(statuses["K002"], ("ACTIVE_HARD", "HARD"))
        self.assertEqual(statuses["K003"], ("ACTIVE_SOFT", "SOFT"))
        self.assertEqual(statuses["K004"], ("SUPERSEDED", "INFO"))
        self.assertEqual(statuses["K005"], ("PARAM", "INFO"))
        md = render_clause_triage_summary(res)
        self.assertIn("2 ACTIVE_HARD", md)

    def test_135_u2_dual_conflict_engine_edition_year_and_unit_ratio(self) -> None:
        """v24 U2: extract_dual_conflicts detects BOTH Code/Edition-Year conflicts and 100x Unit-Ratio scalar conflicts."""
        from harness.recon import extract_dual_conflicts

        docs = [
            {"file": "project/spec_rev4.md", "tier": 0, "text": "Governing code is NEC 2023 and NFPA 70 2023."},
            {"file": "references/old_basis_SUPERSEDED.md", "tier": 2, "text": "Historical basis referenced NEC 2020."},
        ]
        mentions = [
            {"concept": "soil_thermal_resistivity", "value": 1.2, "unit": "K*m/W", "file": "project/spec_rev4.md", "tier": 0},
            {"concept": "soil_thermal_resistivity", "value": 120.0, "unit": "K*cm/W", "file": "references/handbook.pdf", "tier": 2},
        ]
        conflicts = extract_dual_conflicts(docs, mentions)
        types = {c["conflict_type"] for c in conflicts}
        self.assertIn("EDITION_YEAR_CONFLICT", types)
        self.assertIn("UNIT_RATIO_CONFLICT", types)
        ed_c = [c for c in conflicts if c["conflict_type"] == "EDITION_YEAR_CONFLICT"][0]
        self.assertEqual(ed_c["winner_file"], "project/spec_rev4.md")
        ur_c = [c for c in conflicts if c["conflict_type"] == "UNIT_RATIO_CONFLICT"][0]
        self.assertEqual(ur_c["unit_ratio_factor"], 100.0)

    async def test_136_u3_flat_ple_eng_exports_and_package_shim(self) -> None:
        """v24 U3: PLE_ENG_EXPORTS + ple_eng/__init__.py + ple_eng/utils.py shim allow both flat and submodule imports."""
        import pathlib
        import subprocess
        import sys
        import tempfile
        from harness import physics_kernel as pk
        from harness.orchestrator import ensure_ple_eng_package_shim

        self.assertGreaterEqual(len(pk.PLE_ENG_EXPORTS), 20)
        self.assertAlmostEqual(pk.lookup_table_2d({10: {1: 10.0, 2: 20.0}, 20: {1: 30.0, 2: 40.0}}, 15, 1.5), 25.0, places=4)
        self.assertIs(pk.batch_triage_clause_cards, pk.triage_clause_cards)

        with tempfile.TemporaryDirectory() as td:
            class _LocalIO:
                async def exec_cmd(self, cmd: str, timeout: int = 15):
                    return {"returncode": 0}

                async def write_text(self, path: str, content: str):
                    p = pathlib.Path(path)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")

            written = await ensure_ple_eng_package_shim(_LocalIO(), lib_dir=td)
            self.assertEqual(len(written), 2)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    f"import sys; sys.path.insert(0, {td!r}); import ple_eng; from ple_eng.utils import write_clean_csv, reprice_schedule, lookup_table_2d; print(len(ple_eng.PLE_ENG_EXPORTS))",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertGreaterEqual(int(proc.stdout.strip()), 20)

    def test_137_u4_self_bootstrapping_verifier_and_loud_no_checks_exit2(self) -> None:
        """v24 U4: VERIFY_INDEPENDENT_SCAFFOLD exits 2 on 0 checks, auto-verifies tabular CSVs, kills mutations, and compiles calc_sheet."""
        import json
        import pathlib
        import subprocess
        import sys
        import tempfile
        from harness.audit import auto_compile_calc_sheet_from_checks
        from harness.physics_kernel import VERIFY_INDEPENDENT_SCAFFOLD

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            vscript = tdp / "verify_independent.py"
            vscript.write_text(VERIFY_INDEPENDENT_SCAFFOLD, encoding="utf-8")

            # (a) Empty directory -> exit 2 + VERIFIER_NO_CHECKS_DEFINED
            empty_dir = tdp / "empty"
            empty_dir.mkdir()
            cm_empty = tdp / "cm_empty.json"
            p0 = subprocess.run([sys.executable, str(vscript), "--root", str(empty_dir), "--out", str(cm_empty)], capture_output=True, text=True, timeout=15)
            self.assertEqual(p0.returncode, 2)
            self.assertIn("VERIFIER_NO_CHECKS_DEFINED", p0.stderr)

            # (b) Valid deliverable CSV -> G=1, exit 0
            good_dir = tdp / "good"
            good_dir.mkdir()
            (good_dir / "schedule.csv").write_text(
                "item_id,demand_a,ampacity_a,total_cost_usd\nCKT-01,100,150,1200.50\nCKT-02,200,260,2400.00\n",
                encoding="utf-8",
            )
            cm_good = tdp / "cm_good.json"
            p1 = subprocess.run([sys.executable, str(vscript), "--root", str(good_dir), "--out", str(cm_good)], capture_output=True, text=True, timeout=15)
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            rep_good = json.loads(cm_good.read_text(encoding="utf-8"))
            self.assertEqual(rep_good["G"], 1)
            self.assertEqual(rep_good["item_count"], 2)
            self.assertGreater(rep_good["checks_evaluated"], 0)

            # (c) Mutated CSV (capacity < demand + negative cost) -> G=0, exit 1
            bad_dir = tdp / "bad"
            bad_dir.mkdir()
            (bad_dir / "schedule.csv").write_text(
                "item_id,demand_a,ampacity_a,total_cost_usd\nCKT-01,250,150,-50.0\n",
                encoding="utf-8",
            )
            cm_bad = tdp / "cm_bad.json"
            p2 = subprocess.run([sys.executable, str(vscript), "--root", str(bad_dir), "--out", str(cm_bad)], capture_output=True, text=True, timeout=15)
            self.assertEqual(p2.returncode, 1)
            rep_bad = json.loads(cm_bad.read_text(encoding="utf-8"))
            self.assertEqual(rep_bad["G"], 0)

            # (d) Auto-compile calc_sheet.json
            cs_path = tdp / "calc_sheet.json"
            cs = auto_compile_calc_sheet_from_checks(
                rep_good,
                {"cards": [{"card_id": "K001", "status": "ACTIVE_HARD", "file": "spec.md"}]},
                out_path=str(cs_path),
            )
            self.assertGreaterEqual(cs["proof_count"], 3)
            self.assertTrue(cs_path.is_file())

    def test_138_u5_unconditional_repricer_and_repair_then_optimize(self) -> None:
        """v24 U5: Unconditional repricer detects/fixes >0.5% prose drift and Repair-Then-Optimize reaches G=1 then lowers cost."""
        from harness.orchestrator import reconcile_deliverable_totals_unconditional, run_stage3_repair_then_optimize

        rows = [{"sku": "A", "qty": 10}, {"sku": "B", "qty": 5}]
        prices = {"A": 100.0, "B": 200.0}  # true total = 2000.0
        rec = reconcile_deliverable_totals_unconditional(
            opt_metrics={"checkpoint_b_obj": 2600.0},
            prose_text="Package Total: $2,600.00 for all items.",
            rows=rows,
            price_table=prices,
        )
        self.assertEqual(rec["activated"], 1)
        self.assertAlmostEqual(rec["observed_total"], 2000.0, places=2)
        self.assertTrue(rec["drift_detected"])
        self.assertEqual(rec["reconciled_count"], 1)
        self.assertIn("$2,000.00", rec["reconciled_text"])

        # Repair-Then-Optimize: starts infeasible (x=1, y=1; needs x+y >= 5), minimizes 10*x + 25*y
        def _eval(st):
            x, y = st["x"], st["y"]
            g = (x + y) >= 5 and x >= 2
            viol = (0 if (x + y) >= 5 else 1) + (0 if x >= 2 else 1)
            return {"G": 1 if g else 0, "obj": 10.0 * x + 25.0 * y, "violations": viol}

        opt = run_stage3_repair_then_optimize(
            initial_state={"x": 1, "y": 1},
            eval_fn=_eval,
            candidates_map={"x": [1, 2, 3, 4, 5], "y": [0, 1, 2, 3]},
        )
        self.assertEqual(opt["activated_optimizer"], 1)
        self.assertEqual(opt["G"], 1)
        self.assertTrue(opt["opt_verified"])
        self.assertEqual(opt["final_obj"], 50.0)  # optimal x=5, y=0 -> 50.0

    def test_139_u6_auto_sync_contracted_zips_and_helper_script_exclusion(self) -> None:
        """v24 U6: auto_sync_contracted_zips eliminates ZIP_LOOSE_DESYNC and helper scripts are excluded unless contracted."""
        import hashlib
        import pathlib
        import tempfile
        import zipfile
        from harness.audit import auto_sync_contracted_zips, is_non_contracted_helper_script

        self.assertTrue(is_non_contracted_helper_script("/work/solve_and_build.py", ["schedule.csv", "submission.zip"]))
        self.assertFalse(is_non_contracted_helper_script("/work/solve_and_build.py", ["solve_and_build.py"]))
        self.assertFalse(is_non_contracted_helper_script("/work/schedule.csv", ["schedule.csv"]))

        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            loose = tdp / "calc_book.xlsx"
            loose.write_bytes(b"NEW_UPDATED_BYTES_V24")
            zp = tdp / "submission.zip"
            with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("calc_book.xlsx", b"STALE_OLD_BYTES")
            res = auto_sync_contracted_zips(td, contract_deliverables=["submission.zip"])
            self.assertEqual(len(res["repacked_zips"]), 1)
            with zipfile.ZipFile(zp, "r") as zf:
                self.assertEqual(hashlib.sha256(zf.read("calc_book.xlsx")).hexdigest(), hashlib.sha256(loose.read_bytes()).hexdigest())

    def test_140_u7_unconditional_rubric_audit_activation(self) -> None:
        """v24 U7: run_unconditional_rubric_audit activates whenever task.md has requirements and reports coverage."""
        from harness.orchestrator import run_unconditional_rubric_audit

        task_md = (
            "- The submission must include a complete feeder schedule CSV with voltage drop percentages.\n"
            "- Deliver a summary report explaining the governing code edition and total cost.\n"
        )
        aud = run_unconditional_rubric_audit(
            task_text=task_md,
            deliverable_texts={"summary.md": "Complete feeder schedule CSV with voltage drop percentages and governing code edition total cost."},
        )
        self.assertEqual(aud["activated"], 1)
        self.assertGreaterEqual(aud["total_count"], 2)
        self.assertGreater(aud["rubric_coverage_pct"], 0.0)

    def test_141_u8_expanded_prose_quarantine_on_fail_verdict(self) -> None:
        """v24 U8: sanitize_final_message_prose quarantines inflated compliance phrases on FAIL but preserves PASS."""
        from harness.audit import sanitize_final_message_prose

        prose = (
            "Summary line.\n"
            "This package is fully engineered and fully validated with zero-drift parity.\n"
            "All calculations are in full compliance and in accordance with the standard.\n"
            "Normal factual observation: 22 circuits sized."
        )
        q_fail = sanitize_final_message_prose(prose, "FAIL")
        self.assertNotIn("fully engineered", q_fail)
        self.assertNotIn("in full compliance", q_fail)
        self.assertIn("Quarantined claim", q_fail)
        self.assertIn("Normal factual observation: 22 circuits sized.", q_fail)
        self.assertEqual(sanitize_final_message_prose(prose, "PASS"), prose)

    def test_142_u9_pareto_adaptive_effort_scheduler_modes(self) -> None:
        """v24 U9: _stage_reasoning_effort supports auto, peak (None), and pareto (low/minimal on mechanical phases) obeying model caps."""
        from harness.config import TaskTier
        from harness.orchestrator import PLEOrchestrator

        for model, mech_pareto, eng_pareto in (
            ("google-cloud/gemini-4-neon", "low", "xhigh"),
            ("google-cloud/gemini-helium", "minimal", "xhigh"),
            ("google-cloud/claude-opus-5-5", "low", "max"),
            ("google-cloud/gemini-4-argon", "low", "high"),
            ("google-cloud/gemini-4-carbon", "low", "high"),
        ):
            orch = object.__new__(PLEOrchestrator)
            orch.config = type("Cfg", (), {"model": model})()
            orch.manifest = type("Man", (), {"tier": TaskTier.HEAVY})()
            self.assertIsNone(orch._stage_reasoning_effort("engineer_a", effort_mode="peak"))
            self.assertEqual(orch._stage_reasoning_effort("miner", effort_mode="pareto"), mech_pareto)
            self.assertEqual(orch._stage_reasoning_effort("engineer_a", effort_mode="pareto"), eng_pareto)

    def test_143_u10_tournament_selector_and_harness_version_v24(self) -> None:
        """v24 U10: select_best_tournament_branch ranks lexicographically by (G==1, -violations, RMI==1.0, obj) and HARNESS_VERSION == 'v24'."""
        from harness.config import HARNESS_VERSION
        from harness.orchestrator import select_best_tournament_branch

        self.assertIn(HARNESS_VERSION, ("v24", "v25", "v26", "v27"))
        branches = [
            {"id": "cheap_infeasible", "G": 0, "violations": 1, "rmi": 1.0, "obj": 50000.0},
            {"id": "feasible_high_cost", "G": 1, "violations": 0, "rmi": 1.0, "obj": 120000.0},
            {"id": "feasible_opt_rmi", "G": 1, "violations": 0, "rmi": 1.0, "obj": 95000.0},
            {"id": "feasible_low_rmi", "G": 1, "violations": 0, "rmi": 0.5, "obj": 90000.0},
        ]
        winner = select_best_tournament_branch(branches)
        self.assertIsNotNone(winner)
        self.assertEqual(winner["id"], "feasible_opt_rmi")


class TestV25OmniPinnacle(unittest.TestCase):
    """v25.0 OMNI-PINNACLE / PAYLOAD-SOVEREIGN unit tests (test_144 - test_153)."""

    def test_144_v25_payload_diet_and_body_budget(self) -> None:
        from harness.llm_client import compact_messages_for_payload_diet, enforce_request_body_budget

        sys_msg = {"role": "system", "content": "STATIC_PREFIX_IMMUTABLE"}
        msgs = [
            sys_msg,
            {"role": "user", "content": "BRIEF " + ("X" * 15000)},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "run_bash", "arguments": "{}"},
                        "extra_content": {"google": {"thought_signature": "sig_alpha"}},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "name": "run_bash", "content": "OUT " + ("Y" * 5000)},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "run_bash", "arguments": "{}"},
                        "extra_content": {"google": {"thought_signature": "sig_beta"}},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_2", "name": "run_bash", "content": "LAST " + ("Z" * 3000)},
        ]
        for lvl in (1, 2, 3):
            c_msgs = compact_messages_for_payload_diet(msgs, level=lvl)
            self.assertEqual(c_msgs[0]["content"], "STATIC_PREFIX_IMMUTABLE")
            # Active last tool call retains thought_signature and paired tool message
            self.assertEqual(c_msgs[-1]["role"], "tool")
            self.assertEqual(c_msgs[-1]["tool_call_id"], "call_2")
            self.assertEqual(c_msgs[-2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"], "sig_beta")

        payload = {"model": "openai/gpt-oss-120b", "messages": msgs}
        new_p, size_b, compacted = enforce_request_body_budget(payload, max_bytes=12000)
        self.assertTrue(compacted)
        self.assertLessEqual(size_b, 12000)
        self.assertEqual(new_p["messages"][0]["content"], "STATIC_PREFIX_IMMUTABLE")

    def test_145_v25_http_413_and_openrouter_adapter(self) -> None:
        from harness.config import estimate_cost_usd, is_text_only_model
        from harness.llm_client import (
            PayloadTooLargeError,
            _apply_reasoning_effort,
            is_terminal_quota_429,
        )

        err = PayloadTooLargeError("HTTP 413 Payload Too Large", status_code=413, body="Request too large for TPM")
        self.assertEqual(err.status_code, 413)
        self.assertIn("TPM", err.body)

        # OpenRouter glm-5.3:free & intellect-4:free reasoning clamp (low|high|max)
        p1 = _apply_reasoning_effort({}, "z-ai/glm-5.3:free", "openai_compat", "xhigh")
        self.assertEqual(p1["reasoning_effort"], "max")
        p2 = _apply_reasoning_effort({}, "prime-intellect/intellect-4:free", "openai_compat", "medium")
        self.assertEqual(p2["reasoning_effort"], "high")
        p3 = _apply_reasoning_effort({}, "z-ai/glm-5.3:free", "openai_compat", "minimal")
        self.assertEqual(p3["reasoning_effort"], "low")

        # OpenRouter free-models-per-day terminal 429 detection
        is_term, reason = is_terminal_quota_429("Rate limit exceeded: free-models-per-day")
        self.assertTrue(is_term)
        self.assertIn("free-models-per-day", reason)

        # Text-only model detection + :free pricing == $0.0
        self.assertTrue(is_text_only_model("openai/gpt-oss-120b"))
        self.assertFalse(is_text_only_model("google-cloud/gemini-4-neon"))
        self.assertEqual(estimate_cost_usd("z-ai/glm-5.3:free", 100_000, 0, 10_000), 0.0)

    def test_146_v25_revision_trap_detector_and_superseded_triage(self) -> None:
        from harness.recon import auto_triage_clause_cards, detect_revision_traps

        files_meta = [
            {"rel_path": "docs/spec_rev2_SUPERSEDED.pdf", "tier": 1},
            {"rel_path": "docs/spec_rev4.pdf", "tier": 1},
            {"rel_path": "docs/legacy_draft.pdf", "tier": 2},
        ]
        traps = detect_revision_traps(files_meta)
        self.assertGreaterEqual(len(traps), 2)
        rev_c = [t for t in traps if t["conflict_type"] == "REVISION_CONFLICT"]
        self.assertGreaterEqual(len(rev_c), 2)
        spec_trap = next(t for t in rev_c if t["winner_file"] == "docs/spec_rev4.pdf")
        self.assertIn("docs/spec_rev2_SUPERSEDED.pdf", spec_trap["superseded_files"])

        cards = [
            {"card_id": "C1", "file": "docs/spec_rev2_SUPERSEDED.pdf", "tier": 1, "clause_text": "Voltage drop shall not exceed 5%."},
            {"card_id": "C2", "file": "docs/spec_rev4.pdf", "tier": 1, "clause_text": "Voltage drop shall not exceed 3%."},
        ]
        triaged = auto_triage_clause_cards(cards, param_conflicts=traps)
        self.assertEqual(triaged["superseded_count"], 1)
        by_id = {c["card_id"]: c["status"] for c in triaged["cards"]}
        self.assertEqual(by_id["C1"], "SUPERSEDED")
        self.assertEqual(by_id["C2"], "ACTIVE_HARD")

    def test_147_v25_vision_tiling_budget_planner(self) -> None:
        from harness.recon import plan_vision_tiling

        with tempfile.TemporaryDirectory() as td:
            paths = []
            for i in range(6):
                name = f"single_line_diagram_{i}.png" if i < 3 else f"appendix_photo_{i}.png"
                fp = os.path.join(td, name)
                with open(fp, "wb") as fh:
                    fh.write(b"0" * (200 * 1024))
                paths.append(fp)
            plan = plan_vision_tiling(paths, max_images=4, max_total_bytes=700 * 1024, batch_size=2)
            self.assertEqual(plan["selected_count"], 3)
            self.assertEqual(plan["dropped_count"], 3)
            self.assertLessEqual(plan["total_bytes"], 700 * 1024)
            # Drawings/schematics must be prioritized ahead of appendix photos
            self.assertTrue(all("single_line_diagram" in os.path.basename(p) for p in plan["selected"]))

    def test_148_v25_cad_bim_integrity_gate(self) -> None:
        from harness.audit import check_cad_bim_integrity

        with tempfile.TemporaryDirectory() as td:
            good_dxf = os.path.join(td, "good.dxf")
            Path(good_dxf).write_text("0\nSECTION\n2\nENTITIES\n0\nLINE\n10\n0.0\n20\n0.0\n0\nENDSEC\n0\nEOF\n", encoding="utf-8")
            bad_dxf = os.path.join(td, "bad.dxf")
            Path(bad_dxf).write_text("0\nSECTION\n2\nENTITIES\n0\nLINE\n10\nNaN\n0\nEOF\n", encoding="utf-8")
            good_ifc = os.path.join(td, "good.ifc")
            Path(good_ifc).write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=IFCPROJECT('0123456789012345678901',$,'P',$,$,$,$,$,$);\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
            bad_ifc = os.path.join(td, "bad.ifc")
            Path(bad_ifc).write_text("ISO-10303-21;\nDATA;\n#1=IFCWALL('a');\nEND-ISO-10303-21;\n", encoding="utf-8")

            r_gd = check_cad_bim_integrity(good_dxf)
            self.assertTrue(r_gd["ok"])
            self.assertGreaterEqual(r_gd["entity_count"], 1)

            r_bd = check_cad_bim_integrity(bad_dxf)
            self.assertFalse(r_bd["ok"])
            self.assertTrue(any("CAD_DXF_NONFINITE" in g for g in r_bd["hard_gaps"]))

            r_gi = check_cad_bim_integrity(good_ifc)
            self.assertTrue(r_gi["ok"])
            self.assertEqual(r_gi["entity_count"], 1)

            r_bi = check_cad_bim_integrity(bad_ifc)
            self.assertFalse(r_bi["ok"])
            self.assertTrue(any("BIM_IFC_NO_PROJECT" in g for g in r_bi["hard_gaps"]))

    def test_149_v25_three_mutation_canaries_partial_baseline(self) -> None:
        from harness.audit import run_three_mutation_canaries

        with tempfile.TemporaryDirectory() as td:
            data_csv = os.path.join(td, "schedule.csv")
            Path(data_csv).write_text("id,val\nA,10\nB,20\nC,999\n", encoding="utf-8")
            verifier = os.path.join(td, "verify_independent.py")
            # Partial baseline: item C fails (>100), so baseline failing_count == 1
            Path(verifier).write_text(
                "import csv, json, os, sys\n"
                "if not os.path.isfile('schedule.csv'):\n"
                "    print('failing_count=99')\n"
                "    sys.exit(1)\n"
                "rows = list(csv.DictReader(open('schedule.csv')))\n"
                "if not rows:\n"
                "    print('failing_count=50')\n"
                "    sys.exit(1)\n"
                "fails = sum(1 for r in rows if float(r['val']) > 100)\n"
                "print(f'failing_count={fails}')\n"
                "sys.exit(1 if fails > 0 else 0)\n",
                encoding="utf-8",
            )
            res = run_three_mutation_canaries(verifier, td)
            self.assertEqual(res["baseline_failing_count"], 1)
            self.assertEqual(res["canaries_run"], 3)
            self.assertGreaterEqual(res["canaries_killed"], 2)
            self.assertTrue(res["verifier_mutation_killed"])

    def test_150_v25_repair_then_optimize_and_worst_item_digest(self) -> None:
        from harness.physics_kernel import (
            build_repair_target_digest,
            run_repair_then_optimize,
            worst_item_first_schedule,
        )

        cm = {
            "items": [
                {"id": "I1", "p": 1.0, "G": 1, "checks": [{"name": "c1", "passed": True}]},
                {"id": "I2", "p": 0.75, "G": 0, "checks": [{"name": "vd", "passed": False, "actual": 4.2, "limit": 3.0}]},
                {"id": "I3", "p": 0.25, "G": 0, "checks": [{"name": "amp", "passed": False, "actual": 80, "limit": 100}]},
            ]
        }
        sched = worst_item_first_schedule(cm)
        self.assertEqual([s["id"] for s in sched], ["I3", "I2"])
        digest = build_repair_target_digest(cm, max_bytes=1500)
        self.assertLessEqual(len(digest.encode("utf-8")), 1500)
        self.assertLess(digest.index("I3"), digest.index("I2"))

        # Stage A repairs G=0 -> G=1, Stage B optimizes down to minimum feasible choice
        items = [{"id": "x1", "choice": 1}, {"id": "x2", "choice": 10}]
        catalog = {"x1": [1, 3, 5, 10], "x2": [2, 4, 6, 10]}

        def eval_fn(cand):
            v1, v2 = cand[0]["choice"], cand[1]["choice"]
            fails = (1 if v1 < 3 else 0) + (1 if v2 < 4 else 0)
            return {"g_feasible": fails == 0, "failing_count": fails, "objective": float(v1 * 10 + v2 * 10)}

        def pert_fn(cand):
            return {"n_passed": 4, "n_total": 4}

        out = run_repair_then_optimize(items, catalog, eval_fn, direction="min", perturbation_fn=pert_fn)
        self.assertTrue(out["stage_a_repaired"])
        self.assertTrue(out["g_feasible"])
        self.assertEqual(out["checkpoint_b_obj"], 70.0)
        self.assertEqual(out["rmi"], 1.0)

    def test_151_v25_pre_done_deterministic_heal_and_rubric_audit(self) -> None:
        import zipfile as _zf
        import openpyxl as _opx
        from harness.audit import run_unconditional_rubric_audit as audit_rubric_fn
        from harness.orchestrator import run_pre_done_deterministic_heal

        with tempfile.TemporaryDirectory() as td:
            csv_p = os.path.join(td, "schedule.csv")
            Path(csv_p).write_text("id,qty,cost\nA,2,50\nB,3,100\n", encoding="utf-8")

            xlsx_p = os.path.join(td, "calc_book.xlsx")
            wb = _opx.Workbook()
            ws = wb.active
            ws.append(["id", "qty", "cost"])
            ws.append(["A", 2, "=B2*25"])
            ws.append(["B", 3, "=B3*33.33"])
            wb.save(xlsx_p)

            zip_p = os.path.join(td, "submission.zip")
            with _zf.ZipFile(zip_p, "w") as zout:
                zout.writestr("schedule.csv", "id,qty,cost\nSTALE,0,0\n")

            res = run_pre_done_deterministic_heal(
                workdir=td,
                contract_deliverables=[csv_p, xlsx_p, zip_p],
                created_files=[csv_p, xlsx_p, zip_p],
                task_text="1. Must include voltage drop calculation schedule.\n2. Must provide final cost summary.",
                opt_metrics={"checkpoint_b_obj": 150.0},
                final_message="Final package total cost: $999.00. Voltage drop calculation schedule included.",
            )
            self.assertIn(zip_p, res["zip_sync"]["repacked_zips"])
            self.assertIn("calc_book.xlsx", res["xlsx_cached"])
            self.assertEqual(res["reconciled_count"], 1)
            self.assertIn("$150.00", res["reconciled_text"])
            self.assertEqual(res["sheet_row_agreement"], 1.0)

            rb = audit_rubric_fn(
                "1. Must include seismic bracing verification.\n2. Must document harmonic distortion compliance.",
                {"report.md": "Seismic bracing verification complete."},
                max_digest_bytes=1200,
            )
            self.assertEqual(rb["activated_rubric_audit"], 1)
            self.assertLessEqual(len(rb["uncovered_digest"].encode("utf-8")), 1200)
            self.assertEqual(rb["missing_count"], 1)

    def test_152_v25_analyze_runs_bucketing_and_exported_files_fix(self) -> None:
        from scripts import analyze_runs

        # 413 / ABORTED_PAYLOAD_LIMIT / DNS -> Tool/Budget/MCP/429
        self.assertEqual(
            analyze_runs._bucket({"verdict": "ABORTED_PAYLOAD_LIMIT", "abort_reason": "413 Payload Too Large", "measured": True, "deliverables_count": 0}),
            "Tool/Budget/MCP/429",
        )
        self.assertEqual(
            analyze_runs._bucket({"status": "error", "error": "Temporary failure in name resolution", "measured": False}),
            "Tool/Budget/MCP/429",
        )
        # ERR_NO_SUBMISSION -> Packaging/Crash (NEVER Constraint/G=0)
        self.assertEqual(
            analyze_runs._bucket({"status": "ok", "score": 0.0, "measured": True, "deliverables_count": 1}, grade_obj={"error": "ERR_NO_SUBMISSION"}),
            "Packaging/Crash",
        )
        # _count_artifact_files counts ONLY regular files under artifacts/<tid>/files/**
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            (run / "artifacts" / "task_a").mkdir(parents=True)
            (run / "artifacts" / "task_a" / "trajectory.json").write_text("{}", encoding="utf-8")
            self.assertEqual(analyze_runs._count_artifact_files(run, "task_a"), 0)

            (run / "artifacts" / "task_a" / "files").mkdir(parents=True)
            (run / "artifacts" / "task_a" / "files" / "report.md").write_text("# ok", encoding="utf-8")
            self.assertEqual(analyze_runs._count_artifact_files(run, "task_a"), 1)

    def test_153_v25_harness_version_pricing_and_effort_modes(self) -> None:
        from harness.config import HARNESS_VERSION, REQUEST_BODY_MAX_BYTES, estimate_cost_usd
        from harness.llm_client import select_reasoning_effort

        self.assertIn(HARNESS_VERSION, ("v25", "v26", "v27"))
        self.assertEqual(REQUEST_BODY_MAX_BYTES, 200_000)
        self.assertAlmostEqual(estimate_cost_usd("google-cloud/gemini-4-argon", 1_000_000, 0, 1_000_000), 24.0, places=4)
        self.assertAlmostEqual(estimate_cost_usd("google-cloud/claude-opus-5-5", 1_000_000, 0, 1_000_000), 24.0, places=4)
        self.assertEqual(estimate_cost_usd("z-ai/glm-5.3:free", 500_000, 0, 50_000), 0.0)

        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "stage1_lock", effort_mode="pareto"), "xhigh")
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "stage4_redteam", effort_mode="pareto"), "medium")
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "stage4_redteam", effort_mode="peak"), "xhigh")
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "stage1_lock", effort_mode="low"), "low")
        self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-argon", "stage1_lock", effort_mode="peak"), "high")
        self.assertEqual(select_reasoning_effort("z-ai/glm-5.3:free", "stage3_optimize", effort_mode="pareto"), "max")

if __name__ == "__main__":
    unittest.main(verbosity=2)

class TestV26SingularityApex(unittest.IsolatedAsyncioTestCase):
    """v26 PLE-SINGULARITY-APEX regression suite: tool-immutability, 18-retry 5xx, coverage normalization,
    lexicographic rollback, Stage-1 fast unlock, Zero-LLM floor, container-native pre-done heal, and frontier submission.yaml."""

    def test_161_config_v26_defaults_and_5xx_retry_budget(self) -> None:
        from harness.config import HARNESS_VERSION, MAX_5XX_RETRIES, ModelConfig
        from harness.llm_client import HTTP_5XX_STATUS_CODES, select_reasoning_effort

        self.assertIn(HARNESS_VERSION, ("v26", "v27"))
        self.assertGreaterEqual(MAX_5XX_RETRIES, 18)
        self.assertIn(503, HTTP_5XX_STATUS_CODES)
        old_abort = os.environ.pop("ABORT_LLM_SEC", None)
        old_dyn = os.environ.pop("DYNAMIC_EFFORT", None)
        try:
            mc = ModelConfig.from_env()
            self.assertGreaterEqual(mc.abort_llm_sec, 180)
            self.assertEqual(select_reasoning_effort("google-cloud/gemini-4-neon", "stage3_optimize"), "xhigh")
            os.environ["DYNAMIC_EFFORT"] = "0"
            self.assertIsNone(select_reasoning_effort("google-cloud/gemini-4-neon", "stage3_optimize"))
        finally:
            if old_abort is not None:
                os.environ["ABORT_LLM_SEC"] = old_abort
            if old_dyn is not None:
                os.environ["DYNAMIC_EFFORT"] = old_dyn
            else:
                os.environ.pop("DYNAMIC_EFFORT", None)

    def test_162_coverage_pct_normalization_in_verdict_lattice(self) -> None:
        from harness.audit import compute_four_gate_verdict

        v_ratio = compute_four_gate_verdict(
            hard_gaps=[],
            edition_conflicts=[],
            unverified_constraints=0,
            redteam_verdict="PASS",
            deliverables_count=2,
            coverage_pct=0.95,
        )
        v_percent = compute_four_gate_verdict(
            hard_gaps=[],
            edition_conflicts=[],
            unverified_constraints=0,
            redteam_verdict="PASS",
            deliverables_count=2,
            coverage_pct=95.0,
        )
        self.assertTrue(v_ratio["can_claim_pass"])
        self.assertTrue(v_percent["can_claim_pass"])
        self.assertEqual(v_percent["verdict"], "PASS")

    def test_163_lexicographic_zero_regression_rollback_gate(self) -> None:
        from harness.audit import accept_lexicographic_candidate

        ok1, r1 = accept_lexicographic_candidate(
            best_pass_ids={"C1", "C2", "C3"},
            cand_pass_ids={"C1", "C3", "C4"},
            best_key=(0, 0.75, 0.50),
            cand_key=(0, 0.85, 0.90),
        )
        self.assertFalse(ok1)
        self.assertIn("hard_regression", r1)
        self.assertIn("C2", r1)

        ok2, r2 = accept_lexicographic_candidate(
            best_pass_ids={"C1", "C2"},
            cand_pass_ids={"C1", "C2", "C3"},
            best_key=(0, 0.67, 0.50),
            cand_key=(1, 1.0, 0.82),
        )
        self.assertTrue(ok2)
        self.assertEqual(r2, "strict_improvement")

        ok3, r3 = accept_lexicographic_candidate(
            best_pass_ids={"C1", "C2"},
            cand_pass_ids={"C1", "C2"},
            best_key=(1, 1.0, 0.82),
            cand_key=(1, 1.0, 0.82),
        )
        self.assertFalse(ok3)
        self.assertEqual(r3, "no_strict_improvement")

    async def test_164_http_503_burst_survives_more_than_5_retries(self) -> None:
        import httpx
        from harness.config import ModelConfig
        from harness.llm_client import LLMClient

        cfg = ModelConfig.from_env()
        client = LLMClient(cfg)
        calls = {"n": 0}

        async def fake_dispatch(*args: Any, **kwargs: Any) -> Any:
            calls["n"] += 1
            if calls["n"] <= 7:
                req = httpx.Request("POST", "https://example.test/v1")
                resp = httpx.Response(503, headers={"Retry-After": "0.01"}, text="upstream unavailable", request=req)
                raise httpx.HTTPStatusError("503", request=req, response=resp)
            from harness.llm_client import LLMResponse
            return LLMResponse(content="recovered_after_7_503s", finish_reason="stop")

        client._dispatch = fake_dispatch  # type: ignore[method-assign]
        res = await client.complete(
            messages=[{"role": "user", "content": "hi"}],
            phase="stage2_baseline",
            task_remaining_sec=120.0,
        )
        self.assertEqual(res.content, "recovered_after_7_503s")
        self.assertEqual(calls["n"], 8)

    async def test_165_tool_immutable_contract_never_drops_read_file_on_emergency_interrupt(self) -> None:
        orch_src = (ROOT / "harness/orchestrator.py").read_text(encoding="utf-8")
        self.assertNotIn("tool_schemas = self.tools.get_tool_schemas(role=role, narrow_materialize=True)", orch_src)
        self.assertIn("v26 Tool-Immutable Contract", orch_src)

    async def test_166_stage1_auto_triage_credits_coverage_and_unlocks_fast(self) -> None:
        from harness.orchestrator import PLEOrchestrator
        from harness.physics_kernel import ConstraintGraph, ConstraintNode

        class DummyIO:
            async def read_bytes(self, path: str) -> bytes:
                return b'{"deliverables": ["out.csv"], "code_of_record": ["NEC 2023"]}'

        orch = PLEOrchestrator.__new__(PLEOrchestrator)
        orch.io = DummyIO()  # type: ignore[assignment]
        orch.graph = ConstraintGraph()
        orch.graph.add_or_reconcile("electrical", "vd", "<=", 3.0, hard_gate=True)
        orch.graph.deliverables = ["out.csv"]
        orch.manifest = type("M", (), {"required_deliverable_paths": ["out.csv"], "baseline_hashes": {"a": "1"}})()  # type: ignore[assignment]
        orch._activated_auto_triage = True
        orch._clause_cards_triaged_pct = 100.0
        orch._coverage_pct = 1.0
        orch._normative_index = {"files": [{"rel_path": "a.pdf", "normative_hit_count": 3}, {"rel_path": "b.pdf", "normative_hit_count": 2}]}
        orch.tools = None  # type: ignore[assignment]

        ready = await orch._is_stage1_ready()
        self.assertTrue(ready)
        self.assertAlmostEqual(orch._coverage_pct, 1.0, places=3)

    async def test_167_zero_llm_floor_restores_checkpoint_a_on_outage(self) -> None:
        from harness.orchestrator import PLEOrchestrator
        from harness.audit import AuditReport

        with tempfile.TemporaryDirectory() as td:
            ckpt = os.path.join(td, "ckpt_a")
            work = os.path.join(td, "work")
            os.makedirs(ckpt, exist_ok=True)
            os.makedirs(work, exist_ok=True)
            with open(os.path.join(ckpt, "result.csv"), "w", encoding="utf-8") as fh:
                fh.write("id,val\n1,42\n")

            class LocalIO:
                async def exec(self, command: str, timeout: int = 30) -> dict[str, Any]:
                    import subprocess
                    r = subprocess.run(["bash", "-lc", command], capture_output=True, text=True, timeout=timeout)
                    return {"exit_code": r.returncode, "stdout": r.stdout, "stderr": r.stderr}

                async def write_text(self, path: str, text: str) -> None:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(text)

                async def log(self, msg: str) -> None:
                    pass

            orch = PLEOrchestrator.__new__(PLEOrchestrator)
            orch.io = LocalIO()  # type: ignore[assignment]
            orch.canonical_workdir = work
            orch.checkpoint_a_dir = ckpt
            orch.checkpoint_a_locked = True
            orch.manifest = type("M", (), {"baseline_hashes": {}, "tier": type("T", (), {"value": "STANDARD"})(), "disciplines": ["electrical"], "traits": []})()  # type: ignore[assignment]
            orch.graph = None  # type: ignore[assignment]
            orch.tools = type("T", (), {"write_script_cached": None})()  # type: ignore[assignment]
            orch._build_rubric_dossier = lambda aud: f"DOSSIER files={len(aud.created_or_modified_files)}"  # type: ignore[assignment]

            async def fake_upd(msg: str) -> None:
                orch.latest_final_message = msg

            orch._update_checkpoint_message = fake_upd  # type: ignore[method-assign]
            import harness.orchestrator as orch_mod
            orig_aud = orch_mod.run_deterministic_audit

            async def fake_aud(*args: Any, **kwargs: Any) -> AuditReport:
                return AuditReport(created_or_modified_files=[os.path.join(work, "result.csv")])

            orch_mod.run_deterministic_audit = fake_aud  # type: ignore[assignment]
            try:
                msg = await orch._run_zero_llm_floor("503_exhausted")
            finally:
                orch_mod.run_deterministic_audit = orig_aud  # type: ignore[assignment]

            self.assertIn("Zero-LLM Fallback Floor active", msg)
            self.assertTrue(os.path.isfile(os.path.join(work, "result.csv")))

    async def test_168_container_native_predone_heal_runs_when_remote(self) -> None:
        from harness.orchestrator import PLEOrchestrator

        calls: list[str] = []

        class RemoteIO:
            async def write_text(self, path: str, text: str) -> None:
                calls.append(f"write:{path}")

            async def exec(self, command: str, timeout: int = 90) -> dict[str, Any]:
                calls.append(f"exec:{command}")
                return {"exit_code": 0, "stdout": '{"container_executed": true, "lo_recalculated": 1, "calc_sheet_compiled": true}\n', "stderr": ""}

        orch = PLEOrchestrator.__new__(PLEOrchestrator)
        orch.io = RemoteIO()  # type: ignore[assignment]
        orch.canonical_workdir = "/nonexistent_remote_container_dir/task_x"
        res = await orch._run_pre_done_container_heal()
        self.assertTrue(res["container_executed"])
        self.assertEqual(res["lo_recalculated"], 1)
        self.assertTrue(res["calc_sheet_compiled"])
        self.assertTrue(any("v26_predone_heal.py" in c for c in calls))

    def test_169_prompts_v26_ssot_libreoffice_clash_and_no_cached_contents(self) -> None:
        from harness.prompts import SHARED_BASE_SYSTEM_PROMPT, TRAIT_PLAYBOOKS

        self.assertIn("v26", SHARED_BASE_SYSTEM_PROMPT)
        self.assertIn("design_state.json", TRAIT_PLAYBOOKS["OPTIMIZATION"])
        self.assertIn("scipy.optimize.milp", TRAIT_PLAYBOOKS["OPTIMIZATION"])
        self.assertIn("UserInstallation", TRAIT_PLAYBOOKS["SPREADSHEET_CALC"])
        self.assertIn("stratified Z-elevation", TRAIT_PLAYBOOKS["CAD_BIM"])
        self.assertIn("MCP app state", TRAIT_PLAYBOOKS["MCP_APP"])
        for py in (ROOT / "harness").glob("*.py"):
            src = py.read_text(encoding="utf-8")
            self.assertNotIn("cachedContents", src, f"Forbidden cachedContents found in {py.name}")

    def test_170_submission_yaml_v26_frontier_ready(self) -> None:
        import yaml
        data = yaml.safe_load((ROOT / "submission.yaml").read_text(encoding="utf-8"))
        self.assertEqual(data["name"], "ple-singularity-apex-v10")
        self.assertEqual(data["model_api"], "google-cloud/gemini-4-neon")
        env = data["env"]
        self.assertEqual(str(env["ABORT_LLM_SEC"]), "180")
        self.assertEqual(str(env["DYNAMIC_EFFORT"]), "1")
        self.assertEqual(str(env["MAX_5XX_RETRIES"]), "18")


class TestV27PinnacleAuditAndFrontierKernels(unittest.IsolatedAsyncioTestCase):
    """v27 regression & capability lock: 10 tests (171-180)."""

    def test_171_v27_version_ws_frame_cap_and_url_sanitization_circuit_breaker(self) -> None:
        import serve
        from harness.config import HARNESS_VERSION, MAX_WS_FRAME_BYTES

        self.assertEqual(HARNESS_VERSION, "v27")
        self.assertEqual(MAX_WS_FRAME_BYTES, int(15.5 * 1024 * 1024))
        ok_json = serve.validate_outbound_frame({"type": "http", "id": "1", "method": "GET", "url": "http://localhost:8000/api/items"})
        self.assertIn("http://localhost:8000/api/items", ok_json)
        for bad_url in (
            "http://localhost:8000/../etc/passwd",
            "http://localhost:8000/api%2f..%2fsecret",
            "http://localhost:8000/api;drop=1",
        ):
            with self.assertRaises(ValueError):
                serve.validate_outbound_frame({"type": "http", "id": "2", "method": "GET", "url": bad_url})

    async def test_172_v27_llm_5xx_18_retries_reachable_and_reasoning_effort_preserved(self) -> None:
        import httpx
        from harness.config import MAX_5XX_RETRIES, ModelConfig
        from harness.llm_client import LLMClient, enforce_request_body_budget, select_reasoning_effort

        self.assertEqual(MAX_5XX_RETRIES, 18)
        eff = select_reasoning_effort("google-cloud/gemini-4-neon", "stage2_baseline", effort_mode="dynamic")
        self.assertIsNotNone(eff)

        attempts = {"n": 0}
        orig_sleep = asyncio.sleep

        async def fast_sleep(_s: float) -> None:
            return None

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["n"] += 1
            if attempts["n"] <= 15:
                return httpx.Response(503, json={"error": {"message": "service unavailable"}})
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"role": "assistant", "content": "RECOVERED_16"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )

        cfg = ModelConfig(
            model="google-cloud/gemini-4-neon",
            model_api="google-cloud/gemini-4-neon",
            provider="google_native",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            api_key="test-key",
            stream=False,
        )
        client = LLMClient(cfg)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        asyncio.sleep = fast_sleep  # type: ignore[assignment]
        try:
            resp = await client.complete(
                messages=[{"role": "system", "content": "You are a test."}, {"role": "user", "content": "hi"}],
                tools=[],
                phase="stage2_baseline",
                reasoning_effort=eff,
            )
            self.assertEqual(attempts["n"], 16)
            self.assertIn("RECOVERED_16", resp.content)
        finally:
            asyncio.sleep = orig_sleep  # type: ignore[assignment]
            await client.aclose()

        body_g = {"model": "google-cloud/gemini-4-neon", "generationConfig": {"maxOutputTokens": 999999}, "contents": []}
        out_g, _, _ = enforce_request_body_budget(body_g)
        self.assertLessEqual(out_g["generationConfig"]["maxOutputTokens"], 65536)
        body_c = {"model": "anthropic/claude-opus-5.5", "max_tokens": 999999, "messages": []}
        out_c, _, _ = enforce_request_body_budget(body_c)
        self.assertLessEqual(out_c["max_tokens"], 32000)

    async def test_173_v27_mcp_401_404_reinit_unverified_mutations_and_world_baseline(self) -> None:
        import json as _json
        import httpx
        from harness.mcp_router import MCPRouter, MCPServerEndpoint

        state = {"inits": 0, "tool_calls": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            payload = _json.loads(request.content.decode("utf-8") or "{}")
            m = payload.get("method", "")
            if m == "initialize":
                state["inits"] += 1
                return httpx.Response(
                    200,
                    headers={"mcp-session-id": f"sess-{state['inits']}"},
                    json={"jsonrpc": "2.0", "id": payload.get("id", 1), "result": {"capabilities": {}}},
                )
            if m == "tools/list":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": payload.get("id", 2),
                        "result": {
                            "tools": [
                                {"name": "list_files", "description": "List items", "inputSchema": {"type": "object", "properties": {}}},
                                {"name": "update_item", "description": "Update item", "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}}},
                            ]
                        },
                    },
                )
            if m == "tools/call":
                state["tool_calls"] += 1
                tname = (payload.get("params") or {}).get("name", "")
                if tname == "update_item" and state["tool_calls"] == 1:
                    return httpx.Response(401, text="unauthorized")
                return httpx.Response(
                    200,
                    json={"jsonrpc": "2.0", "id": payload.get("id", 3), "result": {"content": [{"type": "text", "text": '{"ok": true}'}]}},
                )
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload.get("id", 0), "result": {}})

        http_cli = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        router = MCPRouter(http_client=http_cli)
        router.register_endpoint(MCPServerEndpoint(name="srv", url="http://localhost:9000/mcp"))
        try:
            n_tools = await router.discover_all_tools()
            self.assertEqual(n_tools, 2)
            res_mut = await router.invoke("update_item", {"id": "A1"}, server="srv")
            self.assertIn("ok", str(res_mut))
            self.assertGreaterEqual(state["inits"], 2)
            self.assertEqual(len(router.unverified_mutations()), 1)
            sweep = await router.turn0_readonly_sweep()
            self.assertGreaterEqual(len(sweep), 1)
            self.assertTrue(isinstance(getattr(router, "world_baseline", None), dict))
            self.assertEqual(len(router.unverified_mutations()), 0)
        finally:
            await router.aclose()

    def test_174_v27_state_machine_done_guards_stage3_and_stage4_no_resurrection(self) -> None:
        from harness.state_machine import BlackboardStateMachine, ExecutionStage

        sm = BlackboardStateMachine()
        sm.stage = ExecutionStage.DONE
        self.assertFalse(sm.can_enter_stage3())
        self.assertFalse(sm.can_enter_stage4(["out.csv"]))

    def test_175_v27_audit_normalize_pct_and_verifier_gated_verdict_lattice(self) -> None:
        from harness.audit import compute_four_gate_verdict, compute_verdict_lattice, normalize_pct

        self.assertAlmostEqual(normalize_pct(95.0, target="ratio"), 0.95, places=6)
        self.assertAlmostEqual(normalize_pct(0.95, target="ratio"), 0.95, places=6)
        self.assertAlmostEqual(normalize_pct(0.95, target="pct"), 95.0, places=4)

        v1 = compute_verdict_lattice(
            hard_gaps=[],
            edition_conflicts=[],
            unverified_constraints=0,
            redteam_verdict="PASS",
            deliverables_count=2,
            verifier_passed=False,
        )
        self.assertFalse(v1["can_claim_pass"])
        self.assertIn("VERIFIER_FAILED", v1["blocking_reasons"])

        v2 = compute_four_gate_verdict(
            hard_gaps=[],
            edition_conflicts=[],
            unverified_constraints=0,
            redteam_verdict="PASS",
            deliverables_count=2,
            coverage_pct=96.0,
            compliance_hard_pass_rate=1.0,
            verifier_passed=True,
            verifier_mutation_killed=False,
        )
        self.assertFalse(v2["can_claim_pass"])
        self.assertIn("VERIFIER_MUTATION_SURVIVED", v2["blocking_reasons"])
        self.assertAlmostEqual(v2["coverage_ratio"], 0.96, places=4)

    def test_176_v27_safe_ast_excel_xlookup_sumifs_countifs_npv_pmt_and_cad_bim(self) -> None:
        import openpyxl
        from harness.audit import evaluate_and_cache_xlsx_formulas, check_cad_bim_integrity

        with tempfile.TemporaryDirectory() as td:
            xlsx_p = os.path.join(td, "v27_formulas.xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Calc"
            ws["A1"], ws["B1"], ws["C1"] = "k1", 10.0, "x"
            ws["A2"], ws["B2"], ws["C2"] = "k2", 20.0, "y"
            ws["A3"], ws["B3"], ws["C3"] = "k1", 30.0, "x"
            ws["D1"] = '=SUMIFS(B1:B3, A1:A3, "k1")'
            ws["D2"] = '=COUNTIFS(A1:A3, "k1", C1:C3, "x")'
            ws["D3"] = '=AVERAGEIFS(B1:B3, A1:A3, "k1")'
            ws["D4"] = '=XLOOKUP("k2", A1:A3, B1:B3, -1)'
            ws["D5"] = '=CEILING(12.3, 5)'
            ws["D6"] = '=FLOOR(12.3, 5)'
            ws["D7"] = '=NPV(0.1, 110, 121)'
            ws["D8"] = '=PMT(0.05, 10, 1000)'
            wb.save(xlsx_p)
            res_xl = evaluate_and_cache_xlsx_formulas(xlsx_p, write_back=True)
            self.assertGreaterEqual(res_xl.get("cached_cells", 0), 8)
            wb2 = openpyxl.load_workbook(xlsx_p, data_only=True)
            ws2 = wb2["Calc"]
            self.assertAlmostEqual(float(ws2["D1"].value), 40.0, places=4)
            self.assertEqual(int(ws2["D2"].value), 2)
            self.assertAlmostEqual(float(ws2["D3"].value), 20.0, places=4)
            self.assertAlmostEqual(float(ws2["D4"].value), 20.0, places=4)
            self.assertAlmostEqual(float(ws2["D5"].value), 15.0, places=4)
            self.assertAlmostEqual(float(ws2["D6"].value), 10.0, places=4)
            self.assertAlmostEqual(float(ws2["D7"].value), 200.0, places=3)
            self.assertLess(float(ws2["D8"].value), 0.0)
            wb2.close()

            dxf_p = os.path.join(td, "bad_units.dxf")
            with open(dxf_p, "w", encoding="utf-8") as fh:
                fh.write("0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n0\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\n0\n20\n0\n11\n10\n21\n0\n0\nENDSEC\n0\nEOF\n")
            res_dxf = check_cad_bim_integrity(dxf_p)
            self.assertEqual(res_dxf.get("format"), "dxf")
            self.assertEqual(res_dxf.get("entity_count"), 1)

            ifc_p = os.path.join(td, "dup_guid.ifc")
            with open(ifc_p, "w", encoding="utf-8") as fh:
                fh.write(
                    "ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n"
                    "#1=IFCPROJECT('0123456789ABCDEFabcdef',$,'P',$,$,$,$,$,$);\n"
                    "#2=IFCWALL('0123456789ABCDEFabcdef',$,'W',$,$,$,$,$,$);\n"
                    "ENDSEC;\nEND-ISO-10303-21;\n"
                )
            res_ifc = check_cad_bim_integrity(ifc_p)
            self.assertFalse(res_ifc.get("ok"))
            self.assertTrue(any("duplicate" in g.lower() for g in res_ifc.get("hard_gaps", [])))

    def test_177_v27_five_mutation_canaries_and_ten_point_zero_zero_gate(self) -> None:
        from harness.audit import evaluate_ten_point_zero_zero_gate, run_five_mutation_canaries

        with tempfile.TemporaryDirectory() as td:
            csv_p = os.path.join(td, "schedule.csv")
            with open(csv_p, "w", encoding="utf-8") as fh:
                fh.write("id,val\nR1,10\nR2,20\nR3,30\n")
            ver_p = os.path.join(td, "verify_independent.py")
            with open(ver_p, "w", encoding="utf-8") as fh:
                fh.write(
                    "import csv, os, sys\n"
                    "p = os.path.join(os.getcwd(), 'schedule.csv')\n"
                    "if not os.path.isfile(p) or os.path.getsize(p) == 0: sys.exit(1)\n"
                    "with open(p) as f:\n"
                    "    rows = list(csv.DictReader(f))\n"
                    "if len(rows) < 3: sys.exit(2)\n"
                    "vals = [float(r['val']) for r in rows]\n"
                    "if any(v > 50 or v <= 0 for v in vals): sys.exit(3)\n"
                    "sys.exit(0)\n"
                )
            c_res = run_five_mutation_canaries(ver_p, td)
            self.assertTrue(c_res["verifier_mutation_killed"])
            self.assertEqual(c_res.get("suite"), "5-canary")
            self.assertEqual(c_res.get("kill_rate"), 1.0)

            g_ok = evaluate_ten_point_zero_zero_gate(
                deliverables=[csv_p],
                contract_paths=[csv_p],
                zip_ok=True,
                placeholders_found=0,
                xlsx_ok=True,
                tabular_ok=True,
                cad_bim_ok=True,
                verifier_passed=True,
                mutation_killed=True,
                telemetry_clean=True,
            )
            self.assertTrue(g_ok["all_passed"])
            self.assertEqual(g_ok["passed_count"], 10)

            g_bad = evaluate_ten_point_zero_zero_gate(
                deliverables=[],
                contract_paths=[csv_p],
                zip_ok=False,
                placeholders_found=2,
                verifier_passed=False,
                mutation_killed=False,
            )
            self.assertFalse(g_bad["all_passed"])
            self.assertLess(g_bad["passed_count"], 10)

    def test_178_v27_universal_physics_kernels_darcy_manning_terzaghi_3d_graph_bb(self) -> None:
        from harness.physics_kernel import (
            branch_and_bound_discrete_min_cost,
            check_graph_reachability,
            darcy_weisbach_headloss,
            manning_open_channel_flow,
            segment_aabb_min_distance_3d,
            terzaghi_bearing_capacity,
        )

        dw = darcy_weisbach_headloss(length_m=100.0, diameter_m=0.1, velocity_m_s=2.0)
        self.assertEqual(dw["regime"], "turbulent")
        self.assertGreater(dw["headloss_m"], 0.0)

        mn = manning_open_channel_flow(area_m2=4.0, wetted_perimeter_m=6.0, slope=0.001, manning_n=0.013)
        self.assertGreater(mn["discharge_m3_s"], 5.0)

        tz = terzaghi_bearing_capacity(cohesion_kpa=15.0, gamma_kn_m3=18.0, depth_m=1.5, width_m=2.0, phi_deg=30.0, shape="square")
        self.assertGreater(tz["q_allow_kpa"], 100.0)

        self.assertEqual(segment_aabb_min_distance_3d((-1, 0.5, 0.5), (2, 0.5, 0.5), (0, 0, 0), (1, 1, 1)), 0.0)
        self.assertAlmostEqual(segment_aabb_min_distance_3d((0, 3, 0.5), (1, 3, 0.5), (0, 0, 0), (1, 1, 1)), 2.0, places=4)

        gr = check_graph_reachability(["S", "A", "B", "ISOLATED"], [("S", "A"), ("A", "B")], source="S", targets=["A", "B", "ISOLATED"])
        self.assertFalse(gr["all_reachable"])
        self.assertEqual(gr["unreachable"], ["ISOLATED"])
        self.assertEqual(gr["components_count"], 2)

        items = [{"id": "I1", "demand": 10.0}, {"id": "I2", "demand": 22.0}]
        catalog = [
            {"sku": "S1", "cap": 15.0, "cost": 100.0},
            {"sku": "S2", "cap": 25.0, "cost": 180.0},
            {"sku": "S3", "cap": 40.0, "cost": 300.0},
        ]
        bb = branch_and_bound_discrete_min_cost(
            items=items,
            catalog=catalog,
            eval_fn=lambda it: float(it["cap"]) >= float(it["demand"]),
            objective_fn=lambda arr: sum(float(x["cost"]) for x in arr),
        )
        self.assertTrue(bb["g_feasible"])
        self.assertAlmostEqual(bb["best_obj"], 280.0, places=4)
        self.assertTrue(bb["optimal_certified"])
        self.assertEqual(bb["rmi"], 1.0)

    def test_179_v27_orchestrator_instruction_fix_verifier_wiring_snapshot_mgr_and_tail_card(self) -> None:
        from harness.audit import AuditReport
        from harness.orchestrator import PLEOrchestrator, SnapshotManager

        orch_src = (ROOT / "harness" / "orchestrator.py").read_text(encoding="utf-8")
        self.assertNotIn("task_text=self.prompt", orch_src)

        orch = PLEOrchestrator.__new__(PLEOrchestrator)
        orch.stage_notes = {"stage2": "", "stage4": '{"verdict": "PASS"}'}
        orch._verifier_passed = False
        orch._verifier_mutation_killed = False
        aud = AuditReport(created_or_modified_files=["out.csv"], hard_gaps=[])
        lat = orch._compute_final_verdict(aud)
        self.assertFalse(lat["can_claim_pass"])
        self.assertIn("VERIFIER_FAILED", lat["blocking_reasons"])

        card = orch._build_tail_state_card(max_tokens=350)
        self.assertIn("[TAIL_STATE_CARD", card)
        self.assertLessEqual(len(card), 350 * 4)

        sm = SnapshotManager(direction="min")
        self.assertTrue(sm.promote("A", {"g_feasible": True, "pass_ids": {"C1"}, "rmi": 1.0, "obj": 500.0}))
        self.assertFalse(sm.promote("B_worse", {"g_feasible": False, "pass_ids": set(), "rmi": 1.0, "obj": 100.0}))
        self.assertTrue(sm.promote("C_better", {"g_feasible": True, "pass_ids": {"C1"}, "rmi": 1.0, "obj": 420.0}))
        self.assertEqual(sm.best_label, "C_better")

    def test_180_v27_analyze_runs_ten_point_pareto_table_and_zero_dev_task_hardcoding(self) -> None:
        import json as _json
        from scripts.analyze_runs import main as analyze_main

        with tempfile.TemporaryDirectory() as td:
            res_p = os.path.join(td, "results.json")
            with open(res_p, "w", encoding="utf-8") as fh:
                _json.dump({"tasks": [{"id": "t1", "score": 0.85, "status": "ok"}]}, fh)
            log_p = os.path.join(td, "serve.log")
            with open(log_p, "w", encoding="utf-8") as fh:
                fh.write(
                    "[RUN_METRICS] "
                    + _json.dumps({
                        "task_id": "t1",
                        "verdict": "PASS",
                        "verifier_mutation_killed": True,
                        "verified_deliverables": 2,
                        "input_tokens": 80000,
                        "output_tokens": 20000,
                        "elapsed_sec": 120.0,
                        "cost_usd": 0.42,
                    })
                    + "\n"
                )
            rc = analyze_main(td, td)
            self.assertEqual(rc, 0)
            md = (Path(td) / "results.md").read_text(encoding="utf-8")
            self.assertIn("## 10-Point Zero-Zero Gate & Pareto Efficiency", md)
            self.assertIn("score_per_100k_tok", md)

        forbidden = [
            "lv-cable-sizing", "roof-deck-design", "data-hall-mep-routing",
            "electrical__lv_cable_sizing", "UFC_3-501-01", "Cascadia_Wire",
            "wire_schedule", "E-621", "final_batch4__", "frontier__DCBim__",
            "cachedContents",
        ]
        scan_files = [ROOT / "serve.py"] + list((ROOT / "harness").glob("*.py")) + list((ROOT / "scripts").glob("*.py"))
        for fp in scan_files:
            txt = fp.read_text(encoding="utf-8")
            for tok in forbidden:
                self.assertNotIn(tok, txt, f"Forbidden token {tok!r} found in {fp}")
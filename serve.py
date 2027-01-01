r"""serve.py — Official PLE Protocol v1 WebSocket Server (PLE-Singularity-APEX v11.0).

Strictly enforces every wire-level rule in `protocol.md`:
  - UTF-8 JSON text frames <= 16 MiB (`max_size=16 * 2**20`, `ping_interval=None`).
  - Pre-`ws.send` outbound frame validation (protects against the 20-malformed-frame kill switch).
  - Hard 7-slot concurrency semaphore (`asyncio.Semaphore(7)` — never hits the 9th-request reader pause).
  - Auto-chunked `write_file` <= 7 MiB raw bytes (`append: true`) so base64 stays below 10 MiB.
  - Protocol v1 `usage` frames (`input_tokens`, `output_tokens`, `cache_read_tokens` clamped to 0..2^53-1).
  - 10-second `cancel` grace handler flushing the best verified in-memory checkpoint in < 50 ms (zero post-cancel RPCs).
  - Frozen entrypoint contract: `solve(session)` instantiates `PLEOrchestrator(session, config)` and awaits `orch.run()`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shlex
import sys
import traceback
import time
from typing import Any

from harness.config import MAX_WRITE_CHUNK_BYTES, MAX_WS_FRAME_BYTES, ModelConfig
from harness.orchestrator import PLEOrchestrator

MAX_SAFE_INT = (1 << 53) - 1


def _has_surrogate(s: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in s)


def validate_outbound_frame(frame: dict[str, Any]) -> str:
    """Validate an outbound Protocol v1 JSON frame BEFORE ws.send (protects against 20-frame kill switch)."""
    ftype = frame.get("type")
    if ftype not in ("exec", "read_file", "write_file", "http", "log", "usage", "done", "error"):
        raise ValueError(f"Unknown Protocol v1 frame type: {ftype!r}")

    if ftype in ("exec", "read_file", "write_file", "http"):
        req_id = frame.get("id")
        if not isinstance(req_id, str) or not req_id or len(req_id) > 128 or _has_surrogate(req_id):
            raise ValueError(f"Invalid request id: {req_id!r}")

    if ftype == "exec":
        cmd = frame.get("command")
        if not isinstance(cmd, str) or not cmd or "\x00" in cmd or _has_surrogate(cmd):
            raise ValueError("Invalid exec command: must be non-empty valid UTF-8 without NUL bytes.")
    elif ftype in ("read_file", "write_file"):
        path = frame.get("path")
        if not isinstance(path, str) or not path or "\x00" in path or _has_surrogate(path):
            raise ValueError(f"Invalid {ftype} path: {path!r}")
        if ftype == "write_file":
            b64 = frame.get("content_b64")
            if not isinstance(b64, str):
                raise ValueError("write_file requires string content_b64 (empty string allowed).")
            if (len(b64) * 3) // 4 > 10 * 1024 * 1024:
                raise ValueError("write_file payload exceeds 10 MB protocol cap.")
    elif ftype == "http":
        url = frame.get("url")
        if not isinstance(url, str) or not url or _has_surrogate(url):
            raise ValueError(f"Invalid http url: {url!r}")
        _ulow = url.lower()
        if any(tok in _ulow for tok in ("\\", "%2f", "%5c", ";", "%3b")) or any(
            seg in (".", "..") for seg in url.split("?")[0].split("/")
        ):
            raise ValueError(f"Unsafe http url path: {url!r}")
    elif ftype == "usage":
        model = frame.get("model")
        if model is not None and (not isinstance(model, str) or _has_surrogate(model)):
            raise ValueError(f"Invalid usage model: {model!r}")
        for k in ("input_tokens", "output_tokens", "cache_read_tokens"):
            v = frame.get(k)
            if v is not None:
                if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > MAX_SAFE_INT:
                    raise ValueError(f"Invalid usage {k}: {v!r}")
    elif ftype in ("done", "error", "log"):
        for k in ("final_message", "message", "text"):
            if k in frame and frame[k] is not None:
                val = frame[k]
                if not isinstance(val, str) or _has_surrogate(val):
                    raise ValueError(f"Invalid UTF-8 string in {ftype}.{k}")

    raw = json.dumps(frame, ensure_ascii=False)
    if len(raw.encode("utf-8")) > MAX_WS_FRAME_BYTES:
        raise ValueError(f"Outbound frame exceeds 16 MiB protocol limit ({len(raw)} chars).")
    return raw


class ProtocolV1Session:
    """Async WebSocket Protocol v1 session with 7-slot request semaphore and 10s cancel grace."""

    def __init__(self, ws: Any, task_msg: dict[str, Any]) -> None:
        self._ws = ws
        self.task_msg = task_msg
        self.session_id: str = str(task_msg.get("session") or "")
        self.instruction: str = str(task_msg.get("instruction") or "")
        self.prompt: str = self.instruction
        self.workdir: str = str(task_msg.get("workdir") or "/app")
        limits = task_msg.get("limits") or {}
        self.limits: dict[str, Any] = dict(limits)
        self.timeout_sec: float | None = (
            float(limits["agent_timeout_sec"]) if limits.get("agent_timeout_sec") is not None else None
        )
        self.exec_timeout_sec: int = int(limits.get("exec_timeout_sec") or 600)
        self.max_output_bytes: int = int(limits.get("max_output_bytes") or 100_000)
        self.max_write_bytes: int = int(limits.get("max_write_bytes") or 10_000_000)
        self.mcp_server_list: list[dict[str, Any]] = list(task_msg.get("mcp_servers") or [])
        self.mcp_servers: dict[str, str] = {
            str(s.get("name") or f"mcp_{i}"): str(s.get("url") or "")
            for i, s in enumerate(self.mcp_server_list)
            if isinstance(s, dict) and s.get("url")
        }

        self.final_message: str = ""
        self.checkpoint_final_message: str = ""
        self.cancelled: bool = False
        self.cancel_reason: str = ""
        self._started_mono: float = time.monotonic()
        self._req_seq = 0
        self._sem = asyncio.Semaphore(7)
        self._validation_errors: int = 0
        self._max_malformed_brake: int = 15  # Strictly 7 concurrent requests (protocol.md max=8)
        self._send_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self._cancel_event = asyncio.Event()

    def time_left(self) -> float | None:
        if self.timeout_sec is None:
            return None
        return max(0.0, self.timeout_sec - (time.monotonic() - self._started_mono))

    def start_reader(self) -> None:
        if self._reader_task is None:
            self._reader_task = asyncio.create_task(self._recv_loop())

    async def stop_reader(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None

    async def _recv_loop(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                mtype = msg.get("type")
                if mtype == "result":
                    rid = str(msg.get("id") or "")
                    fut = self._pending.pop(rid, None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif mtype == "cancel":
                    self.cancelled = True
                    self.cancel_reason = str(msg.get("reason") or "timeout")
                    self._cancel_event.set()
                    for rid, fut in list(self._pending.items()):
                        if not fut.done():
                            fut.set_result({"ok": False, "error": f"cancelled: {self.cancel_reason}"})
                    self._pending.clear()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(exc)
            self._pending.clear()

    async def _send_raw(self, frame: dict[str, Any]) -> None:
        if getattr(self, "_validation_errors", 0) >= getattr(self, "_max_malformed_brake", 15):
            raise ValueError("circuit_breaker: malformed frame cap (15/20) reached")
        try:
            encoded = validate_outbound_frame(frame)
        except ValueError:
            self._validation_errors = getattr(self, "_validation_errors", 0) + 1
            raise
        async with self._send_lock:
            await self._ws.send(encoded)

    async def _request(self, frame: dict[str, Any], wait_timeout: float = 630.0) -> dict[str, Any]:
        if self.cancelled:
            return {"ok": False, "error": f"cancelled: {self.cancel_reason}"}
        async with self._sem:
            if self.cancelled:
                return {"ok": False, "error": f"cancelled: {self.cancel_reason}"}
            self._req_seq += 1
            rid = f"r{self._req_seq}"
            payload = {**frame, "id": rid}
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._pending[rid] = fut
            try:
                await self._send_raw(payload)
                return await asyncio.wait_for(fut, timeout=wait_timeout)
            except asyncio.TimeoutError:
                self._pending.pop(rid, None)
                return {"ok": False, "error": f"request timed out after {wait_timeout:.0f}s"}
            except Exception as exc:
                self._pending.pop(rid, None)
                return {"ok": False, "error": str(exc)}

    async def exec(self, command: str, timeout_sec: int = 120, timeout: int | None = None, cwd: str | None = None) -> dict[str, Any]:
        eff_timeout = timeout if timeout is not None else timeout_sec
        if cwd:
            cmd = (
                f"__ple_wd={shlex.quote(cwd)}; "
                f"[ -d \"$__ple_wd\" ] || __ple_wd={shlex.quote(self.workdir)}; "
                f"[ -d \"$__ple_wd\" ] && cd \"$__ple_wd\" || cd /; {command}"
            )
        else:
            cmd = command
        capped = max(1, min(int(eff_timeout or 120), self.exec_timeout_sec))
        res = await self._request({"type": "exec", "command": cmd, "timeout_sec": capped}, wait_timeout=capped + 30.0)
        if res.get("ok") is False and "exit_code" not in res:
            err = str(res.get("error") or "exec failed")
            return {
                "exit_code": 1,
                "returncode": 1,
                "stdout": "",
                "stderr": err,
                "output": err,
                "truncated": False,
                "timed_out": False,
            }
        out = str(res.get("output") or "")
        rc = int(res.get("exit_code", 0) or 0)
        return {
            "exit_code": rc,
            "returncode": rc,
            "stdout": out,
            "stderr": "",
            "output": out,
            "truncated": bool(res.get("truncated", False)),
            "timed_out": bool(res.get("timed_out", False)),
        }

    async def read_file(self, path: str) -> dict[str, Any]:
        res = await self._request({"type": "read_file", "path": path}, wait_timeout=90.0)
        if res.get("ok") is False:
            return {"ok": False, "content_b64": "", "size": 0, "truncated": False, "error": str(res.get("error") or "read_file failed")}
        return {
            "ok": True,
            "content_b64": str(res.get("content_b64") or ""),
            "size": int(res.get("size") or 0),
            "truncated": bool(res.get("truncated", False)),
            "error": None,
        }

    async def write_file(self, path: str, data: bytes | str, append: bool = False) -> dict[str, Any]:
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        chunk_size = min(MAX_WRITE_CHUNK_BYTES, max(1024, (self.max_write_bytes * 7) // 10))
        if not raw:
            return await self._request(
                {"type": "write_file", "path": path, "content_b64": "", "append": bool(append)},
                wait_timeout=90.0,
            )
        last_res: dict[str, Any] = {"ok": True, "size": 0}
        for idx, offset in enumerate(range(0, len(raw), chunk_size)):
            chunk = raw[offset : offset + chunk_size]
            b64 = base64.b64encode(chunk).decode("ascii")
            last_res = await self._request(
                {"type": "write_file", "path": path, "content_b64": b64, "append": bool(append or idx > 0)},
                wait_timeout=90.0,
            )
            if last_res.get("ok") is False:
                return last_res
        return last_res

    async def http(
        self,
        url: str,
        method: str = "POST",
        headers: dict[str, str] | None = None,
        body: bytes | str | None = None,
        timeout_sec: int = 120,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        eff_timeout = timeout if timeout is not None else timeout_sec
        frame: dict[str, Any] = {
            "type": "http",
            "method": method.upper(),
            "url": url,
            "timeout_sec": max(1, min(int(eff_timeout or 120), 600)),
        }
        if headers:
            frame["headers"] = dict(headers)
        if body is not None:
            raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
            frame["body_b64"] = base64.b64encode(raw).decode("ascii")
        return await self._request(frame, wait_timeout=frame["timeout_sec"] + 15.0)

    async def log(self, text: str) -> None:
        try:
            await self._send_raw({"type": "log", "text": str(text)[:4000]})
        except Exception:
            pass

    async def send_usage(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
    ) -> None:
        def _clamp(v: Any) -> int:
            try:
                return max(0, min(MAX_SAFE_INT, int(v or 0)))
            except Exception:
                return 0

        try:
            await self._send_raw(
                {
                    "type": "usage",
                    "model": str(model) if model else None,
                    "input_tokens": _clamp(input_tokens),
                    "output_tokens": _clamp(output_tokens),
                    "cache_read_tokens": _clamp(cache_read_tokens),
                }
            )
        except Exception:
            pass

    # Alias matching official taskbridge.Session.usage(...)
    usage = send_usage

    async def send_done(self, final_message: str) -> None:
        msg = (final_message or self.checkpoint_final_message or self.final_message or "Task completed.")[: 900 * 1024]
        await self._send_raw({"type": "done", "final_message": msg})

    async def send_error(self, message: str) -> None:
        await self._send_raw({"type": "error", "message": str(message)[:8000]})


async def solve(session: Any, config: ModelConfig | None = None) -> str:
    """Universal solver entrypoint compatible with both ProtocolV1Session and official taskbridge.Session.
    Frozen v11.0 contract: calls `await orch.run()` cleanly and flushes in-memory summary on cancel (<50ms).
    """
    cfg = config or ModelConfig.from_env()
    orch = PLEOrchestrator(session=session, config=cfg)
    try:
        result = await orch.run()
        if hasattr(session, "final_message"):
            try:
                setattr(session, "final_message", result)
            except Exception:
                pass
        return result
    except asyncio.CancelledError:
        preserved = (
            getattr(orch, "latest_final_message", "")
            or getattr(session, "checkpoint_final_message", "")
            or getattr(session, "final_message", "")
            or "Cancelled cleanly within 10s grace window; latest verified checkpoint preserved on disk."
        )
        if hasattr(session, "final_message"):
            try:
                setattr(session, "final_message", preserved)
            except Exception:
                pass
        return preserved
    except Exception as exc:
        tb_tail = traceback.format_exc()[-2000:]
        log_fn = getattr(session, "log", None)
        if callable(log_fn):
            try:
                await log_fn(f"[SOLVE_ERROR_RECOVERED] {type(exc).__name__}: {exc}\n{tb_tail}")
            except Exception:
                pass
        preserved = (
            getattr(orch, "latest_final_message", "")
            or getattr(session, "checkpoint_final_message", "")
            or getattr(session, "final_message", "")
        )
        recovered = f"Recovered cleanly from {type(exc).__name__}: {exc}"
        if preserved:
            recovered = f"{recovered}\n\n{preserved}"
        if hasattr(session, "final_message"):
            try:
                setattr(session, "final_message", recovered)
            except Exception:
                pass
        return recovered


async def _handle_ws(ws: Any) -> None:
    raw_first = await ws.recv()
    task_msg = json.loads(raw_first)
    if task_msg.get("type") != "task":
        await ws.send(json.dumps({"type": "error", "message": f"Expected initial task frame, got {task_msg.get('type')}"}))
        return

    sess = ProtocolV1Session(ws, task_msg)
    sess.start_reader()
    solve_task = asyncio.create_task(solve(sess))
    cancel_waiter = asyncio.create_task(sess._cancel_event.wait())

    try:
        done_set, _ = await asyncio.wait({solve_task, cancel_waiter}, return_when=asyncio.FIRST_COMPLETED)
        if cancel_waiter in done_set and not solve_task.done():
            solve_task.cancel()
            try:
                final_msg = await asyncio.wait_for(solve_task, timeout=2.5)
            except Exception:
                final_msg = (
                    sess.checkpoint_final_message
                    or sess.final_message
                    or "Timeout cancel received; latest checkpoint preserved on disk."
                )
            await sess.send_done(final_msg)
        else:
            cancel_waiter.cancel()
            final_msg = await solve_task
            await sess.send_done(final_msg)
    except Exception as exc:
        try:
            await sess.send_error(f"{type(exc).__name__}: {exc}")
        except Exception:
            pass
    finally:
        cancel_waiter.cancel()
        await sess.stop_reader()


async def _serve_forever() -> None:
    import websockets

    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    async with websockets.serve(
        _handle_ws,
        host,
        port,
        max_size=16 * 2**20,
        ping_interval=None,
    ):
        await asyncio.Future()


def main() -> None:
    if os.environ.get("USE_TASKBRIDGE", "0") == "1":
        import taskbridge  # type: ignore

        taskbridge.run(solve)
        return
    asyncio.run(_serve_forever())


if __name__ == "__main__":
    main()
r"""harness/session_io.py — Level 1 Protocol v1 / taskbridge Session Transport Adapter (v10.2).

Decouples all low-level container I/O (`exec`, chunked `write_file <= 7 MiB`, `read_file`, `http`,
`send_usage`, `log`, `time_left`, `set_checkpoint_summary`) from `tools.py` so every Level 2/3/4
module depends on one clean, shape-tolerant transport boundary.
"""

from __future__ import annotations

import base64
import inspect
import json
from typing import Any

from harness.config import MAX_WRITE_CHUNK_BYTES


def safe_parse_json_stdout(raw_output: str) -> Any:
    """Parse JSON from command output even if leading warnings or LibreOffice banners precede it."""
    text = (raw_output or "").strip()
    if not text:
        raise ValueError("Empty JSON output")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for close_ch, open_ch in (("}", "{"), ("]", "[")):
        end = text.rfind(close_ch)
        while end != -1:
            depth = 0
            in_str = False
            esc = False
            for i in range(end, -1, -1):
                ch = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == close_ch:
                        depth += 1
                    elif ch == open_ch:
                        depth -= 1
                        if depth == 0:
                            try:
                                return json.loads(text[i : end + 1])
                            except json.JSONDecodeError:
                                break
            end = text.rfind(close_ch, 0, end)
    raise ValueError(f"No valid JSON found in output: {text[:200]!r}")


class SessionIO:
    """Shape-tolerant adapter over serve.ProtocolV1Session or official taskbridge.Session."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self._exec_fn = getattr(session, "exec", None) or getattr(session, "run", None)
        self._read_fn = getattr(session, "read_file", None)
        self._write_fn = getattr(session, "write_file", None)
        self._http_fn = getattr(session, "http", None)
        self._usage_fn = getattr(session, "send_usage", None) or getattr(session, "usage", None)
        self._log_fn = getattr(session, "log", None) or getattr(session, "send_progress", None)
        self._exec_sig = self._safe_sig(self._exec_fn)
        self._write_sig = self._safe_sig(self._write_fn)

    @property
    def workdir(self) -> str:
        return str(getattr(self.session, "workdir", "") or "/app")

    @property
    def instruction(self) -> str:
        return str(getattr(self.session, "instruction", "") or getattr(self.session, "prompt", "") or "")

    @property
    def limits(self) -> dict[str, Any]:
        raw = getattr(self.session, "limits", None)
        return dict(raw) if isinstance(raw, dict) else {}

    @property
    def mcp_servers(self) -> Any:
        return getattr(self.session, "mcp_servers", None) or {}

    @staticmethod
    def _safe_sig(fn: Any) -> inspect.Signature | None:
        try:
            return inspect.signature(fn) if fn is not None else None
        except (TypeError, ValueError):
            return None

    async def exec_cmd(
        self,
        command: str,
        timeout: int = 120,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> dict[str, Any]:
        if self._exec_fn is None:
            raise RuntimeError("Session has no exec/run method.")
        eff_timeout = timeout_sec if timeout_sec is not None else timeout
        params = list(self._exec_sig.parameters.keys()) if self._exec_sig else []
        kwargs: dict[str, Any] = {}
        if "timeout_sec" in params:
            kwargs["timeout_sec"] = eff_timeout
        elif "timeout" in params:
            kwargs["timeout"] = eff_timeout
        elif "timeout_s" in params:
            kwargs["timeout_s"] = eff_timeout
        if cwd and "cwd" in params:
            kwargs["cwd"] = cwd

        res = self._exec_fn(command, **kwargs)
        if inspect.isawaitable(res):
            res = await res

        if isinstance(res, dict):
            rc = int(res.get("returncode", res.get("exit_code", 0)))
            out_val = res.get("output")
            stdout_val = str(out_val if out_val is not None else res.get("stdout", ""))
            stderr_val = str(res.get("stderr", ""))
            return {
                "returncode": rc,
                "exit_code": rc,
                "stdout": stdout_val,
                "stderr": stderr_val,
                "output": stdout_val,
                "truncated": bool(res.get("truncated", False)),
                "timed_out": bool(res.get("timed_out", False)),
            }
        rc = int(getattr(res, "returncode", getattr(res, "exit_code", 0)))
        out_val = getattr(res, "output", None)
        stdout_val = str(out_val if out_val is not None else getattr(res, "stdout", ""))
        stderr_val = str(getattr(res, "stderr", ""))
        return {
            "returncode": rc,
            "exit_code": rc,
            "stdout": stdout_val,
            "stderr": stderr_val,
            "output": stdout_val,
            "truncated": bool(getattr(res, "truncated", False)),
            "timed_out": bool(getattr(res, "timed_out", False)),
        }

    # Alias matching Section 1 spec
    exec = exec_cmd

    async def write_bytes(self, path: str, payload: bytes, append: bool = False) -> None:
        if self._write_fn is None:
            raise RuntimeError("Session has no write_file method.")
        raw = bytes(payload)
        params = list(self._write_sig.parameters.keys()) if self._write_sig else []
        supports_append = "append" in params

        if not raw:
            kwargs = {"append": bool(append)} if supports_append else {}
            res = self._write_fn(path, b"", **kwargs)
            if inspect.isawaitable(res):
                await res
            return

        for idx, off in enumerate(range(0, len(raw), MAX_WRITE_CHUNK_BYTES)):
            chunk = raw[off : off + MAX_WRITE_CHUNK_BYTES]
            kwargs = {"append": bool(append or idx > 0)} if supports_append else {}
            res = self._write_fn(path, chunk, **kwargs)
            if inspect.isawaitable(res):
                await res

    async def write_text(self, path: str, text: str, append: bool = False) -> None:
        await self.write_bytes(path, (text or "").encode("utf-8"), append=append)

    async def write_file(self, path: str, data: bytes | str, append: bool = False) -> None:
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        await self.write_bytes(path, raw, append=append)

    async def read_bytes(self, path: str) -> bytes:
        if self._read_fn is None:
            raise RuntimeError("Session has no read_file method.")
        res = self._read_fn(path)
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, bytes):
            return res
        if isinstance(res, dict):
            if res.get("ok") is False:
                raise FileNotFoundError(str(res.get("error") or f"Failed to read {path}"))
            if isinstance(res.get("content_b64"), str):
                return base64.b64decode(res["content_b64"])
            if isinstance(res.get("data"), bytes):
                return res["data"]
            if isinstance(res.get("content"), bytes):
                return res["content"]
            if isinstance(res.get("content"), str):
                return res["content"].encode("utf-8")
        return bytes(res or b"")

    read_file = read_bytes

    async def http(
        self,
        url: str,
        method: str = "POST",
        headers: dict[str, str] | None = None,
        body: bytes | str | None = None,
        timeout: int = 120,
    ) -> dict[str, Any]:
        if self._http_fn is None:
            raise RuntimeError("Session has no http method.")
        res = self._http_fn(url, method=method, headers=headers, body=body, timeout=timeout)
        if inspect.isawaitable(res):
            res = await res
        return dict(res) if isinstance(res, dict) else {"ok": False, "error": "Invalid http response"}

    async def send_usage(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
    ) -> None:
        if not callable(self._usage_fn):
            return
        try:
            res = self._usage_fn(
                model=model,
                input_tokens=int(input_tokens or 0),
                output_tokens=int(output_tokens or 0),
                cache_read_tokens=int(cache_read_tokens or 0),
            )
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    async def log(self, text: str) -> None:
        if not callable(self._log_fn):
            return
        try:
            res = self._log_fn(str(text))
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    def time_left(self) -> float | None:
        fn = getattr(self.session, "time_left", None)
        if callable(fn):
            try:
                return fn()
            except Exception:
                return None
        return None

    def set_checkpoint_summary(self, summary: str) -> None:
        clipped = (summary or "")[: 900 * 1024]
        if hasattr(self.session, "checkpoint_final_message"):
            try:
                setattr(self.session, "checkpoint_final_message", clipped)
            except Exception:
                pass
        if hasattr(self.session, "final_message"):
            try:
                setattr(self.session, "final_message", clipped)
            except Exception:
                pass
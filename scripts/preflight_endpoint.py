#!/usr/bin/env python3
r"""scripts/preflight_endpoint.py — N2 Zero-Dependency Endpoint Preflight Probe with Transient Retry."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BILLING_MARKERS = ("exceeded your current quota", "check your plan and billing", "perday", "insufficient_quota", "billing")
TRANSIENT_EXC = (
    http.client.RemoteDisconnected,
    http.client.HTTPException,
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    TimeoutError,
    socket.timeout,
)


def _load_env(path: str) -> None:
    if not path or not os.path.isfile(path):
        return
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _read_model_api(yaml_path: Path) -> str:
    m = re.search(r"^\s*model_api\s*:\s*([^\s#]+)", yaml_path.read_text(encoding="utf-8", errors="replace"), re.M)
    return m.group(1).strip().strip('"').strip("'") if m else ""


def probe(
    model_api: str,
    base_override: str = "",
    *,
    max_attempts: int = 3,
    backoff_sec: tuple[float, ...] = (1.0, 2.0),
) -> tuple[str, str]:
    prov, model = (model_api.split("/", 1) + [""])[:2]
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if prov == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={os.environ.get('GEMINI_API_KEY', '')}"
        body = json.dumps({"contents": [{"parts": [{"text": "ping"}]}]}).encode()
    elif prov in ("google-cloud", "openai", "openai-compatible"):
        default_base = "http://localhost:4000" if prov == "google-cloud" else (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1")
        base = (base_override or (os.environ.get("MODEL_PROXY_URL") if prov == "google-cloud" else "") or default_base).rstrip("/")
        url = base if base.endswith("/chat/completions") else (f"{base}/v1/chat/completions" if prov == "google-cloud" and not base.endswith("/v1") else f"{base}/chat/completions")
        key_env = {"google-cloud": "MODEL_PROXY_KEY", "openai-compatible": "MODEL_API_KEY", "openai": "OPENAI_API_KEY"}[prov]
        if os.environ.get(key_env):
            headers["Authorization"] = f"Bearer {os.environ[key_env]}"
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 4}).encode()
    elif prov == "anthropic":
        url = "https://api.anthropic.com/v1/messages"
        headers.update({"x-api-key": os.environ.get("ANTHROPIC_API_KEY", ""), "anthropic-version": "2023-06-01"})
        body = json.dumps({"model": model, "max_tokens": 4, "messages": [{"role": "user", "content": "ping"}]}).encode()
    else:
        return "ERROR", f"Unsupported model_api prefix: {model_api}"
    host = urllib.parse.urlparse(url).hostname or ""
    try:
        socket.getaddrinfo(host, None)
    except OSError as exc:
        return "DNS-fail", f"Cannot resolve {host}: {exc}"

    attempts = max(1, int(max_attempts))
    last_err = ""
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=15) as r:
                return "OK", f"HTTP {r.status} on {model_api}" + (f" (attempt {attempt})" if attempt > 1 else "")
        except urllib.error.HTTPError as exc:
            err = exc.read().decode("utf-8", errors="replace")[:400]
            if exc.code in (401, 403, 404):
                return str(exc.code), f"HTTP {exc.code} ({err})"
            if exc.code == 429:
                kind = "429-billing" if any(m in err.lower() for m in BILLING_MARKERS) else "429-RPM"
                return kind, f"HTTP 429 ({kind}): {err}"
            return "ERROR", f"HTTP {exc.code}: {err}"
        except (urllib.error.URLError, *TRANSIENT_EXC) as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                wait = backoff_sec[min(attempt - 1, len(backoff_sec) - 1)] if backoff_sec else 0.0
                if wait > 0:
                    time.sleep(wait)
                continue
            return "ERROR", f"{last_err} (after {attempts} attempts)"
        except Exception as exc:
            return "ERROR", f"{type(exc).__name__}: {exc}"
    return "ERROR", last_err or "unknown preflight error"


def main() -> int:
    ap = argparse.ArgumentParser(description="Preflight model endpoint before Docker build.")
    ap.add_argument("entry_dir", nargs="?", default=".")
    ap.add_argument("--env-file", default="")
    ap.add_argument("--model-base-url", default="")
    args = ap.parse_args()
    _load_env(args.env_file)
    model_api = _read_model_api(Path(args.entry_dir) / "submission.yaml")
    status, detail = probe(model_api, args.model_base_url)
    print(f"[PREFLIGHT] {status} | {model_api} | {detail}")
    if status == "429-billing":
        print("Dev ladder: R1 fresh GEMINI_API_KEY -> R2 OPENAI/ANTHROPIC -> R3 local openai-compatible + Caddy -> R4 kit/model_proxy/start.sh.")
    return 0 if status == "OK" else 2


if __name__ == "__main__":
    raise SystemExit(main())
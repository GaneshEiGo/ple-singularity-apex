r"""harness/mcp_router.py — Full Streamable HTTP MCP Router (protocol.md) with Lazy 500 KB Catalog Protection (v10.0).

Strictly obeys protocol.md MCP requirements:
  - Sends `Accept: application/json, text/event-stream` on every JSON-RPC POST
  - Runs `initialize` -> `notifications/initialized` -> `tools/list` -> `tools/call`
  - Captures and forwards BOTH `Mcp-Session-Id` AND `MCP-Protocol-Version` on all subsequent requests
  - Parses BOTH `application/json` AND multi-line `text/event-stream` (SSE) replies
  - Validates MCP URLs against protocol.md rules (no `.`, `..`, `\`, `%2F`, `%5C`, `;`, `%3B`)
  - Routes through evaluator `session.http(...)` (inside task container) with httpx fallback for local tests
  - 500 KB Catalog Protection: exposes tools directly when <= 20 tools & <= 40 KB schema; switches
    automatically to 3 compact meta-tools (`mcp_search_tools`, `mcp_get_tool_schema`, `mcp_call_tool`)
    when catalogs exceed 20 tools or 40 KB
"""

from __future__ import annotations

import ipaddress
import base64
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

MUTATING_VERBS = (
    "create", "update", "delete", "remove", "send", "post", "put", "patch",
    "write", "edit", "modify", "set", "approve", "reject", "submit", "cancel",
    "archive", "move", "upload", "schedule", "book", "assign",
)

READONLY_SWEEP_PATTERNS = (
    "list_messages", "list_emails", "list_mail", "inbox", "search_messages",
    "list_events", "calendar", "list_docs", "list_files", "list_notes",
    "list_channels", "list_threads", "list_issues", "list_tickets",
)

DIRECT_TOOL_MAX_COUNT = 20
DIRECT_SCHEMA_MAX_BYTES = 40 * 1024


def validate_mcp_url(url: str) -> bool:
    """Validate MCP URL against protocol.md & SSRF rules (no `.`, `..`, `\\`, `%2F`, `%5C`, `;`, `%3B`)."""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        return False
    raw_path = parsed.path or ""
    low_raw = raw.lower()
    if "\\" in raw or "%2f" in low_raw or "%5c" in low_raw or ";" in raw_path or "%3b" in low_raw:
        return False
    segments = [s for s in raw_path.split("/") if s]
    if any(seg in (".", "..") for seg in segments):
        return False
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1", "host.docker.internal"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_multicast:
            return False
    except ValueError:
        pass
    return True


def parse_sse_jsonrpc(raw_text: str) -> list[dict[str, Any]]:
    """Spec-compliant multi-line SSE (`text/event-stream`) parser for MCP Streamable HTTP."""
    events: list[dict[str, Any]] = []
    data_buf: list[str] = []

    def _flush() -> None:
        if not data_buf:
            return
        payload = "\n".join(data_buf).strip()
        data_buf.clear()
        if not payload or payload == "[DONE]":
            return
        try:
            obj = json.loads(payload)
            if isinstance(obj, dict):
                events.append(obj)
        except Exception:
            pass

    for line in (raw_text or "").splitlines():
        if line == "":
            _flush()
        elif line.startswith("data:"):
            data_buf.append(line[5:].lstrip(" "))
        elif line.startswith(":"):
            continue
    _flush()
    return events


@dataclass
class MCPToolEntry:
    server_name: str
    tool_name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)

    @property
    def qualified_name(self) -> str:
        return f"{self.server_name}__{self.tool_name}"

    @property
    def is_mutating(self) -> bool:
        low = self.tool_name.lower()
        return any(low.startswith(v) or f"_{v}" in low for v in MUTATING_VERBS)


class MCPServerEndpoint:
    """Streamable HTTP JSON-RPC + SSE client forwarding BOTH Mcp-Session-Id and MCP-Protocol-Version."""

    def __init__(
        self,
        name: str,
        url: str,
        headers: dict[str, str] | None = None,
        native_client: Any = None,
        session_http_fn: Any = None,
    ) -> None:
        self.name = name
        self.url = url
        self.headers = dict(headers or {})
        self.native_client = native_client
        self.session_http_fn = session_http_fn
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self._req_id = 0
        self._initialized = False
        self.http_calls_made = 0

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def _post_raw(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        body_dict: dict[str, Any],
    ) -> tuple[int, dict[str, str], str]:
        body_bytes = json.dumps(body_dict).encode("utf-8")
        target_url = self.url
        status = 500
        hdrs: dict[str, str] = {}
        text = ""
        for _hop in range(4):
            if not validate_mcp_url(target_url):
                raise ValueError(f"Blocked invalid MCP URL: {target_url}")
            if self.session_http_fn is not None:
                # CRITICAL FIX (v10.4): Always pass keyword arguments (url=..., method="POST") matching serve.py ProtocolV1Session.http
                self.http_calls_made += 1
                res = await self.session_http_fn(
                    url=target_url,
                    method="POST",
                    headers=headers,
                    body=body_bytes,
                    timeout_sec=120,
                )
                status = int(res.get("status", 200 if res.get("ok") else 500))
                hdrs = {str(k).lower(): str(v) for k, v in (res.get("headers") or {}).items()}
                body_b64 = res.get("body_b64")
                if isinstance(body_b64, str) and body_b64:
                    text = base64.b64decode(body_b64).decode("utf-8", errors="replace")
                else:
                    text = str(res.get("text") or "")
            else:
                self.http_calls_made += 1
                resp = await client.post(target_url, headers=headers, content=body_bytes)
                status = resp.status_code
                hdrs = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                text = resp.text

            # Protocol v1 does NOT follow 3xx redirects automatically (e.g. /mcp -> /mcp/)
            if status in (301, 302, 307, 308) and hdrs.get("location"):
                next_url = urljoin(target_url, hdrs["location"])
                if not validate_mcp_url(next_url):
                    raise ValueError(f"Blocked invalid MCP redirect target: {next_url}")
                target_url = next_url
                self.url = target_url
                continue
            return status, hdrs, text
        return status, hdrs, text

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    async def _rpc(
        self,
        client: httpx.AsyncClient,
        method: str,
        params: dict[str, Any] | None = None,
        is_notification: bool = False,
    ) -> dict[str, Any]:
        if not validate_mcp_url(self.url):
            raise ValueError(f"Blocked invalid MCP URL: {self.url}")

        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not is_notification:
            body["id"] = self._next_id()
        if params is not None:
            body["params"] = params

        status, hdrs, text = await self._post_raw(client, self._build_headers(), body)

        # 401/404 stale session recovery (single retry)
        if status in (401, 404) and self.session_id and method != "initialize":
            self.session_id = None
            self._initialized = False
            await self.initialize(client)
            status, hdrs, text = await self._post_raw(client, self._build_headers(), body)

        if status >= 400:
            raise RuntimeError(f"MCP HTTP {status} on {self.name}.{method}: {text[:400]}")

        if "mcp-session-id" in hdrs and hdrs["mcp-session-id"]:
            self.session_id = hdrs["mcp-session-id"]
        if "mcp-protocol-version" in hdrs and hdrs["mcp-protocol-version"]:
            self.protocol_version = hdrs["mcp-protocol-version"]

        if is_notification or not text.strip():
            return {"result": {}}

        ctype = hdrs.get("content-type", "").lower()
        if "text/event-stream" in ctype or text.lstrip().startswith("event:") or text.lstrip().startswith("data:"):
            msgs = parse_sse_jsonrpc(text)
            for m in reversed(msgs):
                if "result" in m or "error" in m:
                    return m
            return {"result": {}}
        return json.loads(text)

    async def initialize(self, client: httpx.AsyncClient) -> None:
        if self._initialized or self.native_client is not None:
            return
        res = await self._rpc(client, "initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "ple-singularity-apex-v10", "version": "10.0.0"},
        })
        result = res.get("result") or {}
        if isinstance(result, dict) and result.get("protocolVersion"):
            self.protocol_version = str(result["protocolVersion"])
        elif not self.protocol_version:
            self.protocol_version = "2025-03-26"
        self._initialized = True
        try:
            await self._rpc(client, "notifications/initialized", {}, is_notification=True)
        except Exception:
            pass

    async def list_tools(self, client: httpx.AsyncClient) -> list[MCPToolEntry]:
        if self.native_client is not None:
            raw = await self.native_client.list_tools()
            entries = []
            for t in raw or []:
                name = t.get("name") if isinstance(t, dict) else getattr(t, "name", "")
                desc = t.get("description", "") if isinstance(t, dict) else getattr(t, "description", "")
                schema = t.get("inputSchema", {}) if isinstance(t, dict) else getattr(t, "inputSchema", {})
                if name:
                    entries.append(MCPToolEntry(self.name, str(name), str(desc), dict(schema or {})))
            return entries

        await self.initialize(client)
        entries: list[MCPToolEntry] = []
        cursor: str | None = None
        for _ in range(30):
            params = {"cursor": cursor} if cursor else {}
            res = (await self._rpc(client, "tools/list", params)).get("result") or {}
            for t in res.get("tools") or []:
                entries.append(MCPToolEntry(
                    server_name=self.name,
                    tool_name=str(t.get("name", "")),
                    description=str(t.get("description", "")),
                    input_schema=dict(t.get("inputSchema") or {}),
                ))
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return entries

    async def call_tool(self, client: httpx.AsyncClient, tool_name: str, arguments: dict[str, Any]) -> Any:
        if self.native_client is not None:
            return await self.native_client.call_tool(tool_name, arguments)
        await self.initialize(client)
        res = await self._rpc(client, "tools/call", {"name": tool_name, "arguments": arguments})
        if "error" in res:
            raise RuntimeError(f"MCP error from {self.name}.{tool_name}: {res['error']}")
        return res.get("result")


class MCPRouter:
    """Adaptive MCP Router: direct exposure for small catalogs (<=20 tools & <=40KB), lazy 3-tool meta-router for 500KB+ catalogs."""

    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, read=120.0),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
        self.endpoints: dict[str, MCPServerEndpoint] = {}
        self.catalog: dict[str, MCPToolEntry] = {}
        self.discovery_log: list[dict[str, Any]] = []
        self.readonly_mode: bool = False
        self.mutation_log: list[dict[str, Any]] = []
        self.sweep_threads: list[str] = []

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def register_endpoint(self, endpoint: MCPServerEndpoint) -> None:
        self.endpoints[endpoint.name] = endpoint

    def register_from_session(self, session: Any) -> int:
        count = 0
        http_fn = getattr(session, "http", None) if callable(getattr(session, "http", None)) else None
        raw_servers = getattr(session, "mcp_servers", None) or getattr(session, "mcp_clients", None)
        if isinstance(raw_servers, dict):
            for name, spec in raw_servers.items():
                if isinstance(spec, str):
                    self.register_endpoint(MCPServerEndpoint(str(name), spec, session_http_fn=http_fn))
                    count += 1
                elif isinstance(spec, dict) and spec.get("url"):
                    self.register_endpoint(MCPServerEndpoint(str(name), str(spec["url"]), spec.get("headers"), session_http_fn=http_fn))
                    count += 1
                elif hasattr(spec, "list_tools") and hasattr(spec, "call_tool"):
                    self.register_endpoint(MCPServerEndpoint(str(name), "http://127.0.0.1", native_client=spec))
                    count += 1
        elif isinstance(raw_servers, list):
            for idx, spec in enumerate(raw_servers):
                if isinstance(spec, dict) and spec.get("url"):
                    name = str(spec.get("name") or f"mcp_{idx}")
                    self.register_endpoint(MCPServerEndpoint(name, str(spec["url"]), spec.get("headers"), session_http_fn=http_fn))
                    count += 1
        return count

    @property
    def http_calls_made(self) -> int:
        return sum(ep.http_calls_made for ep in self.endpoints.values())

    async def discover_all_tools(self) -> int:
        self.catalog.clear()
        self.discovery_log.clear()
        for ep in self.endpoints.values():
            try:
                entries = await ep.list_tools(self._client)
                for e in entries:
                    self.catalog[e.qualified_name] = e
                self.discovery_log.append({
                    "server": ep.name,
                    "url": ep.url,
                    "ok": True,
                    "session_id_present": bool(ep.session_id),
                    "protocol_version": ep.protocol_version,
                    "tool_count": len(entries),
                    "http_calls": ep.http_calls_made,
                })
            except Exception as exc:
                self.discovery_log.append({
                    "server": ep.name,
                    "url": ep.url,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "http_calls": ep.http_calls_made,
                })
                continue
        return len(self.catalog)

    def should_use_lazy_meta_tools(self) -> bool:
        """True if catalog > 20 tools OR serialized schema > 40 KB (500 KB catalog protection)."""
        if len(self.catalog) > DIRECT_TOOL_MAX_COUNT:
            return True
        total_bytes = sum(len(json.dumps(e.input_schema, default=str)) + len(e.description) for e in self.catalog.values())
        return total_bytes > DIRECT_SCHEMA_MAX_BYTES

    def get_exposed_tool_schemas(self) -> list[dict[str, Any]]:
        """Return either direct MCP OpenAI tool schemas (small catalogs) or 3 lightweight meta-tools (large catalogs)."""
        if not self.catalog:
            return []
        if not self.should_use_lazy_meta_tools():
            out: list[dict[str, Any]] = []
            for e in self.catalog.values():
                params = e.input_schema if isinstance(e.input_schema, dict) and e.input_schema.get("type") == "object" else {
                    "type": "object",
                    "properties": dict(e.input_schema.get("properties") or {}) if isinstance(e.input_schema, dict) else {},
                }
                out.append({
                    "type": "function",
                    "function": {
                        "name": f"mcp__{e.qualified_name}",
                        "description": f"[MCP:{e.server_name}] {e.description[:300]}",
                        "parameters": params,
                    },
                })
            return out

        return [
            {
                "type": "function",
                "function": {
                    "name": "mcp_search_tools",
                    "description": f"BM25 search over {len(self.catalog)} cached MCP tools. Returns matching server/tool names and summaries.",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "mcp_get_tool_schema",
                    "description": "Fetch the exact JSON input schema for one MCP tool name returned by mcp_search_tools.",
                    "parameters": {
                        "type": "object",
                        "properties": {"tool_name": {"type": "string"}},
                        "required": ["tool_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "mcp_call_tool",
                    "description": "Invoke an MCP tool by server + tool_name (or qualified server__tool_name).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "server": {"type": "string"},
                            "tool_name": {"type": "string"},
                            "arguments": {"type": "object"},
                        },
                        "required": ["tool_name"],
                    },
                },
            },
        ]

    def search_tools(self, query: str, limit: int = 15) -> list[dict[str, Any]]:
        """BM25 search with plural-stem normalization over cached MCP tools."""
        def _stem(w: str) -> str:
            return w[:-1] if len(w) > 3 and w.endswith("s") else w

        tokens = [_stem(w) for w in re.findall(r"[a-z0-9]+", (query or "").lower())]
        if not tokens or not self.catalog:
            return [
                {"server": e.server_name, "tool_name": e.tool_name, "qualified_name": e.qualified_name, "mutating": e.is_mutating, "description": e.description[:140]}
                for e in list(self.catalog.values())[:limit]
            ]

        docs = []
        df: dict[str, int] = {}
        for e in self.catalog.values():
            toks = [_stem(w) for w in re.findall(r"[a-z0-9]+", f"{e.server_name} {e.tool_name} {e.description}".lower())]
            docs.append((e, toks))
            for t in set(toks):
                df[t] = df.get(t, 0) + 1

        n_docs = len(docs)
        avgdl = sum(len(d[1]) for d in docs) / max(1, n_docs)
        k1, b = 1.5, 0.75
        scored: list[tuple[float, MCPToolEntry]] = []
        for entry, toks in docs:
            dl = len(toks)
            score = 0.0
            for q in tokens:
                tf = toks.count(q)
                if tf == 0:
                    continue
                idf = math.log(1.0 + (n_docs - df.get(q, 0) + 0.5) / (df.get(q, 0) + 0.5))
                score += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / max(1.0, avgdl)))
            if score > 0:
                scored.append((score, entry))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {
                "server": e.server_name,
                "tool_name": e.tool_name,
                "qualified_name": e.qualified_name,
                "score": round(s, 3),
                "mutating": e.is_mutating,
                "description": e.description[:160],
            }
            for s, e in scored[:limit]
        ]

    # Backward-compatible alias
    discover_bm25 = search_tools

    def _resolve_entry(self, tool_name: str, server: str = "") -> MCPToolEntry | None:
        if tool_name in self.catalog:
            return self.catalog[tool_name]
        if server and f"{server}__{tool_name}" in self.catalog:
            return self.catalog[f"{server}__{tool_name}"]
        for e in self.catalog.values():
            if e.tool_name == tool_name and (not server or e.server_name == server):
                return e
        return None

    def get_tool_schema(self, tool_name: str) -> dict[str, Any]:
        e = self._resolve_entry(tool_name)
        if not e:
            return {"error": f"Unknown MCP tool '{tool_name}'. Call mcp_search_tools first."}
        return {
            "server": e.server_name,
            "tool_name": e.tool_name,
            "qualified_name": e.qualified_name,
            "mutating": e.is_mutating,
            "description": e.description,
            "input_schema": e.input_schema,
        }

    async def invoke(self, tool_name: str, arguments: dict[str, Any] | None = None, server: str = "") -> dict[str, Any]:
        e = self._resolve_entry(tool_name, server=server)
        if not e:
            return {"error": f"Unknown MCP tool '{tool_name}' (server={server!r})."}
        if self.readonly_mode and e.is_mutating:
            return {"error": f"BLOCKED: Cold Red Team is read-only; cannot invoke mutating tool '{e.qualified_name}'."}
        ep = self.endpoints.get(e.server_name)
        if not ep:
            return {"error": f"MCP server '{e.server_name}' unavailable."}
        result = await ep.call_tool(self._client, e.tool_name, arguments or {})
        if e.is_mutating:
            self.mutation_log.append({
                "tool": e.qualified_name,
                "server": e.server_name,
                "args_keys": sorted((arguments or {}).keys()),
                "verified": False,
            })
            return {"ok": True, "mutated": True, "reminder": "Perform post-mutation readback to verify state.", "result": result}
        # Mark matching prior mutations on the same server as read-after-write verified
        for _m in self.mutation_log:
            if not _m.get("verified") and _m.get("server") == e.server_name:
                _m["verified"] = True
                _m["verified_by"] = e.qualified_name
        return {"ok": True, "mutated": False, "result": result}

    def unverified_mutations(self) -> list[dict[str, Any]]:
        """Return all mutating MCP calls that have not yet been followed by a readback on the same server."""
        return [m for m in self.mutation_log if not m.get("verified")]

    async def turn0_readonly_sweep(self) -> list[dict[str, Any]]:
        findings: list[dict[str, Any]] = []
        for entry in self.catalog.values():
            if entry.is_mutating:
                continue
            low = entry.tool_name.lower()
            if any(p in low for p in READONLY_SWEEP_PATTERNS):
                req = (entry.input_schema.get("required") or []) if isinstance(entry.input_schema, dict) else []
                if req:
                    continue
                try:
                    res = await self.invoke(entry.qualified_name, {})
                    snippet = json.dumps(res.get("result"), default=str)[:1200]
                    findings.append({"tool": entry.qualified_name, "preview": snippet})
                    self.sweep_threads.append(entry.qualified_name)
                    if not hasattr(self, "world_baseline"):
                        self.world_baseline = {}
                    self.world_baseline[entry.qualified_name] = snippet
                except Exception:
                    continue
        return findings
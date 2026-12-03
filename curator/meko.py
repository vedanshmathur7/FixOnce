"""The curator's only door to Meko. It can do exactly three things:

  read   GET  {MEKO_API_URL}/memories?datapack_id=...&page=N&page_size=100   (REST, any datapack)
  write  MCP  conversation_create, memory_add                               (--apply, target datapack only)

There is deliberately no code path to promote, edit, remove or keep anything private: `MekoWriter.call`
refuses every tool name outside ALLOWED_TOOLS, and the reader only sends GET.
The API key goes in one header and is never printed, logged or put in an error message.
"""
from __future__ import annotations

import itertools
import json
import time
from pathlib import Path
from typing import Any

import httpx

API_URL = "https://api.mekodata.ai/api/v1"
MCP_URL = "https://mcp.mekodata.ai/mcp"
USER_AGENT = "fixonce-curator/0.1"  # Meko rejects requests without a User-Agent
ALLOWED_TOOLS = frozenset({"conversation_create", "memory_add"})
PAGE_SIZE = 100  # the documented maximum
MAX_PAGES = 200


class CuratorError(RuntimeError):
    pass


def _error_text(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        if isinstance(err, dict):
            return f"{err.get('code', '')} {err.get('message', '')}".strip()
        return str(err)[:200]
    except (ValueError, AttributeError):
        return resp.text[:200]


class MekoReader:
    """Read-only. Lists a datapack's regular (unpromoted) memories through the REST API."""

    def __init__(self, api_key: str, api_url: str = API_URL, transport: httpx.BaseTransport | None = None):
        if not api_key:
            raise CuratorError("MEKO_API_KEY is empty")
        self._headers = {"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT, "Accept": "application/json"}
        self._url = api_url.rstrip("/")
        self._transport = transport

    def _get(self, path: str, params: dict) -> Any:
        with httpx.Client(timeout=60, transport=self._transport) as http:
            for attempt in range(4):
                resp = http.get(self._url + path, params=params, headers=self._headers)
                if resp.status_code == 429 and attempt < 3:
                    time.sleep(min(int(resp.headers.get("Retry-After", "10") or 10), 60))
                    continue
                break
        if resp.status_code in (401, 403):
            raise CuratorError(f"Meko refused the key (HTTP {resp.status_code}: {_error_text(resp)}). Check MEKO_API_KEY.")
        if resp.status_code >= 400:
            raise CuratorError(f"GET {path} failed: HTTP {resp.status_code} {_error_text(resp)}")
        return resp.json()

    def memories(self, datapack_id: str) -> list[dict]:
        if not datapack_id:
            raise CuratorError("datapack id is empty")
        out: list[dict] = []
        seen: set[str] = set()
        for page in range(1, MAX_PAGES + 1):
            body = self._get("/memories", {"datapack_id": datapack_id, "page": page, "page_size": PAGE_SIZE})
            data = body.get("data", body) if isinstance(body, dict) else body
            rows = data.get("memories", []) if isinstance(data, dict) else data
            new = [r for r in rows or [] if isinstance(r, dict) and str(r.get("id")) not in seen]
            seen.update(str(r.get("id")) for r in new)
            out.extend(new)
            if len(rows or []) < PAGE_SIZE or not new:  # last page, or a server that ignores `page`
                break
        return out


class FileReader:
    """Reads memories from a JSON file instead of Meko: a list, or a saved REST response."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def memories(self, datapack_id: str | None = None) -> list[dict]:
        body = json.loads(self.path.read_text())
        if isinstance(body, dict):
            body = body.get("data", body)
            body = body.get("memories", []) if isinstance(body, dict) else body
        return list(body)


class MekoWriter:
    """Write-only, and only `conversation_create` + `memory_add`, into one datapack (the curated target)."""

    def __init__(self, api_key: str, datapack_id: str, mcp_url: str = MCP_URL,
                 transport: httpx.BaseTransport | None = None, agent_id: str = "curator"):
        if not api_key:
            raise CuratorError("MEKO_API_KEY is empty")
        if not datapack_id:
            raise CuratorError("target datapack id is empty")
        self._key = api_key
        self._url = mcp_url
        self._transport = transport
        self.datapack_id = datapack_id
        self.agent_id = agent_id
        self._session: str | None = None
        self._ids = itertools.count(1)
        self._conversation: str | None = None

    def _headers(self) -> dict:
        h = {"Authorization": f"Bearer {self._key}", "User-Agent": USER_AGENT,
             "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if self._session:
            h["Mcp-Session-Id"] = self._session
        return h

    def _rpc(self, method: str, params: dict | None = None, notify: bool = False) -> Any:
        body: dict = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        rid = None if notify else next(self._ids)
        if rid is not None:
            body["id"] = rid
        with httpx.Client(timeout=60, transport=self._transport) as http:
            resp = http.post(self._url, headers=self._headers(), json=body)
        if resp.status_code >= 400:
            raise CuratorError(f"MCP {method} failed: HTTP {resp.status_code} {_error_text(resp)}")
        if method == "initialize":
            self._session = resp.headers.get("mcp-session-id")
        if notify:
            return None
        msg = _rpc_message(resp, rid)
        if "error" in msg:
            raise CuratorError(f"MCP {method} failed: {msg['error']}")
        return msg.get("result", {})

    def _ensure(self) -> None:
        if self._session is None:
            self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                     "clientInfo": {"name": "fixonce-curator", "version": "0.1"}})
            self._rpc("notifications/initialized", notify=True)

    def call(self, tool: str, arguments: dict) -> Any:
        if tool not in ALLOWED_TOOLS:
            raise CuratorError(f"the curator never calls {tool!r}")
        self._ensure()
        args = {k: v for k, v in arguments.items() if v is not None}
        args["datapack_id"] = self.datapack_id  # always the target; callers cannot point it elsewhere
        result = self._rpc("tools/call", {"name": tool, "arguments": args})
        payload = _unwrap(result)
        if result.get("isError") or (isinstance(payload, dict) and payload.get("error")):
            raise CuratorError(f"{tool} failed: {str(payload)[:300]}")
        return payload

    def conversation(self) -> str:
        if self._conversation is None:
            got = self.call("conversation_create", {"agent_id": self.agent_id, "title": "Learning Curator apply"})
            cid = got.get("id") if isinstance(got, dict) else None
            if not cid:
                raise CuratorError("conversation_create returned no id")
            self._conversation = cid
        return self._conversation

    def add(self, text: str, metadata: dict) -> str | None:
        got = self.call("memory_add", {"text": text, "metadata": json.dumps(metadata), "agent_id": self.agent_id,
                                       "conversation_id": self.conversation()})
        rows = got.get("results") if isinstance(got, dict) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return rows[0].get("id")
        return got.get("id") if isinstance(got, dict) else None


def _rpc_message(resp: httpx.Response, rid: int | None) -> dict:
    if "text/event-stream" in resp.headers.get("content-type", ""):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                try:
                    msg = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                if msg.get("id") == rid:
                    return msg
        raise CuratorError("no JSON-RPC response in the event stream")
    return resp.json() if resp.content else {}


def _unwrap(result: dict) -> Any:
    """Meko wraps payloads as structuredContent {"result": "<json text>"}."""
    sc = result.get("structuredContent")
    if isinstance(sc, dict) and set(sc) == {"result"} and isinstance(sc["result"], str):
        sc = sc["result"]
    if sc is None:
        sc = "\n".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
    if isinstance(sc, str):
        try:
            return json.loads(sc)
        except json.JSONDecodeError:
            return sc
    return sc

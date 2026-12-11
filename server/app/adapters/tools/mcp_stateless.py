"""A client for MCP servers of the stateless ``2026-07-28`` revision.

That revision drops the ``initialize`` handshake: every request stands alone,
declares its protocol version and the client's capabilities in ``_meta``,
and repeats its method (and, for ``tools/call``, the tool's name) in the
``Mcp-Method`` and ``Mcp-Name`` headers. One call is then two plain HTTP
requests, ``tools/list`` and ``tools/call``, with no session to open or
close. The MCP SDK SOIT depends on speaks only the revisions before it, so
the adapter tries this client first and falls back to the SDK's session for
a server that refuses the revision (:class:`LegacyMCPServer`).
"""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
from mcp import types

MODERN_PROTOCOL_VERSION = "2026-07-28"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
UNSUPPORTED_PROTOCOL_VERSION = -32022

_LEGACY_STATUSES = frozenset({400, 404, 405, 406, 415})
"""What a server of an earlier revision answers a request with no session or
handshake: a missing session id, an unknown protocol version header, or a
transport that takes only event streams."""

_MAX_LIST_PAGES = 50


class LegacyMCPServer(Exception):
    """The server does not speak the stateless revision; use a session."""


class MCPProtocolError(Exception):
    """The server answered a request with a JSON-RPC error."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"MCP error {code}: {message}")
        self.code = code


def _header_value(value: str) -> str:
    """A header value, base64-wrapped when it is not plain ASCII."""

    try:
        value.encode("ascii")
    except UnicodeEncodeError:
        return "=?base64?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="
    return value


def _message_from_event_stream(text: str, request_id: int) -> dict[str, Any] | None:
    """The JSON-RPC answer to ``request_id`` among a stream's events."""

    data: list[str] = []
    for line in [*text.splitlines(), ""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
            continue
        if line or not data:
            continue
        try:
            message = json.loads("\n".join(data))
        except ValueError:
            message = None
        data = []
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    return None


class StatelessMCPSession:
    """Requests to one server of the stateless revision, over a governed client."""

    def __init__(self, http_client: httpx.AsyncClient, endpoint: str, *, client_version: str) -> None:
        self._http = http_client
        self._endpoint = endpoint
        self._client_info = {"name": "soit", "version": client_version}
        self._next_id = 0
        self._answered = False
        """Whether the server has answered one request: until then, a refusal
        may mean the server speaks an earlier revision."""

    async def initialize(self) -> None:
        """Nothing to negotiate: every request declares its own version."""

    async def list_tools(self) -> types.ListToolsResult:
        tools: list[types.Tool] = []
        cursor: str | None = None
        for _ in range(_MAX_LIST_PAGES):
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            page = types.ListToolsResult.model_validate(await self._request("tools/list", params))
            tools.extend(page.tools)
            cursor = page.nextCursor
            if not cursor:
                break
        return types.ListToolsResult(tools=tools)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> types.CallToolResult:
        result = await self._request("tools/call", {"name": name, "arguments": arguments or {}}, name=name)
        return types.CallToolResult.model_validate(result)

    async def _request(self, method: str, params: dict[str, Any], *, name: str | None = None) -> dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        meta = {
            META_VERSION: MODERN_PROTOCOL_VERSION,
            META_CLIENT_CAPABILITIES: {},
            META_CLIENT_INFO: self._client_info,
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MODERN_PROTOCOL_VERSION,
            "Mcp-Method": method,
        }
        if name is not None:
            headers["Mcp-Name"] = _header_value(name)
        response = await self._http.post(
            self._endpoint,
            json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": {**params, "_meta": meta}},
            headers=headers,
        )
        if response.status_code in (401, 403):
            # Raised as the SDK's transport does, so the adapter reads the
            # server's authorization challenge from it the same way.
            response.raise_for_status()
        message = self._message(response, request_id)
        if not self._answered and (response.status_code in _LEGACY_STATUSES or message is None):
            raise LegacyMCPServer(f"HTTP {response.status_code} to a {MODERN_PROTOCOL_VERSION} request")
        if message is None:
            response.raise_for_status()
            raise MCPProtocolError(-32603, "The server's answer carried no JSON-RPC response")
        error = message.get("error")
        if isinstance(error, dict):
            code = int(error.get("code") or 0)
            if code == UNSUPPORTED_PROTOCOL_VERSION and not self._answered:
                raise LegacyMCPServer(str(error.get("message") or "Unsupported protocol version"))
            raise MCPProtocolError(code, str(error.get("message") or "unknown error"))
        self._answered = True
        result = message.get("result")
        return result if isinstance(result, dict) else {}

    @staticmethod
    def _message(response: httpx.Response, request_id: int) -> dict[str, Any] | None:
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            return _message_from_event_stream(response.text, request_id)
        try:
            message = response.json()
        except ValueError:
            return None
        return message if isinstance(message, dict) else None

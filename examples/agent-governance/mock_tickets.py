"""A stand-in ticket system that speaks MCP, for the agent governance demo.

    DEMO_TICKETS_TOKEN=... python mock_tickets.py --port 9320

It serves two tools at ``/mcp`` over the streamable HTTP transport, answering
each request with JSON: ``search_tickets`` reads and ``create_ticket`` writes.
Every request must carry ``Authorization: Bearer $DEMO_TICKETS_TOKEN``, the
credential SOIT keeps as a secret and sends on the agent's behalf; the agent
never holds it. ``GET /calls`` (no credential, loopback only) lists the calls
it received, so the demo can show what reached the system and what did not.

Standard library only. Not a ticket system: tickets live in memory.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

TOOLS = [
    {
        "name": "search_tickets",
        "description": "Search the ticket system by keyword.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "create_ticket",
        "description": "Open a ticket in the ticket system.",
        "inputSchema": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["title"],
        },
    },
]

_lock = threading.Lock()
_tickets: list[dict[str, Any]] = [
    {"id": "T-1001", "title": "VPN drops every hour", "status": "open"},
    {"id": "T-1002", "title": "Printer on floor 3 jams", "status": "closed"},
]
_calls: list[dict[str, Any]] = []


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        _calls.append({"tool": name, "arguments": arguments, "at": datetime.now(UTC).isoformat()})
        if name == "search_tickets":
            query = str(arguments.get("query") or "").lower()
            found = [ticket for ticket in _tickets if query in ticket["title"].lower()]
            return {"tickets": found}
        if name == "create_ticket":
            ticket = {
                "id": f"T-{1001 + len(_tickets)}",
                "title": str(arguments.get("title") or ""),
                "status": "open",
            }
            _tickets.append(ticket)
            return {"created": ticket}
    raise KeyError(name)


class Handler(BaseHTTPRequestHandler):
    token = ""

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"tickets: {fmt % args}\n")

    def _send(self, status: int, body: Any = None) -> None:
        payload = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        if self.path == "/calls":
            with _lock:
                self._send(200, {"calls": list(_calls), "tickets": list(_tickets)})
            return
        # No server-to-client stream: the client polls nothing and opens none.
        self._send(405)

    def do_DELETE(self) -> None:  # noqa: N802
        self._send(405)

    def do_POST(self) -> None:  # noqa: N802
        if self.path.rstrip("/") != "/mcp":
            self._send(404)
            return
        supplied = self.headers.get("Authorization", "")
        if not hmac.compare_digest(supplied, f"Bearer {self.token}"):
            self._send(401, {"error": "missing or wrong ticket system credential"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            message = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        if "id" not in message:
            self._send(202)
            return
        self._send(200, {"jsonrpc": "2.0", "id": message["id"], **self._answer(message)})

    def _answer(self, message: dict[str, Any]) -> dict[str, Any]:
        method = message.get("method")
        params = message.get("params") or {}
        if method == "initialize":
            return {
                "result": {
                    "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "demo-tickets", "version": "1.0.0"},
                }
            }
        if method == "ping":
            return {"result": {}}
        if method == "tools/list":
            return {"result": {"tools": TOOLS}}
        if method == "tools/call":
            try:
                result = _call_tool(str(params.get("name")), params.get("arguments") or {})
            except KeyError:
                return {"error": {"code": -32602, "message": f"Unknown tool: {params.get('name')}"}}
            return {
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result)}],
                    "structuredContent": result,
                    "isError": False,
                }
            }
        return {"error": {"code": -32601, "message": f"Method not found: {method}"}}


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock ticket system served over MCP")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9320)
    args = parser.parse_args()
    token = os.environ.get("DEMO_TICKETS_TOKEN")
    if not token:
        print("Set DEMO_TICKETS_TOKEN to the credential the ticket system accepts", file=sys.stderr)
        return 2
    Handler.token = token
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"tickets: MCP on http://{args.host}:{args.port}/mcp, calls at /calls", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Govern an agent that runs elsewhere: set up, check and tear down the demo.

    python governance_demo.py setup    --tickets-url http://127.0.0.1:9320/mcp
    python governance_demo.py check    --state demo-state.json
    python governance_demo.py teardown --state demo-state.json

The agent (Claude Code, Cursor, or any MCP client) is not built in SOIT. It
reaches a company's ticket system only through SOIT's MCP endpoint, with a SOIT
API key. ``setup`` signs in as a workspace owner or admin (``SOIT_ADMIN_EMAIL``
and ``SOIT_ADMIN_PASSWORD``, or ``SOIT_ADMIN_TOKEN``) and makes that so:

- the ticket system's credential (``DEMO_TICKETS_TOKEN``) becomes a SOIT
  secret, sent to the system by SOIT and never given to the agent;
- the ticket system is installed as a plugin whose MCP server exports
  ``search_tickets``, priced per call, and ``create_ticket``, priced and
  gated by approval;
- the agent's API key may call those two tools and nothing else, under a
  small daily budget.

``check`` then acts as the agent over ``/mcp`` and as a reviewer over the API,
and writes ``demo-report.json`` and ``demo-report.md``: what the agent may
see, that a read runs at once and is priced, that a write waits for approval,
runs once approved and is closed on the server when rejected, that the
credential never reaches the agent, and that each run's audit trail and
evidence bundle can be taken away. ``teardown`` removes what ``setup`` made.

Reuses the HTTP helpers of the pilot kit (``../pilot``). Needs ``httpx``.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import time
import uuid
import zipfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pilot"))
from pilot_acceptance import (  # noqa: E402
    Check,
    PilotError,
    Soit,
    _is_private,
    admin_session,
)

PLUGIN = "demo-tickets"
SERVER = "tickets"
SEARCH = f"mcp_tool:{SERVER}:search_tickets"
CREATE = f"mcp_tool:{SERVER}:create_ticket"
SEARCH_PRICE = "0.001"
CREATE_PRICE = "0.01"
CLOSE_WAIT_SECONDS = 30


def _package(tickets_url: str, secret_id: str) -> bytes:
    """A plugin whose one export is the ticket system's MCP server."""

    host = urlparse(tickets_url).hostname or ""
    server = {
        "name": SERVER,
        "description": "The company ticket system (demo).",
        "transport": "streamable_http",
        "endpoint": tickets_url,
        "auth_config": {"type": "bearer", "secret_id": secret_id},
        "capabilities_json": {
            "tools": [
                {
                    "name": "search_tickets",
                    "description": "Search the ticket system by keyword.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                    "policy": {"pricing": {"currency": "USD", "call": SEARCH_PRICE}},
                },
                {
                    "name": "create_ticket",
                    "description": "Open a ticket in the ticket system.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
                        "required": ["title"],
                    },
                    "policy": {
                        "approval": {"mode": "required", "risk_level": "high"},
                        "pricing": {"currency": "USD", "call": CREATE_PRICE},
                    },
                },
            ]
        },
    }
    spec = {
        "name": PLUGIN,
        "publisher": "soit-demo",
        "version": "1.0.0",
        "plugin_type": "mcp",
        "runtime_level": "L0",
        "capabilities": ["mcp_servers"],
        "exports": {"mcp_servers": [f"mcp_server:{SERVER}"]},
        "artifacts": {"mcp_servers": {f"mcp_server:{SERVER}": f"mcp/{SERVER}.json"}},
        "permissions": {"network": [host]},
        "integrity": {"digest": "sha256:local"},
    }
    # No plugin runtime: SOIT calls the MCP server itself.
    manifest = {"name": PLUGIN, "version": "1.0.0", "spec": spec}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("plugin.json", json.dumps(manifest))
        archive.writestr(f"mcp/{SERVER}.json", json.dumps(server))
    return buffer.getvalue()


# --- setup -----------------------------------------------------------------


def setup(base_url: str, tickets_url: str, models: list[str], state_path: Path) -> None:
    token = os.environ.get("DEMO_TICKETS_TOKEN")
    if not token:
        raise PilotError("Set DEMO_TICKETS_TOKEN to the credential the ticket system accepts")
    admin, workspace_id = admin_session(base_url)
    state: dict[str, Any] = {
        "soit_url": base_url,
        "workspace_id": workspace_id,
        "tickets_url": tickets_url,
        "created_at": datetime.now(UTC).isoformat(),
    }

    def save() -> None:
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        try:
            os.chmod(state_path, 0o600)
        except OSError:
            pass

    try:
        host = urlparse(tickets_url).hostname or ""
        if _is_private(host):
            egress = admin.api("GET", "/api/v1/security/egress/workspace")
            allowlist = list(egress.get("allowlist") or [])
            if host not in allowlist:
                admin.api(
                    "PUT",
                    "/api/v1/security/egress/workspace",
                    json_body={"allowlist": [*allowlist, host], "blocklist": list(egress.get("blocklist") or [])},
                )
                state["egress_host_added"] = host
            print(f"egress: {host} allowed (the API also needs EGRESS_PRIVATE_NETWORKS to name it)")

        secret = admin.api(
            "POST", "/api/v1/secrets", json_body={"name": f"demo-tickets-{uuid.uuid4().hex[:6]}", "value": token}
        )
        state["secret_id"] = secret["id"]
        save()

        response = admin.raw(
            "POST",
            "/api/v1/plugins/package",
            params={"mode": "auto"},
            files={"package": (f"{PLUGIN}.zip", _package(tickets_url, secret["id"]), "application/zip")},
        )
        body = response.json() if response.content else {}
        if response.status_code >= 400:
            raise PilotError(f"plugin upload: HTTP {response.status_code} {body.get('code')}: {body.get('message')}")
        uploaded = body.get("data") or body
        state["plugin_id"] = uploaded["plugin"]["id"]
        save()

        tools = {tool.get("ref") or tool.get("tool_ref"): tool for tool in _items(admin.api("GET", "/api/v1/tools"))}
        missing = [ref for ref in (SEARCH, CREATE) if ref not in tools]
        if missing:
            raise PilotError(f"the plugin installed but its tools are not listed: {missing}")

        key_body: dict[str, Any] = {
            "name": "demo-agent",
            "scopes": ["write"],
            "expires_in_days": 7,
            "allowed_tools": [SEARCH, CREATE],
        }
        if models:
            key_body["allowed_models"] = models
        key = admin.api("POST", "/api/v1/api-keys", json_body=key_body)
        state["api_key"] = {"id": key["item"]["id"], "secret": key["api_key"]}
        save()

        budget = admin.api(
            "POST",
            "/api/v1/billing/budgets",
            json_body={
                "name": "Demo agent daily",
                "scope_kind": "api_key",
                "scope_id": key["item"]["id"],
                "period": "day",
                "amount": "5",
                "currency": "USD",
                "hard_stop": True,
            },
        )
        state["budget_id"] = budget["id"]
        save()
    except Exception:
        save()
        print(f"setup stopped; what it created is in {state_path}, run teardown to remove it", file=sys.stderr)
        raise
    print(f"setup done: {state_path} (holds the agent's key, keep it private)")
    print(f"  tools: {SEARCH} (priced), {CREATE} (priced, needs approval)")
    print(f"  agent key: export SOIT_API_KEY=$(python -c \"import json;print(json.load(open('{state_path}'))['api_key']['secret'])\")")


def _items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        return list(data.get("items") or data.get("tools") or [])
    return list(data or [])


# --- checks ----------------------------------------------------------------


class Demo:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.admin, _ = admin_session(state["soit_url"])
        self.agent = Soit(state["soit_url"], state["api_key"]["secret"])
        self.token = os.environ.get("DEMO_TICKETS_TOKEN") or ""
        self.started = datetime.now(UTC)
        self.checks: list[Check] = []
        self.names: dict[str, str] = {}
        self.run_ids: list[str] = []
        self.texts: list[str] = []

    def run(self, name: str, fn: Any) -> None:
        check = Check(name)
        start = time.monotonic()
        try:
            if fn(check) == "skip":
                check.status = "skip"
        except AssertionError as exc:
            check.status, check.detail = "fail", str(exc) or check.detail
        except Exception as exc:  # noqa: BLE001 - a check that errors is a failed check
            check.status, check.detail = "fail", f"{type(exc).__name__}: {exc}"
        check.seconds = round(time.monotonic() - start, 2)
        self.checks.append(check)
        print(f"[{check.status.upper():4}] {name}{' - ' + check.detail if check.detail else ''}", flush=True)

    # The agent's side: plain JSON-RPC over /mcp, as any MCP client sends it.

    def mcp(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method}
        if params is not None:
            body["params"] = params
        response = self.agent.raw("POST", "/mcp", json=body)
        assert response.status_code == 200, f"/mcp {method}: HTTP {response.status_code} {response.text[:200]}"
        self.texts.append(response.text)
        return response.json()

    def call(self, ref: str, arguments: dict[str, Any]) -> dict[str, Any]:
        answer = self.mcp("tools/call", {"name": self.names[ref], "arguments": arguments})
        assert "result" in answer, f"tools/call {ref}: {answer.get('error')}"
        result = answer["result"]
        run_id = (result.get("_meta") or {}).get("ai.soit/run_id")
        if run_id and run_id not in self.run_ids:
            self.run_ids.append(run_id)
        return result

    def resolve(self, approval_id: str, status: str, note: str) -> None:
        self.admin.api(
            "POST",
            f"/api/v1/observe/approvals/{approval_id}/resolve",
            json_body={"status": status, "resolution_note": note},
        )

    def tickets_calls(self) -> list[dict[str, Any]]:
        return list(httpx.get(f"{_origin(self.state['tickets_url'])}/calls", timeout=10).json()["calls"])

    def run_detail(self, run_id: str) -> dict[str, Any]:
        return self.admin.api("GET", f"/api/v1/runs/{run_id}")

    # Each check takes its Check, fills detail and evidence, and asserts.

    def scope(self, check: Check) -> None:
        tools = self.mcp("tools/list")["result"]["tools"]
        self.names = {(tool.get("_meta") or {}).get("ai.soit/tool_ref"): tool["name"] for tool in tools}
        check.evidence = {"offered": sorted(self.names.values())}
        assert set(self.names) == {SEARCH, CREATE}, f"the key is offered {sorted(self.names)}"
        refused = self.mcp("tools/call", {"name": "function_time_now", "arguments": {}})
        check.evidence["outside_the_list"] = refused.get("error")
        assert (refused.get("error") or {}).get("code") == -32602, f"a tool outside the key's list answered {refused}"
        check.detail = f"offered {sorted(self.names.values())}; any other tool is unknown to the agent"

    def read_runs(self, check: Check) -> None:
        before = len(self.tickets_calls())
        result = self.call(SEARCH, {"query": "vpn"})
        assert result.get("isError") is False, f"search failed: {result.get('content')}"
        found = (result.get("structuredContent") or {}).get("tickets") or []
        assert found, "the search found nothing"
        assert len(self.tickets_calls()) == before + 1, "the ticket system did not see the call"
        run_id = result["_meta"]["ai.soit/run_id"]
        costs = self.run_detail(run_id).get("costs") or []
        priced = [c for c in costs if c.get("currency") == "USD" and c.get("amount") is not None]
        check.evidence = {"run_id": run_id, "tickets": found, "costs": costs}
        assert priced, f"the call was not priced: {costs}"
        check.detail = f"run {run_id}, {len(found)} ticket(s), cost {priced[0]['amount']} USD"

    def write_waits_then_runs(self, check: Check) -> None:
        arguments = {"title": f"Demo ticket {uuid.uuid4().hex[:6]}", "body": "Opened by the agent"}
        before = len(self.tickets_calls())
        waiting = self.call(CREATE, arguments)
        meta = waiting.get("_meta") or {}
        approval_id = meta.get("ai.soit/approval_id")
        assert waiting.get("isError") is True and approval_id, f"the write did not wait: {waiting.get('content')}"
        assert len(self.tickets_calls()) == before, "the write reached the ticket system before approval"
        self.resolve(approval_id, "approved", "Demo: approved")
        done = self.call(CREATE, arguments)
        assert done.get("isError") is False, f"the approved call did not run: {done.get('content')}"
        created = (done.get("structuredContent") or {}).get("created") or {}
        assert len(self.tickets_calls()) == before + 1, "the approved call reached the system more or less than once"
        check.evidence = {"approval_id": approval_id, "run_id": meta.get("ai.soit/run_id"), "created": created}
        check.detail = f"waited on {approval_id}, then created {created.get('id')} once"

    def rejected_write_closes(self, check: Check) -> None:
        arguments = {"title": f"Delete production {uuid.uuid4().hex[:6]}"}
        before = len(self.tickets_calls())
        waiting = self.call(CREATE, arguments)
        meta = waiting.get("_meta") or {}
        approval_id, run_id = meta.get("ai.soit/approval_id"), meta.get("ai.soit/run_id")
        assert approval_id, f"the write did not wait: {waiting.get('content')}"
        self.resolve(approval_id, "rejected", "Demo: not in production")
        deadline = time.monotonic() + CLOSE_WAIT_SECONDS
        status = None
        while time.monotonic() < deadline:
            status = (self.run_detail(run_id).get("run") or {}).get("status")
            if status != "waiting_approval":
                break
            time.sleep(1)
        check.evidence = {"approval_id": approval_id, "run_id": run_id, "run_status": status}
        assert status == "canceled", (
            f"the run is {status} {CLOSE_WAIT_SECONDS}s after the rejection; is the outbox dispatcher running?"
        )
        told = self.call(CREATE, arguments)
        text = " ".join(part.get("text", "") for part in told.get("content") or [])
        assert told.get("isError") is True and "rejected" in text, f"the agent was not told: {text}"
        assert len(self.tickets_calls()) == before, "a rejected call reached the ticket system"
        check.detail = f"run {run_id} canceled on the server; the agent was told: {text}"

    def credential_kept(self, check: Check) -> str | None:
        if not self.token:
            check.detail = "DEMO_TICKETS_TOKEN is not set here, so there is nothing to look for"
            return "skip"
        records = [json.dumps(self.run_detail(run_id), default=str) for run_id in self.run_ids]
        leaks = [text for text in [*self.texts, *records] if self.token in text]
        check.evidence = {"answers_searched": len(self.texts), "runs_searched": len(records)}
        assert not leaks, f"the credential appears in {len(leaks)} answer(s) or run record(s)"
        check.detail = f"absent from {len(self.texts)} MCP answers and {len(records)} run records"
        return None

    def audit_trail(self, check: Check) -> None:
        rows = []
        for run_id in self.run_ids:
            rows += _items(self.admin.api("GET", "/api/v1/runs/audits", params={"run_id": run_id}))
        check.evidence = {"entries": len(rows), "runs": self.run_ids}
        assert rows, "no audit entries for the agent's runs"
        check.detail = f"{len(rows)} audit entries across {len(self.run_ids)} runs"

    def evidence_bundle(self, check: Check) -> None:
        assert self.run_ids, "no run to export"
        run_id = self.run_ids[0]
        response = self.admin.raw("GET", f"/api/v1/runs/{run_id}/evidence")
        assert response.status_code == 200, f"HTTP {response.status_code}"
        digest = hashlib.sha256(response.content).hexdigest()
        stated = response.headers.get("x-soit-evidence-sha256")
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
            # The files sit in one folder; SHA256SUMS names them relative to it.
            listing = next((name for name in names if name.rsplit("/", 1)[-1] == "SHA256SUMS"), None)
            folder = listing[: -len("SHA256SUMS")] if listing else ""
            sums = archive.read(listing).decode() if listing else ""
            mismatched = []
            for line in sums.splitlines():
                expected, _, name = line.partition("  ")
                if name and hashlib.sha256(archive.read(folder + name)).hexdigest() != expected:
                    mismatched.append(name)
        check.evidence = {"run_id": run_id, "sha256": digest, "files": names}
        assert stated == digest, f"header {stated} != body {digest}"
        assert sums and not mismatched, f"SHA256SUMS missing or not matching: {mismatched}"
        check.detail = f"{len(names)} files, every one matches SHA256SUMS, bundle sha256 {digest[:16]}..."

    def all(self) -> None:
        self.run("The agent sees only the tools its key allows", self.scope)
        self.run("A read runs at once, through SOIT's credential, and is priced", self.read_runs)
        self.run("A write waits for approval, then runs once", self.write_waits_then_runs)
        self.run("A rejected write is closed on the server and the agent told", self.rejected_write_closes)
        self.run("The ticket system's credential never reaches the agent", self.credential_kept)
        self.run("Every call is in the audit trail", self.audit_trail)
        self.run("A run's evidence bundle verifies itself", self.evidence_bundle)


def _origin(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def write_report(demo: Demo, out_dir: Path) -> int:
    failed = [c for c in demo.checks if c.status == "fail"]
    report = {
        "soit_url": demo.state["soit_url"],
        "started_at": demo.started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "result": "fail" if failed else "pass",
        "checks": [asdict(c) for c in demo.checks],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "demo-report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    lines = [
        "# Agent governance demo report",
        "",
        f"- SOIT: {report['soit_url']}",
        f"- Run: {report['started_at']} to {report['finished_at']}",
        f"- Result: **{report['result']}**",
        "",
        "| Check | Result | Detail | Seconds |",
        "| --- | --- | --- | --- |",
    ]
    lines += [f"| {c.name} | {c.status} | {c.detail.replace('|', '/')} | {c.seconds} |" for c in demo.checks]
    (out_dir / "demo-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"report: {out_dir / 'demo-report.md'} ({report['result']})")
    return 1 if failed else 0


# --- teardown --------------------------------------------------------------


def teardown(state_path: Path) -> None:
    state = json.loads(state_path.read_text(encoding="utf-8"))
    admin, _ = admin_session(state["soit_url"])
    steps: list[tuple[str, str, str]] = []
    if state.get("api_key"):
        steps.append(("revoke key", "POST", f"/api/v1/api-keys/{state['api_key']['id']}/revoke"))
    if state.get("budget_id"):
        steps.append(("delete budget", "DELETE", f"/api/v1/billing/budgets/{state['budget_id']}"))
    if state.get("plugin_id"):
        steps.append(("uninstall plugin", "DELETE", f"/api/v1/plugins/{state['plugin_id']}/install"))
        steps.append(("delete plugin", "DELETE", f"/api/v1/plugins/{state['plugin_id']}"))
    if state.get("secret_id"):
        steps.append(("delete secret", "DELETE", f"/api/v1/secrets/{state['secret_id']}"))
    failed = False
    for label, method, path in steps:
        try:
            admin.api(method, path)
            print(f"ok   {label}")
        except PilotError as exc:
            failed = True
            print(f"FAIL {label}: {exc}", file=sys.stderr)
    host = state.get("egress_host_added")
    if host:
        egress = admin.api("GET", "/api/v1/security/egress/workspace")
        admin.api(
            "PUT",
            "/api/v1/security/egress/workspace",
            json_body={
                "allowlist": [entry for entry in egress.get("allowlist") or [] if entry != host],
                "blocklist": list(egress.get("blocklist") or []),
            },
        )
        print(f"ok   egress {host} removed")
    if failed:
        raise PilotError("teardown left something behind; see above")
    state_path.unlink()
    print(f"teardown done; {state_path} removed")


def main() -> int:
    parser = argparse.ArgumentParser(description="SOIT agent governance demo: setup, check, teardown")
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--soit-url", default=os.environ.get("SOIT_URL", "http://localhost:9200"))
    s.add_argument("--tickets-url", default="http://127.0.0.1:9320/mcp")
    s.add_argument(
        "--model",
        action="append",
        default=[],
        help="a model ref the agent's key may also call through the gateway (repeatable)",
    )
    s.add_argument("--state", type=Path, default=Path("demo-state.json"))
    c = sub.add_parser("check")
    c.add_argument("--state", type=Path, default=Path("demo-state.json"))
    c.add_argument("--out", type=Path, default=Path("."))
    t = sub.add_parser("teardown")
    t.add_argument("--state", type=Path, default=Path("demo-state.json"))
    args = parser.parse_args()
    try:
        if args.command == "setup":
            setup(args.soit_url, args.tickets_url, args.model, args.state)
            return 0
        if args.command == "check":
            demo = Demo(json.loads(args.state.read_text(encoding="utf-8")))
            demo.all()
            return write_report(demo, args.out)
        teardown(args.state)
        return 0
    except PilotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

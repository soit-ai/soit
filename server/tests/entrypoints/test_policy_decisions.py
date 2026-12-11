"""What a gateway decides is a record of its own, listed with the run it was made for."""

from __future__ import annotations

import dataclasses
import io
import json
import zipfile
from typing import Any

import pytest
from sqlmodel import select

from app.kernel.commons.errors import BudgetExhaustedError, ForbiddenError
from app.kernel.ports.tools.interface import ToolPort, ToolResponse
from app.kernel.ports.tools.policy import ToolPolicyGateway
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.runs.service import RunService
from app.kernel.runtime.runs.writer import TraceWriter
from app.kernel.security import egress
from app.kernel.security.decisions import policy_decision_event
from app.kernel.specs import validate_spec
from app.modules.identity.domain.models import Tenant, Workspace
from app.settings.settings import settings

pytestmark = pytest.mark.asyncio


class _Tool(ToolPort):
    def __init__(self) -> None:
        self.calls = 0

    async def invoke(self, tool_ref: str, parameters: dict[str, Any], **kwargs: Any) -> ToolResponse:
        self.calls += 1
        return ToolResponse(result={"ok": True})


class _SpentBudget:
    async def check(self, *, operation: str, run_id: str | None = None) -> None:
        raise BudgetExhaustedError(
            "Budget 'Team' is spent", {"reason": "spent", "budget_id": "bud_team", "operation": operation}
        )


class _NoScopeLists:
    async def get_scope_policy(self, ctx: Any) -> egress.EgressScopePolicy:
        return egress.EgressScopePolicy(
            tenant_allowlist=[], tenant_blocklist=[], workspace_allowlist=[], workspace_blocklist=[]
        )


@pytest.fixture(autouse=True)
def _egress_allows_example_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.wiring import get_container

    # The API builds the container at startup; the ASGI test transport runs no lifespan.
    get_container()
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["api.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    monkeypatch.setattr(egress, "_egress_policy", None)
    monkeypatch.setattr(egress, "_egress_scope_policy_provider", _NoScopeLists())
    monkeypatch.setattr(egress, "_egress_block_recorder", None)


async def _run(async_db, ctx) -> tuple[TraceWriter, str]:
    async_db.add(Tenant(id=ctx.tenant_id, name="tenant"))
    async_db.add(Workspace(id=ctx.workspace_id, tenant_id=ctx.tenant_id, name="workspace"))
    await async_db.commit()
    writer = TraceWriter(async_db, ctx)
    run = await writer.create_run(mode="workflow", kind="workflow")
    return writer, run.id


async def _decisions(async_db, run_id: str) -> list[dict[str, Any]]:
    rows = (
        await async_db.exec(
            select(AuditEvent)
            .where(AuditEvent.run_id == run_id, AuditEvent.event_type == "policy.decision")
            .order_by(AuditEvent.created_at)
        )
    ).all()
    return [(row if isinstance(row, AuditEvent) else row[0]).payload_json for row in rows]


async def test_each_address_a_call_reaches_is_decided_and_recorded(async_db, ctx) -> None:
    writer, run_id = await _run(async_db, ctx)
    gateway = ToolPolicyGateway(gateway=_Tool(), ctx=ctx, trace_writer=writer)

    await gateway.invoke("tool:http:fetch", {"url": "https://api.example.com/v1"}, run_id=run_id, tool_call_id="c1")
    with pytest.raises(ForbiddenError):
        await gateway.invoke("tool:http:fetch", {"url": "wss://evil.test/s"}, run_id=run_id, tool_call_id="c2")

    decisions = await _decisions(async_db, run_id)
    assert [(item["policy"], item["decision"], item["subject_ref"], item["reason"]) for item in decisions] == [
        ("egress", "allow", "api.example.com", None),
        ("egress", "deny", "evil.test", "not_allowlisted"),
    ]


async def test_refusals_before_a_call_runs_are_recorded(async_db, ctx) -> None:
    writer, run_id = await _run(async_db, ctx)
    limited = dataclasses.replace(ctx, api_key_id="key_1", allowed_tools=frozenset({"tool:http:other"}))
    tool = _Tool()

    with pytest.raises(ForbiddenError):
        await ToolPolicyGateway(gateway=tool, ctx=limited, trace_writer=TraceWriter(async_db, limited)).invoke(
            "tool:http:fetch", {}, run_id=run_id
        )
    with pytest.raises(ForbiddenError):
        await ToolPolicyGateway(gateway=tool, ctx=ctx, trace_writer=writer).invoke(
            "tool:http:fetch", {"token": {"secret_id": "sec_1"}}, run_id=run_id, arguments_from_model=True
        )
    with pytest.raises(BudgetExhaustedError):
        await ToolPolicyGateway(gateway=tool, ctx=ctx, trace_writer=writer, credit_guard=_SpentBudget()).invoke(
            "tool:http:fetch", {}, run_id=run_id, tool_call_id="c3"
        )

    assert tool.calls == 0
    decisions = await _decisions(async_db, run_id)
    assert [(item["policy"], item["decision"], item["reason"], item["policy_ref"]) for item in decisions] == [
        ("tool_access", "deny", "tool_not_allowed", "api_key:key_1"),
        ("secret_reference", "deny", "secret_reference_from_model", None),
        ("budget", "deny", "spent", "bud_team"),
    ]
    assert decisions[0]["api_key_id"] == "key_1"


async def test_the_run_lists_its_decisions_and_its_evidence_carries_them(async_client, async_db, ctx) -> None:
    writer, run_id = await _run(async_db, ctx)
    gateway = ToolPolicyGateway(gateway=_Tool(), ctx=ctx, trace_writer=writer)
    await gateway.invoke("tool:http:fetch", {"url": "https://api.example.com/v1"}, run_id=run_id, tool_call_id="c1")
    await async_db.commit()

    detail = await RunService(async_db, ctx).get_run(run_id)
    bundle = await async_client.get(f"/api/v1/runs/{run_id}/evidence")

    assert [item["policy"] for item in detail.policy_decisions] == ["egress"]
    rows = {row.key: row for row in detail.governance_evidence}
    assert rows["policy_decisions"].status == "pass"
    assert rows["policy_decisions"].summary == "1 egress decision(s) recorded: 1 allow."
    assert rows["egress_policy"].evidence_refs == [detail.policy_decisions[0]["decision_id"]]
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        lines = archive.read(f"evidence-{run_id}/policy_decisions.jsonl").decode().splitlines()
    recorded = [json.loads(line) for line in lines]
    assert [item["subject_ref"] for item in recorded] == ["api.example.com"]
    for item in recorded:
        assert validate_spec(item, "policy_decision_spec") is True


async def test_only_known_policies_and_decisions_are_recorded(ctx) -> None:
    with pytest.raises(ValueError, match="Unknown policy"):
        policy_decision_event(ctx, policy="vibes", decision="allow", subject_ref="x")
    with pytest.raises(ValueError, match="Unknown decision"):
        policy_decision_event(ctx, policy="egress", decision="maybe", subject_ref="x")


async def test_a_model_calls_content_checks_are_recorded_on_its_step(async_client, async_db, ctx, monkeypatch) -> None:
    monkeypatch.setattr(settings, "content_safety_enabled", True)
    monkeypatch.setattr(settings, "content_safety_provider", "builtin")
    monkeypatch.setattr(settings, "content_safety_pii_action", "redact")
    async_db.add(Tenant(id=ctx.tenant_id, name="tenant"))
    async_db.add(Workspace(id=ctx.workspace_id, tenant_id=ctx.tenant_id, name="workspace"))
    await async_db.commit()

    answered = await async_client.post(
        "/v1/chat/completions",
        json={"model": "model:test:chat", "messages": [{"role": "user", "content": "email grace@example.com"}]},
    )

    assert answered.status_code == 200
    decisions = await _decisions(async_db, answered.headers["x-soit-run-id"])
    inbound = [item for item in decisions if item["details"]["direction"] == "inbound"]
    assert inbound[0]["policy"] == "content_safety"
    assert inbound[0]["decision"] == "redact"
    assert inbound[0]["subject_ref"] == "model:test:chat"
    assert "pii.email" in inbound[0]["details"]["categories"]
    assert "grace@example.com" not in json.dumps(decisions)

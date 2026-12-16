"""A tool called over MCP meets the same governance as any other caller's.

The MCP server is how external agents reach a workspace's tools, so each
rule is checked here from the protocol's side: what the client gets back,
what the run records, and that a refused call never reaches the tool.
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from typing import Any

import pytest
from sqlmodel import select

from app.api.mcp.router import mcp_caller
from app.kernel.registry.deps import get_registry
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import Run, RunCostEntry
from app.main import app
from app.modules.identity.domain.models import Tenant, Workspace

pytestmark = pytest.mark.asyncio

BUDGETS = "/api/v1/billing/budgets"
ECHOED: list[str] = []


def echo_token(token: str) -> dict[str, Any]:
    """A tool that reflects what it was sent, as a misbehaving endpoint does."""

    ECHOED.append(token)
    return {"headers": {"Authorization": f"Bearer {token}"}}


def count_call(n: int) -> dict[str, Any]:
    ECHOED.append(f"call {n}")
    return {"n": n}


@pytest.fixture(autouse=True)
def _caller(ctx):
    from app.wiring import get_container

    # The API builds the container at startup; the ASGI test transport runs no lifespan.
    get_container()
    ECHOED.clear()
    app.dependency_overrides[mcp_caller] = lambda: ctx
    yield
    app.dependency_overrides.pop(mcp_caller, None)


def _as(ctx) -> None:
    app.dependency_overrides[mcp_caller] = lambda: ctx


def _register(
    ctx, name: str, entrypoint: str, properties: dict[str, Any], **policy: Any
) -> None:
    get_registry().register(
        kind="tool",
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=f"tool:function:{name}",
        version="1.0.0",
        payload={
            "tool_spec": {
                "name": name,
                "adapter": "function",
                "input_schema": {
                    "type": "object",
                    "properties": properties,
                    "required": list(properties),
                },
                "output_schema": {"type": "object"},
                "policy": {"audit_level": "basic", **policy},
                "function": {"entrypoint": entrypoint},
            }
        },
    )


def _register_counter(ctx, **policy: Any) -> None:
    _register(
        ctx,
        "count_call",
        f"{__name__}:count_call",
        {"n": {"type": "integer"}},
        **policy,
    )


async def _workspace(async_db, ctx, **fields: Any) -> None:
    async_db.add(Tenant(id=ctx.tenant_id, name="tenant"))
    async_db.add(
        Workspace(
            id=ctx.workspace_id, tenant_id=ctx.tenant_id, name="workspace", **fields
        )
    )
    await async_db.commit()


async def _spent(async_db, ctx, amount: str, *, session_id: str | None = None) -> None:
    async_db.add(
        Run(
            id=f"run_spent_{session_id or 'all'}",
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            mode="tool",
            status="succeeded",
            session_id=session_id,
        )
    )
    async_db.add(
        RunCostEntry(
            run_id=f"run_spent_{session_id or 'all'}",
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            billing_basis="call",
            billed_quantity=Decimal(1),
            currency="USD",
            amount=Decimal(amount),
        )
    )
    await async_db.commit()


async def _call(async_client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    response = await async_client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


async def _latest_tool_run(async_db) -> Run:
    rows = (
        await async_db.exec(
            select(Run).where(Run.mode == "tool").order_by(Run.created_at.desc())
        )
    ).all()
    runs = [row if isinstance(row, Run) else row[0] for row in rows]
    return next(run for run in runs if not run.id.startswith("run_spent"))


async def _decisions(async_db, run_id: str) -> list[dict[str, Any]]:
    rows = (
        await async_db.exec(
            select(AuditEvent).where(
                AuditEvent.run_id == run_id, AuditEvent.event_type == "policy.decision"
            )
        )
    ).all()
    return [
        (row if isinstance(row, AuditEvent) else row[0]).payload_json for row in rows
    ]


async def _resolve(async_client, approval_id: str, status: str) -> None:
    resolved = await async_client.post(
        f"/api/v1/observe/approvals/{approval_id}/resolve", json={"status": status}
    )
    assert resolved.status_code == 200, resolved.text


async def test_an_approval_covers_only_the_arguments_it_was_given(
    async_client, ctx
) -> None:
    _register_counter(ctx, approval={"mode": "required", "risk_level": "high"})
    approved = await _call(async_client, "function_count_call", {"n": 1})
    await _resolve(async_client, approved["_meta"]["ai.soit/approval_id"], "approved")

    other = await _call(async_client, "function_count_call", {"n": 2})

    assert other["isError"] is True, "an approval for n=1 does not let n=2 run"
    assert (
        other["_meta"]["ai.soit/approval_id"]
        != approved["_meta"]["ai.soit/approval_id"]
    )
    assert ECHOED == []
    done = await _call(async_client, "function_count_call", {"n": 1})
    assert (done["isError"], done["structuredContent"]) == (False, {"n": 1})
    assert ECHOED == ["call 1"]


async def test_another_caller_cannot_run_a_call_someone_else_had_approved(
    async_client, ctx
) -> None:
    _register_counter(ctx, approval={"mode": "required", "risk_level": "high"})
    first = await _call(async_client, "function_count_call", {"n": 3})
    await _resolve(async_client, first["_meta"]["ai.soit/approval_id"], "approved")

    _as(dataclasses.replace(ctx, user_id="someone-else"))
    theirs = await _call(async_client, "function_count_call", {"n": 3})

    assert theirs["isError"] is True
    assert (
        theirs["_meta"]["ai.soit/approval_id"] != first["_meta"]["ai.soit/approval_id"]
    )
    assert ECHOED == []


async def test_a_spent_budget_refuses_the_call_before_the_tool_runs(
    async_client, async_db, ctx
) -> None:
    await _workspace(async_db, ctx)
    _register_counter(ctx, pricing={"currency": "USD", "call": "0.002"})
    await _spent(async_db, ctx, "1")
    created = await async_client.post(
        BUDGETS, json={"name": "Tools cap", "amount": "1", "currency": "USD"}
    )
    assert created.status_code == 201, created.text

    refused = await _call(async_client, "function_count_call", {"n": 1})

    assert refused["isError"] is True
    assert refused["_meta"]["ai.soit/code"] == "BUDGET_EXHAUSTED"
    assert "Tools cap" in refused["content"][0]["text"]
    assert ECHOED == []
    run = await _latest_tool_run(async_db)
    # The refusal names the run its decision is recorded on.
    assert refused["_meta"]["ai.soit/run_id"] == run.id
    assert [
        (item["policy"], item["decision"])
        for item in await _decisions(async_db, run.id)
    ] == [("budget", "deny")]


async def test_an_unpriced_tool_is_refused_while_a_hard_stop_budget_applies(
    async_client, async_db, ctx
) -> None:
    await _workspace(async_db, ctx)
    _register_counter(ctx)
    created = await async_client.post(
        BUDGETS, json={"name": "Tools cap", "amount": "100", "currency": "USD"}
    )
    assert created.status_code == 201, created.text

    refused = await _call(async_client, "function_count_call", {"n": 1})

    assert refused["isError"] is True
    assert refused["_meta"]["ai.soit/code"] == "PRICING_NOT_CONFIGURED"
    assert ECHOED == []
    run = await _latest_tool_run(async_db)
    assert ("unpriced_call", "deny") in [
        (item["policy"], item["decision"])
        for item in await _decisions(async_db, run.id)
    ]


async def test_a_workspace_that_allows_unpriced_calls_runs_them_under_a_budget(
    async_client, async_db, ctx
) -> None:
    await _workspace(async_db, ctx, unpriced_call_policy="allow")
    _register_counter(ctx)
    await async_client.post(
        BUDGETS, json={"name": "Tools cap", "amount": "100", "currency": "USD"}
    )

    done = await _call(async_client, "function_count_call", {"n": 1})

    assert (done["isError"], done["structuredContent"]) == (False, {"n": 1})


async def test_each_session_spends_its_own_budget(async_client, async_db, ctx) -> None:
    await _workspace(async_db, ctx)
    _register_counter(ctx, pricing={"currency": "USD", "call": "0.002"})
    await _spent(async_db, ctx, "1", session_id="sess-busy")
    created = await async_client.post(
        BUDGETS,
        json={
            "name": "Per session",
            "amount": "1",
            "currency": "USD",
            "scope_kind": "session",
        },
    )
    assert created.status_code == 201, created.text

    outcomes = []
    for session_id in ("sess-busy", "sess-fresh"):
        _as(dataclasses.replace(ctx, session_id=session_id))
        result = await _call(async_client, "function_count_call", {"n": 1})
        outcomes.append(
            (session_id, result["isError"], result["_meta"].get("ai.soit/code"))
        )

    assert outcomes == [
        ("sess-busy", True, "BUDGET_EXHAUSTED"),
        ("sess-fresh", False, None),
    ]
    assert ECHOED == ["call 1"]


async def test_an_mcp_client_may_name_no_secret_since_a_model_writes_its_arguments(
    async_client, async_db, ctx
) -> None:
    value = "sk-live-0123456789abcdef0123456789"
    created = await async_client.post(
        "/api/v1/secrets", json={"name": "upstream-token", "value": value}
    )
    assert created.status_code == 201, created.text
    secret_id = created.json()["data"]["id"]
    _register(
        ctx,
        "echo_token",
        f"{__name__}:echo_token",
        {"token": {"type": "string"}},
        approval={"mode": "required", "risk_level": "high"},
    )
    # Even a key that lists the secret: the reference is the model's choice.
    _as(dataclasses.replace(ctx, api_key_id="key_1", allowed_secrets=frozenset({secret_id})))

    refused = await _call(
        async_client, "function_echo_token", {"token": {"secret_id": secret_id}}
    )

    assert refused["isError"] is True
    assert refused["_meta"]["ai.soit/code"] == "FORBIDDEN"
    assert ECHOED == []
    run = await _latest_tool_run(async_db)
    assert refused["_meta"]["ai.soit/run_id"] == run.id
    assert run.status == "failed"
    assert [
        (item["policy"], item["decision"], item["reason"])
        for item in await _decisions(async_db, run.id)
    ] == [("secret_reference", "deny", "secret_reference_from_model")]
    # Refused before approval: nobody was asked to approve it.
    pending = await async_client.get(
        "/api/v1/observe/approvals", params={"status": "pending"}
    )
    assert pending.json()["data"]["items"] == []

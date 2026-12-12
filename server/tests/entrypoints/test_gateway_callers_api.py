"""Each outside entry marks its runs, and the workspace sees its callers by entry."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from decimal import Decimal

import pytest

from app.api.mcp.router import mcp_caller
from app.kernel.commons.time import utc_now
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import Run, RunCostEntry
from app.kernel.runtime.runs.writer import TraceWriter
from app.kernel.security.decisions import policy_decision_event
from app.main import app

pytestmark = pytest.mark.asyncio

CALLERS = "/api/v1/runs/gateway/callers"
CHAT = {"model": "model:test:chat", "messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture(autouse=True)
def _container(ctx):
    from app.wiring import get_container

    # The API builds the container at startup; the ASGI test transport runs no lifespan.
    get_container()
    app.dependency_overrides[mcp_caller] = lambda: ctx
    yield
    app.dependency_overrides.pop(mcp_caller, None)


async def _entry(async_db, run_id: str) -> str | None:
    run = await async_db.get(Run, run_id)
    assert run is not None
    await async_db.refresh(run)
    return run.entry


async def test_each_outside_entry_marks_the_runs_it_opens(
    async_client, async_db
) -> None:
    openai = await async_client.post("/v1/chat/completions", json=CHAT)
    anthropic = await async_client.post(
        "/v1/messages",
        json={**CHAT, "max_tokens": 16},
        headers={"anthropic-version": "2023-06-01"},
    )
    mcp = await async_client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "function_random_int",
                "arguments": {"min": 1, "max": 1},
            },
        },
    )
    tools_api = await async_client.post(
        "/api/v1/tools/tool:function:random_int/invoke",
        json={"arguments": {"min": 1, "max": 1}},
    )

    assert await _entry(async_db, openai.headers["x-soit-run-id"]) == "openai"
    assert await _entry(async_db, anthropic.headers["x-soit-run-id"]) == "anthropic"
    assert (
        await _entry(async_db, mcp.json()["result"]["_meta"]["ai.soit/run_id"]) == "mcp"
    )
    assert await _entry(async_db, tools_api.headers["x-soit-run-id"]) == "tools_api"

    listed = await async_client.get("/api/v1/runs", params={"entry": "mcp"})
    assert [item["entry"] for item in listed.json()["data"]["items"]] == ["mcp"]


async def test_a_platform_run_has_no_entry(async_db, ctx) -> None:
    run = await TraceWriter(async_db, ctx).create_run("workflow", kind="workflow")

    assert run.entry is None
    with pytest.raises(ValueError, match="Unknown run entry"):
        await TraceWriter(async_db, ctx).create_run("tool", entry="carrier-pigeon")


def _run(ctx, run_id: str, *, entry: str | None, minutes_ago: int, **fields) -> Run:
    return Run(
        id=run_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        user_id=fields.pop("user_id", ctx.user_id),
        mode="gateway" if entry in {"openai", "anthropic"} else "tool",
        status=fields.pop("status", "succeeded"),
        source="gateway" if entry else "platform",
        entry=entry,
        started_at=utc_now() - timedelta(minutes=minutes_ago),
        **fields,
    )


def _cost(ctx, run_id: str, amount: str) -> RunCostEntry:
    return RunCostEntry(
        run_id=run_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        billing_basis="call",
        billed_quantity=Decimal(1),
        currency="USD",
        amount=Decimal(amount),
    )


async def test_callers_are_counted_by_entry_and_credential(
    async_client, async_db, ctx
) -> None:
    async_db.add_all(
        [
            _run(
                ctx,
                "run_a1",
                entry="openai",
                minutes_ago=50,
                api_key_id="key_a",
                session_id="s1",
                end_user_id="erin",
            ),
            _run(
                ctx,
                "run_a2",
                entry="openai",
                minutes_ago=40,
                api_key_id="key_a",
                session_id="s2",
                end_user_id="erin",
            ),
            _run(
                ctx,
                "run_a3",
                entry="openai",
                minutes_ago=30,
                api_key_id="key_a",
                status="failed",
            ),
            _run(
                ctx,
                "run_b1",
                entry="mcp",
                minutes_ago=20,
                api_key_id="key_b",
                status="failed",
            ),
            _run(
                ctx,
                "run_b2",
                entry="mcp",
                minutes_ago=10,
                api_key_id="key_b",
                status="waiting_approval",
            ),
            _run(ctx, "run_u1", entry="tools_api", minutes_ago=5),
            # Not outside traffic, or outside the window: neither is counted.
            _run(ctx, "run_platform", entry=None, minutes_ago=5),
            _run(
                ctx,
                "run_old",
                entry="openai",
                minutes_ago=60 * 24 * 30,
                api_key_id="key_a",
            ),
            _cost(ctx, "run_a1", "0.25"),
            _cost(ctx, "run_a2", "0.50"),
            _cost(ctx, "run_old", "9"),
        ]
    )
    denied = policy_decision_event(
        dataclasses.replace(ctx, api_key_id="key_b"),
        policy="budget",
        decision="deny",
        subject_ref="tool:function:count_call",
        run_id="run_b1",
    )
    allowed = policy_decision_event(
        ctx,
        policy="egress",
        decision="allow",
        subject_ref="api.example.com",
        run_id="run_a1",
    )
    async_db.add_all([denied, allowed, AuditEvent(**denied.model_dump(exclude={"id"}))])
    await async_db.commit()

    response = await async_client.get(
        CALLERS, params={"since": (utc_now() - timedelta(days=7)).isoformat()}
    )

    assert response.status_code == 200, response.text
    rows = {
        (row["entry"], row["api_key_id"] or row["user_id"]): row
        for row in response.json()["data"]
    }
    assert list(rows) == [
        ("openai", "key_a"),
        ("mcp", "key_b"),
        ("tools_api", ctx.user_id),
    ]
    key_a = rows[("openai", "key_a")]
    assert (
        key_a["runs"],
        key_a["failed"],
        key_a["refused"],
        key_a["sessions"],
        key_a["end_users"],
    ) == (3, 1, 0, 2, 1)
    assert key_a["user_id"] is None
    assert {
        currency: Decimal(amount)
        for currency, amount in key_a["charges"]["amounts"].items()
    } == {"USD": Decimal("0.75")}
    key_b = rows[("mcp", "key_b")]
    assert (
        key_b["runs"],
        key_b["failed"],
        key_b["refused"],
        key_b["waiting_approval"],
    ) == (2, 1, 1, 1)
    assert key_b["charges"]["amounts"] == {}
    assert rows[("tools_api", ctx.user_id)]["runs"] == 1


async def test_another_workspace_sees_none_of_the_callers(
    async_client, async_db, ctx
) -> None:
    other = dataclasses.replace(ctx, workspace_id="other-workspace")
    async_db.add(
        _run(other, "run_elsewhere", entry="mcp", minutes_ago=5, api_key_id="key_x")
    )
    await async_db.commit()

    response = await async_client.get(CALLERS)

    assert response.json()["data"] == []

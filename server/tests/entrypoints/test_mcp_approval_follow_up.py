"""What follows a decision on a tool call an MCP client put up for approval.

A declined request closes its call on the server, so the run does not wait
for a caller who never comes back, and the caller still hears of it once. A
client may also wait inside its request for the decision, and get the
approved call's result, or the rejection, as the answer.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from app.kernel.runtime.db.models.events import EventOutbox
from app.kernel.runtime.db.models.runs import Run, RunStepToolCall
from app.kernel.runtime.tools import invocation as invocation_module
from app.modules.observe.domain.approval_events import ApprovalEventType
from app.modules.observe.domain.models import ApprovalRequest
from app.settings.settings import settings
from app.wiring.tool_approval_close import handle_tool_approval_declined
from tests.entrypoints.test_mcp_server_api import (  # noqa: F401
    _caller,
    _register_gated_tool,
    _rpc,
)

pytestmark = pytest.mark.asyncio

CALL = {"name": "function_gated_random", "arguments": {"min": 4, "max": 4}}


async def _waiting(async_client, ctx) -> dict[str, Any]:
    _register_gated_tool(ctx)
    result = (await _rpc(async_client, "tools/call", CALL)).json()["result"]
    assert "needs approval" in result["content"][0]["text"]
    return result["_meta"]


async def _outbox_row(async_db, approval_id: str, event_type: str) -> EventOutbox:
    row = (
        await async_db.exec(
            select(EventOutbox).where(
                EventOutbox.subject_id == approval_id, EventOutbox.event_type == event_type
            )
        )
    ).scalars().first()
    assert row is not None
    return row


async def _call_record(async_db, run_id: str) -> RunStepToolCall:
    record = (
        await async_db.exec(
            select(RunStepToolCall)
            .where(RunStepToolCall.run_id == run_id)
            .execution_options(populate_existing=True)
        )
    ).scalars().one()
    return record


async def test_a_rejected_call_closes_its_run_without_a_retry(async_client, async_db, ctx) -> None:
    meta = await _waiting(async_client, ctx)
    approval_id, run_id = meta["ai.soit/approval_id"], meta["ai.soit/run_id"]
    await async_client.post(
        f"/api/v1/observe/approvals/{approval_id}/resolve", json={"status": "rejected", "resolution_note": "not today"}
    )

    await handle_tool_approval_declined(async_db, await _outbox_row(async_db, approval_id, ApprovalEventType.REJECTED))

    run = await async_db.get(Run, run_id, populate_existing=True)
    assert run is not None
    assert (run.status, run.error_code, run.error_message) == ("canceled", "TOOL_APPROVAL_REJECTED", "not today")
    assert (await _call_record(async_db, run_id)).status == "rejected"

    told = (await _rpc(async_client, "tools/call", CALL)).json()["result"]
    assert told["isError"] is True and "rejected" in told["content"][0]["text"]
    assert told["_meta"]["ai.soit/approval_id"] == approval_id, "the caller hears of the rejection once"

    fresh = (await _rpc(async_client, "tools/call", CALL)).json()["result"]
    assert "needs approval" in fresh["content"][0]["text"], "after that, the same call is a new call"
    assert fresh["_meta"]["ai.soit/approval_id"] != approval_id


async def test_closing_twice_or_after_the_caller_changes_nothing(async_client, async_db, ctx) -> None:
    meta = await _waiting(async_client, ctx)
    approval_id, run_id = meta["ai.soit/approval_id"], meta["ai.soit/run_id"]
    await async_client.post(f"/api/v1/observe/approvals/{approval_id}/resolve", json={"status": "rejected"})
    told = (await _rpc(async_client, "tools/call", CALL)).json()["result"]
    assert "rejected" in told["content"][0]["text"]

    row = await _outbox_row(async_db, approval_id, ApprovalEventType.REJECTED)
    await handle_tool_approval_declined(async_db, row)
    await handle_tool_approval_declined(async_db, row)

    record = await _call_record(async_db, run_id)
    assert record.status == "rejected"
    assert "approval" not in (record.result_json or {}), "the caller already knew"


async def test_an_expired_request_closes_its_run_and_says_it_expired(async_client, async_db, ctx) -> None:
    meta = await _waiting(async_client, ctx)
    approval_id, run_id = meta["ai.soit/approval_id"], meta["ai.soit/run_id"]
    approval = await async_db.get(ApprovalRequest, approval_id)
    assert approval is not None
    approval.status = "expired"
    async_db.add(approval)
    await async_db.commit()
    row = EventOutbox(
        event_id=f"evt_approval_expired_{approval_id}",
        event_type=ApprovalEventType.EXPIRED,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        idempotency_key=f"idem_expired_{approval_id}",
        subject_id=approval_id,
        payload_json={"approval_id": approval_id},
    )

    await handle_tool_approval_declined(async_db, row)

    run = await async_db.get(Run, run_id, populate_existing=True)
    assert run is not None and run.status == "canceled"
    assert run.error_message == "The approval expired before anyone decided"
    told = (await _rpc(async_client, "tools/call", CALL)).json()["result"]
    assert "expired" in told["content"][0]["text"]


async def test_an_approved_request_is_left_to_its_caller(async_client, async_db, ctx) -> None:
    meta = await _waiting(async_client, ctx)
    approval_id, run_id = meta["ai.soit/approval_id"], meta["ai.soit/run_id"]
    await async_client.post(f"/api/v1/observe/approvals/{approval_id}/resolve", json={"status": "approved"})
    row = await _outbox_row(async_db, approval_id, ApprovalEventType.APPROVED)

    await handle_tool_approval_declined(async_db, row)

    run = await async_db.get(Run, run_id, populate_existing=True)
    assert run is not None and run.status == "waiting_approval"


def _decide_while_waiting(monkeypatch, async_db, status: str) -> list[float]:
    """Decide the open request the first time a waiting call pauses."""

    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 1:
            approval = (
                await async_db.exec(select(ApprovalRequest).where(ApprovalRequest.status == "pending"))
            ).scalars().one()
            approval.status = status
            approval.resolved_by = "u_reviewer"
            async_db.add(approval)
            await async_db.commit()

    monkeypatch.setattr(invocation_module, "_sleep", pause)
    return pauses


async def test_a_waiting_client_gets_the_approved_result_in_one_call(
    async_client, async_db, ctx, monkeypatch
) -> None:
    _register_gated_tool(ctx)
    monkeypatch.setattr(settings, "mcp_approval_wait_seconds", 30)
    pauses = _decide_while_waiting(monkeypatch, async_db, "approved")

    done = (await _rpc(async_client, "tools/call", CALL)).json()["result"]

    assert (done["isError"], done["structuredContent"]) == (False, {"value": 4})
    assert done["_meta"]["ai.soit/approval_id"]
    assert len(pauses) == 1
    run = await async_db.get(Run, done["_meta"]["ai.soit/run_id"], populate_existing=True)
    assert run is not None and run.status == "succeeded"


async def test_a_waiting_client_hears_a_rejection_at_once(async_client, async_db, ctx, monkeypatch) -> None:
    _register_gated_tool(ctx)
    monkeypatch.setattr(settings, "mcp_approval_wait_seconds", 30)
    _decide_while_waiting(monkeypatch, async_db, "rejected")

    told = (await _rpc(async_client, "tools/call", CALL)).json()["result"]

    assert told["isError"] is True and "rejected" in told["content"][0]["text"]
    run = await async_db.get(Run, told["_meta"]["ai.soit/run_id"], populate_existing=True)
    assert run is not None and run.status == "canceled"


async def test_an_undecided_call_is_reported_waiting_when_the_wait_ends(
    async_client, async_db, ctx, monkeypatch
) -> None:
    _register_gated_tool(ctx)
    monkeypatch.setattr(settings, "mcp_approval_wait_seconds", 3)
    clock = {"now": 1000.0}
    monkeypatch.setattr(invocation_module.time, "monotonic", lambda: clock["now"])

    async def pause(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr(invocation_module, "_sleep", pause)

    waiting = (await _rpc(async_client, "tools/call", CALL)).json()["result"]

    assert "needs approval" in waiting["content"][0]["text"]
    assert clock["now"] >= 1003.0
    run = await async_db.get(Run, waiting["_meta"]["ai.soit/run_id"], populate_existing=True)
    assert run is not None and run.status == "waiting_approval"

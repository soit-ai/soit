"""PostgreSQL contract: a waiting MCP call sees a decision made elsewhere.

The waiting request reads the decision every few seconds in a transaction of
its own. Here the reviewer decides from another session, on another
connection, while the call waits, as in a deployment.
"""

from __future__ import annotations

import asyncio
import os
import sys
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.ids import generate_ulid
from app.kernel.contracts.context import RequestContext
from app.kernel.registry.deps import get_registry
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import (
    Run,
    RunCostEntry,
    RunStep,
    RunStepToolCall,
)
from app.kernel.runtime.tools import invocation as invocation_module
from app.modules.observe.domain.models import ApprovalRequest

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

GATED = "tool:function:pg_gated_random"


@pytest_asyncio.fixture
async def postgres_engine() -> AsyncEngine:
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url.startswith("postgresql"):
        pytest.skip("DATABASE_URL does not point to PostgreSQL")
    if database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_async_engine(database_url, connect_args={"options": "-c timezone=UTC"})
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def scoped_ctx(postgres_engine: AsyncEngine):
    token = uuid4().hex
    ctx = RequestContext(
        tenant_id=f"pg-wait-tenant-{token}",
        workspace_id=f"pg-wait-workspace-{token}",
        user_id="pg-wait-user",
        request_id=generate_ulid(),
        tenant_role="Owner",
        workspace_role="Owner",
    )
    get_registry().register(
        kind="tool",
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=GATED,
        version="1.0.0",
        payload={
            "tool_spec": {
                "name": "pg_gated_random",
                "description": "A random integer.",
                "adapter": "function",
                "input_schema": {
                    "type": "object",
                    "properties": {"min": {"type": "integer"}, "max": {"type": "integer"}},
                    "required": ["min", "max"],
                },
                "output_schema": {"type": "object"},
                "policy": {"approval": {"mode": "required", "risk_level": "high"}},
                "function": {"entrypoint": "app.utils.builtin_tools:random_int"},
            }
        },
    )
    yield ctx
    async with AsyncSession(postgres_engine) as db:
        for model in (AuditEvent, RunStepToolCall, RunStep, RunCostEntry, Run, ApprovalRequest):
            await db.exec(delete(model).where(model.tenant_id == ctx.tenant_id))  # type: ignore[attr-defined]
        await db.commit()


@pytest.mark.asyncio
async def test_a_waiting_call_runs_once_another_session_approves(
    postgres_engine: AsyncEngine, scoped_ctx, monkeypatch
) -> None:
    from app.wiring import get_container
    from app.wiring.services import build_tool_invocation_service

    get_container()
    ctx = scoped_ctx

    async def short_pause(seconds: float) -> None:
        await asyncio.sleep(min(seconds, 0.2))

    monkeypatch.setattr(invocation_module, "_sleep", short_pause)

    async def reviewer() -> None:
        async with AsyncSession(postgres_engine) as db:
            for _ in range(100):
                approval = (
                    await db.exec(
                        select(ApprovalRequest).where(
                            ApprovalRequest.tenant_id == ctx.tenant_id,
                            ApprovalRequest.status == "pending",
                        )
                    )
                ).scalars().first()
                if approval is not None:
                    approval.status = "approved"
                    approval.resolved_by = "pg-reviewer"
                    db.add(approval)
                    await db.commit()
                    return
                await db.rollback()
                await asyncio.sleep(0.1)
            raise AssertionError("no approval was opened")

    async with AsyncSession(postgres_engine, expire_on_commit=False) as db:
        service = build_tool_invocation_service(db=db, ctx=ctx)
        decided = asyncio.create_task(reviewer())
        invocation = await service.invoke_or_continue(
            GATED, {"min": 6, "max": 6}, approval_wait_seconds=30
        )
        await decided

    assert invocation.status == "succeeded"
    assert invocation.result == {"value": 6}
    assert invocation.approval_id
    async with AsyncSession(postgres_engine) as db:
        run = await db.get(Run, invocation.run_id)
        assert run is not None and run.status == "succeeded"

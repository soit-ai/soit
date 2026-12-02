"""PostgreSQL contract: the audit and dashboard filters run in the database.

The audit listing resolves an entry's gateway type from its JSON payload and
its step type from a joined step, and the dashboard sums cost and counts runs
and approvals with aggregates. These run the same queries on PostgreSQL,
whose JSON operators and numeric sums differ from SQLite's.
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.ids import generate_ulid
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import Run, RunCostEntry, RunStep
from app.kernel.runtime.runs.service import RunService
from app.modules.observe.application.dashboard_service import ObserveDashboardService
from app.modules.observe.domain.models import ApprovalRequest
from app.modules.observe.infra.repository import ApprovalRepository

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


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
        tenant_id=f"pg-observe-tenant-{token}",
        workspace_id=f"pg-observe-workspace-{token}",
        user_id="pg-observe-user",
        request_id=generate_ulid(),
        tenant_role="Owner",
        workspace_role="Owner",
    )
    yield ctx
    async with AsyncSession(postgres_engine) as db:
        for model in (AuditEvent, RunStep, RunCostEntry, Run, ApprovalRequest):
            await db.exec(delete(model).where(model.tenant_id == ctx.tenant_id))  # type: ignore[attr-defined]
        await db.commit()


def _audit(ctx: RequestContext, *, resource_type: str, payload: dict, step_id: str | None = None) -> AuditEvent:
    return AuditEvent(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        run_id="run_pg",
        step_id=step_id,
        event_type="gateway.request",
        resource_type=resource_type,
        operation="invoke",
        payload_json=payload,
    )


@pytest.mark.asyncio
async def test_audit_filters_resolve_in_postgres(postgres_engine: AsyncEngine, scoped_ctx) -> None:
    ctx = scoped_ctx
    step_id = f"rs_{uuid4().hex}"
    async with AsyncSession(postgres_engine) as db:
        db.add(
            RunStep(
                id=step_id,
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                run_id="run_pg",
                step_type="workflow_node",
                status="succeeded",
            )
        )
        db.add(_audit(ctx, resource_type="tool", payload={"gateway_type": "llm"}, step_id=step_id))
        db.add(_audit(ctx, resource_type="tool", payload={"gateway_type": ""}))
        db.add(_audit(ctx, resource_type="tool", payload={}))
        db.add(_audit(ctx, resource_type="retrieval", payload={"other": 1}))
        await db.commit()

        service = RunService(db, ctx)
        assert await service.count_audits(gateway_type="llm") == 1
        assert await service.count_audits(gateway_type="tool") == 2
        assert [entry.gateway_type for entry in await service.list_audits(gateway_type="retrieval")] == [
            "retrieval"
        ]
        node_entries = await service.list_audits(step_type="workflow_node")
        assert [entry.step_id for entry in node_entries] == [step_id]
        assert await service.count_audits(step_type="tool") == 2
        assert len(await service.list_audits(gateway_type="tool", limit=1, offset=1)) == 1


@pytest.mark.asyncio
async def test_dashboard_aggregates_in_postgres(postgres_engine: AsyncEngine, scoped_ctx) -> None:
    ctx = scoped_ctx
    now = utc_now()
    async with AsyncSession(postgres_engine) as db:
        for run_id, status in (("ok", "succeeded"), ("bad", "failed")):
            db.add(
                Run(
                    id=f"run_{run_id}_{uuid4().hex}",
                    tenant_id=ctx.tenant_id,
                    workspace_id=ctx.workspace_id,
                    mode="agent",
                    status=status,
                    started_at=now - timedelta(minutes=5),
                )
            )
        for run_id, amount, currency in (
            ("single", "0.25", "USD"),
            ("single", "0.5", "USD"),
            ("mixed", "1", "USD"),
            ("mixed", "7", "CNY"),
            ("unpriced", None, None),
        ):
            db.add(
                RunCostEntry(
                    tenant_id=ctx.tenant_id,
                    workspace_id=ctx.workspace_id,
                    run_id=run_id,
                    billing_basis="tokens",
                    billed_quantity=Decimal("1"),
                    amount=Decimal(amount) if amount is not None else None,
                    currency=currency,
                )
            )
        db.add(ApprovalRequest(tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id, title="p"))
        db.add(
            ApprovalRequest(
                tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id, title="a", status="approved"
            )
        )
        await db.commit()

        repo = ApprovalRepository(db, ctx)
        service = ObserveDashboardService(db, ctx, repo)
        window = (now - timedelta(hours=1), utc_now())

        assert await service._run_counts(*window) == (2, 1)
        per_run = await service._priced_costs(*window, per_run=True)
        assert ObserveDashboardService._cost_by_run(per_run) == {"single": 0.75}
        assert ObserveDashboardService._cost_by_currency(
            await service._priced_costs(*window, per_run=False)
        ) == {"USD": Decimal("1.75"), "CNY": Decimal("7")}
        assert await repo.count_by_status() == {"pending": 1, "approved": 1}

        dashboard = await service.build_dashboard(range_label="1h")
        assert dashboard.overview.workspace_health_score == 50.0

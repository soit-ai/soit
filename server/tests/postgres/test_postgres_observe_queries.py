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
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.ids import generate_ulid
from app.kernel.commons.time import to_iso8601, utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import (
    Run,
    RunCostEntry,
    RunStep,
    RunStepToolCall,
)
from app.kernel.runtime.runs.service import RunService
from app.modules.observe.application.dashboard_service import ObserveDashboardService
from app.modules.observe.domain.models import ApprovalRequest
from app.modules.observe.infra.dashboard_aggregates import DashboardAggregates
from app.modules.observe.infra.dashboard_sql import json_float, json_int, json_text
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
        await db.exec(delete(RunStepToolCall).where(RunStepToolCall.tenant_id == ctx.tenant_id))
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


@pytest.mark.asyncio
async def test_window_figures_read_json_and_take_medians_in_postgres(
    postgres_engine: AsyncEngine, scoped_ctx
) -> None:
    """The SQLite unit tests' readings, on PostgreSQL's json operators and window functions."""

    ctx = scoped_ctx
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    token = uuid4().hex[:8]

    def step(step_id: str, run_id: str, minutes_ago: int, **fields) -> RunStep:
        fields.setdefault("step_type", "workflow_node")
        fields.setdefault("status", "succeeded")
        return RunStep(
            id=f"{step_id}_{token}",
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            run_id=run_id,
            started_at=now - timedelta(minutes=minutes_ago),
            **fields,
        )

    run_old, run_new = f"run_old_{token}", f"run_new_{token}"
    async with AsyncSession(postgres_engine) as db:
        db.add(Run(id=run_old, tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id, mode="agent", status="succeeded",
                   subject_kind="agent", subject_id="agt_old", started_at=now - timedelta(hours=3)))
        db.add(Run(id=run_new, tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id, mode="agent", status="failed",
                   subject_kind="agent", subject_id="agt_new", started_at=now - timedelta(minutes=30)))
        readings = {
            "number": {"latency_ms": 12.9, "avg_score": 0.5, "knowledge_id": "k1"},
            "digits": {"latency_ms": " 40 ", "avg_score": "0.5", "knowledge_id": ""},
            "boolean": {"latency_ms": True, "knowledge_id": 7},
            "words": {"latency_ms": "fast"},
        }
        for name, metrics in readings.items():
            db.add(step(f"rs_read_{name}", run_new, 50, metrics_json=metrics))
        for index, latency in enumerate([40, 10, 30, 20]):
            db.add(step(f"rs_four_{index}", run_new, 20, node_id="four", metrics_json={"latency_ms": latency}))
        for index, latency in enumerate([10, 20]):
            db.add(step(f"rs_two_{index}", run_new, 20, node_id="two", metrics_json={"latency_ms": latency}))
        for run_id in (run_old, run_new):
            step_row = step(f"rs_tool_{run_id}", run_id, 10, step_type="tool", status="failed")
            db.add(step_row)
            db.add(RunStepToolCall(
                tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id, run_id=run_id, run_step_id=step_row.id,
                tool_call_id=f"call_{run_id}", idempotency_key=f"idem_{run_id}", request_hash="h",
                tool_ref="tool:function:x", status="failed", attempt_count=3, error_message="read timeout",
            ))
        await db.commit()

        column = RunStep.metrics_json
        read = {
            row[0].rsplit("_", 1)[0]: tuple(row[1:])
            for row in (
                await db.execute(
                    select(RunStep.id, json_int(column, "latency_ms"), json_float(column, "avg_score"), json_text(column, "knowledge_id"))
                    .where(RunStep.tenant_id == ctx.tenant_id, RunStep.id.like("rs_read_%"))
                )
            ).all()
        }
        assert read == {
            "rs_read_number": (12, 0.5, "k1"),
            "rs_read_digits": (40, None, None),
            "rs_read_boolean": (1, None, None),
            "rs_read_words": (None, None, None),
        }

        figures = await DashboardAggregates(db, ctx).collect(
            start=now - timedelta(hours=1), end=now, bucket=timedelta(minutes=10)
        )
        assert {node: entry["p50_latency"] for node, entry in figures.workflow.items()} == {"four": 30, "two": 10}
        tool = figures.tools["tool:function:x"]
        assert (tool["call_count"], tool["timeout_count"], tool["retry_count"], tool["agents"]) == (2, 2, 4, {"agt_new"})
        assert figures.latest_by_tool == {"tool:function:x": run_new}
        # The failed run started 30 minutes into the hour: the fourth 10-minute bucket.
        failed_buckets = {key: row["failed_run_count"] for key, row in figures.trend.items() if row["failed_run_count"]}
        assert failed_buckets == {to_iso8601(now - timedelta(minutes=30)): 1}

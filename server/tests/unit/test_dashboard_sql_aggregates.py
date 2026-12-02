"""The observe dashboard totals its windows in the database.

These cover the aggregates that replaced loading every row of a window:
approvals by status, the previous window's run counts, and priced cost per
run and currency.
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from app.kernel.commons.time import utc_now
from app.kernel.runtime.db.models.runs import Run, RunCostEntry
from app.modules.observe.application.dashboard_service import ObserveDashboardService
from app.modules.observe.domain.models import ApprovalRequest
from app.modules.observe.infra.repository import ApprovalRepository


def _service(async_db, ctx) -> ObserveDashboardService:
    return ObserveDashboardService(async_db, ctx, ApprovalRepository(async_db, ctx))


def _run(ctx, run_id: str, *, status: str = "succeeded", age: timedelta = timedelta(minutes=5)) -> Run:
    return Run(
        id=run_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        mode="agent",
        status=status,
        started_at=utc_now() - age,
    )


def _cost(ctx, run_id: str, amount: str | None, currency: str | None) -> RunCostEntry:
    return RunCostEntry(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        run_id=run_id,
        billing_basis="tokens",
        billed_quantity=Decimal("100"),
        amount=Decimal(amount) if amount is not None else None,
        currency=currency,
    )


@pytest.mark.asyncio
async def test_approval_counts_cover_every_approval_not_only_a_recent_page(async_db, ctx):
    """The summary used to count only the 500 newest approvals."""
    for index in range(3):
        async_db.add(ApprovalRequest(tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id, title=f"a{index}"))
    async_db.add(
        ApprovalRequest(tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id, title="done", status="approved")
    )
    async_db.add(ApprovalRequest(tenant_id="other", workspace_id="other", title="elsewhere"))
    await async_db.commit()

    counts = await ApprovalRepository(async_db, ctx).count_by_status()

    assert counts == {"pending": 3, "approved": 1}


@pytest.mark.asyncio
async def test_run_counts_report_the_total_and_the_failures_in_a_window(async_db, ctx):
    async_db.add(_run(ctx, "run_ok"))
    async_db.add(_run(ctx, "run_failed", status="failed"))
    async_db.add(_run(ctx, "run_old", status="failed", age=timedelta(days=3)))
    await async_db.commit()

    now = utc_now()
    service = _service(async_db, ctx)

    assert await service._run_counts(now - timedelta(hours=1), now) == (2, 1)
    assert await service._run_counts(now - timedelta(hours=2), now - timedelta(hours=1)) == (0, 0)


@pytest.mark.asyncio
async def test_priced_costs_sum_per_run_and_currency_and_skip_unpriced(async_db, ctx):
    for entry in (
        _cost(ctx, "single", "0.25", "USD"),
        _cost(ctx, "single", "0.5", "USD"),
        _cost(ctx, "mixed", "1", "USD"),
        _cost(ctx, "mixed", "7", "CNY"),
        _cost(ctx, "unpriced", None, None),
    ):
        async_db.add(entry)
    await async_db.commit()

    now = utc_now()
    service = _service(async_db, ctx)
    per_run = await service._priced_costs(now - timedelta(hours=1), now, per_run=True)
    totals = await service._priced_costs(now - timedelta(hours=1), now, per_run=False)

    assert ObserveDashboardService._cost_by_run(per_run) == {"single": 0.75}
    assert ObserveDashboardService._cost_by_currency(per_run) == {"USD": Decimal("1.75"), "CNY": Decimal("7")}
    assert ObserveDashboardService._cost_by_currency(totals) == {"USD": Decimal("1.75"), "CNY": Decimal("7")}
    assert len(totals) == 2

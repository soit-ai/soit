"""Usage and spend of a workspace's runs, in total and broken down.

Every summary reads cost entries joined to the runs they belong to, narrowed
by the same run filters (``RunCostFilters``). Usage is summed from the
dedicated dimension columns, never from the generic unit and quantity, so no
cross-unit arithmetic is possible, and money is summed per currency.

Rehearsal (sandbox) runs are left out unless asked for: pre-release
regression executes real agents, and counting that spend as production would
misstate what the workspace cost. A breakdown leaves out what its total
leaves out, so the two always agree.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, TypedDict, Unpack

from sqlalchemy import and_, desc, func, select

from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.runs import Run, RunCostEntry
from app.kernel.runtime.runs.protocols import RunQueryRepositoryProtocol
from app.kernel.runtime.runs.schemas import (
    RunChargeSummaryResponse,
    RunCostByModelResponse,
    RunCostByModeResponse,
    RunCostByProviderResponse,
    RunCostBySubjectResponse,
    RunCostDailyResponse,
    RunCostSummaryResponse,
    RunToolInvocationResponse,
    RunWindowSummaryResponse,
)
from app.kernel.runtime.status import ExecutionStatus


class RunCostFilters(TypedDict, total=False):
    """The run filters every cost summary takes; unset ones do not filter."""

    mode: str | None
    kind: str | None
    subject_version_id: str | None
    subject_version_ids: list[str] | None
    subject_kind: str | None
    subject_id: str | None
    status: str | None
    started_after: datetime | None
    started_before: datetime | None
    source: str | None
    api_key_id: str | None
    include_sandbox: bool


@dataclass(frozen=True)
class _Filter:
    mode: str | None = None
    kind: str | None = None
    subject_version_id: str | None = None
    subject_version_ids: list[str] | None = None
    subject_kind: str | None = None
    subject_id: str | None = None
    status: str | None = None
    started_after: datetime | None = None
    started_before: datetime | None = None
    source: str | None = None
    api_key_id: str | None = None
    include_sandbox: bool = False


def dimension_sum_columns() -> tuple[Any, ...]:
    """SUM expressions for the dedicated usage dimension columns."""
    return (
        func.coalesce(func.sum(RunCostEntry.prompt_tokens), 0),
        func.coalesce(func.sum(RunCostEntry.completion_tokens), 0),
        func.coalesce(func.sum(RunCostEntry.embedding_count), 0),
        func.coalesce(func.sum(RunCostEntry.rerank_count), 0),
        func.coalesce(func.sum(RunCostEntry.latency_ms), 0),
        func.coalesce(func.sum(RunCostEntry.storage_bytes), 0),
        func.coalesce(func.sum(RunCostEntry.request_count), 0),
        func.coalesce(func.sum(RunCostEntry.vector_count), 0),
    )


def dimension_row_values(row: Any, offset: int = 0) -> dict[str, int]:
    """Map a result row produced by ``dimension_sum_columns`` to summary fields."""
    return {
        "tokens_prompt": int(row[offset] or 0),
        "tokens_completion": int(row[offset + 1] or 0),
        "embedding_count": int(row[offset + 2] or 0),
        "rerank_count": int(row[offset + 3] or 0),
        "ms_total": int(row[offset + 4] or 0),
        "storage_bytes": int(row[offset + 5] or 0),
        "request_count": int(row[offset + 6] or 0),
        "vector_count": int(row[offset + 7] or 0),
    }


class RunCostSummaries:
    """Workspace-scoped summaries of the cost ledger, by the runs' filters."""

    def __init__(self, db: RunQueryRepositoryProtocol, ctx: RequestContext):
        self.db = db
        self.ctx = ctx

    def _scope(self) -> list[Any]:
        return [
            RunCostEntry.tenant_id == self.ctx.tenant_id,
            RunCostEntry.workspace_id == self.ctx.workspace_id,
            RunCostEntry.run_id == Run.id,
            Run.tenant_id == self.ctx.tenant_id,
            Run.workspace_id == self.ctx.workspace_id,
        ]

    def _clauses(self, filters: RunCostFilters) -> list[Any]:
        given = _Filter(**filters)
        clauses = self._scope()
        if not given.include_sandbox:
            clauses.append(Run.sandbox.is_(False))
        equal_to = (
            (Run.mode, given.mode),
            (Run.kind, given.kind),
            (Run.subject_kind, given.subject_kind),
            (Run.subject_id, given.subject_id),
            (Run.subject_version_id, given.subject_version_id),
            (Run.status, given.status),
            (Run.source, given.source),
            (Run.api_key_id, given.api_key_id),
        )
        clauses.extend(column == value for column, value in equal_to if value)
        if given.subject_version_ids:
            clauses.append(Run.subject_version_id.in_(given.subject_version_ids))
        if given.started_after:
            clauses.append(Run.started_at >= given.started_after)
        if given.started_before:
            clauses.append(Run.started_at <= given.started_before)
        return clauses

    def _ledger(self, *columns: Any) -> Any:
        return select(*columns).select_from(RunCostEntry).join(Run, RunCostEntry.run_id == Run.id)

    async def charges(self, clauses: list[Any]) -> RunChargeSummaryResponse:
        """Priced entries summed per currency under ``clauses``.

        Usage and money are reported together because a caller asking "what
        did this agent cost in the last day" needs both, and splitting them
        across two endpoints would make the pair inconsistent whenever a run
        lands between the calls.
        """
        query = (
            self._ledger(
                RunCostEntry.currency,
                func.count(),
                func.coalesce(func.sum(RunCostEntry.amount), 0),
            )
            .where(and_(*clauses, RunCostEntry.currency.is_not(None), RunCostEntry.amount.is_not(None)))
            .group_by(RunCostEntry.currency)
        )
        amounts: dict[str, Decimal] = {}
        entry_count = 0
        for currency, count, total in (await self.db.exec(query)).all():
            if not currency:
                continue
            entry_count += int(count or 0)
            amounts[str(currency)] = Decimal(str(total or 0))
        return RunChargeSummaryResponse(entry_count=entry_count, amounts=amounts)

    async def total(self, **filters: Unpack[RunCostFilters]) -> RunCostSummaryResponse:
        clauses = self._clauses(filters)
        row = (await self.db.exec(self._ledger(*dimension_sum_columns()).where(and_(*clauses)))).one()
        return RunCostSummaryResponse(**dimension_row_values(row), charges=await self.charges(clauses))

    async def _grouped(self, key: Any, filters: RunCostFilters) -> list[Any]:
        query = (
            self._ledger(key, *dimension_sum_columns())
            .where(and_(*self._clauses(filters)))
            .group_by(key)
            .order_by(key)
        )
        return list((await self.db.exec(query)).all())

    async def by_day(self, **filters: Unpack[RunCostFilters]) -> list[RunCostDailyResponse]:
        rows = await self._grouped(func.date(Run.started_at), filters)
        return [RunCostDailyResponse(date=str(row[0]), **dimension_row_values(row, 1)) for row in rows]

    async def by_subject(self, **filters: Unpack[RunCostFilters]) -> list[RunCostBySubjectResponse]:
        rows = await self._grouped(Run.subject_version_id, filters)
        return [RunCostBySubjectResponse(subject_version_id=row[0], **dimension_row_values(row, 1)) for row in rows]

    async def by_mode(self, **filters: Unpack[RunCostFilters]) -> list[RunCostByModeResponse]:
        rows = await self._grouped(Run.mode, filters)
        return [RunCostByModeResponse(mode=str(row[0]), **dimension_row_values(row, 1)) for row in rows]

    async def by_provider(self, **filters: Unpack[RunCostFilters]) -> list[RunCostByProviderResponse]:
        rows = await self._grouped(RunCostEntry.provider, filters)
        return [RunCostByProviderResponse(provider=row[0], **dimension_row_values(row, 1)) for row in rows]

    async def by_model(self, **filters: Unpack[RunCostFilters]) -> list[RunCostByModelResponse]:
        rows = await self._grouped(RunCostEntry.model_ref, filters)
        return [RunCostByModelResponse(model_ref=row[0], **dimension_row_values(row, 1)) for row in rows]

    def _window(self, since: datetime | None, until: datetime | None, include_sandbox: bool) -> list[Any]:
        clauses: list[Any] = [Run.tenant_id == self.ctx.tenant_id, Run.workspace_id == self.ctx.workspace_id]
        if not include_sandbox:
            clauses.append(Run.sandbox.is_(False))
        if since:
            clauses.append(Run.started_at >= since)
        if until:
            clauses.append(Run.started_at <= until)
        return clauses

    async def window(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        include_sandbox: bool = False,
    ) -> RunWindowSummaryResponse:
        """The workspace's activity inside one window, every figure counted.

        The console shows this next to a list it only samples, so nothing is
        derived from the sample.
        """
        clauses = self._window(since, until, include_sandbox)
        query = select(Run.status, func.count()).where(and_(*clauses)).group_by(Run.status)
        by_status = {str(status): int(count or 0) for status, count in (await self.db.exec(query)).all()}
        succeeded = by_status.get(ExecutionStatus.SUCCEEDED.value, 0)
        failed = by_status.get(ExecutionStatus.FAILED.value, 0)
        settled = succeeded + failed
        return RunWindowSummaryResponse(
            since=since,
            until=until,
            total=sum(by_status.values()),
            succeeded=succeeded,
            failed=failed,
            running=by_status.get(ExecutionStatus.RUNNING.value, 0),
            pass_rate=(succeeded / settled) if settled else None,
            charges=await self.charges([*self._scope(), *clauses]),
        )

    async def tool_invocations(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        include_sandbox: bool = False,
    ) -> list[RunToolInvocationResponse]:
        """Governed tool invocations per tool inside a window.

        The tool gateway writes one cost entry per invocation, so the ledger
        already knows how often each tool ran.
        """
        invocations = func.coalesce(func.sum(RunCostEntry.request_count), 0)
        query = (
            self._ledger(
                RunCostEntry.tool_ref,
                RunCostEntry.provider,
                invocations,
                func.coalesce(func.sum(RunCostEntry.latency_ms), 0),
            )
            .where(
                and_(
                    *self._scope(),
                    *self._window(since, until, include_sandbox),
                    RunCostEntry.source_port == "tools",
                    RunCostEntry.tool_ref.is_not(None),
                )
            )
            .group_by(RunCostEntry.tool_ref, RunCostEntry.provider)
            .order_by(desc(invocations))
        )
        return [
            RunToolInvocationResponse(
                tool_ref=tool_ref, provider=provider, invocations=int(count or 0), ms_total=int(ms or 0)
            )
            for tool_ref, provider, count, ms in (await self.db.exec(query)).all()
        ]

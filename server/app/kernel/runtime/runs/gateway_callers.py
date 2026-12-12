"""Who calls a workspace from outside, through which entry, and how it went.

The model gateways, the MCP server and the tool invocation API each open a
run per call and record the entry on it. Grouping those runs by entry and
caller answers what an operator governing external agents asks first:
which keys are in use, over which protocol, how often they are refused,
and what they cost.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, case, distinct, func, select

from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import Run, RunCostEntry
from app.kernel.runtime.runs.protocols import RunQueryRepositoryProtocol
from app.kernel.runtime.runs.schemas import (
    GatewayCallerResponse,
    RunChargeSummaryResponse,
)
from app.kernel.runtime.status import ExecutionStatus
from app.kernel.security.decisions import POLICY_DECISION_EVENT_TYPE

_Key = tuple[str, str | None, str | None]


class GatewayCallers:
    def __init__(self, db: RunQueryRepositoryProtocol, ctx: RequestContext):
        self.db = db
        self.ctx = ctx

    def _caller(self) -> list[Any]:
        # A key is the caller when there is one; otherwise the user is.
        user = case((Run.api_key_id.is_(None), Run.user_id), else_=None)
        return [Run.entry, Run.api_key_id, user]

    def _window(self, since: datetime | None, until: datetime | None) -> list[Any]:
        clauses: list[Any] = [
            Run.tenant_id == self.ctx.tenant_id,
            Run.workspace_id == self.ctx.workspace_id,
            Run.entry.is_not(None),
            Run.sandbox.is_(False),
        ]
        if since:
            clauses.append(Run.started_at >= since)
        if until:
            clauses.append(Run.started_at <= until)
        return clauses

    async def callers(
        self, *, since: datetime | None = None, until: datetime | None = None
    ) -> list[GatewayCallerResponse]:
        """Every caller seen in the window, busiest first."""

        caller = self._caller()
        window = self._window(since, until)
        traffic = (
            select(
                *caller,
                func.count(Run.id),
                func.count(Run.id).filter(Run.status == ExecutionStatus.FAILED.value),
                func.count(Run.id).filter(Run.status == ExecutionStatus.WAITING_APPROVAL.value),
                func.count(distinct(Run.session_id)),
                func.count(distinct(Run.end_user_id)),
                func.min(Run.started_at),
                func.max(Run.started_at),
            )
            .where(and_(*window))
            .group_by(*caller)
        )
        rows: dict[_Key, GatewayCallerResponse] = {}
        for entry, api_key_id, user_id, runs, failed, waiting, sessions, end_users, first, last in (
            await self.db.exec(traffic)
        ).all():
            rows[(entry, api_key_id, user_id)] = GatewayCallerResponse(
                entry=entry,
                api_key_id=api_key_id,
                user_id=user_id,
                runs=int(runs or 0),
                failed=int(failed or 0),
                waiting_approval=int(waiting or 0),
                sessions=int(sessions or 0),
                end_users=int(end_users or 0),
                first_seen_at=first,
                last_seen_at=last,
            )
        if not rows:
            return []

        refused = (
            select(*caller, func.count(distinct(Run.id)))
            .select_from(Run)
            .join(AuditEvent, AuditEvent.run_id == Run.id)
            .where(
                and_(
                    *window,
                    AuditEvent.tenant_id == self.ctx.tenant_id,
                    AuditEvent.workspace_id == self.ctx.workspace_id,
                    AuditEvent.event_type == POLICY_DECISION_EVENT_TYPE,
                    AuditEvent.outcome == "denied",
                )
            )
            .group_by(*caller)
        )
        for entry, api_key_id, user_id, count in (await self.db.exec(refused)).all():
            row = rows.get((entry, api_key_id, user_id))
            if row is not None:
                row.refused = int(count or 0)

        spend = (
            select(*caller, RunCostEntry.currency, func.count(), func.coalesce(func.sum(RunCostEntry.amount), 0))
            .select_from(RunCostEntry)
            .join(Run, RunCostEntry.run_id == Run.id)
            .where(
                and_(
                    *window,
                    RunCostEntry.tenant_id == self.ctx.tenant_id,
                    RunCostEntry.workspace_id == self.ctx.workspace_id,
                    RunCostEntry.currency.is_not(None),
                    RunCostEntry.amount.is_not(None),
                )
            )
            .group_by(*caller, RunCostEntry.currency)
        )
        for entry, api_key_id, user_id, currency, count, amount in (await self.db.exec(spend)).all():
            row = rows.get((entry, api_key_id, user_id))
            if row is None:
                continue
            charges: RunChargeSummaryResponse = row.charges
            charges.entry_count += int(count or 0)
            charges.amounts[str(currency)] = Decimal(str(amount))

        return sorted(rows.values(), key=lambda row: (-row.runs, row.entry, row.api_key_id or "", row.user_id or ""))

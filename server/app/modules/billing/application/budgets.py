""" budgets

Spending limits per workspace, API key, user, agent or caller session, per
UTC day or month.

Spend is read from two places so it is current without scanning a month of
usage facts: completed days come from the daily usage aggregates, and today
comes straight from the cost ledger, which every call writes before it
returns. An agent budget reads its whole period from the ledger, joined to the
runs the agent executed, because aggregates are not kept per agent; a session
budget does the same with the runs that carry the session's id. A session
budget without a scope_id limits each session on its own: its spend, and the
holds on it, are the calling session's.

A hard-stop budget refuses a call when it is spent. Calls admitted but not yet
finished have no cost recorded, so each admitted call also holds the budget
for the period's average call cost; a call is refused when the holds already
in flight would carry spend past the limit. Checking and holding are one step,
so concurrent callers overshoot a limit by about one call at most. A hold is
released once the call's cost is committed, and otherwise expires after the
call's timeout.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import and_, func, or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.errors import (
    BudgetExhaustedError,
    ForbiddenError,
    NotFoundError,
    UnpricedCallRefusedError,
    ValidationError,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.runs import Run, RunCostEntry
from app.kernel.runtime.db.models.usage import UsageDailyAggregate
from app.modules.billing.application.budget_holds import session_holds, track_hold
from app.modules.billing.application.schemas import BudgetCreate, BudgetUpdate
from app.modules.billing.domain.models import BUDGET_PERIODS, BUDGET_SCOPES, Budget
from app.settings.settings import settings

logger = logging.getLogger(__name__)

ZERO = Decimal("0")


@dataclass(frozen=True)
class BudgetPeriod:
    start: date
    end: date
    """Exclusive."""

    @property
    def starts_at(self) -> datetime:
        return datetime.combine(self.start, time.min, tzinfo=UTC)

    @property
    def resets_at(self) -> datetime:
        return datetime.combine(self.end, time.min, tzinfo=UTC)


def budget_period(period: str, now: datetime) -> BudgetPeriod:
    """The UTC calendar period containing ``now``."""
    today = (now if now.tzinfo else now.replace(tzinfo=UTC)).astimezone(UTC).date()
    if period == "day":
        return BudgetPeriod(today, today + timedelta(days=1))
    start = today.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    return BudgetPeriod(start, end)


@dataclass(frozen=True)
class BudgetSpend:
    spent: Decimal
    calls: int

    @property
    def average_call(self) -> Decimal:
        return self.spent / self.calls if self.calls else ZERO


def _scope_on_aggregates(budget: Budget) -> list[Any]:
    if budget.scope_kind == "api_key":
        return [UsageDailyAggregate.api_key_id == (budget.scope_id or "")]
    if budget.scope_kind == "user":
        return [UsageDailyAggregate.user_id == (budget.scope_id or "")]
    return []


_LEDGER_ONLY_SCOPES = frozenset({"agent", "session"})
"""Scopes the daily aggregates do not carry, read from the ledger for the whole period."""


def _scope_on_runs(budget: Budget, session_id: str | None = None) -> list[Any]:
    if budget.scope_kind == "api_key":
        return [Run.api_key_id == budget.scope_id]
    if budget.scope_kind == "user":
        return [Run.user_id == budget.scope_id]
    if budget.scope_kind == "session":
        return [Run.session_id == (budget.scope_id or session_id)]
    return []


def budget_session(budget: Budget, session_id: str | None) -> str | None:
    """The session a session budget is measured for on this call; None for other scopes."""
    if budget.scope_kind != "session":
        return None
    return budget.scope_id or session_id


def hold_key(budget: Budget, session_id: str | None) -> str:
    """What holds on ``budget`` are counted under: per session when it limits each one."""
    if budget.scope_kind == "session" and not budget.scope_id and session_id:
        return f"{budget.id}:session:{hashlib.sha256(session_id.encode()).hexdigest()[:24]}"
    return budget.id


def _agent_run_ids(budget: Budget) -> Any:
    """The agent's own runs and the runs they started (its retrieval), by index."""

    scope = (Run.tenant_id == budget.tenant_id, Run.workspace_id == budget.workspace_id)
    own = select(Run.id).where(*scope, Run.subject_kind == "agent", Run.subject_id == budget.scope_id)
    started = select(Run.id).where(*scope, Run.parent_run_id.in_(own))
    return own.union_all(started)


async def _ledger_spend(
    db: AsyncSession,
    budget: Budget,
    since: datetime,
    until: datetime | None = None,
    session_id: str | None = None,
) -> BudgetSpend:
    clauses = [
        RunCostEntry.tenant_id == budget.tenant_id,
        RunCostEntry.workspace_id == budget.workspace_id,
        RunCostEntry.created_at >= since,
        RunCostEntry.currency == budget.currency,
        RunCostEntry.amount.is_not(None),
    ]
    query = select(func.coalesce(func.sum(RunCostEntry.amount), 0), func.count(RunCostEntry.id))
    run_clauses = _scope_on_runs(budget, session_id)
    if budget.scope_kind == "agent":
        clauses.append(RunCostEntry.run_id.in_(_agent_run_ids(budget)))
    elif run_clauses:
        query = query.join(Run, Run.id == RunCostEntry.run_id)
        clauses.extend(run_clauses)
    if until is not None:
        clauses.append(RunCostEntry.created_at <= until)
    total, calls = (await db.exec(query.where(and_(*clauses)))).one()
    return BudgetSpend(Decimal(str(total)), int(calls))


async def budget_spend(
    db: AsyncSession,
    budget: Budget,
    now: datetime,
    *,
    as_of: bool = False,
    session_id: str | None = None,
) -> BudgetSpend:
    """What the budget's scope has spent in its current period, up to now.

    ``as_of`` counts nothing recorded after ``now``, for judging a cost that
    was recorded earlier than it is looked at. ``session_id`` is the session a
    budget limiting each session is measured for; without one it has spent
    nothing.
    """
    until = now if as_of else None
    period = budget_period(budget.period, now)
    if budget.scope_kind == "session" and not budget_session(budget, session_id):
        return BudgetSpend(ZERO, 0)
    if budget.scope_kind in _LEDGER_ONLY_SCOPES:
        return await _ledger_spend(db, budget, period.starts_at, until, session_id)
    today = budget_period("day", now)
    past = BudgetSpend(ZERO, 0)
    if period.start < today.start:
        total, calls = (
            await db.exec(
                select(
                    func.coalesce(func.sum(UsageDailyAggregate.amount), 0),
                    func.coalesce(func.sum(UsageDailyAggregate.call_count), 0),
                ).where(
                    and_(
                        UsageDailyAggregate.tenant_id == budget.tenant_id,
                        UsageDailyAggregate.workspace_id == budget.workspace_id,
                        UsageDailyAggregate.day >= period.start,
                        UsageDailyAggregate.day < today.start,
                        UsageDailyAggregate.currency == budget.currency,
                        *_scope_on_aggregates(budget),
                    )
                )
            )
        ).one()
        past = BudgetSpend(Decimal(str(total)), int(calls))
    current = await _ledger_spend(db, budget, today.starts_at, until)
    return BudgetSpend(past.spent + current.spent, past.calls + current.calls)


async def busiest_session(db: AsyncSession, budget: Budget, now: datetime) -> str | None:
    """The session that spent most this period, for reporting a budget that limits each."""
    period = budget_period(budget.period, now)
    total = func.sum(RunCostEntry.amount)
    row = (
        await db.exec(
            select(Run.session_id)
            .select_from(RunCostEntry)
            .join(Run, Run.id == RunCostEntry.run_id)
            .where(
                RunCostEntry.tenant_id == budget.tenant_id,
                RunCostEntry.workspace_id == budget.workspace_id,
                RunCostEntry.created_at >= period.starts_at,
                RunCostEntry.currency == budget.currency,
                RunCostEntry.amount.is_not(None),
                Run.session_id.is_not(None),
            )
            .group_by(Run.session_id)
            .order_by(total.desc())
            .limit(1)
        )
    ).first()
    return row[0] if row else None


async def agent_of_run(db: AsyncSession, run: Run | None) -> str | None:
    """The agent a run's usage counts toward: its own, or the agent run that started it."""

    if run is None:
        return None
    if run.subject_kind == "agent":
        return run.subject_id
    if run.parent_run_id:
        parent = await db.get(Run, run.parent_run_id)
        if parent is not None and parent.subject_kind == "agent" and parent.tenant_id == run.tenant_id:
            return parent.subject_id
    return None


@dataclass(frozen=True)
class HoldRequest:
    budget_id: str
    capacity: int | None
    """Calls in flight the budget can pay for, this one included; None when unbounded."""


@dataclass(frozen=True)
class HoldGrant:
    token: str
    budget_ids: tuple[str, ...]
    backend: str
    """Where the hold is kept, so it is released there."""


@dataclass(frozen=True)
class HoldRefusal:
    budget_id: str
    held: int


class BudgetReservations(Protocol):
    """Holds on budgets for calls admitted but not yet costed."""

    async def acquire(
        self, requests: Sequence[HoldRequest], *, ttl_seconds: float
    ) -> HoldGrant | HoldRefusal:
        """Hold every budget at once, or none when one is already full."""
        ...

    async def release(self, grant: HoldGrant) -> None: ...


def hold_capacity(headroom: Decimal, estimate: Decimal) -> int | None:
    """How many calls of ``estimate`` fit in ``headroom``; None without an estimate."""
    if estimate <= 0:
        return None
    return max(0, int(headroom // estimate))


_IMAGE_OPERATIONS = frozenset({"generate_image", "edit_image"})
_HOLD_MARGIN_SECONDS = 60.0


def hold_ttl_seconds(operation: str) -> float:
    """How long a hold lasts when nothing releases it: the call's timeout and a margin.

    A call releases its hold when its cost is committed, so this only bounds
    holds for calls that fail or never finish. It must outlast a call that is
    still running, or concurrent callers would stop seeing it.
    """
    timeout = settings.llm_image_timeout_seconds if operation in _IMAGE_OPERATIONS else settings.llm_timeout_seconds
    return float(timeout) + _HOLD_MARGIN_SECONDS


class BudgetBlockRecorder(Protocol):
    """Writes a refused call into the audit ledger."""

    async def record_block(self, ctx: RequestContext, *, details: dict[str, Any]) -> None: ...


UNPRICED_CALL_POLICIES = ("allow", "refuse_when_budgeted", "refuse")
"""What a call with no price does: go ahead, be refused while a hard-stop
budget applies to it, or always be refused."""

UnpricedPolicyLookup = Callable[[], Awaitable[str]]


def _spent_message(budget: Budget, spend: BudgetSpend, reason: str) -> str:
    limit = f"{budget.amount.normalize():f} {budget.currency}"
    spent = f"{spend.spent.normalize():f}"
    if reason == "reserved":
        return (
            f"Budget '{budget.name}' has {spent} of {limit} spent this {budget.period} "
            "and the rest is held by calls in flight"
        )
    return f"Budget '{budget.name}' is spent: {spent} of {limit} this {budget.period}"


class BudgetGuard:
    """Refuses calls that a hard-stop budget of their scope cannot pay for."""

    def __init__(
        self,
        db: AsyncSession,
        ctx: RequestContext,
        *,
        reservations: BudgetReservations | None = None,
        recorder: BudgetBlockRecorder | None = None,
        clock: Callable[[], datetime] = utc_now,
        unpriced_policy: UnpricedPolicyLookup | None = None,
    ) -> None:
        self.db = db
        self.ctx = ctx
        self.reservations = reservations
        self.recorder = recorder
        self.clock = clock
        self.unpriced_policy = unpriced_policy

    async def _run(self, run_id: str | None) -> Run | None:
        return await self.db.get(Run, run_id) if run_id else None

    async def _session_of(self, run_id: str | None) -> str | None:
        """The caller's session: named on the request, or recorded on the run."""
        if self.ctx.session_id:
            return self.ctx.session_id
        run = await self._run(run_id)
        return run.session_id if run is not None else None

    async def applicable(self, run_id: str | None) -> list[Budget]:
        scopes = [Budget.scope_kind == "workspace"]
        scopes.append(and_(Budget.scope_kind == "user", Budget.scope_id == self.ctx.user_id))
        if self.ctx.api_key_id:
            scopes.append(and_(Budget.scope_kind == "api_key", Budget.scope_id == self.ctx.api_key_id))
        agent_id = await agent_of_run(self.db, await self._run(run_id))
        if agent_id:
            scopes.append(and_(Budget.scope_kind == "agent", Budget.scope_id == agent_id))
        session_id = await self._session_of(run_id)
        if session_id:
            scopes.append(
                and_(
                    Budget.scope_kind == "session",
                    or_(Budget.scope_id.is_(None), Budget.scope_id == session_id),
                )
            )
        query = select(Budget).where(
            and_(
                Budget.tenant_id == self.ctx.tenant_id,
                Budget.workspace_id == self.ctx.workspace_id,
                Budget.status == "active",
                Budget.hard_stop.is_(True),
                or_(*scopes),
            )
        )
        return list((await self.db.exec(query)).scalars())

    async def _refuse(
        self,
        budget: Budget,
        spend: BudgetSpend,
        *,
        operation: str,
        reason: str,
        now: datetime,
        session_id: str | None = None,
    ) -> None:
        period = budget_period(budget.period, now)
        details = {
            "reason": reason,
            "budget_id": budget.id,
            "budget_name": budget.name,
            "scope_kind": budget.scope_kind,
            "scope_id": budget.scope_id,
            "period": budget.period,
            "amount": format(budget.amount, "f"),
            "spent": format(spend.spent, "f"),
            "currency": budget.currency,
            "resets_at": period.resets_at.isoformat(),
            "operation": operation,
        }
        if budget.scope_kind == "session":
            details["session_id"] = budget_session(budget, session_id)
        if self.recorder is not None:
            try:
                await self.recorder.record_block(self.ctx, details=details)
            except Exception:
                logger.warning("Could not audit a budget refusal", exc_info=True)
        raise BudgetExhaustedError(_spent_message(budget, spend, reason), details)

    async def check(self, *, operation: str, run_id: str | None = None) -> None:
        budgets = await self.applicable(run_id)
        if not budgets:
            return
        now = self.clock()
        session_id = await self._session_of(run_id)
        spends: dict[str, BudgetSpend] = {}
        held: dict[str, Budget] = {}
        requests: list[HoldRequest] = []
        for budget in budgets:
            spend = await budget_spend(self.db, budget, now, session_id=session_id)
            if spend.spent >= budget.amount:
                await self._refuse(
                    budget, spend, operation=operation, reason="spent", now=now, session_id=session_id
                )
            spends[budget.id] = spend
            key = hold_key(budget, session_id)
            held[key] = budget
            requests.append(HoldRequest(key, hold_capacity(budget.amount - spend.spent, spend.average_call)))
        if self.reservations is None:
            return
        outcome = await self.reservations.acquire(requests, ttl_seconds=hold_ttl_seconds(operation))
        if isinstance(outcome, HoldRefusal):
            budget = held[outcome.budget_id]
            await self._refuse(
                budget, spends[budget.id], operation=operation, reason="reserved", now=now, session_id=session_id
            )
            return
        track_hold(self.db, outcome, self.reservations, run_id=run_id)

    async def check_unpriced(self, *, operation: str, run_id: str | None, ref: str, reason: str) -> None:
        """Refuse a call no price applies to, when the workspace says so.

        An unpriced call is recorded without an amount, so no budget sees it.
        ``refuse_when_budgeted`` refuses it while a hard-stop budget applies to
        the call, ``refuse`` always; ``allow`` lets it through as before.
        """
        if self.unpriced_policy is None:
            return
        policy = await self.unpriced_policy()
        if policy not in ("refuse", "refuse_when_budgeted"):
            return
        budgets: list[Budget] = []
        if policy == "refuse_when_budgeted":
            budgets = await self.applicable(run_id)
            if not budgets:
                return
        details: dict[str, Any] = {
            "reason": "unpriced",
            "policy": policy,
            "pricing_reason": reason,
            "ref": ref,
            "operation": operation,
            "budget_ids": [budget.id for budget in budgets],
        }
        # The call's budgets were checked, and held, before its target was
        # known; refused now, it records no cost, so give the hold back.
        holds = session_holds(self.db)
        if holds is not None:
            holds.release_latest(run_id)
        record = getattr(self.recorder, "record_unpriced_block", None)
        if record is not None:
            try:
                await record(self.ctx, details=details)
            except Exception:
                logger.warning("Could not audit an unpriced call refusal", exc_info=True)
        if budgets:
            message = (
                f"No price is configured for {ref}, so budget '{budgets[0].name}' cannot "
                "count this call; set a price or call a priced model or tool"
            )
        else:
            message = (
                f"No price is configured for {ref}, and this workspace refuses unpriced "
                "calls; set a price or call a priced model or tool"
            )
        raise UnpricedCallRefusedError(message, details)


class CompositeCreditGuard:
    """Runs several guards in order; the first refusal wins."""

    def __init__(self, *guards: Any) -> None:
        self.guards = [guard for guard in guards if guard is not None]

    async def check(self, *, operation: str, run_id: str | None = None) -> None:
        for guard in self.guards:
            await guard.check(operation=operation, run_id=run_id)

    async def check_unpriced(self, *, operation: str, run_id: str | None, ref: str, reason: str) -> None:
        for guard in self.guards:
            handler = getattr(guard, "check_unpriced", None)
            if handler is not None:
                await handler(operation=operation, run_id=run_id, ref=ref, reason=reason)


def _validated(scope_kind: str, scope_id: str | None, period: str) -> None:
    if scope_kind not in BUDGET_SCOPES:
        raise ValidationError(f"Unknown budget scope: {scope_kind}", {"param": "scope_kind"})
    if scope_kind == "workspace" and scope_id:
        raise ValidationError("A workspace budget takes no scope_id", {"param": "scope_id"})
    # A session budget without a scope_id limits each session separately.
    if scope_kind not in ("workspace", "session") and not scope_id:
        raise ValidationError(f"A {scope_kind} budget needs a scope_id", {"param": "scope_id"})
    if period not in BUDGET_PERIODS:
        raise ValidationError(f"Unknown budget period: {period}", {"param": "period"})


@dataclass(frozen=True)
class BudgetStatus:
    budget: Budget
    period: BudgetPeriod
    spent: Decimal
    remaining: Decimal
    percent: Decimal
    forecast: Decimal
    """Spend projected to the end of the period at the rate so far."""


class BudgetService:
    """Create, change and report on a workspace's budgets."""

    def __init__(
        self,
        db: AsyncSession,
        ctx: RequestContext,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.db = db
        self.ctx = ctx
        self.clock = clock

    def _require_governor(self) -> None:
        if not self.ctx.can_govern():
            raise ForbiddenError("Workspace owner or admin role required to manage budgets")

    async def _get(self, budget_id: str) -> Budget:
        budget = await self.db.get(Budget, budget_id)
        if (
            budget is None
            or budget.tenant_id != self.ctx.tenant_id
            or budget.workspace_id != self.ctx.workspace_id
        ):
            raise NotFoundError(f"Budget not found: {budget_id}")
        return budget

    async def list_budgets(self) -> list[Budget]:
        query = (
            select(Budget)
            .where(
                and_(
                    Budget.tenant_id == self.ctx.tenant_id,
                    Budget.workspace_id == self.ctx.workspace_id,
                )
            )
            .order_by(Budget.name)
        )
        return list((await self.db.exec(query)).scalars())

    async def get_budget(self, budget_id: str) -> Budget:
        return await self._get(budget_id)

    async def create_budget(self, data: BudgetCreate) -> Budget:
        self._require_governor()
        _validated(data.scope_kind, data.scope_id, data.period)
        budget = Budget(
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            name=data.name,
            scope_kind=data.scope_kind,
            scope_id=data.scope_id,
            period=data.period,
            amount=data.amount,
            currency=data.currency,
            thresholds_json=data.thresholds,
            hard_stop=data.hard_stop,
            created_by=self.ctx.user_id,
        )
        self.db.add(budget)
        await self.db.commit()
        return budget

    async def update_budget(self, budget_id: str, data: BudgetUpdate) -> Budget:
        self._require_governor()
        budget = await self._get(budget_id)
        changes = data.model_dump(exclude_unset=True)
        for field in ("name", "amount", "hard_stop", "status"):
            if changes.get(field) is not None:
                setattr(budget, field, changes[field])
        if changes.get("thresholds") is not None:
            budget.thresholds_json = changes["thresholds"]
        budget.updated_at = utc_now()
        await self.db.commit()
        return budget

    async def delete_budget(self, budget_id: str) -> None:
        self._require_governor()
        budget = await self._get(budget_id)
        await self.db.delete(budget)
        await self.db.commit()

    async def status(self, budget_id: str) -> BudgetStatus:
        return await self._status_of(await self._get(budget_id))

    async def statuses(self) -> list[BudgetStatus]:
        """Where every budget stands in its current period, for one overview."""
        return [await self._status_of(budget) for budget in await self.list_budgets()]

    async def _status_of(self, budget: Budget) -> BudgetStatus:
        now = self.clock()
        period = budget_period(budget.period, now)
        # A budget limiting each session reports the session nearest its limit.
        session_id = await busiest_session(self.db, budget, now) if budget.scope_kind == "session" else None
        spend = await budget_spend(self.db, budget, now, session_id=session_id)
        elapsed = max((now - period.starts_at).total_seconds(), 1.0)
        length = (period.resets_at - period.starts_at).total_seconds()
        forecast = (spend.spent * Decimal(str(length / elapsed))).quantize(Decimal("0.000001"))
        return BudgetStatus(
            budget=budget,
            period=period,
            spent=spend.spent,
            remaining=max(budget.amount - spend.spent, ZERO),
            percent=(spend.spent / budget.amount * 100).quantize(Decimal("0.01"))
            if budget.amount
            else ZERO,
            forecast=forecast,
        )

"""Workspace dashboard aggregation for observe."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import load_only
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.time import to_iso8601, utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.contracts.pagination import PageToken, parse_page_params
from app.kernel.runtime.db.models.runs import (
    Run,
    RunCostEntry,
)
from app.kernel.runtime.runs.service import RunService
from app.kernel.runtime.status import ApprovalStatus
from app.modules.agent.domain.models import Agent
from app.modules.identity.application.display import resolve_user_display_names_async
from app.modules.knowledge.domain.models import Knowledge
from app.modules.observe.application.dashboard_schemas import (
    AgentSummaryResponse,
    ApprovalsSummaryResponse,
    DashboardOverviewResponse,
    DashboardPageResponse,
    DashboardTabResponse,
    EmptyStateResponse,
    KnowledgeQualityResponse,
    MetricCardResponse,
    PriorityAlertResponse,
    RecentRunResponse,
    ToolHealthResponse,
    WorkflowBottleneckResponse,
    WorkspaceObserveDashboard,
    validate_dashboard_section_response,
)
from app.modules.observe.infra.dashboard_aggregates import DashboardAggregates
from app.modules.observe.infra.repository import ApprovalRepository

RANGE_SECONDS = {
    "1h": 60 * 60,
    "6h": 6 * 60 * 60,
    "24h": 24 * 60 * 60,
    "7d": 7 * 24 * 60 * 60,
}

BUCKET_SECONDS = {
    "5m": 5 * 60,
    "10m": 10 * 60,
    "30m": 30 * 60,
    "1h": 60 * 60,
    "1d": 24 * 60 * 60,
}

TAB_LABELS = {
    "agent_health": "Agent Health",
    "workflow_bottlenecks": "Workflow Bottlenecks",
    "tool_reliability": "Tool Reliability",
    "knowledge_quality": "Knowledge Quality",
}

# The runs the dashboard names (the latest per agent, node, tool and knowledge
# base, and the recent ones) are read with these columns and no others;
# raiseload turns a read of anything else into an error, not a lazy load.
_RUN_COLUMNS = load_only(
    Run.id,
    Run.mode,
    Run.kind,
    Run.subject_kind,
    Run.subject_id,
    Run.status,
    Run.started_at,
    Run.duration_ms,
    Run.error_code,
    Run.error_message,
    raiseload=True,
)

class ObserveDashboardService:
    def __init__(
        self,
        db: AsyncSession,
        ctx: RequestContext,
        approval_repo: ApprovalRepository,
    ) -> None:
        self.db = db
        self.ctx = ctx
        self.approval_repo = approval_repo

    @staticmethod
    def _duration(label: str, mapping: dict[str, int], default: str) -> timedelta:
        return timedelta(seconds=mapping.get(label, mapping[default]))

    @staticmethod
    def _normalize_tab(tab: str) -> str:
        return tab if tab in TAB_LABELS else "agent_health"

    @staticmethod
    def _rate(numerator: int | float, denominator: int | float) -> float:
        if denominator <= 0:
            return 0.0
        return round(float(numerator) / float(denominator), 4)

    @staticmethod
    def _percent(value: float) -> str:
        return f"{round(value * 100, 1)}%"

    @staticmethod
    def _status_from_failure_rate(call_count: int, failed_count: int) -> str:
        if call_count <= 0:
            return "unknown"
        failure_rate = failed_count / call_count
        if failure_rate >= 0.5:
            return "critical"
        if failure_rate > 0:
            return "warning"
        return "healthy"

    async def _priced_costs(
        self,
        start: datetime,
        end: datetime,
        *,
        per_run: bool,
        run_ids: list[str] | None = None,
    ) -> list[SimpleNamespace]:
        """Priced cost in the window, summed per currency (and per run if asked).

        Each row carries ``run_id``, ``currency`` and ``amount``, the shape the
        cost helpers below read, so the sums happen in the database instead of
        over every ledger entry. Unpriced entries add nothing and are left out.
        """
        group_columns = [RunCostEntry.currency]
        if per_run:
            group_columns.insert(0, RunCostEntry.run_id)
        query = (
            select(*group_columns, func.sum(RunCostEntry.amount))
            .where(
                and_(
                    RunCostEntry.tenant_id == self.ctx.tenant_id,
                    RunCostEntry.workspace_id == self.ctx.workspace_id,
                    RunCostEntry.created_at >= start,
                    RunCostEntry.created_at <= end,
                    RunCostEntry.amount.is_not(None),  # type: ignore[union-attr]
                    RunCostEntry.currency.is_not(None),  # type: ignore[union-attr]
                    RunCostEntry.currency != "",
                    *([RunCostEntry.run_id.in_(run_ids)] if run_ids is not None else []),
                )
            )
            .group_by(*group_columns)
        )
        rows: list[SimpleNamespace] = []
        for row in (await self.db.execute(query)).all():
            run_id = row[0] if per_run else None
            currency, amount = row[-2], row[-1]
            if amount is None:
                continue
            rows.append(
                SimpleNamespace(run_id=run_id, currency=currency, amount=Decimal(str(amount)))
            )
        return rows

    async def _runs_by_id(self, run_ids: list[str]) -> dict[str, Run]:
        """The named runs of this workspace, with the columns the dashboard shows."""

        if not run_ids:
            return {}
        query = (
            select(Run)
            .options(_RUN_COLUMNS)
            .where(
                and_(
                    Run.tenant_id == self.ctx.tenant_id,
                    Run.workspace_id == self.ctx.workspace_id,
                    Run.id.in_(run_ids),
                )
            )
        )
        return {run.id: run for run in (await self.db.execute(query)).scalars()}

    async def _run_counts(self, start: datetime, end: datetime) -> tuple[int, int]:
        """How many runs started in the window, and how many of them failed."""
        query = select(
            func.count(Run.id),
            func.coalesce(func.sum(case((Run.status == "failed", 1), else_=0)), 0),
        ).where(
            and_(
                Run.tenant_id == self.ctx.tenant_id,
                Run.workspace_id == self.ctx.workspace_id,
                Run.started_at >= start,
                Run.started_at <= end,
            )
        )
        total, failed = (await self.db.execute(query)).one()
        return int(total or 0), int(failed or 0)

    @staticmethod
    def _cost_by_currency(costs: list[Any]) -> dict[str, Decimal]:
        """Priced cost per currency; unpriced entries (no amount) add nothing."""
        totals: dict[str, Decimal] = {}
        for cost in costs:
            if cost.amount is None or not cost.currency:
                continue
            totals[cost.currency] = totals.get(cost.currency, Decimal("0")) + cost.amount
        return totals

    @classmethod
    def _cost_by_run(cls, costs: list[Any]) -> dict[str, float]:
        """Priced cost per run, for runs priced in a single currency.

        A run whose priced entries span currencies has no total here: amounts
        in different currencies are never added together.
        """
        by_run: dict[str, list[Any]] = defaultdict(list)
        for cost in costs:
            by_run[cost.run_id].append(cost)
        totals: dict[str, float] = {}
        for run_id, run_costs in by_run.items():
            per_currency = cls._cost_by_currency(run_costs)
            if len(per_currency) == 1:
                totals[run_id] = float(next(iter(per_currency.values())))
        return totals

    @staticmethod
    def _cost_card_text(
        current: dict[str, Decimal],
        previous: dict[str, Decimal],
    ) -> tuple[str, str, str | None]:
        """Label, value and delta of the cost card, one figure per currency.

        The delta is given only when both windows are priced in at most one
        currency, the same one; otherwise there is no single difference.
        """
        currencies = sorted(current)
        if len(currencies) == 1:
            label = f"Cost ({currencies[0]})"
        else:
            label = "Cost"
        if currencies:
            value = " · ".join(f"{current[code]:.2f} {code}" for code in currencies)
        else:
            value = "0.00"
        delta: str | None = None
        if len(set(current) | set(previous)) <= 1:
            code = next(iter(set(current) | set(previous)), None)
            now_amount = current.get(code, Decimal("0")) if code else Decimal("0")
            before_amount = previous.get(code, Decimal("0")) if code else Decimal("0")
            delta = f"{now_amount - before_amount:.2f}"
        return label, value, delta

    @staticmethod
    def _failure_reason(run: Run) -> str | None:
        return run.error_message or run.error_code

    def _recent_run_payload(
        self,
        run: Run,
        cost_by_run: dict[str, float],
        observe_summaries: dict[str, Any],
    ) -> RecentRunResponse:
        return RecentRunResponse(
            run_id=run.id,
            mode=run.mode,
            kind=run.kind,
            subject_kind=run.subject_kind,
            subject_id=run.subject_id,
            status=run.status,
            cost_usd=round(cost_by_run.get(run.id, 0.0), 6),
            failure_reason=self._failure_reason(run),
            started_at=to_iso8601(run.started_at),
            duration_ms=run.duration_ms,
            observe_summary=observe_summaries.get(run.id),
            detail_url=f"/observe/runs/{run.id}",
        )

    def _latest_row_fields(self, run: Run | None, cost_by_run: dict[str, float]) -> dict[str, Any]:
        if not run:
            return {
                "latest_run_id": None,
                "latest_run_status": None,
                "latest_run_cost_usd": 0.0,
                "latest_failure_reason": None,
                "detail_url": None,
            }
        return {
            "latest_run_id": run.id,
            "latest_run_status": run.status,
            "latest_run_cost_usd": round(cost_by_run.get(run.id, 0.0), 6),
            "latest_failure_reason": self._failure_reason(run),
            "detail_url": f"/observe/runs/{run.id}",
        }

    def _metric_run_fields(self, run: Run | None, cost_by_run: dict[str, float]) -> dict[str, Any]:
        if not run:
            return {}
        return {
            "run_id": run.id,
            "detail_url": f"/observe/runs/{run.id}",
            "status": run.status,
            "cost_usd": round(cost_by_run.get(run.id, 0.0), 6),
            "failure_reason": self._failure_reason(run),
        }

    def _paginate_rows(self, rows: list[dict[str, Any]], *, page_token: str | None, page_size: int) -> tuple[list[dict[str, Any]], DashboardPageResponse]:
        limit, token_obj = parse_page_params(page_token, page_size, max_page_size=50)
        offset = token_obj.offset if token_obj else 0
        page_items = rows[offset : offset + limit]
        next_offset = offset + len(page_items) if offset + len(page_items) < len(rows) else None
        next_token = PageToken(offset=next_offset, limit=limit).to_string() if next_offset is not None else None
        return page_items, DashboardPageResponse(
            page_size=len(page_items),
            next_page_token=next_token,
            total_count=len(rows),
        )

    async def _subject_records(self, model: type, subject_ids: list[str]) -> dict[str, Any]:
        """Load workspace-scoped subject rows (agents, knowledge) keyed by id."""
        ids = [subject_id for subject_id in subject_ids if subject_id]
        if not ids:
            return {}
        query = select(model).where(
            and_(
                model.tenant_id == self.ctx.tenant_id,
                model.workspace_id == self.ctx.workspace_id,
                model.id.in_(ids),
            )
        )
        return {record.id: record for record in (await self.db.execute(query)).scalars()}

    def _filter_rows(self, rows: list[dict[str, Any]], q: str | None) -> list[dict[str, Any]]:
        if not q:
            return rows
        needle = q.strip().lower()
        if not needle:
            return rows
        return [
            row
            for row in rows
            if needle in str(row.get("id", "")).lower()
            or needle in str(row.get("name", "")).lower()
            or needle in str(row.get("description", "")).lower()
        ]

    def _build_trend_rows(self, trend: dict[str, dict[str, int]], window_start: datetime, window_end: datetime, bucket: timedelta) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        cursor = window_start
        while cursor <= window_end:
            key = to_iso8601(cursor) or ""
            value = trend.get(key, {})
            run_count = int(value.get("run_count", 0))
            failed_run_count = int(value.get("failed_run_count", 0))
            rows.append(
                {
                    "bucket": key,
                    "run_count": run_count,
                    "failed_run_count": failed_run_count,
                    "success_rate": round(1 - self._rate(failed_run_count, run_count), 4) if run_count else 0.0,
                    "tool_count": int(value.get("tool_count", 0)),
                    "tool_failed_count": int(value.get("tool_failed_count", 0)),
                    "retrieval_count": int(value.get("retrieval_count", 0)),
                    "retrieval_failed_count": int(value.get("retrieval_failed_count", 0)),
                }
            )
            cursor += bucket
        return rows

    def _percentile(self, values: list[int], percentile: float) -> int:
        if not values:
            return 0
        ordered = sorted(values)
        index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * percentile)))
        return ordered[index]

    async def build_dashboard(
        self,
        *,
        tab: str = "agent_health",
        range_label: str = "24h",
        bucket_label: str = "10m",
        q: str | None = None,
        workspace_scope: str = "all",
        page_token: str | None = None,
        page_size: int = 10,
    ) -> WorkspaceObserveDashboard:
        active_tab = self._normalize_tab(tab)
        now = utc_now()
        range_delta = self._duration(range_label, RANGE_SECONDS, "1h")
        bucket_delta = self._duration(bucket_label, BUCKET_SECONDS, "10m")
        window_start = now - range_delta
        previous_start = window_start - range_delta

        figures = await DashboardAggregates(self.db, self.ctx).collect(
            start=window_start, end=now, bucket=bucket_delta
        )
        previous_run_count, previous_failed_run_count = await self._run_counts(
            previous_start, window_start
        )
        previous_costs = await self._priced_costs(previous_start, window_start, per_run=False)
        current_costs = await self._priced_costs(window_start, now, per_run=False)
        approval_counts = await self.approval_repo.count_by_status()

        agent_summary_map = figures.agents
        workflow_map = figures.workflow
        tool_health_map = figures.tools
        knowledge_map = figures.knowledge
        trend_rows = self._build_trend_rows(figures.trend, window_start, now, bucket_delta)
        named_run_ids = sorted(figures.run_ids())
        run_by_id = await self._runs_by_id(named_run_ids)
        cost_by_run = self._cost_by_run(
            await self._priced_costs(window_start, now, per_run=True, run_ids=named_run_ids)
        )
        recent_runs = [run_by_id[run_id] for run_id in figures.recent_run_ids if run_id in run_by_id]
        observe_summaries = await RunService(self.db, self.ctx).build_observe_summaries(
            [run.id for run in recent_runs]
        )

        def latest(by_group: dict[str, str]) -> dict[str, Run]:
            return {group: run_by_id[run_id] for group, run_id in by_group.items() if run_id in run_by_id}

        latest_agent_run = latest(figures.latest_by_agent)
        latest_node_run = latest(figures.latest_by_node)
        latest_tool_run = latest(figures.latest_by_tool)
        latest_knowledge_run = latest(figures.latest_by_knowledge)
        latest_run = run_by_id.get(figures.latest_run_id or "")
        latest_failed_run = run_by_id.get(figures.latest_failed_run_id or "")
        latest_active_run = run_by_id.get(figures.latest_active_run_id or "")

        run_count = figures.run_count
        failed_run_count = figures.failed_run_count
        active_run_count = figures.active_run_count
        workspace_success_rate = self._rate(figures.succeeded_run_count, run_count) if run_count else 1.0
        workspace_health_score = round(workspace_success_rate * 100, 1)
        sampling_rate = self._rate(figures.sampled_run_count, run_count)
        approvals_summary = ApprovalsSummaryResponse(
            pending=approval_counts.get(ApprovalStatus.PENDING.value, 0),
            approved=approval_counts.get(ApprovalStatus.APPROVED.value, 0),
            rejected=approval_counts.get(ApprovalStatus.REJECTED.value, 0),
        )
        cost_label, cost_value, cost_delta = self._cost_card_text(
            self._cost_by_currency(current_costs),
            self._cost_by_currency(previous_costs),
        )

        agent_summaries = [
            AgentSummaryResponse(
                agent_id=agent_id,
                run_count=int(summary["run_count"]),
                failed_run_count=int(summary["failed_run_count"]),
                last_run_at=summary["last_run_at"],
            )
            for agent_id, summary in sorted(agent_summary_map.items())
        ]
        workflow_bottlenecks = [
            WorkflowBottleneckResponse(
                node_id=node_id,
                step_count=int(summary["step_count"]),
                failed_step_count=int(summary["failed_step_count"]),
            )
            for node_id, summary in sorted(workflow_map.items())
        ]
        tool_health = [
            ToolHealthResponse(
                tool_ref=tool_ref,
                call_count=int(summary["call_count"]),
                failed_call_count=int(summary["failed_call_count"]),
                failure_rate=self._rate(int(summary["failed_call_count"]), int(summary["call_count"])),
                health_status=self._status_from_failure_rate(int(summary["call_count"]), int(summary["failed_call_count"])),
            )
            for tool_ref, summary in sorted(tool_health_map.items())
        ]
        knowledge_quality = [
            KnowledgeQualityResponse(
                knowledge_id=knowledge_id,
                query_count=int(summary["query_count"]),
                failed_query_count=int(summary["failed_query_count"]),
                result_count=int(summary["result_count"]),
                citation_count=int(summary["citation_count"]),
                avg_score=(
                    float(summary["score_sum"]) / int(summary["score_count"])
                    if int(summary["score_count"]) > 0
                    else None
                ),
                failure_rate=self._rate(int(summary["failed_query_count"]), int(summary["query_count"])),
                avg_results_per_query=self._rate(int(summary["result_count"]), int(summary["query_count"])),
                citation_rate=self._rate(int(summary["citation_count"]), int(summary["result_count"])),
                quality_status=self._status_from_failure_rate(int(summary["query_count"]), int(summary["failed_query_count"])),
            )
            for knowledge_id, summary in sorted(knowledge_map.items())
        ]

        active_alert_count = failed_run_count + sum(1 for item in tool_health if item.health_status == "critical") + sum(
            1 for item in knowledge_quality if item.quality_status == "critical"
        )
        overview = DashboardOverviewResponse(
            workspace_health_score=workspace_health_score,
            workspace_health_status=self._status_from_failure_rate(run_count, failed_run_count),
            active_alert_count=active_alert_count,
            sampling_rate=sampling_rate,
            sampling_status="full" if sampling_rate >= 1 else ("partial" if sampling_rate > 0 else "no_data"),
            refreshed_at=to_iso8601(now) or now.isoformat(),
        )

        metric_cards = [
            MetricCardResponse(id="run_count", label="Runs", value=str(run_count), delta=str(run_count - previous_run_count), trend=[row["run_count"] for row in trend_rows], tone="blue", **self._metric_run_fields(latest_run, cost_by_run)),
            MetricCardResponse(id="failed_run_count", label="Failed Runs", value=str(failed_run_count), delta=str(failed_run_count - previous_failed_run_count), trend=[row["failed_run_count"] for row in trend_rows], tone="red", **self._metric_run_fields(latest_failed_run, cost_by_run)),
            MetricCardResponse(id="active_run_count", label="Active Runs", value=str(active_run_count), delta="0", trend=[active_run_count], tone="cyan", **self._metric_run_fields(latest_active_run, cost_by_run)),
            MetricCardResponse(id="pending_approvals", label="Pending Approvals", value=str(approvals_summary.pending), delta="0", trend=[approvals_summary.pending], tone="amber"),
            MetricCardResponse(id="total_cost_usd", label=cost_label, value=cost_value, delta=cost_delta, trend=[float(row.get("run_count", 0)) for row in trend_rows], tone="green", **self._metric_run_fields(latest_run, cost_by_run)),
        ]

        priority_alert = None
        if active_alert_count:
            priority_alert = PriorityAlertResponse(
                title="Workflow queue latency is rising" if workflow_bottlenecks else "Run failures need attention",
                started_at=to_iso8601(figures.first_failed_started_at or now),
                scope=f"{len(workflow_bottlenecks)} workspaces",
                affected_agents=len(agent_summaries),
                duration_label=f"{max(1, int(range_delta.total_seconds() // 60))} min",
                detail_url=f"/observe/runs/{latest_failed_run.id}" if latest_failed_run else "/observe/runs",
            )

        agent_records = await self._subject_records(Agent, [agent.agent_id for agent in agent_summaries])
        knowledge_records = await self._subject_records(Knowledge, [item.knowledge_id for item in knowledge_quality])
        owner_names = await resolve_user_display_names_async(
            self.db,
            (
                record.updated_by or record.created_by
                for record in [*agent_records.values(), *knowledge_records.values()]
            ),
        )

        def subject_owner(record: Agent | Knowledge | None) -> str | None:
            if record is None:
                return None
            owner_id = record.updated_by or record.created_by
            if not owner_id:
                return None
            return owner_names.get(owner_id, owner_id)

        agent_rows = [
            {
                "id": agent.agent_id,
                "name": (
                    agent_records[agent.agent_id].name
                    if agent.agent_id in agent_records
                    else agent.agent_id
                ),
                "description": "Agent runtime activity",
                "status": self._status_from_failure_rate(agent.run_count, agent.failed_run_count),
                "run_count": agent.run_count,
                "failed_run_count": agent.failed_run_count,
                "success_rate": round(1 - self._rate(agent.failed_run_count, agent.run_count), 4),
                "avg_latency_ms": (
                    round(agent_summary_map[agent.agent_id]["duration_sum"] / agent_summary_map[agent.agent_id]["duration_count"])
                    if agent_summary_map[agent.agent_id]["duration_count"]
                    else 0
                ),
                "last_error": agent_summary_map[agent.agent_id]["last_error"],
                "owner": subject_owner(agent_records.get(agent.agent_id)),
                "last_run_at": agent.last_run_at,
                **self._latest_row_fields(latest_agent_run.get(agent.agent_id), cost_by_run),
            }
            for agent in agent_summaries
        ]
        workflow_rows = sorted([
            {
                "id": item.node_id,
                "name": item.node_id,
                "description": "Workflow stage",
                "stage": item.node_id,
                "current_queue": item.step_count,
                "avg_wait_ms": workflow_map[item.node_id]["p50_latency"],
                "failure_rate": self._rate(item.failed_step_count, item.step_count),
                "affected_agents": sorted(workflow_map[item.node_id]["affected_agents"]),
                "owner": None,
                **self._latest_row_fields(latest_node_run.get(item.node_id), cost_by_run),
            }
            for item in workflow_bottlenecks
        ], key=lambda row: (-float(row["failure_rate"]), str(row["id"])))
        tool_rows = [
            {
                "id": item.tool_ref,
                "name": item.tool_ref,
                "description": "Tool call reliability",
                "type": "tool",
                "call_count": item.call_count,
                "success_rate": round(1 - item.failure_rate, 4),
                "avg_latency_ms": tool_health_map[item.tool_ref]["p50_latency"],
                "failure_reason": dict(tool_health_map[item.tool_ref]["error_codes"]),
                "related_agents": sorted(tool_health_map[item.tool_ref]["agents"]),
                "owner": None,
                "status": item.health_status,
                **self._latest_row_fields(latest_tool_run.get(item.tool_ref), cost_by_run),
            }
            for item in tool_health
        ]
        knowledge_rows = [
            {
                "id": item.knowledge_id,
                "name": (
                    knowledge_records[item.knowledge_id].name
                    if item.knowledge_id in knowledge_records
                    else item.knowledge_id
                ),
                "description": "Knowledge retrieval quality",
                "related_agents": sorted(knowledge_map[item.knowledge_id]["agents"]),
                "hit_rate": round(1 - item.failure_rate, 4),
                "missing_answer_rate": item.failure_rate,
                "expired_chunks": 0,
                "last_updated": None,
                "status": item.quality_status,
                "owner": subject_owner(knowledge_records.get(item.knowledge_id)),
                **self._latest_row_fields(latest_knowledge_run.get(item.knowledge_id), cost_by_run),
            }
            for item in knowledge_quality
        ]

        section_rows_map = {
            "agent_health": agent_rows,
            "workflow_bottlenecks": workflow_rows,
            "tool_reliability": tool_rows,
            "knowledge_quality": knowledge_rows,
        }
        filtered_rows = self._filter_rows(section_rows_map[active_tab], q)
        paged_rows, page = self._paginate_rows(filtered_rows, page_token=page_token, page_size=page_size)

        section = validate_dashboard_section_response(
            {
                "id": active_tab,
                "summary_cards": self._section_summary(active_tab, agent_rows, workflow_rows, tool_rows, knowledge_rows),
                "charts": self._section_charts(active_tab, trend_rows, workflow_rows, tool_rows, knowledge_rows),
                "rows": paged_rows,
                "page": page,
                "empty_state": EmptyStateResponse(
                    title=f"No {TAB_LABELS[active_tab]} data",
                    description="No observability data for the selected time range.",
                ),
            }
        )

        return WorkspaceObserveDashboard(
            overview=overview,
            metric_cards=metric_cards,
            priority_alert=priority_alert,
            tabs=[
                DashboardTabResponse(id="agent_health", label=TAB_LABELS["agent_health"], count=len(agent_rows)),
                DashboardTabResponse(id="workflow_bottlenecks", label=TAB_LABELS["workflow_bottlenecks"], count=len(workflow_rows)),
                DashboardTabResponse(id="tool_reliability", label=TAB_LABELS["tool_reliability"], count=len(tool_rows)),
                DashboardTabResponse(id="knowledge_quality", label=TAB_LABELS["knowledge_quality"], count=len(knowledge_rows)),
            ],
            section=section,
            recent_runs=[
                self._recent_run_payload(run, cost_by_run, observe_summaries)
                for run in recent_runs
            ],
        )

    def _section_summary(
        self,
        tab: str,
        agent_rows: list[dict[str, Any]],
        workflow_rows: list[dict[str, Any]],
        tool_rows: list[dict[str, Any]],
        knowledge_rows: list[dict[str, Any]],
    ) -> list[MetricCardResponse]:
        if tab == "agent_health":
            healthy = sum(1 for row in agent_rows if row["status"] == "healthy")
            return [
                MetricCardResponse(id="healthy_agents", label="Healthy Agents", value=str(healthy), tone="green"),
                MetricCardResponse(id="warning_agents", label="Agents Needing Attention", value=str(len(agent_rows) - healthy), tone="red"),
            ]
        if tab == "workflow_bottlenecks":
            return [
                MetricCardResponse(id="bottlenecks", label="Bottlenecks", value=str(len(workflow_rows)), tone="red"),
                MetricCardResponse(id="queued", label="Current Queue", value=str(sum(row["current_queue"] for row in workflow_rows)), tone="amber"),
            ]
        if tab == "tool_reliability":
            avg_success = sum(row["success_rate"] for row in tool_rows) / len(tool_rows) if tool_rows else 0
            return [
                MetricCardResponse(id="avg_success_rate", label="Avg Success Rate", value=self._percent(avg_success), tone="green"),
                MetricCardResponse(id="tool_count", label="Tools", value=str(len(tool_rows)), tone="blue"),
            ]
        avg_hit = sum(row["hit_rate"] for row in knowledge_rows) / len(knowledge_rows) if knowledge_rows else 0
        return [
            MetricCardResponse(id="hit_rate", label="Citation Coverage", value=self._percent(avg_hit), tone="green"),
            MetricCardResponse(id="knowledge_count", label="Knowledge Bases", value=str(len(knowledge_rows)), tone="blue"),
        ]

    def _section_charts(
        self,
        tab: str,
        trend_rows: list[dict[str, Any]],
        workflow_rows: list[dict[str, Any]],
        tool_rows: list[dict[str, Any]],
        knowledge_rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if tab == "agent_health":
            return {
                "trend": trend_rows,
                "health_distribution": [
                    {"status": "healthy", "count": sum(1 for row in trend_rows if row["failed_run_count"] == 0 and row["run_count"] > 0)},
                    {"status": "warning", "count": sum(1 for row in trend_rows if row["failed_run_count"] > 0)},
                ],
                "alert_compression": {"raw_alerts": sum(row["failed_run_count"] for row in trend_rows), "compressed_alerts": 1 if any(row["failed_run_count"] for row in trend_rows) else 0},
            }
        if tab == "workflow_bottlenecks":
            waits = [row["avg_wait_ms"] for row in workflow_rows]
            return {
                "bottleneck_flow": workflow_rows,
                "queue_distribution": workflow_rows,
                "latency_percentiles": {
                    "p50": self._percentile(waits, 0.5),
                    "p95": self._percentile(waits, 0.95),
                    "p99": self._percentile(waits, 0.99),
                },
            }
        if tab == "tool_reliability":
            error_distribution: dict[str, int] = defaultdict(int)
            for row in tool_rows:
                for key, value in row["failure_reason"].items():
                    error_distribution[key] += value
            return {
                "trend": trend_rows,
                "error_distribution": [{"type": key, "count": value} for key, value in sorted(error_distribution.items())],
            }
        return {
            "trend": trend_rows,
            "quality_score": round(sum(row["hit_rate"] for row in knowledge_rows) / len(knowledge_rows) * 100, 1) if knowledge_rows else 100.0,
            "low_quality_sources": sorted(knowledge_rows, key=lambda row: row["hit_rate"])[:5],
        }

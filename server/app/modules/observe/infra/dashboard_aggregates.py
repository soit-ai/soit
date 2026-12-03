"""The observe dashboard's figures for one window, aggregated in the database.

The dashboard used to load every run and step that started in the window and
every response of those runs, then count, group and take medians in Python;
its cost grew with the window's traffic. Here each figure is a grouped query:
counts and sums with GROUP BY, medians and each group's latest run with window
functions, so what is read grows with the number of agents, workflow nodes,
tools and knowledge bases shown, not with the number of calls. Only responses
that carry citations are still read row by row, because their citations are
nested lists.

The figures are the ones the dashboard computed before, read the same way:
a step's run counts only if the run started in the window too, a median is
the sorted value at ``round((n - 1) / 2)`` (half to even, as Python rounds),
and a metric is read as ``json_int``, ``json_float`` and ``json_text`` read
it.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    BigInteger,
    and_,
    case,
    distinct,
    func,
    literal,
    literal_column,
    or_,
    select,
)
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.errors import KernelError
from app.kernel.commons.time import to_iso8601
from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.responses import Response
from app.kernel.runtime.db.models.runs import Run, RunStep, RunStepToolCall
from app.modules.observe.infra.dashboard_sql import (
    json_float,
    json_int,
    json_is_array,
    json_text,
    seconds_since,
)

ACTIVE_STATUSES = ("queued", "running", "paused")
RETRIEVAL_STEP_TYPES = ("retrieval", "rerank")


def _trend_bucket() -> dict[str, int]:
    return {
        "run_count": 0,
        "failed_run_count": 0,
        "tool_count": 0,
        "tool_failed_count": 0,
        "retrieval_count": 0,
        "retrieval_failed_count": 0,
    }


@dataclass
class LatestRun:
    run_id: str
    started_at: datetime


@dataclass
class WindowFigures:
    """What the dashboard shows for one window, before it is laid out."""

    run_count: int = 0
    failed_run_count: int = 0
    succeeded_run_count: int = 0
    active_run_count: int = 0
    first_failed_started_at: datetime | None = None
    sampled_run_count: int = 0
    trend: dict[str, dict[str, int]] = field(default_factory=lambda: defaultdict(_trend_bucket))
    agents: dict[str, dict[str, Any]] = field(default_factory=dict)
    workflow: dict[str, dict[str, Any]] = field(default_factory=dict)
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    knowledge: dict[str, dict[str, Any]] = field(default_factory=dict)
    latest_run_id: str | None = None
    latest_failed_run_id: str | None = None
    latest_active_run_id: str | None = None
    recent_run_ids: list[str] = field(default_factory=list)
    latest_by_agent: dict[str, str] = field(default_factory=dict)
    latest_by_node: dict[str, str] = field(default_factory=dict)
    latest_by_tool: dict[str, str] = field(default_factory=dict)
    latest_by_knowledge: dict[str, str] = field(default_factory=dict)

    def run_ids(self) -> set[str]:
        """Every run the dashboard names, so their costs and records can be read."""

        ids = {self.latest_run_id, self.latest_failed_run_id, self.latest_active_run_id, *self.recent_run_ids}
        for latest in (self.latest_by_agent, self.latest_by_node, self.latest_by_tool, self.latest_by_knowledge):
            ids.update(latest.values())
        return {run_id for run_id in ids if run_id}


def _knowledge_entry() -> dict[str, Any]:
    return {
        "query_count": 0,
        "failed_query_count": 0,
        "result_count": 0,
        "citation_count": 0,
        "score_sum": 0.0,
        "score_count": 0,
        "agents": set(),
    }


def _citation_knowledge_id(citation: Any) -> str | None:
    if not isinstance(citation, dict):
        return None
    for key in ("knowledge_id", "knowledge_ref", "source_knowledge_id"):
        value = citation.get(key)
        if isinstance(value, str) and value:
            return value
    metadata = citation.get("metadata")
    if isinstance(metadata, dict):
        value = metadata.get("knowledge_id")
        if isinstance(value, str) and value:
            return value
    return None


def _int(value: int) -> ColumnElement[int]:
    """An integer written into the SQL, so division by it stays integer division."""

    return literal_column(str(int(value)), BigInteger)


def _median_rank(count: ColumnElement[int]) -> ColumnElement[int]:
    """The 1-based rank of the median: ``round((n - 1) / 2) + 1``, half to even."""

    one, two = _int(1), _int(2)
    lower = (count - two) // two
    return case(
        (count % two == one, (count - one) // two + one),
        (lower % two == _int(0), lower + one),
        else_=lower + two,
    )


def _opaque(condition: Any) -> ColumnElement[bool]:
    """``condition``, written so that no index can serve it.

    A join here is meant to look each step's run (or tool call) up by its key.
    Conditions on the joined table that an index could also serve tempt the
    planner, whenever its row estimates are stale (a workspace that grew
    since the table was last analyzed), to scan that index once per step and
    filter by the key instead, which grows with steps times runs. Hidden in a
    CASE, they can only be checked on the row the key found.
    """

    return case((condition, 1), else_=0) == _int(1)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class DashboardAggregates:
    """Grouped queries over one workspace's runs, steps and tool calls."""

    def __init__(self, db: AsyncSession, ctx: RequestContext) -> None:
        self.db = db
        self.ctx = ctx
        self._current: _Window

    async def _rows(self, query: Any) -> list[Any]:
        return list((await self.db.execute(query)).all())

    async def collect(self, *, start: datetime, end: datetime, bucket: timedelta) -> WindowFigures:
        figures = WindowFigures()
        window = _Window(self.ctx, start, end, bucket)
        self._current = window
        await self._check_tool_steps(window)
        sampled = await self._rows(select(func.count(distinct(RunStep.run_id))).where(window.steps()))
        figures.sampled_run_count = int(sampled[0][0] or 0)
        await self._runs(figures, window)
        await self._agents(figures, window)
        await self._workflow(figures, window)
        await self._tools(figures, window)
        await self._knowledge(figures, window)
        await self._citations(figures, window)
        return figures

    # Runs --------------------------------------------------------------------

    async def _runs(self, figures: WindowFigures, window: _Window) -> None:
        failed = Run.status == "failed"
        totals = (
            await self._rows(
                select(
                    func.count(Run.id),
                    func.coalesce(func.sum(case((failed, 1), else_=0)), 0),
                    func.coalesce(func.sum(case((Run.status == "succeeded", 1), else_=0)), 0),
                    func.coalesce(func.sum(case((Run.status.in_(ACTIVE_STATUSES), 1), else_=0)), 0),
                    func.min(case((failed, Run.started_at))),
                ).where(window.runs())
            )
        )[0]
        figures.run_count, figures.failed_run_count = int(totals[0] or 0), int(totals[1] or 0)
        figures.succeeded_run_count, figures.active_run_count = int(totals[2] or 0), int(totals[3] or 0)
        figures.first_failed_started_at = totals[4]

        bucket = window.bucket(Run.started_at)
        for index, count, failed_count in await self._rows(
            select(bucket, func.count(Run.id), func.sum(case((failed, 1), else_=0)))
            .where(window.runs())
            .group_by(bucket)
        ):
            row = figures.trend[window.bucket_key(index)]
            row["run_count"] += int(count or 0)
            row["failed_run_count"] += int(failed_count or 0)

        figures.latest_run_id = await self._latest_id(window.runs())
        figures.latest_failed_run_id = await self._latest_id(and_(window.runs(), failed))
        figures.latest_active_run_id = await self._latest_id(and_(window.runs(), Run.status.in_(ACTIVE_STATUSES)))

        mainline = or_(Run.mode.in_(window.mainline_modes), Run.kind.in_(window.mainline_modes))
        figures.recent_run_ids = [
            row[0]
            for row in await self._rows(
                select(Run.id)
                .where(and_(window.runs(), mainline))
                .order_by(case((failed, 0), else_=1), Run.started_at.desc())
                .limit(10)
            )
        ]

    async def _latest_id(self, condition: Any) -> str | None:
        rows = await self._rows(select(Run.id).where(condition).order_by(Run.started_at.desc()).limit(1))
        return rows[0][0] if rows else None

    async def _agents(self, figures: WindowFigures, window: _Window) -> None:
        is_agent = and_(window.runs(), Run.subject_kind == "agent", Run.subject_id.is_not(None), Run.subject_id != "")
        for agent_id, count, failed_count, duration_sum, duration_count, last_started in await self._rows(
            select(
                Run.subject_id,
                func.count(Run.id),
                func.sum(case((Run.status == "failed", 1), else_=0)),
                func.coalesce(func.sum(Run.duration_ms), 0),
                func.count(Run.duration_ms),
                func.max(Run.started_at),
            )
            .where(is_agent)
            .group_by(Run.subject_id)
        ):
            figures.agents[agent_id] = {
                "run_count": int(count or 0),
                "failed_run_count": int(failed_count or 0),
                "duration_sum": int(duration_sum or 0),
                "duration_count": int(duration_count or 0),
                "last_run_at": to_iso8601(last_started),
                "last_error": None,
            }
        failed_rank = (
            select(
                Run.subject_id.label("key"),
                Run.error_message.label("message"),
                Run.error_code.label("code"),
                func.row_number()
                .over(partition_by=Run.subject_id, order_by=(Run.started_at.desc(), Run.id.desc()))
                .label("rank"),
            )
            .where(and_(is_agent, Run.status == "failed"))
            .subquery()
        )
        for agent_id, message, code in await self._rows(
            select(failed_rank.c.key, failed_rank.c.message, failed_rank.c.code).where(failed_rank.c.rank == 1)
        ):
            if agent_id in figures.agents:
                figures.agents[agent_id]["last_error"] = message or code
        figures.latest_by_agent = await self._latest_per_group(Run.subject_id, is_agent, from_steps=False)

    # Steps -------------------------------------------------------------------

    async def _check_tool_steps(self, window: _Window) -> None:
        call = window.tool_call_join()
        missing = sorted(
            row[0]
            for row in await self._rows(
                select(RunStep.id)
                .outerjoin(RunStepToolCall, call)
                .where(and_(window.steps(), RunStep.step_type == "tool", RunStepToolCall.id.is_(None)))
            )
        )
        if missing:
            raise KernelError(
                "RUNTIME_CONTRACT_VIOLATION",
                "Tool run step is missing a run_step_tool_calls record",
                {"run_step_ids": missing},
            )

    async def _workflow(self, figures: WindowFigures, window: _Window) -> None:
        node = RunStep.node_id
        has_node = and_(window.steps(), node.is_not(None), node != "")
        for node_id, count, failed_count in await self._rows(
            window.step_select(node, func.count(RunStep.id), func.sum(case((RunStep.status == "failed", 1), else_=0)))
            .where(has_node)
            .group_by(node)
        ):
            figures.workflow[node_id] = {
                "step_count": int(count or 0),
                "failed_step_count": int(failed_count or 0),
                "p50_latency": 0,
                "affected_agents": set(),
            }
        await self._group_medians(figures.workflow, "p50_latency", node, has_node)
        await self._group_agents(figures.workflow, "affected_agents", node, has_node)
        figures.latest_by_node = await self._latest_per_group(node, has_node)

    async def _tools(self, figures: WindowFigures, window: _Window) -> None:
        call = window.tool_call_join()
        tool = RunStepToolCall.tool_ref
        failed = RunStepToolCall.status == "failed"
        code = func.coalesce(
            func.nullif(RunStepToolCall.error_code, ""), func.nullif(RunStep.error_code, ""), "unknown"
        )
        message = func.lower(
            func.coalesce(func.nullif(RunStepToolCall.error_message, ""), func.nullif(RunStep.error_message, ""), "")
        )
        timed_out = and_(failed, or_(func.lower(code).like("%timeout%"), message.like("%timeout%")))
        retries = case((RunStepToolCall.attempt_count > 1, RunStepToolCall.attempt_count - 1), else_=0)
        for tool_ref, count, failed_count, timeout_count, retry_count in await self._rows(
            window.step_select(
                tool,
                func.count(RunStep.id),
                func.sum(case((failed, 1), else_=0)),
                func.sum(case((timed_out, 1), else_=0)),
                func.coalesce(func.sum(retries), 0),
            )
            .join(RunStepToolCall, call)
            .where(window.steps())
            .group_by(tool)
        ):
            figures.tools[tool_ref] = {
                "call_count": int(count or 0),
                "failed_call_count": int(failed_count or 0),
                "timeout_count": int(timeout_count or 0),
                "retry_count": int(retry_count or 0),
                "p50_latency": 0,
                "error_codes": {},
                "agents": set(),
            }
        for tool_ref, error_code, count in await self._rows(
            window.step_select(tool, code, func.count(RunStep.id))
            .join(RunStepToolCall, call)
            .where(and_(window.steps(), failed))
            .group_by(tool, code)
        ):
            figures.tools[tool_ref]["error_codes"][error_code] = int(count or 0)

        bucket = window.bucket(RunStep.started_at)
        for index, count, failed_count in await self._rows(
            window.step_select(bucket, func.count(RunStep.id), func.sum(case((failed, 1), else_=0)))
            .join(RunStepToolCall, call)
            .where(window.steps())
            .group_by(bucket)
        ):
            row = figures.trend[window.bucket_key(index)]
            row["tool_count"] += int(count or 0)
            row["tool_failed_count"] += int(failed_count or 0)

        await self._group_medians(figures.tools, "p50_latency", tool, window.steps(), join_call=True)
        await self._group_agents(figures.tools, "agents", tool, window.steps(), join_call=True)
        figures.latest_by_tool = await self._latest_per_group(tool, window.steps(), join_call=True)

    async def _knowledge(self, figures: WindowFigures, window: _Window) -> None:
        metrics = RunStep.metrics_json
        knowledge_id = func.coalesce(json_text(metrics, "knowledge_id"), literal("unknown"))
        retrieval = and_(window.steps(), RunStep.step_type.in_(RETRIEVAL_STEP_TYPES))
        failed = RunStep.status == "failed"
        result_count = func.coalesce(json_int(metrics, "result_count"), 0)
        citation_count = func.coalesce(json_int(metrics, "citation_count"), 0)
        citations = case((citation_count != 0, citation_count), else_=result_count)
        score = json_float(metrics, "avg_score")
        scored = and_(score.is_not(None), result_count > 0)
        for key, count, failed_count, results, cited, score_sum, score_count in await self._rows(
            window.step_select(
                knowledge_id,
                func.count(RunStep.id),
                func.sum(case((failed, 1), else_=0)),
                func.coalesce(func.sum(result_count), 0),
                func.coalesce(func.sum(citations), 0),
                func.coalesce(func.sum(case((scored, score * result_count), else_=0.0)), 0.0),
                func.coalesce(func.sum(case((scored, result_count), else_=0)), 0),
            )
            .where(retrieval)
            .group_by(knowledge_id)
        ):
            entry = figures.knowledge.setdefault(key, _knowledge_entry())
            entry["query_count"] += int(count or 0)
            entry["failed_query_count"] += int(failed_count or 0)
            entry["result_count"] += int(results or 0)
            entry["citation_count"] += int(cited or 0)
            entry["score_sum"] += float(score_sum or 0.0)
            entry["score_count"] += int(score_count or 0)
        await self._group_agents(figures.knowledge, "agents", knowledge_id, retrieval)

        bucket = window.bucket(RunStep.started_at)
        for index, count, failed_count in await self._rows(
            window.step_select(bucket, func.count(RunStep.id), func.sum(case((failed, 1), else_=0)))
            .where(retrieval)
            .group_by(bucket)
        ):
            row = figures.trend[window.bucket_key(index)]
            row["retrieval_count"] += int(count or 0)
            row["retrieval_failed_count"] += int(failed_count or 0)

        # A knowledge run's failed step that is not a retrieval counts as a
        # failed query of the knowledge base the run is for.
        subject = func.coalesce(func.nullif(Run.subject_id, ""), literal("unknown"))
        failed_elsewhere = and_(
            window.steps(),
            RunStep.step_type.not_in(RETRIEVAL_STEP_TYPES),
            failed,
            _opaque(and_(Run.id.is_not(None), Run.subject_kind == "knowledge")),
        )
        for key, count in await self._rows(
            window.step_select(subject, func.count(RunStep.id)).where(failed_elsewhere).group_by(subject)
        ):
            entry = figures.knowledge.setdefault(key, _knowledge_entry())
            entry["query_count"] += int(count or 0)
            entry["failed_query_count"] += int(count or 0)

        latest = await self._latest_per_group(knowledge_id, retrieval, keep_time=True)
        for key, candidate in (await self._latest_per_group(subject, failed_elsewhere, keep_time=True)).items():
            current = latest.get(key)
            if current is None or _as_utc(candidate.started_at) > _as_utc(current.started_at):
                latest[key] = candidate
        window.latest_knowledge = latest

    async def _citations(self, figures: WindowFigures, window: _Window) -> None:
        latest = window.latest_knowledge
        rows = await self._rows(
            select(Response.output_json, Run.id, Run.subject_kind, Run.subject_id, Run.started_at)
            .join(Run, window.run_join(Response.run_id))
            .where(
                and_(
                    Response.tenant_id == self.ctx.tenant_id,
                    Response.workspace_id == self.ctx.workspace_id,
                    json_is_array(Response.output_json, "citations"),
                )
            )
        )
        for output, run_id, subject_kind, subject_id, started_at in rows:
            citations = (output or {}).get("citations") if isinstance(output, dict) else None
            if not isinstance(citations, list):
                continue
            counts: dict[str, int] = defaultdict(int)
            for citation in citations:
                knowledge_id = _citation_knowledge_id(citation)
                if knowledge_id:
                    counts[knowledge_id] += 1
                    current = latest.get(knowledge_id)
                    if current is None or _as_utc(started_at) > _as_utc(current.started_at):
                        latest[knowledge_id] = LatestRun(run_id, started_at)
            for knowledge_id, count in counts.items():
                entry = figures.knowledge.setdefault(knowledge_id, _knowledge_entry())
                if int(entry["query_count"]) <= 0:
                    entry["query_count"] += 1
                entry["result_count"] += count
                entry["citation_count"] += count
                if subject_kind == "agent" and subject_id:
                    entry["agents"].add(subject_id)
        figures.latest_by_knowledge = {key: item.run_id for key, item in latest.items()}

    # Shared group queries ----------------------------------------------------

    async def _group_medians(
        self,
        groups: dict[str, dict[str, Any]],
        field_name: str,
        key: ColumnElement[Any],
        condition: Any,
        *,
        join_call: bool = False,
    ) -> None:
        latency = json_int(RunStep.metrics_json, "latency_ms")
        query = self._current.step_select(
            key.label("key"),
            latency.label("value"),
            func.row_number().over(partition_by=key, order_by=latency).label("rank"),
            func.count().over(partition_by=key).label("total"),
        ).where(and_(condition, latency.is_not(None), latency != 0))
        if join_call:
            query = query.join(RunStepToolCall, self._current.tool_call_join())
        ranked = query.subquery()
        for group, value in await self._rows(
            select(ranked.c.key, ranked.c.value).where(ranked.c.rank == _median_rank(ranked.c.total))
        ):
            if group in groups:
                groups[group][field_name] = int(value)

    async def _group_agents(
        self,
        groups: dict[str, dict[str, Any]],
        field_name: str,
        key: ColumnElement[Any],
        condition: Any,
        *,
        join_call: bool = False,
    ) -> None:
        query = (
            self._current.step_select(key, Run.subject_id)
            .where(
                and_(
                    condition,
                    _opaque(
                        and_(Run.id.is_not(None), Run.subject_kind == "agent", Run.subject_id.is_not(None), Run.subject_id != "")
                    ),
                )
            )
            .distinct()
        )
        if join_call:
            query = query.join(RunStepToolCall, self._current.tool_call_join())
        for group, agent_id in await self._rows(query):
            if group in groups:
                groups[group][field_name].add(agent_id)

    async def _latest_per_group(
        self,
        key: ColumnElement[Any],
        condition: Any,
        *,
        from_steps: bool = True,
        join_call: bool = False,
        keep_time: bool = False,
    ) -> Any:
        """The latest run in the window per group: its id, or with ``keep_time`` its start too."""

        ranked_columns = (
            key.label("key"),
            Run.id.label("run_id"),
            Run.started_at.label("started_at"),
            func.row_number().over(partition_by=key, order_by=(Run.started_at.desc(), Run.id.desc())).label("rank"),
        )
        if from_steps:
            query = self._current.step_select(*ranked_columns).where(and_(condition, _opaque(Run.id.is_not(None))))
            if join_call:
                query = query.join(RunStepToolCall, self._current.tool_call_join())
        else:
            query = select(*ranked_columns).where(condition)
        ranked = query.subquery()
        rows = await self._rows(
            select(ranked.c.key, ranked.c.run_id, ranked.c.started_at).where(ranked.c.rank == 1)
        )
        if keep_time:
            return {group: LatestRun(run_id, started_at) for group, run_id, started_at in rows}
        return {group: run_id for group, run_id, _ in rows}


class _Window:
    """One workspace's window: its scope, bounds and buckets, as SQL."""

    mainline_modes = ("agent", "workflow", "knowledge", "chat", "response", "gateway")

    def __init__(self, ctx: RequestContext, start: datetime, end: datetime, bucket: timedelta) -> None:
        self.ctx = ctx
        self.start = start
        self.end = end
        self.bucket_seconds = max(1, int(bucket.total_seconds()))
        self.start_epoch = _as_utc(start).timestamp()
        self.latest_knowledge: dict[str, LatestRun] = {}

    def runs(self) -> Any:
        return and_(
            Run.tenant_id == self.ctx.tenant_id,
            Run.workspace_id == self.ctx.workspace_id,
            Run.started_at >= self.start,
            Run.started_at <= self.end,
        )

    def steps(self) -> Any:
        return and_(
            RunStep.tenant_id == self.ctx.tenant_id,
            RunStep.workspace_id == self.ctx.workspace_id,
            RunStep.started_at >= self.start,
            RunStep.started_at <= self.end,
        )

    def run_join(self, run_id: Any) -> Any:
        """Join a row to its run, by key, when that run started in the window."""

        return and_(Run.id == run_id, _opaque(self.runs()))

    def tool_call_join(self) -> Any:
        """Join a step to its tool call record, by key, within the workspace."""

        return and_(
            RunStepToolCall.run_step_id == RunStep.id,
            _opaque(
                and_(
                    RunStepToolCall.tenant_id == self.ctx.tenant_id,
                    RunStepToolCall.workspace_id == self.ctx.workspace_id,
                )
            ),
        )

    def step_select(self, *columns: Any) -> Any:
        """Steps, each with its run when the run started in the window, as the dashboard counts them."""

        return select(*columns).select_from(RunStep).outerjoin(Run, self.run_join(RunStep.run_id))

    def bucket(self, column: Any) -> Any:
        return seconds_since(column, literal(self.start_epoch)) // _int(self.bucket_seconds)

    def bucket_key(self, index: Any) -> str:
        offset = int(index or 0) * self.bucket_seconds
        return to_iso8601(self.start + timedelta(seconds=offset)) or ""

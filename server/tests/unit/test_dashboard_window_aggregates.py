"""The observe dashboard's window figures, aggregated in the database.

These pin what the grouped queries read, the same way the dashboard read it
when it loaded every row: metrics from a step's JSON, medians, buckets, the
run a step counts under, and which failed run names an agent's last error.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.kernel.runtime.db.models.runs import Run, RunStep, RunStepToolCall
from app.modules.observe.application.dashboard_service import ObserveDashboardService
from app.modules.observe.infra.dashboard_aggregates import DashboardAggregates
from app.modules.observe.infra.dashboard_sql import json_float, json_int, json_text
from app.modules.observe.infra.repository import ApprovalRepository

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _run(ctx, run_id: str, *, minutes_ago: int, status: str = "succeeded", **fields) -> Run:
    return Run(
        id=run_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        mode="agent",
        status=status,
        started_at=NOW - timedelta(minutes=minutes_ago),
        **fields,
    )


def _step(ctx, step_id: str, run_id: str, *, minutes_ago: int, **fields) -> RunStep:
    fields.setdefault("step_type", "workflow_node")
    fields.setdefault("status", "succeeded")
    return RunStep(
        id=step_id,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        run_id=run_id,
        started_at=NOW - timedelta(minutes=minutes_ago),
        **fields,
    )


async def _collect(async_db, ctx):
    return await DashboardAggregates(async_db, ctx).collect(start=NOW - HOUR, end=NOW, bucket=timedelta(minutes=10))


async def test_metrics_are_read_from_json_the_way_the_dashboard_read_them(async_db, ctx) -> None:
    values = {
        "number": {"latency_ms": 12.9, "avg_score": 0.5, "knowledge_id": "k1"},
        "digits": {"latency_ms": " 40 ", "avg_score": "0.5", "knowledge_id": ""},
        "boolean": {"latency_ms": True, "knowledge_id": 7},
        "words": {"latency_ms": "fast"},
        "missing": {},
    }
    for name, metrics in values.items():
        async_db.add(_step(ctx, f"rs_{name}", "run_x", minutes_ago=5, metrics_json=metrics))
    await async_db.commit()

    column = RunStep.metrics_json
    rows = (
        await async_db.execute(
            select(
                RunStep.id,
                json_int(column, "latency_ms"),
                json_float(column, "avg_score"),
                json_text(column, "knowledge_id"),
            )
        )
    ).all()
    read = {row[0]: tuple(row[1:]) for row in rows}

    assert read == {
        "rs_number": (12, 0.5, "k1"),
        "rs_digits": (40, None, None),
        "rs_boolean": (1, None, None),
        "rs_words": (None, None, None),
        "rs_missing": (None, None, None),
    }


async def test_a_median_is_the_value_at_half_rounded_to_even(async_db, ctx) -> None:
    """round((n - 1) / 2) with Python's rounding: n=2 takes the lower, n=4 the third."""

    async_db.add(_run(ctx, "run_1", minutes_ago=30))
    groups = {"one": [7], "two": [10, 20], "three": [3, 1, 2], "four": [40, 10, 30, 20], "six": [6, 1, 5, 2, 4, 3]}
    for node, latencies in groups.items():
        for index, latency in enumerate(latencies):
            async_db.add(
                _step(ctx, f"rs_{node}_{index}", "run_1", minutes_ago=20, node_id=node, metrics_json={"latency_ms": latency})
            )
    async_db.add(_step(ctx, "rs_zero", "run_1", minutes_ago=20, node_id="two", metrics_json={"latency_ms": 0}))
    await async_db.commit()

    figures = await _collect(async_db, ctx)

    medians = {node: entry["p50_latency"] for node, entry in figures.workflow.items()}
    assert medians == {"one": 7, "two": 10, "three": 2, "four": 30, "six": 3}
    assert figures.workflow["two"]["step_count"] == 3, "a zero latency counts the step, not the median"


async def test_a_step_counts_under_its_run_only_if_the_run_started_in_the_window(async_db, ctx) -> None:
    async_db.add(_run(ctx, "run_old", minutes_ago=180, subject_kind="agent", subject_id="agt_old"))
    async_db.add(_run(ctx, "run_new", minutes_ago=30, subject_kind="agent", subject_id="agt_new"))
    for run_id in ("run_old", "run_new"):
        async_db.add(
            _step(ctx, f"rs_{run_id}", run_id, minutes_ago=10, step_type="tool", status="failed", node_id="n1")
        )
        async_db.add(
            RunStepToolCall(
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                run_id=run_id,
                run_step_id=f"rs_{run_id}",
                tool_call_id=f"call_{run_id}",
                idempotency_key=f"idem_{run_id}",
                request_hash="h",
                tool_ref="tool:function:x",
                status="failed",
                attempt_count=3,
                error_message="read timeout",
            )
        )
    await async_db.commit()

    figures = await _collect(async_db, ctx)

    tool = figures.tools["tool:function:x"]
    assert (tool["call_count"], tool["failed_call_count"], tool["timeout_count"], tool["retry_count"]) == (2, 2, 2, 4)
    assert tool["error_codes"] == {"unknown": 2}
    assert tool["agents"] == {"agt_new"}, "a step of a run from before the window has no agent"
    assert figures.workflow["n1"]["affected_agents"] == {"agt_new"}
    assert figures.latest_by_tool == {"tool:function:x": "run_new"}
    assert figures.sampled_run_count == 2
    assert figures.run_count == 1


async def test_a_tool_step_without_its_call_record_is_a_contract_violation(async_db, ctx) -> None:
    async_db.add(_run(ctx, "run_1", minutes_ago=30))
    async_db.add(_step(ctx, "rs_orphan", "run_1", minutes_ago=10, step_type="tool"))
    await async_db.commit()

    with pytest.raises(Exception) as raised:
        await _collect(async_db, ctx)

    assert getattr(raised.value, "code", None) == "RUNTIME_CONTRACT_VIOLATION"


async def test_an_agents_last_error_is_its_latest_failed_runs(async_db, ctx, monkeypatch) -> None:
    import app.modules.observe.application.dashboard_service as dashboard_module

    monkeypatch.setattr(dashboard_module, "utc_now", lambda: NOW)
    agent = {"subject_kind": "agent", "subject_id": "agt_1"}
    async_db.add(_run(ctx, "run_a", minutes_ago=50, status="failed", error_message="first failure", **agent))
    async_db.add(_run(ctx, "run_b", minutes_ago=20, status="failed", error_code="E_LATEST", **agent))
    async_db.add(_run(ctx, "run_c", minutes_ago=5, **agent))
    await async_db.commit()

    dashboard = await ObserveDashboardService(async_db, ctx, ApprovalRepository(async_db, ctx)).build_dashboard(
        range_label="1h"
    )

    row = dashboard.section.rows[0]
    assert (row["id"], row["last_error"], row["latest_run_id"]) == ("agt_1", "E_LATEST", "run_c")
    assert row["run_count"] == 3 and row["failed_run_count"] == 2

""" router

Run API routes (FastAPI).
"""

import hashlib
import re
from datetime import datetime
from urllib.parse import quote

import orjson
from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.permissions import require_workspace_read_ctx
from app.api.v1.run.dependencies import get_run_artifact_storage, get_run_service
from app.api.v1.run.handlers import RunHandlers
from app.api.v1.workflow.dependencies import get_workflow_service
from app.api.v1.workflow.streaming import SSEHandlers
from app.infra.db.pagination import PaginatedResponse
from app.infra.db.session import get_async_db
from app.kernel.contracts.context import RequestContext
from app.kernel.ports.storage.interface import StoragePort
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.runs.cost_queries import CostEntryFilter
from app.kernel.runtime.runs.knowledge_redaction import redact_knowledge
from app.kernel.runtime.runs.otlp import build_trace_export, load_trace
from app.kernel.runtime.runs.schemas import (
    CostGroupBy,
    CostPricingStatus,
    CostReconciliationResponse,
    RunAuditLogResponse,
    RunCostByModelResponse,
    RunCostByModeResponse,
    RunCostByProviderResponse,
    RunCostBySubjectResponse,
    RunCostDailyResponse,
    RunCostEntryResponse,
    RunCostSummaryResponse,
    RunDetailResponse,
    RunResponse,
    RunStepMetricsSummaryResponse,
    RunStepResponse,
    RunToolInvocationResponse,
    RunWindowSummaryResponse,
)
from app.kernel.runtime.runs.service import RunService
from app.modules.observe.application.evidence import (
    EVIDENCE_VERSION,
    RunEvidenceService,
)
from app.modules.observe.application.evidence_signing import evidence_signer
from app.modules.workflow.application.service import WorkflowService

router = APIRouter()


class _CostFilterParams:
    """Query parameters shared by the cost entry list and the reconciliation summary."""

    def __init__(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
        run_id: str | None = None,
        api_key_id: str | None = None,
        user_id: str | None = None,
        source: str | None = None,
        model_ref: str | None = None,
        provider_slug: str | None = None,
        tool_ref: str | None = None,
        source_port: str | None = None,
        operation: str | None = None,
        currency: str | None = None,
        pricing_status: CostPricingStatus | None = None,
        upstream_id: str | None = None,
        upstream_request_id: str | None = None,
    ) -> None:
        self.values = {
            "since": since,
            "until": until,
            "run_id": run_id,
            "api_key_id": api_key_id,
            "user_id": user_id,
            "source": source,
            "model_ref": model_ref,
            "provider_slug": provider_slug,
            "tool_ref": tool_ref,
            "source_port": source_port,
            "operation": operation,
            "currency": currency,
            "pricing_status": pricing_status,
            "upstream_id": upstream_id,
            "upstream_request_id": upstream_request_id,
        }

    def filter(self, *, until_inclusive: bool) -> CostEntryFilter:
        return CostEntryFilter(until_inclusive=until_inclusive, **self.values)


@router.get("/costs/entries", response_model=PaginatedResponse[RunCostEntryResponse])
async def list_cost_entries(
    params: _CostFilterParams = Depends(),
    page_token: str | None = None,
    page_size: int = 200,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """List per-run cost entries for incremental billing sync.

    Filters narrow by the run's API key, principal and source and by the
    entry's model, provider, tool, port, operation, currency and pricing
    status; ``until`` is inclusive here. Each entry carries its pricing
    status and, when unpriced, the reason.
    """
    handlers = RunHandlers(service)
    return await handlers.list_cost_entries(
        ctx,
        filters=params.filter(until_inclusive=True),
        page_token=page_token,
        page_size=page_size,
    )


@router.get("/costs/reconciliation", response_model=CostReconciliationResponse)
async def reconcile_costs(
    params: _CostFilterParams = Depends(),
    group_by: CostGroupBy | None = None,
    _: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """The ledger's side of a bill check for a half-open window ``[since, until)``.

    Answers the priced total per currency (with the estimated part apart),
    the entries per pricing status, why unpriced entries went unpriced, and,
    with ``group_by``, the same per model, provider, tool, API key, principal,
    source, operation or day.
    """
    return await service.reconcile_costs(params.filter(until_inclusive=False), group_by=group_by)


@router.get("/summary/window", response_model=RunWindowSummaryResponse)
async def summarize_run_window(
    since: datetime | None = None,
    until: datetime | None = None,
    include_sandbox: bool = False,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Summarize run outcomes and spend for a window in one call."""
    handlers = RunHandlers(service)
    return await handlers.summarize_run_window(
        ctx,
        since=since,
        until=until,
        include_sandbox=include_sandbox,
    )


@router.get("/tools/invocations", response_model=list[RunToolInvocationResponse])
async def summarize_tool_invocations(
    since: datetime | None = None,
    until: datetime | None = None,
    include_sandbox: bool = False,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Count governed tool invocations per tool inside a window."""
    handlers = RunHandlers(service)
    return await handlers.summarize_tool_invocations(
        ctx,
        since=since,
        until=until,
        include_sandbox=include_sandbox,
    )


@router.get("/costs/summary", response_model=RunCostSummaryResponse)
async def summarize_costs(
    mode: str | None = None,
    kind: str | None = None,
    subject_kind: str | None = None,
    subject_id: str | None = None,
    subject_version_id: str | None = None,
    status: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    source: str | None = None,
    api_key_id: str | None = None,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Summarize run costs."""
    handlers = RunHandlers(service)
    return await handlers.summarize_costs(
        ctx,
        mode=mode,
        kind=kind,
        subject_kind=subject_kind,
        subject_id=subject_id,
        subject_version_id=subject_version_id,
        status=status,
        started_after=started_after,
        started_before=started_before,
        source=source,
        api_key_id=api_key_id,
    )


@router.get("/costs/by-day", response_model=list[RunCostDailyResponse])
async def summarize_costs_by_day(
    mode: str | None = None,
    kind: str | None = None,
    subject_kind: str | None = None,
    subject_id: str | None = None,
    subject_version_id: str | None = None,
    status: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    source: str | None = None,
    api_key_id: str | None = None,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Summarize run costs by day."""
    handlers = RunHandlers(service)
    return await handlers.summarize_costs_by_day(
        ctx,
        mode=mode,
        kind=kind,
        subject_kind=subject_kind,
        subject_id=subject_id,
        subject_version_id=subject_version_id,
        status=status,
        started_after=started_after,
        started_before=started_before,
        source=source,
        api_key_id=api_key_id,
    )


@router.get("/costs/by-subject", response_model=list[RunCostBySubjectResponse])
async def summarize_costs_by_subject(
    mode: str | None = None,
    kind: str | None = None,
    subject_kind: str | None = None,
    subject_id: str | None = None,
    subject_version_id: str | None = None,
    status: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    source: str | None = None,
    api_key_id: str | None = None,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Summarize run costs by subject version."""
    handlers = RunHandlers(service)
    return await handlers.summarize_costs_by_subject(
        ctx,
        mode=mode,
        kind=kind,
        subject_kind=subject_kind,
        subject_id=subject_id,
        subject_version_id=subject_version_id,
        status=status,
        started_after=started_after,
        started_before=started_before,
        source=source,
        api_key_id=api_key_id,
    )


@router.get("/costs/by-mode", response_model=list[RunCostByModeResponse])
async def summarize_costs_by_mode(
    mode: str | None = None,
    subject_kind: str | None = None,
    subject_id: str | None = None,
    subject_version_id: str | None = None,
    status: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    kind: str | None = None,
    source: str | None = None,
    api_key_id: str | None = None,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Summarize run costs by mode."""
    handlers = RunHandlers(service)
    return await handlers.summarize_costs_by_mode(
        ctx,
        mode=mode,
        subject_kind=subject_kind,
        subject_id=subject_id,
        subject_version_id=subject_version_id,
        status=status,
        started_after=started_after,
        started_before=started_before,
        kind=kind,
        source=source,
        api_key_id=api_key_id,
    )


@router.get("/costs/by-provider", response_model=list[RunCostByProviderResponse])
async def summarize_costs_by_provider(
    mode: str | None = None,
    kind: str | None = None,
    subject_kind: str | None = None,
    subject_id: str | None = None,
    subject_version_id: str | None = None,
    status: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    source: str | None = None,
    api_key_id: str | None = None,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Summarize run costs by provider."""
    handlers = RunHandlers(service)
    return await handlers.summarize_costs_by_provider(
        ctx,
        mode=mode,
        kind=kind,
        subject_kind=subject_kind,
        subject_id=subject_id,
        subject_version_id=subject_version_id,
        status=status,
        started_after=started_after,
        started_before=started_before,
        source=source,
        api_key_id=api_key_id,
    )


@router.get("/costs/by-model", response_model=list[RunCostByModelResponse])
async def summarize_costs_by_model(
    mode: str | None = None,
    kind: str | None = None,
    subject_kind: str | None = None,
    subject_id: str | None = None,
    subject_version_id: str | None = None,
    status: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    source: str | None = None,
    api_key_id: str | None = None,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Summarize run costs by model."""
    handlers = RunHandlers(service)
    return await handlers.summarize_costs_by_model(
        ctx,
        mode=mode,
        kind=kind,
        subject_kind=subject_kind,
        subject_id=subject_id,
        subject_version_id=subject_version_id,
        status=status,
        started_after=started_after,
        started_before=started_before,
        source=source,
        api_key_id=api_key_id,
    )


@router.get("", response_model=PaginatedResponse[RunResponse])
async def list_runs(
    mode: str | None = None,
    kind: str | None = None,
    subject_kind: str | None = None,
    subject_id: str | None = None,
    subject_version_id: str | None = None,
    status: str | None = None,
    trace_id: str | None = None,
    user_id: str | None = None,
    source: str | None = None,
    api_key_id: str | None = None,
    session_id: str | None = None,
    end_user_id: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    include_observe_summary: bool = False,
    has_tool_call: bool | None = None,
    has_citation: bool | None = None,
    has_audit: bool | None = None,
    page_token: str | None = None,
    page_size: int = 20,
    with_total: bool = False,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """List runs."""
    handlers = RunHandlers(service)
    return await handlers.list_runs(
        ctx,
        mode=mode,
        kind=kind,
        subject_kind=subject_kind,
        subject_id=subject_id,
        subject_version_id=subject_version_id,
        status=status,
        trace_id=trace_id,
        user_id=user_id,
        source=source,
        api_key_id=api_key_id,
        session_id=session_id,
        end_user_id=end_user_id,
        started_after=started_after,
        started_before=started_before,
        include_observe_summary=include_observe_summary,
        has_tool_call=has_tool_call,
        has_citation=has_citation,
        has_audit=has_audit,
        page_token=page_token,
        page_size=page_size,
        with_total=with_total,
    )


@router.get("/export", response_class=Response)
async def export_runs_csv(
    mode: str | None = None,
    kind: str | None = None,
    subject_kind: str | None = None,
    subject_id: str | None = None,
    subject_version_id: str | None = None,
    status: str | None = None,
    trace_id: str | None = None,
    user_id: str | None = None,
    source: str | None = None,
    api_key_id: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    limit: int = 1000,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
) -> Response:
    """Export runs as CSV."""
    handlers = RunHandlers(service)
    csv_content = await handlers.export_runs_csv(
        ctx,
        mode=mode,
        kind=kind,
        subject_kind=subject_kind,
        subject_id=subject_id,
        subject_version_id=subject_version_id,
        status=status,
        trace_id=trace_id,
        user_id=user_id,
        source=source,
        api_key_id=api_key_id,
        started_after=started_after,
        started_before=started_before,
        limit=limit,
    )
    headers = {"Content-Disposition": "attachment; filename=runs.csv"}
    return Response(content=csv_content, media_type="text/csv", headers=headers)


@router.get("/steps/metrics", response_model=list[RunStepMetricsSummaryResponse])
async def summarize_step_metrics(
    run_id: str | None = None,
    trace_id: str | None = None,
    step_id: str | None = None,
    step_type: str | None = None,
    status: str | None = None,
    node_id: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    ended_after: datetime | None = None,
    ended_before: datetime | None = None,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Summarize run step metrics by type and status."""
    handlers = RunHandlers(service)
    return await handlers.summarize_step_metrics(
        ctx,
        run_id=run_id,
        trace_id=trace_id,
        step_id=step_id,
        step_type=step_type,
        status=status,
        node_id=node_id,
        started_after=started_after,
        started_before=started_before,
        ended_after=ended_after,
        ended_before=ended_before,
    )


@router.get("/steps", response_model=PaginatedResponse[RunStepResponse])
async def list_steps(
    run_id: str | None = None,
    trace_id: str | None = None,
    step_id: str | None = None,
    step_type: str | None = None,
    status: str | None = None,
    node_id: str | None = None,
    started_after: datetime | None = None,
    started_before: datetime | None = None,
    ended_after: datetime | None = None,
    ended_before: datetime | None = None,
    page_token: str | None = None,
    page_size: int = 20,
    with_total: bool = False,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """List run steps."""
    handlers = RunHandlers(service)
    return await handlers.list_steps(
        ctx,
        run_id=run_id,
        trace_id=trace_id,
        step_id=step_id,
        step_type=step_type,
        status=status,
        node_id=node_id,
        started_after=started_after,
        started_before=started_before,
        ended_after=ended_after,
        ended_before=ended_before,
        page_token=page_token,
        page_size=page_size,
        with_total=with_total,
    )


@router.get("/audits", response_model=PaginatedResponse[RunAuditLogResponse])
async def list_audits(
    run_id: str | None = None,
    step_id: str | None = None,
    step_type: str | None = None,
    gateway_type: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    actor_user_id: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    outcome: str | None = None,
    page_token: str | None = None,
    page_size: int = 50,
    with_total: bool = False,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """List audit logs derived from run steps.

    Actor, object and outcome narrow the same ledger the run detail reads, so
    "what did this person do" and "what happened to this object" are one query
    each rather than a page of rows filtered by eye.
    """
    handlers = RunHandlers(service)
    return await handlers.list_audits(
        ctx,
        run_id=run_id,
        step_id=step_id,
        step_type=step_type,
        gateway_type=gateway_type,
        since=since,
        until=until,
        actor_user_id=actor_user_id,
        resource_type=resource_type,
        resource_id=resource_id,
        outcome=outcome,
        page_token=page_token,
        page_size=page_size,
        with_total=with_total,
    )


@router.get("/trace/{trace_id}", response_model=PaginatedResponse[RunResponse])
async def list_runs_by_trace(
    trace_id: str,
    page_token: str | None = None,
    page_size: int = 20,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """List runs by trace id."""
    handlers = RunHandlers(service)
    return await handlers.list_runs(
        ctx,
        trace_id=trace_id,
        page_token=page_token,
        page_size=page_size,
    )


@router.get("/trace/{trace_id}/otlp", response_class=Response)
async def export_trace_otlp(
    trace_id: str,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    db: AsyncSession = Depends(get_async_db),
) -> Response:
    """The trace's runs and steps as an OTLP/JSON ``ExportTraceServiceRequest``:
    identifiers, kinds, statuses, timings and numeric metrics, never content."""

    runs, steps = await load_trace(db, ctx, trace_id)
    document = build_trace_export(
        trace_id, runs, steps, tenant_id=ctx.tenant_id, workspace_id=ctx.workspace_id
    )
    db.add(
        AuditEvent(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            event_type="trace.otlp_exported",
            resource_type="trace",
            resource_id=trace_id,
            operation="export",
            actor_user_id=ctx.user_id,
            trace_id=ctx.trace_id,
            outcome="allowed",
            scope="workspace",
            payload_json={"runs": len(runs), "spans": len(runs) + len(steps)},
        )
    )
    await db.commit()
    # The stored id names the file; anything a filename cannot hold is replaced.
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", trace_id)
    return Response(
        content=orjson.dumps(document),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="trace-{safe_id}.otlp.json"',
            "Cache-Control": "no-store",
        },
    )


class EvidenceSigningKeyResponse(BaseModel):
    """The public half of the key that signs this deployment's evidence bundles."""

    algorithm: str
    key_id: str
    public_key: str
    """The raw Ed25519 public key, base64."""
    public_key_pem: str
    source: str
    """``configured`` (EVIDENCE_SIGNING_KEY) or ``derived`` (from SECRET_KEY)."""


@router.get("/evidence/signing-key", response_model=EvidenceSigningKeyResponse)
async def get_evidence_signing_key(
    ctx: RequestContext = Depends(require_workspace_read_ctx),
) -> EvidenceSigningKeyResponse:
    """The key a bundle's ``manifest.sig`` verifies against."""

    del ctx
    return EvidenceSigningKeyResponse(**evidence_signer().public_description())


@router.get("/{run_id}/stream")
async def stream_run(
    run_id: str,
    last_event_id: str | None = None,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: WorkflowService = Depends(get_workflow_service),
):
    """Stream run events and replay missed steps when possible."""
    handlers = SSEHandlers(service)

    async def generate():
        async for chunk in handlers.stream_run(ctx, run_id, last_event_id=last_event_id):
            yield chunk

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{run_id}/artifacts/{artifact_id}/content", response_class=Response)
async def download_run_artifact(
    run_id: str,
    artifact_id: str,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
    storage: StoragePort = Depends(get_run_artifact_storage),
):
    """Download governed Run artifact content without exposing its storage key."""

    artifact = await service.get_artifact(run_id, artifact_id)
    content = await storage.get(artifact.storage_key)
    metadata = artifact.meta_json or {}
    if metadata.get("kind") == "tool_result":
        # A stored tool result: knowledge the reader may no longer read is left out.
        try:
            stored = orjson.loads(content)
        except orjson.JSONDecodeError:
            stored = None
        if isinstance(stored, dict):
            redacted = await redact_knowledge(service.db, ctx, stored)
            if redacted is not stored:
                content = orjson.dumps(redacted)
    filename = str(metadata.get("name") or metadata.get("filename") or artifact.id)
    encoded_filename = quote(filename, safe="")
    return Response(
        content=content,
        media_type=artifact.mime or "application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{run_id}/evidence", response_class=Response)
async def download_run_evidence(
    run_id: str,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    db: AsyncSession = Depends(get_async_db),
) -> Response:
    """The run's evidence bundle: a zip of its ledger records and governance
    evidence with SHA-256 sums, holding no more content than the workspace
    records."""

    bundle = await RunEvidenceService(db, ctx).build(run_id)
    digest = hashlib.sha256(bundle.content).hexdigest()
    # Not attached to the run: a later bundle of the same run must not change
    # because this one was downloaded.
    db.add(
        AuditEvent(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            event_type="run.evidence_exported",
            resource_type="run",
            resource_id=run_id,
            operation="export",
            actor_user_id=ctx.user_id,
            trace_id=ctx.trace_id,
            outcome="allowed",
            scope="workspace",
            payload_json={"sha256": digest, "bytes": len(bundle.content), "version": EVIDENCE_VERSION},
        )
    )
    await db.commit()
    return Response(
        content=bundle.content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{bundle.filename}"',
            "X-SOIT-Evidence-SHA256": digest,
            "Cache-Control": "no-store",
        },
    )


@router.get("/{run_id}", response_model=RunDetailResponse)
async def get_run(
    run_id: str,
    include_steps: bool = True,
    include_artifacts: bool = True,
    include_cost: bool = True,
    ctx: RequestContext = Depends(require_workspace_read_ctx),
    service: RunService = Depends(get_run_service),
):
    """Get run detail."""
    handlers = RunHandlers(service)
    return await handlers.get_run(
        ctx,
        run_id,
        include_steps=include_steps,
        include_artifacts=include_artifacts,
        include_cost=include_cost,
    )

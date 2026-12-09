"""Trace writer: authoritative run/step/cost rows in the request DB transaction.

Only facts with exactly-once consumers go through the outbox: ``run.created``,
terminal ``run.status.updated`` and ``cost.recorded``. Step lifecycle and
intermediate run transitions are observed in-process (trace span, OTel export,
Prometheus) and announced on the optional best-effort ``event_bus``.
"""

import asyncio
import logging
import re
from datetime import UTC
from decimal import Decimal
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm.attributes import set_committed_value
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.background import spawn
from app.kernel.commons.ids import (
    generate_artifact_id,
    generate_run_id,
    generate_step_id,
    generate_ulid,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.events.bus import Event, EventBus
from app.kernel.events.envelope import DomainEventEnvelope
from app.kernel.events.outbox_repo import OutboxRepository
from app.kernel.events.publisher import OutboxPublisher
from app.kernel.observe.context import (
    set_run_context,
    set_step_context,
)
from app.kernel.observe.event_types import ObserveEventType
from app.kernel.observe.execution_metrics import (
    observe_run_status_transition,
    observe_step_created,
    observe_step_status_transition,
)
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import Run, RunArtifact, RunCostEntry, RunStep
from app.kernel.runtime.runs.content_capture import (
    CAPTURE_FULL,
    CAPTURE_METADATA_ONLY,
    CAPTURE_MODES,
    ContentCapture,
    lookup_workspace_capture,
)
from app.kernel.runtime.runs.events import RunEventType
from app.kernel.runtime.status import (
    RuntimeTransitionError,
    validate_run_transition,
    validate_step_transition,
)

logger = logging.getLogger(__name__)


def _capture_mode(value: str | None) -> str:
    """A known mode, or the one that keeps least for anything else."""
    if value is None:
        return CAPTURE_FULL
    return value if value in CAPTURE_MODES else CAPTURE_METADATA_ONLY


def _json_safe(value: Any) -> Any:
    """Return a deterministic JSON-compatible copy of pricing evidence."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _build_pricing_snapshot(
    *,
    snapshot: dict[str, Any] | None,
    billing_basis: str,
    billed_quantity: Decimal,
    currency: str | None,
    amount: Decimal | None,
    provider: str | None,
    provider_id: str | None,
    provider_slug: str | None,
    provider_kind: str | None,
    model_ref: str | None,
    upstream_model: str | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    total_tokens: int | None,
    latency_ms: int | None = None,
) -> dict[str, Any]:
    """Complete the immutable pricing snapshot required on every cost row."""
    result = _json_safe(snapshot or {})
    if not isinstance(result, dict):
        result = {}

    result.setdefault("schema_version", 1)
    result.setdefault("source", "runtime")
    # Whether the row is priced is what its amount says, whatever a caller's
    # snapshot claims; an unpriced row says why, so it is never read as free.
    result["priced"] = amount is not None
    if amount is None:
        result.setdefault("reason", "no_price_source")
    result.setdefault("billing_basis", billing_basis)
    result.setdefault("billing_unit", billing_basis)
    result.setdefault("unit_size", 1)
    result.setdefault("rates", {})
    result.setdefault("configured_pricing", {})

    model = result.get("model")
    if not isinstance(model, dict):
        model = {}
    model.setdefault("requested", model_ref)
    model.setdefault("resolved", model_ref)
    model.setdefault("upstream", upstream_model)
    result["model"] = model

    provider_snapshot = result.get("provider")
    if not isinstance(provider_snapshot, dict):
        provider_snapshot = {}
    provider_snapshot.setdefault("name", provider)
    provider_snapshot.setdefault("id", provider_id)
    provider_snapshot.setdefault("slug", provider_slug)
    provider_snapshot.setdefault("kind", provider_kind)
    result["provider"] = provider_snapshot

    quantities = result.get("quantities")
    if not isinstance(quantities, dict):
        quantities = {}
    quantities.setdefault("quantity", format(billed_quantity, "f"))
    if prompt_tokens is not None:
        quantities.setdefault("prompt_tokens", prompt_tokens)
    if completion_tokens is not None:
        quantities.setdefault("completion_tokens", completion_tokens)
    if total_tokens is not None:
        quantities.setdefault("total_tokens", total_tokens)
    if latency_ms is not None:
        quantities.setdefault("latency_ms", latency_ms)
    result["quantities"] = quantities

    result["currency"] = currency
    result["amount"] = format(amount, "f") if amount is not None else None
    return result


_TERMINAL_RUN_STATUSES = frozenset({"succeeded", "failed", "canceled", "expired"})


class TraceWriter:
    """Write trace data to database and object storage.

    Every method that touches the database is a coroutine. Outbox rows are
    staged synchronously (they are only `session.add`) and flushed together
    with the business write they belong to.
    """

    def __init__(
        self,
        db: AsyncSession,
        ctx: RequestContext,
        event_bus: EventBus | None = None,
        sandbox: bool = False,
    ):
        """Initialize trace writer.

        Args:
            db: Database session.
            ctx: Request context.
            event_bus: Optional event bus for trace events.
            sandbox: Mark every run this writer creates as a rehearsal.
        """
        self.db = db
        self.ctx = ctx
        self.event_bus = event_bus
        self.sandbox = sandbox
        self._capture: ContentCapture | None = (
            ContentCapture(_capture_mode(ctx.content_capture))
            if getattr(ctx, "content_capture", None) is not None
            else None
        )

    async def content_capture(self) -> ContentCapture:
        """What this writer keeps of content, resolved once per writer.

        A request context carries the mode from authentication. A context a
        worker built itself does not, and the workspace setting is read on
        this writer's own session; if that read fails, content is withheld
        rather than kept against the workspace's wishes.
        """
        if self._capture is None:
            self._capture = ContentCapture(await self._lookup_capture_mode())
        return self._capture

    async def _lookup_capture_mode(self) -> str:
        session = self.db if isinstance(self.db, AsyncSession) else None
        return await lookup_workspace_capture(session, self.ctx.tenant_id, self.ctx.workspace_id)

    async def release_before_wait(self) -> None:
        """Commit what is staged before a long wait on an external provider.

        A step marked running and left in an open transaction pins one pooled
        connection for the whole model or tool round trip, so the pool, not
        memory, would cap how many executions can wait at once. Committing
        here makes the running step durable (it is running) and hands the
        connection back until the next write.

        A streamed model call commits the same way once it has settled, so
        its final step and cost outlive a caller that later rolls back.
        """
        commit = getattr(self.db, "commit", None)
        if commit is not None:
            await commit()

    def _emit_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        run_id: str | None = None,
        key: str | None = None,
    ) -> None:
        """Emit a trace event without affecting DB writes.

        Run-scoped events route under ``run:<id>`` unless the caller names a
        key, so a tailer of one run is found by lookup on the bus.
        """
        if not self.event_bus:
            return

        if key is None and run_id:
            key = f"run:{run_id}"
        event = Event(
            id=generate_ulid(),
            type=event_type,
            payload=payload,
            created_at=utc_now(),
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            run_id=run_id,
            trace_id=getattr(self.ctx, "trace_id", None),
            key=key,
        )

        try:
            publish_sync = getattr(self.event_bus, "publish_sync", None)
            if callable(publish_sync):
                publish_sync(event)
                return

            try:
                spawn(self.event_bus.publish(event))
                return
            except RuntimeError:
                asyncio.run(self.event_bus.publish(event))
        except Exception:
            return

    def emit_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        run_id: str | None = None,
        key: str | None = None,
    ) -> None:
        """Emit a best-effort runtime notification after durable state is committed."""

        self._emit_event(event_type, payload, run_id=run_id, key=key)

    def _in_scope(self, row: Any) -> bool:
        return row.tenant_id == self.ctx.tenant_id and row.workspace_id == self.ctx.workspace_id

    async def create_run(
        self,
        mode: str,
        *,
        kind: str | None = None,
        subject_kind: str | None = None,
        subject_id: str | None = None,
        subject_version_id: str | None = None,
        input_summary: str | None = None,
        run_id: str | None = None,
        request_id: str | None = None,
        parent_run_id: str | None = None,
        source_run_id: str | None = None,
        attempt_no: int = 1,
        sandbox: bool | None = None,
        source: str | None = None,
    ) -> Run:
        """Create a new run.

        Args:
            mode: Execution mode (chat/workflow/agent/knowledge/memory/etc.).
            subject_kind: Optional primary execution subject kind.
            subject_id: Optional primary execution subject ID.
            subject_version_id: Optional primary execution subject version ID.
            input_summary: Optional input summary (max 8KB).

        Returns:
            Created Run instance.
        """
        resolved_subject_kind = subject_kind or mode
        resolved_subject_id = subject_id
        input_summary = (await self.content_capture()).text(input_summary)

        if attempt_no < 1:
            raise ValueError("attempt_no must be at least 1")
        if parent_run_id:
            parent = await self.db.get(Run, parent_run_id)
            if not parent or not self._in_scope(parent):
                raise ValueError("Parent run scope mismatch")

        run = Run(
            id=run_id or generate_run_id(),
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            user_id=self.ctx.user_id,
            trace_id=getattr(self.ctx, "trace_id", None),
            request_id=request_id or getattr(self.ctx, "request_id", None),
            parent_run_id=parent_run_id,
            source_run_id=source_run_id,
            attempt_no=attempt_no,
            mode=mode,
            kind=kind or mode,
            subject_kind=resolved_subject_kind,
            subject_id=resolved_subject_id,
            subject_version_id=subject_version_id,
            status="queued",
            sandbox=self.sandbox if sandbox is None else sandbox,
            source=source or "platform",
            api_key_id=getattr(self.ctx, "api_key_id", None),
            session_id=getattr(self.ctx, "session_id", None),
            end_user_id=getattr(self.ctx, "end_user_id", None),
            input_summary=input_summary[:8192] if input_summary else None,
            started_at=utc_now(),
        )
        self.db.add(run)
        outbox_payload: dict[str, Any] = {
            "run_id": run.id,
            "status": run.status,
            "mode": run.mode,
            "kind": run.kind,
            "subject_kind": run.subject_kind,
            "subject_id": run.subject_id,
            "subject_version_id": run.subject_version_id,
            "request_id": run.request_id,
            "parent_run_id": run.parent_run_id,
            "source_run_id": run.source_run_id,
            "attempt_no": run.attempt_no,
            "source": run.source,
            "api_key_id": run.api_key_id,
            "session_id": run.session_id,
            "end_user_id": run.end_user_id,
        }
        envelope = DomainEventEnvelope(
            event_id=f"evt_run_created_{run.id}",
            event_type=RunEventType.CREATED,
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            subject_type="run",
            subject_id=run.id,
            run_id=run.id,
            correlation_id=run.id,
            producer="kernel.trace.writer",
            occurred_at=run.started_at,
            payload=outbox_payload,
        )
        OutboxPublisher(OutboxRepository(self.db)).publish(envelope)
        await self.db.flush()

        set_run_context(run.id)

        self._emit_event(
            "run.created",
            {
                "run_id": run.id,
                "status": run.status,
                "mode": run.mode,
                "kind": run.kind,
                "subject_kind": run.subject_kind,
                "subject_id": run.subject_id,
                "subject_version_id": run.subject_version_id,
                "request_id": run.request_id,
                "parent_run_id": run.parent_run_id,
                "source_run_id": run.source_run_id,
                "attempt_no": run.attempt_no,
            },
            run_id=run.id,
        )

        return run

    async def update_run_status(
        self,
        run_id: str,
        status: str,
        output_summary: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        error_step_id: str | None = None,
    ) -> Run:
        """Update run status.

        Args:
            run_id: Run ID.
            status: New status.
            output_summary: Optional output summary (max 8KB).

        Returns:
            Updated Run instance.
        """
        capture = await self.content_capture()
        output_summary = capture.text(output_summary)
        error_message = capture.text(error_message)
        run = await self.db.get(Run, run_id)
        if not run:
            raise ValueError(f"Run not found: {run_id}")

        # Verify scope
        if not self._in_scope(run):
            raise ValueError("Run scope mismatch")

        old_status = run.status
        target_status = validate_run_transition(old_status, status)
        if old_status == target_status:
            if output_summary:
                run.output_summary = output_summary[:8192]
            if error_code:
                run.error_code = error_code
            if error_message:
                run.error_message = error_message[:8192]
            if error_step_id:
                run.error_step_id = error_step_id
            await self.db.flush()
            return run

        changed_at = utc_now()
        values: dict[str, Any] = {
            "status": target_status,
            "updated_at": changed_at,
        }
        if output_summary:
            values["output_summary"] = output_summary[:8192]
        if error_code:
            values["error_code"] = error_code
        if error_message:
            values["error_message"] = error_message[:8192]
        elif target_status == "failed" and output_summary:
            values["error_message"] = output_summary[:8192]
        if error_step_id:
            values["error_step_id"] = error_step_id
        if target_status in ("succeeded", "failed", "canceled", "expired"):
            values["ended_at"] = changed_at
            if run.started_at:
                started_at = run.started_at
                if started_at.tzinfo is None:
                    started_at = started_at.replace(tzinfo=UTC)
                duration_seconds = (changed_at - started_at).total_seconds()
                values["duration_ms"] = int(duration_seconds * 1000)

        result = await self.db.exec(
            update(Run)
            .where(
                Run.id == run_id,
                Run.tenant_id == self.ctx.tenant_id,
                Run.workspace_id == self.ctx.workspace_id,
                Run.status == old_status,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            # Somebody else moved the run; reload it to report the real state.
            self.db.expire(run)
            current = await self.db.get(Run, run_id)
            if current and current.status == target_status:
                return current
            if current:
                validate_run_transition(current.status, target_status)
            raise RuntimeTransitionError(
                f"Concurrent run transition rejected: {old_status} -> {target_status}"
            )

        # The conditional UPDATE applied exactly the values below, so mirror
        # them on the instance as committed state instead of paying a SELECT
        # to read them back (a plain setattr would mark them dirty and make
        # the next flush write the same UPDATE a second time).
        for key, value in values.items():
            set_committed_value(run, key, value)
        status_payload: dict[str, Any] = {
            "run_id": run.id,
            "old_status": old_status,
            "new_status": target_status,
            "mode": run.mode,
            "tenant_id": self.ctx.tenant_id,
        }
        if target_status in _TERMINAL_RUN_STATUSES:
            # Terminal transitions feed exactly-once consumers (failure
            # notifications, duration metrics); intermediate ones are only
            # observed in-process.
            OutboxPublisher(OutboxRepository(self.db)).publish(
                DomainEventEnvelope(
                    event_id=generate_ulid(),
                    event_type=ObserveEventType.RUN_STATUS_UPDATED,
                    tenant_id=self.ctx.tenant_id,
                    workspace_id=self.ctx.workspace_id,
                    subject_type="run",
                    subject_id=run.id,
                    run_id=run.id,
                    correlation_id=run.id,
                    producer="kernel.trace.writer",
                    occurred_at=run.updated_at,
                    payload=status_payload,
                )
            )
            await self.db.flush()
        else:
            observe_run_status_transition(
                run,
                old_status=old_status,
                new_status=target_status,
                tenant_id=self.ctx.tenant_id,
            )

        run_payload = {
            "run_id": run.id,
            "status": run.status,
            "mode": run.mode,
            "kind": run.kind,
            "output_summary": run.output_summary,
            "subject_kind": run.subject_kind,
            "subject_id": run.subject_id,
            "subject_version_id": run.subject_version_id,
            "error_code": run.error_code,
            "error_message": run.error_message,
            "error_step_id": run.error_step_id,
        }
        self._emit_event("run.status", dict(run_payload), run_id=run.id)
        self._emit_event("run.updated", dict(run_payload), run_id=run.id)
        return run

    async def create_step(
        self,
        run_id: str,
        step_type: str,
        step_id: str | None = None,
        node_id: str | None = None,
        input_summary: str | None = None,
        status: str = "queued",
    ) -> RunStep:
        """Create a new step.

        Args:
            run_id: Run ID.
            step_type: Step type (llm/retrieval/rerank/tool/workflow_node/agent_plan/memory_write/io/other).
            step_id: Optional step ID (e.g., "st_node1" for workflow nodes).
            node_id: Optional node ID.
            input_summary: Optional input summary (max 8KB).
            status: ``queued`` or ``running``. A step that starts the moment
                it is created is written as running, saving the UPDATE that
                followed every such INSERT.

        Returns:
            Created RunStep instance.
        """
        input_summary = (await self.content_capture()).text(input_summary)
        step = RunStep(
            id=generate_step_id(),
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            trace_id=getattr(self.ctx, "trace_id", None),
            run_id=run_id,
            step_id=step_id,
            step_type=step_type,
            node_id=node_id,
            status=status if status in {"queued", "running"} else "queued",
            input_summary=input_summary[:8192] if input_summary else None,
            started_at=utc_now(),
        )
        self.db.add(step)
        await self.db.flush()

        set_step_context(step.id)
        observe_step_created(step, tenant_id=self.ctx.tenant_id)

        self._emit_event(
            "step.created",
            {
                "run_id": step.run_id,
                "step_id": step.id,
                "step_key": step.step_id,
                "step_type": step.step_type,
                "status": step.status,
                "node_id": step.node_id,
                "input_summary": step.input_summary,
            },
            run_id=step.run_id,
        )

        return step

    async def update_step_status(
        self,
        step_id: str,
        status: str,
        output_summary: str | None = None,
        metrics: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        error_details: dict[str, Any] | None = None,
    ) -> RunStep:
        """Update step status.

        Args:
            step_id: Step ID.
            status: New status.
            output_summary: Optional output summary (max 8KB).
            metrics: Optional metrics dictionary.
            error_code: Optional error code.
            error_message: Optional error message.
            error_details: Optional error details.

        Returns:
            Updated RunStep instance.
        """
        capture = await self.content_capture()
        output_summary = capture.text(output_summary)
        error_message = capture.text(error_message)
        error_details = capture.details(error_details)
        metrics = capture.metrics(metrics)
        step = await self.db.get(RunStep, step_id)
        if not step:
            raise ValueError(f"Step not found: {step_id}")

        # Verify scope
        if not self._in_scope(step):
            raise ValueError("Step scope mismatch")

        old_status = step.status
        target_status = validate_step_transition(old_status, status)
        if old_status == target_status:
            if output_summary:
                step.output_summary = output_summary[:8192]
            if metrics:
                merged = dict(step.metrics_json or {})
                merged.update(metrics)
                step.metrics_json = merged
            if error_code:
                step.error_code = error_code
            if error_message:
                step.error_message = error_message
            if error_details:
                step.error_details = error_details
            await self.db.flush()
            return step

        changed_at = utc_now()
        values = {"status": target_status}
        if output_summary:
            values["output_summary"] = output_summary[:8192]
        if metrics:
            merged = dict(step.metrics_json or {})
            merged.update(metrics)
            values["metrics_json"] = merged
        if error_code:
            values["error_code"] = error_code
        if error_message:
            values["error_message"] = error_message
        if error_details:
            values["error_details"] = error_details
        if target_status in ("succeeded", "failed", "skipped", "canceled", "expired"):
            values["ended_at"] = changed_at

        result = await self.db.exec(
            update(RunStep)
            .where(
                RunStep.id == step_id,
                RunStep.tenant_id == self.ctx.tenant_id,
                RunStep.workspace_id == self.ctx.workspace_id,
                RunStep.status == old_status,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.db.expire(step)
            current = await self.db.get(RunStep, step_id)
            if current and current.status == target_status:
                return current
            if current:
                validate_step_transition(current.status, target_status)
            raise RuntimeTransitionError(
                f"Concurrent step transition rejected: {old_status} -> {target_status}"
            )

        for key, value in values.items():
            set_committed_value(step, key, value)

        if target_status == "failed":
            run = await self.db.get(Run, step.run_id)
            if run and self._in_scope(run):
                run.error_step_id = step.id
                if error_code:
                    run.error_code = error_code
                if error_message:
                    run.error_message = error_message[:8192]
                run.updated_at = utc_now()

        await self.db.flush()
        observe_step_status_transition(
            step,
            old_status=old_status,
            new_status=target_status,
            tenant_id=self.ctx.tenant_id,
        )

        step_payload = {
            "run_id": step.run_id,
            "step_id": step.id,
            "step_key": step.step_id,
            "step_type": step.step_type,
            "status": step.status,
            "node_id": step.node_id,
            "input_summary": step.input_summary,
            "output_summary": step.output_summary,
            "error_code": step.error_code,
            "error_message": step.error_message,
        }
        self._emit_event("step.status", dict(step_payload), run_id=step.run_id)
        self._emit_event("step.updated", dict(step_payload), run_id=step.run_id)
        return step

    async def update_step_metrics(
        self,
        step_id: str,
        metrics: dict[str, Any],
    ) -> RunStep:
        """Merge metrics into an existing step without changing status."""
        metrics = (await self.content_capture()).metrics(metrics) or {}
        step = await self.db.get(RunStep, step_id)
        if not step:
            raise ValueError(f"Step not found: {step_id}")

        if not self._in_scope(step):
            raise ValueError("Step scope mismatch")

        merged = dict(step.metrics_json or {})
        merged.update(metrics or {})
        step.metrics_json = merged

        await self.db.flush()
        return step

    async def _require_scoped_run(self, run_id: str) -> Run:
        run = await self.db.get(Run, run_id)
        if not run or not self._in_scope(run):
            raise ValueError("Run scope mismatch")
        return run

    async def _require_scoped_step(self, run_id: str, step_id: str) -> RunStep:
        step = await self.db.get(RunStep, step_id)
        if not step or step.run_id != run_id or not self._in_scope(step):
            raise ValueError("Step scope mismatch")
        return step

    async def create_artifact(
        self,
        run_id: str,
        artifact_type: str,
        storage_key: str,
        meta: dict[str, Any] | None = None,
        step_id: str | None = None,
        mime: str | None = None,
        size_bytes: int | None = None,
        sha256: str | None = None,
    ) -> RunArtifact:
        """Create a new artifact.

        Args:
            run_id: Run ID.
            artifact_type: Artifact type (file/log/blob/json).
            storage_key: Storage key (object storage path).
            meta: Optional metadata (mime, size, hash, etc.).

        Returns:
            Created RunArtifact instance.
        """
        await self._require_scoped_run(run_id)
        if step_id:
            await self._require_scoped_step(run_id, step_id)
        prefix = f"tenants/{self.ctx.tenant_id}/workspaces/{self.ctx.workspace_id}/runs/{run_id}/"
        if not storage_key.startswith(prefix):
            raise ValueError("Artifact storage key must use the canonical run prefix")
        if size_bytes is None or size_bytes < 0:
            raise ValueError("Artifact size_bytes evidence is required")
        if not sha256 or not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
            raise ValueError("Artifact SHA256 evidence is required")

        artifact = RunArtifact(
            id=generate_artifact_id(),
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            run_id=run_id,
            step_id=step_id,
            type=artifact_type,
            storage_key=storage_key,
            mime=mime,
            size_bytes=size_bytes,
            sha256=sha256,
            meta_json=meta,
        )
        self.db.add(artifact)
        await self.db.flush()
        return artifact

    async def record_cost(
        self,
        *,
        run_id: str,
        step_id: str | None,
        billing_basis: str,
        billed_quantity: Decimal | int | float,
        currency: str | None = None,
        amount: Decimal | int | float | None = None,
        pricing_snapshot_json: dict[str, Any] | None = None,
        provider: str | None = None,
        provider_id: str | None = None,
        provider_slug: str | None = None,
        provider_kind: str | None = None,
        model_ref: str | None = None,
        upstream_model: str | None = None,
        tool_ref: str | None = None,
        source_port: str | None = None,
        operation: str | None = None,
        source_ref: str | None = None,
        upstream_id: str | None = None,
        upstream_request_id: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        total_tokens: int | None = None,
        latency_ms: int | None = None,
        request_count: int | None = None,
        embedding_count: int | None = None,
        rerank_count: int | None = None,
        vector_count: int | None = None,
        storage_bytes: int | None = None,
    ) -> RunCostEntry:
        """Record one usage fact with optional monetary calculation evidence.

        One metered invocation produces exactly one row; the dedicated
        dimension columns (tokens, latency_ms, request_count, ...) carry the
        measured facts, while unit/quantity only describe the billing basis.
        """
        await self._require_scoped_run(run_id)
        if step_id:
            await self._require_scoped_step(run_id, step_id)

        qty = Decimal(str(billed_quantity))
        if qty < 0:
            raise ValueError("billed_quantity must not be negative")
        raw_amount = Decimal(str(amount)) if amount is not None else None
        if raw_amount is not None and raw_amount < 0:
            raise ValueError("Cost amount must not be negative")
        if raw_amount is not None and not currency:
            raise ValueError("Priced usage entries require a currency")
        for dimension_name, dimension_value in (
            ("latency_ms", latency_ms),
            ("request_count", request_count),
            ("embedding_count", embedding_count),
            ("rerank_count", rerank_count),
            ("vector_count", vector_count),
            ("storage_bytes", storage_bytes),
        ):
            if dimension_value is not None and dimension_value < 0:
                raise ValueError(f"{dimension_name} must not be negative")
        resolved_amount = raw_amount
        resolved_currency = currency if raw_amount is not None else None
        resolved_pricing_snapshot = _build_pricing_snapshot(
            snapshot=pricing_snapshot_json,
            billing_basis=billing_basis,
            billed_quantity=qty,
            currency=resolved_currency,
            amount=resolved_amount,
            provider=provider,
            provider_id=provider_id,
            provider_slug=provider_slug,
            provider_kind=provider_kind,
            model_ref=model_ref,
            upstream_model=upstream_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            latency_ms=latency_ms,
        )

        entry = RunCostEntry(
            run_id=run_id,
            step_id=step_id,
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            currency=resolved_currency,
            amount=resolved_amount,
            pricing_snapshot_json=resolved_pricing_snapshot,
            billing_basis=billing_basis,
            billed_quantity=qty,
            provider=provider,
            provider_id=provider_id,
            provider_slug=provider_slug,
            provider_kind=provider_kind,
            model_ref=model_ref,
            upstream_model=upstream_model,
            tool_ref=tool_ref,
            source_port=source_port,
            operation=operation,
            source_ref=source_ref,
            upstream_id=upstream_id,
            upstream_request_id=upstream_request_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            latency_ms=latency_ms,
            request_count=request_count,
            embedding_count=embedding_count,
            rerank_count=rerank_count,
            vector_count=vector_count,
            storage_bytes=storage_bytes,
        )
        self.db.add(entry)
        await self.db.flush()

        cost_payload: dict[str, Any] = {
            "cost_entry_id": entry.id,
            "tenant_id": self.ctx.tenant_id,
            "run_id": entry.run_id,
            "step_id": entry.step_id,
            "billing_basis": entry.billing_basis,
            "billed_quantity": str(entry.billed_quantity),
            "currency": entry.currency,
            "amount": str(entry.amount),
            "pricing_snapshot_json": entry.pricing_snapshot_json,
            "provider": entry.provider,
            "provider_id": entry.provider_id,
            "provider_slug": entry.provider_slug,
            "provider_kind": entry.provider_kind,
            "model_ref": entry.model_ref,
            "upstream_model": entry.upstream_model,
            "tool_ref": entry.tool_ref,
            "source_port": entry.source_port,
            "operation": entry.operation,
            "source_ref": entry.source_ref,
            "upstream_id": entry.upstream_id,
            "upstream_request_id": entry.upstream_request_id,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "latency_ms": entry.latency_ms,
            "request_count": entry.request_count,
            "embedding_count": entry.embedding_count,
            "rerank_count": entry.rerank_count,
            "vector_count": entry.vector_count,
            "storage_bytes": entry.storage_bytes,
        }
        OutboxPublisher(OutboxRepository(self.db)).publish(
            DomainEventEnvelope(
                event_id=f"evt_cost_{entry.id}",
                event_type=ObserveEventType.COST_RECORDED,
                tenant_id=self.ctx.tenant_id,
                workspace_id=self.ctx.workspace_id,
                subject_type="cost_entry",
                subject_id=entry.id,
                run_id=entry.run_id,
                correlation_id=entry.run_id,
                producer="kernel.trace.writer",
                occurred_at=utc_now(),
                payload=cost_payload,
            )
        )
        await self.db.flush()

        self._emit_event(
            "cost.recorded",
            {
                "run_id": entry.run_id,
                "step_id": entry.step_id,
                "billing_basis": entry.billing_basis,
                "billed_quantity": str(entry.billed_quantity),
                "currency": entry.currency,
                "amount": str(entry.amount),
                "pricing_snapshot_json": entry.pricing_snapshot_json,
                "provider": entry.provider,
                "model_ref": entry.model_ref,
                "tool_ref": entry.tool_ref,
            },
            run_id=entry.run_id,
        )
        return entry

    async def record_audit(
        self,
        *,
        run_id: str,
        step_id: str | None,
        gateway_type: str,
        outcome: str,
        payload: dict[str, Any],
        evidence_artifact_id: str | None = None,
    ) -> AuditEvent:
        """Persist an authoritative scoped gateway audit event."""

        payload = (await self.content_capture()).audit_payload(payload)
        await self._require_scoped_run(run_id)
        if step_id:
            await self._require_scoped_step(run_id, step_id)

        event = AuditEvent(
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            event_type="gateway.request",
            resource_type=gateway_type,
            resource_id=step_id or run_id,
            run_id=run_id,
            step_id=step_id,
            trace_id=getattr(self.ctx, "trace_id", None),
            outcome=outcome,
            evidence_artifact_id=evidence_artifact_id,
            operation="invoke",
            actor_user_id=self.ctx.user_id,
            scope="workspace",
            payload_json=payload,
        )
        self.db.add(event)
        await self.db.flush()
        return event

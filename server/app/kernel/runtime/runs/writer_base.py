"""What every part of the trace writer shares: its session, context,
content capture mode, event emission and scope checks."""

import asyncio
import logging
from typing import Any

from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.background import spawn
from app.kernel.commons.ids import (
    generate_ulid,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.events.bus import Event, EventBus
from app.kernel.runtime.db.models.runs import Run, RunStep
from app.kernel.runtime.runs.content_capture import (
    CAPTURE_FULL,
    CAPTURE_METADATA_ONLY,
    CAPTURE_MODES,
    ContentCapture,
    lookup_workspace_capture,
)

logger = logging.getLogger(__name__)


def _capture_mode(value: str | None) -> str:
    """A known mode, or the one that keeps least for anything else."""
    if value is None:
        return CAPTURE_FULL
    return value if value in CAPTURE_MODES else CAPTURE_METADATA_ONLY


class TraceWriterBase:
    """The shared state of ``TraceWriter``; see it for what the writer does."""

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

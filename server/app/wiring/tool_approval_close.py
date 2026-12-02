"""Close a direct tool call whose approval was declined while nobody asked.

A tool called through ``/api/v1/tools`` or ``/mcp`` that needs approval waits
for its caller to send it again. Approved, it runs then. Rejected, expired or
canceled, it used to wait for that same retry to be closed, and a caller that
never came back left its run waiting for approval for good. This consumer of
``approval.rejected``, ``approval.expired`` and ``approval.canceled`` closes
the call on the server instead: the call is rejected and its run canceled,
exactly as the retry would have done. The caller's next identical call still
learns of the rejection, once.

Approved requests are left to the caller, whose arguments the server does not
keep: only the caller can run the call it put up for approval.
"""

from __future__ import annotations

import logging

from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.events import EventOutbox
from app.kernel.runtime.db.models.runs import Run
from app.kernel.runtime.status import ApprovalStatus
from app.kernel.runtime.tools.invocation import TOOL_RUN_MODE
from app.modules.observe.domain.models import ApprovalRequest

logger = logging.getLogger(__name__)

CONSUMER = "tool.approval.close"
_DECLINED = {
    ApprovalStatus.REJECTED.value,
    ApprovalStatus.EXPIRED.value,
    ApprovalStatus.CANCELED.value,
}


async def handle_tool_approval_declined(db: AsyncSession, row: EventOutbox) -> None:
    from app.wiring.services import build_tool_invocation_service

    payload = row.payload_json or {}
    approval_id = payload.get("approval_id") or row.subject_id
    approval = await db.get(ApprovalRequest, approval_id) if approval_id else None
    if approval is None or not approval.run_id or approval.status not in _DECLINED:
        return
    details = approval.details_json or {}
    tool_call_id = details.get("tool_call_id")
    if details.get("source") != "tool_invocation" or not isinstance(tool_call_id, str):
        return
    run = await db.get(Run, approval.run_id)
    if (
        run is None
        or run.mode != TOOL_RUN_MODE
        or run.status != "waiting_approval"
        or run.tenant_id != approval.tenant_id
        or run.workspace_id != approval.workspace_id
    ):
        return
    ctx = RequestContext(
        tenant_id=run.tenant_id,
        workspace_id=run.workspace_id,
        user_id=run.user_id or approval.requested_by or "system",
    )
    service = build_tool_invocation_service(db=db, ctx=ctx)
    closed = await service.close_declined(
        run_id=run.id,
        tool_call_id=tool_call_id,
        approval_id=approval.id,
        status=approval.status,
        note=approval.resolution_note,
    )
    if closed:
        logger.info(
            "Closed tool run %s on its %s approval",
            run.id,
            approval.status,
            extra={"run_id": run.id, "approval_id": approval.id},
        )

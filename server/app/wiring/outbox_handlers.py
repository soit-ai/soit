"""Composition root: register outbox consumers on the process-wide registry."""

from __future__ import annotations

from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.events.registry import OutboxHandlerRegistry
from app.kernel.runtime.db.models.events import EventOutbox

_registry = OutboxHandlerRegistry()
_handlers_registered = False


def get_outbox_registry() -> OutboxHandlerRegistry:
    """Shared registry used by the API outbox background worker."""
    return _registry


def register_outbox_handlers() -> None:
    """Idempotent registration (call once at process startup before dispatcher loop)."""
    global _handlers_registered
    if _handlers_registered:
        return
    _handlers_registered = True

    reg = _registry

    def _builtin_smoke_handler(_db: AsyncSession, _row: EventOutbox) -> None:
        """Acknowledge the outbox health-probe event."""
        return None

    reg.register("outbox.smoke", "builtin.smoke", _builtin_smoke_handler)

    from app.modules.notification.handlers.apprise_delivery import (
        handle_notification_delivery_outbox,
    )

    async def _handle_scoped_notification_delivery(
        db: AsyncSession,
        row: EventOutbox,
    ) -> None:
        from app.kernel.contracts.context import RequestContext
        from app.modules.secrets.infra.scoped_port import ScopedSecretsPort
        from app.wiring.container import get_container

        ctx = RequestContext(
            tenant_id=row.tenant_id,
            workspace_id=row.workspace_id,
            user_id="system:notification-delivery",
            request_id=row.id,
        )
        secrets_port = ScopedSecretsPort(
            ctx=ctx,
            value_store=get_container().get_secret_value_store(),
            db=db,
        )
        await handle_notification_delivery_outbox(
            db,
            row,
            secrets_port=secrets_port,
        )

    reg.register(
        "notification.delivery.requested",
        "notification.apprise.delivery",
        _handle_scoped_notification_delivery,
    )

    from app.kernel.runtime.runs.events import RunEventType
    from app.kernel.runtime.runs.handlers import handle_run_created_outbox
    from app.kernel.runtime.tasks.events import TaskEventType
    from app.kernel.runtime.tasks.on_task_outbox import handle_task_runtime_outbox

    reg.register(RunEventType.CREATED, "runtime.run_created.builtin", handle_run_created_outbox)

    from app.kernel.observe.event_types import ObserveEventType
    from app.kernel.observe.handlers.execution_observe import (
        handle_cost_recorded_observe,
        handle_run_created_observe,
        handle_run_status_updated_observe,
        handle_task_lifecycle_observe,
        handle_workflow_node_observe,
    )

    reg.register(
        RunEventType.CREATED,
        "observe.run_created.trace_metrics",
        handle_run_created_observe,
    )
    reg.register(
        ObserveEventType.COST_RECORDED,
        "observe.cost.metrics",
        handle_cost_recorded_observe,
    )

    from app.kernel.observe.usage_aggregates import (
        CONSUMER_NAME as USAGE_DAILY_CONSUMER,
    )
    from app.kernel.observe.usage_aggregates import (
        handle_cost_recorded_usage,
    )

    reg.register(
        ObserveEventType.COST_RECORDED,
        USAGE_DAILY_CONSUMER,
        handle_cost_recorded_usage,
    )

    from app.modules.billing.events import CREDIT_BALANCE_LOW
    from app.modules.billing.handlers.on_cost_recorded import (
        handle_cost_recorded_credit,
    )
    from app.modules.notification.handlers.on_credit_balance_low import (
        handle_credit_balance_low,
    )

    reg.register(
        ObserveEventType.COST_RECORDED,
        "billing.credit.deduction",
        handle_cost_recorded_credit,
    )

    from app.modules.billing.handlers.on_budget_thresholds import (
        CONSUMER_NAME as BUDGET_THRESHOLD_CONSUMER,
    )
    from app.modules.billing.handlers.on_budget_thresholds import (
        handle_cost_recorded_budget,
    )

    reg.register(
        ObserveEventType.COST_RECORDED,
        BUDGET_THRESHOLD_CONSUMER,
        handle_cost_recorded_budget,
    )
    reg.register(
        CREDIT_BALANCE_LOW,
        "notification.credit.balance_low",
        handle_credit_balance_low,
    )

    from app.modules.billing.events import BUDGET_THRESHOLD_REACHED
    from app.modules.notification.handlers.on_budget_threshold import (
        CONSUMER_NAME as BUDGET_NOTIFICATION_CONSUMER,
    )
    from app.modules.notification.handlers.on_budget_threshold import (
        handle_budget_threshold,
    )

    reg.register(
        BUDGET_THRESHOLD_REACHED,
        BUDGET_NOTIFICATION_CONSUMER,
        handle_budget_threshold,
    )
    reg.register(
        ObserveEventType.RUN_STATUS_UPDATED,
        "observe.run_status.trace_metrics",
        handle_run_status_updated_observe,
    )

    from app.modules.notification.handlers.on_run_failed import handle_run_failed

    reg.register(
        ObserveEventType.RUN_STATUS_UPDATED,
        "notification.run.failed",
        handle_run_failed,
    )
    # Only task.retried travels through the outbox (its consumer re-drives the
    # task); the other lifecycle facts are observed in-process when written.
    reg.register(
        TaskEventType.RETRIED,
        "runtime.task.builtin.retried",
        handle_task_runtime_outbox,
    )
    reg.register(
        TaskEventType.RETRIED,
        "observe.task.retried",
        handle_task_lifecycle_observe,
    )

    from app.modules.observe.domain.approval_events import ApprovalEventType
    from app.modules.observe.handlers.on_approval_outbox import (
        handle_approval_approved_outbox,
        handle_approval_canceled_outbox,
        handle_approval_expired_outbox,
        handle_approval_rejected_outbox,
        handle_approval_requested_outbox,
    )

    reg.register(ApprovalEventType.REQUESTED, "observe.approval.requested", handle_approval_requested_outbox)
    reg.register(ApprovalEventType.APPROVED, "observe.approval.approved", handle_approval_approved_outbox)
    reg.register(ApprovalEventType.REJECTED, "observe.approval.rejected", handle_approval_rejected_outbox)
    reg.register(ApprovalEventType.CANCELED, "observe.approval.canceled", handle_approval_canceled_outbox)
    reg.register(ApprovalEventType.EXPIRED, "observe.approval.expired", handle_approval_expired_outbox)

    from app.modules.notification.handlers.on_approval import (
        APPROVED_CONSUMER as APPROVAL_APPROVED_NOTIFICATION,
    )
    from app.modules.notification.handlers.on_approval import (
        DELEGATED_CONSUMER as APPROVAL_DELEGATED_NOTIFICATION,
    )
    from app.modules.notification.handlers.on_approval import (
        DUE_SOON_CONSUMER as APPROVAL_DUE_SOON_NOTIFICATION,
    )
    from app.modules.notification.handlers.on_approval import (
        EXPIRED_CONSUMER as APPROVAL_EXPIRED_NOTIFICATION,
    )
    from app.modules.notification.handlers.on_approval import (
        REJECTED_CONSUMER as APPROVAL_REJECTED_NOTIFICATION,
    )
    from app.modules.notification.handlers.on_approval import (
        REQUESTED_CONSUMER as APPROVAL_REQUESTED_NOTIFICATION,
    )
    from app.modules.notification.handlers.on_approval import (
        handle_approval_approved_notification,
        handle_approval_delegated_notification,
        handle_approval_due_soon_notification,
        handle_approval_expired_notification,
        handle_approval_rejected_notification,
        handle_approval_requested_notification,
    )

    reg.register(ApprovalEventType.REQUESTED, APPROVAL_REQUESTED_NOTIFICATION, handle_approval_requested_notification)
    reg.register(ApprovalEventType.DELEGATED, APPROVAL_DELEGATED_NOTIFICATION, handle_approval_delegated_notification)
    reg.register(ApprovalEventType.EXPIRED, APPROVAL_EXPIRED_NOTIFICATION, handle_approval_expired_notification)
    reg.register(ApprovalEventType.DUE_SOON, APPROVAL_DUE_SOON_NOTIFICATION, handle_approval_due_soon_notification)
    reg.register(ApprovalEventType.APPROVED, APPROVAL_APPROVED_NOTIFICATION, handle_approval_approved_notification)
    reg.register(ApprovalEventType.REJECTED, APPROVAL_REJECTED_NOTIFICATION, handle_approval_rejected_notification)

    # A workflow run waiting on the decided request continues on the server.
    from app.wiring.workflow_approval_resume import handle_workflow_approval_decision

    for event_type in (
        ApprovalEventType.APPROVED,
        ApprovalEventType.REJECTED,
        ApprovalEventType.CANCELED,
        ApprovalEventType.EXPIRED,
    ):
        reg.register(event_type, "workflow.approval.resume", handle_workflow_approval_decision)

    # A direct tool call whose request was declined closes on the server.
    from app.wiring.tool_approval_close import CONSUMER as TOOL_APPROVAL_CLOSE
    from app.wiring.tool_approval_close import handle_tool_approval_declined

    for event_type in (
        ApprovalEventType.REJECTED,
        ApprovalEventType.CANCELED,
        ApprovalEventType.EXPIRED,
    ):
        reg.register(event_type, TOOL_APPROVAL_CLOSE, handle_tool_approval_declined)

    from app.modules.workflow.domain.workflow_events import WorkflowEventType
    from app.modules.workflow.handlers.on_workflow_node_outbox import (
        handle_workflow_node_completed_outbox,
        handle_workflow_node_failed_outbox,
    )

    reg.register(
        WorkflowEventType.NODE_COMPLETED,
        "workflow.node_completed.builtin",
        handle_workflow_node_completed_outbox,
    )
    reg.register(
        WorkflowEventType.NODE_FAILED,
        "workflow.node_failed.builtin",
        handle_workflow_node_failed_outbox,
    )
    reg.register(
        WorkflowEventType.NODE_COMPLETED,
        "observe.workflow.node_completed",
        handle_workflow_node_observe,
    )
    reg.register(
        WorkflowEventType.NODE_FAILED,
        "observe.workflow.node_failed",
        handle_workflow_node_observe,
    )

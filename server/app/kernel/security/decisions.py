"""Policy decisions as records of their own.

A gateway that applies a policy (egress, a key's tool list, secret references,
content safety, budgets) used to leave its decision in whatever it happened to
write: a step's metrics, an error, an event shaped for something else. Reading
back what was decided meant scanning those for familiar keys. A decision is
now an audit event of type ``policy.decision`` whose payload follows one
contract (``kernel/specs/v1/policy_decision_spec.schema.json``): which policy,
what it decided, about what, why, and under which rule. It carries the run and
step it was made for, so the run's evidence lists its decisions as they were
made, and it sits in the audit ledger with everything else.

A payload names targets, never content: a host rather than a URL, a tool ref
rather than its arguments, the categories a content check found rather than
the text it matched.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.audit import AuditEvent

logger = logging.getLogger(__name__)

_UNCOMMITTED = "soit.uncommitted_policy_decisions"

POLICY_DECISION_EVENT_TYPE = "policy.decision"

POLICIES = (
    "egress",
    "tool_access",
    "model_access",
    "secret_reference",
    "content_safety",
    "budget",
    "unpriced_call",
    "mcp_tool_pin",
)
"""What decided: the policies whose decisions are recorded."""

DECISIONS = ("allow", "deny", "redact", "observe")
"""What it decided. ``observe`` records findings that changed nothing."""

_OUTCOMES = {"allow": "allowed", "deny": "denied", "redact": "allowed", "observe": "allowed"}


class _Session(Protocol):
    def add(self, instance: Any) -> None: ...

    async def flush(self) -> None: ...


def policy_decision_event(
    ctx: RequestContext,
    *,
    policy: str,
    decision: str,
    subject_ref: str,
    reason: str | None = None,
    policy_ref: str | None = None,
    run_id: str | None = None,
    step_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    """The audit event that records one decision."""

    if policy not in POLICIES:
        raise ValueError(f"Unknown policy: {policy}")
    if decision not in DECISIONS:
        raise ValueError(f"Unknown decision: {decision}")
    return AuditEvent(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        event_type=POLICY_DECISION_EVENT_TYPE,
        resource_type=policy,
        resource_id=subject_ref,
        run_id=run_id,
        step_id=step_id,
        trace_id=ctx.trace_id,
        outcome=_OUTCOMES[decision],
        operation="decide",
        actor_user_id=ctx.user_id,
        scope="workspace",
        payload_json={
            "policy": policy,
            "decision": decision,
            "subject_ref": subject_ref,
            "reason": reason,
            "policy_ref": policy_ref,
            "api_key_id": ctx.api_key_id,
            "details": details or {},
        },
    )


async def record_policy_decision(db: _Session | None, ctx: RequestContext, **decision: Any) -> None:
    """Add one decision to ``db``, the session of the work it was made for.

    Without a session there is no run to record it against, and nothing is
    written. A failure to record never changes the decision: it is logged.
    """

    if db is None:
        return
    try:
        recorded = policy_decision_event(ctx, **decision)
        db.add(recorded)
        await db.flush()
    except ValueError:
        raise
    except Exception:
        logger.warning("Could not record a %s decision", decision.get("policy"), exc_info=True)
        return
    info = getattr(db, "info", None)
    if isinstance(info, dict):
        info.setdefault(_UNCOMMITTED, []).append(recorded)


async def rollback_keeping_decisions(db: Any) -> None:
    """Roll ``db`` back, keeping the policy decisions its transaction recorded.

    A call a gateway refused is rolled back with everything it wrote, but the
    refusal is what the run's evidence most needs. The decisions are added
    again, for the commit that closes the run to write.
    """

    info = getattr(db, "info", None)
    pending: list[AuditEvent] = info.pop(_UNCOMMITTED, []) if isinstance(info, dict) else []
    # Read before the rollback, which detaches what the transaction added.
    kept = [recorded.model_dump() for recorded in pending]
    await db.rollback()
    for data in kept:
        db.add(AuditEvent(**data))


@event.listens_for(Session, "after_commit")
def _forget_committed_decisions(session: Session) -> None:
    session.info.pop(_UNCOMMITTED, None)


def decision_record(event: AuditEvent) -> dict[str, Any]:
    """One recorded decision as evidence lists it."""

    payload = dict(event.payload_json or {})
    return {
        "decision_id": event.id,
        "run_id": event.run_id,
        "step_id": event.step_id,
        "policy": payload.get("policy") or event.resource_type,
        "decision": payload.get("decision"),
        "subject_ref": payload.get("subject_ref") or event.resource_id,
        "reason": payload.get("reason"),
        "policy_ref": payload.get("policy_ref"),
        "actor_user_id": event.actor_user_id,
        "api_key_id": payload.get("api_key_id"),
        "details": payload.get("details") or {},
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }

"""Shared ToolSpec approval policy resolution."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.kernel.contracts.context import RequestContext
from app.kernel.registry.deps import get_registry


@dataclass(frozen=True)
class ToolApprovalRule:
    """Normalized approval rule for one governed tool."""

    mode: str = "none"
    risk_level: str = "normal"
    approver_user_ids: tuple[str, ...] = field(default_factory=tuple)
    approver_roles: tuple[str, ...] = field(default_factory=tuple)
    timeout_seconds: int | None = None

    @property
    def required(self) -> bool:
        return self.mode == "required"

    def assignment(self, now: datetime) -> dict[str, Any]:
        """Who decides a request this rule opens at ``now``, and when it expires."""

        return {
            "assignee_user_ids": self.approver_user_ids,
            "assignee_roles": self.approver_roles,
            "expires_at": now + timedelta(seconds=self.timeout_seconds) if self.timeout_seconds else None,
        }


def tool_approval_rule(policy: dict[str, Any] | None) -> ToolApprovalRule:
    """Normalize an optional ToolSpec policy into an execution rule."""

    approval = (policy or {}).get("approval") or {}
    approvers = approval.get("approvers") if isinstance(approval.get("approvers"), dict) else {}
    timeout = approval.get("timeout_seconds")
    return ToolApprovalRule(
        mode=str(approval.get("mode") or "none"),
        risk_level=str(approval.get("risk_level") or "normal"),
        approver_user_ids=tuple(str(item) for item in approvers.get("users") or [] if str(item).strip()),
        approver_roles=tuple(str(item) for item in approvers.get("roles") or [] if str(item).strip()),
        timeout_seconds=int(timeout) if isinstance(timeout, int | float) and timeout > 0 else None,
    )


@dataclass(frozen=True)
class ToolApprovalGate:
    """Why one tool call must wait for a decision before it runs."""

    reason: str
    policy_ref: str | None
    risk_level: str
    rule: ToolApprovalRule
    decision: Any | None = None
    """The checkpoint gateway's decision, when one was consulted."""

    @property
    def approval_payload(self) -> dict[str, Any]:
        return dict(getattr(self.decision, "approval_payload", None) or {})


def evaluate_tool_approval(
    ctx: RequestContext,
    *,
    tool_ref: str,
    policy: dict[str, Any] | None,
    checkpoint_gateway: Any | None = None,
    risk_level: str | None = None,
    request: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
) -> ToolApprovalGate | None:
    """Decide whether one call of ``tool_ref`` must be approved before it runs.

    Every path that runs a tool on someone's behalf asks here: the tool
    invocation API and MCP, an agent's tool calls, and a workflow's tool,
    HTTP and registry nodes. The ToolSpec rule requires approval, or the
    checkpoint gateway does when one is installed; ``None`` means the call
    may run. ``risk_level`` is the caller's own estimate, used only when the
    ToolSpec does not require approval itself.
    """

    rule = tool_approval_rule(policy)
    level = rule.risk_level if rule.required or not risk_level else risk_level
    decision = None
    if checkpoint_gateway is not None:
        decision = checkpoint_gateway.evaluate(
            ctx,
            {
                "action": "invoke",
                "resource_type": "tool",
                "resource_ref": tool_ref,
                "risk_level": level,
                "title": f"Approve tool call: {tool_ref}",
                **(request or {}),
                "details": {"tool_ref": tool_ref, **(details or {})},
            },
        )
    if bool(getattr(decision, "requires_approval", False)):
        return ToolApprovalGate(
            reason=str(getattr(decision, "reason", None) or "approval_required"),
            policy_ref=getattr(decision, "policy_ref", None),
            risk_level=level,
            rule=rule,
            decision=decision,
        )
    if rule.required:
        return ToolApprovalGate(
            reason="tool_spec_approval_required",
            policy_ref=f"tool_spec:{tool_ref}",
            risk_level=level,
            rule=rule,
            decision=decision,
        )
    return None


def resolve_tool_policy(
    *,
    tool_ref: str,
    ctx: RequestContext,
    tool_port: Any | None,
) -> dict[str, Any]:
    """Resolve ToolSpec policy through a port capability or scoped registry."""

    get_policy = getattr(tool_port, "get_tool_policy", None)
    if get_policy is not None:
        policy = get_policy(tool_ref, ctx)
        if policy:
            return dict(policy)

    register_builtin = getattr(tool_port, "register_builtin", None)
    if register_builtin is not None:
        register_builtin(tool_ref, ctx)

    found = get_registry().get_latest(
        kind="tool",
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=tool_ref,
    )
    if not found:
        return {}
    _, payload = found
    return dict(((payload or {}).get("tool_spec") or {}).get("policy") or {})

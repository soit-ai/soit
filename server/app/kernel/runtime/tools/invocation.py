"""Invoke one governed tool by reference, as a run of its own.

The tool invocation API and the MCP endpoint call tools directly rather than
through an agent. Each call still crosses the boundary an agent's call does:
the tool policy gateway injects secrets, checks egress, rate limits and spend,
and writes the audit record, the step and the cost. The call is recorded as a
run with ``mode="tool"``, so it is found, replayed and exported like any other.

Idempotency. The caller's key names one logical call. Sending the same key
again returns the recorded outcome instead of calling the tool twice, and a
key reused for another tool or other arguments is a conflict. Keys are scoped
to the caller: two API keys cannot collide, or read each other's outcomes.

Approval. A tool whose policy requires approval does not run on the first
call. The call is recorded as waiting, an approval request is opened, and the
caller gets the run, the approval and the key. Once someone has decided, the
same call with the same key runs the tool, or reports the rejection. Only the
arguments that were put up for approval can run: the retry must carry them
unchanged.

Decided while nobody asks. A request that is rejected, expires or is canceled
closes its call on the server, through ``close_declined``, so the run ends
even if the caller never comes back. The caller's next identical call learns
of the rejection once, as it would have had the call still been waiting; a
call after that is a new call.

Waiting for the decision. An MCP caller may wait a bounded time inside its request
(``approval_wait_seconds``) instead of sending the call again: the request
reads the decision every few seconds, without holding a transaction between
reads, and runs the approved call, or reports the rejection, as soon as there
is one. Undecided by then, the call is reported as waiting, as without a wait.

Key limits. The API key that authenticated the call spends its limits here,
the counters its model calls spend too. Every request spends one of its
per-minute rate, a poll or a replay included, before anything is recorded, so
a refused request changes nothing and an approved call still runs when sent
again. A call spends one of its daily request quota when it starts, and a
refusal then fails that call's run. The tool gateway spends none of the key's
budget, so a call is not counted twice; the model calls the tool makes on the
call's behalf spend none of the key's request limits either, though their
tokens count. The tool calls an agent or a workflow makes inside a run do not
spend the key's budget.

Secret references. An MCP client's arguments count as a model's and may name
no secret; a tools API caller's may name only the secrets its key lists. The
call is refused before any approval is asked for, and again by the tool
gateway as it runs (app.kernel.security.secret_references).

Refusals. Every refusal after a call's run exists names that run as
``run_id`` in its details, so the caller can find what refused it.

Member limits. The tool gateway checks the member's tool rate, the daily tool
quota and the spend guard before it claims the call, so a refusal records no
outcome under the key: a new call's run fails and nothing replays it, and an
approved call refused as it resumes goes back to waiting, to run when sent
again.

Each request holds the call it runs under a lease of its own, never one a
caller could name: a request that repeats a running call, request id and
all, finds the lease taken and is refused as in flight. Two approved resumes
of one call arriving together are serialized by the claim, which reads the
call afresh under its row lock: the first claims the call and runs the tool,
and the other is refused as in flight. A resume that does not claim the call,
refused as in flight or by the member's limits while another request holds
it, leaves the run to that request.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import and_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.errors import (
    ConflictError,
    ForbiddenError,
    KernelError,
    NotFoundError,
    ValidationError,
)
from app.kernel.commons.ids import generate_ulid
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.ports.approvals.interface import ApprovalRecord, ToolApprovalPort
from app.kernel.ports.common.api_key_admission import ApiKeyAdmission
from app.kernel.ports.common.policy import unwrap_retry_error
from app.kernel.ports.tools.catalog import CatalogTool, ToolCatalogPort
from app.kernel.ports.tools.interface import ToolPort, ToolResponse
from app.kernel.runtime.db.models.runs import Run, RunStepToolCall
from app.kernel.runtime.runs.tool_calls import (
    RuntimeToolExecutionService,
    ToolCallInFlightError,
    ToolExecutionCommand,
)
from app.kernel.runtime.runs.tool_payloads import (
    canonical_request_hash,
    summarize_parameters,
    summarize_tool_payload,
)
from app.kernel.runtime.runs.writer import TraceWriter
from app.kernel.runtime.status import ApprovalStatus
from app.kernel.runtime.tools.approval import ToolApprovalGate, evaluate_tool_approval
from app.kernel.security.decisions import (
    record_policy_decision,
    rollback_keeping_decisions,
)
from app.kernel.security.secret_references import ArgumentsFrom, refuse_secret_reference

logger = logging.getLogger(__name__)

TOOL_RUN_MODE = "tool"
TOOL_RUN_SOURCE = "gateway"
MAX_IDEMPOTENCY_KEY_LENGTH = 255
REJECTED_ERROR_CODE = "TOOL_APPROVAL_REJECTED"
MAX_APPROVAL_WAIT_SECONDS = 600
_WAIT_POLL_FIRST_SECONDS = 0.5
_WAIT_POLL_MAX_SECONDS = 2.0
_sleep = asyncio.sleep
"""How a waiting call pauses between reads of its decision; tests replace it."""
_DECLINED_NOTES = {
    ApprovalStatus.REJECTED.value: "Tool call was rejected",
    ApprovalStatus.EXPIRED.value: "The approval expired before anyone decided",
    ApprovalStatus.CANCELED.value: "The approval was canceled",
}


@dataclass(frozen=True)
class ToolInvocation:
    """The outcome of one call, as the caller sees it."""

    run_id: str
    tool_call_id: str
    tool_ref: str
    status: str
    """``succeeded``, ``failed``, ``waiting_approval`` or ``rejected``."""
    idempotency_key: str
    result: Any = None
    error: str | None = None
    approval_id: str | None = None
    replayed: bool = False


def _summary(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(summarize_tool_payload(value), ensure_ascii=False, default=str)[:8192]


def _unreported_decline(record: RunStepToolCall) -> bool:
    """Whether the call was closed on the server and its caller not yet told."""

    approval = (record.result_json or {}).get("approval")
    return isinstance(approval, dict) and approval.get("reported") is False


def _resumed_elsewhere(record: RunStepToolCall, lease_owner: str) -> bool:
    """Whether a request other than ``lease_owner``'s holds the call, or ran it to success."""

    if record.status == "succeeded":
        return True
    return record.status in {"claimed", "running"} and record.lease_owner != lease_owner


_ARGUMENTS_FROM: dict[str, ArgumentsFrom] = {"mcp": "model", "tools_api": "caller"}
"""Who writes the arguments each entry sends. MCP clients are model-driven by design."""


def _cite_run(exc: KernelError, run_id: str) -> None:
    """Name the run a refused call opened, so its caller can find it and why it was refused."""

    if "run_id" not in exc.details:
        # A copy: the details may be a dict the raiser shares.
        exc.details = {**exc.details, "run_id": run_id}


class ToolInvocationService:
    """Invoke tools by reference on behalf of one caller."""

    def __init__(
        self,
        db: AsyncSession,
        ctx: RequestContext,
        *,
        catalog: ToolCatalogPort,
        tool_port: ToolPort,
        trace_writer: TraceWriter,
        approvals: ToolApprovalPort | None = None,
        approval_checkpoint_gateway: Any | None = None,
        key_admission: ApiKeyAdmission | None = None,
        entry: str | None = None,
    ) -> None:
        self.db = db
        self.ctx = ctx
        self.catalog = catalog
        self.tool_port = tool_port
        self.trace_writer = trace_writer
        self.approvals = approvals
        self.approval_checkpoint_gateway = approval_checkpoint_gateway
        self.key_admission = key_admission or ApiKeyAdmission(ctx)
        # The interface the caller came through, recorded on the runs it opens.
        self.entry = entry

    async def list_tools(self) -> list[CatalogTool]:
        """The tools this caller may invoke."""

        return [tool for tool in await self.catalog.list_tools(self.ctx) if self.ctx.may_invoke_tool(tool.ref)]

    async def get_tool(self, tool_ref: str) -> CatalogTool:
        """The tool behind ``tool_ref``, when this caller may invoke it."""

        # Refused before the lookup: a key limited to other tools learns
        # nothing about which refs exist.
        if not self.ctx.may_invoke_tool(tool_ref):
            raise ForbiddenError(
                "This API key may not invoke this tool",
                {"param": "tool_ref", "tool_ref": tool_ref, "reason": "tool_not_allowed"},
            )
        tool = await self.catalog.get_tool(self.ctx, tool_ref)
        if tool is None:
            raise NotFoundError(f"Tool not found: {tool_ref}", {"tool_ref": tool_ref})
        return tool

    async def invoke(
        self,
        tool_ref: str,
        arguments: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> ToolInvocation:
        """Call ``tool_ref`` with ``arguments``, or continue the call ``idempotency_key`` names."""

        if idempotency_key is not None:
            idempotency_key = idempotency_key.strip()
            if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LENGTH:
                raise ValidationError(
                    f"An idempotency key is 1 to {MAX_IDEMPOTENCY_KEY_LENGTH} characters",
                    {"param": "idempotency_key"},
                )
        tool = await self.get_tool(tool_ref)
        await self.key_admission.admit_rate()
        caller_key = idempotency_key or f"key_{generate_ulid()}"
        stored_key = self._stored_key(caller_key)
        if idempotency_key is not None:
            record = await self._find_record(stored_key)
            if record is not None:
                return await self._continue(record, tool, arguments, caller_key)
        return await self._start(tool, arguments, caller_key, stored_key)

    async def invoke_or_continue(
        self,
        tool_ref: str,
        arguments: dict[str, Any],
        *,
        approval_wait_seconds: float = 0,
    ) -> ToolInvocation:
        """Call ``tool_ref``, or continue this caller's call of it that waits for approval.

        For clients that cannot carry an idempotency key, such as MCP clients
        driven by a model: the same call, sent again once its approval is
        decided, runs it or reports the rejection. A call with other arguments
        is a new call.
        """

        tool = await self.get_tool(tool_ref)
        await self.key_admission.admit_rate()
        waiting = await self._find_waiting(tool.ref, arguments)
        if waiting is not None:
            invocation = await self._continue(waiting, tool, arguments, caller_key="")
        else:
            caller_key = f"key_{generate_ulid()}"
            invocation = await self._start(tool, arguments, caller_key, self._stored_key(caller_key))
        return await self._await_decision(invocation, tool, arguments, approval_wait_seconds)

    async def close_declined(
        self,
        *,
        run_id: str,
        tool_call_id: str,
        approval_id: str,
        status: str,
        note: str | None = None,
    ) -> bool:
        """Close a call still waiting on a request that was rejected, expired or canceled.

        The call is rejected and its run canceled, as a retry would have done,
        and marked so that its caller's next identical call learns of it.
        Returns whether this closed it: a call that is not waiting any more,
        because its caller got there first, is left as it is.
        """

        record = await self._find_call(run_id, tool_call_id)
        if record is None or record.status != "waiting_approval":
            return False
        reason = (note or "").strip() or _DECLINED_NOTES.get(status, _DECLINED_NOTES["rejected"])
        try:
            await self._decline(
                record,
                reason,
                approval={"approval_id": approval_id, "status": status, "reported": False},
            )
        except ConflictError:
            await self.db.rollback()
            return False
        return True

    def _subject(self) -> tuple[str, str]:
        if self.ctx.api_key_id:
            return "api_key", self.ctx.api_key_id
        return "user", self.ctx.user_id

    def _stored_key(self, caller_key: str) -> str:
        # The stored key travels downstream as the Idempotency-Key header of
        # HTTP tools, so it names the caller without revealing who that is.
        subject_kind, subject_id = self._subject()
        digest = hashlib.sha256(f"{subject_kind}:{subject_id}:{caller_key}".encode()).hexdigest()
        return f"invoke:{digest[:48]}"

    async def _find_record(self, stored_key: str) -> RunStepToolCall | None:
        statement = select(RunStepToolCall).where(
            and_(
                RunStepToolCall.tenant_id == self.ctx.tenant_id,
                RunStepToolCall.workspace_id == self.ctx.workspace_id,
                RunStepToolCall.idempotency_key == stored_key,
            )
        )
        return (await self.db.exec(statement)).scalars().first()

    async def _find_waiting(self, tool_ref: str, arguments: dict[str, Any]) -> RunStepToolCall | None:
        subject_kind, subject_id = self._subject()
        statement = (
            select(RunStepToolCall)
            .join(Run, Run.id == RunStepToolCall.run_id)
            .where(
                and_(
                    RunStepToolCall.tenant_id == self.ctx.tenant_id,
                    RunStepToolCall.workspace_id == self.ctx.workspace_id,
                    RunStepToolCall.tool_ref == tool_ref,
                    RunStepToolCall.request_hash == canonical_request_hash(arguments),
                    RunStepToolCall.status.in_(("waiting_approval", "rejected")),
                    Run.tenant_id == self.ctx.tenant_id,
                    Run.workspace_id == self.ctx.workspace_id,
                    Run.mode == TOOL_RUN_MODE,
                    Run.subject_kind == subject_kind,
                    Run.subject_id == subject_id,
                )
            )
            .order_by(RunStepToolCall.created_at.desc())
            .limit(1)
        )
        record = (await self.db.exec(statement)).scalars().first()
        if record is not None and record.status == "rejected" and not _unreported_decline(record):
            # The caller has been told; the same arguments now make a new call.
            return None
        return record

    async def _find_call(self, run_id: str, tool_call_id: str) -> RunStepToolCall | None:
        statement = (
            select(RunStepToolCall)
            .where(
                and_(
                    RunStepToolCall.tenant_id == self.ctx.tenant_id,
                    RunStepToolCall.workspace_id == self.ctx.workspace_id,
                    RunStepToolCall.run_id == run_id,
                    RunStepToolCall.tool_call_id == tool_call_id,
                )
            )
            .execution_options(populate_existing=True)
        )
        return (await self.db.exec(statement)).scalars().first()

    def _execution_service(self, run_id: str) -> RuntimeToolExecutionService:
        return RuntimeToolExecutionService(
            db=self.db,
            ctx=self.ctx,
            trace_writer=self.trace_writer,
            lease_owner=str(self.ctx.request_id or f"tool-invoke:{run_id}"),
        )

    def _approval_gate(
        self,
        tool: CatalogTool,
        *,
        run_id: str,
        tool_call_id: str,
        arguments: dict[str, Any],
    ) -> ToolApprovalGate | None:
        return evaluate_tool_approval(
            self.ctx,
            tool_ref=tool.ref,
            policy=tool.policy,
            checkpoint_gateway=self.approval_checkpoint_gateway,
            request={"run_id": run_id},
            details={
                "tool_call_id": tool_call_id,
                "tool_type": tool.source_kind,
                "parameters": arguments,
            },
        )

    async def _start(
        self,
        tool: CatalogTool,
        arguments: dict[str, Any],
        caller_key: str,
        stored_key: str,
    ) -> ToolInvocation:
        subject_kind, subject_id = self._subject()
        run = await self.trace_writer.create_run(
            TOOL_RUN_MODE,
            kind="tool",
            subject_kind=subject_kind,
            subject_id=subject_id,
            input_summary=f"tool={tool.ref}",
            source=TOOL_RUN_SOURCE,
            entry=self.entry,
        )
        # Read now: a refusal rolls the session back, which expires the run.
        run_id = run.id
        await self.trace_writer.update_run_status(run_id, "running")
        await self.db.commit()
        try:
            return await self._start_run(tool, arguments, run_id, caller_key, stored_key)
        except KernelError as exc:
            _cite_run(exc, run_id)
            raise

    async def _start_run(
        self,
        tool: CatalogTool,
        arguments: dict[str, Any],
        run_id: str,
        caller_key: str,
        stored_key: str,
    ) -> ToolInvocation:
        try:
            await self.key_admission.admit_daily_request()
            # Before approval: nobody should be asked to approve a call that
            # would be refused for the secrets it names.
            await self._admit_secret_references(tool, arguments, run_id)
        except Exception as exc:
            await self._fail_run(
                run_id,
                getattr(exc, "code", None) or "TOOL_INVOCATION_FAILED",
                getattr(exc, "message", None) or str(exc),
            )
            raise
        tool_call_id = f"call_{generate_ulid()}"
        gate = self._approval_gate(tool, run_id=run_id, tool_call_id=tool_call_id, arguments=arguments)
        if gate is not None:
            return await self._wait_for_approval(
                tool, arguments, run_id, tool_call_id, caller_key, stored_key, gate
            )
        return await self._execute(
            tool,
            arguments,
            run_id=run_id,
            tool_call_id=tool_call_id,
            caller_key=caller_key,
            stored_key=stored_key,
            finish_run=True,
        )

    async def _admit_secret_references(self, tool: CatalogTool, arguments: dict[str, Any], run_id: str) -> None:
        refusal = refuse_secret_reference(self.ctx, arguments, arguments_from=self._arguments_from())
        if refusal is None:
            return
        await record_policy_decision(
            self.db,
            self.ctx,
            run_id=run_id,
            policy="secret_reference",
            decision="deny",
            subject_ref=tool.ref,
            reason=refusal.reason,
            policy_ref=(
                f"api_key:{self.ctx.api_key_id}"
                if refusal.reason == "secret_not_allowed" and self.ctx.api_key_id
                else None
            ),
        )
        raise ForbiddenError(
            refusal.message,
            {
                "param": "arguments",
                "tool_ref": tool.ref,
                "reason": refusal.reason,
                **({"secret_id": refusal.secret_id} if refusal.secret_id else {}),
            },
        )

    def _arguments_from(self) -> ArgumentsFrom | None:
        """Who wrote this entry's arguments: an MCP client's model, or a tools API caller."""
        return _ARGUMENTS_FROM.get(self.entry or "")

    async def _wait_for_approval(
        self,
        tool: CatalogTool,
        arguments: dict[str, Any],
        run_id: str,
        tool_call_id: str,
        caller_key: str,
        stored_key: str,
        gate: ToolApprovalGate,
    ) -> ToolInvocation:
        if self.approvals is None:
            await self._fail_run(run_id, "APPROVAL_UNAVAILABLE", "This tool requires approval")
            raise KernelError(
                "SERVICE_UNAVAILABLE",
                "This tool requires approval, and approvals are not available here",
                {"tool_ref": tool.ref},
            )
        await self._execution_service(run_id).prepare_waiting_approval(
            ToolExecutionCommand(
                run_id=run_id,
                tool_call_id=tool_call_id,
                tool_ref=tool.ref,
                arguments=arguments,
                idempotency_key=stored_key,
                created_by=self.ctx.user_id,
            )
        )
        await self.trace_writer.update_run_status(run_id, "waiting_approval")
        await self.db.commit()
        try:
            approval_id = await self.approvals.open(
                self.ctx,
                ApprovalRecord(
                    run_id=run_id,
                    task_id=None,
                    thread_id=None,
                    agent_id=None,
                    title=f"Approve tool call: {tool.ref}",
                    policy_ref=gate.policy_ref,
                    tool_call_id=tool_call_id,
                    details={
                        "tool_ref": tool.ref,
                        "tool_type": tool.source_kind,
                        "parameters": summarize_parameters(arguments),
                        "reason": gate.reason,
                        "risk_level": gate.risk_level,
                        "source": "tool_invocation",
                    },
                    **gate.rule.assignment(utc_now()),
                ),
            )
        except Exception:
            # Nobody could ever decide a request that was not written; the
            # call must not wait on it.
            logger.warning("Failed to open an approval for %s", tool.ref, exc_info=True)
            await self.db.rollback()
            await self._fail_run(run_id, "APPROVAL_UNAVAILABLE", "The approval request could not be opened")
            raise
        return ToolInvocation(
            run_id=run_id,
            tool_call_id=tool_call_id,
            tool_ref=tool.ref,
            status="waiting_approval",
            idempotency_key=caller_key,
            approval_id=approval_id,
        )

    async def _continue(
        self,
        record: RunStepToolCall,
        tool: CatalogTool,
        arguments: dict[str, Any],
        caller_key: str,
    ) -> ToolInvocation:
        # Read now: a refusal rolls the session back, which expires the record.
        run_id = record.run_id
        try:
            return await self._continue_run(record, tool, arguments, caller_key)
        except KernelError as exc:
            _cite_run(exc, run_id)
            raise

    async def _continue_run(
        self,
        record: RunStepToolCall,
        tool: CatalogTool,
        arguments: dict[str, Any],
        caller_key: str,
    ) -> ToolInvocation:
        if record.tool_ref != tool.ref:
            raise ConflictError(
                "This idempotency key was used for another tool",
                {"param": "idempotency_key", "tool_ref": record.tool_ref},
            )
        if record.status == "rejected":
            return await self._report_rejection(record, caller_key)
        if record.status != "waiting_approval":
            # A recorded outcome replays; a call still in flight is refused as
            # already claimed; other arguments are refused as a conflict.
            return await self._execute(
                tool,
                arguments,
                run_id=record.run_id,
                tool_call_id=record.tool_call_id,
                caller_key=caller_key,
                stored_key=record.idempotency_key,
                run_step_id=record.run_step_id,
                finish_run=False,
            )

        if canonical_request_hash(arguments) != record.request_hash:
            raise ConflictError(
                "This idempotency key was used with other arguments",
                {"param": "idempotency_key"},
            )
        decision = (
            await self.approvals.decision_for(
                self.ctx, run_id=record.run_id, tool_call_id=record.tool_call_id
            )
            if self.approvals is not None
            else None
        )
        if decision is None or decision.status == ApprovalStatus.PENDING.value:
            return ToolInvocation(
                run_id=record.run_id,
                tool_call_id=record.tool_call_id,
                tool_ref=record.tool_ref,
                status="waiting_approval",
                idempotency_key=caller_key,
                approval_id=decision.approval_id if decision else None,
            )
        if decision.status == ApprovalStatus.APPROVED.value:
            await self.trace_writer.update_run_status(record.run_id, "running")
            await self.db.commit()
            invocation = await self._execute(
                tool,
                arguments,
                run_id=record.run_id,
                tool_call_id=record.tool_call_id,
                caller_key=caller_key,
                stored_key=record.idempotency_key,
                run_step_id=record.run_step_id,
                resume_approval=True,
                finish_run=True,
            )
            return replace(invocation, approval_id=decision.approval_id)

        note = (decision.resolution_note or "").strip() or _DECLINED_NOTES.get(
            decision.status, _DECLINED_NOTES["rejected"]
        )
        await self._decline(record, note)
        return replace(self._rejected(record, caller_key), approval_id=decision.approval_id)

    async def _decline(
        self,
        record: RunStepToolCall,
        note: str,
        *,
        approval: dict[str, Any] | None = None,
    ) -> None:
        """Reject a waiting call and cancel its run; ``approval`` marks it closed unseen."""

        claim = await self._execution_service(record.run_id).reject_approval(
            ToolExecutionCommand(
                run_id=record.run_id,
                run_step_id=record.run_step_id,
                tool_call_id=record.tool_call_id,
                tool_ref=record.tool_ref,
                arguments={},
                idempotency_key=record.idempotency_key,
                created_by=self.ctx.user_id,
            )
        )
        if approval is not None:
            claim.record.result_json = {**(claim.record.result_json or {}), "approval": approval}
            self.db.add(claim.record)
        await self.trace_writer.update_run_status(
            record.run_id,
            "canceled",
            error_code=REJECTED_ERROR_CODE,
            error_message=note[:2000],
        )
        await self.db.commit()

    async def _report_rejection(self, record: RunStepToolCall, caller_key: str) -> ToolInvocation:
        """The rejection, as its caller hears it; a call closed unseen is now seen."""

        approval = dict((record.result_json or {}).get("approval") or {})
        if _unreported_decline(record):
            record.result_json = {**(record.result_json or {}), "approval": {**approval, "reported": True}}
            self.db.add(record)
            await self.db.commit()
        rejected = self._rejected(record, caller_key)
        status = approval.get("status")
        return replace(
            rejected,
            approval_id=approval.get("approval_id") or rejected.approval_id,
            error=_DECLINED_NOTES.get(status, rejected.error) if isinstance(status, str) else rejected.error,
        )

    def _rejected(self, record: RunStepToolCall, caller_key: str) -> ToolInvocation:
        return ToolInvocation(
            run_id=record.run_id,
            tool_call_id=record.tool_call_id,
            tool_ref=record.tool_ref,
            status="rejected",
            idempotency_key=caller_key,
            error="Tool call was rejected",
        )

    async def _await_decision(
        self,
        invocation: ToolInvocation,
        tool: CatalogTool,
        arguments: dict[str, Any],
        wait_seconds: float,
    ) -> ToolInvocation:
        """Hold a waiting call up to ``wait_seconds`` for its decision, then act on it."""

        if invocation.status != "waiting_approval" or wait_seconds <= 0 or self.approvals is None:
            return invocation
        deadline = time.monotonic() + min(float(wait_seconds), MAX_APPROVAL_WAIT_SECONDS)
        delay = _WAIT_POLL_FIRST_SECONDS
        # Nothing is held while waiting: each read ends its transaction, so
        # the connection goes back to the pool between reads.
        await self.db.rollback()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return invocation
            await _sleep(min(delay, remaining))
            delay = min(delay * 2, _WAIT_POLL_MAX_SECONDS)
            record = await self._find_call(invocation.run_id, invocation.tool_call_id)
            if record is None:
                await self.db.rollback()
                return invocation
            if record.status == "waiting_approval":
                decision = await self.approvals.decision_for(
                    self.ctx, run_id=record.run_id, tool_call_id=record.tool_call_id
                )
                if decision is None or decision.status == ApprovalStatus.PENDING.value:
                    await self.db.rollback()
                    continue
            # Decided, closed on the server, or taken up by another request:
            # the call continues as a retry sent now would.
            return await self._continue(record, tool, arguments, invocation.idempotency_key)

    async def _execute(
        self,
        tool: CatalogTool,
        arguments: dict[str, Any],
        *,
        run_id: str,
        tool_call_id: str,
        caller_key: str,
        stored_key: str,
        finish_run: bool,
        run_step_id: str | None = None,
        resume_approval: bool = False,
    ) -> ToolInvocation:
        # Not the request id a caller may choose: a repeated request must not
        # find the call's lease to be its own.
        lease_owner = f"tool-invoke:{generate_ulid()}"
        try:
            response: ToolResponse = await self.tool_port.invoke(
                tool_ref=tool.ref,
                parameters=arguments,
                ctx=replace(self.ctx, api_key_requests_spent=True),
                lease_owner=lease_owner,
                # The catalog's policy, MCP tools' included, prices the call.
                tool_policy=dict(tool.policy or {}),
                run_id=run_id,
                tool_call_id=tool_call_id,
                idempotency_key=stored_key,
                run_step_id=run_step_id,
                resume_approval=resume_approval,
                strict_registry=True,
                arguments_from=self._arguments_from(),
            )
        except Exception as exc:
            # The gateway retries through tenacity, which wraps what the tool
            # raised; the caller is owed the refusal itself (400, 403, ...).
            root = unwrap_retry_error(exc)
            if finish_run:
                # The refusal's own decisions stay: they are why the run failed.
                await rollback_keeping_decisions(self.db)
                await self._settle_run(
                    run_id, root, stored_key=stored_key, lease_owner=lease_owner, resumed=resume_approval
                )
            if root is not exc:
                raise root from exc
            raise
        replayed = bool((response.metadata or {}).get("idempotent_replay"))
        status = "succeeded" if response.success else "failed"
        if finish_run and not replayed:
            await self.trace_writer.update_run_status(
                run_id,
                status,
                output_summary=_summary(response.result) if response.success else None,
                error_code=None if response.success else "TOOL_ERROR",
                error_message=None if response.success else (response.error or "")[:2000] or None,
            )
            await self.db.commit()
        return ToolInvocation(
            run_id=run_id,
            tool_call_id=tool_call_id,
            tool_ref=tool.ref,
            status=status,
            idempotency_key=caller_key,
            result=response.result if response.success else None,
            error=None if response.success else response.error,
            replayed=replayed,
        )

    async def _settle_run(
        self,
        run_id: str,
        error: BaseException,
        *,
        stored_key: str,
        lease_owner: str,
        resumed: bool,
    ) -> None:
        """Fail the run of a call the gateway raised on, or return it to waiting, or leave it to another request."""

        if resumed:
            if isinstance(error, ToolCallInFlightError):
                # Another request claimed the approved call first and runs it.
                return
            record = await self._find_record(stored_key)
            if record is not None and record.status == "waiting_approval":
                # Refused before the call was claimed, such as by the
                # member's rate, quota or spend guard: the approval stands,
                # and the same call runs when sent again.
                await self._wait_again(run_id)
                return
            if record is not None and _resumed_elsewhere(record, lease_owner):
                # Refused while another request resumed the call: that
                # request holds it, or ran it, and closes the run.
                return
        await self._fail_run(
            run_id,
            getattr(error, "code", None) or "TOOL_INVOCATION_FAILED",
            str(error),
        )

    async def _wait_again(self, run_id: str) -> None:
        try:
            await self.trace_writer.update_run_status(run_id, "waiting_approval")
            await self.db.commit()
        except Exception:
            logger.warning("Failed to return tool run %s to waiting", run_id, exc_info=True)
            await self.db.rollback()

    async def _fail_run(self, run_id: str, error_code: str, message: str) -> None:
        try:
            await self.trace_writer.update_run_status(
                run_id, "failed", error_code=error_code, error_message=message[:2000]
            )
            await self.db.commit()
        except Exception:
            logger.warning("Failed to close tool run %s", run_id, exc_info=True)
            await self.db.rollback()

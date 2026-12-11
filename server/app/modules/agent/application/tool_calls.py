"""An agent's tool calls: approval before a call, execution through the
governed tool gateway (or a workflow, for workflow tools), and the record of
each call on the run and its response events.

A call a ToolSpec puts behind approval raises ``AgentApprovalInterrupt``; the
run saves a checkpoint and stops, and resumes once the interrupt is answered.
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from app.kernel.commons.errors import (
    ValidationError,
)
from app.kernel.commons.time import utc_now
from app.kernel.ports.approvals import ApprovalRecord
from app.kernel.ports.llm.interface import (
    ChatMessage,
    ToolCall,
)
from app.kernel.ports.tools.interface import ToolResponse
from app.kernel.runtime.runs.content_capture import writer_capture
from app.kernel.runtime.runs.tool_calls import (
    RuntimeToolExecutionService,
    ToolExecutionCommand,
)
from app.kernel.runtime.runs.tool_payloads import (
    summarize_parameters,
    summarize_tool_payload,
)
from app.kernel.runtime.tools.approval import evaluate_tool_approval
from app.modules.agent.application.schemas import AgentRuntimeRequest
from app.modules.agent.application.service_base import AgentServiceBase
from app.modules.agent.runtime.emitter import EventEmitter


class AgentApprovalInterrupt(Exception):
    """Internal control signal for a durable human approval checkpoint."""

    def __init__(self, interrupt: dict[str, Any]) -> None:
        self.interrupt = interrupt
        self.checkpoint: dict[str, Any] | None = None
        super().__init__(str(interrupt.get("message") or "Approval required"))


class AgentToolCalls(AgentServiceBase):
    @staticmethod
    def _approval_interrupt_id(
        run_id: str,
        tool_call_id: str,
        tool_ref: str,
        parameters: dict[str, Any],
    ) -> str:
        fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "run_id": run_id,
                    "tool_call_id": tool_call_id,
                    "tool_ref": tool_ref,
                    "parameters": parameters,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()[:24]
        return f"approval_{fingerprint}"

    def _approval_response(
        self,
        data: AgentRuntimeRequest,
        interrupt_id: str,
    ) -> dict[str, Any] | None:
        return next(
            (
                item
                for item in data.approval_responses
                if str(item.get("interrupt_id") or item.get("interruptId") or "")
                == interrupt_id
            ),
            None,
        )

    async def _require_tool_approval(
        self,
        *,
        data: AgentRuntimeRequest,
        run_id: str,
        tool_call_id: str,
        tool_ref: str,
        tool_type: str,
        parameters: dict[str, Any],
        tool_policy: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        interrupt_id = self._approval_interrupt_id(
            run_id,
            tool_call_id,
            tool_ref,
            parameters,
        )
        resumed = self._approval_response(data, interrupt_id)
        if resumed is not None:
            payload = resumed.get("payload") if isinstance(resumed.get("payload"), dict) else {}
            approved = resumed.get("status") == "resolved" and (
                payload.get("decision", "approved") == "approved"
                and payload.get("approved", True) is not False
            )
            edited_arguments = payload.get("editedArgs")
            if approved and edited_arguments is not None and edited_arguments != parameters:
                raise ValidationError("Edited tool arguments require a new approval")
            # The run acts on the decision either way; the ledger only records
            # that it was made, and by whom.
            if self.approval_ledger is not None:
                await self.approval_ledger.record_decision(
                    self.ctx,
                    run_id=run_id,
                    tool_call_id=tool_call_id,
                    approved=approved,
                )
            return {
                "approved": approved,
                "parameters": parameters,
            }
        gate = evaluate_tool_approval(
            self.ctx,
            tool_ref=tool_ref,
            policy=tool_policy,
            checkpoint_gateway=self.approval_checkpoint_gateway,
            request={
                "run_id": run_id,
                "task_id": data.task_id,
                "thread_id": data.thread_id,
                "agent_id": data.agent_id,
            },
            details={
                "interrupt_id": interrupt_id,
                "tool_call_id": tool_call_id,
                "tool_type": tool_type,
                "parameters": parameters,
            },
        )
        if gate is None:
            return None
        reason = gate.reason
        policy_ref = gate.policy_ref

        if self.approval_ledger is not None:
            # Written before the interrupt is raised, so a task that stops for
            # approval can be opened and answered by someone who was not
            # watching the stream it was raised on.
            await self.approval_ledger.record_pending(
                self.ctx,
                ApprovalRecord(
                    run_id=run_id,
                    task_id=data.task_id,
                    thread_id=data.thread_id,
                    agent_id=data.agent_id,
                    title=f"Approve tool call: {tool_ref}",
                    policy_ref=policy_ref,
                    tool_call_id=tool_call_id,
                    details={
                        "interrupt_id": interrupt_id,
                        "tool_ref": tool_ref,
                        "tool_type": tool_type,
                        "parameters": parameters,
                        "reason": reason,
                        "risk_level": gate.risk_level,
                    },
                    **gate.rule.assignment(utc_now()),
                ),
            )

        raise AgentApprovalInterrupt(
            {
                "id": interrupt_id,
                "reason": "tool_call",
                "message": str(
                    gate.approval_payload.get("title")
                    or f"Approval required before calling {tool_ref}"
                ),
                "toolCallId": tool_call_id,
                "responseSchema": {
                    "type": "object",
                    "properties": {
                        "decision": {"type": "string", "enum": ["approved", "rejected"]},
                    },
                    "required": ["decision"],
                },
                "metadata": {
                    "schemaVersion": 1,
                    "toolRef": tool_ref,
                    "toolType": tool_type,
                    "arguments": summarize_parameters(parameters),
                    "runId": run_id,
                    "taskId": data.task_id,
                    "threadId": data.thread_id,
                    "agentId": data.agent_id,
                    "policyRef": policy_ref,
                    "reason": reason,
                    "riskLevel": gate.risk_level,
                },
            }
        )

    @staticmethod
    def _tool_metrics(
        *,
        tool_ref: str,
        parameters: dict[str, Any],
        status: str,
        tool_type: str = "builtin",
        result: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        return {
            "tool_call": {
                "tool_name": tool_ref,
                "tool_ref": tool_ref,
                "tool_type": tool_type,
                "status": status,
                "arguments": summarize_parameters(parameters or {}),
                "result": summarize_tool_payload(result or {}),
                "metadata": summarize_tool_payload(metadata or {}),
                "error_code": error_code,
                "error_message": error_message,
            }
        }

    async def _append_response_events(
        self,
        response_id: str | None,
        events: list[tuple[str, dict[str, Any]]],
    ) -> None:
        """Mirror tool progress onto the response the run serves, when it has one."""
        if not (self.response_service and response_id):
            return
        response = await self.response_service.get_response(response_id)
        for event_type, payload in events:
            await self.response_service.append_event(
                response=response,
                event_type=event_type,
                payload=payload,
                source="agent",
            )

    async def _execute_tool_call(
        self,
        *,
        data: AgentRuntimeRequest,
        run_id: str,
        tool_call: ToolCall,
        tool_type: str,
        is_workflow_call: bool,
        tool_arguments: dict[str, Any],
        approval: dict[str, Any] | None,
        runtime_tool_execution: RuntimeToolExecutionService | None,
        tool_policy: Any,
        tool_lease_owner: str,
        iteration: int,
        emit: EventEmitter,
        response_id: str | None,
        on_started: Callable[[], None],
    ) -> tuple[ToolResponse, str | None, bool]:
        """Claim, run and settle one tool or workflow call.

        Returns the tool's response, the run step that records it, and whether
        an approver rejected the call. ``on_started`` runs once the call is
        claimed, which is when it counts against the run's tool budget.
        """
        tc = tool_call
        idempotency_key = f"tool:{run_id}:{tc.id}"
        resume_approval = bool(approval is not None and approval.get("approved"))
        direct_tool_claim = None
        tool_step_id = None
        existing_tool_claim = (
            await runtime_tool_execution.get_by_call(run_id=run_id, tool_call_id=tc.id)
            if runtime_tool_execution is not None
            else None
        )
        if existing_tool_claim is not None:
            tool_step_id = existing_tool_claim.run_step.id
        approval_rejected = bool(approval is not None and not approval.get("approved"))
        if approval_rejected and runtime_tool_execution is not None and existing_tool_claim is not None:
            rejected_claim = await runtime_tool_execution.reject_approval(
                ToolExecutionCommand(
                    run_id=run_id,
                    run_step_id=tool_step_id,
                    tool_call_id=tc.id,
                    tool_ref=tc.name,
                    arguments=tool_arguments,
                    idempotency_key=idempotency_key,
                    created_by=self.ctx.user_id,
                )
            )
            tool_step_id = rejected_claim.run_step.id
        if self.trace_writer and tool_step_id is None:
            step = await self.trace_writer.create_step(
                run_id=run_id,
                step_type="tool",
                input_summary=f"tool_ref={tc.name}",
            )
            tool_step_id = step.id
        if runtime_tool_execution is not None and not approval_rejected:
            direct_tool_claim = await runtime_tool_execution.claim(
                ToolExecutionCommand(
                    run_id=run_id,
                    run_step_id=tool_step_id,
                    tool_call_id=tc.id,
                    tool_ref=tc.name,
                    arguments=tool_arguments,
                    idempotency_key=idempotency_key,
                    created_by=self.ctx.user_id,
                    resume_approval=resume_approval,
                )
            )
            tool_step_id = direct_tool_claim.run_step.id

        on_started()
        await emit(
            "agent.tool.rejected" if approval_rejected else "agent.tool.started",
            {
                "tool_ref": tc.name,
                "tool_type": tool_type,
                "tool_call_id": tc.id,
                "arguments": tool_arguments,
            },
        )

        if self.trace_writer and tool_step_id:
            await self.trace_writer.update_step_metrics(
                tool_step_id,
                self._tool_metrics(
                    tool_ref=tc.name,
                    parameters=tool_arguments,
                    status="rejected" if approval_rejected else "started",
                    tool_type=tool_type,
                    metadata={"source": "agent.tool", "iteration": iteration},
                ),
            )
        call_payload = {
            "response_id": response_id,
            "run_id": run_id,
            "tool_call_id": tc.id,
            "tool_name": tc.name,
            "tool_type": tool_type,
            "step_id": tool_step_id,
        }
        opening_events: list[tuple[str, dict[str, Any]]] = [
            ("tool.call.requested", {**call_payload, "status": "requested", "arguments": tool_arguments})
        ]
        if not approval_rejected:
            opening_events.append(("tool.call.started", {**call_payload, "status": "started"}))
        await self._append_response_events(response_id, opening_events)

        try:
            if approval_rejected:
                tool_response = ToolResponse(
                    result=None,
                    success=False,
                    error="Tool call was rejected by the approver",
                    metadata={"source": "agent.approval", "rejected": True},
                )
            elif is_workflow_call:
                if not self.workflow_executor:
                    raise ValidationError(f"Workflow execution is not configured: {tc.name}")
                if direct_tool_claim is not None and direct_tool_claim.replayed:
                    assert runtime_tool_execution is not None
                    cached_response = await runtime_tool_execution.load_cached_response(direct_tool_claim)
                    if cached_response is None:
                        raise RuntimeError("Durable workflow tool replay is unavailable")
                    tool_response = cached_response
                else:
                    if direct_tool_claim is not None:
                        assert runtime_tool_execution is not None
                        await runtime_tool_execution.mark_running(direct_tool_claim.record.id)
                    workflow_result = await self.workflow_executor(tc.name, tool_arguments)
                    workflow_run_id = workflow_result.get("run_id")
                    tool_response = ToolResponse(
                        result={
                            "workflow_ref": tc.name,
                            "workflow_run_id": workflow_run_id,
                            "output": workflow_result.get("output"),
                        },
                        metadata={
                            "source": "agent.workflow",
                            "workflow_ref": tc.name,
                            "workflow_run_id": workflow_run_id,
                        },
                    )
            else:
                if direct_tool_claim is not None and not direct_tool_claim.replayed:
                    assert runtime_tool_execution is not None
                    await runtime_tool_execution.mark_running(direct_tool_claim.record.id)
                tool_response = await self.executor.execute_tool(
                    tool_ref=tc.name,
                    parameters=tool_arguments,
                    ctx=self.ctx,
                    run_id=run_id,
                    tool_call_id=tc.id,
                    idempotency_key=idempotency_key,
                    run_step_id=tool_step_id,
                    resume_approval=resume_approval,
                    lease_owner=tool_lease_owner,
                    tool_policy=tool_policy,
                )
            if direct_tool_claim is not None and not direct_tool_claim.replayed:
                assert runtime_tool_execution is not None
                await runtime_tool_execution.complete(direct_tool_claim.record.id, tool_response)
        except Exception as exc:
            if (
                runtime_tool_execution is not None
                and direct_tool_claim is not None
                and not direct_tool_claim.replayed
            ):
                await runtime_tool_execution.fail(direct_tool_claim.record.id, exc)
            if self.trace_writer and tool_step_id:
                await self.trace_writer.update_step_status(
                    tool_step_id,
                    "failed",
                    metrics=self._tool_metrics(
                        tool_ref=tc.name,
                        parameters=tool_arguments,
                        status="failed",
                        tool_type=tool_type,
                        metadata={"source": "agent.tool", "iteration": iteration},
                        error_code="tool_execution_failed",
                        error_message=str(exc),
                    ),
                    error_message=str(exc),
                )
            await self._append_response_events(
                response_id,
                [
                    (
                        "tool.call.failed",
                        {
                            **call_payload,
                            "status": "failed",
                            "error": {
                                "code": "tool_execution_failed",
                                "message": "Tool execution failed",
                            },
                        },
                    )
                ],
            )
            raise
        return tool_response, tool_step_id, approval_rejected

    async def _record_tool_result(
        self,
        *,
        run_id: str,
        tool_call: ToolCall,
        tool_type: str,
        tool_response: ToolResponse,
        tool_step_id: str | None,
        approval_rejected: bool,
        iteration: int,
        messages: list[ChatMessage],
        tool_call_details: list[dict[str, Any]],
        emit: EventEmitter,
        response_id: str | None,
    ) -> None:
        """Feed a settled call back to the model and record it on the run and response."""
        tc = tool_call
        succeeded = tool_response.success
        tool_content = str(tool_response.result) if succeeded else f"ERROR: {tool_response.error}"
        messages.append(
            ChatMessage(
                role="tool",
                content=tool_content,
                tool_call_id=tc.id,
                name=tc.name,
            )
        )
        response_metadata = tool_response.metadata or {}
        effective_tool_type = str(response_metadata.get("source_kind") or tool_type)
        result_summary = summarize_tool_payload({"result": tool_response.result} if succeeded else {})
        metadata_summary = summarize_tool_payload(response_metadata)
        error = None if succeeded else {"code": "tool_execution_failed", "message": tool_response.error}
        await emit(
            "agent.tool.succeeded",
            {
                "tool_ref": tc.name,
                "tool_type": effective_tool_type,
                "tool_call_id": tc.id,
                "success": succeeded,
                "result": result_summary,
                "metadata": metadata_summary,
                "error": error,
            },
        )
        tool_call_details.append(
            {
                "tool_call_id": tc.id,
                "tool_name": tc.name,
                "tool_type": effective_tool_type,
                "status": "completed" if succeeded else "failed",
                "arguments_json": summarize_parameters(tc.arguments or {}),
                "result_json": result_summary,
                "metadata_json": metadata_summary,
                "error": error,
            }
        )

        if self.trace_writer and tool_step_id and not approval_rejected:
            await self.trace_writer.update_step_status(
                tool_step_id,
                "succeeded" if succeeded else "failed",
                output_summary=json.dumps(
                    summarize_tool_payload(
                        {"result": tool_response.result} if succeeded else {"error": tool_response.error}
                    ),
                    ensure_ascii=False,
                    default=str,
                )[:8192],
                metrics={
                    **(await writer_capture(self.trace_writer, self.ctx)).identifiers(response_metadata),
                    **self._tool_metrics(
                        tool_ref=tc.name,
                        parameters=tc.arguments,
                        status="completed" if succeeded else "failed",
                        tool_type=effective_tool_type,
                        result={"result": tool_response.result} if succeeded else {},
                        metadata={"source": "agent.tool", "iteration": iteration, **response_metadata},
                        error_code=None if succeeded else "tool_execution_failed",
                        error_message=None if succeeded else tool_response.error,
                    ),
                },
                error_message=None if succeeded else tool_response.error,
            )
        await self._append_response_events(
            response_id,
            [
                (
                    "tool.call.completed" if succeeded else "tool.call.failed",
                    {
                        "response_id": response_id,
                        "run_id": run_id,
                        "tool_call_id": tc.id,
                        "tool_name": tc.name,
                        "tool_type": effective_tool_type,
                        "step_id": tool_step_id,
                        "status": "completed" if succeeded else "failed",
                        "result": result_summary,
                        "metadata": metadata_summary,
                        "error": error,
                    },
                )
            ],
        )

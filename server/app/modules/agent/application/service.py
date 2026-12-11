""" service

Agent domain service.
"""

import time
from typing import Any

from sqlalchemy import and_, select

from app.kernel.commons.errors import (
    BudgetExhaustedError,
    CreditExhaustedError,
    KernelError,
    RateLimitExceededError,
    ValidationError,
)
from app.kernel.commons.ids import generate_run_id
from app.kernel.identity.guard import workspace_guard
from app.kernel.ports.llm.interface import (
    ChatMessage,
    ToolCall,
    ToolDefinition,
)
from app.kernel.runtime.db.models.runs import Run
from app.kernel.runtime.runs.tool_calls import (
    RuntimeToolExecutionService,
    ToolExecutionCommand,
)
from app.modules.agent.application.schemas import AgentRuntimeRequest
from app.modules.agent.application.tool_calls import (
    AgentApprovalInterrupt,
    AgentToolCalls,
)
from app.modules.agent.runtime.emitter import EventEmitter, noop_emitter
from app.modules.agent.runtime.planner import PlanResult
from app.settings.settings import settings

# Refusals of spend that end an agent run when its retrieval meets them.
_SPEND_REFUSALS = (BudgetExhaustedError, CreditExhaustedError, RateLimitExceededError)


class AgentService(AgentToolCalls):
    """Agent service for plan-execute-verify."""

    @staticmethod
    def _citation_identity(citation: dict[str, Any]) -> tuple[str, str] | None:
        for field in ("id", "chunk_id", "document_id"):
            value = citation.get(field)
            if isinstance(value, str) and value.strip():
                return field, value.strip()
        for field in ("source_uri", "uri", "url"):
            value = citation.get(field)
            if isinstance(value, str) and value.strip():
                return "uri", value.strip()
        return None

    @classmethod
    def _merge_citations(
        cls,
        *citation_groups: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for citations in citation_groups:
            for citation in citations:
                if not isinstance(citation, dict):
                    continue
                identity = cls._citation_identity(citation)
                if identity is None or identity in seen:
                    continue
                seen.add(identity)
                merged.append(dict(citation))
        return merged

    @classmethod
    def _workflow_output_citations(cls, output: Any) -> list[dict[str, Any]]:
        """Merge canonical and historical workflow citations in stable order."""
        if not isinstance(output, dict):
            return []

        value = output.get("value")
        canonical = value.get("citations") if isinstance(value, dict) else None
        historical = output.get("citations")
        return cls._merge_citations(
            canonical if isinstance(canonical, list) else [],
            historical if isinstance(historical, list) else [],
        )

    def _resolve_agent_trace_subject(self) -> tuple[str, str]:
        return self.ctx.workspace_id, "agent-runtime:v1"

    @staticmethod
    def _serialize_tool_call(tool_call: ToolCall) -> dict[str, Any]:
        return {
            "id": tool_call.id,
            "name": tool_call.name,
            "arguments": tool_call.arguments,
        }

    @classmethod
    def _serialize_message(cls, message: ChatMessage) -> dict[str, Any]:
        return {
            "role": message.role,
            "content": message.content,
            "tool_call_id": message.tool_call_id,
            "tool_calls": [cls._serialize_tool_call(item) for item in message.tool_calls or []],
            "name": message.name,
        }

    @staticmethod
    def _deserialize_tool_call(payload: dict[str, Any]) -> ToolCall:
        return ToolCall(
            id=str(payload.get("id") or ""),
            name=str(payload.get("name") or ""),
            arguments=dict(payload.get("arguments") or {}),
        )

    @classmethod
    def _deserialize_message(cls, payload: dict[str, Any]) -> ChatMessage:
        raw_tool_calls = payload.get("tool_calls")
        return ChatMessage(
            role=str(payload.get("role") or "user"),
            content=payload.get("content") if isinstance(payload.get("content"), str) else None,
            tool_call_id=(
                str(payload.get("tool_call_id")) if payload.get("tool_call_id") else None
            ),
            tool_calls=(
                [
                    cls._deserialize_tool_call(item)
                    for item in raw_tool_calls
                    if isinstance(item, dict)
                ]
                if isinstance(raw_tool_calls, list) and raw_tool_calls
                else None
            ),
            name=str(payload.get("name")) if payload.get("name") else None,
        )

    @staticmethod
    def _attachment_context(metadata: dict[str, Any] | None) -> str:
        contexts = (metadata or {}).get("_attachment_context")
        if not isinstance(contexts, list):
            return ""
        blocks: list[str] = []
        for index, context in enumerate(contexts, start=1):
            if not isinstance(context, dict):
                continue
            name = context.get("name") or f"attachment-{index}"
            text = context.get("text")
            if isinstance(text, str) and text.strip():
                blocks.append(f"[{name}]\n{text}")
        if not blocks:
            return ""
        return "Attached context:\n" + "\n\n".join(blocks)

    @classmethod
    def _message_content_with_attachments(cls, content: str, metadata: dict[str, Any] | None) -> str:
        attachment_context = cls._attachment_context(metadata)
        if not attachment_context:
            return content
        return f"{content}\n\n{attachment_context}" if content else attachment_context

    @workspace_guard("write")
    async def _open_run(self, data: AgentRuntimeRequest, run_id: str, *, resuming: bool) -> str:
        """Mark a resumed run running again, or record a new one; return its ID."""
        if not self.trace_writer:
            return run_id
        if resuming:
            await self._ensure_run_active(run_id)
            await self.trace_writer.update_run_status(run_id, "running")
            return run_id
        subject_id, subject_version_id = self._resolve_agent_trace_subject()
        run = await self.trace_writer.create_run(
            mode="agent",
            subject_kind="agent",
            subject_id=subject_id,
            subject_version_id=subject_version_id,
            input_summary=data.messages[-1].content[:8192],
            run_id=run_id,
            request_id=data.request_id,
        )
        await self.trace_writer.update_run_status(run.id, "running")
        return run.id

    def _initial_messages(self, data: AgentRuntimeRequest, checkpoint: dict[str, Any]) -> list[ChatMessage]:
        """The conversation the loop starts from: a checkpoint's, or the request's within its window."""
        if checkpoint and checkpoint.get("schema_version") != 1:
            raise ValidationError("Unsupported Agent approval checkpoint")
        if checkpoint:
            checkpoint_messages = checkpoint.get("messages")
            if not isinstance(checkpoint_messages, list) or not checkpoint_messages:
                raise ValidationError("Agent approval checkpoint has no message state")
            return [
                self._deserialize_message(item)
                for item in checkpoint_messages
                if isinstance(item, dict)
            ]
        messages = [
            ChatMessage(
                role=m.role,
                content=self._message_content_with_attachments(m.content, m.metadata),
            )
            for m in data.messages
        ]
        return self._apply_context_window(
            messages,
            max_messages=data.context_window_messages,
            max_chars=data.context_window_chars,
        )

    async def _with_rag_context(
        self,
        messages: list[ChatMessage],
        data: AgentRuntimeRequest,
        checkpoint: dict[str, Any],
        run_id: str,
    ) -> tuple[list[ChatMessage], str | None, list[dict[str, Any]]]:
        """Retrieve knowledge for a fresh run; either prepend it or hand it to the planner."""
        rag_context = checkpoint.get("rag_context") if checkpoint else None
        rag_citations: list[dict[str, Any]] = list(checkpoint.get("citations") or [])
        if not checkpoint and data.knowledge_refs:
            try:
                rag_context, rag_citations = await self._retrieve_rag_context(
                    knowledge_refs=data.knowledge_refs,
                    query=data.messages[-1].content,
                    top_k=data.rag_top_k,
                    run_id=run_id,
                )
            except _SPEND_REFUSALS as refusal:
                # Before the run's own error handling starts: close it here.
                if self.trace_writer:
                    await self.trace_writer.update_run_status(
                        run_id,
                        "failed",
                        error_code=refusal.code,
                        error_message=refusal.message,
                    )
                raise

        if not checkpoint and rag_context and data.rag_strategy == "system_message":
            messages = [ChatMessage(role="system", content=f"Retrieved context:\n{rag_context}"), *messages]
            rag_context = None
        return messages, rag_context, rag_citations

    async def _resolve_tool_setup(
        self, data: AgentRuntimeRequest
    ) -> tuple[list[ToolDefinition] | None, frozenset[str], dict[str, Any]]:
        """Tool definitions for function calling, the refs the run may call, and their policies."""
        resolved_tool_refs = list(data.tool_refs or [])
        tool_definitions = None
        if self.tool_resolver and resolved_tool_refs:
            tool_definitions = await self.tool_resolver.resolve(resolved_tool_refs, self.ctx)
        if data.workflow_refs:
            workflow_definitions = [
                ToolDefinition(
                    name=ref,
                    description=f"Execute bound workflow {ref}",
                    parameters=await self._workflow_tool_parameters(ref),
                )
                for ref in data.workflow_refs
            ]
            tool_definitions = [*(tool_definitions or []), *workflow_definitions]
        allowed_action_refs = frozenset([*resolved_tool_refs, *(data.workflow_refs or [])])
        # Only policies that were resolved: a tool without one is priced and
        # gated by the gateway's own lookup, not as if it declared nothing.
        tool_policies = {
            definition.name: definition.policy
            for definition in tool_definitions or []
            if definition.policy is not None
        }
        return tool_definitions, allowed_action_refs, tool_policies

    async def run(
        self,
        data: AgentRuntimeRequest,
        *,
        existing_run_id: str | None = None,
        response_id: str | None = None,
        event_emitter: EventEmitter | None = None,
        emit_response_events: bool = True,
    ) -> dict[str, Any]:
        """Run agent loop."""
        if not isinstance(data, AgentRuntimeRequest):
            raise TypeError("AgentService.run requires AgentRuntimeRequest")
        emit = event_emitter or noop_emitter
        run_id = existing_run_id or generate_run_id()
        if settings.agent_rate_limit_per_minute:
            await self.rate_limiter.check_rate_limit(
                key=f"agent:run:{self.ctx.tenant_id}:{self.ctx.workspace_id}:{self.ctx.user_id or 'anonymous'}",
                limit=settings.agent_rate_limit_per_minute,
                window_seconds=60,
            )
        run_id = await self._open_run(data, run_id, resuming=bool(existing_run_id))

        checkpoint = data.approval_checkpoint or {}
        messages = self._initial_messages(data, checkpoint)
        messages, rag_context, rag_citations = await self._with_rag_context(messages, data, checkpoint, run_id)

        model = data.model_ref
        iterations = int(checkpoint.get("iterations") or 0)
        final_response = str(checkpoint.get("final_response") or "")
        reasoning_parts: list[str] = list(checkpoint.get("reasoning_parts") or [])
        tokens_prompt = int(checkpoint.get("tokens_prompt") or 0)
        tokens_completion = int(checkpoint.get("tokens_completion") or 0)
        finish_reason = checkpoint.get("finish_reason")
        tool_calls = int(checkpoint.get("tool_calls") or 0)
        tool_call_details: list[dict[str, Any]] = list(
            checkpoint.get("tool_call_details") or []
        )
        llm_calls = int(checkpoint.get("llm_calls") or 0)
        failures = int(checkpoint.get("failures") or 0)
        budget_exceeded = bool(checkpoint.get("budget_exceeded", False))
        budget_reason = checkpoint.get("budget_reason")
        started_at = time.monotonic()
        elapsed_before_resume = float(checkpoint.get("elapsed_seconds") or 0.0)
        cost_total = float(checkpoint.get("cost_total") or 0.0)
        pending_tool_calls = (
            [
                self._deserialize_tool_call(item)
                for item in checkpoint.get("pending_tool_calls") or []
                if isinstance(item, dict)
            ]
            if checkpoint
            else []
        )
        if checkpoint and not pending_tool_calls:
            raise ValidationError("Agent approval checkpoint has no pending tool call")
        tool_lease_owner = str(self.ctx.request_id or f"agent:{run_id}")
        runtime_tool_execution = (
            RuntimeToolExecutionService(
                db=self.db,
                ctx=self.ctx,
                trace_writer=self.trace_writer,
                lease_owner=tool_lease_owner,
                storage_port=getattr(self.executor.tool_port, "storage_port", None),
            )
            if self.trace_writer
            else None
        )

        def set_budget(reason: str) -> None:
            nonlocal budget_exceeded, budget_reason, final_response, finish_reason
            budget_exceeded = True
            budget_reason = reason
            finish_reason = reason
            if not final_response:
                final_response = f"Agent stopped: {reason}."

        def check_runtime_budget() -> bool:
            if data.max_runtime_seconds is None:
                return False
            elapsed = elapsed_before_resume + (time.monotonic() - started_at)
            if elapsed >= data.max_runtime_seconds:
                set_budget("time_budget_exceeded")
                return True
            return False

        async def check_cost_budget() -> bool:
            nonlocal cost_total
            if data.max_cost is None:
                return False
            cost_total = await self._get_cost_total(run_id, data.cost_currency)
            if cost_total >= data.max_cost:
                set_budget("cost_budget_exceeded")
                return True
            return False

        def handle_failure(message: str, reason: str) -> bool:
            nonlocal failures, final_response, finish_reason
            if failures <= data.max_failures:
                return False
            if data.failure_strategy == "continue":
                failures = 0
                return False
            if data.failure_strategy == "abort":
                raise ValidationError(message)
            final_response = message
            finish_reason = reason
            return True

        tool_definitions, allowed_action_refs, tool_policies = await self._resolve_tool_setup(data)

        try:
            await emit("agent.run.started", {"run_id": run_id})
            while pending_tool_calls or iterations < data.max_iterations:
                await self._ensure_run_active(run_id)
                if check_runtime_budget():
                    break
                resuming_pending_tools = bool(pending_tool_calls)
                if resuming_pending_tools:
                    plan = PlanResult(
                        action="tool",
                        tool_calls=list(pending_tool_calls),
                        response=None,
                        raw={},
                        tokens_prompt=0,
                        tokens_completion=0,
                        finish_reason=finish_reason,
                    )
                    pending_tool_calls = []
                else:
                    if data.max_llm_calls is not None and llm_calls >= data.max_llm_calls:
                        set_budget("llm_budget_exceeded")
                        break
                    iterations += 1
                    plan_step_id = None
                    if self.trace_writer:
                        step = await self.trace_writer.create_step(
                            run_id=run_id,
                            step_type="agent_plan",
                            input_summary=f"iteration={iterations}",
                            status="running",
                        )
                        plan_step_id = step.id

                    await emit("agent.plan.started", {"iteration": iterations})
                    llm_cost_count_before = await self._count_llm_token_cost_entries(run_id)
                    try:
                        plan = await self.planner.plan(
                            messages=messages,
                            tool_definitions=tool_definitions,
                            model=model,
                            temperature=data.temperature,
                            run_id=run_id,
                            rag_context=rag_context,
                            reasoning_effort=data.reasoning_effort,
                        )
                    except Exception as exc:
                        if self.trace_writer and plan_step_id:
                            await self.trace_writer.update_step_status(
                                plan_step_id,
                                "failed",
                                error_message=str(exc),
                            )
                        raise
                    llm_calls += 1
                    await self._ensure_run_active(run_id)
                    tokens_prompt += plan.tokens_prompt
                    tokens_completion += plan.tokens_completion
                    finish_reason = plan.finish_reason or finish_reason
                    await emit(
                        "agent.plan.succeeded",
                        {"action": plan.action, "iteration": iterations},
                    )
                    if data.show_reasoning and plan.reasoning:
                        reasoning_parts.append(plan.reasoning)
                        await emit(
                            "agent.reasoning.completed",
                            {
                                "iteration": iterations,
                                "content": plan.reasoning,
                            },
                        )
                    if (
                        self.trace_writer
                        and plan_step_id
                        and (plan.tokens_prompt or plan.tokens_completion)
                        and await self._count_llm_token_cost_entries(run_id) == llm_cost_count_before
                    ):
                        await self.trace_writer.record_cost(
                            run_id=run_id,
                            step_id=plan_step_id,
                            billing_basis="tokens",
                            billed_quantity=(plan.tokens_prompt or 0) + (plan.tokens_completion or 0),
                            # The model port priced nothing: the tokens are kept,
                            # unpriced, rather than read as a free call.
                            pricing_snapshot_json={"reason": "llm_port_recorded_no_cost"},
                            model_ref=model,
                            source_port="llm",
                            operation="chat",
                            prompt_tokens=plan.tokens_prompt,
                            completion_tokens=plan.tokens_completion,
                            total_tokens=(plan.tokens_prompt or 0) + (plan.tokens_completion or 0),
                        )
                    if await check_cost_budget():
                        break

                    if self.trace_writer and plan_step_id:
                        await self.trace_writer.update_step_status(
                            plan_step_id,
                            "succeeded",
                            output_summary=f"action={plan.action}",
                            metrics={
                                "tokens_prompt": plan.tokens_prompt,
                                "tokens_completion": plan.tokens_completion,
                            },
                        )

                    if data.max_tokens_total is not None:
                        total_tokens = tokens_prompt + tokens_completion
                        if total_tokens >= data.max_tokens_total:
                            set_budget("token_budget_exceeded")
                            break

                if plan.action == "tool":
                    if not plan.tool_calls:
                        failures += 1
                        messages.append(
                            ChatMessage(role="assistant", content="Planner error: no tool calls returned.")
                        )
                        if handle_failure("Planner failed to select tool.", "planner_failed"):
                            break
                        continue

                    if tool_calls >= data.max_tool_calls:
                        set_budget("tool_budget_exceeded")
                        break

                    if not resuming_pending_tools:
                        messages.append(ChatMessage(
                            role="assistant",
                            content=None,
                            tool_calls=plan.tool_calls,
                        ))

                    tool_failed_break = False
                    for tool_call_index, tc in enumerate(plan.tool_calls):
                        await self._ensure_run_active(run_id)
                        if tc.name not in allowed_action_refs:
                            raise ValidationError(f"Tool not allowed: {tc.name}")
                        is_workflow_call = tc.name in (data.workflow_refs or [])
                        tool_type = "workflow" if is_workflow_call else "builtin"
                        tool_arguments = (
                            await self._workflow_arguments_with_defaults(tc.arguments or {}, data)
                            if is_workflow_call
                            else (tc.arguments or {})
                        )

                        try:
                            approval = await self._require_tool_approval(
                                data=data,
                                run_id=run_id,
                                tool_call_id=tc.id,
                                tool_ref=tc.name,
                                tool_type=tool_type,
                                parameters=tool_arguments,
                                tool_policy=tool_policies.get(tc.name),
                            )
                        except AgentApprovalInterrupt as approval_interrupt:
                            if runtime_tool_execution is not None:
                                waiting_claim = await runtime_tool_execution.prepare_waiting_approval(
                                    ToolExecutionCommand(
                                        run_id=run_id,
                                        tool_call_id=tc.id,
                                        tool_ref=tc.name,
                                        arguments=tool_arguments,
                                        idempotency_key=f"tool:{run_id}:{tc.id}",
                                        created_by=self.ctx.user_id,
                                    )
                                )
                                approval_interrupt.interrupt.setdefault("metadata", {})[
                                    "runStepId"
                                ] = waiting_claim.run_step.id
                            approval_interrupt.checkpoint = {
                                "schema_version": 1,
                                "messages": [
                                    self._serialize_message(message) for message in messages
                                ],
                                "pending_tool_calls": [
                                    self._serialize_tool_call(item)
                                    for item in plan.tool_calls[tool_call_index:]
                                ],
                                "iterations": iterations,
                                "final_response": final_response,
                                "reasoning_parts": reasoning_parts,
                                "tokens_prompt": tokens_prompt,
                                "tokens_completion": tokens_completion,
                                "finish_reason": finish_reason,
                                "tool_calls": tool_calls,
                                "tool_call_details": tool_call_details,
                                "llm_calls": llm_calls,
                                "failures": failures,
                                "budget_exceeded": budget_exceeded,
                                "budget_reason": budget_reason,
                                "cost_total": cost_total,
                                "elapsed_seconds": elapsed_before_resume
                                + (time.monotonic() - started_at),
                                "rag_context": rag_context,
                                "citations": rag_citations,
                            }
                            await emit(
                                "agent.approval.required",
                                {"run_id": run_id, "interrupt": approval_interrupt.interrupt},
                            )
                            raise

                        if approval is not None:
                            tool_arguments = dict(approval.get("parameters") or tool_arguments)

                        def count_tool_call() -> None:
                            nonlocal tool_calls
                            tool_calls += 1

                        tool_response, tool_step_id, approval_rejected = await self._execute_tool_call(
                            data=data,
                            run_id=run_id,
                            tool_call=tc,
                            tool_type=tool_type,
                            is_workflow_call=is_workflow_call,
                            tool_arguments=tool_arguments,
                            approval=approval,
                            runtime_tool_execution=runtime_tool_execution,
                            tool_policy=tool_policies.get(tc.name),
                            tool_lease_owner=tool_lease_owner,
                            iteration=iterations,
                            emit=emit,
                            response_id=response_id if emit_response_events else None,
                            on_started=count_tool_call,
                        )
                        if (
                            is_workflow_call
                            and tool_response.success
                            and isinstance(tool_response.result, dict)
                        ):
                            rag_citations = self._merge_citations(
                                rag_citations,
                                self._workflow_output_citations(tool_response.result.get("output")),
                            )
                        await self._record_tool_result(
                            run_id=run_id,
                            tool_call=tc,
                            tool_type=tool_type,
                            tool_response=tool_response,
                            tool_step_id=tool_step_id,
                            approval_rejected=approval_rejected,
                            iteration=iterations,
                            messages=messages,
                            tool_call_details=tool_call_details,
                            emit=emit,
                            response_id=response_id if emit_response_events else None,
                        )

                        if not tool_response.success:
                            failures += 1
                            if handle_failure(
                                f"Tool failed after {failures} attempts: {tool_response.error}",
                                "tool_failed",
                            ):
                                tool_failed_break = True
                                break

                    if tool_failed_break:
                        break
                    if await check_cost_budget():
                        break
                    continue

                if plan.action == "respond":
                    final_response = str(plan.response or "")
                    break

                failures += 1
                messages.append(
                    ChatMessage(role="assistant", content="Planner returned unknown action.")
                )
                if handle_failure("Agent returned unknown action.", "planner_failed"):
                    break

            if not final_response:
                final_response = "Agent reached max iterations."
                finish_reason = finish_reason or "max_iterations"

            if data.verify and not budget_exceeded and not check_runtime_budget():
                await self._ensure_run_active(run_id)
                if data.max_llm_calls is not None and llm_calls >= data.max_llm_calls:
                    set_budget("llm_budget_exceeded")
                else:
                    verify_step_id = None
                    if self.trace_writer:
                        step = await self.trace_writer.create_step(
                            run_id=run_id,
                            step_type="other",
                            input_summary="verify_response",
                        )
                        verify_step_id = step.id
                        await self.trace_writer.update_step_status(verify_step_id, "running")

                    try:
                        llm_cost_count_before = await self._count_llm_token_cost_entries(run_id)
                        verify_result = await self.verifier.verify(
                            messages,
                            final_response,
                            model=model,
                            run_id=run_id,
                        )
                    except Exception as exc:
                        if self.trace_writer and verify_step_id:
                            await self.trace_writer.update_step_status(
                                verify_step_id,
                                "failed",
                                error_message=str(exc),
                            )
                        raise
                    llm_calls += 1
                    tokens_prompt += verify_result.tokens_prompt
                    tokens_completion += verify_result.tokens_completion
                    finish_reason = verify_result.finish_reason or finish_reason
                    if (
                        self.trace_writer
                        and verify_step_id
                        and (verify_result.tokens_prompt or verify_result.tokens_completion)
                        and await self._count_llm_token_cost_entries(run_id) == llm_cost_count_before
                    ):
                        await self.trace_writer.record_cost(
                            run_id=run_id,
                            step_id=verify_step_id,
                            billing_basis="tokens",
                            billed_quantity=(verify_result.tokens_prompt or 0) + (verify_result.tokens_completion or 0),
                            # The model port priced nothing: the tokens are kept,
                            # unpriced, rather than read as a free call.
                            pricing_snapshot_json={"reason": "llm_port_recorded_no_cost"},
                            model_ref=model,
                            source_port="llm",
                            operation="chat",
                            prompt_tokens=verify_result.tokens_prompt,
                            completion_tokens=verify_result.tokens_completion,
                            total_tokens=(verify_result.tokens_prompt or 0) + (verify_result.tokens_completion or 0),
                        )
                    await check_cost_budget()

                    if data.max_tokens_total is not None:
                        total_tokens = tokens_prompt + tokens_completion
                        if total_tokens >= data.max_tokens_total:
                            set_budget("token_budget_exceeded")

                    if self.trace_writer and verify_step_id:
                        status = "succeeded" if verify_result.ok else "failed"
                        await self.trace_writer.update_step_status(
                            verify_step_id,
                            status,
                            output_summary="ok" if verify_result.ok else "not_ok",
                            metrics={
                                "tokens_prompt": verify_result.tokens_prompt,
                                "tokens_completion": verify_result.tokens_completion,
                            },
                            error_message=None if verify_result.ok else verify_result.reason,
                        )

                    if not verify_result.ok:
                        reason = verify_result.reason
                        if reason:
                            final_response = f"Agent verification failed: {reason}"
                        else:
                            final_response = "Agent verification failed."
                        finish_reason = "verification_failed"

            await self._ensure_run_active(run_id)
            await emit("agent.response.succeeded", {"output": final_response})
            await emit("agent.run.succeeded", {"run_id": run_id, "status": "succeeded"})
            if self.trace_writer:
                await self.trace_writer.update_run_status(
                    run_id,
                    "succeeded",
                    output_summary=final_response[:8192],
                )
        except AgentApprovalInterrupt as exc:
            if self.trace_writer:
                await self.trace_writer.update_run_status(
                    run_id,
                    "waiting_approval",
                    output_summary=str(exc)[:8192],
                )
            return {
                "run_id": run_id,
                "request_id": data.request_id,
                "status": "waiting_approval",
                "interrupt": exc.interrupt,
                "checkpoint": exc.checkpoint,
                "output": "",
                "reasoning": "\n\n".join(reasoning_parts) or None,
                "model": model,
                "iterations": iterations,
                "tokens_prompt": tokens_prompt,
                "tokens_completion": tokens_completion,
                "finish_reason": "interrupt",
                "tool_calls": tool_calls,
                "tool_call_details": tool_call_details,
                "llm_calls": llm_calls,
                "failures": failures,
                "budget_exceeded": budget_exceeded,
                "budget_reason": budget_reason,
                "cost_total": cost_total,
                "citations": rag_citations,
            }
        except Exception as exc:
            canceled = isinstance(exc, KernelError) and exc.code == "AGENT_RUN_CANCELED"
            if canceled:
                await emit("agent.run.canceled", {"run_id": run_id, "status": "canceled"})
            elif self.trace_writer:
                await self.trace_writer.update_run_status(
                    run_id,
                    "failed",
                    output_summary=str(exc)[:8192],
                )
            raise

        return {
            "run_id": run_id,
            "request_id": data.request_id,
            "output": final_response,
            "reasoning": "\n\n".join(reasoning_parts) or None,
            "model": model,
            "iterations": iterations,
            "tokens_prompt": tokens_prompt,
            "tokens_completion": tokens_completion,
            "finish_reason": finish_reason,
            "tool_calls": tool_calls,
            "tool_call_details": tool_call_details,
            "llm_calls": llm_calls,
            "failures": failures,
            "budget_exceeded": budget_exceeded,
            "budget_reason": budget_reason,
            "cost_total": cost_total,
            "citations": rag_citations,
        }

    async def _get_cost_total(self, run_id: str, currency: str) -> float:
        """Get total cost for a run, the runs it started (its retrieval) included."""
        from sqlalchemy import func, or_

        from app.kernel.runtime.db.models.runs import RunCostEntry

        runs = select(Run.id).where(
            and_(
                Run.tenant_id == self.ctx.tenant_id,
                Run.workspace_id == self.ctx.workspace_id,
                or_(Run.id == run_id, Run.parent_run_id == run_id),
            )
        )
        query = select(func.coalesce(func.sum(RunCostEntry.amount), 0)).where(
            and_(
                RunCostEntry.run_id.in_(runs),
                RunCostEntry.tenant_id == self.ctx.tenant_id,
                RunCostEntry.workspace_id == self.ctx.workspace_id,
                RunCostEntry.currency == currency,
            )
        )
        result = (await self.db.exec(query)).one()
        value = self._scalar_value(result)
        return float(value or 0)

    async def _count_llm_token_cost_entries(self, run_id: str) -> int:
        """Count LLM token cost entries already written for this run."""
        if not self.trace_writer:
            return 0
        from sqlalchemy import func, select

        from app.kernel.runtime.db.models.runs import RunCostEntry

        query = select(func.count(RunCostEntry.id)).where(
            and_(
                RunCostEntry.run_id == run_id,
                RunCostEntry.tenant_id == self.ctx.tenant_id,
                RunCostEntry.workspace_id == self.ctx.workspace_id,
                RunCostEntry.billing_basis == "tokens",
                RunCostEntry.model_ref.is_not(None),
            )
        )
        result = (await self.db.exec(query)).one()
        value = self._scalar_value(result)
        return int(value or 0)

    @staticmethod
    def _scalar_value(result: Any) -> Any:
        """Extract a scalar from SQLModel/SQLAlchemy scalar, tuple, or Row results."""
        if isinstance(result, list | tuple):
            return result[0]
        try:
            return result[0]
        except Exception:
            return result

    async def _workflow_tool_parameters(self, workflow_ref: str) -> dict[str, Any]:
        return await self.capability_catalog.workflow_input_schema(workflow_ref)

    async def _workflow_arguments_with_defaults(
        self,
        arguments: dict[str, Any],
        data: AgentRuntimeRequest,
    ) -> dict[str, Any]:
        merged = dict(arguments or {})
        merged.setdefault("model_ref", data.model_ref)
        if data.knowledge_refs:
            defaults = await self.capability_catalog.knowledge_runtime_defaults(
                data.knowledge_refs[0]
            )
            for key, value in defaults.items():
                merged.setdefault(key, value)
        return merged

    async def _retrieve_rag_context(
        self,
        knowledge_refs: list[str],
        query: str,
        top_k: int = 5,
        run_id: str | None = None,
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """Retrieve context from knowledge bases for RAG injection."""
        from app.modules.knowledge.runtime.tool_entrypoint import knowledge_query

        chunks: list[str] = []
        citations: list[dict[str, Any]] = []
        for ref in knowledge_refs:
            # knowledge_refs are in format "knowledge:kb_id" or just "kb_id"
            kb_id = ref.split(":")[-1] if ":" in ref else ref
            step_id = None
            if self.trace_writer and run_id:
                step = await self.trace_writer.create_step(
                    run_id=run_id,
                    step_type="retrieval",
                    step_id=f"rag:{kb_id}",
                    node_id=kb_id,
                    input_summary=query,
                )
                step_id = step.id
                await self.trace_writer.update_step_status(step_id, "running")
            try:
                response = await knowledge_query(
                    knowledge_id=kb_id,
                    query=query,
                    top_k=top_k,
                    ctx=self.ctx,
                    parent_run_id=run_id,
                )
                results = response.get("results") or []
                response_citations = response.get("citations") or []
                score_values = [
                    float(result["score"])
                    for result in results
                    if isinstance(result, dict)
                    and isinstance(result.get("score"), int | float)
                    and not isinstance(result.get("score"), bool)
                ]
                for result in response.get("results") or []:
                    text = result.get("text") or result.get("content") or ""
                    if text:
                        chunks.append(text)
                results_by_chunk = {
                    str(result.get("chunk_id")): result
                    for result in results
                    if isinstance(result, dict) and result.get("chunk_id")
                }
                results_by_document = {
                    str(result.get("document_id")): result
                    for result in results
                    if isinstance(result, dict) and result.get("document_id")
                }
                for index, citation in enumerate(response_citations):
                    if isinstance(citation, dict):
                        result = results_by_chunk.get(str(citation.get("chunk_id")))
                        if result is None:
                            result = results_by_document.get(
                                str(citation.get("document_id"))
                            )
                        if result is None and index < len(results):
                            candidate = results[index]
                            result = candidate if isinstance(candidate, dict) else None
                        metadata = dict((result or {}).get("metadata") or {})
                        normalized = {
                            **citation,
                            "knowledge_id": citation.get("knowledge_id") or kb_id,
                        }
                        for field in (
                            "title",
                            "doc_key",
                            "source_uri",
                            "chunk_no",
                            "page_no",
                            "section_path",
                        ):
                            if normalized.get(field) is None:
                                value = metadata.get(field)
                                if value is None and result is not None:
                                    value = result.get(field)
                                if value is not None:
                                    normalized[field] = value
                        citations.append(normalized)
                if self.trace_writer and step_id:
                    await self.trace_writer.update_step_status(
                        step_id,
                        "succeeded",
                        output_summary=f"{len(results)} result(s), {len(response_citations)} citation(s)",
                        metrics={
                            "knowledge_id": kb_id,
                            "query": query,
                            "top_k": top_k,
                            "result_count": len(results),
                            "citation_count": len(response_citations),
                            "avg_score": (sum(score_values) / len(score_values)) if score_values else None,
                        },
                    )
            except Exception as exc:
                refusal = exc if isinstance(exc, KernelError) else None
                if self.trace_writer and step_id:
                    await self.trace_writer.update_step_status(
                        step_id,
                        "failed",
                        output_summary="RAG retrieval failed",
                        metrics={
                            "knowledge_id": kb_id,
                            "query": query,
                            "top_k": top_k,
                            "result_count": 0,
                            "citation_count": 0,
                        },
                        # The refusal itself (a policy, a model the key may
                        # not use) shows on the step, not only that it failed.
                        error_code=refusal.code if refusal else "rag_retrieval_failed",
                        error_message=(
                            refusal.message if refusal else f"RAG retrieval failed for {kb_id}"
                        ),
                    )
                if isinstance(exc, _SPEND_REFUSALS):
                    # A spent budget, an empty balance or a rate limit ends the
                    # run with that refusal; the answer would meet it anyway.
                    raise
                continue

        if not chunks:
            return None, citations
        return "\n---\n".join(chunks), citations

    def _apply_context_window(
        self,
        messages: list[ChatMessage],
        *,
        max_messages: int | None,
        max_chars: int | None,
    ) -> list[ChatMessage]:
        """Trim trusted history while preserving published instructions and input."""
        system_messages = [message for message in messages if message.role == "system"]
        conversation = [message for message in messages if message.role != "system"]
        if max_messages is not None:
            conversation = conversation[-max_messages:]
        if max_chars is None:
            return [*system_messages, *conversation]

        remaining = max(max_chars - sum(len(message.content or "") for message in system_messages), 0)
        kept: list[ChatMessage] = []
        for msg in reversed(conversation):
            content = msg.content or ""
            if not kept:
                # The current user turn must never disappear because older context
                # or a long published system prompt consumed the configured budget.
                kept.append(ChatMessage(role=msg.role, content=content, images=msg.images))
                remaining = max(remaining - len(content), 0)
                continue
            if len(content) <= remaining:
                kept.append(ChatMessage(role=msg.role, content=content, images=msg.images))
                remaining -= len(content)
                continue
            if remaining <= 0:
                break
            sliced = content[-remaining:]
            kept.append(ChatMessage(role=msg.role, content=sliced, images=msg.images))
            remaining = 0
            break
        return [*system_messages, *reversed(kept)]

""" policy

Tool port policies: timeout/retry/rate-limit/audit/egress.
"""

import json
import math
from typing import Any
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.trace import Tracer

from app.kernel.commons.errors import (
    BudgetExhaustedError,
    ForbiddenError,
    KernelError,
    TimeoutError,
    UnpricedCallRefusedError,
    ValidationError,
)
from app.kernel.commons.ids import generate_ulid
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.contracts.tool_call import (
    ToolCallError,
    ToolCallRequest,
    ToolCallResult,
)
from app.kernel.ports.common.audit import log_gateway_request
from app.kernel.ports.common.credit import CreditGuard, check_spend, check_unpriced
from app.kernel.ports.common.policy import (
    error_details,
    resolve_run_id,
    run_with_timeout_retry,
    unwrap_retry_error,
)
from app.kernel.ports.common.rate_limiter import RateLimiter
from app.kernel.ports.common.spans import call_span
from app.kernel.ports.safety.interface import (
    ContentSafetyPort,
    SafetyDecision,
    SafetyDirection,
)
from app.kernel.ports.secrets.interface import SecretsPort
from app.kernel.ports.storage.interface import StoragePort
from app.kernel.ports.tools.interface import ToolPort, ToolResponse
from app.kernel.ports.tools.pricing import (
    ToolCallPricing,
    declared_call_pricing,
    unpriced_call,
)
from app.kernel.runtime.runs.content_capture import writer_capture
from app.kernel.runtime.runs.tool_calls import (
    RuntimeToolExecutionService,
    ToolExecutionCommand,
)
from app.kernel.runtime.runs.tool_payloads import (
    summarize_parameters,
    summarize_tool_payload,
)
from app.kernel.runtime.runs.writer import TraceWriter
from app.kernel.security.decisions import record_policy_decision
from app.kernel.security.egress import check_egress_policy, iter_network_urls
from app.kernel.security.secret_references import refuse_secret_reference
from app.kernel.security.secret_values import scrub_secret_values


def _provider_from_tool_ref(tool_ref: str) -> str | None:
    if not tool_ref:
        return None
    if tool_ref.startswith("tool:"):
        parts = tool_ref.split(":")
        if len(parts) >= 2:
            return parts[1]
    return None


class ToolPolicyGateway(ToolPort):
    """Tool port with policy enforcement."""

    def __init__(
        self,
        gateway: ToolPort,
        ctx: RequestContext,
        trace_writer: TraceWriter | None = None,
        storage_port: StoragePort | None = None,
        secrets_port: SecretsPort | None = None,
        timeout_seconds: int = 30,
        max_retries: int = 2,
        enable_egress_check: bool = True,
        rate_limit_per_minute: int | None = None,
        daily_quota: int | None = None,
        rate_limiter: RateLimiter | None = None,
        otel_tracer: Tracer | None = None,
        credit_guard: CreditGuard | None = None,
        content_safety: ContentSafetyPort | None = None,
        inspect_results: bool = True,
    ):
        """Initialize policy gateway.

        Args:
            gateway: Underlying tool gateway.
            ctx: Request context.
            trace_writer: Optional trace writer.
            timeout_seconds: Request timeout.
            max_retries: Maximum retries.
            enable_egress_check: Enable egress policy check.
            rate_limit_per_minute: Optional rate limit per minute.
            daily_quota: Optional daily request quota.
            rate_limiter: Optional rate limiter instance.
            content_safety: Optional content safety provider for results.
            inspect_results: Whether a call's result is inspected as content
                entering the runtime.
        """
        self.gateway = gateway
        self.ctx = ctx
        self.trace_writer = trace_writer
        self.storage_port = storage_port
        self.secrets_port = secrets_port
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.enable_egress_check = enable_egress_check
        self.rate_limit_per_minute = rate_limit_per_minute
        self.daily_quota = daily_quota
        self.rate_limiter = rate_limiter or RateLimiter()
        self.otel_tracer = otel_tracer or trace.get_tracer("soit.tools")
        self.credit_guard = credit_guard
        self.content_safety = content_safety
        self.inspect_results = inspect_results

    def register_builtin(self, tool_ref: str, ctx: RequestContext) -> bool:
        """Register a built-in tool through the wrapped gateway when supported."""
        register = getattr(self.gateway, "register_builtin", None)
        if register is None:
            return False
        return bool(register(tool_ref, ctx))

    def get_tool_policy(
        self,
        tool_ref: str,
        ctx: RequestContext,
    ) -> dict[str, Any]:
        """Return ToolSpec policy through the wrapped gateway when supported."""

        get_policy = getattr(self.gateway, "get_tool_policy", None)
        if get_policy is None:
            return {}
        return dict(get_policy(tool_ref, ctx) or {})

    def _call_pricing(self, tool_ref: str, declared: Any, response: ToolResponse) -> ToolCallPricing:
        """What one completed call is charged, from the tool's declared price."""

        if not response.success:
            # Not charged: most failures (an unreachable server, a refused
            # address, a tool that raised) never reached what the price bills.
            return unpriced_call("tool_call_failed", tool_ref=tool_ref)
        return self._declared_pricing(tool_ref, declared)

    def _declared_pricing(self, tool_ref: str, declared: Any) -> ToolCallPricing:
        """What a call that succeeds is charged, known before the call."""

        if isinstance(declared, dict):
            # The policy the caller resolved from the catalog.
            return declared_call_pricing(declared, tool_ref=tool_ref)
        try:
            policy = self.get_tool_policy(tool_ref, self.ctx)
        except Exception:
            # Pricing never fails a call that has already run.
            policy = {}
        if not policy and tool_ref.startswith("mcp_tool:"):
            # An MCP server's tools are priced from the workspace catalog,
            # which this caller did not pass; not the same as no price.
            return unpriced_call("tool_pricing_not_resolved", tool_ref=tool_ref)
        return declared_call_pricing(policy, tool_ref=tool_ref)

    def _contains_secret_id(self, value: Any) -> bool:
        if isinstance(value, dict):
            if "secret_id" in value:
                return True
            return any(self._contains_secret_id(item) for item in value.values())
        if isinstance(value, list):
            return any(self._contains_secret_id(item) for item in value)
        return False

    def _redacted_secret_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Build redacted payload for secret references."""
        redacted = {}
        secret_id = payload.get("secret_id")
        if secret_id:
            redacted["secret_id"] = secret_id
        signing_policy_ref = payload.get("signing_policy_ref")
        if signing_policy_ref:
            redacted["signing_policy_ref"] = signing_policy_ref
        return redacted

    async def _resolve_secrets(self, value: Any, injected: dict[str, str]) -> tuple[Any, Any]:
        """Resolve each reference, noting every injected value in ``injected``."""
        if isinstance(value, dict):
            if "secret_id" in value:
                secret_id = value.get("secret_id")
                if not secret_id:
                    raise ValidationError("secret_id is required for secret injection")
                if not self.secrets_port:
                    raise ValidationError("Secrets port not configured for secret injection")
                secret_value = await self.secrets_port.get_secret(secret_id=secret_id)
                if isinstance(secret_value, str):
                    injected[secret_value] = str(secret_id)
                return secret_value, self._redacted_secret_payload(value)
            resolved: dict[str, Any] = {}
            redacted: dict[str, Any] = {}
            for key, item in value.items():
                resolved_value, redacted_value = await self._resolve_secrets(item, injected)
                resolved[key] = resolved_value
                redacted[key] = redacted_value
            return resolved, redacted
        if isinstance(value, list):
            resolved_list = []
            redacted_list = []
            for item in value:
                resolved_item, redacted_item = await self._resolve_secrets(item, injected)
                resolved_list.append(resolved_item)
                redacted_list.append(redacted_item)
            return resolved_list, redacted_list
        return value, value

    def _egress_targets(self, resolved: Any, redacted: Any) -> list[tuple[str, str | None]]:
        """Every URL a call reaches, with what a refusal cites in its place.

        A URL injected from a secret is checked as it will be sent, but a
        refusal cites the secret's reference instead: the URL, its host
        included, is the secret.
        """
        if isinstance(redacted, dict) and "secret_id" in redacted:
            reference = f"secret:{redacted['secret_id']}"
            return [(url, reference) for url in iter_network_urls(resolved)]
        if isinstance(resolved, dict) and isinstance(redacted, dict):
            return [
                target
                for key, item in resolved.items()
                for target in self._egress_targets(item, redacted.get(key))
            ]
        if isinstance(resolved, list) and isinstance(redacted, list):
            return [
                target
                for item, redacted_item in zip(resolved, redacted, strict=True)
                for target in self._egress_targets(item, redacted_item)
            ]
        return [(url, None) for url in iter_network_urls(resolved)]

    def _first_url(self, value: Any) -> str | None:
        urls = iter_network_urls(value)
        return urls[0] if urls else None

    def _egress_decision(self, tool_ref: str, parameters: dict[str, Any], *, success: bool) -> dict[str, Any] | None:
        url = self._first_url(parameters)
        if not url:
            return None
        return {
            "decision": "allow" if success else "deny",
            "url": url,
            "tool_ref": tool_ref,
        }

    def _tool_call_metrics(
        self,
        *,
        tool_ref: str,
        parameters: dict[str, Any],
        status: str,
        result: Any | None = None,
        metadata: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        request = ToolCallRequest(
            id=metadata.get("id") if metadata else "",
            tool_ref=tool_ref,
            arguments=parameters or {},
            metadata=metadata or {},
        )
        call_result = ToolCallResult(
            id=request.id,
            tool_ref=tool_ref,
            success=status == "completed",
            result={"result": result} if result is not None else {},
            error=(
                ToolCallError(code=error_code or "TOOL_ERROR", message=error_message or "")
                if error_code or error_message
                else None
            ),
            metadata=metadata or {},
        )
        result_payload = call_result.result if isinstance(call_result.result, dict) else {}
        error = call_result.error
        return {
            "tool_call": {
                "tool_name": tool_ref,
                "tool_ref": tool_ref,
                "tool_type": _provider_from_tool_ref(tool_ref) or "tool",
                "status": status,
                "arguments": summarize_parameters(request.arguments),
                "result": summarize_tool_payload(result_payload),
                "metadata": summarize_tool_payload(call_result.metadata),
                "error_code": error.code if error else None,
                "error_message": error.message if error else None,
            }
        }

    async def _decide(self, kwargs: dict[str, Any], *, step_id: str | None = None, **decision: Any) -> None:
        """Record a decision on the run's session, when the call has one."""

        await record_policy_decision(
            self.trace_writer.db if self.trace_writer is not None else None,
            self.ctx,
            run_id=resolve_run_id(kwargs, self.ctx),
            step_id=step_id,
            **decision,
        )

    async def _check_egress(
        self,
        tool_ref: str,
        kwargs: dict[str, Any],
        targets: list[tuple[str, str | None]],
        step_id: str | None,
    ) -> None:
        """Decide every address the call reaches, and record each decision."""

        for url, reported_as in targets:
            # A URL from a secret is cited by the secret, never by its host.
            subject = reported_as or urlsplit(url).hostname or url
            try:
                decided = await check_egress_policy(self.ctx, tool_ref, {"url": url}, reported_as=reported_as)
            except ForbiddenError as refused:
                details = refused.details or {}
                await self._decide(
                    kwargs,
                    step_id=step_id,
                    policy="egress",
                    decision="deny",
                    subject_ref=subject,
                    reason=str(details.get("reason") or "denied"),
                    policy_ref=details.get("workspace_bundle_id") or details.get("tenant_bundle_id"),
                    details={"tool_ref": tool_ref},
                )
                raise
            if decided:
                await self._decide(
                    kwargs,
                    step_id=step_id,
                    policy="egress",
                    decision="allow",
                    subject_ref=subject,
                    details={"tool_ref": tool_ref},
                )

    @staticmethod
    def _scrub_response(response: ToolResponse, injected: dict[str, str]) -> ToolResponse:
        """The response with every value injected into the call replaced."""

        if not injected:
            return response
        return ToolResponse(
            result=scrub_secret_values(response.result, injected),
            success=response.success,
            error=scrub_secret_values(response.error, injected),
            metadata=scrub_secret_values(response.metadata, injected),
        )

    async def _inspect_result(
        self,
        tool_ref: str,
        response: ToolResponse,
        evidence: list[dict[str, Any]],
        *,
        kwargs: dict[str, Any] | None = None,
        step_id: str | None = None,
    ) -> ToolResponse:
        """Judge what a call returned as content entering the runtime.

        A tool's output is as untrusted as a retrieved document: a third-party
        MCP server, a scraped page, an API answer. It is inspected as the text
        it serialises to; a refusal raises, and a redaction replaces the
        result (kept under ``redacted`` when the redacted text no longer
        parses as JSON).
        """

        if self.content_safety is None or not self.inspect_results or not response.success:
            return response
        if response.result is None:
            return response
        if isinstance(response.result, str):
            text = response.result
        else:
            text = json.dumps(response.result, ensure_ascii=False, sort_keys=True, default=str)
        if not text:
            return response
        direction = SafetyDirection.INBOUND
        verdict = await self.content_safety.inspect(text, direction=direction)
        if verdict.findings:
            evidence.append({**verdict.evidence(), "direction": direction.value, "subject": "tool_result"})
            await self._decide(
                kwargs or {},
                step_id=step_id,
                policy="content_safety",
                decision={
                    SafetyDecision.BLOCK: "deny",
                    SafetyDecision.REDACT: "redact",
                }.get(verdict.decision, "observe"),
                subject_ref=tool_ref,
                reason="tool_result",
                details={
                    "direction": direction.value,
                    "provider": verdict.provider,
                    "categories": [finding.category for finding in verdict.findings],
                },
            )
        if verdict.decision is SafetyDecision.BLOCK:
            raise ForbiddenError(
                "Tool result refused by the content safety policy",
                {
                    "tool_ref": tool_ref,
                    "direction": direction.value,
                    "provider": verdict.provider,
                    "categories": [finding.category for finding in verdict.findings],
                    "reason": "tool_result_refused",
                },
            )
        if verdict.decision is not SafetyDecision.REDACT or verdict.redacted_text is None:
            return response
        redacted_text = verdict.redacted_text
        if isinstance(response.result, str):
            result: Any = redacted_text
        else:
            try:
                result = json.loads(redacted_text)
            except ValueError:
                result = {"redacted": redacted_text}
        return ToolResponse(
            result=result,
            success=response.success,
            error=response.error,
            metadata=response.metadata,
        )

    async def _admit(self, tool_ref: str, kwargs: dict[str, Any], declared: Any = None) -> None:
        """Spend the member's tool rate and the daily quota, and ask the spend guard."""

        rate_limit = kwargs.get("rate_limit_per_minute") or self.rate_limit_per_minute
        if rate_limit:
            rate_limit_key = f"tool:{tool_ref}:{self.ctx.tenant_id}:{self.ctx.workspace_id}:{self.ctx.user_id}"
            await self.rate_limiter.check_rate_limit(
                key=rate_limit_key,
                limit=rate_limit,
                window_seconds=60,
            )
        if self.daily_quota:
            quota_key = f"quota:tool:{tool_ref}:{self.ctx.tenant_id}:{self.ctx.workspace_id}"
            await self.rate_limiter.check_rate_limit(
                key=quota_key,
                limit=self.daily_quota,
                window_seconds=86400,
            )
        if self.credit_guard:
            # Tools that bill (search, scraping, paid APIs) spend the same
            # credit and budgets as model calls.
            # A tool with no price is recorded without an amount, which no
            # budget sees; the workspace may refuse it. Asked first, so a
            # refused call holds no budget.
            pricing = self._declared_pricing(tool_ref, declared)
            if pricing.amount is None:
                await check_unpriced(
                    self.credit_guard,
                    operation="tool",
                    run_id=resolve_run_id(kwargs, self.ctx),
                    ref=tool_ref,
                    reason=str(pricing.snapshot.get("reason") or "tool_pricing_not_declared"),
                )
            await check_spend(
                self.credit_guard,
                operation="tool",
                run_id=resolve_run_id(kwargs, self.ctx),
            )

    async def invoke(
        self,
        tool_ref: str,
        parameters: dict[str, Any],
        **kwargs: Any,
    ) -> ToolResponse:
        """Invoke tool with policy enforcement.

        Args:
            tool_ref: Tool reference.
            parameters: Tool parameters.
            **kwargs: Additional parameters.

        Returns:
            ToolResponse instance.
        """
        # The ToolSpec policy a caller already resolved (the invocation
        # service has it from the catalog); prices the call without a lookup.
        declared_policy = kwargs.pop("tool_policy", None)
        # Who wrote the arguments when configuration did not: a model (an
        # agent's, or an MCP client's), or an outside caller of the tools API.
        arguments_from = kwargs.pop("arguments_from", None)
        if kwargs.pop("arguments_from_model", False):
            arguments_from = "model"
        if not self.ctx.may_invoke_tool(tool_ref):
            # Checked before anything is claimed: a key limited to other tools
            # reaches none of this one, from any entry.
            await self._decide(
                kwargs,
                policy="tool_access",
                decision="deny",
                subject_ref=tool_ref,
                reason="tool_not_allowed",
                policy_ref=f"api_key:{self.ctx.api_key_id}" if self.ctx.api_key_id else None,
            )
            raise ForbiddenError(
                "This API key may not invoke this tool",
                {"param": "tool_ref", "tool_ref": tool_ref, "reason": "tool_not_allowed"},
            )
        contains_secret_reference = self._contains_secret_id(parameters)
        refusal = (
            refuse_secret_reference(self.ctx, parameters, arguments_from=arguments_from)
            if contains_secret_reference
            else None
        )
        if refusal is not None:
            # Whoever writes the arguments picks the secret a tool receives and,
            # through the tool, where it goes (see app.kernel.security.secret_references).
            await self._decide(
                kwargs,
                policy="secret_reference",
                decision="deny",
                subject_ref=tool_ref,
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
                    "param": "parameters",
                    "tool_ref": tool_ref,
                    "reason": refusal.reason,
                    **({"secret_id": refusal.secret_id} if refusal.secret_id else {}),
                },
            )
        step = None
        tool_execution_service = None
        tool_execution_command = None
        tool_execution_claim = None
        timeout_seconds = float(kwargs.get("timeout_s") or self.timeout_seconds)
        redacted_parameters = parameters
        resolved_parameters = parameters
        injected: dict[str, str] = {}
        if contains_secret_reference:
            if not self.secrets_port:
                raise ValidationError("Secrets port not configured for secret injection")
            resolved_parameters, redacted_parameters = await self._resolve_secrets(
                parameters, injected
            )
        safety_evidence: list[dict[str, Any]] = []
        if self.trace_writer:
            run_id = resolve_run_id(kwargs, self.ctx)
            if not run_id:
                raise ValueError("run_id is required when trace_writer is enabled")
            tool_call_id = str(kwargs.get("tool_call_id") or f"call_{generate_ulid()}")
            idempotency_key = str(
                kwargs.get("idempotency_key") or f"tool:{run_id}:{tool_call_id}"
            )
            tool_execution_service = RuntimeToolExecutionService(
                db=self.trace_writer.db,
                ctx=self.ctx,
                trace_writer=self.trace_writer,
                lease_owner=str(
                    kwargs.get("lease_owner")
                    or self.ctx.request_id
                    or f"tool:{run_id}"
                ),
                lease_seconds=max(60, math.ceil(timeout_seconds) + 10),
                storage_port=self.storage_port,
            )
            tool_execution_command = ToolExecutionCommand(
                run_id=run_id,
                run_step_id=(str(kwargs["run_step_id"]) if kwargs.get("run_step_id") else None),
                tool_call_id=tool_call_id,
                tool_ref=tool_ref,
                arguments=redacted_parameters,
                idempotency_key=idempotency_key,
                created_by=self.ctx.user_id,
                resume_approval=bool(kwargs.get("resume_approval", False)),
                retry_failed=bool(kwargs.get("retry_failed", False)),
            )
            # A recorded outcome replays before anything is spent: sending a
            # finished call again is not another call.
            recorded = await tool_execution_service.recorded_outcome(tool_execution_command)
            if recorded is not None:
                cached_response = await tool_execution_service.load_cached_response(recorded)
                if cached_response is not None:
                    return cached_response

        # Admitted before the claim: a call the member's rate, the daily quota
        # or the spend guard refuses changes no state, so it is not recorded
        # as failed, and an approved call still runs when sent again.
        try:
            await self._admit(tool_ref, kwargs, declared_policy)
        except BudgetExhaustedError as refused:
            details = refused.details or {}
            await self._decide(
                kwargs,
                policy="budget",
                decision="deny",
                subject_ref=tool_ref,
                reason=str(details.get("reason") or "spent"),
                policy_ref=details.get("budget_id"),
            )
            raise
        except UnpricedCallRefusedError as refused:
            details = refused.details or {}
            await self._decide(
                kwargs,
                policy="unpriced_call",
                decision="deny",
                subject_ref=tool_ref,
                reason=str(details.get("pricing_reason") or "unpriced"),
                policy_ref=str(details.get("policy") or "") or None,
            )
            raise

        if tool_execution_service is not None and tool_execution_command is not None:
            tool_execution_claim = await tool_execution_service.claim(tool_execution_command)
            step = tool_execution_claim.run_step
            if tool_execution_claim.replayed:
                cached_response = await tool_execution_service.load_cached_response(
                    tool_execution_claim
                )
                if cached_response is not None:
                    return cached_response
            await tool_execution_service.mark_running(tool_execution_claim.record.id)
            kwargs = {
                **kwargs,
                "tool_call_id": tool_execution_command.tool_call_id,
                "idempotency_key": tool_execution_command.idempotency_key,
                "run_step_id": step.id,
            }

        start_time = utc_now()
        try:
            if self.enable_egress_check:
                await self._check_egress(
                    tool_ref,
                    kwargs,
                    self._egress_targets(resolved_parameters, redacted_parameters),
                    step.id if step else None,
                )

            async def _invoke():
                if tool_execution_service and tool_execution_claim:
                    await tool_execution_service.renew_lease(tool_execution_claim.record.id)
                invoke_kwargs = dict(kwargs)
                invoke_kwargs.setdefault("ctx", self.ctx)
                if self.trace_writer is not None:
                    # MCP tools resolve their server from the workspace's
                    # installed plugins, which takes the run's session.
                    invoke_kwargs.setdefault("db", self.trace_writer.db)
                return await self.gateway.invoke(
                    tool_ref=tool_ref,
                    parameters=resolved_parameters,
                    **invoke_kwargs,
                )

            capture = await writer_capture(self.trace_writer, self.ctx)
            with call_span(
                self.otel_tracer,
                "soit.tool.invoke",
                keeps_content=capture.keeps_content,
                attributes={
                    "soit.tool.ref": tool_ref,
                    "soit.tool.provider": _provider_from_tool_ref(tool_ref) or "unknown",
                    "soit.tenant.id": self.ctx.tenant_id,
                    "soit.workspace.id": self.ctx.workspace_id,
                    "soit.run.id": resolve_run_id(kwargs, self.ctx) or "",
                    "soit.step.id": step.id if step else "",
                },
            ) as span:
                response = await run_with_timeout_retry(
                    _invoke,
                    timeout_seconds=timeout_seconds,
                    # Durable Agent calls are at-most-once at this boundary.
                    # Not every downstream adapter can honor an idempotency key.
                    max_retries=1 if kwargs.get("idempotency_key") else self.max_retries,
                    timeout_factory=lambda: TimeoutError(
                        f"Tool invocation timed out after {timeout_seconds} seconds",
                        {"timeout_seconds": timeout_seconds, "tool_ref": tool_ref},
                    ),
                    wait_min=1,
                    wait_max=5,
                )
                span.set_attribute("soit.tool.success", response.success)
            # Replaced before anything records, caches or returns the response.
            response = self._scrub_response(response, injected)
            response = await self._inspect_result(
                tool_ref, response, safety_evidence, kwargs=kwargs, step_id=step.id if step else None
            )
            egress_decision = self._egress_decision(tool_ref, redacted_parameters, success=response.success)

            # Audit log
            if step and self.trace_writer:
                await log_gateway_request(
                    trace_writer=self.trace_writer,
                    run_id=resolve_run_id(kwargs, self.ctx),
                    step_id=step.id,
                    gateway_type="tool",
                    request_data={
                        "tool_ref": tool_ref,
                        "parameters": redacted_parameters,
                        "egress": egress_decision,
                    },
                    response_data={
                        "success": response.success,
                        "result_type": type(response.result).__name__ if response.result else None,
                        "metadata": response.metadata,
                        "error": response.error,
                    },
                    storage_port=self.storage_port,
                )

            if step and self.trace_writer:
                elapsed_ms = int((utc_now() - start_time).total_seconds() * 1000)
                metrics = {
                    "latency_ms": elapsed_ms,
                    "success": response.success,
                    "tool_ref": tool_ref,
                    "egress": egress_decision,
                    **self._tool_call_metrics(
                        tool_ref=tool_ref,
                        parameters=redacted_parameters,
                        status="completed" if response.success else "failed",
                        result=response.result if response.success else None,
                        metadata=response.metadata,
                        error_code=None if response.success else "TOOL_ERROR",
                        error_message=response.error,
                    ),
                    # A tool's own metadata can carry its output (an MCP
                    # tool's content); a content-free step keeps its ids only.
                    **capture.identifiers(response.metadata or {}),
                    **({"content_safety": safety_evidence} if safety_evidence else {}),
                }
                tool_error_details = None
                if not response.success:
                    tool_error_details = {
                        "error_type": "ToolResponseError",
                        "detail": response.error,
                    }
                await self.trace_writer.update_step_status(
                    step.id,
                    "succeeded" if response.success else "failed",
                    output_summary=str(response.result)[:100] if response.result else None,
                    metrics=metrics,
                    error_code=None if response.success else "TOOL_ERROR",
                    error_message=response.error,
                    error_details=tool_error_details,
                )
                pricing = self._call_pricing(tool_ref, declared_policy, response)
                await self.trace_writer.record_cost(
                    run_id=resolve_run_id(kwargs, self.ctx),
                    step_id=step.id,
                    billing_basis="requests",
                    billed_quantity=1,
                    currency=pricing.currency,
                    amount=pricing.amount,
                    pricing_snapshot_json=pricing.snapshot,
                    provider=_provider_from_tool_ref(tool_ref),
                    tool_ref=tool_ref,
                    source_port="tools",
                    operation="invoke",
                    latency_ms=elapsed_ms,
                    request_count=1,
                )

            if tool_execution_service and tool_execution_claim:
                await tool_execution_service.complete(tool_execution_claim.record.id, response)

            return response
        except Exception as e:
            # Recorded as what the tool raised, not the retry wrapper around it.
            cause = unwrap_retry_error(e)
            scrubbed_message = scrub_secret_values(str(cause), injected)
            sanitized: KernelError | None = None
            if scrubbed_message != str(cause):
                # The error quotes a value the call was sent; neither the
                # record nor the caller sees it.
                e = cause = sanitized = KernelError(
                    "TOOL_ERROR",
                    scrubbed_message,
                    {"tool_ref": tool_ref, "error_type": type(cause).__name__},
                )
            if step and self.trace_writer:
                try:
                    await log_gateway_request(
                        trace_writer=self.trace_writer,
                        run_id=resolve_run_id(kwargs, self.ctx),
                        step_id=step.id,
                        gateway_type="tool",
                        request_data={
                            "tool_ref": tool_ref,
                            "parameters": redacted_parameters,
                            "egress": self._egress_decision(tool_ref, redacted_parameters, success=False),
                        },
                        response_data={
                            "success": False,
                            "error": str(cause),
                            "error_type": type(cause).__name__,
                            "details": error_details(e),
                        },
                        storage_port=self.storage_port,
                    )
                except Exception:
                    pass
                await self.trace_writer.update_step_status(
                    step.id,
                    "failed",
                    metrics=self._tool_call_metrics(
                        tool_ref=tool_ref,
                        parameters=redacted_parameters,
                        status="failed",
                        error_code="TOOL_ERROR",
                        error_message=str(cause),
                    ),
                    error_code="TOOL_ERROR",
                    error_message=str(cause),
                    error_details=error_details(e),
                )
            if tool_execution_service and tool_execution_claim:
                await tool_execution_service.fail(tool_execution_claim.record.id, e)
            if sanitized is not None:
                raise sanitized from None
            raise

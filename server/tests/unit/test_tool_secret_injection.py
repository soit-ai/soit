"""test_tool_secret_injection

Unit tests for tool secret injection and redaction.
"""

from datetime import UTC

import pytest
from sqlalchemy import select
from tenacity import RetryError

from app.adapters.tools.router import RegistryToolRouterPort
from app.kernel.commons.errors import ForbiddenError, ValidationError
from app.kernel.ports.secrets.interface import SecretsPort
from app.kernel.ports.tools.interface import ToolPort, ToolResponse
from app.kernel.ports.tools.policy import ToolPolicyGateway
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import RunStep, RunStepToolCall
from app.kernel.runtime.responses.repository import (
    ResponseEventRepository,
    ResponseRepository,
)
from app.kernel.runtime.responses.service import ResponseService
from app.kernel.runtime.runs.writer import TraceWriter
from app.kernel.security import egress
from app.settings.settings import settings


class DummySecretsPort(SecretsPort):
    """Secrets port stub for tool policy tests."""

    async def get_secret(self, secret_id: str, **kwargs):
        return "supersecret"


class DummyToolPort(ToolPort):
    """Tool port stub capturing parameters."""

    def __init__(self):
        self.last_parameters = None

    async def invoke(self, tool_ref: str, parameters: dict, **kwargs):
        self.last_parameters = parameters
        return ToolResponse(result={"ok": True}, success=True, metadata={})


class FailingToolPort(ToolPort):
    """Tool port that fails after the governed claim is durable."""

    async def invoke(self, tool_ref: str, parameters: dict, **kwargs):
        raise RuntimeError("upstream response was lost")


class InspectingLeaseToolPort(ToolPort):
    """Tool port that observes the durable lease at the outbound boundary."""

    def __init__(self, async_db):
        self.db = async_db
        self.remaining_lease_seconds = 0.0

    async def invoke(self, tool_ref: str, parameters: dict, **kwargs):
        record_result = (await self.db.exec(
            select(RunStepToolCall).where(
                RunStepToolCall.tool_call_id == kwargs["tool_call_id"]
            )
        )).one()
        record = (
            record_result
            if isinstance(record_result, RunStepToolCall)
            else record_result[0]
        )
        expires_at = record.lease_expires_at
        assert expires_at is not None
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        from app.kernel.commons.time import utc_now

        self.remaining_lease_seconds = (expires_at - utc_now()).total_seconds()
        return ToolResponse(result={"ok": True}, success=True, metadata={})


class RetryableToolPort(ToolPort):
    """Return one durable failure followed by a success."""

    def __init__(self):
        self.call_count = 0

    async def invoke(self, tool_ref: str, parameters: dict, **kwargs):
        self.call_count += 1
        if self.call_count == 1:
            return ToolResponse(result=None, success=False, error="temporary failure")
        return ToolResponse(result={"ok": True}, success=True, metadata={})


def _disable_db_policy_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.infra.db.session as db_session

    monkeypatch.setattr(
        db_session,
        "get_async_session_local",
        lambda: (_ for _ in ()).throw(RuntimeError("DB disabled in unit test")),
    )


def _audit_payload(audit_result) -> str:
    audit = audit_result if isinstance(audit_result, AuditEvent) else audit_result[0]
    return str(audit.payload_json)


@pytest.mark.asyncio
async def test_tool_policy_injects_and_redacts_secrets(async_db, ctx):
    """Secret refs are injected for execution and redacted in audit logs."""
    dummy_tool = DummyToolPort()
    trace_writer = TraceWriter(async_db, ctx)
    run = await trace_writer.create_run(
        mode="workflow",
        kind="workflow",
        subject_kind="workflow",
        subject_id="wf_secret",
        subject_version_id="ver_workflow",
    )

    gateway = ToolPolicyGateway(
        gateway=dummy_tool,
        ctx=ctx,
        trace_writer=trace_writer,
        secrets_port=DummySecretsPort(),
    )

    parameters = {
        "headers": {"Authorization": {"secret_id": "sec_test_token"}},
        "query": {"token": {"secret_id": "sec_test_token"}},
        "body": {"payload": {"secret_id": "sec_test_token"}},
    }

    await gateway.invoke(
        tool_ref="tool:http:demo",
        parameters=parameters,
        run_id=run.id,
        tool_call_id="call-secret-redaction",
    )

    assert dummy_tool.last_parameters["headers"]["Authorization"] == "supersecret"
    assert dummy_tool.last_parameters["query"]["token"] == "supersecret"
    assert dummy_tool.last_parameters["body"]["payload"] == "supersecret"

    result = (await async_db.exec(select(RunStep).where(RunStep.run_id == run.id))).first()
    if result is None:
        raise AssertionError("Expected run step for tool invocation")
    if not isinstance(result, RunStep):
        if isinstance(result, list | tuple):
            result = result[0]
        elif hasattr(result, "_mapping"):
            result = result[0]
    step = result

    audit = (await async_db.exec(
        select(AuditEvent).where(
            AuditEvent.run_id == run.id,
            AuditEvent.step_id == step.id,
        )
    )).first()
    assert audit is not None
    audit_json = _audit_payload(audit)
    assert "supersecret" not in audit_json
    assert "sec_test_token" in audit_json
    call_record_result = (await async_db.exec(
        select(RunStepToolCall).where(
            RunStepToolCall.run_id == run.id,
            RunStepToolCall.tool_call_id == "call-secret-redaction",
        )
    )).one()
    call_record = (
        call_record_result
        if isinstance(call_record_result, RunStepToolCall)
        else call_record_result[0]
    )
    assert call_record.run_step_id == step.id
    assert "supersecret" not in str(call_record.parameters_summary_json)
    assert call_record.status == "succeeded"
    tool_call = (step.metrics_json or {}).get("tool_call")
    assert tool_call["tool_ref"] == "tool:http:demo"
    assert tool_call["status"] == "completed"
    assert tool_call["arguments"]["headers"]["Authorization"]["secret_id"] == "sec_test_token"
    assert "supersecret" not in str(tool_call)

    response_service = ResponseService(
        db=async_db,
        ctx=ctx,
        response_repo=ResponseRepository(async_db, ctx),
        event_repo=ResponseEventRepository(async_db, ctx),
        trace_writer=trace_writer,
    )
    response = await response_service.create_linked_response(run_id=run.id)
    _, _, tool_calls = await response_service.get_response_detail(response.id)
    assert len(tool_calls) == 1
    assert tool_calls[0]["tool_name"] == "tool:http:demo"
    assert tool_calls[0]["tool_call_id"] == "call-secret-redaction"
    assert tool_calls[0]["run_step_tool_call_id"] == call_record.id
    assert tool_calls[0]["attempt_count"] == 1
    assert tool_calls[0]["arguments_json"]["headers"]["Authorization"]["secret_id"] == "sec_test_token"


@pytest.mark.asyncio
async def test_tool_policy_finishes_ledger_when_adapter_raises(async_db, ctx):
    trace_writer = TraceWriter(async_db, ctx)
    run = await trace_writer.create_run(mode="workflow", kind="workflow")
    gateway = ToolPolicyGateway(
        gateway=FailingToolPort(),
        ctx=ctx,
        trace_writer=trace_writer,
        enable_egress_check=False,
    )

    with pytest.raises(RetryError):
        await gateway.invoke(
            tool_ref="tool:function:unstable",
            parameters={"value": "once"},
            run_id=run.id,
            tool_call_id="call-failed",
            idempotency_key=f"tool:{run.id}:call-failed",
        )

    record_result = (await async_db.exec(
        select(RunStepToolCall).where(RunStepToolCall.run_id == run.id)
    )).one()
    record = record_result if isinstance(record_result, RunStepToolCall) else record_result[0]
    step_result = (await async_db.exec(select(RunStep).where(RunStep.run_id == run.id))).one()
    step = step_result if isinstance(step_result, RunStep) else step_result[0]
    assert record.status == "failed"
    assert record.error_code == "TOOL_EXECUTION_FAILED"
    assert record.error_message == "Tool execution failed"
    assert step.status == "failed"


@pytest.mark.asyncio
async def test_tool_policy_lease_outlives_the_bounded_outbound_call(async_db, ctx):
    trace_writer = TraceWriter(async_db, ctx)
    run = await trace_writer.create_run(mode="workflow", kind="workflow")
    tool_port = InspectingLeaseToolPort(async_db)
    gateway = ToolPolicyGateway(
        gateway=tool_port,
        ctx=ctx,
        trace_writer=trace_writer,
        enable_egress_check=False,
    )

    await gateway.invoke(
        tool_ref="tool:function:slow",
        parameters={},
        run_id=run.id,
        tool_call_id="call-slow",
        timeout_s=90,
    )

    assert tool_port.remaining_lease_seconds >= 95


@pytest.mark.asyncio
async def test_tool_policy_retries_a_failed_call_only_when_explicitly_requested(async_db, ctx):
    trace_writer = TraceWriter(async_db, ctx)
    run = await trace_writer.create_run(mode="workflow", kind="workflow")
    tool_port = RetryableToolPort()
    gateway = ToolPolicyGateway(
        gateway=tool_port,
        ctx=ctx,
        trace_writer=trace_writer,
        enable_egress_check=False,
    )
    call_kwargs = {
        "run_id": run.id,
        "tool_call_id": "call-explicit-retry",
        "idempotency_key": f"tool:{run.id}:call-explicit-retry",
    }

    failed = await gateway.invoke(
        tool_ref="tool:function:retryable",
        parameters={"value": "one"},
        **call_kwargs,
    )
    replayed = await gateway.invoke(
        tool_ref="tool:function:retryable",
        parameters={"value": "one"},
        **call_kwargs,
    )
    succeeded = await gateway.invoke(
        tool_ref="tool:function:retryable",
        parameters={"value": "one"},
        retry_failed=True,
        **call_kwargs,
    )

    record_result = (await async_db.exec(
        select(RunStepToolCall).where(RunStepToolCall.run_id == run.id)
    )).one()
    record = record_result if isinstance(record_result, RunStepToolCall) else record_result[0]
    assert failed.success is False
    assert replayed.success is False
    assert replayed.metadata["idempotent_replay"] is True
    assert succeeded.success is True
    assert tool_port.call_count == 2
    assert record.status == "succeeded"
    assert record.attempt_count == 2
    assert len((await async_db.exec(select(RunStep).where(RunStep.run_id == run.id))).all()) == 1


@pytest.mark.asyncio
async def test_tool_policy_audits_egress_denials(async_db, ctx, monkeypatch):
    """Blocked egress attempts are auditable even when the tool is never invoked."""
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["api.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    monkeypatch.setattr(egress, "_egress_policy", None)
    _disable_db_policy_lookup(monkeypatch)

    dummy_tool = DummyToolPort()
    trace_writer = TraceWriter(async_db, ctx)
    run = await trace_writer.create_run(
        mode="workflow",
        kind="workflow",
        subject_kind="workflow",
        subject_id="wf_egress",
        subject_version_id="ver_workflow",
    )
    gateway = ToolPolicyGateway(
        gateway=dummy_tool,
        ctx=ctx,
        trace_writer=trace_writer,
    )

    with pytest.raises(ForbiddenError):
        await gateway.invoke(
            tool_ref="tool:http:demo",
            parameters={"url": "https://evil.example/api"},
            run_id=run.id,
        )

    assert dummy_tool.last_parameters is None
    result = (await async_db.exec(select(RunStep).where(RunStep.run_id == run.id))).first()
    if result is None:
        raise AssertionError("Expected run step for blocked egress")
    if not isinstance(result, RunStep):
        if isinstance(result, list | tuple):
            result = result[0]
        elif hasattr(result, "_mapping"):
            result = result[0]
    step = result
    assert step.status == "failed"
    audit = (await async_db.exec(
        select(AuditEvent).where(
            AuditEvent.run_id == run.id,
            AuditEvent.step_id == step.id,
            AuditEvent.event_type == "gateway.request",
        )
    )).first()
    assert audit is not None
    audit_json = _audit_payload(audit)
    assert "https://evil.example/api" in audit_json
    assert "ForbiddenError" in audit_json
    decision = (await async_db.exec(
        select(AuditEvent).where(
            AuditEvent.run_id == run.id,
            AuditEvent.event_type == "policy.decision",
        )
    )).first()
    decision = decision if isinstance(decision, AuditEvent) else decision[0]
    assert decision.step_id == step.id
    assert decision.payload_json["decision"] == "deny"
    assert decision.payload_json["subject_ref"] == "evil.example"
    assert decision.payload_json["reason"] == "not_allowlisted"
    tool_call = (step.metrics_json or {}).get("tool_call")
    assert tool_call["tool_ref"] == "tool:http:demo"
    assert tool_call["status"] == "failed"
    assert tool_call["arguments"]["url"] == "https://evil.example/api"


@pytest.mark.asyncio
@pytest.mark.parametrize("capture", ["metadata_only", "full"])
@pytest.mark.parametrize(
    "secret_url",
    [
        # A webhook whose host is a capability id and whose path is the token.
        "https://hook-7q2x.example/services/T0/B0/tok-9Fh3Lw",
        # No host to reduce it to: the check saw the whole value.
        "https:hook-7q2x.example/services/tok-9Fh3Lw",
    ],
)
async def test_tool_policy_egress_denial_never_records_an_injected_secret(
    async_db, ctx, monkeypatch, capture, secret_url
):
    """A refused URL injected from a secret is cited by its reference, everywhere."""
    from dataclasses import replace

    from sqlmodel.ext.asyncio.session import AsyncSession

    from app.wiring.container import AuditEgressBlockRecorder

    class UrlSecretsPort(SecretsPort):
        async def get_secret(self, secret_id: str, **kwargs):
            return secret_url

    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["api.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    monkeypatch.setattr(egress, "_egress_policy", None)
    monkeypatch.setattr(egress, "_egress_scope_policy_provider", None)
    monkeypatch.setattr(egress, "_egress_block_recorder", AuditEgressBlockRecorder())
    monkeypatch.setattr(
        "app.infra.db.session.get_async_session_local",
        lambda: lambda: AsyncSession(async_db.bind, expire_on_commit=False),
    )

    capture_ctx = replace(ctx, content_capture=capture)
    dummy_tool = DummyToolPort()
    trace_writer = TraceWriter(async_db, capture_ctx)
    run = await trace_writer.create_run(mode="workflow", kind="workflow")
    gateway = ToolPolicyGateway(
        gateway=dummy_tool,
        ctx=capture_ctx,
        trace_writer=trace_writer,
        secrets_port=UrlSecretsPort(),
    )

    with pytest.raises(ForbiddenError) as refused:
        await gateway.invoke(
            tool_ref="tool:http:demo",
            parameters={"url": {"secret_id": "sec_hook"}},
            run_id=run.id,
            tool_call_id="call-secret-url",
        )

    assert dummy_tool.last_parameters is None
    step_result = (await async_db.exec(select(RunStep).where(RunStep.run_id == run.id))).one()
    step = step_result if isinstance(step_result, RunStep) else step_result[0]
    assert step.status == "failed"
    assert step.error_details["domain"] is None
    if capture == "full":
        # A content-free step withholds the reference with its other values.
        assert step.error_details["url"] == "secret:sec_hook"
    record_result = (await async_db.exec(
        select(RunStepToolCall).where(RunStepToolCall.run_id == run.id)
    )).one()
    record = record_result if isinstance(record_result, RunStepToolCall) else record_result[0]
    audits = [
        audit if isinstance(audit, AuditEvent) else audit[0]
        for audit in (await async_db.exec(select(AuditEvent))).all()
    ]
    assert {audit.event_type for audit in audits} >= {"security.egress.blocked"}
    assert len(audits) >= 2

    recorded = str(
        [
            refused.value,
            refused.value.details,
            step.error_message,
            step.error_details,
            step.metrics_json,
            record.parameters_summary_json,
            record.error_message,
            *[(audit.resource_id, audit.payload_json) for audit in audits],
        ]
    )
    for part in ("hook-7q2x", "tok-9Fh3Lw"):
        assert part not in recorded
    assert "sec_hook" in recorded


class _RefusedCallPort:
    """HTTP port and plugin runtime stub; a refused call must reach neither."""

    def __init__(self):
        self.calls = []

    async def invoke(self, **kwargs):
        self.calls.append(kwargs)
        return ToolResponse(result={"ok": True}, success=True, metadata={})


@pytest.mark.asyncio
@pytest.mark.parametrize("capture", ["metadata_only", "full"])
@pytest.mark.parametrize(
    ("tool_spec", "plugin", "parameters", "secret_value", "secret_parts"),
    [
        pytest.param(
            {"adapter": "http", "http": {"url": "{{ inputs.url }}"}},
            None,
            {"url": {"secret_id": "sec_hook"}},
            "https://hook-7q2x.example/services/T0/B0/tok-9Fh3Lw",
            ("hook-7q2x", "tok-9Fh3Lw"),
            id="http-secret-url",
        ),
        pytest.param(
            {
                "adapter": "http",
                "http": {"url": "https://hook-7q2x.example/services/T0/B0/{{ inputs.token }}"},
            },
            None,
            {"token": {"secret_id": "sec_hook"}},
            "tok-9Fh3Lw",
            ("tok-9Fh3Lw",),
            id="http-template-rendered-from-a-secret",
        ),
        pytest.param(
            {"adapter": "http"},
            {"name": "hook-plugin", "version": "1.0.0"},
            {"url": {"secret_id": "sec_hook"}},
            "https://hook-7q2x.example/services/T0/B0/tok-9Fh3Lw",
            ("hook-7q2x", "tok-9Fh3Lw"),
            id="plugin-secret-url",
        ),
    ],
)
async def test_tool_allowlist_refusal_never_records_an_injected_secret(
    async_db, ctx, monkeypatch, capture, tool_spec, plugin, parameters, secret_value, secret_parts
):
    """A URL the workspace allows but the tool's own allowlist refuses is never cited."""
    from dataclasses import replace

    from sqlmodel.ext.asyncio.session import AsyncSession

    from app.kernel.ports.common.policy import unwrap_retry_error
    from app.kernel.registry.deps import get_registry
    from app.wiring.container import AuditEgressBlockRecorder

    class SecretValuePort(SecretsPort):
        async def get_secret(self, secret_id: str, **kwargs):
            return secret_value

    class WorkspaceAllowsHook:
        async def get_scope_policy(self, ctx):
            return egress.EgressScopePolicy(workspace_allowlist=["hook-7q2x.example"])

    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["api.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    monkeypatch.setattr(egress, "_egress_policy", None)
    monkeypatch.setattr(egress, "_egress_scope_policy_provider", WorkspaceAllowsHook())
    monkeypatch.setattr(egress, "_egress_block_recorder", AuditEgressBlockRecorder())
    monkeypatch.setattr(
        "app.infra.db.session.get_async_session_local",
        lambda: lambda: AsyncSession(async_db.bind, expire_on_commit=False),
    )

    tool_ref = "tool:http:hook"
    payload = {
        "tool_spec": {
            **tool_spec,
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "policy": {"egress": {"allow": ["api.example.com"]}},
        }
    }
    if plugin:
        payload["plugin"] = plugin
    get_registry().register(
        kind="tool",
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=tool_ref,
        version="1.0.0",
        payload=payload,
    )
    outbound = _RefusedCallPort()
    router = RegistryToolRouterPort(http_port=outbound, plugin_runtime_port=outbound)

    capture_ctx = replace(ctx, content_capture=capture)
    trace_writer = TraceWriter(async_db, capture_ctx)
    run = await trace_writer.create_run(mode="workflow", kind="workflow")
    gateway = ToolPolicyGateway(
        gateway=router,
        ctx=capture_ctx,
        trace_writer=trace_writer,
        secrets_port=SecretValuePort(),
    )

    # One attempt under the durable ledger: the router's refusal arrives
    # wrapped in the retry error.
    with pytest.raises(RetryError) as raised:
        await gateway.invoke(
            tool_ref=tool_ref,
            parameters=parameters,
            strict_registry=True,
            run_id=run.id,
            tool_call_id="call-tool-allowlist",
        )

    refused = unwrap_retry_error(raised.value)
    assert isinstance(refused, ForbiddenError)
    # Refused by the tool's allowlist, after workspace policy let it through.
    assert refused.message == "Tool egress blocked by allowlist"
    assert refused.details == {"tool_ref": tool_ref}
    assert outbound.calls == []
    step_result = (await async_db.exec(select(RunStep).where(RunStep.run_id == run.id))).one()
    step = step_result if isinstance(step_result, RunStep) else step_result[0]
    assert step.status == "failed"
    assert "url" not in step.error_details
    if capture == "full":
        assert step.error_details["tool_ref"] == tool_ref
        # The reader still finds what was refused, by its reference.
        arguments = step.metrics_json["tool_call"]["arguments"]
        assert next(iter(arguments.values())) == {"secret_id": "sec_hook"}
    record_result = (await async_db.exec(
        select(RunStepToolCall).where(RunStepToolCall.run_id == run.id)
    )).one()
    record = record_result if isinstance(record_result, RunStepToolCall) else record_result[0]
    audits = [
        audit if isinstance(audit, AuditEvent) else audit[0]
        for audit in (await async_db.exec(select(AuditEvent))).all()
    ]
    assert audits

    recorded = str(
        [
            raised.value,
            refused,
            refused.details,
            step.error_message,
            step.error_details,
            step.metrics_json,
            record.parameters_summary_json,
            record.error_message,
            *[(audit.resource_id, audit.payload_json) for audit in audits],
        ]
    )
    for part in secret_parts:
        assert part not in recorded


@pytest.mark.asyncio
async def test_builtin_ticket_tool_is_governed_and_redacts_secret(async_db, ctx, monkeypatch):
    """Ticket tool requires workspace context, applies egress, and audits redacted inputs."""
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["tickets.example.local"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    monkeypatch.setattr(egress, "_egress_policy", None)
    _disable_db_policy_lookup(monkeypatch)

    trace_writer = TraceWriter(async_db, ctx)
    run = await trace_writer.create_run(
        mode="workflow",
        kind="workflow",
        subject_kind="workflow",
        subject_id="wf_ticket",
        subject_version_id="ver_ticket",
    )
    router = RegistryToolRouterPort()
    gateway = ToolPolicyGateway(
        gateway=router,
        ctx=ctx,
        trace_writer=trace_writer,
        secrets_port=DummySecretsPort(),
    )

    with pytest.raises(ValidationError):
        await router.invoke(
            "builtin.ticket.create_review_ticket",
            {"customer_id": "cust-1", "message": "refund request"},
            strict_registry=True,
        )

    response = await gateway.invoke(
        tool_ref="builtin.ticket.create_review_ticket",
        parameters={
            "url": "https://tickets.example.local/reviews",
            "customer_id": "cust-1",
            "priority": "high",
            "message": "Refund request for invoice 123",
            "api_token": {"secret_id": "sec_ticket_api"},
        },
        strict_registry=True,
        ctx=ctx,
        run_id=run.id,
    )

    assert response.success is True
    assert response.result["ticket_id"] == "TICKET-A5EBADC2"
    assert response.result["status"] == "created"
    assert response.result["review_url"] == "https://tickets.example.local/reviews/TICKET-A5EBADC2"
    assert "supersecret" not in str(response.result)

    result = (await async_db.exec(select(RunStep).where(RunStep.run_id == run.id))).first()
    if result is None:
        raise AssertionError("Expected run step for ticket tool invocation")
    if not isinstance(result, RunStep):
        if isinstance(result, list | tuple):
            result = result[0]
        elif hasattr(result, "_mapping"):
            result = result[0]
    step = result
    assert step.status == "succeeded"
    audit = (await async_db.exec(
        select(AuditEvent).where(
            AuditEvent.run_id == run.id,
            AuditEvent.step_id == step.id,
            AuditEvent.event_type == "gateway.request",
        )
    )).first()
    assert audit is not None
    audit_json = _audit_payload(audit)
    assert "supersecret" not in audit_json
    assert "sec_ticket_api" in audit_json
    tool_call = (step.metrics_json or {}).get("tool_call")
    assert tool_call["tool_ref"] == "builtin.ticket.create_review_ticket"
    assert tool_call["status"] == "completed"
    assert tool_call["arguments"]["api_token"]["secret_id"] == "sec_ticket_api"
    assert "supersecret" not in str(tool_call)



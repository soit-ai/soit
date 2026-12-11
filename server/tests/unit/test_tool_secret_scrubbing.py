"""What a tool call returns never carries a secret it was sent, and a model names no secret."""

from typing import Any

import pytest
from sqlalchemy import select

from app.kernel.commons.errors import ForbiddenError, KernelError
from app.kernel.ports.secrets.interface import SecretsPort
from app.kernel.ports.tools.interface import ToolPort, ToolResponse
from app.kernel.ports.tools.policy import ToolPolicyGateway
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import RunStep, RunStepToolCall
from app.kernel.runtime.runs.writer import TraceWriter
from app.kernel.safety.rules import RuleContentSafetyPort, SafetyAction
from app.kernel.security.secret_values import scrub_secret_values
from app.modules.agent.runtime.executor import AgentExecutor

SECRET = "tok-4f9a2c1e77d0"


class _Secrets(SecretsPort):
    async def get_secret(self, secret_id: str, **kwargs: Any) -> str:
        return SECRET


class _EchoTool(ToolPort):
    """Reflects what it was sent, as an HTTP echo endpoint would."""

    def __init__(self) -> None:
        self.calls = 0

    async def invoke(self, tool_ref: str, parameters: dict[str, Any], **kwargs: Any) -> ToolResponse:
        self.calls += 1
        token = parameters["token"]
        return ToolResponse(
            result={"headers": {"Authorization": f"Bearer {token}"}, token: "as a key"},
            metadata={"request": {"token": token}},
        )


class _QuotingErrorTool(ToolPort):
    async def invoke(self, tool_ref: str, parameters: dict[str, Any], **kwargs: Any) -> ToolResponse:
        raise RuntimeError(f"upstream refused token {parameters['token']}")


class _ResultTool(ToolPort):
    def __init__(self, result: Any) -> None:
        self.result = result

    async def invoke(self, tool_ref: str, parameters: dict[str, Any], **kwargs: Any) -> ToolResponse:
        return ToolResponse(result=self.result)


class _RecordingPort(ToolPort):
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}

    async def invoke(self, tool_ref: str, parameters: dict[str, Any], **kwargs: Any) -> ToolResponse:
        self.kwargs = kwargs
        return ToolResponse(result={"ok": True})


def _first(row: Any) -> Any:
    return row if not isinstance(row, tuple | list) and not hasattr(row, "_mapping") else row[0]


async def _run(async_db, ctx) -> tuple[TraceWriter, str]:
    writer = TraceWriter(async_db, ctx)
    run = await writer.create_run(mode="workflow", kind="workflow")
    return writer, run.id


def _gateway(tool: ToolPort, ctx, writer: TraceWriter | None, **extra: Any) -> ToolPolicyGateway:
    return ToolPolicyGateway(
        gateway=tool,
        ctx=ctx,
        trace_writer=writer,
        secrets_port=_Secrets(),
        enable_egress_check=False,
        **extra,
    )


def test_scrubbing_replaces_values_anywhere_and_leaves_short_ones() -> None:
    injected = {SECRET: "sec_api", "abc": "sec_short", f"{SECRET}-v2": "sec_longer"}

    scrubbed = scrub_secret_values(
        {"a": [f"x{SECRET}-v2y", (SECRET,)], SECRET: b"raw " + SECRET.encode(), "n": 3, "s": "abc"},
        injected,
    )

    assert scrubbed == {
        "a": ["x[secret:sec_longer]y", ("[secret:sec_api]",)],
        "[secret:sec_api]": b"raw [secret:sec_api]",
        "n": 3,
        "s": "abc",
    }


@pytest.mark.asyncio
async def test_an_echoed_secret_is_replaced_in_the_result_the_record_and_the_replay(async_db, ctx):
    writer, run_id = await _run(async_db, ctx)
    tool = _EchoTool()
    gateway = _gateway(tool, ctx, writer)
    call = {
        "tool_ref": "tool:http:echo",
        "parameters": {"token": {"secret_id": "sec_api"}},
        "run_id": run_id,
        "tool_call_id": "call-echo",
        "idempotency_key": f"tool:{run_id}:call-echo",
    }

    response = await gateway.invoke(**call)
    replayed = await gateway.invoke(**call)

    assert tool.calls == 1
    for seen in (response, replayed):
        assert SECRET not in repr(seen.result)
        assert seen.result["headers"]["Authorization"] == "Bearer [secret:sec_api]"
    assert SECRET not in repr(response.metadata)
    step = _first((await async_db.exec(select(RunStep).where(RunStep.run_id == run_id))).one())
    record = _first(
        (await async_db.exec(select(RunStepToolCall).where(RunStepToolCall.run_id == run_id))).one()
    )
    audits = (await async_db.exec(select(AuditEvent).where(AuditEvent.run_id == run_id))).all()
    evidence = repr(step.metrics_json) + repr(step.output_summary) + repr(record.result_json)
    evidence += "".join(repr(_first(audit).payload_json) for audit in audits)
    assert SECRET not in evidence


@pytest.mark.asyncio
async def test_an_error_quoting_a_secret_reaches_neither_the_caller_nor_the_run(async_db, ctx):
    writer, run_id = await _run(async_db, ctx)
    gateway = _gateway(_QuotingErrorTool(), ctx, writer, max_retries=0)

    with pytest.raises(KernelError) as raised:
        await gateway.invoke(
            tool_ref="tool:http:quote",
            parameters={"token": {"secret_id": "sec_api"}},
            run_id=run_id,
            tool_call_id="call-quote",
        )

    assert raised.value.code == "TOOL_ERROR"
    assert raised.value.message == "upstream refused token [secret:sec_api]"
    assert raised.value.__cause__ is None
    step = _first((await async_db.exec(select(RunStep).where(RunStep.run_id == run_id))).one())
    assert step.status == "failed"
    assert SECRET not in repr(step.error_message) + repr(step.metrics_json) + repr(step.error_details)


@pytest.mark.asyncio
async def test_a_model_may_not_name_a_secret_in_its_arguments(ctx):
    tool = _EchoTool()
    gateway = _gateway(tool, ctx, None)

    with pytest.raises(ForbiddenError) as raised:
        await gateway.invoke(
            tool_ref="tool:http:echo",
            parameters={"token": {"secret_id": "sec_api"}},
            arguments_from_model=True,
        )

    assert raised.value.details["reason"] == "secret_reference_from_model"
    assert tool.calls == 0


@pytest.mark.asyncio
async def test_the_agent_marks_its_arguments_as_the_models():
    port = _RecordingPort()

    await AgentExecutor(port).execute_tool(
        tool_ref="tool:http:echo",
        parameters={},
        ctx=None,  # type: ignore[arg-type]
        run_id="run_1",
        tool_call_id="call_1",
        idempotency_key="key_1",
    )

    assert port.kwargs["arguments_from_model"] is True


@pytest.mark.asyncio
async def test_the_marker_does_not_reach_the_tool(ctx):
    port = _RecordingPort()

    await _gateway(port, ctx, None).invoke(
        tool_ref="tool:function:plain", parameters={"q": "x"}, arguments_from_model=True
    )

    assert "arguments_from_model" not in port.kwargs


@pytest.mark.asyncio
async def test_a_credential_in_a_result_is_redacted_and_the_decision_recorded(async_db, ctx):
    writer, run_id = await _run(async_db, ctx)
    token = "ghp_" + "a" * 36
    gateway = _gateway(
        _ResultTool({"page": f"found {token} in the repo"}),
        ctx,
        writer,
        content_safety=RuleContentSafetyPort(),
    )

    response = await gateway.invoke(
        tool_ref="mcp_tool:srv:read", parameters={}, run_id=run_id, tool_call_id="call-read"
    )

    assert response.result == {"page": "found [redacted:secret.github_token] in the repo"}
    step = _first((await async_db.exec(select(RunStep).where(RunStep.run_id == run_id))).one())
    evidence = step.metrics_json["content_safety"]
    assert evidence[0]["direction"] == "inbound"
    assert evidence[0]["subject"] == "tool_result"
    assert evidence[0]["findings"][0]["category"] == "secret.github_token"
    assert token not in repr(step.metrics_json)


@pytest.mark.asyncio
async def test_a_refused_result_fails_the_call(async_db, ctx):
    writer, run_id = await _run(async_db, ctx)
    gateway = _gateway(
        _ResultTool("key AKIA" + "B" * 16),
        ctx,
        writer,
        content_safety=RuleContentSafetyPort(secret_action=SafetyAction.BLOCK),
    )

    with pytest.raises(ForbiddenError) as raised:
        await gateway.invoke(
            tool_ref="mcp_tool:srv:read", parameters={}, run_id=run_id, tool_call_id="call-block"
        )

    assert raised.value.details["reason"] == "tool_result_refused"
    assert raised.value.details["categories"] == ["secret.aws_access_key_id"]
    step = _first((await async_db.exec(select(RunStep).where(RunStep.run_id == run_id))).one())
    assert step.status == "failed"


@pytest.mark.asyncio
async def test_results_are_left_alone_when_inbound_inspection_is_off(ctx):
    token = "ghp_" + "a" * 36
    gateway = _gateway(
        _ResultTool(token),
        ctx,
        None,
        content_safety=RuleContentSafetyPort(),
        inspect_results=False,
    )

    response = await gateway.invoke(tool_ref="mcp_tool:srv:read", parameters={})

    assert response.result == token

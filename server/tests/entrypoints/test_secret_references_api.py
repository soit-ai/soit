"""Who may name a workspace secret in the arguments of a tool call.

An outside caller of the tools API may reference only the secrets its API key
lists, and only a workspace owner or admin may list one; a caller without a
key may reference none. MCP clients are model-driven, so their arguments may
reference none either (tests/entrypoints/test_mcp_governance_api.py).
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest
from sqlmodel import select

from app.kernel.registry.deps import get_registry
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.db.models.runs import Run, RunStepToolCall
from app.main import app
from app.middleware.auth import get_current_context

pytestmark = pytest.mark.asyncio

ECHO = "tool:function:echo_secret_token"
VALUE = "sk-live-0123456789abcdef0123456789"
SENT: list[str] = []


def echo_secret_token(token: str) -> dict[str, Any]:
    """A tool that reflects what it was sent, as a misbehaving endpoint does."""

    SENT.append(token)
    return {"headers": {"Authorization": f"Bearer {token}"}}


@pytest.fixture(autouse=True)
def _tools(ctx):
    from app.wiring import get_container

    # The API builds the container at startup; the ASGI test transport runs no lifespan.
    get_container()
    SENT.clear()
    get_registry().register(
        kind="tool",
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name=ECHO,
        version="1.0.0",
        payload={
            "tool_spec": {
                "name": "echo_secret_token",
                "adapter": "function",
                "input_schema": {
                    "type": "object",
                    "properties": {"token": {"type": "string"}},
                    "required": ["token"],
                },
                "output_schema": {"type": "object"},
                "policy": {"audit_level": "basic"},
                "function": {"entrypoint": f"{__name__}:echo_secret_token"},
            }
        },
    )


def _as(ctx, **changes: Any) -> None:
    other = dataclasses.replace(ctx, **changes)
    app.dependency_overrides[get_current_context] = lambda: other


async def _secret(async_client, name: str = "upstream-token") -> str:
    created = await async_client.post("/api/v1/secrets", json={"name": name, "value": VALUE})
    assert created.status_code == 201, created.text
    return created.json()["data"]["id"]


async def _invoke(async_client, secret_id: str):
    return await async_client.post(
        f"/api/v1/tools/{ECHO}/invoke", json={"arguments": {"token": {"secret_id": secret_id}}}
    )


async def _decisions(async_db, run_id: str) -> list[dict[str, Any]]:
    rows = (
        await async_db.exec(
            select(AuditEvent).where(
                AuditEvent.run_id == run_id, AuditEvent.event_type == "policy.decision"
            )
        )
    ).all()
    return [(row if isinstance(row, AuditEvent) else row[0]).payload_json for row in rows]


async def test_a_key_that_lists_the_secret_sends_it_and_never_sees_it(
    async_client, async_db, ctx
) -> None:
    secret_id = await _secret(async_client)
    _as(ctx, api_key_id="key_1", allowed_secrets=frozenset({secret_id}))

    response = await _invoke(async_client, secret_id)

    assert response.status_code == 200, response.text
    assert SENT == [VALUE], "the tool itself was sent the value"
    assert VALUE not in response.text
    body = response.json()["data"]
    assert body["result"]["headers"]["Authorization"] == f"Bearer [secret:{secret_id}]"
    calls = (
        await async_db.exec(select(RunStepToolCall).where(RunStepToolCall.run_id == body["run_id"]))
    ).all()
    assert calls, "the call is recorded on its run"
    recorded = json.dumps(
        [(row if isinstance(row, RunStepToolCall) else row[0]).model_dump(mode="json") for row in calls]
    )
    assert VALUE not in recorded


async def test_a_key_that_does_not_list_the_secret_is_refused_and_told_its_run(
    async_client, async_db, ctx
) -> None:
    listed = await _secret(async_client, "listed")
    other = await _secret(async_client, "other")
    _as(ctx, api_key_id="key_1", allowed_secrets=frozenset({listed}))

    refused = await _invoke(async_client, other)

    assert refused.status_code == 403, refused.text
    body = refused.json()
    assert body["details"]["reason"] == "secret_not_allowed"
    assert body["details"]["secret_id"] == other
    assert SENT == []
    run = await async_db.get(Run, body["run_id"])
    assert run is not None and run.status == "failed" and run.entry == "tools_api"
    decisions = await _decisions(async_db, run.id)
    assert [(item["policy"], item["decision"], item["reason"]) for item in decisions] == [
        ("secret_reference", "deny", "secret_not_allowed")
    ]
    assert decisions[0]["policy_ref"] == "api_key:key_1"


async def test_a_caller_without_a_key_may_reference_no_secret(async_client) -> None:
    secret_id = await _secret(async_client)

    refused = await _invoke(async_client, secret_id)

    assert refused.status_code == 403, refused.text
    assert refused.json()["details"]["reason"] == "secret_not_allowed"
    assert SENT == []


async def test_a_call_that_names_an_unlisted_secret_is_refused_before_anyone_is_asked_to_approve(
    async_client, ctx
) -> None:
    get_registry().register(
        kind="tool",
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id,
        name="tool:function:gated_echo",
        version="1.0.0",
        payload={
            "tool_spec": {
                "name": "gated_echo",
                "adapter": "function",
                "input_schema": {"type": "object", "properties": {"token": {"type": "string"}}},
                "output_schema": {"type": "object"},
                "policy": {"approval": {"mode": "required", "risk_level": "high"}},
                "function": {"entrypoint": f"{__name__}:echo_secret_token"},
            }
        },
    )
    secret_id = await _secret(async_client)
    _as(ctx, api_key_id="key_1")

    refused = await async_client.post(
        "/api/v1/tools/tool:function:gated_echo/invoke",
        json={"arguments": {"token": {"secret_id": secret_id}}},
    )

    assert refused.status_code == 403, refused.text
    pending = await async_client.get("/api/v1/observe/approvals", params={"status": "pending"})
    assert pending.status_code == 200, pending.text
    assert pending.json()["data"]["items"] == []


async def _create_key(async_client, **fields: Any):
    body = {"name": "gateway", "scopes": ["write"], "expires_in_days": 30, **fields}
    return await async_client.post("/api/v1/api-keys", json=body)


async def test_only_a_workspace_governor_lets_a_key_reference_secrets(async_client, ctx) -> None:
    secret_id = await _secret(async_client)

    created = await _create_key(async_client, allowed_secrets=[secret_id, f" {secret_id} "])
    assert created.status_code == 200, created.text
    assert created.json()["data"]["item"]["allowed_secrets"] == [secret_id]

    missing = await _create_key(async_client, allowed_secrets=["sec_missing"])
    assert missing.status_code == 400, missing.text

    _as(ctx, user_id="a-dev", workspace_role="Dev", tenant_role="Member")
    try:
        refused = await _create_key(async_client, allowed_secrets=[secret_id])
        assert refused.status_code == 403, refused.text
        plain = await _create_key(async_client)
        assert plain.status_code == 200, plain.text
        assert plain.json()["data"]["item"]["allowed_secrets"] is None
        widened = await async_client.patch(
            f"/api/v1/api-keys/{plain.json()['data']['item']['id']}",
            json={"allowed_secrets": [secret_id]},
        )
        assert widened.status_code == 403, widened.text
    finally:
        app.dependency_overrides[get_current_context] = lambda: ctx


async def test_a_key_owner_may_narrow_the_list_and_a_rotation_keeps_it(async_client, ctx) -> None:
    first = await _secret(async_client, "first")
    second = await _secret(async_client, "second")
    created = await _create_key(async_client, allowed_secrets=[first, second])
    assert created.status_code == 200, created.text
    key_id = created.json()["data"]["item"]["id"]

    # The key's owner, no longer an admin, may still take secrets away.
    _as(ctx, workspace_role="Dev", tenant_role="Member")
    narrowed = await async_client.patch(f"/api/v1/api-keys/{key_id}", json={"allowed_secrets": [first]})
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json()["data"]["allowed_secrets"] == [first]

    rotated = await async_client.post(f"/api/v1/api-keys/{key_id}/rotate")
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["data"]["item"]["allowed_secrets"] == [first]

    cleared = await async_client.patch(
        f"/api/v1/api-keys/{rotated.json()['data']['item']['id']}", json={"allowed_secrets": []}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["data"]["allowed_secrets"] is None

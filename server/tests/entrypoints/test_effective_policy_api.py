"""One document lists every rule a workspace's gateways decide under."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.modules.billing.domain.models import Budget
from app.modules.identity.domain.models import ApiKey, Tenant, Workspace
from app.settings.settings import settings

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _container() -> None:
    from app.wiring import get_container

    # The API builds the container at startup; the ASGI test transport runs no lifespan.
    get_container()


async def _effective(async_client) -> dict:
    response = await async_client.get("/api/v1/security/policies/effective")
    assert response.status_code == 200, response.text
    body = response.json()
    return body.get("data", body)


async def test_rules_from_every_source_are_listed_by_policy(async_client, async_db, ctx, monkeypatch) -> None:
    monkeypatch.setattr(settings, "egress_allowlist", ["api.example.com"])
    async_db.add(Tenant(id=ctx.tenant_id, name="tenant"))
    async_db.add(
        Workspace(
            id=ctx.workspace_id,
            tenant_id=ctx.tenant_id,
            name="workspace",
            egress_allowlist=["docs.example.com"],
            pii_action_inbound="block",
            unpriced_call_policy="refuse",
        )
    )
    async_db.add(
        ApiKey(
            id="key_ci",
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            name="ci",
            key_prefix="sk-ci",
            key_hash="hash-ci",
            allowed_tools_json=["tool:http:request"],
        )
    )
    async_db.add(
        ApiKey(
            id="key_old",
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            name="old",
            key_prefix="sk-old",
            key_hash="hash-old",
            allowed_models_json=["model:test:chat"],
            status="revoked",
        )
    )
    async_db.add(
        Budget(
            id="bud_team",
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            name="Team",
            amount=Decimal("25"),
            currency="USD",
            created_by=ctx.user_id,
        )
    )
    await async_db.commit()

    document = await _effective(async_client)
    rules = document["rules"]
    by = {(rule["policy"], rule["source"], rule["ref"]): rule["rule"] for rule in rules}

    assert by[("egress", "deployment", None)]["allowlist"] == ["api.example.com"]
    workspace_egress = next(rule for rule in rules if rule["policy"] == "egress" and rule["source"] == "workspace")
    assert workspace_egress["rule"]["allowlist"] == ["docs.example.com"]
    # Cited as a decision under it would cite it: by the workspace's policy bundle.
    assert workspace_egress["ref"]
    assert by[("content_safety", "workspace", None)]["pii_action_inbound"] == "block"
    assert by[("content_safety", "workspace", None)]["overridden"] == ["inbound"]
    assert by[("unpriced_call", "workspace", None)] == {"policy": "refuse"}
    assert by[("tool_access", "api_key", "api_key:key_ci")]["allowed_tools"] == ["tool:http:request"]
    # A revoked key restricts nothing any more.
    assert not any(rule["ref"] == "api_key:key_old" for rule in rules)
    assert by[("budget", "budget", "bud_team")]["amount"] == "25"
    assert len(document["digest"]) == 64


async def test_the_digest_changes_with_any_rule_and_only_then(async_client, async_db, ctx) -> None:
    async_db.add(Tenant(id=ctx.tenant_id, name="tenant"))
    workspace = Workspace(id=ctx.workspace_id, tenant_id=ctx.tenant_id, name="workspace")
    async_db.add(workspace)
    await async_db.commit()

    first = (await _effective(async_client))["digest"]
    assert (await _effective(async_client))["digest"] == first

    workspace.unpriced_call_policy = "allow"
    async_db.add(workspace)
    await async_db.commit()

    assert (await _effective(async_client))["digest"] != first

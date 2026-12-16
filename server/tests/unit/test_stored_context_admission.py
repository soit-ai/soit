"""Queued work is admitted again, as the caller stands now, before it runs."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from app.auth.stored_context import StoredContextAdmission
from app.kernel.commons.errors import ForbiddenError, UnauthorizedError
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.modules.identity.domain.models import (
    ApiKey,
    Tenant,
    TenantMembership,
    Workspace,
    WorkspaceMembership,
)
from app.modules.identity.infra.workspace_access import DatabaseWorkspaceAccessResolver

TENANT = "tenant-admit"
WORKSPACE = "workspace-admit"
USER = "user-admit"


@pytest.fixture
def admission() -> StoredContextAdmission:
    return StoredContextAdmission(DatabaseWorkspaceAccessResolver())


def _recorded(**fields) -> RequestContext:
    return RequestContext(
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        user_id=USER,
        tenant_role="Owner",
        workspace_role="Admin",
        **fields,
    )


async def _seed(async_db, *, workspace_role: str = "Admin", member: bool = True) -> None:
    async_db.add(Tenant(id=TENANT, name="Admit", llm_rate_limit_per_minute=30, tool_daily_quota=500))
    async_db.add(
        Workspace(
            id=WORKSPACE,
            tenant_id=TENANT,
            name="Admit",
            llm_rate_limit_per_minute=10,
            content_capture="metadata_only",
        )
    )
    if member:
        async_db.add(TenantMembership(tenant_id=TENANT, user_id=USER, role="Member"))
        async_db.add(
            WorkspaceMembership(tenant_id=TENANT, workspace_id=WORKSPACE, user_id=USER, role=workspace_role)
        )
    await async_db.commit()


async def _key(async_db, **fields) -> ApiKey:
    key = ApiKey(
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        user_id=USER,
        name="queued",
        key_hash=f"hash-{fields.get('id', 'key')}",
        key_prefix="sk_test",
        scopes_json=["write"],
        **fields,
    )
    async_db.add(key)
    await async_db.commit()
    return key


@pytest.mark.asyncio
async def test_a_member_runs_with_the_standing_they_have_now(async_db, admission):
    await _seed(async_db, workspace_role="Viewer")

    admitted = await admission.admit(_recorded(), async_db)

    # Demoted since the work was queued: the lower role wins.
    assert admitted.workspace_role == "Viewer"
    assert admitted.tenant_role == "Member"
    assert admitted.llm_rate_limit_per_minute == 10
    assert admitted.tool_daily_quota == 500
    assert admitted.content_capture == "metadata_only"


@pytest.mark.asyncio
async def test_a_promotion_since_queuing_does_not_widen_the_work(async_db, admission):
    await _seed(async_db, workspace_role="Owner")

    admitted = await admission.admit(_recorded(), async_db)

    assert admitted.workspace_role == "Admin"


@pytest.mark.asyncio
async def test_a_member_who_left_cannot_run_queued_work(async_db, admission):
    await _seed(async_db, member=False)

    with pytest.raises(ForbiddenError) as refused:
        await admission.admit(_recorded(), async_db)
    assert refused.value.details["reason"] == "membership_revoked"


@pytest.mark.asyncio
async def test_a_revoked_key_cannot_run_queued_work(async_db, admission):
    await _seed(async_db)
    key = await _key(async_db, status="revoked")

    with pytest.raises(UnauthorizedError) as refused:
        await admission.admit(_recorded(api_key_id=key.id), async_db)
    assert refused.value.details["reason"] == "api_key_revoked"


@pytest.mark.asyncio
async def test_an_expired_key_cannot_run_queued_work(async_db, admission):
    await _seed(async_db)
    key = await _key(async_db, expires_at=utc_now() - timedelta(minutes=1))

    with pytest.raises(UnauthorizedError) as refused:
        await admission.admit(_recorded(api_key_id=key.id), async_db)
    assert refused.value.details["reason"] == "api_key_expired"


@pytest.mark.asyncio
async def test_a_key_runs_with_its_current_limits_and_allowlists(async_db, admission):
    await _seed(async_db)
    key = await _key(
        async_db,
        rate_limit_per_minute=5,
        daily_request_quota=50,
        allowed_tools_json=["tool:http:request"],
        allowed_secrets_json=["sec_upstream"],
    )
    recorded = _recorded(
        api_key_id=key.id,
        scopes=frozenset({"read", "write", "admin"}),
        allowed_tools=None,
    )

    admitted = await admission.admit(recorded, async_db)

    assert admitted.scopes == frozenset({"read", "write"})
    assert admitted.allowed_tools == frozenset({"tool:http:request"})
    assert admitted.allowed_secrets == frozenset({"sec_upstream"})
    assert admitted.api_key_rate_limit_per_minute == 5
    assert admitted.api_key_daily_request_quota == 50


@pytest.mark.asyncio
async def test_a_schedule_spends_the_workspace_limits(async_db, admission):
    await _seed(async_db, member=False)
    recorded = RequestContext(tenant_id=TENANT, workspace_id=WORKSPACE, user_id="system:schedule:sch_1")

    admitted = await admission.admit(recorded, async_db)

    assert admitted.workspace_role is None
    assert admitted.llm_rate_limit_per_minute == 10
    assert admitted.tool_daily_quota == 500
    assert admitted.content_capture == "metadata_only"


@pytest.mark.asyncio
async def test_a_schedule_of_a_workspace_that_is_gone_does_not_run(async_db, admission):
    recorded = RequestContext(tenant_id=TENANT, workspace_id=WORKSPACE, user_id="system:schedule:sch_1")

    with pytest.raises(ForbiddenError):
        await admission.admit(replace(recorded), async_db)

"""Identity rows for tests whose work is re-admitted against the database."""

from __future__ import annotations

from app.kernel.contracts.context import RequestContext
from app.modules.identity.domain.models import (
    Tenant,
    TenantMembership,
    Workspace,
    WorkspaceMembership,
)


async def seed_member(async_db, ctx: RequestContext, *, workspace_role: str = "Owner") -> None:
    """Make ``ctx``'s user a member of its tenant and workspace.

    Queued work runs only once the worker re-admits the context it was
    accepted under, so a test that drives the worker needs the member the
    context names to exist.
    """

    async_db.add(Tenant(id=ctx.tenant_id, name="Test tenant"))
    async_db.add(Workspace(id=ctx.workspace_id, tenant_id=ctx.tenant_id, name="Test workspace"))
    async_db.add(TenantMembership(tenant_id=ctx.tenant_id, user_id=ctx.user_id, role="Owner"))
    async_db.add(
        WorkspaceMembership(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            role=workspace_role,
        )
    )
    await async_db.commit()

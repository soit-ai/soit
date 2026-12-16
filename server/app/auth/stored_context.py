"""Admit a stored request context again before the work it describes runs.

Work queued by a request (a durable agent interaction, a retried task, a
schedule's firing) runs later, on a worker, as the context recorded when it
was accepted. Standing changes in between: the API key that started it may
be revoked or expire, the member may leave the workspace or be demoted, the
workspace's limits may tighten. Running on the recorded context would carry
authority the caller no longer holds, so the worker admits it again first.

The result never carries more than the record: the workspace role is the
lower of the recorded one and the current one, and the credential's scopes,
tool and model allowlists and limits are read afresh from the key. Work that
runs as no member (a ``system:`` principal such as a schedule) takes the
workspace's current limits, which a schedule used to run without.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC
from typing import Any

from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.errors import ForbiddenError, UnauthorizedError
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.identity.api_key_scopes import normalize_scopes
from app.kernel.identity.rbac import lower_workspace_role
from app.kernel.identity.workspace_access import WorkspaceAccess
from app.kernel.runtime.runs.content_capture import stricter_capture

SYSTEM_PRINCIPAL_PREFIX = "system:"
"""User ids of work that acts as no member, such as ``system:schedule:<id>``."""


def _lower_role(recorded: str | None, current: str) -> str:
    return lower_workspace_role(recorded, current) if recorded else current


class StoredContextAdmission:
    """Re-admit recorded contexts against the system of record."""

    def __init__(self, workspace_access_resolver: Any) -> None:
        self.workspace_access_resolver = workspace_access_resolver

    async def admit(self, ctx: RequestContext, db: AsyncSession) -> RequestContext:
        """The context to run recorded work as, or raise when it may not run.

        Reads on ``db``, the session the work itself runs on.
        """

        if ctx.user_id.startswith(SYSTEM_PRINCIPAL_PREFIX):
            return await self._admit_system(ctx, db)
        if ctx.api_key_id:
            return await self._admit_api_key(ctx, db)
        access = await self.workspace_access_resolver.resolve_on(db, ctx.tenant_id, ctx.workspace_id, ctx.user_id)
        if access is None:
            raise ForbiddenError(
                "The member who started this work is no longer in the workspace",
                {"reason": "membership_revoked"},
            )
        return self._with_access(
            ctx,
            access,
            workspace_role=_lower_role(ctx.workspace_role, access.workspace_role),
            tenant_role=access.tenant_role,
        )

    async def _admit_system(self, ctx: RequestContext, db: AsyncSession) -> RequestContext:
        limits = await self.workspace_access_resolver.workspace_limits_on(db, ctx.tenant_id, ctx.workspace_id)
        if limits is None:
            raise ForbiddenError(
                "The workspace this work belongs to no longer exists",
                {"reason": "workspace_missing"},
            )
        return replace(
            ctx,
            llm_rate_limit_per_minute=limits.llm_rate_limit_per_minute,
            tool_rate_limit_per_minute=limits.tool_rate_limit_per_minute,
            llm_daily_quota=limits.llm_daily_quota,
            tool_daily_quota=limits.tool_daily_quota,
            content_capture=stricter_capture(limits.content_capture, ctx.content_capture),
        )

    async def _admit_api_key(self, ctx: RequestContext, db: AsyncSession) -> RequestContext:
        from app.modules.identity.domain.models import ApiKey, ServicePrincipal

        key = await db.get(ApiKey, ctx.api_key_id)
        if key is None or key.status != "active" or key.tenant_id != ctx.tenant_id:
            raise UnauthorizedError(
                "The API key that started this work has been revoked",
                {"reason": "api_key_revoked"},
            )
        expires_at = key.expires_at
        if expires_at is not None:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at <= utc_now():
                raise UnauthorizedError(
                    "The API key that started this work has expired",
                    {"reason": "api_key_expired"},
                )
        scopes = normalize_scopes(key.scopes_json)
        if not scopes:
            raise ForbiddenError("API key has no usable scope", {"reason": "api_key_scopes"})
        principal = None
        if key.principal_id is not None:
            principal = await db.get(ServicePrincipal, key.principal_id)
            if principal is None or principal.status != "active" or principal.workspace_id != ctx.workspace_id:
                raise UnauthorizedError(
                    "The API key's service principal is not active",
                    {"reason": "principal_inactive"},
                )

        member = principal.owner_user_id if principal is not None else key.user_id
        access = await self.workspace_access_resolver.resolve_on(db, ctx.tenant_id, ctx.workspace_id, member)
        if access is None:
            raise ForbiddenError(
                "The API key's owner is no longer in the workspace",
                {"reason": "membership_revoked"},
            )
        current_role = (
            lower_workspace_role(principal.workspace_role, access.workspace_role)
            if principal is not None
            else access.workspace_role
        )
        admitted = self._with_access(
            ctx,
            access,
            workspace_role=_lower_role(ctx.workspace_role, current_role),
            tenant_role=None if principal is not None else access.tenant_role,
        )
        return replace(
            admitted,
            scopes=scopes,
            content_capture=stricter_capture(admitted.content_capture, key.content_capture),
            api_key_rate_limit_per_minute=key.rate_limit_per_minute,
            api_key_daily_request_quota=key.daily_request_quota,
            api_key_daily_token_quota=key.daily_token_quota,
            allowed_models=frozenset(key.allowed_models_json) if key.allowed_models_json is not None else None,
            allowed_tools=frozenset(key.allowed_tools_json) if key.allowed_tools_json is not None else None,
            allowed_secrets=frozenset(key.allowed_secrets_json) if key.allowed_secrets_json else None,
        )

    @staticmethod
    def _with_access(
        ctx: RequestContext,
        access: WorkspaceAccess,
        *,
        workspace_role: str,
        tenant_role: str | None,
    ) -> RequestContext:
        return replace(
            ctx,
            tenant_role=tenant_role,
            workspace_role=workspace_role,
            llm_rate_limit_per_minute=access.llm_rate_limit_per_minute,
            tool_rate_limit_per_minute=access.tool_rate_limit_per_minute,
            llm_daily_quota=access.llm_daily_quota,
            tool_daily_quota=access.tool_daily_quota,
            content_capture=stricter_capture(access.content_capture, ctx.content_capture),
        )


def build_stored_context_admission() -> StoredContextAdmission:
    from app.modules.identity.infra.workspace_access import (
        DatabaseWorkspaceAccessResolver,
    )

    return StoredContextAdmission(DatabaseWorkspaceAccessResolver())

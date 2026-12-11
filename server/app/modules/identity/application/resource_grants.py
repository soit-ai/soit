"""Grants of one resource to a user or principal, beyond their role."""



from app.kernel.commons.errors import (
    ForbiddenError,
    NotFoundError,
    ValidationError,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.runtime.db.models.audit import AuditEvent
from app.modules.identity.application.schemas import (
    ResourceGrantCreate,
)
from app.modules.identity.application.service_base import IdentityServiceBase
from app.modules.identity.domain.models import (
    ResourceGrant,
)


class IdentityResourceGrants(IdentityServiceBase):
    async def create_resource_grant(
        self,
        data: ResourceGrantCreate,
        ctx: RequestContext,
    ) -> ResourceGrant:
        """Create or update a resource grant.

        A grant reaches past every role and visibility check, a private
        resource's included, so granting is a workspace admin's call: with
        write permission alone a member could grant themselves anything.
        """
        if not ctx.can_govern():
            raise ForbiddenError("Workspace admin role required to grant access to a resource")

        if not data.actions:
            raise ValidationError("At least one action is required")

        actions = self._normalize_actions(data.actions)
        if not actions:
            raise ValidationError("At least one action is required")

        grant_repo = self.resource_grant_repo_factory(ctx)
        existing = await grant_repo.get_by_resource_user(
            data.resource_type,
            data.resource_id,
            data.user_id,
        )

        if existing:
            existing.actions = actions
            existing.updated_at = utc_now()
            grant = await grant_repo.update(existing)
            operation = "update"
        else:
            grant = await grant_repo.create(
                ResourceGrant(
                    resource_type=data.resource_type,
                    resource_id=data.resource_id,
                    user_id=data.user_id,
                    actions=actions,
                    created_by=ctx.user_id,
                )
            )
            operation = "grant"

        await self._log_resource_grant_audit(
            ctx=ctx,
            resource_type=data.resource_type,
            resource_id=data.resource_id,
            user_id=data.user_id,
            actions=actions,
            operation=operation,
        )
        await self._invalidate_permission_cache(
            ctx,
            data.resource_type,
            data.resource_id,
            data.user_id,
        )
        return grant

    async def revoke_resource_grant(
        self,
        resource_type: str,
        resource_id: str,
        user_id: str,
        ctx: RequestContext,
    ) -> None:
        """Revoke a resource grant; a workspace admin's call, as granting is."""
        if not ctx.can_govern():
            raise ForbiddenError("Workspace admin role required to revoke access to a resource")

        grant_repo = self.resource_grant_repo_factory(ctx)
        deleted = await grant_repo.delete_by_resource_user(resource_type, resource_id, user_id)
        if not deleted:
            raise NotFoundError("Resource grant not found")

        await self._log_resource_grant_audit(
            ctx=ctx,
            resource_type=resource_type,
            resource_id=resource_id,
            user_id=user_id,
            actions=[],
            operation="revoke",
        )
        await self._invalidate_permission_cache(ctx, resource_type, resource_id, user_id)

    async def list_resource_grants(
        self,
        resource_type: str | None,
        resource_id: str | None,
        ctx: RequestContext,
        *,
        limit: int = 500,
    ) -> list[ResourceGrant]:
        """List resource grants, for one resource or across the workspace.

        Naming a resource returns its grants. Omitting the resource id returns
        every grant in the workspace, optionally narrowed to one resource type,
        so the access surface can be answered in a single call instead of a
        request per object.
        """
        grant_repo = self.resource_grant_repo_factory(ctx)
        if resource_type and resource_id:
            return await grant_repo.list_by_resource(resource_type, resource_id)
        return await grant_repo.list_in_scope(resource_type=resource_type, limit=limit)

    async def _invalidate_permission_cache(
        self,
        ctx: RequestContext,
        resource_type: str,
        resource_id: str,
        user_id: str,
    ) -> None:
        from app.kernel.identity.permissions import get_permission_cache

        cache = get_permission_cache()
        await cache.invalidate_permission(
            ctx=ctx,
            user_id=user_id,
            resource_type=resource_type,
            resource_id=resource_id,
        )

    async def _log_resource_grant_audit(
        self,
        *,
        ctx: RequestContext,
        resource_type: str,
        resource_id: str,
        user_id: str,
        actions: list[str],
        operation: str,
    ) -> None:
        """Record a resource grant audit entry."""
        audit = AuditEvent(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            event_type="identity.resource_grant.changed",
            resource_type=resource_type,
            resource_id=resource_id,
            operation=operation,
            actor_user_id=ctx.user_id,
            subject_user_id=user_id,
            scope="workspace",
            payload_json={"actions": actions},
        )
        self.db.add(audit)
        await self.db.commit()

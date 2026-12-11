"""Tenants, workspaces, their members and roles, and workspace settings."""

from dataclasses import replace

from app.kernel.commons.errors import (
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.identity.rbac import (
    TENANT_ROLE_OWNER,
    TENANT_ROLES,
    WORKSPACE_ROLE_OWNER,
    WORKSPACE_ROLES,
)
from app.modules.identity.application.passwords import (
    hash_password_async,
    verify_password_async,
)
from app.modules.identity.application.schemas import (
    MembershipCreate,
    PasswordChange,
    TenantCreate,
    UserProfileUpdate,
    WorkspaceCreate,
    WorkspaceUpdate,
)
from app.modules.identity.application.service_base import IdentityServiceBase
from app.modules.identity.domain.models import (
    DEFAULT_UNPRICED_CALL_POLICY,
    Tenant,
    TenantMembership,
    User,
    Workspace,
    WorkspaceMembership,
)

_PII_ACTION_RANK = {"observe": 0, "redact": 1, "block": 2}
"""How strictly each content safety action treats personal data."""


class IdentityOrganizations(IdentityServiceBase):
    async def create_tenant(
        self,
        tenant_data: TenantCreate,
        user_id: str,
    ) -> Tenant:
        """Create a new tenant.

        Args:
            tenant_data: Tenant creation data.
            user_id: User ID of the creator (becomes owner).

        Returns:
            Created Tenant instance.
        """
        from app.settings.settings import settings

        if settings.single_organization:
            raise ForbiddenError(
                "This deployment runs a single organization; set SINGLE_ORGANIZATION=false to host more"
            )
        # Check if tenant name already exists
        existing = await self.tenant_repo.get_by_name(tenant_data.name)
        if existing:
            raise ValidationError("Tenant with this name already exists")

        # Create tenant
        tenant = Tenant(name=tenant_data.name)
        tenant = await self.tenant_repo.create(tenant)

        # Create owner membership
        membership = TenantMembership(
            tenant_id=tenant.id,
            user_id=user_id,
            role=TENANT_ROLE_OWNER,
        )
        await self.tenant_membership_repo.create(membership)

        return tenant

    async def create_workspace(
        self,
        workspace_data: WorkspaceCreate,
        ctx: RequestContext,
    ) -> Workspace:
        """Create a new workspace.

        Args:
            workspace_data: Workspace creation data.
            ctx: Request context.

        Returns:
            Created Workspace instance.
        """
        workspace_repo = self.workspace_repo_factory(ctx)

        # Check if workspace name already exists in tenant
        existing = await workspace_repo.get_by_name(workspace_data.name)
        if existing:
            raise ValidationError("Workspace with this name already exists")

        # Create workspace
        workspace = Workspace(
            tenant_id=ctx.tenant_id,
            name=workspace_data.name,
            description=workspace_data.description,
        )
        workspace = await workspace_repo.create(workspace)

        # Create owner membership
        membership_repo = self.workspace_membership_repo_factory(ctx)
        membership = WorkspaceMembership(
            tenant_id=ctx.tenant_id,
            workspace_id=workspace.id,
            user_id=ctx.user_id,
            role=WORKSPACE_ROLE_OWNER,
        )
        await membership_repo.create(membership)

        return workspace

    async def add_tenant_member(
        self,
        tenant_id: str,
        membership_data: MembershipCreate,
        ctx: RequestContext,
    ) -> TenantMembership:
        """Add a member to a tenant.

        Args:
            tenant_id: Tenant ID.
            membership_data: Membership creation data.
            ctx: Request context.

        Returns:
            Created TenantMembership instance.

        Raises:
            ForbiddenError: If user doesn't have permission.
            NotFoundError: If tenant or user not found.
        """
        # Check permission (only tenant admin/owner can add members)
        if ctx.tenant_id != tenant_id:
            raise ValidationError("Cannot add members to different tenant")

        if not ctx.is_tenant_admin():
            raise ValidationError("Tenant admin role required")

        # Verify tenant exists
        tenant = await self.tenant_repo.get_by_id(tenant_id)
        if not tenant:
            raise NotFoundError("Tenant not found")

        # Verify user exists
        user = await self.user_repo.get_by_id(membership_data.user_id)
        if not user:
            raise NotFoundError("User not found")

        if membership_data.role not in TENANT_ROLES:
            raise ValidationError("Invalid tenant role")
        if membership_data.role == TENANT_ROLE_OWNER and ctx.tenant_role != TENANT_ROLE_OWNER:
            # An admin may not hand out more than they hold.
            raise ForbiddenError("Only an organization owner can add another owner")

        # Check if membership already exists
        existing = await self.tenant_membership_repo.get(tenant_id, membership_data.user_id)
        if existing:
            raise ValidationError("User is already a member of this tenant")

        # Create membership
        membership = TenantMembership(
            tenant_id=tenant_id,
            user_id=membership_data.user_id,
            role=membership_data.role,
        )
        return await self.tenant_membership_repo.create(membership)

    async def add_workspace_member(
        self,
        workspace_id: str,
        membership_data: MembershipCreate,
        ctx: RequestContext,
    ) -> WorkspaceMembership:
        """Add a member to a workspace.

        Args:
            workspace_id: Workspace ID.
            membership_data: Membership creation data.
            ctx: Request context.

        Returns:
            Created WorkspaceMembership instance.

        Raises:
            ForbiddenError: If user doesn't have permission.
            NotFoundError: If workspace or user not found.
        """
        # Check permission (only workspace owner/maintainer can add members)
        workspace_repo = self.workspace_repo_factory(ctx)
        workspace = await workspace_repo.get_by_id(workspace_id)
        if not workspace:
            raise NotFoundError("Workspace not found")

        if not ctx.can_write():
            raise ValidationError("Workspace write permission required")

        # Verify user exists
        user = await self.user_repo.get_by_id(membership_data.user_id)
        if not user:
            raise NotFoundError("User not found")

        # Verify user is member of tenant
        tenant_membership = await self.tenant_membership_repo.get(ctx.tenant_id, membership_data.user_id)
        if not tenant_membership:
            raise ValidationError("User must be a member of the tenant first")

        if membership_data.role not in WORKSPACE_ROLES:
            raise ValidationError("Invalid workspace role")

        # Check if membership already exists
        membership_repo = self.workspace_membership_repo_factory(ctx)
        existing = await membership_repo.get(workspace_id, membership_data.user_id)
        if existing:
            raise ValidationError("User is already a member of this workspace")

        # Create membership
        membership = WorkspaceMembership(
            tenant_id=ctx.tenant_id,
            workspace_id=workspace_id,
            user_id=membership_data.user_id,
            role=membership_data.role,
        )
        return await membership_repo.create(membership)

    async def get_users(self, user_ids: list[str]) -> dict[str, User]:
        """Return the users with these IDs, keyed by ID; unknown IDs are absent."""
        return await self.user_repo.get_by_ids(user_ids)

    async def get_user(self, user_id: str) -> User:
        """Get user by id."""
        user = await self.user_repo.get_by_id(user_id)
        if not user:
            raise NotFoundError(f"User not found: {user_id}")
        return user

    async def update_user_profile(
        self,
        ctx: RequestContext,
        data: UserProfileUpdate,
    ) -> User:
        """Update current user profile."""
        user = await self.get_user(ctx.user_id)
        if data.email and data.email != user.email:
            existing = await self.user_repo.get_by_email(data.email)
            if existing and existing.id != user.id:
                raise ValidationError("User with this email already exists")
            user.email = data.email
        if data.name is not None:
            user.name = data.name
        if data.profile is not None:
            profile = dict(getattr(user, "profile_json", {}) or {})
            profile.update(data.profile)
            user.profile_json = profile
        user.updated_at = utc_now()
        return await self.user_repo.update(user)

    async def change_password(
        self,
        ctx: RequestContext,
        data: PasswordChange,
    ) -> None:
        """Change current user password."""
        user = await self.get_user(ctx.user_id)
        if not await verify_password_async(data.current_password, user.password_hash):
            raise UnauthorizedError("Current password is incorrect")
        user.password_hash = await hash_password_async(data.new_password)
        user.updated_at = utc_now()
        await self.user_repo.update(user)

    async def get_tenant(self, tenant_id: str) -> Tenant:
        """Get tenant by id."""
        tenant = await self.tenant_repo.get_by_id(tenant_id)
        if not tenant:
            raise NotFoundError(f"Tenant not found: {tenant_id}")
        return tenant

    async def list_workspaces(self, *, tenant_id: str, ctx: RequestContext) -> list[Workspace]:
        """List workspaces in a tenant."""
        if ctx.tenant_id != tenant_id:
            raise ValidationError("tenant_id mismatch with current context")
        repo = self.workspace_repo_factory(ctx)
        return await repo.list_by_tenant()

    async def get_workspace(self, *, workspace_id: str, ctx: RequestContext) -> Workspace:
        """Get workspace by id (ctx scoped)."""
        repo = self.workspace_repo_factory(ctx)
        workspace = await repo.get_by_id(workspace_id)
        if not workspace:
            raise NotFoundError(f"Workspace not found: {workspace_id}")
        return workspace

    async def update_workspace(
        self,
        workspace_id: str,
        ctx: RequestContext,
        data: WorkspaceUpdate,
    ) -> Workspace:
        """Update workspace metadata."""
        if not ctx.can_write():
            raise ValidationError("Workspace write permission required")
        repo = self.workspace_repo_factory(ctx)
        workspace = await repo.get_by_id(workspace_id)
        if not workspace:
            raise NotFoundError(f"Workspace not found: {workspace_id}")
        if data.name:
            workspace.name = data.name
        if data.description is not None:
            workspace.description = data.description
        if data.metadata is not None:
            metadata = dict(getattr(workspace, "metadata_json", {}) or {})
            metadata.update(data.metadata)
            workspace.metadata_json = metadata
        quota_fields = (
            "llm_rate_limit_per_minute",
            "tool_rate_limit_per_minute",
            "llm_daily_quota",
            "tool_daily_quota",
        )
        # Explicit null clears the workspace override so the tenant-level value applies.
        provided_quota_fields = [
            field for field in quota_fields if field in data.model_fields_set
        ]
        if provided_quota_fields:
            if not ctx.is_tenant_admin():
                raise ValidationError("Tenant admin role required to change workspace quotas")
            for field in provided_quota_fields:
                setattr(workspace, field, getattr(data, field))
        if "require_mfa" in data.model_fields_set and data.require_mfa is not None:
            # A workspace-wide security requirement, not a personal preference:
            # the same bar as changing quotas.
            if not ctx.is_tenant_admin():
                raise ValidationError(
                    "Tenant admin role required to change the workspace MFA requirement"
                )
            workspace.require_mfa = bool(data.require_mfa)
        if "content_capture" in data.model_fields_set and data.content_capture is not None:
            # Keeping content again is a privacy decision for the tenant;
            # keeping less is one a workspace admin may make alone.
            loosening = data.content_capture == "full" and workspace.content_capture != "full"
            if loosening and not ctx.is_tenant_admin():
                raise ValidationError(
                    "Tenant admin role required to keep run content in this workspace again"
                )
            if not loosening and not (ctx.can_govern() or ctx.is_tenant_admin()):
                raise ValidationError(
                    "Workspace admin role required to change what runs keep of content"
                )
            workspace.content_capture = data.content_capture
        self._apply_pii_actions(workspace, data, ctx)
        self._apply_unpriced_call_policy(workspace, data, ctx)
        self._apply_self_approval(workspace, data, ctx)
        workspace.updated_at = utc_now()
        return await repo.update(workspace)

    @staticmethod
    def _apply_unpriced_call_policy(workspace: Workspace, data: WorkspaceUpdate, ctx: RequestContext) -> None:
        """Set what calls with no price do here; null restores the default.

        Whether to allow spending no budget can see is a governance decision,
        the same bar as changing the budgets themselves.
        """
        if "unpriced_call_policy" not in data.model_fields_set:
            return
        if not (ctx.can_govern() or ctx.is_tenant_admin()):
            raise ValidationError("Workspace admin role required to change how unpriced calls are handled")
        policy = data.unpriced_call_policy
        workspace.unpriced_call_policy = None if policy in (None, DEFAULT_UNPRICED_CALL_POLICY) else policy

    @staticmethod
    def _apply_self_approval(workspace: Workspace, data: WorkspaceUpdate, ctx: RequestContext) -> None:
        """Set whether requesters may approve their own approval requests.

        Who may wave their own call through is a governance decision.
        """
        if "forbid_self_approval" not in data.model_fields_set:
            return
        if not (ctx.can_govern() or ctx.is_tenant_admin()):
            raise ValidationError("Workspace admin role required to change who may approve their own requests")
        workspace.forbid_self_approval = True if data.forbid_self_approval else None

    @staticmethod
    def _apply_pii_actions(workspace: Workspace, data: WorkspaceUpdate, ctx: RequestContext) -> None:
        """Set the workspace's PII overrides; null returns one to the deployment.

        Handling personal data more strictly than the deployment is a workspace
        admin's call. Handling it more loosely is a privacy decision for the
        tenant, the same bar as keeping run content again.
        """
        fields = [
            field
            for field in ("pii_action_inbound", "pii_action_outbound")
            if field in data.model_fields_set
        ]
        if not fields:
            return
        if not (ctx.can_govern() or ctx.is_tenant_admin()):
            raise ValidationError(
                "Workspace admin role required to change how personal data is handled"
            )
        from app.settings.settings import settings

        floor = _PII_ACTION_RANK.get(settings.content_safety_pii_action, 0)
        for field in fields:
            action = getattr(data, field)
            if action is not None and _PII_ACTION_RANK[action] < floor and not ctx.is_tenant_admin():
                raise ValidationError(
                    "Tenant admin role required to handle personal data more loosely "
                    "than the deployment"
                )
            setattr(workspace, field, action)

    async def get_user_workspace_role(
        self,
        workspace_id: str,
        user_id: str,
        ctx: RequestContext,
    ) -> str | None:
        """Get user's role in a workspace."""
        membership_repo = self.workspace_membership_repo_factory(ctx)
        membership = await membership_repo.get(workspace_id, user_id)
        return membership.role if membership else None

    async def list_workspace_members(
        self,
        workspace_id: str,
        ctx: RequestContext,
    ) -> list[WorkspaceMembership]:
        """List workspace members."""
        repo = self.workspace_membership_repo_factory(ctx)
        return await repo.get_by_workspace(workspace_id)

    async def list_my_workspaces(
        self, ctx: RequestContext
    ) -> list[tuple[Workspace, str, Tenant]]:
        """Return the caller's own workspaces in every tenant they belong to.

        Distinct from ``list_workspaces``, which answers "every workspace in
        this tenant" and is an administrative question. This one is what a
        workspace switcher needs, and any member may ask it. The current
        tenant comes first; a request through any of these workspaces acts in
        that workspace's tenant, so switching between organizations needs no
        new sign-in.
        """
        tenant_memberships = sorted(
            await self.tenant_membership_repo.get_by_user(ctx.user_id),
            key=lambda item: (item.tenant_id != ctx.tenant_id, item.created_at),
        )
        rows: list[tuple[Workspace, str, Tenant]] = []
        for tenant_membership in tenant_memberships:
            tenant = await self.tenant_repo.get_by_id(tenant_membership.tenant_id)
            if tenant is None:
                continue
            scoped = replace(ctx, tenant_id=tenant.id)
            membership_repo = self.workspace_membership_repo_factory(scoped)
            workspace_repo = self.workspace_repo_factory(scoped)
            pairs: list[tuple[Workspace, str]] = []
            for membership in await membership_repo.get_by_user(ctx.user_id):
                workspace = await workspace_repo.get_by_id(membership.workspace_id)
                # A membership can outlive the workspace it points at; showing a
                # dangling row in a switcher would offer a destination that 404s.
                if workspace is None or workspace.tenant_id != tenant.id:
                    continue
                pairs.append((workspace, membership.role))
            pairs.sort(key=lambda pair: pair[0].created_at)
            rows.extend((workspace, role, tenant) for workspace, role in pairs)
        return rows

    async def update_workspace_member_role(
        self,
        workspace_id: str,
        user_id: str,
        role: str,
        ctx: RequestContext,
    ) -> WorkspaceMembership:
        """Update workspace member role."""
        if role not in WORKSPACE_ROLES:
            raise ValidationError("Invalid workspace role")
        repo = self.workspace_membership_repo_factory(ctx)
        membership = await repo.get(workspace_id, user_id)
        if not membership:
            raise NotFoundError("Workspace membership not found")
        membership.role = role
        return await repo.update(membership)

    async def remove_workspace_member(
        self,
        workspace_id: str,
        user_id: str,
        ctx: RequestContext,
    ) -> None:
        """Remove a member from workspace."""
        if user_id == ctx.user_id:
            raise ValidationError("Cannot remove yourself from the workspace")
        repo = self.workspace_membership_repo_factory(ctx)
        deleted = await repo.delete(workspace_id, user_id)
        if not deleted:
            raise NotFoundError("Workspace membership not found")

    async def get_user_tenant_role(
        self,
        tenant_id: str,
        user_id: str,
    ) -> str | None:
        """Get user's role in a tenant."""
        membership = await self.tenant_membership_repo.get(tenant_id, user_id)
        return membership.role if membership else None

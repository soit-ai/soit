"""The state every part of the identity service shares: its repositories,
ports and settings, and the helpers more than one part uses."""

from collections.abc import Awaitable, Callable

from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.contracts.context import RequestContext
from app.kernel.identity.auth import JWTManager
from app.kernel.identity.rbac import (
    TENANT_ROLE_ADMIN,
    TENANT_ROLE_OWNER,
    WORKSPACE_ROLE_ADMIN,
    WORKSPACE_ROLE_OWNER,
)
from app.kernel.ports.mail.interface import MailPort
from app.modules.identity.application.ports import (
    AccountDeletionRequestRepositoryPort,
    ApiKeyRepositoryPort,
    IdentityTokenRepositoryPort,
    PinnedObjectRepositoryPort,
    ResourceGrantRepositoryPort,
    SavedViewRepositoryPort,
    ServicePrincipalRepositoryPort,
    TenantMembershipRepositoryPort,
    TenantRepositoryPort,
    UserMfaRepositoryPort,
    UserRepositoryPort,
    UserSessionRepositoryPort,
    WorkspaceInvitationRepositoryPort,
    WorkspaceMembershipRepositoryPort,
    WorkspaceRepositoryPort,
)
from app.modules.identity.application.sign_in_throttle import SignInThrottle
from app.modules.identity.domain.models import (
    Workspace,
    WorkspaceMembership,
)


class IdentityServiceBase:
    """The shared state of the identity service; see IdentityService."""

    def __init__(
        self,
        db: AsyncSession,
        jwt_manager: JWTManager,
        user_repo: UserRepositoryPort,
        tenant_repo: TenantRepositoryPort,
        tenant_membership_repo: TenantMembershipRepositoryPort,
        workspace_repo_factory: Callable[[RequestContext], WorkspaceRepositoryPort],
        workspace_membership_repo_factory: Callable[[RequestContext], WorkspaceMembershipRepositoryPort],
        api_key_repo: ApiKeyRepositoryPort,
        resource_grant_repo_factory: Callable[[RequestContext], ResourceGrantRepositoryPort],
        session_repo: UserSessionRepositoryPort,
        saved_view_repo_factory: Callable[[RequestContext], SavedViewRepositoryPort],
        pin_repo_factory: Callable[[RequestContext], PinnedObjectRepositoryPort],
        mfa_repo: UserMfaRepositoryPort,
        deletion_repo: AccountDeletionRequestRepositoryPort,
        token_repo: IdentityTokenRepositoryPort,
        invitation_repo: WorkspaceInvitationRepositoryPort,
        mail_port: MailPort | None = None,
        service_principal_repo_factory: (
            Callable[[RequestContext], ServicePrincipalRepositoryPort] | None
        ) = None,
        sign_in_throttle: SignInThrottle | None = None,
        secret_exists: Callable[[RequestContext, str], Awaitable[bool]] | None = None,
    ):
        """Initialize identity service.

        Args:
            db: Database session.
            jwt_manager: JWT manager instance.
        """
        self.db = db
        self.jwt_manager = jwt_manager
        self.user_repo = user_repo
        self.tenant_repo = tenant_repo
        self.tenant_membership_repo = tenant_membership_repo
        self.workspace_repo_factory = workspace_repo_factory
        self.service_principal_repo_factory = service_principal_repo_factory
        # Whether a secret id names a live secret of the context's workspace;
        # an API key may list only those.
        self.secret_exists = secret_exists
        self.workspace_membership_repo_factory = workspace_membership_repo_factory
        self.api_key_repo = api_key_repo
        self.resource_grant_repo_factory = resource_grant_repo_factory
        self.session_repo = session_repo
        self.saved_view_repo_factory = saved_view_repo_factory
        self.pin_repo_factory = pin_repo_factory
        self.mfa_repo = mfa_repo
        self.deletion_repo = deletion_repo
        self.token_repo = token_repo
        self.invitation_repo = invitation_repo
        self.mail_port = mail_port
        if sign_in_throttle is None:
            from app.settings.settings import settings

            sign_in_throttle = SignInThrottle(
                max_failures=settings.auth_max_failed_attempts,
                window_seconds=settings.auth_lockout_seconds,
            )
        self.sign_in_throttle = sign_in_throttle

    def _normalize_actions(self, actions: list[str]) -> list[str]:
        normalized = []
        seen = set()
        for action in actions:
            value = action.strip().lower()
            if not value:
                continue
            if value in seen:
                continue
            normalized.append(value)
            seen.add(value)
        return normalized

    async def _ensure_workspace_membership(
        self,
        *,
        tenant_id: str,
        user_id: str,
        tenant_role: str | None,
    ) -> tuple[str, str]:
        ctx = RequestContext(
            tenant_id=tenant_id,
            workspace_id="bootstrap",
            user_id=user_id,
            tenant_role=tenant_role,
        )
        membership_repo = self.workspace_membership_repo_factory(ctx)
        memberships = await membership_repo.get_by_user(user_id)
        if memberships:
            memberships.sort(key=lambda item: item.created_at)
            membership = memberships[0]
            return membership.workspace_id, membership.role

        workspace_repo = self.workspace_repo_factory(ctx)
        if tenant_role in (TENANT_ROLE_OWNER, TENANT_ROLE_ADMIN):
            # Organization owners and admins answer for every workspace; one
            # who belongs to none is placed in the organization's first at
            # the matching workspace role.
            workspaces = await workspace_repo.list_by_tenant()
            if workspaces:
                workspace = workspaces[0]
            else:
                workspace = Workspace(
                    name="default",
                    description="Default workspace",
                )
                workspace = await workspace_repo.create(workspace)
            role = WORKSPACE_ROLE_OWNER if tenant_role == TENANT_ROLE_OWNER else WORKSPACE_ROLE_ADMIN
        else:
            # A member is never placed in a shared workspace on the strength of
            # the organization role: what they may see there is for that
            # workspace's admins to grant. One who belongs to none gets a
            # personal workspace of their own.
            workspace = await workspace_repo.create(
                Workspace(
                    name=await self._personal_workspace_name(workspace_repo, user_id),
                    description="Personal workspace",
                )
            )
            role = WORKSPACE_ROLE_OWNER
        await membership_repo.create(
            WorkspaceMembership(
                workspace_id=workspace.id,
                user_id=user_id,
                role=role,
            )
        )
        return workspace.id, role

    async def _personal_workspace_name(
        self, workspace_repo: WorkspaceRepositoryPort, user_id: str
    ) -> str:
        """A workspace name for one person, unique within their organization."""
        user = await self.user_repo.get_by_id(user_id)
        label = ""
        if user is not None:
            label = (user.name or "").strip() or (user.email or "").split("@")[0].strip()
        label = label[:100] or "Personal"
        name = f"{label}'s workspace"
        if await workspace_repo.get_by_name(name) is not None:
            name = f"{name} ({user_id[-6:]})"
        return name

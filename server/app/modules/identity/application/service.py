""" service

Identity domain business logic.
"""

import hashlib
import logging
import secrets
from datetime import UTC, timedelta

from app.kernel.commons.errors import (
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.identity import sealing, totp
from app.kernel.identity.rbac import (
    TENANT_ROLE_MEMBER,
    TENANT_ROLE_OWNER,
    TENANT_ROLES,
    WORKSPACE_ROLES,
)
from app.kernel.ports.mail.interface import MailMessage
from app.kernel.runtime.common.advisory_lock import acquire_xact_lock
from app.kernel.runtime.db.models.audit import AuditEvent
from app.modules.identity.application.api_keys import IdentityApiKeys
from app.modules.identity.application.organizations import IdentityOrganizations
from app.modules.identity.application.passwords import (
    hash_password_async,
    verify_password_async,
)
from app.modules.identity.application.preferences import IdentityPreferences
from app.modules.identity.application.resource_grants import IdentityResourceGrants
from app.modules.identity.application.schemas import (
    UserCreate,
)
from app.modules.identity.domain.models import (
    AccountDeletionRequest,
    IdentityToken,
    Tenant,
    TenantMembership,
    User,
    UserMfa,
    UserSession,
    WorkspaceInvitation,
    WorkspaceMembership,
)

MFA_CHALLENGE_PURPOSE = "mfa_challenge"
"""Marks a token that may only complete a sign-in, never authorize a request."""

MFA_CHALLENGE_MINUTES = 5
"""How long the gap between password and code may stay open."""

SIGN_IN_PASSWORD = "password"
SIGN_IN_SECOND_FACTOR = "second_factor"
PASSWORD_RESET_MAIL = "password_reset"
"""Sign-in throttle scopes: a password guessed per email, a second factor per
user, and reset mails per address."""

_dummy_password_hash: str | None = None


async def _absent_account_hash() -> str:
    """A real hash to check against when no account has the address.

    Without it a sign-in for an unknown address answers without hashing, and
    the difference in response time tells a caller which addresses exist.
    """
    global _dummy_password_hash
    if _dummy_password_hash is None:
        _dummy_password_hash = await hash_password_async(secrets.token_urlsafe(16))
    return _dummy_password_hash

PASSWORD_RESET_MINUTES = 30
"""A reset link is short-lived: it is a password in the recipient's mailbox."""

EMAIL_VERIFICATION_MINUTES = 60 * 24
"""Confirming an address is not urgent, so the link lasts a day."""

INVITATION_DAYS = 14
"""How long an offer of membership stays open."""

logger = logging.getLogger(__name__)


class MfaRequired(Exception):
    """Raised instead of a session when a second factor still has to be proved.

    Carries the challenge token rather than a message: the caller needs it to
    continue, and an exception is how the password path refuses to hand back a
    session without saying "wrong password".
    """

    def __init__(self, challenge_token: str) -> None:
        super().__init__("Two-factor authentication is required")
        self.challenge_token = challenge_token


class IdentityService(
    IdentityOrganizations,
    IdentityApiKeys,
    IdentityResourceGrants,
    IdentityPreferences,
):
    """Service for identity management."""

    async def register_user(
        self,
        user_data: UserCreate,
        tenant_name: str | None = None,
        *,
        organization_role: str | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[User, Tenant, str, str, str]:
        """Register a new user and place them in an organization (tenant).

        - With ``user_data.invitation_token``: the account joins the inviting
          organization as a member, and the invited workspace at the offered
          role. The invitation must be addressed to the account's email.
        - In a single-organization deployment (the Community default) whose
          organization already exists: the account joins it at
          ``organization_role``, Member unless a trusted caller such as the
          admin bootstrap says otherwise. A member gets a personal workspace.
        - Otherwise the account founds an organization, named ``tenant_name``,
          and owns it.

        Returns:
            Tuple of (User, Tenant, access_token, workspace_id, refresh_token).

        Raises:
            ValidationError: If user already exists or validation fails.
        """
        from app.settings.settings import settings

        if organization_role is not None and organization_role not in TENANT_ROLES:
            raise ValidationError("Invalid tenant role")
        existing_user = await self.user_repo.get_by_email(user_data.email)
        if existing_user:
            raise ValidationError("User with this email already exists")

        # Everything that can refuse the registration is checked before the
        # account exists, so a refusal leaves no account behind.
        invitation: WorkspaceInvitation | None = None
        if user_data.invitation_token:
            invitation = await self._redeemable_invitation(user_data.invitation_token)
            if invitation.email != user_data.email.strip().lower():
                raise ForbiddenError("This invitation was sent to a different address")
        organization: Tenant | None = None
        if invitation is None and settings.single_organization:
            organization = await self.tenant_repo.get_oldest()
        if invitation is None and organization is None and tenant_name:
            if await self.tenant_repo.get_by_name(tenant_name):
                raise ValidationError("Tenant with this name already exists")

        password_hash = await hash_password_async(user_data.password)
        user = await self.user_repo.create(
            User(
                email=user_data.email,
                password_hash=password_hash,
                name=user_data.name,
            )
        )

        if invitation is not None and user_data.invitation_token:
            await self.accept_invitation(user_data.invitation_token, user.id)
            tenant = await self.tenant_repo.get_by_id(invitation.tenant_id)
            if tenant is None:
                raise NotFoundError("Tenant not found")
            tenant_role = TENANT_ROLE_MEMBER
        else:
            tenant, tenant_role = await self._organization_for_new_account(
                user,
                tenant_name=tenant_name,
                organization_role=organization_role,
                single_organization=settings.single_organization,
            )

        workspace_id, workspace_role = await self._ensure_workspace_membership(
            tenant_id=tenant.id,
            user_id=user.id,
            tenant_role=tenant_role,
        )

        session, refresh_token = await self._issue_session(
            user_id=user.id,
            tenant_id=tenant.id,
            workspace_id=workspace_id,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        access_token = self.jwt_manager.create_access_token(
            user_id=user.id,
            tenant_id=tenant.id,
            workspace_id=workspace_id,
            tenant_role=tenant_role,
            workspace_role=workspace_role,
            session_id=session.id,
        )

        return user, tenant, access_token, workspace_id, refresh_token

    async def _organization_for_new_account(
        self,
        user: User,
        *,
        tenant_name: str | None,
        organization_role: str | None,
        single_organization: bool,
    ) -> tuple[Tenant, str]:
        """Join the deployment's organization, or found one; return it and the role."""
        if single_organization:
            # Two first sign-ups at once must not found two organizations: the
            # second waits here until the first has committed its tenant.
            await acquire_xact_lock(self.db, "identity", "organization-bootstrap")
            organization = await self.tenant_repo.get_oldest()
            if organization is not None:
                role = organization_role or TENANT_ROLE_MEMBER
                await self.tenant_membership_repo.create(
                    TenantMembership(tenant_id=organization.id, user_id=user.id, role=role)
                )
                return organization, role

        name = tenant_name or await self._default_organization_name(user)
        tenant = await self.tenant_repo.create(Tenant(name=name))
        await self.tenant_membership_repo.create(
            TenantMembership(tenant_id=tenant.id, user_id=user.id, role=TENANT_ROLE_OWNER)
        )
        return tenant, TENANT_ROLE_OWNER

    async def _default_organization_name(self, user: User) -> str:
        label = (user.name or "").strip() or (user.email or "").split("@")[0].strip()
        name = f"{label[:100] or 'My'}'s organization"
        if await self.tenant_repo.get_by_name(name) is not None:
            name = f"{name} ({user.id[-6:]})"
        return name

    async def authenticate_user(
        self,
        email: str,
        password: str,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[User, str, str, str]:
        """Authenticate a user.

        Args:
            email: User email.
            password: User password.

        Returns:
            Tuple of (User, access_token, workspace_id, refresh_token).

        Raises:
            UnauthorizedError: If authentication fails.
        """
        await self.sign_in_throttle.ensure_allowed(SIGN_IN_PASSWORD, email)
        user = await self.user_repo.get_by_email(email)
        if user is None:
            await verify_password_async(password, await _absent_account_hash())
            await self.sign_in_throttle.record_failure(SIGN_IN_PASSWORD, email)
            raise UnauthorizedError("Invalid email or password")

        # The password is checked before the account's state, so only someone
        # who knows the password learns that the account is disabled.
        if not await verify_password_async(password, user.password_hash):
            await self.sign_in_throttle.record_failure(SIGN_IN_PASSWORD, email)
            raise UnauthorizedError("Invalid email or password")
        await self.sign_in_throttle.reset(SIGN_IN_PASSWORD, email)

        if not user.is_active:
            raise UnauthorizedError("User account is inactive")

        # Get user's primary tenant (first membership)
        memberships = await self.tenant_membership_repo.get_by_user(user.id)
        if not memberships:
            raise UnauthorizedError("User has no tenant membership")
        memberships.sort(key=lambda item: item.created_at)
        tenant_id = memberships[0].tenant_id
        tenant_role = memberships[0].role

        if await self.mfa_is_active(user.id):
            # Stop here. A password alone must not produce a session, so the
            # caller gets a short-lived challenge instead and comes back with
            # a code.
            raise MfaRequired(self._issue_mfa_challenge(user.id, tenant_id))

        workspace_id, workspace_role = await self._ensure_workspace_membership(
            tenant_id=tenant_id,
            user_id=user.id,
            tenant_role=tenant_role,
        )

        session, refresh_token = await self._issue_session(
            user_id=user.id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        access_token = self.jwt_manager.create_access_token(
            user_id=user.id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            tenant_role=tenant_role,
            workspace_role=workspace_role,
            session_id=session.id,
        )

        return user, access_token, workspace_id, refresh_token

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    @staticmethod
    def _hash_refresh_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    async def _issue_session(
        self,
        *,
        user_id: str,
        tenant_id: str,
        workspace_id: str | None,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[UserSession, str]:
        """Open a session and mint the refresh token that renews it.

        The token is returned once; only its hash is kept, so a leaked database
        cannot be replayed as a sign-in.
        """
        refresh_token = secrets.token_urlsafe(48)
        session = UserSession(
            tenant_id=tenant_id,
            user_id=user_id,
            workspace_id=workspace_id,
            refresh_token_hash=self._hash_refresh_token(refresh_token),
            user_agent=(user_agent or "")[:512] or None,
            ip_address=(ip_address or "")[:64] or None,
            expires_at=utc_now() + timedelta(days=self._refresh_token_days()),
        )
        return await self.session_repo.create(session), refresh_token

    @staticmethod
    def _refresh_token_days() -> int:
        from app.settings.settings import settings

        return max(1, int(settings.refresh_token_expire_days))

    def _session_is_live(self, session: UserSession) -> bool:
        if session.status != "active":
            return False
        expires_at = session.expires_at
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        return expires_at is None or expires_at > utc_now()

    async def refresh_session(
        self,
        refresh_token: str,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[str, str, str | None]:
        """Exchange a refresh token for a new access token.

        The refresh token is rotated on every use, and presenting a rotated-out
        token ends the session: either it was replayed by someone who should
        not have it, or the real client lost the race and needs to sign in
        again. Both are safer resolved by ending the session than by guessing.

        Returns:
            (access_token, new_refresh_token, workspace_id)
        """
        session = await self.session_repo.get_by_refresh_hash(
            self._hash_refresh_token(refresh_token)
        )
        if session is None:
            raise UnauthorizedError("Invalid refresh token")
        if not self._session_is_live(session):
            raise UnauthorizedError("Session has ended")

        user = await self.user_repo.get_by_id(session.user_id)
        if user is None or not user.is_active:
            await self._end_session(session, revoked_by="system")
            raise UnauthorizedError("User account is inactive")

        memberships = await self.tenant_membership_repo.get_by_user(user.id)
        membership = next(
            (item for item in memberships if item.tenant_id == session.tenant_id),
            None,
        )
        if membership is None:
            await self._end_session(session, revoked_by="system")
            raise UnauthorizedError("User is no longer a member of this tenant")

        workspace_id, workspace_role = await self._ensure_workspace_membership(
            tenant_id=session.tenant_id,
            user_id=user.id,
            tenant_role=membership.role,
        )

        rotated = secrets.token_urlsafe(48)
        session.refresh_token_hash = self._hash_refresh_token(rotated)
        session.last_seen_at = utc_now()
        session.workspace_id = workspace_id
        if user_agent:
            session.user_agent = user_agent[:512]
        if ip_address:
            session.ip_address = ip_address[:64]
        await self.session_repo.save(session)

        access_token = self.jwt_manager.create_access_token(
            user_id=user.id,
            tenant_id=session.tenant_id,
            workspace_id=workspace_id,
            tenant_role=membership.role,
            workspace_role=workspace_role,
            session_id=session.id,
        )
        return access_token, rotated, workspace_id

    async def list_sessions(self, ctx: RequestContext) -> list[UserSession]:
        """List the caller's own sessions, most recently active first."""
        return await self.session_repo.list_by_user(ctx.user_id)

    async def _end_session(self, session: UserSession, *, revoked_by: str) -> UserSession:
        session.status = "revoked"
        session.revoked_at = utc_now()
        session.revoked_by = revoked_by
        # Rotating the hash to an unmatchable value means a refresh token in
        # flight cannot be presented again even if the status check is missed.
        session.refresh_token_hash = f"revoked:{session.id}:{secrets.token_hex(8)}"
        return await self.session_repo.save(session)

    async def revoke_session(self, ctx: RequestContext, session_id: str) -> UserSession:
        """End one of the caller's own sessions."""
        session = await self.session_repo.get_by_id(session_id)
        if session is None or session.user_id != ctx.user_id:
            # Not found and not yours are the same answer: a caller must not be
            # able to probe for other people's session ids.
            raise NotFoundError("Session not found")
        if session.status != "active":
            return session
        ended = await self._end_session(session, revoked_by=ctx.user_id)
        await self._log_session_audit(ctx, ended, operation="revoke")
        return ended

    async def revoke_all_sessions(
        self,
        ctx: RequestContext,
        *,
        except_session_id: str | None = None,
    ) -> int:
        """End every session the caller has, optionally sparing the current one."""
        ended = 0
        for session in await self.session_repo.list_by_user(ctx.user_id):
            if except_session_id and session.id == except_session_id:
                continue
            await self._end_session(session, revoked_by=ctx.user_id)
            ended += 1
        if ended:
            await self._log_session_audit(ctx, None, operation="revoke_all", count=ended)
        return ended

    async def _log_session_audit(
        self,
        ctx: RequestContext,
        session: UserSession | None,
        *,
        operation: str,
        count: int | None = None,
    ) -> None:
        payload: dict = {"operation": operation}
        if count is not None:
            payload["count"] = count
        self.db.add(
            AuditEvent(
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                event_type="identity.session.revoked",
                resource_type="user_session",
                resource_id=session.id if session else None,
                operation=operation,
                actor_user_id=ctx.user_id,
                subject_user_id=session.user_id if session else ctx.user_id,
                outcome="revoked",
                scope="tenant",
                payload_json=payload,
            )
        )
        await self.db.commit()

    # ------------------------------------------------------------------
    # Closing an account
    # ------------------------------------------------------------------

    async def get_deletion_request(self, ctx: RequestContext) -> AccountDeletionRequest | None:
        """The caller's pending closure request, if they have one."""
        return await self.deletion_repo.get_pending_for_user(ctx.user_id)

    async def request_account_deletion(
        self,
        ctx: RequestContext,
        reason: str | None = None,
    ) -> AccountDeletionRequest:
        """Ask for the account to be closed, after a pause.

        Refused for the last owner of a tenant: closing it would leave the
        tenant with nobody who can administer it, and every other member locked
        out of changes only an owner can make. Hand the role over first.
        """
        from app.settings.settings import settings

        existing = await self.deletion_repo.get_pending_for_user(ctx.user_id)
        if existing is not None:
            return existing

        if await self._is_last_tenant_owner(ctx.tenant_id, ctx.user_id):
            raise ValidationError(
                "Transfer ownership of the tenant before closing this account"
            )

        grace_days = max(0, int(settings.account_deletion_grace_days))
        request = await self.deletion_repo.save(
            AccountDeletionRequest(
                user_id=ctx.user_id,
                tenant_id=ctx.tenant_id,
                reason=(reason or "").strip()[:512] or None,
                execute_after=utc_now() + timedelta(days=grace_days),
            )
        )
        await self._log_deletion_audit(ctx, request, operation="request")
        return request

    async def cancel_account_deletion(self, ctx: RequestContext) -> AccountDeletionRequest:
        """Withdraw a pending closure request."""
        request = await self.deletion_repo.get_pending_for_user(ctx.user_id)
        if request is None:
            raise NotFoundError("No closure request is pending")
        request.status = "cancelled"
        request.cancelled_at = utc_now()
        request.updated_at = utc_now()
        saved = await self.deletion_repo.save(request)
        await self._log_deletion_audit(ctx, saved, operation="cancel")
        return saved

    async def _is_last_tenant_owner(self, tenant_id: str, user_id: str) -> bool:
        memberships = await self.tenant_membership_repo.get_by_tenant(tenant_id)
        owners = [item for item in memberships if item.role == TENANT_ROLE_OWNER]
        return len(owners) == 1 and owners[0].user_id == user_id

    async def execute_account_deletion(self, request: AccountDeletionRequest) -> AccountDeletionRequest:
        """Close the account: end its access, keep what it did.

        Sessions end, API keys are revoked, the second factor is dropped and
        the user is deactivated. Runs, audits and approvals are untouched --
        they record who authorised what, and a closure that rewrote them would
        make the audit trail worth nothing.
        """
        user = await self.user_repo.get_by_id(request.user_id)
        if user is not None:
            user.is_active = False
            user.updated_at = utc_now()
            await self.user_repo.update(user)

        for session in await self.session_repo.list_by_user(request.user_id):
            await self._end_session(session, revoked_by="account_closure")

        for key in await self.api_key_repo.list_by_user(request.user_id):
            if key.status == "active":
                key.status = "revoked"
                key.revoked_at = utc_now()
                await self.api_key_repo.update(key)

        enrolment = await self.mfa_repo.get_by_user(request.user_id)
        if enrolment is not None:
            await self.mfa_repo.delete(enrolment)

        request.status = "executed"
        request.executed_at = utc_now()
        request.updated_at = utc_now()
        saved = await self.deletion_repo.save(request)
        self.db.add(
            AuditEvent(
                tenant_id=request.tenant_id,
                workspace_id=None,
                event_type="identity.account.closed",
                resource_type="user",
                resource_id=request.user_id,
                operation="execute",
                subject_user_id=request.user_id,
                outcome="succeeded",
                scope="tenant",
                payload_json={"request_id": request.id},
            )
        )
        await self.db.commit()
        return saved

    async def execute_due_account_deletions(self, limit: int = 50) -> int:
        """Close every account whose pause has elapsed. Returns how many."""
        due = await self.deletion_repo.list_due(utc_now(), limit=limit)
        for request in due:
            await self.execute_account_deletion(request)
        return len(due)

    async def _log_deletion_audit(
        self,
        ctx: RequestContext,
        request: AccountDeletionRequest,
        *,
        operation: str,
    ) -> None:
        self.db.add(
            AuditEvent(
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                event_type="identity.account.closure_requested",
                resource_type="account_deletion_request",
                resource_id=request.id,
                operation=operation,
                actor_user_id=ctx.user_id,
                subject_user_id=request.user_id,
                outcome="succeeded",
                scope="tenant",
                payload_json={
                    "operation": operation,
                    "execute_after": request.execute_after.isoformat(),
                },
            )
        )
        await self.db.commit()

    # ------------------------------------------------------------------
    # Mail-backed flows: reset, verification, invitations
    # ------------------------------------------------------------------

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def mail_is_available(self) -> bool:
        """Whether the instance can send its own mail at all."""
        return self.mail_port is not None

    async def sign_up_founds_organization(self) -> bool:
        """Whether a sign-up without an invitation would found an organization."""
        from app.settings.settings import settings

        if not settings.single_organization:
            return True
        return await self.tenant_repo.get_oldest() is None

    async def _send_mail(self, *, to: str, subject: str, body: str, kind: str) -> None:
        if self.mail_port is None:
            raise ValidationError("This deployment cannot send mail")
        await self.mail_port.send(
            MailMessage(to=to, subject=subject, body=body, kind=kind)
        )

    async def _issue_identity_token(self, user_id: str, purpose: str, ttl_minutes: int) -> str:
        """Mint a single-use link secret, retiring any earlier one."""
        await self.token_repo.supersede_pending(user_id, purpose)
        raw = secrets.token_urlsafe(32)
        await self.token_repo.save(
            IdentityToken(
                user_id=user_id,
                purpose=purpose,
                token_hash=self._hash_token(raw),
                expires_at=utc_now() + timedelta(minutes=ttl_minutes),
            )
        )
        return raw

    async def _consume_identity_token(self, token: str, purpose: str) -> User:
        """Spend a link secret and return whose it was."""
        record = await self.token_repo.get_by_hash(self._hash_token(token))
        if record is None or record.purpose != purpose or record.status != "pending":
            raise UnauthorizedError("That link is not valid")
        expires_at = record.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= utc_now():
            raise UnauthorizedError("That link has expired")

        user = await self.user_repo.get_by_id(record.user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("That link is not valid")

        record.status = "used"
        record.used_at = utc_now()
        await self.token_repo.save(record)
        return user

    async def request_password_reset(self, email: str, link_base: str) -> None:
        """Mail a reset link, if that address belongs to an active account.

        Returns nothing either way. Telling the caller whether the address is
        registered turns this endpoint into a way to enumerate accounts, and a
        reset form is exactly where someone would try.
        """
        if self.mail_port is None:
            raise ValidationError("This deployment cannot send mail")

        # Counted per address whether or not it has an account, so the limit
        # stops a mailbox being flooded without revealing which addresses
        # exist.
        await self.sign_in_throttle.ensure_allowed(PASSWORD_RESET_MAIL, email)
        await self.sign_in_throttle.record_failure(PASSWORD_RESET_MAIL, email)

        user = await self.user_repo.get_by_email(email)
        if user is None or not user.is_active:
            return

        token = await self._issue_identity_token(user.id, "password_reset", PASSWORD_RESET_MINUTES)
        link = f"{link_base.rstrip('/')}/reset-password?token={token}"
        try:
            await self._send_mail(
                to=user.email,
                subject="Reset your SOIT password",
                body=(
                    "Someone asked to reset the password for this SOIT account.\n\n"
                    f"{link}\n\n"
                    f"The link works once and expires in {PASSWORD_RESET_MINUTES} minutes. "
                    "If this was not you, nothing has changed and you can ignore it."
                ),
                kind="password_reset",
            )
        except Exception:
            # Recorded, not raised: the caller must not learn from a failure
            # that the address exists.
            logger.exception("Failed to send a password reset mail")

    async def complete_password_reset(self, token: str, new_password: str) -> User:
        """Set a new password from a reset link, and end every open session.

        Sessions end because a reset is what someone does when they think the
        account is compromised; leaving the intruder's session alive would make
        the reset pointless.
        """
        user = await self._consume_identity_token(token, "password_reset")
        user.password_hash = await hash_password_async(new_password)
        user.updated_at = utc_now()
        await self.user_repo.update(user)
        for session in await self.session_repo.list_by_user(user.id):
            await self._end_session(session, revoked_by="password_reset")
        return user

    async def request_email_verification(self, ctx: RequestContext, link_base: str) -> None:
        """Mail the caller a link proving they control their address."""
        user = await self.user_repo.get_by_id(ctx.user_id)
        if user is None:
            raise NotFoundError("User not found")
        token = await self._issue_identity_token(
            user.id, "email_verification", EMAIL_VERIFICATION_MINUTES
        )
        link = f"{link_base.rstrip('/')}/verify-email?token={token}"
        await self._send_mail(
            to=user.email,
            subject="Confirm your SOIT email address",
            body=(
                "Confirm this address so SOIT can reach you about your account.\n\n"
                f"{link}\n\n"
                "The link works once."
            ),
            kind="email_verification",
        )

    async def confirm_email_verification(self, token: str) -> User:
        """Mark an address confirmed."""
        user = await self._consume_identity_token(token, "email_verification")
        profile = dict(user.profile_json or {})
        profile["email_verified_at"] = utc_now().isoformat()
        user.profile_json = profile
        user.updated_at = utc_now()
        return await self.user_repo.update(user)

    async def invite_member(
        self,
        ctx: RequestContext,
        workspace_id: str,
        email: str,
        role: str,
        link_base: str,
    ) -> WorkspaceInvitation:
        """Offer membership to an address, whether or not it has an account."""
        if role not in WORKSPACE_ROLES:
            raise ValidationError("Invalid workspace role")
        if self.mail_port is None:
            raise ValidationError("This deployment cannot send mail")

        normalized = (email or "").strip().lower()
        if not normalized:
            raise ValidationError("An email address is required")

        existing = await self.invitation_repo.get_pending_for_email(workspace_id, normalized)
        if existing is not None:
            # Re-inviting resends rather than stacking pending offers, so a
            # second click does not leave two live links.
            invitation = existing
            raw = secrets.token_urlsafe(32)
            invitation.token_hash = self._hash_token(raw)
            invitation.role = role
            invitation.expires_at = utc_now() + timedelta(days=INVITATION_DAYS)
            invitation.updated_at = utc_now()
            await self.invitation_repo.save(invitation)
        else:
            raw = secrets.token_urlsafe(32)
            invitation = await self.invitation_repo.save(
                WorkspaceInvitation(
                    tenant_id=ctx.tenant_id,
                    workspace_id=workspace_id,
                    email=normalized,
                    role=role,
                    token_hash=self._hash_token(raw),
                    invited_by=ctx.user_id,
                    expires_at=utc_now() + timedelta(days=INVITATION_DAYS),
                )
            )

        link = f"{link_base.rstrip('/')}/accept-invitation?token={raw}"
        await self._send_mail(
            to=normalized,
            subject="You have been invited to a SOIT workspace",
            body=(
                "You have been invited to join a workspace in SOIT.\n\n"
                f"{link}\n\n"
                f"The invitation expires in {INVITATION_DAYS} days."
            ),
            kind="invitation",
        )
        return invitation

    async def list_invitations(self, workspace_id: str) -> list[WorkspaceInvitation]:
        """Pending offers for a workspace."""
        return await self.invitation_repo.list_for_workspace(workspace_id)

    async def revoke_invitation(self, ctx: RequestContext, invitation_id: str) -> WorkspaceInvitation:
        """Withdraw an offer before it is accepted."""
        invitation = await self.invitation_repo.get_by_id(invitation_id)
        if invitation is None or invitation.workspace_id != ctx.workspace_id:
            raise NotFoundError("Invitation not found")
        if invitation.status != "pending":
            return invitation
        invitation.status = "revoked"
        invitation.revoked_at = utc_now()
        invitation.updated_at = utc_now()
        # The link stops working immediately, not when it expires.
        invitation.token_hash = f"revoked:{invitation.id}:{secrets.token_hex(8)}"
        return await self.invitation_repo.save(invitation)

    async def _redeemable_invitation(self, token: str) -> WorkspaceInvitation:
        """The pending, unexpired invitation a raw token stands for.

        An unusable link is a bad request, not a failed authentication: the
        caller's own session is fine, and answering 401 would tell the console
        to sign them out.
        """
        invitation = await self.invitation_repo.get_by_hash(self._hash_token(token))
        if invitation is None or invitation.status != "pending":
            raise ValidationError("That invitation is not valid")
        expires_at = invitation.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= utc_now():
            raise ValidationError("That invitation has expired")
        return invitation

    async def accept_invitation(self, token: str, user_id: str) -> WorkspaceInvitation:
        """Redeem an invitation for an existing account."""
        invitation = await self._redeemable_invitation(token)

        user = await self.user_repo.get_by_id(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("That invitation is not valid")
        if (user.email or "").strip().lower() != invitation.email:
            # The offer was addressed to one person. Redeeming it as another
            # would let a forwarded link move membership to whoever opened it.
            raise ForbiddenError("This invitation was sent to a different address")

        ctx = RequestContext(
            tenant_id=invitation.tenant_id,
            workspace_id=invitation.workspace_id,
            user_id=user_id,
        )
        if await self.tenant_membership_repo.get(invitation.tenant_id, user_id) is None:
            await self.tenant_membership_repo.create(
                TenantMembership(
                    tenant_id=invitation.tenant_id,
                    user_id=user_id,
                    role=TENANT_ROLE_MEMBER,
                )
            )
        membership_repo = self.workspace_membership_repo_factory(ctx)
        if await membership_repo.get(invitation.workspace_id, user_id) is None:
            await membership_repo.create(
                WorkspaceMembership(
                    workspace_id=invitation.workspace_id,
                    user_id=user_id,
                    role=invitation.role,
                )
            )

        invitation.status = "accepted"
        invitation.accepted_at = utc_now()
        invitation.accepted_user_id = user_id
        invitation.updated_at = utc_now()
        invitation.token_hash = f"accepted:{invitation.id}:{secrets.token_hex(8)}"
        return await self.invitation_repo.save(invitation)

    # ------------------------------------------------------------------
    # Second factor
    # ------------------------------------------------------------------

    @staticmethod
    def _app_secret() -> str:
        from app.settings.settings import settings

        return settings.secret_key

    async def get_mfa(self, user_id: str) -> UserMfa | None:
        """Return the user's enrolment, pending or active."""
        return await self.mfa_repo.get_by_user(user_id)

    async def mfa_is_active(self, user_id: str) -> bool:
        """Whether this user has a confirmed second factor."""
        enrolment = await self.mfa_repo.get_by_user(user_id)
        return enrolment is not None and enrolment.status == "active"

    async def start_mfa_enrolment(
        self,
        ctx: RequestContext,
        issuer: str = "SOIT",
    ) -> tuple[str, str]:
        """Begin enrolment and return (secret, provisioning URI).

        Restarting replaces a pending enrolment: a half-finished scan is not
        worth protecting, and refusing would strand someone holding a secret
        their authenticator never received. An active enrolment is never
        replaced -- turning the second factor off is a separate, deliberate act.
        """
        existing = await self.mfa_repo.get_by_user(ctx.user_id)
        if existing is not None and existing.status == "active":
            raise ValidationError("Two-factor authentication is already enabled")

        secret = totp.generate_secret()
        sealed = sealing.seal(secret, secret_key=self._app_secret())
        if existing is not None:
            existing.secret_sealed = sealed
            existing.status = "pending"
            existing.recovery_hashes_json = []
            existing.updated_at = utc_now()
            await self.mfa_repo.save(existing)
        else:
            await self.mfa_repo.save(
                UserMfa(user_id=ctx.user_id, secret_sealed=sealed, status="pending")
            )

        user = await self.user_repo.get_by_id(ctx.user_id)
        account = user.email if user else ctx.user_id
        return secret, totp.provisioning_uri(secret, account=account, issuer=issuer)

    async def confirm_mfa_enrolment(self, ctx: RequestContext, code: str) -> list[str]:
        """Activate enrolment once a code proves the authenticator holds it.

        Activating at setup instead would let a mistyped scan lock someone out
        of their own account. Returns the recovery codes, shown once and stored
        only as hashes.
        """
        enrolment = await self.mfa_repo.get_by_user(ctx.user_id)
        if enrolment is None:
            raise NotFoundError("No enrolment in progress")
        if enrolment.status == "active":
            raise ValidationError("Two-factor authentication is already enabled")

        secret = sealing.unseal(enrolment.secret_sealed, secret_key=self._app_secret())
        if not totp.verify_code(secret, code, int(utc_now().timestamp())):
            raise UnauthorizedError("That code is not valid")

        codes = totp.generate_recovery_codes()
        enrolment.status = "active"
        enrolment.confirmed_at = utc_now()
        enrolment.recovery_hashes_json = [
            totp.hash_recovery_code(item) for item in codes
        ]
        enrolment.updated_at = utc_now()
        await self.mfa_repo.save(enrolment)
        await self._log_mfa_audit(ctx, operation="enable")
        return codes

    async def disable_mfa(self, ctx: RequestContext, password: str) -> None:
        """Turn the second factor off, after proving the password.

        An unlocked laptop is exactly the situation a second factor exists for,
        so a live session alone must not be enough to drop it.
        """
        user = await self.user_repo.get_by_id(ctx.user_id)
        if user is None or not await verify_password_async(password, user.password_hash):
            raise UnauthorizedError("Password is incorrect")
        enrolment = await self.mfa_repo.get_by_user(ctx.user_id)
        if enrolment is None:
            return
        await self.mfa_repo.delete(enrolment)
        await self._log_mfa_audit(ctx, operation="disable")

    async def regenerate_recovery_codes(self, ctx: RequestContext, code: str) -> list[str]:
        """Replace the recovery codes, proving possession of the authenticator."""
        enrolment = await self.mfa_repo.get_by_user(ctx.user_id)
        if enrolment is None or enrolment.status != "active":
            raise NotFoundError("Two-factor authentication is not enabled")
        secret = sealing.unseal(enrolment.secret_sealed, secret_key=self._app_secret())
        if not totp.verify_code(secret, code, int(utc_now().timestamp())):
            raise UnauthorizedError("That code is not valid")

        codes = totp.generate_recovery_codes()
        enrolment.recovery_hashes_json = [
            totp.hash_recovery_code(item) for item in codes
        ]
        enrolment.updated_at = utc_now()
        await self.mfa_repo.save(enrolment)
        await self._log_mfa_audit(ctx, operation="recovery_codes_regenerated")
        return codes

    async def _verify_second_factor(self, user_id: str, code: str) -> bool:
        """Accept an authenticator code, or spend a recovery code."""
        enrolment = await self.mfa_repo.get_by_user(user_id)
        if enrolment is None or enrolment.status != "active":
            return False

        secret = sealing.unseal(enrolment.secret_sealed, secret_key=self._app_secret())
        now = utc_now()
        step = totp.matching_step(secret, code, int(now.timestamp()))
        if step is not None:
            # A code is good once: one seen over a shoulder or a recorded
            # request cannot sign in again within its validity window.
            if enrolment.last_used_at is not None and step <= totp.step_at(enrolment.last_used_at):
                return False
            enrolment.last_used_at = totp.step_start(step)
            await self.mfa_repo.save(enrolment)
            return True

        # Recovery codes are single use: matching one strikes it off, so a
        # printed sheet is worth as many sign-ins as it has lines left.
        candidate = totp.hash_recovery_code(code)
        remaining = list(enrolment.recovery_hashes_json or [])
        if candidate in remaining:
            remaining.remove(candidate)
            enrolment.recovery_hashes_json = remaining
            enrolment.last_used_at = utc_now()
            enrolment.updated_at = utc_now()
            await self.mfa_repo.save(enrolment)
            return True
        return False

    async def _log_mfa_audit(self, ctx: RequestContext, *, operation: str) -> None:
        self.db.add(
            AuditEvent(
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                event_type="identity.mfa.changed",
                resource_type="user_mfa",
                resource_id=ctx.user_id,
                operation=operation,
                actor_user_id=ctx.user_id,
                subject_user_id=ctx.user_id,
                outcome="succeeded",
                scope="tenant",
                payload_json={"operation": operation},
            )
        )
        await self.db.commit()

    def _issue_mfa_challenge(self, user_id: str, tenant_id: str) -> str:
        """Mint the short-lived token that stands between password and session.

        It is a JWT so nothing has to be stored for it, and it carries a claim
        marking it as a challenge: an access token and a challenge token must
        never be interchangeable, or the second factor would be optional for
        anyone who noticed.
        """
        return self.jwt_manager.create_access_token(
            user_id=user_id,
            tenant_id=tenant_id,
            expires_delta=timedelta(minutes=MFA_CHALLENGE_MINUTES),
            purpose=MFA_CHALLENGE_PURPOSE,
        )

    async def complete_mfa_login(
        self,
        challenge_token: str,
        code: str,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[User, str, str, str]:
        """Finish a sign-in that stopped at the second factor.

        Returns:
            Tuple of (User, access_token, workspace_id, refresh_token).
        """
        payload = self.jwt_manager.decode_token(challenge_token)
        if payload.get("purpose") != MFA_CHALLENGE_PURPOSE:
            raise UnauthorizedError("That token cannot complete a sign-in")

        user_id = str(payload.get("sub") or "")
        tenant_id = str(payload.get("tenant_id") or "")
        if not user_id or not tenant_id:
            raise UnauthorizedError("Challenge is missing required claims")

        # Counted per user, not per challenge: signing in again for a fresh
        # challenge must not reset the guesses at a six-digit code.
        await self.sign_in_throttle.ensure_allowed(SIGN_IN_SECOND_FACTOR, user_id)
        user = await self.user_repo.get_by_id(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User account is inactive")
        if not await self._verify_second_factor(user_id, code):
            await self.sign_in_throttle.record_failure(SIGN_IN_SECOND_FACTOR, user_id)
            raise UnauthorizedError("That code is not valid")
        await self.sign_in_throttle.reset(SIGN_IN_SECOND_FACTOR, user_id)

        membership = next(
            (
                item
                for item in await self.tenant_membership_repo.get_by_user(user_id)
                if item.tenant_id == tenant_id
            ),
            None,
        )
        if membership is None:
            raise UnauthorizedError("User has no tenant membership")

        workspace_id, workspace_role = await self._ensure_workspace_membership(
            tenant_id=tenant_id,
            user_id=user_id,
            tenant_role=membership.role,
        )
        session, refresh_token = await self._issue_session(
            user_id=user_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        access_token = self.jwt_manager.create_access_token(
            user_id=user_id,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            tenant_role=membership.role,
            workspace_role=workspace_role,
            session_id=session.id,
        )
        return user, access_token, workspace_id, refresh_token

    # ------------------------------------------------------------------
    # Personal shortcuts: kept filters and pinned objects
    # ------------------------------------------------------------------

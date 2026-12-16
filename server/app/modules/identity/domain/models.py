""" models

Identity domain DB models (users/tenants/workspaces/memberships).
"""

from datetime import datetime

from sqlalchemy import PrimaryKeyConstraint
from sqlmodel import JSON, Column, Field, Index, SQLModel, UniqueConstraint
from sqlmodel.sql.sqltypes import UTCDateTime

from app.kernel.commons.ids import generate_ulid
from app.kernel.commons.time import utc_now


def generate_user_id() -> str:
    """Generate user ID."""
    return f"u_{generate_ulid()}"


def generate_tenant_id() -> str:
    """Generate tenant ID."""
    return f"t_{generate_ulid()}"


def generate_workspace_id() -> str:
    """Generate workspace ID."""
    return f"w_{generate_ulid()}"


def generate_resource_grant_id() -> str:
    """Generate resource grant ID."""
    return f"rg_{generate_ulid()}"


def generate_user_session_id() -> str:
    """Generate user session ID."""
    return f"ses_{generate_ulid()}"


def generate_identity_token_id() -> str:
    """Generate identity token ID."""
    return f"itk_{generate_ulid()}"


def generate_invitation_id() -> str:
    """Generate workspace invitation ID."""
    return f"inv_{generate_ulid()}"


def generate_deletion_request_id() -> str:
    """Generate account deletion request ID."""
    return f"adr_{generate_ulid()}"


def generate_user_mfa_id() -> str:
    """Generate MFA enrolment ID."""
    return f"mfa_{generate_ulid()}"


def generate_saved_view_id() -> str:
    """Generate saved view ID."""
    return f"sv_{generate_ulid()}"


def generate_pin_id() -> str:
    """Generate pinned object ID."""
    return f"pin_{generate_ulid()}"


class User(SQLModel, table=True):
    """User model - global user account."""

    __tablename__ = "users"

    id: str = Field(primary_key=True, default_factory=generate_user_id)
    """User ID."""

    email: str = Field(unique=True, index=True)
    """User email (unique)."""

    password_hash: str = Field()
    """Hashed password."""

    name: str | None = Field(default=None)
    """User display name."""

    profile_json: dict = Field(default_factory=dict, sa_column=Column(JSON))
    """User profile metadata (avatar, phone, company, etc.)."""

    is_active: bool = Field(default=True)
    """Whether user account is active."""

    created_at: datetime = Field(default_factory=utc_now)
    """Creation timestamp."""

    updated_at: datetime = Field(default_factory=utc_now)
    """Last update timestamp."""


class Tenant(SQLModel, table=True):
    """Tenant model - organization/company."""

    __tablename__ = "tenants"

    id: str = Field(primary_key=True, default_factory=generate_tenant_id)
    """Tenant ID."""

    name: str = Field()
    """Tenant name."""

    egress_allowlist: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    """Tenant-level egress allowlist."""

    egress_blocklist: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    """Tenant-level egress blocklist."""

    llm_rate_limit_per_minute: int | None = Field(default=None)
    """Tenant-level LLM rate limit (requests per minute)."""

    tool_rate_limit_per_minute: int | None = Field(default=None)
    """Tenant-level tool rate limit (requests per minute)."""

    llm_daily_quota: int | None = Field(default=None)
    """Tenant-level LLM daily request quota."""

    tool_daily_quota: int | None = Field(default=None)
    """Tenant-level tool daily request quota."""

    created_at: datetime = Field(default_factory=utc_now)
    """Creation timestamp."""

    updated_at: datetime = Field(default_factory=utc_now)
    """Last update timestamp."""


DEFAULT_UNPRICED_CALL_POLICY = "refuse_when_budgeted"
"""What a call with no price does in a workspace that has not chosen: a hard-stop
budget would otherwise be passed by every call it cannot count."""


class Workspace(SQLModel, table=True):
    """Workspace model - workspace within a tenant."""

    __tablename__ = "workspaces"

    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_workspace_tenant_name"),
        Index("idx_workspace_tenant_created", "tenant_id", "created_at"),
    )

    id: str = Field(primary_key=True, default_factory=generate_workspace_id)
    """Workspace ID."""

    tenant_id: str = Field(index=True)
    """Tenant ID (FK to tenants.id)."""

    name: str = Field()
    """Workspace name."""

    description: str | None = Field(default=None)
    """Workspace description."""

    metadata_json: dict = Field(default_factory=dict, sa_column=Column(JSON))
    """Workspace metadata (team settings, permissions, etc.)."""

    egress_allowlist: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    """Workspace-level egress allowlist."""

    egress_blocklist: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    """Workspace-level egress blocklist."""

    llm_rate_limit_per_minute: int | None = Field(default=None)
    """Workspace-level LLM rate limit (requests per minute)."""

    tool_rate_limit_per_minute: int | None = Field(default=None)
    """Workspace-level tool rate limit (requests per minute)."""

    llm_daily_quota: int | None = Field(default=None)
    """Workspace-level LLM daily request quota."""

    tool_daily_quota: int | None = Field(default=None)
    """Workspace-level tool daily request quota."""

    require_mfa: bool = Field(default=False)
    """Members without a confirmed second factor cannot reach this workspace.

    Enforced at access resolution rather than at sign-in: the requirement
    belongs to one workspace, and a person may hold others that do not ask for
    it. Turning it on locks out members who have not enrolled yet, which is the
    intent -- they enrol and come back.
    """

    content_capture: str = Field(default="full")
    """What runs record of content: ``full`` or ``metadata_only``.

    ``metadata_only`` replaces run and step summaries, previews and error
    text with a length and hash; statuses, codes, tokens and costs remain.
    """

    pii_action_inbound: str | None = Field(default=None, nullable=True)
    """What the built-in content safety rules do with personal data entering
    the runtime here: ``observe``, ``redact`` or ``block``. None follows the
    deployment's ``CONTENT_SAFETY_PII_ACTION``."""

    pii_action_outbound: str | None = Field(default=None, nullable=True)
    """The same for personal data leaving the runtime, in model answers and
    tool arguments."""

    unpriced_call_policy: str | None = Field(default=None, nullable=True)
    """What a model or tool call with no price configured does here: ``allow``,
    ``refuse_when_budgeted`` while a hard-stop budget applies (None, the
    default), or ``refuse``. An unpriced call counts against no budget."""

    forbid_self_approval: bool | None = Field(default=None, nullable=True)
    """When true, whoever opened an approval request cannot approve it; they
    may still reject or cancel it. None or false allows it."""

    created_at: datetime = Field(default_factory=utc_now)
    """Creation timestamp."""

    updated_at: datetime = Field(default_factory=utc_now)
    """Last update timestamp."""


class TenantMembership(SQLModel, table=True):
    """Tenant membership - user's role in a tenant."""

    __tablename__ = "tenant_memberships"

    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "user_id", name="uq_tenant_membership"),
    )

    tenant_id: str = Field(primary_key=True)
    """Tenant ID."""

    user_id: str = Field(primary_key=True)
    """User ID."""

    role: str = Field()
    """Role (Owner/Admin/Member)."""

    created_at: datetime = Field(default_factory=utc_now)
    """Creation timestamp."""


class WorkspaceMembership(SQLModel, table=True):
    """Workspace membership - user's role in a workspace."""

    __tablename__ = "workspace_memberships"

    __table_args__ = (
        PrimaryKeyConstraint(
            "tenant_id",
            "workspace_id",
            "user_id",
            name="uq_workspace_membership",
        ),
    )

    tenant_id: str = Field(primary_key=True)
    """Tenant ID."""

    workspace_id: str = Field(primary_key=True)
    """Workspace ID."""

    user_id: str = Field(primary_key=True)
    """User ID."""

    role: str = Field()
    """Role (Owner/Admin/Dev/Viewer)."""

    created_at: datetime = Field(default_factory=utc_now)
    """Creation timestamp."""


class ApiKey(SQLModel, table=True):
    """API key for programmatic access."""

    __tablename__ = "api_keys"

    id: str = Field(primary_key=True, default_factory=generate_ulid)
    """API key ID."""

    tenant_id: str = Field(index=True)
    """Tenant ID."""

    workspace_id: str = Field(index=True)
    """Workspace ID."""

    user_id: str = Field(index=True)
    """User ID."""

    name: str = Field()
    """Display name."""

    key_prefix: str = Field(index=True)
    """Key prefix for display."""

    key_hash: str = Field(unique=True, index=True)
    """Hash of the full API key."""

    status: str = Field(default="active")
    """Status: active, revoked."""

    scopes_json: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    """Granted scopes; a ceiling on what this key may do."""

    expires_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True, index=True),
    )
    """Expiry; requests presenting the key after this moment are rejected."""

    rate_limit_per_minute: int | None = Field(default=None, nullable=True)
    """Model and tool calls per minute through this key; None leaves only the member's own limit."""

    daily_request_quota: int | None = Field(default=None, nullable=True)
    """Model and tool calls through this key in any 24 hours."""

    daily_token_quota: int | None = Field(default=None, nullable=True)
    """Model tokens this key may consume per UTC day."""

    ip_allowlist_json: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    """Addresses or CIDR ranges the key is accepted from; None accepts any."""

    allowed_models_json: list[str] | None = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    """Model refs the key may call; None allows every model of the workspace."""

    allowed_tools_json: list[str] | None = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    """Tool refs the key may invoke; None allows every tool of the workspace."""

    allowed_secrets_json: list[str] | None = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    """Secret ids the key may name in tool arguments it sends; None allows none.

    Granted by a workspace owner or admin: a reference picks the credential a
    tool receives, and through the tool where it is sent."""

    principal_id: str | None = Field(default=None, nullable=True, index=True)
    """Service principal the key authenticates as; None means the issuing user."""

    content_capture: str | None = Field(default=None, nullable=True)
    """``metadata_only`` keeps this key's calls out of run text even where the
    workspace keeps content; None follows the workspace. It cannot loosen a
    workspace that is already metadata_only."""

    last_used_at: datetime | None = Field(default=None)
    """Last used timestamp."""

    revoked_at: datetime | None = Field(default=None)
    """Revoked timestamp."""

    created_at: datetime = Field(default_factory=utc_now)
    """Creation timestamp."""

    updated_at: datetime = Field(default_factory=utc_now)
    """Last update timestamp."""
class ServicePrincipal(SQLModel, table=True):
    """A non-human caller of one workspace, such as a pipeline or a partner system.

    Keys issued to it authenticate as the principal, so runs, costs and audit
    are attributed to it rather than to the person who set it up. It acts with
    its own workspace role, never above the role its human owner holds: when
    the owner leaves the workspace or is demoted, the principal loses the
    same.
    """

    __tablename__ = "service_principals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "workspace_id",
            "name",
            name="uq_service_principals_scope_name",
        ),
    )

    id: str = Field(primary_key=True, default_factory=lambda: f"sp_{generate_ulid()}")
    """Service principal ID; the user_id its calls are attributed to."""

    tenant_id: str = Field(index=True)
    """Tenant ID."""

    workspace_id: str = Field(index=True)
    """Workspace ID."""

    name: str
    """Display name."""

    description: str | None = Field(default=None, nullable=True)
    """What the principal is for."""

    owner_user_id: str = Field(index=True)
    """The member accountable for it; its role caps the principal's."""

    workspace_role: str = Field(default="Dev")
    """Role it acts with: Viewer, Dev or Admin."""

    status: str = Field(default="active")
    """active or disabled; a disabled principal's keys are refused."""

    created_by: str
    """Member who created it."""

    created_at: datetime = Field(
        default_factory=utc_now, sa_column=Column(UTCDateTime(), nullable=False)
    )
    """Creation timestamp."""

    updated_at: datetime = Field(
        default_factory=utc_now, sa_column=Column(UTCDateTime(), nullable=False)
    )
    """Last update timestamp."""

class ResourceGrant(SQLModel, table=True):
    """Resource-level grant for a user."""

    __tablename__ = "resource_grants"

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "workspace_id",
            "resource_type",
            "resource_id",
            "user_id",
            name="uq_resource_grant_scope",
        ),
        Index(
            "idx_resource_grant_resource",
            "tenant_id",
            "workspace_id",
            "resource_type",
            "resource_id",
        ),
        Index(
            "idx_resource_grant_user",
            "tenant_id",
            "workspace_id",
            "user_id",
        ),
    )

    id: str = Field(primary_key=True, default_factory=generate_resource_grant_id)
    """Grant ID."""

    tenant_id: str = Field(index=True)
    """Tenant ID."""

    workspace_id: str = Field(index=True)
    """Workspace ID."""

    resource_type: str = Field(index=True)
    """Resource type."""

    resource_id: str = Field(index=True)
    """Resource ID."""

    user_id: str = Field(index=True)
    """User ID."""

    actions: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    """Allowed actions."""

    created_by: str | None = Field(default=None)
    """User ID that created the grant."""

    created_at: datetime = Field(default_factory=utc_now)
    """Creation timestamp."""

    updated_at: datetime = Field(default_factory=utc_now)
    """Last update timestamp."""


class UserSession(SQLModel, table=True):
    """One sign-in, and the refresh credential that keeps it alive.

    A session is what a person can see and end. The access token names it, so
    ending the session ends the access it granted rather than waiting for a
    token nobody can find to expire.

    Only the hash of the refresh token is stored: the credential itself is
    handed to the client once and never again, the same rule API keys follow.
    """

    __tablename__ = "user_sessions"
    __table_args__ = (
        Index("ix_user_sessions_user_status", "user_id", "status"),
        Index("ix_user_sessions_expiry", "status", "expires_at"),
    )

    id: str = Field(primary_key=True, default_factory=generate_user_session_id)
    tenant_id: str = Field(index=True)
    user_id: str = Field(index=True)
    workspace_id: str | None = Field(default=None, nullable=True, index=True)
    """Workspace the session signed in to; a switch does not start a new one."""

    refresh_token_hash: str = Field(unique=True, index=True)
    """SHA-256 of the current refresh token. Rotated on every refresh."""

    status: str = Field(default="active", index=True)
    """active, revoked or expired."""

    user_agent: str | None = Field(default=None, nullable=True, max_length=512)
    ip_address: str | None = Field(default=None, nullable=True, max_length=64)

    created_at: datetime = Field(default_factory=utc_now)
    last_seen_at: datetime = Field(
        default_factory=utc_now,
        sa_column=Column(UTCDateTime(), nullable=False, index=True),
    )
    """Updated on refresh, which is the only moment the server hears from it."""

    expires_at: datetime = Field(
        sa_column=Column(UTCDateTime(), nullable=False, index=True),
    )
    revoked_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True),
    )
    revoked_by: str | None = Field(default=None, nullable=True)
    """Who ended it: the user themselves, or an admin."""


class SavedView(SQLModel, table=True):
    """A filter someone kept, so they do not rebuild it every morning.

    The query is stored as the console's own query string rather than parsed
    into columns: the filters a screen offers change with the screen, and a
    schema here would have to be migrated every time one did.
    """

    __tablename__ = "saved_views"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "user_id",
            "surface",
            "name",
            name="uq_saved_view_name",
        ),
        Index("ix_saved_views_owner", "workspace_id", "user_id", "surface"),
    )

    id: str = Field(primary_key=True, default_factory=generate_saved_view_id)
    tenant_id: str = Field(index=True)
    workspace_id: str = Field(index=True)
    user_id: str = Field(index=True)

    surface: str = Field(index=True, max_length=64)
    """Which screen the view belongs to, e.g. "runs" or "traces"."""

    name: str = Field(max_length=128)
    query: str = Field(max_length=2048)
    """The screen's own query string, without a leading question mark."""

    is_default: bool = Field(default=False)
    """Applied when the screen opens with no query of its own."""

    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class PinnedObject(SQLModel, table=True):
    """Something a person put within reach of every screen.

    Only the reference is kept. The name and state are read live, so a pin
    cannot go stale into a label that describes what an object used to be.
    """

    __tablename__ = "pinned_objects"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "user_id",
            "object_type",
            "object_id",
            name="uq_pinned_object",
        ),
        Index("ix_pinned_objects_owner", "workspace_id", "user_id"),
    )

    id: str = Field(primary_key=True, default_factory=generate_pin_id)
    tenant_id: str = Field(index=True)
    workspace_id: str = Field(index=True)
    user_id: str = Field(index=True)

    object_type: str = Field(index=True, max_length=64)
    object_id: str = Field(index=True, max_length=128)
    label: str | None = Field(default=None, nullable=True, max_length=256)
    """A name captured when pinning, shown only until the object is read."""

    created_at: datetime = Field(default_factory=utc_now)


class UserMfa(SQLModel, table=True):
    """One person's second factor.

    The shared secret is sealed before it is stored: a database dump alone must
    not hand someone the ability to mint codes. Recovery codes are kept as
    hashes and struck off as they are used, so a printed sheet is worth exactly
    as many sign-ins as it has unused lines.

    Enrolment starts pending. It only becomes active once a code proves the
    authenticator actually holds the secret -- activating on setup would let
    someone lock themselves out of their own account with a mistyped scan.
    """

    __tablename__ = "user_mfa"
    # One row per user, so the unique constraint is also the lookup index;
    # a composite on (user_id, status) would only duplicate it.
    __table_args__ = (UniqueConstraint("user_id", name="uq_user_mfa_user"),)

    id: str = Field(primary_key=True, default_factory=generate_user_mfa_id)
    user_id: str = Field(index=True)

    secret_sealed: str = Field(max_length=512)
    """The TOTP secret, sealed with a key derived from the app secret."""

    status: str = Field(default="pending", index=True)
    """pending until a code confirms the enrolment, then active."""

    recovery_hashes_json: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    """SHA-256 of each unused recovery code. Removed on use."""

    confirmed_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True),
    )
    last_used_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True),
    )
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class AccountDeletionRequest(SQLModel, table=True):
    """A person asking for their account to be closed, and the pause before it is.

    The pause is the point: a closure asked for in anger or by someone who got
    hold of a live session can be undone until it is due. Nothing is deleted
    while a request is pending.

    Closing an account does not erase what it did. Runs, audits and approvals
    carry the user id because they are evidence of who authorised what, and a
    platform that let a departing account rewrite that record would be no use
    as an audit trail. Closure removes access; it does not remove history.
    """

    __tablename__ = "account_deletion_requests"
    __table_args__ = (
        Index("ix_account_deletion_requests_due", "status", "execute_after"),
    )

    id: str = Field(primary_key=True, default_factory=generate_deletion_request_id)
    user_id: str = Field(index=True)
    tenant_id: str = Field(index=True)

    status: str = Field(default="pending", index=True)
    """pending, cancelled or executed."""

    reason: str | None = Field(default=None, nullable=True, max_length=512)

    requested_at: datetime = Field(default_factory=utc_now)
    execute_after: datetime = Field(
        sa_column=Column(UTCDateTime(), nullable=False, index=True),
    )
    """When the pause ends. Until then the request can be withdrawn."""

    cancelled_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True),
    )
    executed_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True),
    )
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class IdentityToken(SQLModel, table=True):
    """A single-use link the instance mailed to someone.

    Password resets and address verification are the same shape: a secret that
    arrives by mail, works once, and expires. One table with a purpose keeps
    the expiry, single-use and hashing rules in one place instead of copied per
    flow, where one copy eventually forgets one of them.

    Only the hash is stored. A database dump must not yield a working reset
    link, and the person who requested it already has the real one.
    """

    __tablename__ = "identity_tokens"
    __table_args__ = (
        Index("ix_identity_tokens_user_purpose", "user_id", "purpose", "status"),
    )

    id: str = Field(primary_key=True, default_factory=generate_identity_token_id)
    user_id: str = Field(index=True)
    purpose: str = Field(index=True, max_length=32)
    """password_reset or email_verification."""

    token_hash: str = Field(unique=True, index=True)
    status: str = Field(default="pending", index=True)
    """pending, used or superseded."""

    expires_at: datetime = Field(
        sa_column=Column(UTCDateTime(), nullable=False, index=True),
    )
    used_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True),
    )
    created_at: datetime = Field(default_factory=utc_now)


class WorkspaceInvitation(SQLModel, table=True):
    """An offer of membership, addressed to an email rather than a user id.

    Adding someone by user id only works for people who already have an
    account, which is why the console could not invite anyone. An invitation
    names the address, the role and who offered it, and is redeemed by whoever
    proves control of that address by following the link.
    """

    __tablename__ = "workspace_invitations"
    __table_args__ = (
        Index("ix_workspace_invitations_scope", "workspace_id", "status"),
    )

    id: str = Field(primary_key=True, default_factory=generate_invitation_id)
    tenant_id: str = Field(index=True)
    workspace_id: str = Field(index=True)
    email: str = Field(index=True, max_length=320)
    role: str = Field(max_length=32)

    token_hash: str = Field(unique=True, index=True)
    status: str = Field(default="pending", index=True)
    """pending, accepted, revoked or expired."""

    invited_by: str | None = Field(default=None, nullable=True)
    expires_at: datetime = Field(
        sa_column=Column(UTCDateTime(), nullable=False, index=True),
    )
    accepted_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True),
    )
    accepted_user_id: str | None = Field(default=None, nullable=True)
    revoked_at: datetime | None = Field(
        default=None,
        sa_column=Column(UTCDateTime(), nullable=True),
    )
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

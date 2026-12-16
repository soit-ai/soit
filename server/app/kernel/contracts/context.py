""" context

RequestContext and identity/scope primitives.
"""

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from typing import Any, ClassVar

from app.kernel.commons.errors import ValidationError

FUNCTION_REF_PREFIX = "function:"

SYSTEM_PRINCIPAL_KIND = "system"
"""``principal_kind`` of the runtime's own bookkeeping, which holds no role."""

SYSTEM_USER_ID = "system"
"""The actor of bookkeeping no user is behind."""
"""Prefix of the entries in a credential's tool list that name client functions.

A gateway caller declares functions of its own (a shell, a file editor) for
the model to call; the caller runs them, not SOIT. A credential whose tool
list holds any ``function:<name>`` entry may declare only those functions.
"""

MAX_CORRELATION_ID_LENGTH = 128
"""Longest session or end-user id a caller may attach to its calls."""


_CORRELATION_ID = re.compile(r"^[\x21-\x7e]+$")


def correlation_id(value: str | None, *, field: str) -> str | None:
    """A caller-named session or end-user id, or None when none was given.

    Printable ASCII without spaces, at most 128 characters: it is stored and
    shown as given, so it must not be able to carry a second line or a
    payload.
    """
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > MAX_CORRELATION_ID_LENGTH or not _CORRELATION_ID.match(value):
        raise ValidationError(
            f"{field} must be 1 to {MAX_CORRELATION_ID_LENGTH} printable ASCII characters without spaces",
            {"param": field},
        )
    return value


@dataclass(frozen=True)
class RequestContext:
    """Request context containing tenant, workspace, and user information.

    This context is resolved from JWT token/session and request headers/path.
    All workspace-scoped operations must include this context.
    """

    tenant_id: str
    """Tenant ID (required)."""

    workspace_id: str
    """Workspace ID (required for workspace-scoped operations)."""

    user_id: str
    """User ID (required); a service principal's ID when one is calling."""

    request_id: str | None = None
    """Request ID for tracing (optional)."""

    trace_id: str | None = None
    """Trace ID for correlation (optional)."""

    tenant_role: str | None = None
    """User's role in the tenant (Owner/Admin/Member)."""

    workspace_role: str | None = None
    """User's role in workspace (Owner/Admin/Dev/Viewer)."""

    llm_rate_limit_per_minute: int | None = None
    """Optional LLM rate limit (requests per minute)."""

    tool_rate_limit_per_minute: int | None = None
    """Optional tool rate limit (requests per minute)."""

    llm_daily_quota: int | None = None
    """Optional LLM daily request quota."""

    tool_daily_quota: int | None = None
    """Optional tool daily request quota."""

    scopes: frozenset[str] | None = None
    """Ceiling imposed by a programmatic credential.

    None means no credential restriction (an interactive session). A set
    narrows what the caller's role would otherwise allow; it never widens it.
    """

    api_key_id: str | None = None
    """The API key that authenticated the request, when one did.

    Per-key limits, cost attribution and audit use it; the user it belongs to
    stays ``user_id``.
    """

    api_key_rate_limit_per_minute: int | None = None
    """Model and tool calls the authenticating key may make per minute.

    Applies on top of the member's own rate; a key cannot exceed either. Every
    direct tool request counts, a poll or a replay included.
    """

    api_key_daily_request_quota: int | None = None
    """Model and tool calls the authenticating key may make in any 24 hours.

    A tool call counts once, when it starts.
    """

    api_key_daily_token_quota: int | None = None
    """Model tokens the authenticating key may consume per UTC day."""

    api_key_requests_spent: bool = False
    """The key's request limits were spent for the call this context serves.

    Set for the tool a direct tool call runs: the model calls it makes on
    that call's behalf, such as knowledge_query's embedding, do not spend
    the key's per-minute rate or daily requests again. Their tokens count.
    """

    allowed_models: frozenset[str] | None = None
    """Model refs the credential may call; None allows every model."""

    allowed_tools: frozenset[str] | None = None
    """Tool refs the credential may invoke; None allows every tool."""

    allowed_secrets: frozenset[str] | None = None
    """Secret ids the credential may name in tool arguments it sends itself.

    Unlike the lists above, None allows none: a secret reference picks the
    credential a tool receives, so a key may make one only for the secrets a
    workspace owner or admin listed on it.
    """

    principal_kind: str | None = None
    """`service_principal` when a key issued to one authenticated the call;
    `system` for the runtime's own bookkeeping (:meth:`system`)."""

    session_id: str | None = None
    """The caller's own session this call belongs to, when it names one.

    An external agent makes many gateway and MCP calls for one task; each is
    its own run, and the session id the caller attaches to every one is what
    ties them back together. Chosen by the caller, so it groups and
    attributes, and never authorizes.
    """

    end_user_id: str | None = None
    """The person the credential is acting for, as the caller names them.

    Set from the OpenAI ``user`` field, Anthropic ``metadata.user_id`` or the
    ``X-SOIT-End-User`` header, and recorded on every run the call opens. The
    credential remains what is authorized; this attributes its use.
    """

    content_capture: str | None = None
    """What runs record of content: ``full`` or ``metadata_only``.

    Resolved at authentication from the workspace setting and the API key,
    whichever keeps less. None means it was not resolved, and the trace
    writer looks the workspace setting up itself.
    """

    _SET_FIELDS: ClassVar[tuple[str, ...]] = ("scopes", "allowed_models", "allowed_tools", "allowed_secrets")

    def to_json(self) -> dict[str, Any]:
        """The context as JSON, for records that resume work later.

        Set-valued fields have no JSON form; they are stored as sorted lists
        and come back as sets in :meth:`from_json`.
        """
        data = asdict(self)
        for name in self._SET_FIELDS:
            value = getattr(self, name)
            if value is not None:
                data[name] = sorted(value)
        return data

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "RequestContext":
        """Rebuild a context stored with :meth:`to_json`.

        Keys this contract does not know are ignored, so a record written by a
        newer release still resumes on an older worker during a rollout.
        """
        known = {field.name for field in fields(cls)}
        values: dict[str, Any] = {key: value for key, value in data.items() if key in known}
        missing = [name for name in ("tenant_id", "user_id") if not values.get(name)]
        if "workspace_id" not in values:
            missing.append("workspace_id")
        if missing:
            # A record without one cannot say whose work it is; nothing may
            # run, or be decided, as nobody in particular.
            raise ValidationError(
                "The stored request context does not name its tenant and user",
                {"reason": "request_context_missing", "missing": missing},
            )
        for name in cls._SET_FIELDS:
            items = values.get(name)
            if items is not None:
                values[name] = frozenset(str(item) for item in items)
        return cls(**values)

    @classmethod
    def system(
        cls,
        tenant_id: str,
        workspace_id: str,
        *,
        on_behalf_of: str | None = None,
    ) -> "RequestContext":
        """A context for the runtime's own bookkeeping in one workspace.

        It holds no role and no scope: it moves records the runtime owns
        (a task's status, its events), and every permission check refuses it.
        ``on_behalf_of`` keeps the user the bookkeeping concerns as the actor
        it is attributed to.
        """
        return cls(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            user_id=on_behalf_of or SYSTEM_USER_ID,
            principal_kind=SYSTEM_PRINCIPAL_KIND,
        )

    def may_invoke_tool(self, tool_ref: str) -> bool:
        """Return whether the credential permits invoking this tool."""
        return self.allowed_tools is None or tool_ref in self.allowed_tools

    def may_reference_secret(self, secret_id: str) -> bool:
        """Return whether the credential lists this secret for its own tool arguments."""
        return self.allowed_secrets is not None and secret_id in self.allowed_secrets

    def may_declare_function(self, name: str) -> bool:
        """Return whether the credential permits declaring this client function.

        Functions are restricted only by a tool list that names some with
        ``function:``; a list of SOIT tool refs alone leaves them free, so
        keys made before functions could be listed keep working.
        """
        if self.allowed_tools is None:
            return True
        functions = {
            entry[len(FUNCTION_REF_PREFIX) :]
            for entry in self.allowed_tools
            if entry.startswith(FUNCTION_REF_PREFIX)
        }
        return not functions or name in functions

    def has_scope(self, scope: str) -> bool:
        """Return whether the credential permits this scope."""
        return self.scopes is None or scope in self.scopes

    def is_tenant_admin(self) -> bool:
        """Check if user is tenant admin or owner.

        Returns:
            True if user has tenant admin/owner role.
        """
        # Tenant administration is the widest authority available, so a
        # credential must carry the admin scope to exercise it.
        return self.tenant_role in ("Owner", "Admin") and self.has_scope("admin")

    def is_workspace_admin(self) -> bool:
        """Check if user is workspace admin.

        Returns:
            True if user is workspace admin.
        """
        return self.workspace_role == "Admin" and self.has_scope("admin")

    def is_workspace_owner(self) -> bool:
        """Check if user is workspace owner.

        Returns:
            True if user is workspace owner.
        """
        return self.workspace_role == "Owner" and self.has_scope("admin")

    def is_workspace_dev(self) -> bool:
        """Check if user is workspace dev (write-level) or higher.

        Returns:
            True if user has workspace dev/admin/owner role.
        """
        return self.workspace_role in ("Owner", "Admin", "Dev") and self.has_scope(
            "write"
        )

    def is_workspace_viewer(self) -> bool:
        """Check if user has workspace read access.

        Returns:
            True if user has any workspace role.
        """
        return self.workspace_role in (
            "Owner",
            "Admin",
            "Dev",
            "Viewer",
        ) and self.has_scope("read")

    def can_write(self) -> bool:
        """Check if user can write to workspace.

        Returns:
            True if user can write (Owner/Admin/Dev).
        """
        return self.is_workspace_dev()

    def can_read(self) -> bool:
        """Check if user can read from workspace.

        Returns:
            True if user can read (any role).
        """
        return self.is_workspace_viewer()

    def can_govern(self) -> bool:
        """Check if the caller may change workspace guardrails.

        Egress policy, secrets and plugin installation decide what agents are
        allowed to reach and run with. Separating that authority from Dev means
        whoever builds and runs agents cannot also widen the boundary those
        agents operate inside.
        """
        return self.workspace_role in ("Owner", "Admin") and self.has_scope("admin")

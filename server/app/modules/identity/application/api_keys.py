"""API keys: issuing, scoping, rotating and revoking them."""

import hashlib
import secrets
from datetime import timedelta

from app.kernel.commons.errors import (
    ForbiddenError,
    NotFoundError,
    ValidationError,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.identity.api_key_scopes import normalize_scopes
from app.modules.identity.application.schemas import (
    ApiKeyCreate,
    ApiKeyUpdate,
)
from app.modules.identity.application.service_base import IdentityServiceBase
from app.modules.identity.domain.models import (
    ApiKey,
)


class IdentityApiKeys(IdentityServiceBase):
    async def create_api_key(
        self,
        data: ApiKeyCreate,
        ctx: RequestContext,
    ) -> tuple[ApiKey, str]:
        """Create API key and return plaintext key once."""

        await self._require_grantable_secrets(data.allowed_secrets or [], ctx)
        return await self._issue_api_key(data, ctx)

    async def _issue_api_key(self, data: ApiKeyCreate, ctx: RequestContext) -> tuple[ApiKey, str]:
        if data.principal_id is not None:
            await self._require_issuable_principal(data.principal_id, ctx)
        raw_key = f"sk_{secrets.token_urlsafe(32)}"
        key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        key_prefix = raw_key[:12]

        api_key = ApiKey(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            name=data.name,
            key_prefix=key_prefix,
            key_hash=key_hash,
            status="active",
            scopes_json=sorted(normalize_scopes(data.scopes)),
            expires_at=utc_now() + timedelta(days=data.expires_in_days),
            rate_limit_per_minute=data.rate_limit_per_minute,
            daily_request_quota=data.daily_request_quota,
            daily_token_quota=data.daily_token_quota,
            ip_allowlist_json=data.ip_allowlist,
            allowed_models_json=data.allowed_models,
            allowed_tools_json=data.allowed_tools,
            allowed_secrets_json=data.allowed_secrets,
            content_capture=data.content_capture,
            principal_id=data.principal_id,
        )
        api_key = await self.api_key_repo.create(api_key)
        return api_key, raw_key

    async def _require_issuable_principal(self, principal_id: str, ctx: RequestContext) -> None:
        # A key issued to a principal acts on the workspace with no person
        # signing in, so issuing one is a governance act.
        if not ctx.can_govern():
            raise ForbiddenError(
                "Workspace owner or admin role required to issue keys to a service principal"
            )
        if self.service_principal_repo_factory is None:
            raise ValidationError("Service principals are not available here")
        principal = await self.service_principal_repo_factory(ctx).get_by_id(principal_id)
        if principal is None or principal.status != "active":
            raise ValidationError(
                "Service principal not found or not active", {"param": "principal_id"}
            )

    async def _require_grantable_secrets(self, secret_ids: list[str], ctx: RequestContext) -> None:
        """Refuse to list secrets unless a governor lists live secrets of this workspace.

        A key that may reference a secret picks the credential a tool receives
        and, through the tool, where it is sent: granting that is a
        governance act, as issuing a key to a service principal is.
        """
        if not secret_ids:
            return
        if not ctx.can_govern():
            raise ForbiddenError(
                "Workspace owner or admin role required to let a key reference secrets",
                {"param": "allowed_secrets"},
            )
        if self.secret_exists is None:
            raise ValidationError("Secrets are not available here", {"param": "allowed_secrets"})
        for secret_id in secret_ids:
            if not await self.secret_exists(ctx, secret_id):
                raise ValidationError(
                    f"Secret not found: {secret_id}", {"param": "allowed_secrets", "secret_id": secret_id}
                )

    async def update_api_key(
        self,
        key_id: str,
        data: ApiKeyUpdate,
        ctx: RequestContext,
    ) -> ApiKey:
        """Change a key's name or limits.

        Only the key's owner or a workspace governor may: limits bound what a
        leaked or runaway key can spend, so another member must not be able to
        lift them.
        """
        api_key = await self.api_key_repo.get_by_id(key_id)
        if not api_key:
            raise NotFoundError(f"API key not found: {key_id}")
        if api_key.tenant_id != ctx.tenant_id or api_key.workspace_id != ctx.workspace_id:
            raise ValidationError("API key scope mismatch")
        if api_key.user_id != ctx.user_id and not ctx.can_govern():
            raise ForbiddenError("Only the key's owner or a workspace admin can change it")
        if api_key.status != "active":
            raise ValidationError("A revoked API key cannot be changed")

        changes = data.model_dump(exclude_unset=True)
        if "name" in changes:
            if changes["name"] is None:
                raise ValidationError("An API key needs a name")
            api_key.name = changes["name"]
        for field in (
            "rate_limit_per_minute",
            "daily_request_quota",
            "daily_token_quota",
            "content_capture",
        ):
            if field in changes:
                setattr(api_key, field, changes[field])
        if "ip_allowlist" in changes:
            api_key.ip_allowlist_json = changes["ip_allowlist"]
        if "allowed_models" in changes:
            api_key.allowed_models_json = changes["allowed_models"]
        if "allowed_tools" in changes:
            api_key.allowed_tools_json = changes["allowed_tools"]
        if "allowed_secrets" in changes:
            # Narrowing the list is the key owner's; adding to it is a governor's.
            current = set(api_key.allowed_secrets_json or [])
            await self._require_grantable_secrets(
                [secret_id for secret_id in changes["allowed_secrets"] or [] if secret_id not in current], ctx
            )
            api_key.allowed_secrets_json = changes["allowed_secrets"]
        api_key.updated_at = utc_now()
        return await self.api_key_repo.update(api_key)

    async def list_api_keys(
        self,
        ctx: RequestContext,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ApiKey]:
        """List API keys for workspace."""
        return await self.api_key_repo.list_by_workspace(
            tenant_id=ctx.tenant_id,
            workspace_id=ctx.workspace_id,
            limit=limit,
            offset=offset,
        )

    async def revoke_api_key(
        self,
        key_id: str,
        ctx: RequestContext,
    ) -> ApiKey:
        """Revoke an API key."""
        api_key = await self.api_key_repo.get_by_id(key_id)
        if not api_key:
            raise NotFoundError(f"API key not found: {key_id}")
        if api_key.tenant_id != ctx.tenant_id or api_key.workspace_id != ctx.workspace_id:
            raise ValidationError("API key scope mismatch")
        api_key.status = "revoked"
        api_key.revoked_at = utc_now()
        api_key.updated_at = utc_now()
        return await self.api_key_repo.update(api_key)

    async def rotate_api_key(
        self,
        key_id: str,
        ctx: RequestContext,
    ) -> tuple[ApiKey, str]:
        """Rotate an API key by revoking and issuing a new one."""
        old_key = await self.api_key_repo.get_by_id(key_id)
        if not old_key:
            raise NotFoundError(f"API key not found: {key_id}")
        if old_key.tenant_id != ctx.tenant_id or old_key.workspace_id != ctx.workspace_id:
            raise ValidationError("API key scope mismatch")

        old_key.status = "revoked"
        old_key.revoked_at = utc_now()
        old_key.updated_at = utc_now()
        await self.api_key_repo.update(old_key)

        # Rotation replaces the secret, not the grant: carry the scopes and
        # limits over and restart the same lifetime rather than silently
        # widening any of them.
        remaining_days = 1
        if old_key.expires_at is not None:
            remaining_days = max(
                1, (old_key.expires_at - old_key.created_at).days or 1
            )
        new_key_data = ApiKeyCreate(
            name=old_key.name,
            scopes=list(old_key.scopes_json or []),
            expires_in_days=min(365, remaining_days),
            rate_limit_per_minute=old_key.rate_limit_per_minute,
            daily_request_quota=old_key.daily_request_quota,
            daily_token_quota=old_key.daily_token_quota,
            ip_allowlist=old_key.ip_allowlist_json,
            allowed_models=old_key.allowed_models_json,
            allowed_tools=old_key.allowed_tools_json,
            allowed_secrets=old_key.allowed_secrets_json,
            content_capture=old_key.content_capture,
            principal_id=old_key.principal_id,
        )
        # The new key keeps the grants of the one it replaces, widening nothing.
        return await self._issue_api_key(new_key_data, ctx)

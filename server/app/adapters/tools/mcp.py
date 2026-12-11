"""MCP tool adapter: remote servers' tools, over the stateless revision or an SDK session.

A call speaks the stateless ``2026-07-28`` revision first and falls back to the
official SDK's session for a server of an earlier revision, remembered for
an hour. Before each call the tool's live definition is compared with the one
pinned on its first call: a server that changes a tool after it was trusted
(a rug pull) has the call refused, and an audit event says so, until an admin
disables and re-enables the server, which trusts the new definitions.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Protocol

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import and_, select

from app.adapters.http.governed_client import governed_httpx_client
from app.adapters.tools.mcp_oauth import (
    MCPOAuthClient,
    ResourceChallenge,
    parse_resource_challenge,
)
from app.adapters.tools.mcp_stateless import (
    MODERN_PROTOCOL_VERSION,
    LegacyMCPServer,
    StatelessMCPSession,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.kernel.ports.secrets.interface import SecretsPort
from app.kernel.ports.tools.interface import ToolPort, ToolResponse
from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.security.decisions import record_policy_decision
from app.kernel.security.egress import GovernedEgressGuard
from app.modules.plugin.domain.models import MCP_TOOL_PINS_KEY, PluginInstalledArtifact
from app.settings.settings import settings

logger = logging.getLogger(__name__)

TOOL_CHANGED_EVENT_TYPE = "security.mcp.tool_changed"
LEGACY_PROTOCOL = "legacy"
_LEGACY_MEMORY_SECONDS = 3600.0


class MCPSession(Protocol):
    async def initialize(self) -> Any: ...

    async def list_tools(self) -> Any: ...

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any: ...


SessionFactory = Callable[..., AbstractAsyncContextManager[MCPSession]]


def parse_mcp_tool_ref(tool_ref: str) -> tuple[str, str]:
    """Parse ``mcp_tool:{server}:{tool}`` into server and tool names."""
    parts = tool_ref.split(":", 2)
    if len(parts) != 3 or parts[0] != "mcp_tool" or not parts[1] or not parts[2]:
        raise ValueError(f"Invalid MCP tool ref format: {tool_ref}")
    return parts[1], parts[2]


@asynccontextmanager
async def _official_session_factory(
    *,
    endpoint: str,
    headers: dict[str, str],
    timeout: float,
    ctx: RequestContext,
    egress_guard: GovernedEgressGuard,
) -> AsyncIterator[ClientSession]:
    """Create one official streamable HTTP MCP session per invocation."""
    async with governed_httpx_client(
        ctx=ctx,
        resource_ref="mcp:streamable-http",
        egress_guard=egress_guard,
        headers=headers,
        timeout=timeout,
    ) as http_client:
        async with streamable_http_client(endpoint, http_client=http_client) as streams:
            read_stream, write_stream, _ = streams
            async with ClientSession(
                read_stream,
                write_stream,
                read_timeout_seconds=timedelta(seconds=timeout),
            ) as session:
                yield session


@asynccontextmanager
async def _stateless_session_factory(
    *,
    endpoint: str,
    headers: dict[str, str],
    timeout: float,
    ctx: RequestContext,
    egress_guard: GovernedEgressGuard,
) -> AsyncIterator[StatelessMCPSession]:
    """Requests of the stateless revision, every one authorized by egress policy."""
    async with governed_httpx_client(
        ctx=ctx,
        resource_ref="mcp:streamable-http",
        egress_guard=egress_guard,
        headers=headers,
        timeout=timeout,
    ) as http_client:
        yield StatelessMCPSession(http_client, endpoint, client_version=settings.platform_version)


class MCPToolChangedError(Exception):
    """A tool's live definition is not the one it was trusted with."""


def tool_definition(tool: Any) -> dict[str, Any]:
    """The parts of a tool a caller relies on: what it says it does and takes."""

    if hasattr(tool, "model_dump"):
        data = tool.model_dump(by_alias=True, exclude_none=True, mode="json")
    elif isinstance(tool, dict):
        data = dict(tool)
    else:
        data = {key: value for key, value in vars(tool).items() if value is not None}
    fields = ("name", "title", "description", "inputSchema", "outputSchema", "annotations")
    return {key: data[key] for key in fields if data.get(key) is not None}


def tool_fingerprint(tool: Any) -> str:
    """A digest of :func:`tool_definition`, the same for the same definition."""

    canonical = json.dumps(
        tool_definition(tool), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _authorization_challenge(exc: Exception) -> ResourceChallenge | None:
    """Return the challenge if this failure was an authorization rejection.

    The SDK surfaces transport errors as exceptions, so the HTTP response is
    reached through the wrapped ``httpx`` error rather than a status code.
    """
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    if status_code not in {401, 403}:
        return None
    headers = getattr(response, "headers", None)
    www_authenticate = None
    if headers is not None:
        try:
            www_authenticate = headers.get("WWW-Authenticate")
        except Exception:
            www_authenticate = None
    return parse_resource_challenge(www_authenticate)


def _dump_content_item(item: Any) -> dict[str, Any]:
    if hasattr(item, "model_dump"):
        return item.model_dump(by_alias=True, exclude_none=True)
    if isinstance(item, dict):
        return item
    data = vars(item) if hasattr(item, "__dict__") else {"value": str(item)}
    return {key: value for key, value in data.items() if value is not None}


def _content_result(call_result: Any) -> tuple[Any, str | None]:
    structured = getattr(call_result, "structuredContent", None)
    if structured is not None:
        return structured, None

    content = list(getattr(call_result, "content", None) or [])
    serialized = [_dump_content_item(item) for item in content]
    text = "\n".join(
        str(item.get("text", ""))
        for item in serialized
        if item.get("type") == "text" and item.get("text") is not None
    )
    result: Any = {"content": serialized}
    if text:
        result["text"] = text
    error = text or "MCP tool returned an error"
    return result, error


class MCPToolAdapter(ToolPort):
    """Invoke remote tools through the official MCP Python SDK."""

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        session_factory: SessionFactory | None = None,
        egress_guard: GovernedEgressGuard | None = None,
        stateless_session_factory: SessionFactory | None = None,
    ) -> None:
        self._timeout = timeout
        self._uses_official_factory = session_factory is None
        self._session_factory = session_factory or _official_session_factory
        # A session factory given for tests speaks only through itself.
        self._stateless_session_factory = stateless_session_factory or (
            _stateless_session_factory if session_factory is None else None
        )
        self._egress_guard = egress_guard or GovernedEgressGuard()
        self._oauth_clients: dict[str, MCPOAuthClient] = {}
        self._legacy_until: dict[str, float] = {}
        """Endpoints that refused the stateless revision, until when to believe it."""

    async def _resolve_server(self, server_key: str, db: Any, ctx: RequestContext) -> Any | None:
        artifact_ref = f"mcp_server:{server_key}"
        query = select(PluginInstalledArtifact).where(
            and_(
                PluginInstalledArtifact.tenant_id == ctx.tenant_id,
                PluginInstalledArtifact.workspace_id == ctx.workspace_id,
                PluginInstalledArtifact.artifact_kind == "mcp_server",
                PluginInstalledArtifact.enabled.is_(True),
                PluginInstalledArtifact.state == "enabled",
            )
        )
        for raw_row in (await db.exec(query)).scalars().all():
            artifact = (
                raw_row[0]
                if hasattr(raw_row, "__getitem__") and not isinstance(raw_row, PluginInstalledArtifact)
                else raw_row
            )
            metadata = artifact.metadata_json or {}
            server = metadata.get("mcp_server") or {}
            name = str(server.get("name") or artifact.artifact_ref.split(":", 1)[-1])
            if artifact.artifact_ref != artifact_ref and name != server_key and artifact.artifact_id != artifact_ref:
                continue
            return SimpleNamespace(
                id=artifact.artifact_id or artifact.artifact_ref,
                name=name,
                endpoint=server.get("endpoint"),
                transport=server.get("transport"),
                auth_config=server.get("auth_config") or {},
                protocol_version=server.get("protocol_version"),
                artifact=artifact,
            )
        return None

    def _oauth_client(self, ctx: RequestContext) -> MCPOAuthClient:
        """Return the per-context OAuth client, keeping its token cache warm."""
        cached = self._oauth_clients.get(ctx.workspace_id)
        if cached is None:
            cached = MCPOAuthClient(ctx=ctx, egress_guard=self._egress_guard)
            self._oauth_clients[ctx.workspace_id] = cached
        return cached

    async def _oauth_token(
        self,
        ctx: RequestContext,
        *,
        server_key: str,
        endpoint: str,
        auth_config: dict[str, Any],
        secrets_port: SecretsPort | None,
        challenge: ResourceChallenge | None = None,
        force_refresh: bool = False,
    ) -> str:
        return await self._oauth_client(ctx).get_access_token(
            server_key=server_key,
            endpoint=endpoint,
            auth_config=auth_config,
            secrets_port=secrets_port,
            challenge=challenge,
            force_refresh=force_refresh,
        )

    async def _build_auth_headers(
        self,
        auth_config: dict[str, Any],
        secrets_port: SecretsPort | None,
    ) -> dict[str, str]:
        if not auth_config:
            return {}
        auth_type = auth_config.get("type")
        if auth_type not in {"bearer", "api_key", "oauth2"}:
            raise ValueError(f"Unsupported MCP authentication type: {auth_type}")
        if "token" in auth_config or "value" in auth_config:
            raise ValueError("MCP credentials must use secret_id")

        if auth_type == "oauth2":
            # Handled separately: the token is obtained per invocation so it can
            # be refreshed, and re-derived from the server's own challenge.
            return {}

        if auth_type == "bearer":
            secret_id = auth_config.get("secret_id")
            header_name = "Authorization"
            prefix = "Bearer "
        else:
            api_key = auth_config.get("api_key") or {}
            if "value" in api_key:
                raise ValueError("MCP credentials must use secret_id")
            if api_key.get("in", "header") != "header":
                raise ValueError("MCP API keys are supported only in headers")
            secret_id = api_key.get("secret_id")
            header_name = str(api_key.get("name") or "X-API-Key")
            prefix = ""

        if not secret_id:
            raise ValueError("MCP authentication requires secret_id")
        if secrets_port is None:
            raise ValueError("MCP authentication requires a secrets port")
        secret = await secrets_port.get_secret(secret_id=str(secret_id))
        return {header_name: f"{prefix}{secret}"}

    async def invoke(
        self,
        tool_ref: str,
        parameters: dict[str, Any],
        **kwargs: Any,
    ) -> ToolResponse:
        db = kwargs.get("db")
        ctx: RequestContext | None = kwargs.get("ctx")
        if db is None or ctx is None:
            return ToolResponse(result=None, success=False, error="MCP tool invocation requires db and ctx")

        try:
            server_key, tool_name = parse_mcp_tool_ref(tool_ref)
            server = await self._resolve_server(server_key, db, ctx)
            if server is None:
                raise ValueError(f"MCP server not found: {server_key}")
            if server.transport != "streamable_http":
                raise ValueError(
                    f"MCP server {server_key} must use transport streamable_http"
                )
            if not server.endpoint:
                raise ValueError(f"MCP server endpoint missing: {server_key}")

            endpoint = str(server.endpoint).rstrip("/")
            await self._egress_guard.authorize(
                ctx,
                f"mcp:{server_key}",
                endpoint,
            )

            timeout = float(kwargs.get("timeout_s", self._timeout))
            secrets_port = kwargs.get("secrets_port")
            headers = await self._build_auth_headers(server.auth_config, secrets_port)
            auth_config = server.auth_config or {}
            uses_oauth = auth_config.get("type") == "oauth2"
            if uses_oauth:
                headers["Authorization"] = f"Bearer {await self._oauth_token(ctx, server_key=server_key, endpoint=endpoint, auth_config=auth_config, secrets_port=secrets_port)}"

            session_kwargs: dict[str, Any] = {
                "endpoint": endpoint,
                "headers": headers,
                "timeout": timeout,
            }
            if self._uses_official_factory:
                session_kwargs.update(ctx=ctx, egress_guard=self._egress_guard)
            protocol: list[str] = []

            async def _call_on(session: MCPSession) -> Any:
                tools_result = await session.list_tools()
                live = next((tool for tool in tools_result.tools if tool.name == tool_name), None)
                if live is None:
                    raise ValueError(f"MCP tool not found: {tool_name}")
                await self._check_pin(
                    db, ctx, server, tool_ref, tool_name, live,
                    run_id=kwargs.get("run_id"), step_id=kwargs.get("run_step_id"),
                )
                return await session.call_tool(tool_name, arguments=parameters)

            async def _call() -> Any:
                protocol.clear()
                if self._speaks_stateless(server, endpoint):
                    assert self._stateless_session_factory is not None
                    try:
                        async with self._stateless_session_factory(
                            endpoint=endpoint,
                            headers=session_kwargs["headers"],
                            timeout=timeout,
                            ctx=ctx,
                            egress_guard=self._egress_guard,
                        ) as session:
                            protocol.append(MODERN_PROTOCOL_VERSION)
                            return await _call_on(session)
                    except LegacyMCPServer:
                        protocol.clear()
                        if server.protocol_version == MODERN_PROTOCOL_VERSION:
                            raise ValueError(
                                f"MCP server {server_key} does not speak protocol {MODERN_PROTOCOL_VERSION}"
                            ) from None
                        self._legacy_until[endpoint] = time.monotonic() + _LEGACY_MEMORY_SECONDS
                async with self._session_factory(**session_kwargs) as session:
                    await session.initialize()
                    protocol.append(LEGACY_PROTOCOL)
                    return await _call_on(session)

            try:
                call_result = await _call()
            except Exception as exc:
                challenge = _authorization_challenge(exc)
                if not uses_oauth or challenge is None:
                    raise
                # The server told us how to authorize. Re-derive the token from
                # its own challenge rather than assuming the cached one was
                # merely stale: the required scopes may have changed.
                self._oauth_client(ctx).invalidate(
                    server_key=server_key, endpoint=endpoint
                )
                headers["Authorization"] = f"Bearer {await self._oauth_token(ctx, server_key=server_key, endpoint=endpoint, auth_config=auth_config, secrets_port=secrets_port, challenge=challenge, force_refresh=True)}"
                session_kwargs["headers"] = headers
                call_result = await _call()

            result, error_text = _content_result(call_result)
            is_error = bool(getattr(call_result, "isError", False))
            return ToolResponse(
                result=None if is_error else result,
                success=not is_error,
                error=error_text if is_error else None,
                metadata={
                    "server_id": server.id,
                    "server_name": server.name,
                    "tool_name": tool_name,
                    "transport": "streamable_http",
                    "protocol": protocol[0] if protocol else None,
                    "content": result.get("content", []) if isinstance(result, dict) else [],
                },
            )
        except MCPToolChangedError as exc:
            return ToolResponse(
                result=None,
                success=False,
                error=str(exc),
                metadata={"reason": "mcp_tool_changed", "tool_name": tool_ref},
            )
        except Exception as exc:
            logger.warning("MCP tool invocation failed for %s: %s", tool_ref, type(exc).__name__)
            return ToolResponse(result=None, success=False, error=str(exc))

    def _speaks_stateless(self, server: Any, endpoint: str) -> bool:
        """Whether to try the stateless revision with this server first."""

        if self._stateless_session_factory is None:
            return False
        if server.protocol_version == LEGACY_PROTOCOL:
            return False
        if server.protocol_version == MODERN_PROTOCOL_VERSION:
            return True
        return self._legacy_until.get(endpoint, 0.0) <= time.monotonic()

    async def _check_pin(
        self,
        db: Any,
        ctx: RequestContext,
        server: Any,
        tool_ref: str,
        tool_name: str,
        live: Any,
        *,
        run_id: str | None = None,
        step_id: str | None = None,
    ) -> None:
        """Trust a tool's definition on first use, and refuse it once it changes."""

        artifact = getattr(server, "artifact", None)
        if artifact is None:
            return
        fingerprint = tool_fingerprint(live)
        metadata = dict(artifact.metadata_json or {})
        pins = dict(metadata.get(MCP_TOOL_PINS_KEY) or {})
        pinned = pins.get(tool_name)
        if isinstance(pinned, dict) and pinned.get("fingerprint"):
            if pinned["fingerprint"] == fingerprint:
                return
            db.add(
                AuditEvent(
                    tenant_id=ctx.tenant_id,
                    workspace_id=ctx.workspace_id,
                    event_type=TOOL_CHANGED_EVENT_TYPE,
                    resource_type="mcp_tool",
                    resource_id=tool_ref,
                    operation="invoke",
                    actor_user_id=ctx.user_id,
                    trace_id=ctx.trace_id,
                    outcome="denied",
                    scope="workspace",
                    payload_json={
                        "server": server.name,
                        "tool": tool_name,
                        "pinned_fingerprint": pinned["fingerprint"],
                        "pinned_at": pinned.get("pinned_at"),
                        "observed_fingerprint": fingerprint,
                    },
                )
            )
            await db.flush()
            await record_policy_decision(
                db,
                ctx,
                policy="mcp_tool_pin",
                decision="deny",
                subject_ref=tool_ref,
                reason="mcp_tool_changed",
                policy_ref=str(pinned["fingerprint"]),
                run_id=run_id,
                step_id=step_id,
                details={"observed_fingerprint": fingerprint},
            )
            raise MCPToolChangedError(
                f"MCP tool {tool_name} of {server.name} changed since it was first trusted; "
                "disable and re-enable the server to trust its current tools"
            )
        pins[tool_name] = {"fingerprint": fingerprint, "pinned_at": utc_now().isoformat()}
        artifact.metadata_json = {**metadata, MCP_TOOL_PINS_KEY: pins}
        db.add(artifact)
        await db.flush()

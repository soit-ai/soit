"""Unit tests for egress policy."""

import pytest

from app.kernel.commons.errors import ForbiddenError
from app.kernel.contracts.context import RequestContext
from app.kernel.security import egress
from app.settings.settings import settings


def _reset_policy_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(egress, "_egress_policy", None)


def _disable_db_policy_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.infra.db.session as db_session

    monkeypatch.setattr(
        db_session,
        "get_async_session_local",
        lambda: (_ for _ in ()).throw(RuntimeError("DB disabled in unit test")),
    )


class AllowApiExampleProvider:
    async def get_scope_policy(self, ctx):
        return egress.EgressScopePolicy(
            tenant_allowlist=["api.example.com"],
            tenant_blocklist=[],
            workspace_allowlist=[],
            workspace_blocklist=[],
        )


class FailingScopePolicyProvider:
    async def get_scope_policy(self, ctx):
        raise RuntimeError("policy lookup failed")


class StaticAddressResolver:
    def __init__(self, addresses: list[str]) -> None:
        self.addresses = addresses

    async def resolve(self, hostname: str, port: int) -> list[str]:
        return self.addresses


class RecordingAddressResolver(StaticAddressResolver):
    def __init__(self, addresses: list[str]) -> None:
        super().__init__(addresses)
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, hostname: str, port: int) -> list[str]:
        self.calls.append((hostname, port))
        return await super().resolve(hostname, port)


@pytest.mark.asyncio
async def test_egress_policy_allows_configured_domain(ctx, monkeypatch):
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["*.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)
    _disable_db_policy_lookup(monkeypatch)

    await egress.check_egress_policy(
        ctx,
        "tool:http:test",
        {"url": "https://api.example.com/v1/health"},
    )


@pytest.mark.asyncio
async def test_egress_policy_denies_unlisted_domain(ctx, monkeypatch):
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["*.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)
    _disable_db_policy_lookup(monkeypatch)

    with pytest.raises(ForbiddenError):
        await egress.check_egress_policy(
            ctx,
            "tool:http:test",
            {"url": "https://evil.com/api"},
        )


@pytest.mark.asyncio
async def test_egress_denial_details_do_not_expose_url_credentials(ctx, monkeypatch):
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["allowed.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)

    with pytest.raises(ForbiddenError) as exc_info:
        await egress.check_egress_policy(
            ctx,
            "model-provider:test",
            {"url": "https://evil.example.com/webhook/token?api_key=secret-value"},
        )

    assert exc_info.value.details["url"] == "https://evil.example.com"
    assert "secret-value" not in str(exc_info.value.details)


@pytest.mark.asyncio
async def test_egress_policy_disabled_allows(ctx, monkeypatch):
    monkeypatch.setattr(settings, "enable_egress_policy", False)
    monkeypatch.setattr(settings, "egress_allowlist", [])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)

    await egress.check_egress_policy(
        ctx,
        "tool:http:test",
        {"url": "https://blocked.com"},
    )


@pytest.mark.asyncio
async def test_egress_policy_uses_registered_scope_policy_provider(ctx, monkeypatch):
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", [])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)
    egress.reset_egress_scope_policy_provider()
    egress.register_egress_scope_policy_provider(AllowApiExampleProvider())

    await egress.check_egress_policy(
        ctx,
        "tool:http:test",
        {"url": "https://api.example.com/v1/health"},
    )

    egress.reset_egress_scope_policy_provider()


@pytest.mark.asyncio
async def test_egress_policy_provider_failure_denies_request(ctx, monkeypatch):
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["*.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)
    egress.reset_egress_scope_policy_provider()
    egress.register_egress_scope_policy_provider(FailingScopePolicyProvider())

    with pytest.raises(ForbiddenError, match="lookup"):
        await egress.check_egress_policy(
            ctx,
            "tool:http:test",
            {"url": "https://api.example.com/v1/health"},
        )

    egress.reset_egress_scope_policy_provider()


@pytest.mark.asyncio
async def test_egress_policy_denies_private_ip_even_when_allowlisted(ctx, monkeypatch):
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["127.0.0.1"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)

    with pytest.raises(ForbiddenError):
        await egress.check_egress_policy(
            ctx,
            "knowledge:crawler",
            {"url": "http://127.0.0.1/admin"},
        )


@pytest.mark.asyncio
async def test_egress_policy_cannot_be_bypassed_with_uppercase_scheme(ctx, monkeypatch):
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["allowed.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)

    with pytest.raises(ForbiddenError):
        await egress.check_egress_policy(
            ctx,
            "knowledge:crawler",
            {"url": "HTTPS://evil.example.com/guide"},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.2",
        "127.0.0.1",
        "169.254.169.254",
        "::1",
        "fc00::10",
    ],
)
async def test_governed_egress_guard_rejects_non_public_dns_targets(
    ctx: RequestContext,
    monkeypatch: pytest.MonkeyPatch,
    address: str,
) -> None:
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["service.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)

    guard = egress.GovernedEgressGuard(
        address_resolver=StaticAddressResolver([address])
    )

    with pytest.raises(ForbiddenError, match="non-public"):
        await guard.authorize(
            ctx,
            "model-provider:test",
            "https://service.example.com/v1",
        )


@pytest.mark.asyncio
async def test_governed_egress_guard_checks_non_http_notification_host(
    ctx: RequestContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["hooks.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)

    guard = egress.GovernedEgressGuard(
        address_resolver=StaticAddressResolver(["169.254.169.254"])
    )

    with pytest.raises(ForbiddenError, match="non-public"):
        await guard.authorize(
            ctx,
            "notification:apprise",
            "json://hooks.example.com/notify",
            allow_non_http=True,
        )


@pytest.mark.asyncio
async def test_governed_egress_guard_maps_fixed_notification_provider_host(
    ctx: RequestContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["hooks.slack.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    _reset_policy_cache(monkeypatch)
    resolver = RecordingAddressResolver(["13.107.246.40"])

    await egress.GovernedEgressGuard(address_resolver=resolver).authorize(
        ctx,
        "notification:apprise",
        "slack://token-a/token-b/token-c",
        allow_non_http=True,
    )

    assert resolver.calls == [("hooks.slack.com", 443)]


def _allow_example_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "enable_egress_policy", True)
    monkeypatch.setattr(settings, "egress_allowlist", ["*.example.com"])
    monkeypatch.setattr(settings, "egress_blocklist", [])
    monkeypatch.setattr(egress, "_egress_scope_policy_provider", None)
    _reset_policy_cache(monkeypatch)
    _disable_db_policy_lookup(monkeypatch)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["wss://evil.test/socket", "ftp://evil.test/drop", "redis://evil.test:6379/0", "postgres://u@evil.test/db"],
)
async def test_any_protocol_is_decided_on_its_host(ctx, monkeypatch, url):
    _allow_example_hosts(monkeypatch)

    with pytest.raises(ForbiddenError, match="evil.test is not allowed by policy"):
        await egress.check_egress_policy(ctx, "tool:plugin:sync", {"url": url})


@pytest.mark.asyncio
async def test_another_protocol_to_an_allowed_host_passes(ctx, monkeypatch):
    _allow_example_hosts(monkeypatch)

    await egress.check_egress_policy(ctx, "tool:plugin:sync", {"url": "wss://stream.example.com/feed"})


@pytest.mark.asyncio
async def test_a_target_that_names_no_host_is_refused(ctx, monkeypatch):
    _allow_example_hosts(monkeypatch)

    with pytest.raises(ForbiddenError, match="file:// is not allowed: the target names no host"):
        await egress.check_egress_policy(ctx, "tool:plugin:read", {"url": "file:///etc/passwd"})


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["reports/2026.csv", "data:text/plain;base64,aGk=", "urn:isbn:0451450523"])
async def test_values_that_are_not_network_addresses_pass(ctx, monkeypatch, value):
    _allow_example_hosts(monkeypatch)

    await egress.check_egress_policy(ctx, "tool:plugin:read", {"url": value})


def test_network_urls_are_found_whole_and_prose_is_not():
    payload = {
        "a": "wss://x.example.com/s",
        "b": ["see https://x.example.com for details", " ftp://y.example.com/f "],
        "c": {"d": "https:z.example.com/p", "e": "mailto:someone@example.com", "f": "file:///tmp/x"},
    }

    assert egress.iter_network_urls(payload) == [
        "wss://x.example.com/s",
        "ftp://y.example.com/f",
        "https:z.example.com/p",
        "file:///tmp/x",
    ]


@pytest.mark.asyncio
async def test_a_tool_call_to_another_protocol_is_refused_before_it_runs(ctx, monkeypatch):
    from app.kernel.ports.tools.interface import ToolPort, ToolResponse
    from app.kernel.ports.tools.policy import ToolPolicyGateway

    class _Tool(ToolPort):
        calls = 0

        async def invoke(self, tool_ref, parameters, **kwargs):
            _Tool.calls += 1
            return ToolResponse(result={})

    _allow_example_hosts(monkeypatch)
    gateway = ToolPolicyGateway(gateway=_Tool(), ctx=ctx)

    with pytest.raises(ForbiddenError, match="internal.test is not allowed by policy"):
        await gateway.invoke("tool:plugin:cache", {"connection": {"dsn": "redis://internal.test:6379"}})

    assert _Tool.calls == 0

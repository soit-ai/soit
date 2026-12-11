"""tests.conftest

Pytest fixtures shared by test suite.

Important:
- Keep imports light at module import time (pytest always imports conftest).
- Heavy deps (sqlalchemy/TestClient/app) are imported lazily inside fixtures.
"""

from __future__ import annotations

import os

# A developer's server/.env must not reach the tests. app.main, litellm and
# others each copy it into os.environ on import, after which settings built
# with `_env_file=None` still see its values, and production-validation tests
# fail locally while passing in CI, which has no .env.
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")
# Settings default to production, which the app's startup validates, so a
# checkout without a .env failed every test that starts the app and left the
# run waiting on the loop. Tests run as `test`, as CI sets for the job.
os.environ.setdefault("ENVIRONMENT", "test")
# LiteLLM downloads its model price and capability map on import unless told
# otherwise, so tests that read it (image routes, capability presets, prices)
# would pass or fail with whatever the remote copy says that day. Tests use
# the map bundled with the locked LiteLLM version; it changes only when the
# lock does. Set it to False to check against the remote map on purpose.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import pytest  # noqa: E402
import pytest_asyncio

from app.kernel.commons.ids import generate_ulid
from app.kernel.contracts.context import RequestContext


@pytest.fixture
def ctx() -> RequestContext:
    """Default request context for tests."""
    return RequestContext(
        tenant_id="test-tenant",
        workspace_id="test-workspace",
        user_id="test-user",
        request_id=generate_ulid(),
        tenant_role="Owner",
        workspace_role="Owner",
    )



@pytest.fixture
def multi_organization(monkeypatch):
    """Let every sign-up found its own organization, as Enterprise and Cloud run.

    Community runs one organization by default, where a second sign-up joins
    the first; tests that model separate organizations ask for this.
    """
    from app.settings.settings import settings

    monkeypatch.setattr(settings, "single_organization", False)


@pytest.fixture
def tenant1_ctx() -> RequestContext:
    return RequestContext(
        tenant_id="tenant_1",
        workspace_id="workspace_1",
        user_id="user_1",
        request_id=generate_ulid(),
        tenant_role="Owner",
        workspace_role="Owner",
    )


@pytest.fixture
def tenant2_ctx() -> RequestContext:
    return RequestContext(
        tenant_id="tenant_2",
        workspace_id="workspace_1",
        user_id="user_2",
        request_id=generate_ulid(),
        tenant_role="Owner",
        workspace_role="Owner",
    )


@pytest.fixture
def test_context(ctx: RequestContext) -> RequestContext:
    """Alias used by some fixtures/tests."""
    return ctx


@pytest.fixture
def db():
    """In-memory SQLite DB session for tests.

    Lazily imports sqlalchemy/sqlmodel to avoid hard dependency for pure-unit tests.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool
    from sqlmodel import Session, SQLModel

    import app.kernel.runtime.db.models  # noqa: F401

    # Ensure models are imported so SQLModel.metadata is populated.
    # Importing modules is safe in test env and keeps create_all deterministic.
    import app.modules  # noqa: F401

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        SQLModel.metadata.drop_all(engine)


@pytest.fixture
def client(db, ctx: RequestContext):  # noqa: ARG001
    """FastAPI TestClient for routes that do not read the database."""
    from fastapi.testclient import TestClient

    from app.infra.db.session import get_async_db
    from app.main import app
    from app.middleware.auth import get_current_context
    from app.settings.settings import settings

    async def _override_get_async_db():
        # Routes read the database through the async session; this client is
        # for routes that do not touch it (schema, health). Say so instead of
        # reaching for the configured engine.
        raise RuntimeError(
            "This route depends on get_async_db; drive it with the async_client fixture"
        )
        yield  # pragma: no cover - makes this a dependency generator

    async def _override_get_current_context() -> RequestContext:
        return ctx

    previous_knowledge_ingest_worker_enabled = getattr(settings, "knowledge_ingest_worker_enabled", False)
    previous_outbox_dispatcher_enabled = getattr(settings, "outbox_dispatcher_enabled", False)
    settings.knowledge_ingest_worker_enabled = False
    settings.outbox_dispatcher_enabled = False
    app.dependency_overrides[get_async_db] = _override_get_async_db
    app.dependency_overrides[get_current_context] = _override_get_current_context
    try:
        with TestClient(app) as c:
            yield c
    finally:
        settings.knowledge_ingest_worker_enabled = previous_knowledge_ingest_worker_enabled
        settings.outbox_dispatcher_enabled = previous_outbox_dispatcher_enabled
        app.dependency_overrides.pop(get_async_db, None)
        app.dependency_overrides.pop(get_current_context, None)


@pytest.fixture(autouse=True)
def _clear_registry(test_context: RequestContext):
    """Ensure runtime registry is isolated per test (tenant/workspace scope)."""
    from app.kernel.identity.permissions import reset_resource_grant_provider
    from app.kernel.registry.deps import get_registry
    from app.kernel.security.egress import reset_egress_scope_policy_provider

    reset_resource_grant_provider()
    reset_egress_scope_policy_provider()
    reg = get_registry()
    reg.clear_scope(tenant_id=test_context.tenant_id, workspace_id=test_context.workspace_id)
    yield
    reg.clear_scope(tenant_id=test_context.tenant_id, workspace_id=test_context.workspace_id)
    reset_resource_grant_provider()
    reset_egress_scope_policy_provider()


@pytest_asyncio.fixture
async def async_db():
    """Async counterpart of `db`: an aiosqlite session over a fresh schema.

    Mirrors the sync fixture (StaticPool, create_all/drop_all) so a test can
    move from `db` to `async_db` without changing what it sees.
    """
    import orjson
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import StaticPool
    from sqlmodel import SQLModel
    from sqlmodel.ext.asyncio.session import AsyncSession

    import app.kernel.runtime.db.models  # noqa: F401
    import app.modules  # noqa: F401
    from app.infra.db.session import json_column_serializer

    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        # JSON columns go through the same encoder as production.
        json_serializer=json_column_serializer,
        json_deserializer=orjson.loads,
    )
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    # Autoflush stays on, as in the sync `db` fixture: tests read back rows
    # they staged without flushing first.
    session = AsyncSession(engine, expire_on_commit=False)
    try:
        yield session
    finally:
        await session.close()
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.drop_all)
        await engine.dispose()


@pytest_asyncio.fixture
async def async_client(async_db, ctx: RequestContext):
    """Async counterpart of `client` over an ASGI transport.

    The transport does not run the app lifespan, so routes that depend on
    startup registrations (task drivers, dead-letter sources) need the
    lifespan started explicitly; that arrives with the route migration.
    """
    from httpx import ASGITransport, AsyncClient

    from app.infra.db.session import get_async_db
    from app.main import app
    from app.middleware.auth import get_current_context
    from app.settings.settings import settings

    async def _override_get_async_db():
        yield async_db

    async def _override_get_current_context() -> RequestContext:
        return ctx

    previous_knowledge_ingest_worker_enabled = getattr(settings, "knowledge_ingest_worker_enabled", False)
    previous_outbox_dispatcher_enabled = getattr(settings, "outbox_dispatcher_enabled", False)
    settings.knowledge_ingest_worker_enabled = False
    settings.outbox_dispatcher_enabled = False
    app.dependency_overrides[get_async_db] = _override_get_async_db
    app.dependency_overrides[get_current_context] = _override_get_current_context
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
            yield c
    finally:
        settings.knowledge_ingest_worker_enabled = previous_knowledge_ingest_worker_enabled
        settings.outbox_dispatcher_enabled = previous_outbox_dispatcher_enabled
        app.dependency_overrides.pop(get_async_db, None)
        app.dependency_overrides.pop(get_current_context, None)

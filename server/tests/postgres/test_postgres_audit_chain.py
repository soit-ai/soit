"""Sealers on several replicas give a tenant one gapless, verifiable chain."""

from __future__ import annotations

import asyncio
import os
import sys
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlmodel import delete
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.observe.audit_chain import AuditChainSealer, verify_tenant_chain
from app.kernel.runtime.db.models.audit import AuditEvent

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

ROWS = 120
SEALERS = 6


@pytest_asyncio.fixture
async def postgres_engine() -> AsyncEngine:
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url.startswith("postgresql"):
        pytest.skip("DATABASE_URL does not point to PostgreSQL")
    if database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_async_engine(
        database_url, connect_args={"options": "-c timezone=UTC"}, pool_pre_ping=True, pool_size=SEALERS + 4
    )
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_sealers_build_one_intact_chain(postgres_engine: AsyncEngine) -> None:
    tenant_id = f"pg-chain-{uuid4().hex}"
    factory = async_sessionmaker(postgres_engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as db:
            db.add_all(
                AuditEvent(
                    tenant_id=tenant_id,
                    event_type="test.event",
                    resource_type="thing",
                    operation="create",
                    payload_json={"n": n, "nested": {"text": "héllo", "value": 1.5}},
                )
                for n in range(ROWS)
            )
            await db.commit()

        sealer = AuditChainSealer(factory, batch_size=17)

        async def drain() -> None:
            while await sealer.seal_once():
                pass

        await asyncio.gather(*(drain() for _ in range(SEALERS)))

        async with factory() as db:
            result = await verify_tenant_chain(db, tenant_id, batch_size=50)
        assert (result.status, result.sealed, result.unsealed, result.last_seq) == ("intact", ROWS, 0, ROWS)
    finally:
        async with factory() as db:
            await db.exec(delete(AuditEvent).where(AuditEvent.tenant_id == tenant_id))  # type: ignore[call-overload]
            await db.commit()

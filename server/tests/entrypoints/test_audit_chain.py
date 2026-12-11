"""Each tenant's audit rows are chained, and a change after sealing shows."""

from __future__ import annotations

import pytest
from sqlalchemy import update
from sqlmodel import col, delete

from app.kernel.observe.audit_chain import (
    AuditChainSealer,
    seal_tenant,
    verify_tenant_chain,
)
from app.kernel.runtime.db.models.audit import AuditEvent

pytestmark = pytest.mark.asyncio


def _event(tenant_id: str, n: int) -> AuditEvent:
    return AuditEvent(
        tenant_id=tenant_id,
        workspace_id="ws_1",
        event_type="test.event",
        resource_type="thing",
        resource_id=f"thing_{n}",
        operation="create",
        outcome="allowed",
        payload_json={"n": n, "note": "héllo"},
    )


async def _seed(async_db, tenant_id: str, count: int) -> list[str]:
    events = [_event(tenant_id, n) for n in range(count)]
    async_db.add_all(events)
    await async_db.commit()
    return [event.id for event in events]


async def test_rows_are_sealed_in_order_and_the_chain_verifies(async_db) -> None:
    await _seed(async_db, "t_a", 5)
    await _seed(async_db, "t_b", 2)

    assert await seal_tenant(async_db, "t_a", batch_size=3) == 3
    await async_db.commit()
    partial = await verify_tenant_chain(async_db, "t_a")
    assert (partial.status, partial.sealed, partial.unsealed) == ("intact", 3, 2)

    assert await seal_tenant(async_db, "t_a") == 2
    await async_db.commit()
    await _seed(async_db, "t_a", 1)
    assert await seal_tenant(async_db, "t_a") == 1
    await async_db.commit()

    result = await verify_tenant_chain(async_db, "t_a")
    assert (result.status, result.sealed, result.unsealed, result.last_seq) == ("intact", 6, 0, 6)
    assert len(result.last_hash) == 64 and result.first_break is None
    # The other tenant's rows are a chain of their own, untouched.
    other = await verify_tenant_chain(async_db, "t_b")
    assert (other.sealed, other.unsealed) == (0, 2)


async def test_a_changed_row_breaks_the_chain_at_that_row(async_db) -> None:
    ids = await _seed(async_db, "t_a", 4)
    await seal_tenant(async_db, "t_a")
    await async_db.commit()

    await async_db.exec(  # type: ignore[call-overload]
        update(AuditEvent).where(col(AuditEvent.id) == ids[2]).values(outcome="denied")
    )
    await async_db.commit()
    async_db.expire_all()

    result = await verify_tenant_chain(async_db, "t_a")
    assert result.status == "broken"
    assert result.first_break is not None
    assert (result.first_break.seq, result.first_break.audit_id, result.first_break.reason) == (
        3,
        ids[2],
        "hash_mismatch",
    )
    assert result.last_hash == ""


async def test_a_removed_row_breaks_the_chain(async_db) -> None:
    ids = await _seed(async_db, "t_a", 4)
    await seal_tenant(async_db, "t_a")
    await async_db.commit()

    await async_db.exec(delete(AuditEvent).where(col(AuditEvent.id) == ids[1]))  # type: ignore[call-overload]
    await async_db.commit()

    result = await verify_tenant_chain(async_db, "t_a")
    assert result.first_break is not None
    assert (result.first_break.seq, result.first_break.reason) == (2, "sequence_gap")


async def test_the_sealer_reaches_every_tenant_and_admins_can_verify(async_client, async_db, ctx) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from sqlmodel.ext.asyncio.session import AsyncSession

    await _seed(async_db, ctx.tenant_id, 3)
    await _seed(async_db, "t_other", 2)
    factory = async_sessionmaker(async_db.bind, class_=AsyncSession, expire_on_commit=False)

    assert await AuditChainSealer(factory).seal_once() == 5
    assert await AuditChainSealer(factory).seal_once() == 0

    response = await async_client.get("/api/v1/security/audit-chain")
    assert response.status_code == 200, response.text
    body = response.json()
    body = body.get("data", body)
    assert (body["tenant_id"], body["status"], body["sealed"]) == (ctx.tenant_id, "intact", 3)

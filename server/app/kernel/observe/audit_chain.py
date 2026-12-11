"""A hash chain over each tenant's audit ledger.

Audit rows are append-only, but a database is not: whoever can write to it
can change, remove or insert a row. The sealer gives every audit row, in the
order it reaches them, the next position in its tenant's chain and a hash
over the previous position's hash and the row's ledger record
(``ledger.audit_record``). Verification recomputes the chain, so a row
changed, removed or inserted after it was sealed breaks it at that position.

A chain cannot tell that its newest rows were cut off. The verification
result reports the tip (``last_seq``, ``last_hash``); recording it outside
SOIT from time to time, and checking later results extend it, covers that.

One sealer pass handles one tenant at a time under a transaction-scoped
advisory lock on PostgreSQL, and the unique (tenant_id, chain_seq) index
refuses a position given twice, so sealers on several replicas are safe.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import func, text
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.runtime.db.models.audit import AuditEvent
from app.kernel.runtime.runs.ledger import audit_record

logger = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64
CHAIN_ALGORITHM = "sha256"


def chain_hash(previous: str, event: AuditEvent) -> str:
    """The hash a row takes after ``previous``: over the canonical JSON of its ledger record."""
    record = json.dumps(audit_record(event), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(f"{previous}\n{record}".encode()).hexdigest()


async def _lock_tenant(db: AsyncSession, tenant_id: str) -> None:
    if db.get_bind().dialect.name == "postgresql":
        await db.exec(  # type: ignore[call-overload]
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            params={"key": f"audit_chain:{tenant_id}"},
        )


async def _tip(db: AsyncSession, tenant_id: str) -> tuple[int, str]:
    last = (
        await db.exec(
            select(AuditEvent)
            .where(AuditEvent.tenant_id == tenant_id, col(AuditEvent.chain_seq).is_not(None))
            .order_by(col(AuditEvent.chain_seq).desc())
            .limit(1)
        )
    ).first()
    if last is None or last.chain_seq is None or last.chain_hash is None:
        return 0, GENESIS_HASH
    return last.chain_seq, last.chain_hash


async def seal_tenant(db: AsyncSession, tenant_id: str, *, batch_size: int = 500) -> int:
    """Seal up to ``batch_size`` of the tenant's unsealed rows; the caller commits."""
    await _lock_tenant(db, tenant_id)
    seq, previous = await _tip(db, tenant_id)
    rows = (
        await db.exec(
            select(AuditEvent)
            .where(AuditEvent.tenant_id == tenant_id, col(AuditEvent.chain_seq).is_(None))
            .order_by(col(AuditEvent.created_at), col(AuditEvent.id))
            .limit(batch_size)
        )
    ).all()
    for event in rows:
        seq += 1
        previous = chain_hash(previous, event)
        event.chain_seq = seq
        event.chain_hash = previous
        db.add(event)
    return len(rows)


async def tenants_with_unsealed_rows(db: AsyncSession, *, limit: int = 100) -> list[str]:
    return list(
        (
            await db.exec(
                select(AuditEvent.tenant_id)
                .where(col(AuditEvent.chain_seq).is_(None))
                .group_by(col(AuditEvent.tenant_id))
                .limit(limit)
            )
        ).all()
    )


@dataclass(frozen=True)
class ChainBreak:
    seq: int
    audit_id: str | None
    reason: str
    """``hash_mismatch`` (the row or one before it changed) or ``sequence_gap`` (a row is missing)."""


@dataclass(frozen=True)
class ChainVerification:
    tenant_id: str
    status: str
    """``intact`` or ``broken``."""
    algorithm: str
    sealed: int
    unsealed: int
    last_seq: int
    last_hash: str
    first_break: ChainBreak | None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


async def verify_tenant_chain(db: AsyncSession, tenant_id: str, *, batch_size: int = 1000) -> ChainVerification:
    """Recompute the tenant's chain from its first position to its tip."""
    expected_seq, previous, sealed = 0, GENESIS_HASH, 0
    first_break: ChainBreak | None = None
    while first_break is None:
        rows = (
            await db.exec(
                select(AuditEvent)
                .where(AuditEvent.tenant_id == tenant_id, col(AuditEvent.chain_seq) > expected_seq)
                .order_by(col(AuditEvent.chain_seq))
                .limit(batch_size)
            )
        ).all()
        if not rows:
            break
        for event in rows:
            expected_seq += 1
            if event.chain_seq != expected_seq:
                first_break = ChainBreak(seq=expected_seq, audit_id=None, reason="sequence_gap")
                break
            previous = chain_hash(previous, event)
            if event.chain_hash != previous:
                first_break = ChainBreak(seq=expected_seq, audit_id=event.id, reason="hash_mismatch")
                break
            sealed += 1
    unsealed = (
        await db.exec(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.tenant_id == tenant_id, col(AuditEvent.chain_seq).is_(None))
        )
    ).one()
    return ChainVerification(
        tenant_id=tenant_id,
        status="intact" if first_break is None else "broken",
        algorithm=CHAIN_ALGORITHM,
        sealed=sealed,
        unsealed=int(unsealed),
        last_seq=sealed,
        last_hash=previous if first_break is None else "",
        first_break=first_break,
    )


class AuditChainSealer:
    """Seals unsealed audit rows, tenant by tenant, on an interval."""

    def __init__(self, session_factory: Callable[[], Any], *, batch_size: int = 500) -> None:
        self.session_factory = session_factory
        self.batch_size = batch_size

    async def seal_once(self) -> int:
        async with self.session_factory() as db:
            tenants = await tenants_with_unsealed_rows(db)
        sealed = 0
        for tenant_id in tenants:
            async with self.session_factory() as db:
                try:
                    sealed += await seal_tenant(db, tenant_id, batch_size=self.batch_size)
                    await db.commit()
                except Exception:
                    await db.rollback()
                    logger.exception("Audit chain sealing failed", extra={"tenant_id": tenant_id})
        return sealed

    async def run_loop(self, *, interval_seconds: float = 60.0) -> None:
        while True:
            sealed = 0
            try:
                sealed = await self.seal_once()
            except Exception:
                logger.exception("Audit chain sealing failed")
            # A backlog drains without waiting a full interval per batch.
            await asyncio.sleep(0 if sealed else max(1.0, interval_seconds))

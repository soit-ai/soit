"""Add the per-tenant hash chain to audit_events.

A sealer gives each audit row a position in its tenant's chain and a hash
over the previous row's hash and its own ledger record, so a row changed,
removed or inserted after sealing shows on verification.

Revision ID: 20261211100000
Revises: 20261209130000
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261211100000"
down_revision: str | Sequence[str] | None = "20261209130000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("audit_events", sa.Column("chain_seq", sa.BigInteger(), nullable=True))
    op.add_column("audit_events", sa.Column("chain_hash", sa.String(length=64), nullable=True))
    op.create_index(
        "ux_audit_events_tenant_chain_seq", "audit_events", ["tenant_id", "chain_seq"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ux_audit_events_tenant_chain_seq", table_name="audit_events")
    op.drop_column("audit_events", "chain_hash")
    op.drop_column("audit_events", "chain_seq")

"""Drop credit_ledger_entries.

Workspace credits (balances, grants, deductions priced from recorded costs
and the low-balance alert) are a hosted-service concern: plans, billing and
quota belong to the cloud control plane, which grants a runtime what it may
spend through entitlements. Community keeps budgets, which govern spend in
the currency costs are recorded in, and the spend-guard contract an
extension can implement.

Revision ID: 20261209120000
Revises: 20261209110000
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261209120000"
down_revision: str | Sequence[str] | None = "20261209110000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("credit_ledger_entries")


def downgrade() -> None:
    op.create_table(
        "credit_ledger_entries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("workspace_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("credits_delta", sa.Numeric(18, 6), nullable=False),
        sa.Column("cost_entry_id", sa.String(), nullable=True),
        sa.Column("run_id", sa.String(), nullable=True),
        sa.Column("currency", sa.String(), nullable=True),
        sa.Column("amount", sa.Numeric(18, 6), nullable=True),
        sa.Column("conversion_snapshot_json", sa.JSON(), nullable=False),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "(kind = 'deduction' AND credits_delta <= 0)"
            " OR (kind = 'grant' AND credits_delta >= 0)"
            " OR kind = 'adjustment'",
            name="ck_credit_ledger_kind_sign",
        ),
        sa.CheckConstraint(
            "kind <> 'deduction' OR cost_entry_id IS NOT NULL",
            name="ck_credit_ledger_deduction_has_cost_entry",
        ),
    )
    op.create_index("uq_credit_ledger_cost_entry", "credit_ledger_entries", ["cost_entry_id"], unique=True)
    op.create_index(
        "ix_credit_ledger_scope_created", "credit_ledger_entries", ["tenant_id", "workspace_id", "created_at"]
    )
    for column in ("tenant_id", "workspace_id", "run_id", "created_at"):
        op.create_index(op.f(f"ix_credit_ledger_entries_{column}"), "credit_ledger_entries", [column])

"""Drop the product_feedbacks table.

Product feedback was an in-app issue tracker for the product itself, kept
per workspace; it is not part of running or governing agents, and run
feedback (observe) is unaffected. The module, its API and this table are
removed.

Revision ID: 20261209110000
Revises: 20261209100000
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "20261209110000"
down_revision: str | Sequence[str] | None = "20261209100000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SINGLE = ("category", "created_by", "priority", "status", "tenant_id", "workspace_id")
_COMPOSITE = {
    "ix_product_feedbacks_scope_created": ["tenant_id", "workspace_id", "created_at"],
    "ix_product_feedbacks_scope_creator": ["tenant_id", "workspace_id", "created_by"],
    "ix_product_feedbacks_scope_status_priority": ["tenant_id", "workspace_id", "status", "priority"],
}


def upgrade() -> None:
    for column in _SINGLE:
        op.drop_index(op.f(f"ix_product_feedbacks_{column}"), table_name="product_feedbacks")
    for name in _COMPOSITE:
        op.drop_index(name, table_name="product_feedbacks")
    op.drop_table("product_feedbacks")


def downgrade() -> None:
    def text(length: int) -> sqlmodel.sql.sqltypes.AutoString:
        return sqlmodel.sql.sqltypes.AutoString(length=length)

    op.create_table(
        "product_feedbacks",
        sa.Column("id", text(64), nullable=False),
        sa.Column("tenant_id", text(64), nullable=False),
        sa.Column("workspace_id", text(64), nullable=False),
        sa.Column("title", text(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("category", text(32), nullable=False),
        sa.Column("priority", text(32), nullable=False),
        sa.Column("status", text(32), nullable=False),
        sa.Column("context_json", sa.JSON(), nullable=False),
        sa.Column("created_by", text(64), nullable=False),
        sa.Column("updated_by", text(64), nullable=False),
        sa.Column("resolved_by", text(64), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in _SINGLE:
        op.create_index(
            op.f(f"ix_product_feedbacks_{column}"), "product_feedbacks", [column], unique=False
        )
    for name, columns in _COMPOSITE.items():
        op.create_index(name, "product_feedbacks", columns, unique=False)

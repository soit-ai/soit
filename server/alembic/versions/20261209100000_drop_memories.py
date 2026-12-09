"""Drop the memories table.

Agent memory was never written: nothing outside its tests created a memory,
so every recall an agent made came back empty. The module, its recall path
and this table are removed.

Revision ID: 20261209100000
Revises: 20261126120000
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "20261209100000"
down_revision: str | Sequence[str] | None = "20261126120000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEXED = ("memory_type", "tenant_id", "user_id", "workspace_id")


def upgrade() -> None:
    for column in _INDEXED:
        op.drop_index(op.f(f"ix_memories_{column}"), table_name="memories")
    op.drop_table("memories")


def downgrade() -> None:
    op.create_table(
        "memories",
        sa.Column("id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("tenant_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("workspace_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("user_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("memory_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=True),
        sa.Column("content_summary", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("vector_ref", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("tags", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in _INDEXED:
        op.create_index(op.f(f"ix_memories_{column}"), "memories", [column], unique=False)

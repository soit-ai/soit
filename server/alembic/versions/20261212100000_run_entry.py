"""Add entry to runs.

Which interface an outside caller opened a run through: the OpenAI-compatible
gateway, the Anthropic gateway, the MCP server or the tool invocation API.
Earlier runs cannot be told apart (chat runs look the same from either
gateway, tool runs from either tool entry), so they keep none.

Revision ID: 20261212100000
Revises: 20261211110000
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261212100000"
down_revision: str | Sequence[str] | None = "20261211110000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("entry", sa.String(length=32), nullable=True))
    op.create_index(op.f("ix_runs_entry"), "runs", ["entry"])


def downgrade() -> None:
    op.drop_index(op.f("ix_runs_entry"), table_name="runs")
    op.drop_column("runs", "entry")

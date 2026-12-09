"""Add session_id and end_user_id to runs.

A gateway or MCP caller may name the session a call belongs to and the
person its credential acts for; every run the call opens records both, so
one external agent's runs can be found together and attributed.

Revision ID: 20261209130000
Revises: 20261209120000
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261209130000"
down_revision: str | Sequence[str] | None = "20261209120000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("session_id", sa.String(length=128), nullable=True))
    op.add_column("runs", sa.Column("end_user_id", sa.String(length=128), nullable=True))
    op.create_index(op.f("ix_runs_session_id"), "runs", ["session_id"])
    op.create_index(op.f("ix_runs_end_user_id"), "runs", ["end_user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_runs_end_user_id"), table_name="runs")
    op.drop_index(op.f("ix_runs_session_id"), table_name="runs")
    op.drop_column("runs", "end_user_id")
    op.drop_column("runs", "session_id")

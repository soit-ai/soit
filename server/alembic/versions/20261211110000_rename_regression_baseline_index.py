"""Rename the regression report baseline index to the model's name.

The migration that added ``baseline_report_id`` named its index
``ix_regression_reports_baseline``, while the model's ``index=True`` names it
``ix_regression_reports_baseline_report_id``, so ``alembic check`` reported a
difference on every database. PostgreSQL renames the index in place.

Revision ID: 20261211110000
Revises: 20261211100000
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "20261211110000"
down_revision: str | Sequence[str] | None = "20261211100000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "regression_reports"
OLD = "ix_regression_reports_baseline"
NEW = "ix_regression_reports_baseline_report_id"


def _rename(old: str, new: str) -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f'ALTER INDEX IF EXISTS "{old}" RENAME TO "{new}"')
        return
    op.drop_index(old, table_name=TABLE)
    op.create_index(new, TABLE, ["baseline_report_id"])


def upgrade() -> None:
    _rename(OLD, NEW)


def downgrade() -> None:
    _rename(NEW, OLD)

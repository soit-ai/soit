"""Add allowed_secrets_json to api_keys.

The secret ids a key may name in tool arguments it sends to the tools API.
Until now any caller of the tools API or the MCP server could reference any
secret of its workspace; existing keys keep none, so such references are
refused until a workspace owner or admin lists the secrets on the key.

Revision ID: 20261212110000
Revises: 20261212100000
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261212110000"
down_revision: str | Sequence[str] | None = "20261212100000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("allowed_secrets_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("api_keys", "allowed_secrets_json")

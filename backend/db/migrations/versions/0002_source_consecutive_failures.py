"""Add consecutive_failures counter to sources table.

Revision ID: 0002_source_consecutive_failures
Revises: 0001_initial_schema
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_source_consecutive_failures"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add consecutive_failures column to sources."""
    op.add_column(
        "sources",
        sa.Column(
            "consecutive_failures",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    """Remove consecutive_failures column from sources."""
    op.drop_column("sources", "consecutive_failures")

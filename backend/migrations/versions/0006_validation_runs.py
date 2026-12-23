"""validation_runs: metrics and chosen thresholds of each validation run

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "validation_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("league", sa.Text(), nullable=False),
        sa.Column("game_patch", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("listings_used", sa.Integer(), nullable=False),
        sa.Column("tune_days", postgresql.JSONB(), nullable=False),
        sa.Column("test_days", postgresql.JSONB(), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),  # grids, caps, drop counts
        sa.Column("classes", postgresql.JSONB(), nullable=False),  # per class: metrics, status
        sa.Column("thresholds", postgresql.JSONB(), nullable=False),  # passed classes only
    )
    op.create_index(
        "ix_validation_runs_league_created", "validation_runs", ["league", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_validation_runs_league_created", table_name="validation_runs")
    op.drop_table("validation_runs")

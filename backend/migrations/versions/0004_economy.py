"""poe.ninja economy tables

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "economy_rates",
        sa.Column("league", sa.Text(), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("divine_chaos", sa.Double()),
        sa.Column("rates", postgresql.JSONB()),  # every currency's chaos equivalent
        sa.Column(
            "fetched_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "economy_items",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("league", sa.Text(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),  # the poe.ninja type, e.g. BaseType
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("base_type", sa.Text()),
        sa.Column("variant", sa.Text()),
        sa.Column("ilvl", sa.Integer()),
        sa.Column("influence", sa.Text()),
        sa.Column("links", sa.Integer()),
        sa.Column("corrupted", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("chaos", sa.Double(), nullable=False),
        sa.Column("listing_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_economy_items_league_day_kind", "economy_items", ["league", "day", "kind"])


def downgrade() -> None:
    op.drop_index("ix_economy_items_league_day_kind", table_name="economy_items")
    op.drop_table("economy_items")
    op.drop_table("economy_rates")

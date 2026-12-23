"""validation: trade listings and nightly counters

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trade_listings",
        sa.Column("id", sa.Text(), primary_key=True),  # the trade site's listing/result id
        sa.Column("league", sa.Text(), nullable=False),
        sa.Column("item_class", sa.Text(), nullable=False),  # patch item class key
        sa.Column("bucket", sa.Text(), nullable=False),  # price bucket the sample came from
        sa.Column("base_type", sa.Text()),
        sa.Column("ilvl", sa.Integer()),
        sa.Column("price_amount", sa.Double()),
        sa.Column("price_currency", sa.Text()),
        sa.Column("indexed_at", sa.DateTime(timezone=True)),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("delisted_at", sa.DateTime(timezone=True)),  # rough "sold" signal
        sa.Column("last_checked", sa.DateTime(timezone=True), nullable=False),
        sa.Column("account_hash", sa.Text()),  # HMAC of the account name; never the name itself
        sa.Column("item", sa.LargeBinary(), nullable=False),  # gzip JSON of the item, no account
    )
    op.create_index("ix_trade_listings_league_seen", "trade_listings", ["league", "first_seen"])
    op.create_index(
        "ix_trade_listings_open",
        "trade_listings",
        ["league", "last_checked"],
        postgresql_where=sa.text("delisted_at IS NULL"),
    )
    op.create_table(
        "validation_nights",
        sa.Column("night", sa.Date(), primary_key=True),  # local calendar date; one cap for all
        sa.Column("searches", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fetches", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_table("validation_nights")
    op.drop_index("ix_trade_listings_open", table_name="trade_listings")
    op.drop_index("ix_trade_listings_league_seen", table_name="trade_listings")
    op.drop_table("trade_listings")

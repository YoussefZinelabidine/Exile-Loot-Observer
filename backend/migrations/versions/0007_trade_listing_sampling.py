"""trade_listings: sampling context and first asking price (for the evaluation)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    ("bucket_min", sa.Double()),  # chaos, the price bucket's lower end
    ("bucket_max", sa.Double()),  # chaos, upper end (null = open)
    ("bucket_total", sa.Integer()),  # `total` of the search that first returned the listing
    ("bucket_sampled", sa.Integer()),  # ids fetched from that search
    ("first_price_amount", sa.Double()),  # asking price when first seen; never overwritten
    ("first_price_currency", sa.Text()),
)


def upgrade() -> None:
    for name, type_ in _COLUMNS:
        op.add_column("trade_listings", sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("trade_listings", name)

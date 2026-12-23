"""data_versions: add the rolled_back status

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-29
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_data_versions_status"


def upgrade() -> None:
    op.drop_constraint(NAME, "data_versions", type_="check")
    op.create_check_constraint(
        NAME, "data_versions", "status IN ('staged', 'active', 'rejected', 'rolled_back')"
    )


def downgrade() -> None:
    op.drop_constraint(NAME, "data_versions", type_="check")
    op.execute("UPDATE data_versions SET status = 'staged' WHERE status = 'rolled_back'")
    op.create_check_constraint(NAME, "data_versions", "status IN ('staged', 'active', 'rejected')")

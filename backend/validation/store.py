"""``validation_runs`` (migration 0006): own MetaData, like the trade tables."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

metadata = sa.MetaData()

validation_runs = sa.Table(
    "validation_runs",
    metadata,
    sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
    sa.Column("league", sa.Text, nullable=False),
    sa.Column("game_patch", sa.Text, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    ),
    sa.Column("listings_used", sa.Integer, nullable=False),
    sa.Column("tune_days", JSONB, nullable=False),
    sa.Column("test_days", JSONB, nullable=False),
    sa.Column("params", JSONB, nullable=False),
    sa.Column("classes", JSONB, nullable=False),
    sa.Column("thresholds", JSONB, nullable=False),
)


@dataclass
class StoredValidation:
    id: int
    created_at: datetime
    game_patch: str
    thresholds: dict[str, dict[str, Any]]  # item class -> the six thresholds


def save_run(
    session: Session,
    *,
    league: str,
    game_patch: str,
    listings_used: int,
    tune_days: list[str],
    test_days: list[str],
    params: dict[str, Any],
    classes: dict[str, Any],
    thresholds: dict[str, Any],
) -> int:
    result = session.execute(
        sa.insert(validation_runs)
        .values(
            league=league,
            game_patch=game_patch,
            listings_used=listings_used,
            tune_days=tune_days,
            test_days=test_days,
            params=params,
            classes=classes,
            thresholds=thresholds,
        )  # fmt: skip
        .returning(validation_runs.c.id)
    )
    return int(result.scalar_one())


def newest_run(session: Session, league: str, game_patch: str) -> StoredValidation | None:
    """The newest validation run of the league made for this game patch (or None)."""
    row = session.execute(
        sa.select(validation_runs)
        .where(validation_runs.c.league == league, validation_runs.c.game_patch == game_patch)
        .order_by(validation_runs.c.created_at.desc(), validation_runs.c.id.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    return StoredValidation(row.id, row.created_at, row.game_patch, dict(row.thresholds or {}))

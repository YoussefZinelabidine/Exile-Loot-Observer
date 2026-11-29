"""Which characters take part in classification and aggregation (decision P3-19)."""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import ColumnElement

from backend.common.models import Character

ACTIVE_WINDOW_DAYS = 14  # seen on the ladder within this many days of the run date


def eligible_conditions(run_date: date) -> list[ColumnElement[bool]]:
    """SQL conditions: a public character last seen on the ladder within 14 days of ``run_date``."""
    since = datetime.combine(run_date - timedelta(days=ACTIVE_WINDOW_DAYS), time.min, UTC)
    return [Character.is_public.is_(True), Character.last_seen_on_ladder >= since]

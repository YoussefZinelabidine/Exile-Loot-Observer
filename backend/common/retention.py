"""Retention for the aggregation tables (P2-B1): 14 days, by an explicit call only.

Nothing deletes by itself. ``prune_aggregates`` removes whole aggregation runs older than the
retention window; the ``ON DELETE CASCADE`` foreign keys take their ``character_builds``,
``agg_build_nodes``, ``agg_node_classes``, ``agg_base_shares`` and ``agg_mod_demand`` rows with
them. The newest complete run of each league is always kept, however old, so the snapshot
builder never loses its last good input. Raw gear, characters, leagues and natural rates are
never touched.
"""

from datetime import date, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.common.models import AggRun

RETENTION_DAYS = 14


def prune_aggregates(session: Session, today: date, keep_days: int = RETENTION_DAYS) -> int:
    """Delete aggregation runs with ``run_date < today - keep_days`` (except each league's newest
    complete run); return how many runs went."""
    if keep_days < 1:
        raise ValueError("keep_days must be at least 1")
    cutoff = today - timedelta(days=keep_days)
    newest = (
        select(AggRun.league_id, func.max(AggRun.run_date).label("run_date"))
        .where(AggRun.status == "complete")
        .group_by(AggRun.league_id)
        .subquery()
    )
    keep_ids = (
        select(AggRun.id)
        .join(
            newest,
            (AggRun.league_id == newest.c.league_id) & (AggRun.run_date == newest.c.run_date),
        )
        .where(AggRun.status == "complete")
    )
    result = session.execute(
        delete(AggRun).where(AggRun.run_date < cutoff, AggRun.id.not_in(keep_ids))
    )
    return result.rowcount or 0

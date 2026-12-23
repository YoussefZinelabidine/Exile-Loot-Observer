"""Which characters to fetch next (P2-overview question 5; owner decision P2-32 keeps this order).

Order of tasks:
1. overdue: last fetched more than 14 days ago, stalest first
2. new: never fetched (new to the ladder), best ladder rank first
3. tree retry: gear was stored but the passive tree is missing or older than the gear (only
   `get-passive-skills` is requested; no budget unit). The fetcher tries each character's tree
   at most once per UTC day, so these never starve the full fetches behind them
4. stale: last fetched more than 7 days ago, stalest first
5. experience moved since the previous ladder pull, stalest first

Why overdue comes first: it enforces the promise that no character's gear is older than 14 days,
whatever the new arrivals do to the queue. New characters follow at once so a fresh ladder is
covered quickly; stale and moved characters share what is left of the daily budget.

Only characters present in the latest ladder snapshot (public, with a plain account name) and
with status `ok` are considered; `skip_*` characters are never fetched. A character that needs
a full fetch (items then tree) gets a "full" task; a tree retry is scheduled only when no full
fetch is due.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.common.models import Character, RawGear
from backend.crawler.ladder import LadderEntry, LadderSnapshot

STALE_AFTER: Final[timedelta] = timedelta(days=7)
OVERDUE_AFTER: Final[timedelta] = timedelta(days=14)

TaskKind = Literal["full", "tree"]


@dataclass(frozen=True)
class Candidate:
    """A snapshot entry together with what the database knows about it."""

    entry: LadderEntry
    status: str
    last_fetched: datetime | None
    items_at: datetime | None
    passives_at: datetime | None

    @property
    def tree_missing(self) -> bool:
        """Gear stored, but no passive tree at least as new as the gear."""
        if self.items_at is None:
            return False
        return self.passives_at is None or self.passives_at < self.items_at


@dataclass(frozen=True)
class FetchTask:
    """One unit of work: `full` = items then tree, `tree` = tree only."""

    entry: LadderEntry
    kind: TaskKind
    bucket: int


def load_candidates(session: Session, snapshot: LadderSnapshot) -> list[Candidate]:
    """Join the snapshot's fetchable entries with their stored state."""
    entries = {e.character_id: e for e in snapshot.public_entries()}
    if not entries:
        return []
    ids = list(entries)
    chars = {
        row.id: row
        for row in session.execute(
            select(Character.id, Character.status, Character.last_fetched).where(
                Character.id.in_(ids)
            )
        )
    }
    gear: dict[tuple[str, str], datetime] = {
        (row.character_id, row.kind): row.fetched_at
        for row in session.execute(
            select(RawGear.character_id, RawGear.kind, RawGear.fetched_at).where(
                RawGear.character_id.in_(ids)
            )
        )
    }
    result = []
    for cid, entry in entries.items():
        row = chars.get(cid)
        if row is None:
            continue
        result.append(
            Candidate(
                entry=entry,
                status=row.status,
                last_fetched=row.last_fetched,
                items_at=gear.get((cid, "items")),
                passives_at=gear.get((cid, "passives")),
            )
        )
    return result


def prioritise(candidates: list[Candidate], now: datetime) -> list[FetchTask]:
    """Return the ordered task list for `candidates` at time `now`."""
    keyed: list[tuple[tuple, FetchTask]] = []
    for c in candidates:
        if c.status != "ok":
            continue
        entry = c.entry
        rank = entry.rank if entry.rank is not None else 10**9
        if c.last_fetched is not None and now - c.last_fetched > OVERDUE_AFTER:
            bucket, key = 1, (c.last_fetched, rank)
        elif c.last_fetched is None:
            bucket, key = 2, (rank, entry.character_id)
        elif now - c.last_fetched > STALE_AFTER:
            bucket, key = 4, (c.last_fetched, rank)
        elif entry.experience_moved:
            bucket, key = 5, (c.last_fetched, rank)
        elif c.tree_missing:
            keyed.append(
                (
                    (3, c.items_at, rank, entry.character_id),
                    FetchTask(entry, "tree", 3),
                )
            )
            continue
        else:
            continue
        keyed.append(((bucket, *key, entry.character_id), FetchTask(entry, "full", bucket)))
    keyed.sort(key=lambda pair: pair[0])
    return [task for _, task in keyed]

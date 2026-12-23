"""Store parsed economy data in Postgres and read it back for the daily builder."""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.common.models import EconomyItem, EconomyRate
from backend.economy.parse import UNIQUE_TYPES, CurrencyRates, ItemLine

MAX_AGE_DAYS = 7  # older economy data is not used for a daily file
KEEP_DB_DAYS = 30  # older rows are deleted after storing


def store_items(session: Session, league: str, day: date, kind: str, lines: list[ItemLine]) -> int:
    """Replace the rows of (league, day, kind). Returns the number of rows written."""
    session.execute(
        delete(EconomyItem).where(
            EconomyItem.league == league, EconomyItem.day == day, EconomyItem.kind == kind
        )
    )
    session.add_all(
        EconomyItem(
            league=league, day=day, kind=kind, name=x.name, base_type=x.base_type,
            variant=x.variant, ilvl=x.ilvl, influence=x.influence, links=x.links,
            corrupted=x.corrupted, chaos=x.chaos, listing_count=x.listing_count,
        )
        for x in lines
    )  # fmt: skip
    session.flush()
    return len(lines)


def store_rates(session: Session, league: str, day: date, rates: CurrencyRates) -> None:
    row = session.get(EconomyRate, (league, day))
    if row is None:
        row = EconomyRate(league=league, day=day)
        session.add(row)
    row.divine_chaos = rates.divine_chaos
    row.rates = rates.rates
    row.fetched_at = func.now()
    session.flush()


def prune_db(session: Session, league: str, today: date) -> None:
    """Delete economy rows of ``league`` older than 30 days."""
    cutoff = today - timedelta(days=KEEP_DB_DAYS)
    session.execute(
        delete(EconomyItem).where(EconomyItem.league == league, EconomyItem.day < cutoff)
    )
    session.execute(
        delete(EconomyRate).where(EconomyRate.league == league, EconomyRate.day < cutoff)
    )


@dataclass
class EconomyData:
    """What the daily builder needs: the newest rows of each kind on or before the run date."""

    divine_chaos: float | None
    base_types: list[EconomyItem]
    uniques: list[EconomyItem]  # every Unique* kind
    cluster_jewels: list[EconomyItem]


def load_economy(session: Session, league: str, run_date: date) -> EconomyData | None:
    """Newest economy day <= ``run_date`` (and at most 7 days old), per kind; None if none."""
    oldest = run_date - timedelta(days=MAX_AGE_DAYS)

    def newest_day(kind: str) -> date | None:
        return session.scalar(
            select(func.max(EconomyItem.day)).where(
                EconomyItem.league == league,
                EconomyItem.kind == kind,
                EconomyItem.day <= run_date,  # never use prices from after the run date
                EconomyItem.day >= oldest,
            )
        )

    def rows(kinds: list[str]) -> list[EconomyItem]:
        out: list[EconomyItem] = []
        for kind in kinds:
            day = newest_day(kind)
            if day is not None:
                out += session.scalars(
                    select(EconomyItem).where(
                        EconomyItem.league == league,
                        EconomyItem.kind == kind,
                        EconomyItem.day == day,
                    )
                )
        return out

    divine = session.scalar(
        select(EconomyRate.divine_chaos)
        .where(
            EconomyRate.league == league,
            EconomyRate.day <= run_date,
            EconomyRate.day >= oldest,
            EconomyRate.divine_chaos.is_not(None),
        )
        .order_by(EconomyRate.day.desc())
        .limit(1)
    )
    data = EconomyData(
        divine_chaos=divine,
        base_types=rows(["BaseType"]),
        uniques=rows(list(UNIQUE_TYPES)),
        cluster_jewels=rows(["ClusterJewel"]),
    )
    if divine is None and not (data.base_types or data.uniques or data.cluster_jewels):
        return None
    return data

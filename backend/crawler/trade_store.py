"""Storage for the validation job (migration 0005): listings and nightly request counters.

Plain SQLAlchemy Core tables on their own MetaData (the job is crawler-owned; the ORM models in
`backend.common.models` are untouched). The seller's account name is never stored: only an HMAC
hash made with the same salt helper as for characters.
"""

from datetime import date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.common.models import hash_account_name
from backend.crawler.trade import Listing

metadata = sa.MetaData()

trade_listings = sa.Table(
    "trade_listings",
    metadata,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("league", sa.Text, nullable=False),
    sa.Column("item_class", sa.Text, nullable=False),
    sa.Column("bucket", sa.Text, nullable=False),
    sa.Column("base_type", sa.Text),
    sa.Column("ilvl", sa.Integer),
    sa.Column("price_amount", sa.Double),
    sa.Column("price_currency", sa.Text),
    sa.Column("indexed_at", sa.DateTime(timezone=True)),
    sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
    sa.Column("seen_count", sa.Integer, nullable=False),
    sa.Column("delisted_at", sa.DateTime(timezone=True)),
    sa.Column("last_checked", sa.DateTime(timezone=True), nullable=False),
    sa.Column("account_hash", sa.Text),
    sa.Column("item", sa.LargeBinary, nullable=False),
    # sampling context, set when first stored from a bucket search and never overwritten
    sa.Column("bucket_min", sa.Double),
    sa.Column("bucket_max", sa.Double),
    sa.Column("bucket_total", sa.Integer),
    sa.Column("bucket_sampled", sa.Integer),
    # asking price at the first sighting, never overwritten
    sa.Column("first_price_amount", sa.Double),
    sa.Column("first_price_currency", sa.Text),
)

validation_nights = sa.Table(
    "validation_nights",
    metadata,
    sa.Column("night", sa.Date, primary_key=True),
    sa.Column("searches", sa.Integer, nullable=False),
    sa.Column("fetches", sa.Integer, nullable=False),
)

RECHECK_MAX_AGE = timedelta(days=7)
KEEP_LISTINGS = timedelta(days=60)
# Domain separation: a seller's hash here never equals the same person's character hash.
ACCOUNT_HASH_PREFIX = "trade:"


def night_counts(session: Session, night: date) -> tuple[int, int]:
    """Requests already sent on this local night (all leagues share the one cap)."""
    row = session.execute(
        sa.select(validation_nights.c.searches, validation_nights.c.fetches).where(
            validation_nights.c.night == night
        )
    ).first()
    return (row.searches, row.fetches) if row else (0, 0)


def save_night_counts(session: Session, night: date, searches: int, fetches: int) -> None:
    stmt = insert(validation_nights).values(night=night, searches=searches, fetches=fetches)
    stmt = stmt.on_conflict_do_update(
        index_elements=[validation_nights.c.night],
        set_={
            "searches": sa.func.greatest(validation_nights.c.searches, stmt.excluded.searches),
            "fetches": sa.func.greatest(validation_nights.c.fetches, stmt.excluded.fetches),
        },
    )
    session.execute(stmt)
    session.commit()


def save_listing(
    session: Session,
    listing: Listing,
    *,
    league: str,
    item_class: str,
    bucket: str,
    now: datetime,
    salt: str,
    bucket_min: float | None = None,
    bucket_max: float | None = None,
    bucket_total: int | None = None,
    bucket_sampled: int | None = None,
) -> bool:
    """Insert, or update an existing listing as seen again. Returns True when it was new.
    `seen_count` grows at most once per calendar day (UTC). The `bucket_*` values and the first
    price are written only on insert; later sightings update the current price only."""
    account_hash = (
        hash_account_name(ACCOUNT_HASH_PREFIX + listing.account_name, salt)
        if listing.account_name
        else None
    )
    existing = session.execute(
        sa.select(trade_listings.c.last_seen, trade_listings.c.seen_count).where(
            trade_listings.c.id == listing.id
        )
    ).first()
    if existing is None:
        session.execute(
            sa.insert(trade_listings).values(
                id=listing.id,
                league=league,
                item_class=item_class,
                bucket=bucket,
                base_type=listing.base_type,
                ilvl=listing.ilvl,
                price_amount=listing.price_amount,
                price_currency=listing.price_currency,
                indexed_at=listing.indexed_at,
                first_seen=now,
                last_seen=now,
                seen_count=1,
                last_checked=now,
                account_hash=account_hash,
                item=listing.item_gz,
                bucket_min=bucket_min,
                bucket_max=bucket_max,
                bucket_total=bucket_total,
                bucket_sampled=bucket_sampled,
                first_price_amount=listing.price_amount,
                first_price_currency=listing.price_currency,
            )
        )
        return True
    again = existing.last_seen.date() != now.date()
    session.execute(
        sa.update(trade_listings)
        .where(trade_listings.c.id == listing.id)
        .values(
            last_seen=now,
            last_checked=now,
            seen_count=existing.seen_count + (1 if again else 0),
            delisted_at=None,
            price_amount=listing.price_amount,
            price_currency=listing.price_currency,
            item=listing.item_gz,
        )
    )
    return False


def recheck_candidates(
    session: Session, league: str, *, now: datetime, checked_before: datetime, limit: int
) -> list[str]:
    """Open listings first seen in the last 7 days, least recently checked first."""
    rows = session.execute(
        sa.select(trade_listings.c.id)
        .where(
            trade_listings.c.league == league,
            trade_listings.c.delisted_at.is_(None),
            trade_listings.c.first_seen >= now - RECHECK_MAX_AGE,
            trade_listings.c.last_checked < checked_before,
        )
        .order_by(trade_listings.c.last_checked, trade_listings.c.id)
        .limit(limit)
    )
    return [r.id for r in rows]


def mark_delisted(session: Session, ids: list[str], now: datetime) -> None:
    session.execute(
        sa.update(trade_listings)
        .where(trade_listings.c.id.in_(ids), trade_listings.c.delisted_at.is_(None))
        .values(delisted_at=now, last_checked=now)
    )


def delete_old_listings(session: Session, now: datetime) -> int:
    """Retention: listings last seen more than 60 days ago."""
    result = session.execute(
        sa.delete(trade_listings).where(trade_listings.c.last_seen < now - KEEP_LISTINGS)
    )
    return int(result.rowcount or 0)


def delete_league_listings(session: Session, league: str) -> int:
    result = session.execute(sa.delete(trade_listings).where(trade_listings.c.league == league))
    return int(result.rowcount or 0)

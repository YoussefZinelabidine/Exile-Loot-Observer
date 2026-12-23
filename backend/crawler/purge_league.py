"""Manual purge of one league's crawl data.

    python -m backend.crawler.purge_league --league <id> --confirm

Deletes that league's characters, their raw gear and its validation trade listings (the
`leagues` row is kept). For the owner only: no code path may import or call this module (a
test checks that). Without `--confirm` it only reports what it would delete.
"""

import argparse
import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.common.models import Character, League, RawGear
from backend.crawler.logsetup import configure_logging

logger = logging.getLogger(__name__)


def count_league(session: Session, league_id: str) -> tuple[int, int]:
    """Return `(characters, raw_gear rows)` stored for the league."""
    chars = session.scalar(
        select(func.count()).select_from(Character).where(Character.league_id == league_id)
    )
    gear = session.scalar(
        select(func.count())
        .select_from(RawGear)
        .where(
            RawGear.character_id.in_(select(Character.id).where(Character.league_id == league_id))
        )
    )
    return int(chars or 0), int(gear or 0)


def purge_league(session: Session, league_id: str) -> tuple[int, int]:
    """Delete the league's raw gear and characters; return the deleted `(characters, gear)`."""
    char_ids = select(Character.id).where(Character.league_id == league_id)
    gear = session.execute(delete(RawGear).where(RawGear.character_id.in_(char_ids))).rowcount
    chars = session.execute(delete(Character).where(Character.league_id == league_id)).rowcount
    from backend.crawler.trade_store import delete_league_listings

    listings = delete_league_listings(session, league_id)
    session.commit()
    logger.warning(
        "Purged league %s: %d characters, %d raw gear rows, %d trade listings",
        league_id,
        chars,
        gear,
        listings,
    )
    return int(chars), int(gear)


def main(
    argv: Sequence[str] | None = None,
    *,
    session_factory: Callable[[], AbstractContextManager[Session]] | None = None,
) -> int:
    """Command-line entry point. Returns the exit code."""
    parser = argparse.ArgumentParser(description="Delete one league's characters and raw gear.")
    parser.add_argument("--league", required=True, help="league id to purge")
    parser.add_argument("--confirm", action="store_true", help="really delete (else dry run)")
    parser.add_argument(
        "--force", action="store_true", help="allow purging the league that is currently crawled"
    )
    args = parser.parse_args(argv)
    configure_logging("INFO")
    if session_factory is None:
        from backend.common.db import session_scope

        session_factory = session_scope
    with session_factory() as session:
        chars, gear = count_league(session, args.league)
        league = session.get(League, args.league)
        is_current = league is not None and league.is_current
        if is_current and args.confirm and not args.force:
            print(
                f"Refusing: {args.league} is the league being crawled. "
                "End it first (a new league appears) or add --force.",
            )
            return 2
        if not args.confirm:
            print(
                f"Dry run: league {args.league} has {chars} characters and {gear} raw gear rows. "
                "Add --confirm to delete them."
                + (" It is the current league; --force is also needed." if is_current else "")
            )
            return 0
        chars, gear = purge_league(session, args.league)
    print(f"Deleted {chars} characters and {gear} raw gear rows of league {args.league}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

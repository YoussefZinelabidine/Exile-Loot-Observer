"""Economy import: download (cached), parse, store.

    python -m backend.economy --league <id>

Exit codes: 0 stored something (or reused), 1 nothing usable, 2 not configured. The nightly
pipeline calls ``run_economy_step``, which never raises.
"""

import argparse
import logging
import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy.orm import Session

from backend.economy.download import CURRENCY_TYPE, FetchResult, fetch_league, make_client
from backend.economy.parse import ITEM_TYPES, parse_currency, parse_items
from backend.economy.store import prune_db, store_items, store_rates
from backend.importers.errors import MissingContactInfoError
from backend.importers.http import build_data_user_agent

logger = logging.getLogger(__name__)
SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass
class EconomyResult:
    stored: dict[str, int] = field(default_factory=dict)  # type -> rows (currency: rate count)
    fetch: FetchResult = field(default_factory=FetchResult)

    @property
    def ok(self) -> bool:
        return bool(self.stored)


def run_economy(
    session_scope: SessionFactory,
    league: str,
    data_dir: Path,
    client: httpx.Client | None,
    *,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> EconomyResult:
    now = now or datetime.now(UTC)
    fetch = fetch_league(data_dir, league, client, now=now, sleep=sleep, monotonic=monotonic)
    result = EconomyResult(fetch=fetch)
    with session_scope() as session:
        for economy_type, cached in fetch.files.items():
            if economy_type == CURRENCY_TYPE:
                rates = parse_currency(cached.payload)
                store_rates(session, league, cached.day, rates)
                result.stored[economy_type] = len(rates.rates)
            elif economy_type in ITEM_TYPES:
                lines = parse_items(economy_type, cached.payload)
                result.stored[economy_type] = store_items(
                    session, league, cached.day, economy_type, lines
                )
        prune_db(session, league, now.date())
    return result


def make_economy_client(settings) -> httpx.Client | None:
    """A client with the poe.ninja User-Agent, or None when ELO_PROJECT_URL is not set."""
    try:
        agent = build_data_user_agent(
            contact_email=settings.contact_email, project_url=settings.project_url
        )
    except MissingContactInfoError:
        return None
    return make_client(agent)


def run_economy_step(session_scope: SessionFactory, league: str, settings) -> bool:
    """The pipeline step: never raises, returns whether anything is stored."""
    try:
        if settings.data_dir is None:
            return False
        client = make_economy_client(settings)
        if client is None:
            logger.info("economy: ELO_PROJECT_URL is not set; using the cache only")
        try:
            return run_economy(session_scope, league, settings.data_dir, client).ok
        finally:
            if client is not None:
                client.close()
    except Exception:
        logger.warning(
            "economy step failed; the daily file is built without new prices", exc_info=True
        )
        return False


def main(argv: list[str] | None = None) -> int:
    from backend.common.config import get_settings
    from backend.common.db import session_scope
    from backend.common.logging import setup_logging

    parser = argparse.ArgumentParser(prog="python -m backend.economy", description=__doc__)
    parser.add_argument("--league", required=True)
    args = parser.parse_args(argv)
    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.data_dir is None:
        print("ELO_DATA_DIR is not set", file=sys.stderr)
        return 2
    client = make_economy_client(settings)
    if client is None:
        print(
            "ELO_PROJECT_URL is not set: not contacting poe.ninja, using the cache", file=sys.stderr
        )
    try:
        result = run_economy(session_scope, args.league, settings.data_dir, client)
    finally:
        if client is not None:
            client.close()
    fetch = result.fetch
    print(
        f"downloaded {len(fetch.downloaded)}, failed {len(fetch.failed)}"
        + (", reused the last round (< 60 min)" if fetch.reused_recent else "")
    )
    for economy_type, count in result.stored.items():
        print(f"  {economy_type}: {count} rows (cache of {fetch.files[economy_type].day})")
    if not result.ok:
        print("nothing stored: no download and no cache", file=sys.stderr)
        return 1
    return 0

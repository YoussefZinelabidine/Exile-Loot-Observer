"""Validation trade searches: `python -m backend.crawler.validate --league <id>`.

Collects asking prices of rare items (the labels of the validation, design "Validation") from the
official trade site, overnight only. Safety, all enforced in code:

* runs only 01:00-06:00 LOCAL time: started outside the window it refuses (exit 1, no marker);
  inside, it stops at 06:00 (exit 0);
* every request goes through `SafeHttpClient`: the one shared limiter at 80 % of the trade
  policies' limits, the shared breaker (any 429 stops all jobs), the hard stop;
* hard-coded nightly caps (300 searches, 1,500 fetches; the command line can only lower them),
  counted in the database so a second start the same night continues where the first stopped;
* its own lock `ELO_DATA_DIR/validate.lock` (a crawler may run next to it: the limiter's trade
  policies are separate from the crawler's, so the limiter serialises without making either
  wait for the other; the limiter has no priority queue, so the two simply share);
* the crawler's stop marker blocks a start, and a refusal (429, hard stop, ...) writes it, exactly
  like the crawler.

Sampling (never chosen by ELO's mods): for every scored rare item class with a trade category (the
patch file's `trade_category`, from `backend.snapshot.classes`, one search per distinct category)
and each price bucket (chaos: 1-5, 5-20, 20-100, 100-500, 500+), one search sorted by price
ascending; `--per-bucket` result ids spread evenly over the result list are fetched in batches of
10. Afterwards earlier listings (first seen within 7 days) are fetched again, least recently
checked first: a listing that is gone gets `delisted_at` (a rough "sold" signal).

The `trade_listings` table is the cache: nothing is requested twice for the same purpose in one
night beyond the re-check pass. A request that is already waiting for the limiter at 06:00 may
finish a few seconds after it (the window is checked before each request). Search status is
`any` (online-only would bias the sample at night). Listings last seen over 60 days ago are
deleted at the end of each run; `purge_league` deletes a league's listings.
A start during a league changeover pause (`new-league.json`) is refused like the crawler's.

Exit codes: 0 finished (or window / cap reached), 1 refused (outside the window, stop marker, or
the safe client refused: marker written), 2 stopped after 5 failed requests in a row, 3 crashed,
4 not configured, 5 another validation job holds the lock.
"""

import argparse
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Final

from sqlalchemy.orm import Session

from backend.crawler import trade_store
from backend.crawler.clock import Clock, SleepFn, system_clock, system_sleep
from backend.crawler.constants import VALIDATION_NIGHTLY_FETCH_MAX, VALIDATION_NIGHTLY_SEARCH_MAX
from backend.crawler.endpoints import MAX_FETCH_IDS
from backend.crawler.errors import CrawlerError
from backend.crawler.http_client import SafeHttpClient
from backend.crawler.leagues import AlertFn, _default_alert
from backend.crawler.trade import (
    PRICE_BUCKETS,
    CapReached,
    OutsideWindow,
    TradeApi,
    TradeFailure,
    bucket_label,
    build_search_query,
    parse_listing,
    spread_evenly,
)

logger = logging.getLogger(__name__)

WINDOW_START: Final[time] = time(1, 0)
WINDOW_END: Final[time] = time(6, 0)
LOCK_NAME: Final[str] = "validate.lock"
DEFAULT_PER_BUCKET: Final[int] = 10
MAX_PER_BUCKET: Final[int] = 30
RECHECK_LISTINGS: Final[int] = 200
MAX_CONSECUTIVE_FAILURES: Final[int] = 5

EXIT_REFUSED: Final[int] = 1
EXIT_FAILED: Final[int] = 2
EXIT_CRASH: Final[int] = 3
EXIT_NOT_CONFIGURED: Final[int] = 4
EXIT_ALREADY_RUNNING: Final[int] = 5

SessionFactory = Callable[[], AbstractContextManager[Session]]
LocalClock = Callable[[], datetime]


def local_now() -> datetime:
    """The machine's local time (timezone-aware)."""
    return datetime.now().astimezone()


def in_window(local: datetime) -> bool:
    """01:00 <= local time < 06:00."""
    return WINDOW_START <= local.time() < WINDOW_END


def sample_categories() -> list[tuple[str, str]]:
    """(item class key, trade category) of every scored class, one per distinct category.

    Read from the item-class table that builds the patch file's `item_classes`; it knows nothing
    about mods, scores or crawled data."""
    from backend.snapshot.classes import SPECS

    seen: set[str] = set()
    result = []
    for spec in SPECS:
        if spec.scored and spec.trade_category and spec.trade_category not in seen:
            seen.add(spec.trade_category)
            result.append((spec.key, spec.trade_category))
    return result


@dataclass
class ValidationOutcome:
    searches: int = 0
    fetches: int = 0
    new_listings: int = 0
    seen_again: int = 0
    delisted: int = 0
    failures: int = 0
    stopped: str = "done"  # done | window | cap | failures
    classes_done: list[str] = field(default_factory=list)


class ValidationRunner:
    def __init__(
        self,
        *,
        client: SafeHttpClient,
        session_factory: SessionFactory,
        league: str,
        salt: str,
        per_bucket: int = DEFAULT_PER_BUCKET,
        max_searches: int = VALIDATION_NIGHTLY_SEARCH_MAX,
        max_fetches: int = VALIDATION_NIGHTLY_FETCH_MAX,
        recheck: int = RECHECK_LISTINGS,
        alert: AlertFn | None = None,
        clock: Clock = system_clock,
        sleep: SleepFn = system_sleep,
        local_clock: LocalClock = local_now,
        categories: list[tuple[str, str]] | None = None,
    ) -> None:
        if not 1 <= per_bucket <= MAX_PER_BUCKET:
            raise ValueError(f"per_bucket must be 1..{MAX_PER_BUCKET}")
        self._client = client
        self._session_factory = session_factory
        self._league = league
        self._salt = salt
        self._per_bucket = per_bucket
        self._max_searches = max_searches
        self._max_fetches = max_fetches
        self._recheck = recheck
        self._alert = alert if alert is not None else _default_alert
        self._clock = clock
        self._sleep = sleep
        self._local = local_clock
        self._categories = categories if categories is not None else sample_categories()

    def _night(self) -> date:
        return self._local().date()

    def run(self) -> ValidationOutcome:
        outcome = ValidationOutcome()
        started = self._clock()
        night = self._night()
        with self._session_factory() as session:
            searches, fetches = trade_store.night_counts(session, night)

        def persist(s: int, f: int) -> None:
            with self._session_factory() as counter_session:
                trade_store.save_night_counts(counter_session, night, s, f)

        api = TradeApi(
            self._client,
            in_window=lambda: in_window(self._local()),
            searches_used=searches,
            fetches_used=fetches,
            max_searches=self._max_searches,
            max_fetches=self._max_fetches,
            on_count=persist,
            clock=self._clock,
            sleep=self._sleep,
        )
        self._streak = 0
        try:
            with self._session_factory() as session:
                for item_class, category in self._categories:
                    for low, high in PRICE_BUCKETS:
                        try:
                            self._sample(
                                api,
                                session,
                                outcome,
                                item_class,
                                category,
                                low,
                                high,
                                bucket_label(low, high),
                            )
                            self._streak = 0
                        except TradeFailure as exc:
                            if self._failed(outcome, exc):
                                return self._finish(outcome, api)
                    outcome.classes_done.append(item_class)
                self._recheck_listings(api, session, outcome, started)
        except OutsideWindow:
            outcome.stopped = "window"
        except CapReached as exc:
            outcome.stopped = "cap"
            logger.info("Validation stopped: %s", exc)
        return self._finish(outcome, api)

    def _failed(self, outcome: ValidationOutcome, exc: Exception) -> bool:
        """Count one failed request (searches, fetches and re-checks share the streak);
        True = five in a row, the run must stop."""
        outcome.failures += 1
        self._streak += 1
        logger.warning("Validation request failed: %s", exc)
        if self._streak < MAX_CONSECUTIVE_FAILURES:
            return False
        outcome.stopped = "failures"
        self._alert(
            f"Validation stopped: {self._streak} failed trade requests in a row", level="error"
        )
        return True

    def _finish(self, outcome: ValidationOutcome, api: TradeApi) -> ValidationOutcome:
        try:  # retention: listings not seen for 60 days
            with self._session_factory() as session:
                removed = trade_store.delete_old_listings(session, self._clock())
                session.commit()
            if removed:
                logger.info("Removed %d trade listings older than 60 days", removed)
        except Exception as exc:
            logger.warning("Listing retention failed (%s)", type(exc).__name__)
        outcome.searches, outcome.fetches = api.searches, api.fetches
        logger.info(
            "validation %s: %d searches, %d fetches used tonight; %d new / %d seen again / "
            "%d delisted listings, %d failures",
            outcome.stopped,
            api.searches,
            api.fetches,
            outcome.new_listings,
            outcome.seen_again,
            outcome.delisted,
            outcome.failures,
        )
        return outcome

    def _sample(
        self,
        api: TradeApi,
        session: Session,
        outcome: ValidationOutcome,
        item_class: str,
        category: str,
        low: float,
        high: float | None,
        label: str,
    ) -> None:
        query_id, ids = api.search(self._league, build_search_query(category, low, high))
        total = api.last_total
        chosen = spread_evenly(ids, self._per_bucket)
        for start in range(0, len(chosen), MAX_FETCH_IDS):
            batch = chosen[start : start + MAX_FETCH_IDS]
            for entry in api.fetch(batch, query_id):
                listing = parse_listing(entry)
                if listing is None:
                    continue
                now = self._clock()
                is_new = trade_store.save_listing(
                    session,
                    listing,
                    league=self._league,
                    item_class=item_class,
                    bucket=label,
                    now=now,
                    salt=self._salt,
                    bucket_min=low,
                    bucket_max=high,
                    bucket_total=total,
                    bucket_sampled=len(chosen),
                )
                if is_new:
                    outcome.new_listings += 1
                else:
                    outcome.seen_again += 1
            session.commit()

    def _recheck_listings(
        self, api: TradeApi, session: Session, outcome: ValidationOutcome, started: datetime
    ) -> None:
        now = self._clock()
        ids = trade_store.recheck_candidates(
            session, self._league, now=now, checked_before=started, limit=self._recheck
        )
        for start in range(0, len(ids), MAX_FETCH_IDS):
            batch = ids[start : start + MAX_FETCH_IDS]
            try:
                result = api.fetch(batch)
            except TradeFailure as exc:
                if self._failed(outcome, exc):
                    return
                continue
            self._streak = 0
            found: set[str] = set()
            for entry in result:
                listing = parse_listing(entry)
                if listing is None:
                    continue
                found.add(listing.id)
                trade_store.save_listing(
                    session,
                    listing,
                    league=self._league,
                    item_class="",
                    bucket="",
                    now=self._clock(),
                    salt=self._salt,
                )
                outcome.seen_again += 1
            gone = [i for i in batch if i not in found]
            if gone:
                trade_store.mark_delisted(session, gone, self._clock())
                outcome.delisted += len(gone)
            session.commit()


# ---- command line ------------------------------------------------------------------------------


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m backend.crawler.validate",
        description="Overnight (01:00-06:00 local) trade-site price sampling for validation.",
    )
    parser.add_argument("--league", required=True, help="league id as the trade site names it")
    parser.add_argument("--per-bucket", type=_positive_int, default=DEFAULT_PER_BUCKET)
    parser.add_argument(
        "--max-searches",
        type=_positive_int,
        default=VALIDATION_NIGHTLY_SEARCH_MAX,
        help=f"lower the nightly search cap (hard maximum {VALIDATION_NIGHTLY_SEARCH_MAX})",
    )
    parser.add_argument(
        "--max-fetches",
        type=_positive_int,
        default=VALIDATION_NIGHTLY_FETCH_MAX,
        help=f"lower the nightly fetch cap (hard maximum {VALIDATION_NIGHTLY_FETCH_MAX})",
    )
    args = parser.parse_args(argv)
    if args.per_bucket > MAX_PER_BUCKET:
        parser.error(f"--per-bucket is at most {MAX_PER_BUCKET}")
    if args.max_searches > VALIDATION_NIGHTLY_SEARCH_MAX:
        parser.error(f"--max-searches is at most {VALIDATION_NIGHTLY_SEARCH_MAX}")
    if args.max_fetches > VALIDATION_NIGHTLY_FETCH_MAX:
        parser.error(f"--max-fetches is at most {VALIDATION_NIGHTLY_FETCH_MAX}")
    return args


def _safe_alert(message: str, level: str = "error") -> None:
    try:
        _default_alert(message, level=level)
    except Exception as exc:
        logger.warning("Alert failed (%s)", type(exc).__name__)


def main(
    argv: list[str] | None = None,
    *,
    local_clock: LocalClock = local_now,
) -> int:
    args = parse_args(argv)
    from importlib.metadata import PackageNotFoundError, version

    from backend.common.config import get_settings, require_account_hash_salt
    from backend.common.db import session_scope
    from backend.crawler.errors import MissingContactInfoError
    from backend.crawler.guard import (
        SingleInstanceLock,
        find_refusal,
        start_refused_message,
        stop_marker_reason,
        write_stop_marker,
    )
    from backend.crawler.logsetup import configure_logging
    from backend.crawler.pg_store import PostgresStateStore
    from backend.crawler.user_agent import build_user_agent

    try:
        settings = get_settings()
    except Exception as exc:
        configure_logging("INFO")
        logger.error("Validation not configured: settings invalid (%s)", type(exc).__name__)
        return EXIT_NOT_CONFIGURED
    configure_logging(settings.log_level)
    if settings.data_dir is None:
        logger.error("Validation not configured: ELO_DATA_DIR is not set")
        return EXIT_NOT_CONFIGURED
    data_dir = Path(settings.data_dir)
    try:
        salt = require_account_hash_salt(settings)
    except RuntimeError:
        logger.error("Validation not configured: ELO_ACCOUNT_HASH_SALT is not set")
        return EXIT_NOT_CONFIGURED
    try:
        app_version = version("elo-backend")
    except PackageNotFoundError:
        app_version = "0.0.0"
    try:
        build_user_agent(
            app_version, contact_email=settings.contact_email, project_url=settings.project_url
        )
    except MissingContactInfoError:
        logger.error("Validation not configured: contact email and project URL are required")
        return EXIT_NOT_CONFIGURED

    reason = stop_marker_reason(data_dir)
    if reason is not None:
        message = start_refused_message(reason).replace("crawler start", "validation start")
        logger.error(message)
        _safe_alert(message)
        return EXIT_REFUSED
    if not in_window(local_clock()):
        logger.error("Validation refused: it runs only 01:00-06:00 local time")
        return EXIT_REFUSED
    from backend.crawler.monitor import pause_reason

    pause = pause_reason(data_dir, datetime.now(UTC))
    if pause is not None:
        logger.error("Validation refused: %s", pause)
        return EXIT_REFUSED
    lock = SingleInstanceLock(data_dir / LOCK_NAME)
    if not lock.acquire():
        logger.error("Another validation job is running (lock %s)", data_dir / LOCK_NAME)
        return EXIT_ALREADY_RUNNING
    store = None
    client = None
    try:
        store = PostgresStateStore.from_settings(settings)
        client = SafeHttpClient.create(
            store,
            version=app_version,
            contact_email=settings.contact_email,
            project_url=settings.project_url,
        )
        runner = ValidationRunner(
            client=client,
            session_factory=session_scope,
            league=args.league,
            salt=salt,
            per_bucket=args.per_bucket,
            max_searches=args.max_searches,
            max_fetches=args.max_fetches,
            local_clock=local_clock,
        )
        outcome = runner.run()
        stop = client.local_stop_active()
        if stop is not None:  # the run swallowed nothing, but a stop is in force: shared marker
            write_stop_marker(data_dir, f"validation ended with a {stop}", alert=_safe_alert)
            return EXIT_REFUSED
        return EXIT_FAILED if outcome.stopped == "failures" else 0
    except KeyboardInterrupt:
        stop = client.local_stop_active() if client is not None else None
        if stop is not None:
            write_stop_marker(data_dir, f"validation stopped with a {stop}", alert=_safe_alert)
            return EXIT_REFUSED
        return 0
    except CrawlerError as exc:
        logger.error("Validation refused, stopping: %s", exc)
        write_stop_marker(
            data_dir, f"validation stopped by a refusal ({type(exc).__name__})", alert=_safe_alert
        )
        return EXIT_REFUSED
    except Exception as exc:
        refusal = find_refusal(exc)
        if refusal is not None:
            logger.error("Validation refused, stopping: %s", refusal)
            write_stop_marker(
                data_dir,
                f"validation stopped by a refusal ({type(refusal).__name__})",
                alert=_safe_alert,
            )
            return EXIT_REFUSED
        stop = client.local_stop_active() if client is not None else None
        if stop is not None:
            write_stop_marker(data_dir, f"validation crashed with a {stop}", alert=_safe_alert)
            return EXIT_REFUSED
        logger.error("Validation crashed (%s): %s", type(exc).__name__, exc)
        _safe_alert(f"validation crashed: {type(exc).__name__}")
        return EXIT_CRASH
    finally:
        for closer in (client.close if client else None, store.close if store else None):
            if closer is not None:
                try:
                    closer()
                except Exception as exc:
                    logger.warning("Close failed (%s)", type(exc).__name__)
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())

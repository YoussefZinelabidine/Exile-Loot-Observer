"""The crawler process: `python -m backend.crawler.run`.

One long-running process. On start it reads the league list and pulls the ladder first, then
repeats every 3 hours. Character fetching (P2-C2) runs in the same process between pulls: it
plugs into `on_snapshot` below. Any refusal from the safe client (breaker, hard stop, budget,
rate limit, unknown endpoint, missing contact info) ends the run cleanly; nothing retries around
the client.

First run with caps (they can only lower usage; the daily budget, limiter, breaker and hard
stop still apply first):

    python -m backend.crawler.run --max-cycles 1 --max-characters 200

`--max-cycles N` stops after N cycles. `--max-characters N` stops fetching once this process has
fetched N characters in total (one character = get-items + get-passive-skills, as the daily
budget counts it; a tree-only retry also counts as one). The current cycle finishes normally and
the process exits 0. With no flags the behaviour is unchanged.

Exit codes:
  0  stopped by `max_cycles`, `max_characters` or Ctrl+C.
  1  stopped by a refusal (never restart it automatically), or a start refused because the stop
     marker exists. A refusal hidden behind another error (found in the exception's cause/context
     chain) also counts. On exit 1 the stop marker `ELO_DATA_DIR/crawler-stopped.txt` is written
     (reason and UTC time). While it exists no start is allowed (this process or the supervisor);
     only the owner deletes it, after checking the log. On Windows a process ended from Task
     Manager exits 1, so it counts as a refusal too: not restarted, marker written (safe side).
  3  crashed (any other uncaught error, e.g. the database is unreachable): logged (type and
     message only), error alert "crawler crashed: <type>", fail closed.
  4  not configured (settings invalid, ELO_DATA_DIR, account-hash salt, contact email or project
     URL missing): alert, no marker, not restarted. Only these explicit checks give 4.
  5  another crawler already holds `ELO_DATA_DIR/crawler.lock`: alert, no marker.
The supervisor (`python -m backend.crawler.supervise`) restarts only 3 and other unexpected codes,
never 0, 1, 4 or 5; under systemd the equivalent is `RestartPreventExitStatus=0 1 4 5`.
"""

import argparse
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import httpx
from sqlalchemy.orm import Session

from backend.crawler.clock import Clock, SleepFn, system_clock, system_sleep
from backend.crawler.errors import CrawlerError, MissingContactInfoError, UnexpectedResponseError
from backend.crawler.fetcher import CharacterFetcher, FetchOutcome
from backend.crawler.guard import (
    SingleInstanceLock,
    start_refused_message,
    stop_marker_reason,
    write_stop_marker,
)
from backend.crawler.http_client import SafeHttpClient
from backend.crawler.ladder import LadderSnapshot, pull_ladder
from backend.crawler.leagues import (
    AlertFn,
    LeagueChangeoverWait,
    LeaguePickError,
    _default_alert,
    fetch_leagues,
    pick_league,
    sync_leagues,
)
from backend.crawler.logsetup import configure_logging
from backend.crawler.user_agent import build_user_agent

logger = logging.getLogger(__name__)

__all__ = ["CrawlRunner", "CycleResult", "configure_logging", "main"]

LADDER_INTERVAL: Final[timedelta] = timedelta(hours=3)
MAX_UNEXPECTED_CYCLES: Final[int] = 3
MAX_FETCH_STOP_CYCLES: Final[int] = 3
LOCK_NAME: Final[str] = "crawler.lock"

EXIT_REFUSAL: Final[int] = 1
EXIT_CRASH: Final[int] = 3
EXIT_NOT_CONFIGURED: Final[int] = 4
EXIT_ALREADY_RUNNING: Final[int] = 5

PAUSE_CHECK_EVERY: Final[timedelta] = timedelta(minutes=15)
PAUSE_LOG_EVERY: Final[timedelta] = timedelta(hours=1)

SnapshotHook = Callable[[LadderSnapshot], None]
SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True)
class CycleResult:
    """Outcome of one cycle. `stop` means the whole run must end."""

    stop: bool
    reason: str
    snapshot: LadderSnapshot | None = None
    fetch: FetchOutcome | None = None
    unexpected: bool = False
    fetch_stopped: bool = False


class CrawlRunner:
    """Runs the league check + ladder pull cycle."""

    def __init__(
        self,
        *,
        client: SafeHttpClient,
        session_factory: SessionFactory,
        salt: str,
        fetcher: CharacterFetcher | None = None,
        on_snapshot: SnapshotHook | None = None,
        alert: AlertFn | None = None,
        clock: Clock = system_clock,
        sleep: SleepFn = system_sleep,
        interval: timedelta = LADDER_INTERVAL,
        max_unexpected_cycles: int = MAX_UNEXPECTED_CYCLES,
        max_fetch_stop_cycles: int = MAX_FETCH_STOP_CYCLES,
        max_characters: int | None = None,
        data_dir: Path | None = None,
    ) -> None:
        if max_characters is not None and max_characters < 1:
            raise ValueError("max_characters must be at least 1")
        self._client = client
        self._session_factory = session_factory
        self._salt = salt
        # After each ladder pull the fetcher spends the budget on that snapshot until the next
        # pull is due. `on_snapshot` is an extra hook that runs before the fetcher (tests).
        self._fetcher = fetcher
        self._on_snapshot = on_snapshot
        self._alert = alert or _default_alert
        self._clock = clock
        self._sleep = sleep
        self._interval = interval
        self._max_unexpected = max_unexpected_cycles
        self._unexpected_streak = 0
        self._max_fetch_stops = max_fetch_stop_cycles
        self._fetch_stop_streak = 0
        self._max_characters = max_characters
        self._characters_fetched = 0
        # With a data dir the league list comes from the monitor's 6 h cache when fresh.
        self._data_dir = data_dir
        # After an unexpected response (e.g. a malformed ladder page) the next leagues read
        # ignores the 6 h cache (it still goes through the limiter).
        self._bypass_cache = False

    def _cap_reached(self) -> bool:
        return self._max_characters is not None and self._characters_fetched >= self._max_characters

    def run_cycle(self) -> CycleResult:
        """One cycle: leagues -> pick -> sync -> (if allowed) ladder pull -> character fetching."""
        started = self._clock()
        fetch_outcome: FetchOutcome | None = None
        try:
            if self._data_dir is not None:
                from backend.crawler.monitor import read_leagues

                leagues, _ = read_leagues(
                    self._client, self._data_dir, started, bypass_cache=self._bypass_cache
                )
                self._bypass_cache = False
            else:
                leagues = fetch_leagues(self._client)
            picked = pick_league(leagues, started)
            if picked.current is not True:
                self._alert(
                    f"League {picked.id} is not marked current by GGG; crawling continues",
                    level="warning",
                )
            with self._session_factory() as session:
                state = sync_leagues(session, picked, now=self._clock(), alert=self._alert)
                if not state.can_crawl:
                    logger.info(
                        "League %s is in its start pause until %s; not crawling",
                        state.league_id,
                        state.crawl_allowed_from.isoformat(),
                    )
                    return CycleResult(False, "league start pause")
                snapshot = pull_ladder(
                    self._client, session, state.league_id, salt=self._salt, clock=self._clock
                )
            if self._on_snapshot is not None:
                self._on_snapshot(snapshot)
            if self._fetcher is not None:
                remaining = (
                    None
                    if self._max_characters is None
                    else self._max_characters - self._characters_fetched
                )
                fetch_outcome = self._fetcher.fetch(
                    snapshot, deadline=started + self._interval, max_characters=remaining
                )
                self._characters_fetched += fetch_outcome.attempted
        except LeagueChangeoverWait as exc:
            logger.info("Waiting for the new league: %s", exc)
            return CycleResult(False, "league changeover wait")
        except LeaguePickError as exc:
            self._alert(f"League pick failed, crawler stopped: {exc}", level="error")
            return CycleResult(True, f"league pick: {exc}")
        except UnexpectedResponseError as exc:
            self._bypass_cache = True
            self._alert(f"Unexpected GGG response, cycle abandoned: {exc}", level="warning")
            return CycleResult(False, f"unexpected response: {exc}", unexpected=True)
        except httpx.HTTPError as exc:
            logger.warning("Network error, cycle abandoned (%s)", type(exc).__name__)
            return CycleResult(False, f"network error: {type(exc).__name__}")
        except CrawlerError as exc:
            # Breaker, hard stop, budget, 429, policy/endpoint refusal, missing contact info.
            logger.error("Crawler refused, stopping the run: %s", exc)
            return CycleResult(True, f"refused: {type(exc).__name__}: {exc}")
        return CycleResult(
            False,
            "ok",
            snapshot,
            fetch_outcome,
            fetch_stopped=fetch_outcome is not None and fetch_outcome.failure_streak_stop,
        )

    def run_forever(self, *, max_cycles: int | None = None) -> int:
        """Run cycles until a refusal (exit code 1) or `max_cycles` / the character cap (exit 0)."""
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            started = self._clock()
            result = self.run_cycle()
            cycles += 1
            logger.info("Cycle %d finished: %s", cycles, result.reason)
            if result.stop:
                return 1
            self._unexpected_streak = self._unexpected_streak + 1 if result.unexpected else 0
            if result.fetch_stopped:
                self._fetch_stop_streak += 1
            elif result.fetch is not None:
                self._fetch_stop_streak = 0  # a fetch ran without the 5-failure stop
            if self._fetch_stop_streak >= self._max_fetch_stops:
                self._alert(
                    f"Crawler stopped: {self._fetch_stop_streak} cycles in a row ended with "
                    "5 failed character requests",
                    level="error",
                )
                return 1
            if self._unexpected_streak >= self._max_unexpected:
                self._alert(
                    f"Crawler stopped: {self._unexpected_streak} cycles in a row ended with an "
                    "unexpected GGG response",
                    level="error",
                )
                return 1
            if self._cap_reached():
                logger.info(
                    "Character cap reached (%d of %d); stopping",
                    self._characters_fetched,
                    self._max_characters,
                )
                return 0
            if max_cycles is not None and cycles >= max_cycles:
                break
            wait = (started + self._interval - self._clock()).total_seconds()
            if wait > 0:
                self._sleep(wait)
        return 0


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
        prog="python -m backend.crawler.run", description="Run the ELO crawler."
    )
    parser.add_argument("--max-cycles", type=_positive_int, default=None, metavar="N")
    parser.add_argument("--max-characters", type=_positive_int, default=None, metavar="N")
    return parser.parse_args(argv)


def _run(args: argparse.Namespace, settings: Any, app_version: str, holder: dict[str, Any]) -> int:
    """Build the production objects from the settings and run until stopped."""
    from backend.common.config import require_account_hash_salt
    from backend.common.db import session_scope
    from backend.crawler.pg_store import PostgresStateStore

    store = PostgresStateStore.from_settings(settings)
    client: SafeHttpClient | None = None
    try:
        client = SafeHttpClient.create(
            store,
            version=app_version,
            contact_email=settings.contact_email,
            project_url=settings.project_url,
        )
        holder["client"] = client  # so a crash exit can read its in-memory stop state
        runner = CrawlRunner(
            client=client,
            session_factory=session_scope,
            salt=require_account_hash_salt(settings),
            fetcher=CharacterFetcher(client=client, session_factory=session_scope),
            max_characters=args.max_characters,
            data_dir=Path(settings.data_dir) if settings.data_dir is not None else None,
        )
        return runner.run_forever(max_cycles=args.max_cycles)
    finally:
        # A failing close must not replace the run's outcome (e.g. a refusal exit code).
        for closer in (client.close if client is not None else None, store.close):
            if closer is None:
                continue
            try:
                closer()
            except Exception as exc:
                logger.warning("Close failed (%s)", type(exc).__name__)


def _find_refusal(exc: BaseException) -> CrawlerError | None:
    """The first CrawlerError in the exception's __cause__/__context__ chain (cycle-safe)."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, CrawlerError):
            return current
        for link in (current.__cause__, current.__context__):
            if link is not None:
                pending.append(link)
    return None


def _safe_alert(message: str, level: str = "error") -> None:
    try:
        _default_alert(message, level=level)
    except Exception as exc:  # an alert failure must not hide what happened
        logger.warning("Alert failed (%s)", type(exc).__name__)


def _not_configured(message: str) -> int:
    logger.error("Crawler not configured: %s", message)
    _safe_alert(f"crawler not configured: {message}")
    return EXIT_NOT_CONFIGURED


def main(argv: list[str] | None = None) -> int:
    """Run until stopped. Exit codes: 0 done/Ctrl+C, 1 refusal, 3 crash, 4 not configured,
    5 another crawler is running (see the module docstring)."""
    args = parse_args(argv)
    from importlib.metadata import PackageNotFoundError, version

    from backend.common.config import get_settings, require_account_hash_salt

    # Only these explicit checks give 4; a refusal can never be mapped to it.
    try:
        settings = get_settings()
    except Exception as exc:  # settings validation error: type only, the message may hold values
        configure_logging("INFO")
        return _not_configured(f"settings are invalid ({type(exc).__name__})")
    configure_logging(settings.log_level)
    if settings.data_dir is None:
        return _not_configured("ELO_DATA_DIR is not set")
    data_dir = Path(settings.data_dir)
    try:
        require_account_hash_salt(settings)
    except RuntimeError:
        return _not_configured("ELO_ACCOUNT_HASH_SALT is not set")
    try:
        app_version = version("elo-backend")
    except PackageNotFoundError:
        app_version = "0.0.0"
    try:
        build_user_agent(
            app_version, contact_email=settings.contact_email, project_url=settings.project_url
        )
    except MissingContactInfoError:
        return _not_configured("ELO_CONTACT_EMAIL and ELO_PROJECT_URL must both be set")

    reason = stop_marker_reason(data_dir)
    if reason is not None:
        message = start_refused_message(reason)
        logger.error(message)
        _safe_alert(message)
        return EXIT_REFUSAL

    lock = SingleInstanceLock(data_dir / LOCK_NAME)
    if not lock.acquire():
        logger.error("Another crawler is running (lock %s)", data_dir / LOCK_NAME)
        _safe_alert("another crawler is running")
        return EXIT_ALREADY_RUNNING
    try:
        try:
            wait_for_league_pause(data_dir)
        except KeyboardInterrupt:
            return 0
        return _guarded(args, settings, app_version, data_dir)
    finally:
        lock.release()


def wait_for_league_pause(
    data_dir: Path, *, clock: Clock = system_clock, sleep: SleepFn = system_sleep
) -> None:
    """Hold (lock kept by the caller, no request sent) while the update monitor says a new league
    is in its first 48 h; re-check every 15 min, log one line per hour. Ctrl+C
    propagates (the caller exits 0 without a stop marker: waiting is not a refusal)."""
    from backend.crawler.monitor import pause_reason

    last_log = None
    while (reason := pause_reason(data_dir, clock())) is not None:
        now = clock()
        if last_log is None or now - last_log >= PAUSE_LOG_EVERY:
            logger.warning("Crawler waiting: %s", reason)
            last_log = now
        sleep(PAUSE_CHECK_EVERY.total_seconds())
    if last_log is not None:
        logger.info("League pause over; crawler continues")


def _guarded(args: argparse.Namespace, settings: Any, app_version: str, data_dir: Path) -> int:
    def refused(detail: str | None = None) -> int:
        reason = "crawler stopped by a refusal" + (f" ({detail})" if detail else "")
        write_stop_marker(data_dir, reason, alert=_safe_alert)
        return EXIT_REFUSAL

    holder: dict[str, Any] = {}

    def memory_stop() -> str | None:
        client = holder.get("client")
        return client.local_stop_active() if client is not None else None

    def stopped_with_stop(kind: str, how: str) -> int:
        logger.error("Crawler ended (%s) with a %s in force: treated as a refusal", how, kind)
        return refused(kind)

    try:
        code = _run(args, settings, app_version, holder)
    except KeyboardInterrupt:
        # Ctrl+C is a clean stop, unless the client was told to stop (the DB may not know).
        kind = memory_stop()
        return stopped_with_stop(kind, "Ctrl+C") if kind is not None else 0
    except Exception as exc:
        # A refusal outside the cycle loop, or one hidden behind a later error (e.g. a failing
        # rollback while a 429 propagates), is still a refusal: never restarted.
        refusal = _find_refusal(exc)
        if refusal is not None:
            logger.error("Crawler refused, stopping the run: %s", refusal)
            return refused(type(refusal).__name__)
        # A stop the client could not save to the DB lives only in its memory: do not forget it.
        kind = memory_stop()
        if kind is not None:
            return stopped_with_stop(kind, f"crash {type(exc).__name__}")
        # Log type and message only (never request URLs or the webhook), then fail closed.
        logger.error("Crawler crashed (%s): %s", type(exc).__name__, exc)
        _safe_alert(f"crawler crashed: {type(exc).__name__}")
        return EXIT_CRASH
    if code == EXIT_REFUSAL:
        return refused()
    kind = memory_stop() if code == 0 else None
    return stopped_with_stop(kind, "exit 0") if kind is not None else code


if __name__ == "__main__":
    raise SystemExit(main())

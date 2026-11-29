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

Exit codes: 1 = the run was stopped by a refusal (never restart it automatically), 0 = stopped by
`max_cycles`, `max_characters` or Ctrl+C. Under systemd set `RestartPreventExitStatus=1` so a
refusal is never restarted by itself. Database errors are not caught: they crash the process
(fail closed).
"""

import argparse
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

import httpx
from sqlalchemy.orm import Session

from backend.crawler.clock import Clock, SleepFn, system_clock, system_sleep
from backend.crawler.errors import CrawlerError, UnexpectedResponseError
from backend.crawler.fetcher import CharacterFetcher, FetchOutcome
from backend.crawler.http_client import SafeHttpClient
from backend.crawler.ladder import LadderSnapshot, pull_ladder
from backend.crawler.leagues import (
    AlertFn,
    LeaguePickError,
    _default_alert,
    fetch_leagues,
    pick_league,
    sync_leagues,
)
from backend.crawler.logsetup import configure_logging

logger = logging.getLogger(__name__)

__all__ = ["CrawlRunner", "CycleResult", "configure_logging", "main"]

LADDER_INTERVAL: Final[timedelta] = timedelta(hours=3)
MAX_UNEXPECTED_CYCLES: Final[int] = 3
MAX_FETCH_STOP_CYCLES: Final[int] = 3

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

    def _cap_reached(self) -> bool:
        return self._max_characters is not None and self._characters_fetched >= self._max_characters

    def run_cycle(self) -> CycleResult:
        """One cycle: leagues -> pick -> sync -> (if allowed) ladder pull -> character fetching."""
        started = self._clock()
        fetch_outcome: FetchOutcome | None = None
        try:
            leagues = fetch_leagues(self._client)
            picked = pick_league(leagues)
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
        except LeaguePickError as exc:
            self._alert(f"League pick failed, crawler stopped: {exc}", level="error")
            return CycleResult(True, f"league pick: {exc}")
        except UnexpectedResponseError as exc:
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


def main(argv: list[str] | None = None) -> int:
    """Build the production objects from the settings and run until stopped."""
    args = parse_args(argv)
    from importlib.metadata import PackageNotFoundError, version

    from backend.common.config import get_settings, require_account_hash_salt
    from backend.common.db import session_scope
    from backend.crawler.pg_store import PostgresStateStore

    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        app_version = version("elo-backend")
    except PackageNotFoundError:
        app_version = "0.0.0"
    store = PostgresStateStore.from_settings(settings)
    client = SafeHttpClient.create(
        store,
        version=app_version,
        contact_email=settings.contact_email,
        project_url=settings.project_url,
    )
    runner = CrawlRunner(
        client=client,
        session_factory=session_scope,
        salt=require_account_hash_salt(settings),
        fetcher=CharacterFetcher(client=client, session_factory=session_scope),
        max_characters=args.max_characters,
    )
    try:
        return runner.run_forever(max_cycles=args.max_cycles)
    except KeyboardInterrupt:
        return 0
    finally:
        client.close()
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())

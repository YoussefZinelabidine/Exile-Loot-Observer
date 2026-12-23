"""Update monitor (home side): `python -m backend.crawler.monitor`.

Two jobs, both read-only with respect to data:

1. **New challenge league.** Reads GGG's league list through the safe client (so through the one
   shared limiter, breaker and hard stop), at most once per 6 hours: the answer is cached in
   `ELO_DATA_DIR/leagues-cache.json` and there is deliberately no way to force a fresh read. A
   challenge league the database does not know yet is written to `ELO_DATA_DIR/new-league.json`
   (once) with a Discord alert. The crawler then refuses to START until 48 h after the league's
   `startAt` (`pause_reason`, checked in `run.main`, which waits in-process); after that it picks
   up the new league. This is the same 48 h as `sync_leagues`' start pause.
2. **Upstream versions** (RePoE `version.txt`, poe.re `current.json`, the skill tree export's
   latest commit; none of these is GGG): compared with the ACTIVE versions in `data_versions`,
   written to `ELO_DATA_DIR/upstream-status.json`, one alert per new upstream version. Checked at
   most once per 6 hours too. Nothing is downloaded or activated here; the admin runs
   `python -m backend.importers.run` and then `activate`.

Exit codes: 0 done, 1 the safe client refused (breaker, hard stop, ...; no marker is written, the
crawler's own marker logic is not involved), 4 not configured.
"""

import argparse
import json
import logging
import os
import tempfile
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.common.models import League
from backend.crawler.clock import Clock, system_clock
from backend.crawler.errors import CrawlerError, MissingContactInfoError, UnexpectedResponseError
from backend.crawler.http_client import SafeHttpClient
from backend.crawler.leagues import (
    NEW_LEAGUE_PAUSE,
    AlertFn,
    LeagueInfo,
    _default_alert,
    _excluded,
    _permanent,
    fetch_leagues,
)
from backend.importers import poere, repoe, skilltree
from backend.importers.errors import ImporterError
from backend.importers.http import get_bytes

logger = logging.getLogger(__name__)

CHECK_INTERVAL: Final[timedelta] = timedelta(hours=6)
NEW_LEAGUE_START_PAUSE: Final[timedelta] = NEW_LEAGUE_PAUSE  # 48 h, same as sync_leagues
LEAGUES_CACHE_NAME: Final[str] = "leagues-cache.json"
NEW_LEAGUE_NAME: Final[str] = "new-league.json"
UPSTREAM_NAME: Final[str] = "upstream-status.json"
SOURCES: Final[tuple[str, ...]] = ("repoe", "poere", "skilltree")

SessionFactory = Callable[[], AbstractContextManager[Session]]


# ---- small JSON file helpers -----------------------------------------------------------------


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    """Atomic write: a unique temp file in the same folder, then `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False
    ) as tmp:
        tmp_name = tmp.name
        try:
            tmp.write(text)
        except BaseException:
            tmp.close()
            Path(tmp_name).unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp_name, path)
    except OSError:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _fresh(checked_at: datetime | None, now: datetime) -> bool:
    """Checked less than 6 h ago (a time in the future counts as not fresh)."""
    return checked_at is not None and timedelta(0) <= now - checked_at < CHECK_INTERVAL


# ---- leagues (GGG, through the shared limiter) -----------------------------------------------


def _league_to_json(league: LeagueInfo) -> dict[str, Any]:
    return {
        "id": league.id,
        "realm": league.realm,
        "end_at": league.end_at,
        "rule_ids": list(league.rule_ids),
        "start_at": league.start_at.isoformat() if league.start_at else None,
        "current": league.current,
    }


def _league_from_json(data: Any) -> LeagueInfo:
    return LeagueInfo(
        id=str(data["id"]),
        realm=str(data["realm"]),
        end_at=data["end_at"],
        rule_ids=tuple(str(r) for r in data["rule_ids"]),
        start_at=_parse_time(data.get("start_at")),
        current=data.get("current"),
    )


def read_leagues(
    client: SafeHttpClient, data_dir: Path, now: datetime, *, bypass_cache: bool = False
) -> tuple[list[LeagueInfo], bool]:
    """The league list: from the cache when it is under 6 h old, else one request through
    `client` (which paces it, honours breaker / hard stop and may raise a CrawlerError).
    Returns (leagues, read_from_cache). The cache is written only after a good response; a failed
    write is only a warning. `bypass_cache` skips a fresh cache (still through the client)."""
    cache = _read_json(data_dir / LEAGUES_CACHE_NAME)
    if not bypass_cache and cache is not None and _fresh(_parse_time(cache.get("fetched_at")), now):
        try:
            return [_league_from_json(item) for item in cache["leagues"]], True
        except (KeyError, TypeError, ValueError):
            logger.warning("Leagues cache is unreadable; reading the league list again")
    leagues = fetch_leagues(client)
    try:
        _write_json(
            data_dir / LEAGUES_CACHE_NAME,
            {"fetched_at": now.isoformat(), "leagues": [_league_to_json(lg) for lg in leagues]},
        )
    except OSError as exc:
        logger.warning("Leagues cache not written (%s)", type(exc).__name__)
    return leagues, False


def challenge_leagues(leagues: list[LeagueInfo]) -> list[LeagueInfo]:
    """Non-permanent, softcore, non-SSF, non-Ruthless leagues (the crawler's pick rule)."""
    return [lg for lg in leagues if not _permanent(lg) and not _excluded(lg)]


def new_challenge_candidates(leagues: list[LeagueInfo], known_ids: set[str]) -> list[LeagueInfo]:
    """Unknown matches that GGG marks `category.current` (an event league lacks the flag)."""
    return [
        lg for lg in challenge_leagues(leagues) if lg.current is True and lg.id not in known_ids
    ]


def known_league_ids(session: Session) -> set[str]:
    return set(session.scalars(select(League.id)))


def detect_new_league(
    leagues: list[LeagueInfo],
    known_ids: set[str],
    data_dir: Path,
    now: datetime,
    alert: AlertFn,
) -> dict[str, Any] | None:
    """Record a challenge league the database has never seen. Alerts once per league.

    With an empty `leagues` table (first deployment) nothing is "new". Returns the
    `new-league.json` content when a new league is known (also when it was recorded earlier).
    """
    if not known_ids:
        return None
    fresh = new_challenge_candidates(leagues, known_ids)
    if not fresh:
        return None
    fresh.sort(key=lambda lg: lg.start_at or now, reverse=True)
    league = fresh[0]
    path = data_dir / NEW_LEAGUE_NAME
    existing = _read_json(path)
    if existing is not None and existing.get("league_id") == league.id:
        return existing
    start = league.start_at or now
    record = {
        "league_id": league.id,
        "start_at": league.start_at.isoformat() if league.start_at else None,
        "detected_at": now.isoformat(),
        "crawl_not_before": (start + NEW_LEAGUE_START_PAUSE).isoformat(),
        "known_leagues": sorted(known_ids),
    }
    _write_json(path, record)
    alert(
        f"New challenge league {league.id} detected. The crawler will not start before "
        f"{record['crawl_not_before']} (48 h after the league start); then it switches to the "
        "new league (old build data is purged only by hand).",
        level="warning",
    )
    return record


def pause_reason(data_dir: Path, now: datetime) -> str | None:
    """Why the crawler must not START now (a detected new league is still in its first 48 h),
    else None. An unreadable file is ignored: `sync_leagues` keeps the same 48 h pause."""
    record = _read_json(data_dir / NEW_LEAGUE_NAME)
    if record is None:
        return None
    until = _parse_time(record.get("crawl_not_before"))
    if until is None or now >= until:
        return None
    return f"new league {record.get('league_id')} started; crawling may begin {until.isoformat()}"


# ---- upstream versions (not GGG) -------------------------------------------------------------


def fetch_upstream_versions(client: httpx.Client) -> dict[str, dict[str, str | None]]:
    """The newest upstream version of each source: {"version": ..., "error": ...}.
    Only version files / small JSON are read; no data file is downloaded."""
    results: dict[str, dict[str, str | None]] = {}
    probes: dict[str, Callable[[], str]] = {
        "repoe": lambda: repoe.parse_version(
            get_bytes(client, f"{repoe.BASE_URL}/{repoe.VERSION_FILE}")
        ),
        "poere": lambda: poere.parse_current(get_bytes(client, f"{poere.BASE_URL}/current.json"))[
            0
        ],
        "skilltree": lambda: skilltree.parse_commit(
            get_bytes(
                client, f"{skilltree.API_URL}/repos/{skilltree.REPO}/commits/{skilltree.BRANCH}"
            )
        )[:12],
    }
    for source, probe in probes.items():
        try:
            results[source] = {"version": probe(), "error": None}
        except ImporterError as exc:
            results[source] = {"version": None, "error": str(exc)}
    return results


@dataclass(frozen=True)
class UpstreamResult:
    checked: bool  # False = skipped (checked less than 6 h ago)
    status: dict[str, Any]
    alerts: tuple[str, ...] = ()


def check_upstream(
    client_factory: Callable[[], httpx.Client],
    active: Mapping[str, str | None],
    data_dir: Path,
    now: datetime,
    alert: AlertFn,
    *,
    force: bool = False,
) -> UpstreamResult:
    """Compare upstream versions with the active ones; write `upstream-status.json`."""
    path = data_dir / UPSTREAM_NAME
    previous = _read_json(path) or {}
    if not force and _fresh(_parse_time(previous.get("checked_at")), now):
        return UpstreamResult(False, previous)
    client = client_factory()
    try:
        found = fetch_upstream_versions(client)
    finally:
        client.close()
    alerted: dict[str, str] = dict(previous.get("alerted") or {})
    sources: dict[str, Any] = {}
    messages: list[str] = []
    for source in SOURCES:
        upstream = found[source]["version"]
        current = active.get(source)
        differs = upstream is not None and upstream != current
        sources[source] = {
            "upstream": upstream,
            "active": current,
            "differs": differs,
            "error": found[source]["error"],
        }
        if differs and alerted.get(source) != upstream:
            messages.append(f"{source}: active {current or 'none'}, upstream {upstream}")
            alerted[source] = str(upstream)
    status = {"checked_at": now.isoformat(), "sources": sources, "alerted": alerted}
    _write_json(path, status)
    if messages:
        alert(
            "Upstream data changed (nothing downloaded or activated): "
            + "; ".join(messages)
            + ". Review with `python -m backend.importers.run`, then activate.",
            level="warning",
        )
    return UpstreamResult(True, status, tuple(messages))


def active_versions(session: Session) -> dict[str, str | None]:
    from backend.importers import registry

    return {source: registry.active_version(session, source) for source in SOURCES}


# ---- one monitor run ---------------------------------------------------------------------------


@dataclass
class MonitorOutcome:
    leagues_from_cache: bool | None = None  # None = not read
    new_league: dict[str, Any] | None = None
    upstream_checked: bool = False
    refused: str | None = None


def run_monitor(
    *,
    client: SafeHttpClient | None,
    session_factory: SessionFactory,
    data_dir: Path,
    data_client_factory: Callable[[], httpx.Client] | None,
    alert: AlertFn | None = None,
    clock: Clock = system_clock,
    force_upstream: bool = False,
) -> MonitorOutcome:
    """One pass. `client=None` skips the GGG read; `data_client_factory=None` skips upstream."""
    send = alert if alert is not None else _default_alert
    outcome = MonitorOutcome()
    now = clock()
    if client is not None:
        try:
            leagues, outcome.leagues_from_cache = read_leagues(client, data_dir, now)
        except (MissingContactInfoError, UnexpectedResponseError, httpx.HTTPError) as exc:
            logger.warning("League list not read (%s)", type(exc).__name__)
        except CrawlerError as exc:  # breaker, hard stop, budget, 429: never retried here
            logger.error("League read refused: %s", exc)
            outcome.refused = f"{type(exc).__name__}: {exc}"
        else:
            with session_factory() as session:
                outcome.new_league = detect_new_league(
                    leagues, known_league_ids(session), data_dir, now, send
                )
    if data_client_factory is not None:
        with session_factory() as session:
            active = active_versions(session)
        result = check_upstream(
            data_client_factory, active, data_dir, now, send, force=force_upstream
        )
        outcome.upstream_checked = result.checked
    return outcome


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m backend.crawler.monitor",
        description="Detect a new challenge league and new upstream data versions.",
    )
    parser.add_argument("--skip-leagues", action="store_true", help="do not read GGG's leagues")
    parser.add_argument("--skip-upstream", action="store_true", help="no upstream version check")
    parser.add_argument(
        "--force-upstream", action="store_true", help="re-check upstream within 6 h (not GGG)"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    from backend.common.config import get_settings
    from backend.common.db import session_scope
    from backend.crawler.logsetup import configure_logging
    from backend.crawler.pg_store import PostgresStateStore
    from backend.importers.http import build_data_user_agent, make_client, package_version

    try:
        settings = get_settings()
    except Exception as exc:
        configure_logging("INFO")
        logger.error("Monitor not configured: settings invalid (%s)", type(exc).__name__)
        return 4
    configure_logging(settings.log_level)
    if settings.data_dir is None:
        logger.error("Monitor not configured: ELO_DATA_DIR is not set")
        return 4
    data_dir = Path(settings.data_dir)

    data_factory: Callable[[], httpx.Client] | None = None
    if not args.skip_upstream:
        try:
            agent = build_data_user_agent(
                contact_email=settings.contact_email, project_url=settings.project_url
            )
            data_factory = lambda: make_client(agent)  # noqa: E731
        except ImporterError as exc:
            logger.warning("Upstream check skipped: %s", exc)

    store: PostgresStateStore | None = None
    client: SafeHttpClient | None = None
    try:
        if not args.skip_leagues:
            store = PostgresStateStore.from_settings(settings)
            client = SafeHttpClient.create(
                store,
                version=package_version(),
                contact_email=settings.contact_email,
                project_url=settings.project_url,
            )
        outcome = run_monitor(
            client=client,
            session_factory=session_scope,
            data_dir=data_dir,
            data_client_factory=data_factory,
            force_upstream=args.force_upstream,
        )
    finally:
        for closer in (client.close if client else None, store.close if store else None):
            if closer is not None:
                try:
                    closer()
                except Exception as exc:
                    logger.warning("Close failed (%s)", type(exc).__name__)
    logger.info(
        "monitor: leagues %s, new league %s, upstream %s",
        "skipped"
        if outcome.leagues_from_cache is None
        else ("cached" if outcome.leagues_from_cache else "read"),
        outcome.new_league["league_id"] if outcome.new_league else "none",
        "checked" if outcome.upstream_checked else "not checked",
    )
    return 1 if outcome.refused else 0


if __name__ == "__main__":
    raise SystemExit(main())

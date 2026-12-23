"""Download poe.ninja economy overviews into a per-day cache (documented endpoints only, §4.3).

Cache: ``<data_dir>/economy/<league>/<UTC date>/<type>.json`` plus ``state.json`` in the league
folder. Rules: at least 1 s between requests, one attempt and one retry, 30 s timeout, at most one
download round per league per 60 minutes (a round is recorded when it starts, so a failed round
also waits). A 429 stops the round at once (no retry). A type that fails keeps the newest earlier
cache file; a warning is logged and nothing raises.
"""

import json
import logging
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from backend.economy.parse import ITEM_TYPES

logger = logging.getLogger(__name__)

BASE_URL = "https://poe.ninja/poe1/api/economy"
CURRENCY_TYPE = "Currency"
ALL_TYPES = (CURRENCY_TYPE, *ITEM_TYPES)
MIN_GAP_S = 1.0
RETRY_WAIT_S = 2.0
TIMEOUT_S = 30.0
MIN_ROUND_GAP = timedelta(minutes=60)
KEEP_DAYS = 7  # day folders kept per league


@dataclass
class CachedFile:
    day: date
    payload: dict[str, Any]


@dataclass
class FetchResult:
    files: dict[str, CachedFile] = field(default_factory=dict)  # poe.ninja type -> newest cache
    downloaded: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    reused_recent: bool = False  # the 60 minute rule stopped the network round


def league_dir(data_dir: Path, league: str) -> Path:
    return data_dir / "economy" / (re.sub(r"[^A-Za-z0-9._-]", "_", league) or "league")


def url_for(economy_type: str) -> str:
    if economy_type == CURRENCY_TYPE:  # the documented exchange endpoint (the stash one is empty)
        return f"{BASE_URL}/exchange/current/overview"
    return f"{BASE_URL}/stash/current/item/overview"


def make_client(user_agent: str, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": user_agent},
        timeout=TIMEOUT_S,
        follow_redirects=False,
        transport=transport,
    )


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("lines"), list) else None


def _last_attempt(folder: Path) -> datetime | None:
    try:
        raw = json.loads((folder / "state.json").read_text(encoding="utf-8"))["last_attempt_at"]
        return datetime.fromisoformat(raw).astimezone(UTC)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def prune_old_days(folder: Path, keep: int = KEEP_DAYS) -> None:
    """Delete all but the newest ``keep`` day folders of a league cache."""
    days = sorted(
        (c for c in folder.iterdir() if c.is_dir() and _is_day(c.name)), key=lambda c: c.name
    )
    for old in days[:-keep] if keep else days:
        shutil.rmtree(old, ignore_errors=True)


def _is_day(name: str) -> bool:
    try:
        date.fromisoformat(name)
    except ValueError:
        return False
    return True


def newest_cache(
    folder: Path, economy_type: str, on_or_before: date | None = None
) -> CachedFile | None:
    """The newest cached overview of ``economy_type`` (optionally not newer than a date)."""
    if not folder.is_dir():
        return None
    days: list[date] = []
    for child in folder.iterdir():
        try:
            day = date.fromisoformat(child.name)
        except ValueError:
            continue
        if child.is_dir() and (on_or_before is None or day <= on_or_before):
            days.append(day)
    for day in sorted(days, reverse=True):
        payload = _read_json(folder / day.isoformat() / f"{economy_type}.json")
        if payload is not None:
            return CachedFile(day, payload)
    return None


class RateLimited(Exception):
    """poe.ninja answered 429: stop the round."""


def _get_json(
    client: httpx.Client,
    league: str,
    economy_type: str,
    sleep: Callable[[float], None],
    before_request: Callable[[], None],
) -> dict[str, Any]:
    """One attempt plus one retry; only transport errors and 5xx are retried (not 4xx)."""
    last: Exception | None = None
    for attempt in range(2):
        if attempt:
            sleep(RETRY_WAIT_S)
        before_request()  # the 1 s pacing applies to every request, retries included
        try:
            response = client.get(
                url_for(economy_type), params={"league": league, "type": economy_type}
            )
        except (httpx.TransportError, httpx.InvalidURL) as exc:
            last = exc
            continue
        if response.status_code == 429:
            raise RateLimited(economy_type)
        if response.status_code >= 500:
            last = ValueError(f"HTTP {response.status_code}")
            continue
        if response.status_code >= 400:
            raise ValueError(f"HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ValueError(f"not JSON ({exc})") from exc
        if not isinstance(data, dict) or not isinstance(data.get("lines"), list):
            raise ValueError("no lines in the response")
        return data
    raise ValueError(f"{type(last).__name__}: {last}")


def fetch_league(
    data_dir: Path,
    league: str,
    client: httpx.Client | None,
    *,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    types: tuple[str, ...] = ALL_TYPES,
) -> FetchResult:
    """Run one download round if allowed, then return the newest cache of every type.

    ``client=None`` (not configured) means cache only.
    """
    now = (now or datetime.now(UTC)).astimezone(UTC)
    folder = league_dir(data_dir, league)
    today_dir = folder / now.date().isoformat()
    result = FetchResult()

    last = _last_attempt(folder)
    if client is None:
        pass
    elif last is not None and now - last < MIN_ROUND_GAP:
        result.reused_recent = True
        logger.info("economy %s: last download round was %s, reusing the cache", league, last)
    else:
        _write_atomic(folder / "state.json", json.dumps({"last_attempt_at": now.isoformat()}))
        last_start: list[float] = []  # start time of the previous request

        def before_request() -> None:
            if last_start:
                wait = MIN_GAP_S - (monotonic() - last_start[0])
                if wait > 0:
                    sleep(wait)
            last_start[:] = [monotonic()]

        for economy_type in types:
            try:
                data = _get_json(client, league, economy_type, sleep, before_request)
            except RateLimited:
                logger.warning("economy %s: poe.ninja answered 429, stopping the round", league)
                result.failed.extend(t for t in types if t not in result.downloaded)
                break
            except ValueError as exc:
                logger.warning("economy %s %s: download failed (%s)", league, economy_type, exc)
                result.failed.append(economy_type)
                continue
            try:
                _write_atomic(
                    today_dir / f"{economy_type}.json", json.dumps(data, separators=(",", ":"))
                )
            except OSError as exc:
                logger.warning(
                    "economy %s %s: cannot write the cache (%s)", league, economy_type, exc
                )
                result.failed.append(economy_type)
                continue
            result.downloaded.append(economy_type)
        if result.downloaded:
            prune_old_days(folder)
        for economy_type in result.failed:
            logger.warning("economy %s %s: keeping the previous cache", league, economy_type)

    for economy_type in types:
        cached = newest_cache(folder, economy_type, now.date())
        if cached is not None:
            result.files[economy_type] = cached
    return result

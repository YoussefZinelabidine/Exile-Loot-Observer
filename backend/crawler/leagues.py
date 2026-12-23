"""League list: pick the softcore trade challenge league and keep the `leagues` table current."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.common.models import League
from backend.crawler.errors import CrawlerError, UnexpectedResponseError
from backend.crawler.http_client import SafeHttpClient

LEAGUES_URL: Final[str] = "https://www.pathofexile.com/api/leagues"

# A new league is crawled only this long after its official start (`startAt`), or after it
# was first seen when the response has no start date (hard-coded).
NEW_LEAGUE_PAUSE: Final[timedelta] = timedelta(hours=48)

# Rule ids that rule a league out: Hardcore, NoParties (solo self-found), HardMode (Ruthless).
_EXCLUDED_RULES: Final[frozenset[str]] = frozenset({"hardcore", "noparties", "hardmode"})
# League-id words that rule a league out as well (belt and braces).
_EXCLUDED_WORDS: Final[tuple[str, ...]] = ("hardcore", "ssf", "ruthless")

# Permanent leagues: Standard, Hardcore and their SSF / Ruthless variants. An id is permanent when
# it is made only of these words (so "SSF Standard", "Hardcore SSF", "Ruthless", ...). Every other
# league counts as non-permanent, with or without an end date.
_PERMANENT_WORDS: Final[frozenset[str]] = frozenset(
    {"standard", "hardcore", "ssf", "ruthless", "hc", "solo", "self-found"}
)

AlertFn = Callable[..., None]


class LeaguePickError(CrawlerError):
    """Zero or several leagues match the pick rule: the crawler stops and alerts."""


class LeagueNotCrawlableError(CrawlerError):
    """The league is not current, has ended, or is still in its start pause."""


class LeagueFormatError(UnexpectedResponseError):
    """The leagues response is not in the expected shape."""


@dataclass(frozen=True)
class LeagueInfo:
    """One entry of the leagues response (only the fields the pick rule needs)."""

    id: str
    realm: str
    end_at: str | None
    rule_ids: tuple[str, ...]
    start_at: datetime | None = None
    # `category.current` from GGG: True / False when `category` is an object (False when it has no
    # `current`), None when the response has no `category` at all.
    current: bool | None = None


@dataclass(frozen=True)
class LeagueState:
    """Result of `sync_leagues`."""

    league_id: str
    crawl_allowed_from: datetime
    can_crawl: bool
    is_new: bool
    ended_leagues: tuple[str, ...]


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def parse_leagues(data: Any) -> list[LeagueInfo]:
    """Parse the leagues response: a JSON list of objects with `id`, `realm`, `endAt`, `rules`."""
    if not isinstance(data, list):
        raise LeagueFormatError("leagues response is not a list")
    result = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise LeagueFormatError("league entry without a string id")
        rules = item.get("rules") or []
        if not isinstance(rules, list):
            raise LeagueFormatError("league rules is not a list")
        rule_ids = tuple(str(r.get("id", "")) for r in rules if isinstance(r, dict))
        end_at = item.get("endAt")
        category = item.get("category")
        current = category.get("current") is True if isinstance(category, dict) else None
        result.append(
            LeagueInfo(
                id=item["id"],
                realm=str(item.get("realm") or "pc"),
                end_at=end_at if isinstance(end_at, str) and end_at else None,
                rule_ids=rule_ids,
                start_at=_parse_time(item.get("startAt")),
                current=current,
            )
        )
    return result


def _permanent(league: LeagueInfo) -> bool:
    words = league.id.lower().replace("-", " ").replace("_", " ").split()
    words = ["self-found" if w in ("self", "found") else w for w in words]
    return bool(words) and all(w in _PERMANENT_WORDS for w in words)


def _excluded(league: LeagueInfo) -> bool:
    if any(r.lower() in _EXCLUDED_RULES for r in league.rule_ids):
        return True
    lowered = league.id.lower()
    return any(bad in lowered for bad in _EXCLUDED_WORDS)


class LeagueChangeoverWait(CrawlerError):
    """Two challenge leagues are listed and the newer one is still in its start pause."""


def pick_league(leagues: list[LeagueInfo], now: datetime | None = None) -> LeagueInfo:
    """Return the one non-permanent softcore, non-SSF, non-Ruthless league.

    Permanent = a hard-coded set of ids (Standard, Hardcore and their SSF / Ruthless variants);
    everything else is non-permanent whether or not `endAt` is set. Leagues with rule Hardcore,
    NoParties or HardMode, or those words in the id, are excluded. Zero or several matches raise
    LeaguePickError.

    Changeover: with `now` given and several matches, the newest league wins only when it is the
    ONLY match GGG marks `category.current` and every other match has an earlier `startAt` (so a
    softcore trade event league, which lacks the flag, never takes over). It wins once its start
    pause (`NEW_LEAGUE_PAUSE`) is over; before that LeagueChangeoverWait is raised (the caller
    waits, nothing is requested). Anything else stays ambiguous and raises LeaguePickError.
    """
    matches = [lg for lg in leagues if not _permanent(lg) and not _excluded(lg)]
    if len(matches) == 1:
        return matches[0]
    if now is not None and len(matches) > 1:
        current = [lg for lg in matches if lg.current is True]
        if len(current) == 1:
            newest = current[0]
            start = newest.start_at
            others = [lg.start_at for lg in matches if lg is not newest]
            if start is not None and all(o is not None and o < start for o in others):
                if now < start + NEW_LEAGUE_PAUSE:
                    raise LeagueChangeoverWait(
                        f"new league {newest.id} is in its start pause until "
                        f"{(start + NEW_LEAGUE_PAUSE).isoformat()}"
                    )
                return newest
    names = ", ".join(lg.id for lg in matches) or "none"
    raise LeaguePickError(f"{len(matches)} leagues match the pick rule ({names}); stopping")


def fetch_leagues(client: SafeHttpClient) -> list[LeagueInfo]:
    """GET the main-league list for the PC realm through the safe client."""
    response = client.get(LEAGUES_URL, params={"type": "main", "realm": "pc"})
    if response.status_code != 200:
        raise UnexpectedResponseError(f"leagues request returned HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError as exc:
        raise LeagueFormatError("leagues response is not JSON") from exc
    return parse_leagues(data)


def require_crawlable(session: Session, league_id: str, now: datetime) -> None:
    """The one guard before any ladder or character request for `league_id`.

    Raises LeagueNotCrawlableError unless the league exists, is current, has not ended, and its
    start pause (`crawl_allowed_from`) is over at `now`.
    """
    league = session.get(League, league_id)
    if league is None:
        raise LeagueNotCrawlableError(f"league {league_id} is unknown")
    session.refresh(league)
    if not league.is_current or league.ended_at is not None:
        raise LeagueNotCrawlableError(f"league {league_id} is not the current league")
    if league.crawl_allowed_from is None or now < league.crawl_allowed_from:
        raise LeagueNotCrawlableError(f"league {league_id} is still in its start pause")


def _default_alert(message: str, *, level: str = "error") -> None:
    from backend.common.alerts import send_alert

    send_alert(message, level=level)


def sync_leagues(
    session: Session, picked: LeagueInfo, *, now: datetime, alert: AlertFn | None = None
) -> LeagueState:
    """Record the picked league and end every other current one.

    A league seen for the first time gets `crawl_allowed_from = start + 48 h`, where start is
    the league's official `startAt` when present, else `now` (so a first deployment in the
    middle of a league crawls at once). Other leagues that
    were current are marked ended at once (crawling stops). Nothing is ever deleted here; old
    data goes only through `python -m backend.crawler.purge_league`.
    """
    send = alert or _default_alert
    league = session.get(League, picked.id)
    if league is not None and league.ended_at is not None:
        raise LeaguePickError(
            f"league {picked.id} already ended at {league.ended_at.isoformat()}; "
            "an ended league is never revived"
        )
    is_new = league is None
    if league is None:
        league = League(
            id=picked.id,
            realm=picked.realm,
            is_current=True,
            first_seen=now,
            crawl_allowed_from=(picked.start_at or now) + NEW_LEAGUE_PAUSE,
        )
        session.add(league)
    else:
        league.is_current = True
        if league.crawl_allowed_from is None:
            league.crawl_allowed_from = league.first_seen + NEW_LEAGUE_PAUSE
    ended = []
    others = session.scalars(
        select(League).where(League.is_current.is_(True), League.id != picked.id)
    ).all()
    for other in others:
        other.is_current = False
        if other.ended_at is None:
            other.ended_at = now
        ended.append(other.id)
    session.commit()
    allowed_from = league.crawl_allowed_from
    assert allowed_from is not None
    if is_new:
        send(
            f"New league {picked.id}: crawling starts after {allowed_from.isoformat()}"
            + (f"; stopped crawling {', '.join(ended)}" if ended else ""),
            level="info",
        )
    return LeagueState(picked.id, allowed_from, now >= allowed_from, is_new, tuple(ended))

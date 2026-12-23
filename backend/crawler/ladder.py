"""Ladder pull: 75 pages of 200 through the safe client, upserted into `characters`."""

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.common.models import Character, hash_account_name
from backend.crawler.clock import Clock, system_clock
from backend.crawler.errors import UnexpectedResponseError
from backend.crawler.http_client import SafeHttpClient
from backend.crawler.leagues import require_crawlable

logger = logging.getLogger(__name__)

LADDER_URL: Final[str] = "https://www.pathofexile.com/api/ladders"
PAGE_SIZE: Final[int] = 200
MAX_PAGES: Final[int] = 75  # top 15,000


class LadderFormatError(UnexpectedResponseError):
    """A ladder page is not in the expected shape."""


@dataclass(frozen=True)
class LadderEntry:
    """One ladder character. The plain account name lives in memory only (never stored)."""

    character_id: str
    character_name: str
    class_name: str
    level: int
    experience: int | None
    rank: int | None
    is_public: bool
    is_new: bool  # first time this character is seen in the database
    experience_moved: bool  # experience differs from the stored value
    account_name: str | None = field(default=None, repr=False)


@dataclass
class LadderSnapshot:
    """Result of one ladder pull, handed to the character fetcher (P2-C2).

    Holds plain account names, so it must never be logged, pickled or written to disk.
    """

    league_id: str
    pulled_at: datetime
    entries: list[LadderEntry] = field(default_factory=list)
    pages: int = 0
    malformed_entries: int = 0

    def public_entries(self) -> list[LadderEntry]:
        """Entries the fetcher may request (public, with a plain account name)."""
        return [e for e in self.entries if e.is_public and e.account_name]


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    char = raw.get("character")
    if not isinstance(char, dict):
        return None
    cid, name, cls = char.get("id"), char.get("name"), char.get("class")
    level = _int(char.get("level"))
    if not (isinstance(cid, str) and cid and isinstance(name, str) and name):
        return None
    if not isinstance(cls, str) or level is None:
        return None
    account = raw.get("account")
    account_name = account.get("name") if isinstance(account, dict) else None
    if not isinstance(account_name, str) or not account_name:
        account_name = None
    return {
        "id": cid,
        "name": name,
        "class": cls,
        "level": level,
        "experience": _int(char.get("experience")),
        "rank": _int(raw.get("rank")),
        "public": raw.get("public") is True,
        "account_name": account_name,
    }


def _upsert_page(
    session: Session,
    league_id: str,
    parsed: list[dict[str, Any]],
    salt: str,
    now: datetime,
) -> list[LadderEntry]:
    ids = [p["id"] for p in parsed]
    stored = {
        row.id: row
        for row in session.execute(
            select(Character.id, Character.experience, Character.account_hash).where(
                Character.id.in_(ids)
            )
        )
    }
    existing = {cid: row.experience for cid, row in stored.items()}
    rows = []
    entries = []
    for p in parsed:
        # A private entry may carry no account name: hash a per-character placeholder so
        # private characters never share an account hash by accident.
        if p["account_name"] is None and p["id"] in stored:
            account_hash = stored[p["id"]].account_hash  # never overwrite a real hash
        else:
            account_hash = hash_account_name(p["account_name"] or f"unknown:{p['id']}", salt=salt)
        public = p["public"]
        rows.append(
            {
                "id": p["id"],
                "league_id": league_id,
                "account_hash": account_hash,
                "character_name": p["name"],
                "class": p["class"],
                "level": p["level"],
                "experience": p["experience"],
                "ladder_rank": p["rank"],
                "is_public": public,
                "status": "ok" if public else "skip_private",
                "last_seen_on_ladder": now,
            }
        )
        is_new = p["id"] not in existing
        old_exp = existing.get(p["id"])
        moved = (
            not is_new
            and p["experience"] is not None
            and old_exp is not None
            and p["experience"] != old_exp
        )
        entries.append(
            LadderEntry(
                character_id=p["id"],
                character_name=p["name"],
                class_name=p["class"],
                level=p["level"],
                experience=p["experience"],
                rank=p["rank"],
                is_public=public,
                is_new=is_new,
                experience_moved=moved,
                account_name=p["account_name"] if public else None,
            )
        )
    table = Character.__table__
    stmt = insert(table).values(rows)
    ex = stmt.excluded
    stmt = stmt.on_conflict_do_update(
        index_elements=[table.c.id],
        set_={
            "league_id": ex.league_id,
            "account_hash": ex.account_hash,
            "character_name": ex.character_name,
            "class": ex["class"],
            "level": ex.level,
            "experience": ex.experience,
            "ladder_rank": ex.ladder_rank,
            "is_public": ex.is_public,
            # private now -> skip_private; public again after a ladder-private skip -> ok;
            # anything else is kept: ok, skip_missing, and a skip_private set by the fetcher
            # (those rows keep is_public = true, so they are never retried).
            "status": case(
                (ex.status == "skip_private", "skip_private"),
                (table.c.status.__eq__("skip_private") & table.c.is_public.is_(False), "ok"),
                else_=table.c.status,
            ),
            "last_seen_on_ladder": ex.last_seen_on_ladder,
        },
    )
    session.execute(stmt)
    session.commit()
    return entries


def pull_ladder(
    client: SafeHttpClient,
    session: Session,
    league_id: str,
    *,
    salt: str,
    clock: Clock = system_clock,
    on_page: Callable[[int], None] | None = None,
) -> LadderSnapshot:
    """Pull the ladder (up to 75 pages of 200) and upsert it, page by page.

    Every request goes through `client`; any refusal (breaker, hard stop, budget, 429, ...)
    propagates and ends the pull, leaving the pages already stored in place. Private entries are
    stored with status `skip_private`. Account names are stored only as HMACs; the plain names
    are returned in memory in the snapshot. Characters that dropped off the ladder are left
    untouched (their `last_seen_on_ladder` simply stops advancing).
    """
    now = clock()
    require_crawlable(session, league_id, now)
    snapshot = LadderSnapshot(league_id=league_id, pulled_at=now)
    seen: set[str] = set()
    pages = MAX_PAGES
    page = 0
    while page < pages:
        response = client.get(
            LADDER_URL,
            params={"id": league_id, "offset": str(page * PAGE_SIZE), "limit": str(PAGE_SIZE)},
        )
        if response.status_code != 200:
            raise UnexpectedResponseError(
                f"ladder page {page} returned HTTP {response.status_code}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise LadderFormatError(f"ladder page {page} is not JSON") from exc
        raw_entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(raw_entries, list):
            raise LadderFormatError(f"ladder page {page} has no entries list")
        if page == 0:
            total = _int(data.get("total"))
            if total is not None and total >= 0:
                pages = min(MAX_PAGES, math.ceil(total / PAGE_SIZE))
        parsed = []
        for raw in raw_entries:
            p = _parse_entry(raw)
            if p is None:
                snapshot.malformed_entries += 1
            elif p["id"] not in seen:
                seen.add(p["id"])
                parsed.append(p)
        if parsed:
            snapshot.entries.extend(_upsert_page(session, league_id, parsed, salt, now))
        snapshot.pages += 1
        if on_page is not None:
            on_page(page)
        page += 1
        if len(raw_entries) < PAGE_SIZE:
            break
    if snapshot.malformed_entries:
        logger.warning("Ladder pull skipped %d malformed entries", snapshot.malformed_entries)
    return snapshot

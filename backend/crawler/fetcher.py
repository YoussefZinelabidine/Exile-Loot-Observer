"""Character fetcher: gear and passive tree of ladder characters into `raw_gear`.

Per character: `get-items` (costs one budget unit) then `get-passive-skills`; both bodies are
validated as JSON objects, gzip-compressed and stored as the latest row per (character, kind)
with the sha256 of the uncompressed body. Every request goes through `SafeHttpClient`.

ASSUMPTIONS about GGG's character-window errors (undocumented; confirm at the smoke test):
- HTTP 403 means the profile/characters are private      -> status `skip_private`
- HTTP 404 means the character or account does not exist -> status `skip_missing`
- any other non-200 status, a body that is not a JSON object, or a network error is a
  failure (429 never reaches here: the client turns it into a breaker trip and an exception).

How a missing tree is marked (no schema change): items stored, tree not. The character gets
`last_fetched` from the items fetch and its `raw_gear` passives row is absent or older than its
items row; `priority.py` reads exactly that as "tree missing" and retries only the tree first.

A 403/404 on the tree request sets the same skip status as on the items request. A tree-only
retry is tried at most once per character per UTC day.

Counting toward "5 failures in a row": failures and the skip_private / skip_missing answers
(both are requests GGG may count as invalid). A fully successful character resets the count.
"""

import gzip
import hashlib
import json
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final

import httpx
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.common.models import Character, RawGear
from backend.crawler.clock import Clock, system_clock
from backend.crawler.constants import DAILY_CHARACTER_MAX
from backend.crawler.errors import DailyBudgetExceededError, UnexpectedResponseError
from backend.crawler.http_client import SafeHttpClient
from backend.crawler.ladder import LadderSnapshot
from backend.crawler.leagues import AlertFn, _default_alert, require_crawlable
from backend.crawler.priority import FetchTask, load_candidates, prioritise
from backend.crawler.sampling import adaptive_enabled, load_sampling_context, prioritise_adaptive

logger = logging.getLogger(__name__)

ITEMS_URL: Final[str] = "https://www.pathofexile.com/character-window/get-items"
PASSIVES_URL: Final[str] = "https://www.pathofexile.com/character-window/get-passive-skills"
MAX_CONSECUTIVE_FAILURES: Final[int] = 5
PROGRESS_EVERY: Final[int] = 25

SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass
class FetchOutcome:
    """What one `fetch` call did."""

    attempted: int = 0
    stored_full: int = 0
    tree_retried: int = 0
    tree_failed: int = 0
    skipped_private: int = 0
    skipped_missing: int = 0
    failures: int = 0
    budget_exhausted: bool = False
    failure_streak_stop: bool = False
    deadline_reached: bool = False
    nothing_to_do: bool = False
    cap_reached: bool = False


class _Result:
    OK = "ok"
    PRIVATE = "private"
    MISSING = "missing"
    FAILURE = "failure"


def _params(account_name: str, character_name: str) -> dict[str, str]:
    return {"accountName": account_name, "character": character_name, "realm": "pc"}


class CharacterFetcher:
    """Fetches characters from a `LadderSnapshot` by priority."""

    def __init__(
        self,
        *,
        client: SafeHttpClient,
        session_factory: SessionFactory,
        alert: AlertFn | None = None,
        clock: Clock = system_clock,
        max_consecutive_failures: int = MAX_CONSECUTIVE_FAILURES,
        adaptive: bool | None = None,
    ) -> None:
        self._client = client
        # None = follow ELO_ADAPTIVE_SAMPLING (default on) when each fetch starts. Sampling only
        # reorders the queue; it has no access to the budget, limiter or breaker.
        self._adaptive = adaptive
        self._session_factory = session_factory
        self._alert = alert or _default_alert
        self._clock = clock
        self._max_failures = max_consecutive_failures
        # Tree attempts made today per character (in memory: at most one tree-only retry per
        # character per UTC day; a restart forgets it, which at worst allows one extra try).
        self._tree_attempts: dict[str, date] = {}

    # ---- requests ------------------------------------------------------------------------

    def _request(self, url: str, task: FetchTask) -> tuple[str, bytes | None]:
        """One GET; returns (result, raw body when OK). Refusals from the client propagate
        (except an exhausted budget, which the caller handles)."""
        entry = task.entry
        try:
            response = self._client.get(
                url, params=_params(entry.account_name or "", entry.character_name)
            )
        except (httpx.HTTPError, UnexpectedResponseError):
            return _Result.FAILURE, None
        if response.status_code == 403:
            return _Result.PRIVATE, None
        if response.status_code == 404:
            return _Result.MISSING, None
        if response.status_code != 200:
            return _Result.FAILURE, None
        body = response.content
        try:
            parsed: Any = json.loads(body)
        except ValueError:
            return _Result.FAILURE, None
        if not isinstance(parsed, dict):
            return _Result.FAILURE, None
        return _Result.OK, body

    # ---- storage -------------------------------------------------------------------------

    @staticmethod
    def _store_gear(session: Session, cid: str, kind: str, body: bytes, at: datetime) -> None:
        table = RawGear.__table__
        values = {
            "character_id": cid,
            "kind": kind,
            "fetched_at": at,
            "body": gzip.compress(body, mtime=0),
            "sha256": hashlib.sha256(body).hexdigest(),
        }
        stmt = insert(table).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[table.c.character_id, table.c.kind],
            set_={k: stmt.excluded[k] for k in ("fetched_at", "body", "sha256")},
        )
        session.execute(stmt)

    @staticmethod
    def _set_status(session: Session, cid: str, status: str) -> None:
        session.execute(update(Character).where(Character.id == cid).values(status=status))

    # ---- one character -------------------------------------------------------------------

    def _fetch_one(self, session: Session, task: FetchTask, outcome: FetchOutcome) -> str:
        """Run one task. Returns `ok` (fully successful), `private`, `missing` or `failure`."""
        cid = task.entry.character_id
        if task.kind == "full":
            result, body = self._request(ITEMS_URL, task)  # may raise DailyBudgetExceededError
            if result == _Result.PRIVATE:
                self._set_status(session, cid, "skip_private")
                session.commit()
                outcome.skipped_private += 1
                return result
            if result == _Result.MISSING:
                self._set_status(session, cid, "skip_missing")
                session.commit()
                outcome.skipped_missing += 1
                return result
            if result != _Result.OK or body is None:
                outcome.failures += 1
                return _Result.FAILURE
            now = self._clock()
            self._store_gear(session, cid, "items", body, now)
            session.execute(
                update(Character).where(Character.id == cid).values(last_fetched=now, status="ok")
            )
            session.commit()
        self._tree_attempts[cid] = self._clock().date()
        result, body = self._request(PASSIVES_URL, task)
        if result == _Result.PRIVATE:
            self._set_status(session, cid, "skip_private")
            session.commit()
            outcome.skipped_private += 1
            return result
        if result == _Result.MISSING:
            self._set_status(session, cid, "skip_missing")
            session.commit()
            outcome.skipped_missing += 1
            return result
        if result == _Result.OK and body is not None:
            self._store_gear(session, cid, "passives", body, self._clock())
            session.commit()
            if task.kind == "full":
                outcome.stored_full += 1
            else:
                outcome.tree_retried += 1
            return _Result.OK
        # Tree failed (or the character vanished between the two requests): keep the items,
        # leave the passives row absent/older, retry the tree at the next refresh.
        outcome.tree_failed += 1
        outcome.failures += 1
        return _Result.FAILURE

    # ---- the loop ------------------------------------------------------------------------

    def _order(self, session: Session, league_id: str, candidates: list, now: datetime) -> list:
        """The task order: adaptive sampling when on, the plain priority order otherwise (or if
        reading the sampling data fails: sampling must never stop the crawler)."""
        default = prioritise(candidates, now)
        adaptive = adaptive_enabled() if self._adaptive is None else self._adaptive
        if not adaptive:
            return default
        try:
            ctx = load_sampling_context(session, league_id)
        except Exception as exc:
            session.rollback()
            logger.warning("Adaptive sampling unavailable (%s); default order", type(exc).__name__)
            return default
        ordered = prioritise_adaptive(candidates, now, ctx, default)
        logger.info(
            "adaptive sampling: %d tasks queued (default order would queue %d)",
            len(ordered),
            len(default),
        )
        return ordered

    def _log_progress(self, outcome: FetchOutcome) -> None:
        """One INFO line with counts only (no ids, names or account data)."""
        logger.info(
            "characters fetched %d (%d ok / %d private / %d missing / %d failed), "
            "daily budget used %d of %d",
            outcome.attempted,
            outcome.stored_full + outcome.tree_retried,
            outcome.skipped_private,
            outcome.skipped_missing,
            outcome.failures,
            self._client.budget_used_today(),
            DAILY_CHARACTER_MAX,
        )

    def fetch(
        self,
        snapshot: LadderSnapshot,
        *,
        deadline: datetime | None = None,
        max_characters: int | None = None,
    ) -> FetchOutcome:
        """Fetch by priority until the snapshot is done, the budget is spent, five requests in a
        row went wrong, `deadline` passes (so the next ladder pull is never delayed), or
        `max_characters` characters were attempted in this call (an optional extra cap that can
        only lower usage; the daily budget and the client's checks still apply first).

        Pacing comes only from the limiter inside the client. Refusals (breaker, hard stop, 429,
        ...) propagate as exceptions and end the whole run.
        """
        outcome = FetchOutcome()
        with self._session_factory() as session:
            now = self._clock()
            today = now.date()
            candidates = load_candidates(session, snapshot)
            tasks = [
                t
                for t in self._order(session, snapshot.league_id, candidates, now)
                if not (t.kind == "tree" and self._tree_attempts.get(t.entry.character_id) == today)
            ]
            if not tasks:
                outcome.nothing_to_do = True
                return outcome
            streak = 0
            for task in tasks:
                if deadline is not None and self._clock() >= deadline:
                    outcome.deadline_reached = True
                    break
                if max_characters is not None and outcome.attempted >= max_characters:
                    outcome.cap_reached = True
                    break
                require_crawlable(session, snapshot.league_id, self._clock())
                outcome.attempted += 1
                try:
                    result = self._fetch_one(session, task, outcome)
                except DailyBudgetExceededError:
                    outcome.attempted -= 1
                    outcome.budget_exhausted = True
                    logger.info("Daily character budget spent; fetching resumes next UTC day")
                    break
                if outcome.attempted % PROGRESS_EVERY == 0:
                    self._log_progress(outcome)
                if result == _Result.OK:
                    streak = 0
                else:
                    streak += 1
                    if streak >= self._max_failures:
                        outcome.failure_streak_stop = True
                        self._alert(
                            f"Character fetching stopped: {streak} failed or invalid "
                            "requests in a row (not rate limits). Will try again after the "
                            "next ladder pull.",
                            level="error",
                        )
                        break
            self._log_progress(outcome)
        return outcome

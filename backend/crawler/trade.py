"""Trade-site request layer for the validation job (P5-C1): query shapes, paced requests, parsing.

Every request goes through `SafeHttpClient` (endpoint table, shared limiter at 80 %, shared
breaker / hard stop, any 429 trips the breaker). On top of that this layer adds:

* the job's own minimum gap of `VALIDATION_MIN_GAP_SECONDS` between two requests of the same
  kind (start pace 1 search + 1 fetch per 5 s; the limiter and the live headers can only slow it);
* the hard-coded nightly caps (`VALIDATION_NIGHTLY_*_MAX`), counted when a request is about to be
  sent and persisted through `on_count` after every request;
* the time window: nothing is sent unless `in_window()` is true (checked before each request, so
  a request already waiting for the limiter can finish a few seconds after 06:00).

Sampling: which listings are looked at depends ONLY on item class and price bucket. Nothing in
this module knows ELO's mods, scores or aggregation (a test checks the imports).

Query shape (the trade site's own): `type_filters.category` = the patch file's `trade_category`;
`rarity` rare; `identified` true; `corrupted` false; `sale_type` priced; `indexed` 1day; `price`
with min/max in chaos (no `option` key: the site's default is chaos equivalent); `status` any;
sort price ascending.
"""

import copy
import gzip
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from urllib.parse import quote

import httpx

from backend.crawler.clock import Clock, SleepFn, system_clock, system_sleep
from backend.crawler.constants import (
    VALIDATION_MIN_GAP_SECONDS,
    VALIDATION_NIGHTLY_FETCH_MAX,
    VALIDATION_NIGHTLY_SEARCH_MAX,
)
from backend.crawler.endpoints import MAX_FETCH_IDS
from backend.crawler.http_client import SafeHttpClient

logger = logging.getLogger(__name__)

SEARCH_URL: Final[str] = "https://www.pathofexile.com/api/trade/search/{league}"
FETCH_URL: Final[str] = "https://www.pathofexile.com/api/trade/fetch/{ids}"

# (min, max) in chaos; None = open. Both ends inclusive on the trade site, so a listing priced
# exactly at a border can appear in two buckets (the store keeps one row per listing id).
PRICE_BUCKETS: Final[tuple[tuple[float, float | None], ...]] = (
    (1, 5),
    (5, 20),
    (20, 100),
    (100, 500),
    (500, None),
)


def bucket_label(low: float, high: float | None) -> str:
    return f"{low:g}-{high:g}" if high is not None else f"{low:g}+"


class TradeFailure(Exception):
    """A response that is not usable (HTTP status other than 200, or an unexpected shape)."""


class CapReached(Exception):
    """A hard nightly cap (or a lower cap given on the command line) is used up."""


class OutsideWindow(Exception):
    """The 01:00-06:00 local window is over (or has not started)."""


def build_search_query(category: str, low: float, high: float | None) -> dict[str, Any]:
    price: dict[str, Any] = {"min": low}  # no `option`: the site's default is chaos equivalent
    if high is not None:
        price["max"] = high
    return {
        "query": {
            "status": {"option": "any"},
            "filters": {
                "type_filters": {
                    "filters": {
                        "category": {"option": category},
                        "rarity": {"option": "rare"},
                    }
                },
                "misc_filters": {
                    "filters": {
                        "identified": {"option": "true"},
                        "corrupted": {"option": "false"},
                    }
                },
                "trade_filters": {
                    "filters": {
                        "sale_type": {"option": "priced"},
                        "indexed": {"option": "1day"},
                        "price": price,
                    }
                },
            },
        },
        "sort": {"price": "asc"},
    }


def spread_evenly(ids: list[str], n: int) -> list[str]:
    """`n` ids spread evenly over the (price-ascending) result list; deterministic."""
    if n <= 0:
        return []
    if len(ids) <= n:
        return list(ids)
    if n == 1:
        return [ids[len(ids) // 2]]
    picks = sorted({round(i * (len(ids) - 1) / (n - 1)) for i in range(n)})
    return [ids[i] for i in picks]


@dataclass(frozen=True)
class Listing:
    """One fetched listing, without anything that identifies the seller in plain text."""

    id: str
    base_type: str | None
    ilvl: int | None
    price_amount: float | None
    price_currency: str | None
    indexed_at: datetime | None
    account_name: str | None  # in memory only; the store keeps only its hash
    item_gz: bytes  # gzip JSON {"item": ..., "listing": {"indexed", "price"}}


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def parse_listing(entry: Any) -> Listing | None:
    """One element of the fetch `result` list; None for a null or malformed entry."""
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        return None
    item = entry.get("item")
    listing = entry.get("listing")
    if not isinstance(item, dict) or not isinstance(listing, dict):
        return None
    price = listing.get("price") if isinstance(listing.get("price"), dict) else {}
    amount = price.get("amount")
    account = listing.get("account")
    name = account.get("name") if isinstance(account, dict) else None
    base = item.get("baseType")
    ilvl = item.get("ilvl")
    kept = {
        "item": copy.deepcopy(item),
        "listing": {"indexed": listing.get("indexed"), "price": price or None},
    }
    return Listing(
        id=entry["id"],
        base_type=base if isinstance(base, str) else None,
        ilvl=ilvl if isinstance(ilvl, int) and not isinstance(ilvl, bool) else None,
        price_amount=float(amount) if isinstance(amount, int | float) else None,
        price_currency=price.get("currency") if isinstance(price.get("currency"), str) else None,
        indexed_at=_time(listing.get("indexed")),
        account_name=name if isinstance(name, str) and name else None,
        item_gz=gzip.compress(json.dumps(kept, sort_keys=True).encode("utf-8"), mtime=0),
    )


class TradeApi:
    """Paced, capped, window-guarded trade requests on top of the safe client."""

    def __init__(
        self,
        client: SafeHttpClient,
        *,
        in_window: Callable[[], bool],
        searches_used: int = 0,
        fetches_used: int = 0,
        max_searches: int = VALIDATION_NIGHTLY_SEARCH_MAX,
        max_fetches: int = VALIDATION_NIGHTLY_FETCH_MAX,
        on_count: Callable[[int, int], None] | None = None,
        clock: Clock = system_clock,
        sleep: SleepFn = system_sleep,
        min_gap: float = VALIDATION_MIN_GAP_SECONDS,
    ) -> None:
        if (
            max_searches > VALIDATION_NIGHTLY_SEARCH_MAX
            or max_fetches > VALIDATION_NIGHTLY_FETCH_MAX
        ):
            raise ValueError("a nightly cap can only be lowered, never raised")
        if min_gap < VALIDATION_MIN_GAP_SECONDS:
            raise ValueError("the minimum gap between requests can only be raised")
        self._client = client
        self._in_window = in_window
        self.searches = searches_used
        self.fetches = fetches_used
        self._max_searches = max_searches
        self._max_fetches = max_fetches
        self._on_count = on_count
        self._clock = clock
        self._sleep = sleep
        self._min_gap = min_gap
        self._last: dict[str, datetime] = {}
        self.last_total = 0  # `total` of the latest search (the bucket's full size)

    def _before(self, kind: str, used: int, cap: int) -> None:
        if not self._in_window():
            raise OutsideWindow("outside the 01:00-06:00 local window")
        if used >= cap:
            raise CapReached(f"nightly {kind} cap of {cap} reached")
        last = self._last.get(kind)
        if last is not None:
            gap = (self._clock() - last).total_seconds()
            if gap < self._min_gap:
                self._sleep(self._min_gap - gap)
                if not self._in_window():
                    raise OutsideWindow("outside the 01:00-06:00 local window")

    def _counted(self, kind: str) -> None:
        self._last[kind] = self._clock()
        if kind == "search":
            self.searches += 1
        else:
            self.fetches += 1
        if self._on_count is not None:
            self._on_count(self.searches, self.fetches)

    def search(self, league: str, query: dict[str, Any]) -> tuple[str, list[str]]:
        """POST a search; returns (query id, result ids in the site's order)."""
        self._before("search", self.searches, self._max_searches)
        self._counted("search")
        try:
            response = self._client.post(
                SEARCH_URL.format(league=quote(league, safe="")), json=query
            )
        except httpx.HTTPError as exc:
            raise TradeFailure(f"search failed ({type(exc).__name__})") from exc
        self._last["search"] = self._clock()
        if response.status_code != 200:
            raise TradeFailure(f"search returned HTTP {response.status_code}")
        try:
            body = response.json()
            query_id, result = body["id"], body["result"]
        except (ValueError, KeyError, TypeError) as exc:
            raise TradeFailure("search response has an unexpected shape") from exc
        if (
            not isinstance(query_id, str)
            or not isinstance(result, list)
            or not all(isinstance(i, str) for i in result)
        ):
            raise TradeFailure("search response has an unexpected shape")
        total = body.get("total")
        self.last_total = (
            total if isinstance(total, int) and not isinstance(total, bool) else len(result)
        )
        return query_id, result

    def fetch(self, ids: list[str], query_id: str | None = None) -> list[Any]:
        """GET up to 10 listings; returns the raw `result` list (null for unavailable ids)."""
        if not ids or len(ids) > MAX_FETCH_IDS:
            raise ValueError(f"fetch takes 1 to {MAX_FETCH_IDS} ids")
        self._before("fetch", self.fetches, self._max_fetches)
        self._counted("fetch")
        params = {"query": query_id} if query_id else None
        try:
            response = self._client.get(FETCH_URL.format(ids=",".join(ids)), params=params)
        except httpx.HTTPError as exc:
            raise TradeFailure(f"fetch failed ({type(exc).__name__})") from exc
        self._last["fetch"] = self._clock()
        if response.status_code != 200:
            raise TradeFailure(f"fetch returned HTTP {response.status_code}")
        try:
            result = response.json()["result"]
        except (ValueError, KeyError, TypeError) as exc:
            raise TradeFailure("fetch response has an unexpected shape") from exc
        if not isinstance(result, list):
            raise TradeFailure("fetch response has an unexpected shape")
        return result

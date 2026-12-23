"""The hard-coded table of GGG endpoints the crawler may call.

The rate-limit policy and the budget cost are derived from the endpoint, never supplied by
the caller. Any other host, scheme, port or path is refused before anything is sent.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final
from urllib.parse import urlsplit

import httpx

from backend.crawler.constants import (
    POLICY_CHARACTER,
    POLICY_ITEMS,
    POLICY_LADDER_VIEW,
    POLICY_TRADE_FETCH,
    POLICY_TRADE_SEARCH,
)
from backend.crawler.errors import EndpointNotAllowedError

ALLOWED_HOST: Final[str] = "www.pathofexile.com"


@dataclass(frozen=True)
class Endpoint:
    """Rate-limit policy of an endpoint and whether a request costs one budget unit."""

    policy: str
    charges_budget: bool = False
    method: str = "GET"


ENDPOINTS: Final[Mapping[str, Endpoint]] = MappingProxyType(
    {
        "/api/leagues": Endpoint(POLICY_LADDER_VIEW),
        "/api/ladders": Endpoint(POLICY_LADDER_VIEW),
        "/character-window/get-characters": Endpoint(POLICY_CHARACTER),
        "/character-window/get-passive-skills": Endpoint(POLICY_CHARACTER),
        "/character-window/get-items": Endpoint(POLICY_ITEMS, charges_budget=True),
    }
)


# Trade endpoints have a variable last path segment (league / result ids), so they are matched
# by prefix; the segment must fit the pattern. Search is POST only, fetch is GET only.
_TRADE_SEARCH_PREFIX: Final[str] = "/api/trade/search/"
_TRADE_FETCH_PREFIX: Final[str] = "/api/trade/fetch/"
TRADE_SEARCH: Final[Endpoint] = Endpoint(POLICY_TRADE_SEARCH, method="POST")
TRADE_FETCH: Final[Endpoint] = Endpoint(POLICY_TRADE_FETCH)
MAX_FETCH_IDS: Final[int] = 10
_LEAGUE_RE: Final[re.Pattern[str]] = re.compile(r"[^/\x00-\x1f]{1,100}")
_IDS_RE: Final[re.Pattern[str]] = re.compile(r"[0-9a-fA-F]{1,64}(,[0-9a-fA-F]{1,64}){0,9}")


def _match_path(path: str) -> Endpoint | None:
    endpoint = ENDPOINTS.get(path)
    if endpoint is not None:
        return endpoint
    if path.startswith(_TRADE_SEARCH_PREFIX):
        if _LEAGUE_RE.fullmatch(path[len(_TRADE_SEARCH_PREFIX) :]):
            return TRADE_SEARCH
    elif path.startswith(_TRADE_FETCH_PREFIX):
        if _IDS_RE.fullmatch(path[len(_TRADE_FETCH_PREFIX) :]):
            return TRADE_FETCH
    return None


def resolve_endpoint(url: str, method: str = "GET") -> Endpoint:
    """Return the table entry for `url`, or raise EndpointNotAllowedError.

    Requires https, host `www.pathofexile.com`, the default port, no credentials in the URL
    and an exact path match from `ENDPOINTS` (or a trade search/fetch path with a valid last
    segment) with the endpoint's one allowed method. The query string is not part of the match.
    """
    try:
        parsed = httpx.URL(url)
        scheme = parsed.scheme
        host = parsed.host.lower()  # IDNA problems surface here
        port = parsed.port
        path = parsed.path
        # `userinfo` or any "@" in the netloc (also catches an empty `https://@host`)
        has_userinfo = bool(parsed.userinfo) or "@" in urlsplit(url).netloc
    except Exception as exc:  # InvalidURL, IDNA/UnicodeError, ValueError, ...
        raise EndpointNotAllowedError(f"Invalid URL ({type(exc).__name__})") from exc
    if scheme != "https" or host != ALLOWED_HOST or port is not None or has_userinfo:
        raise EndpointNotAllowedError(f"Host not allowed: {host!r}")
    endpoint = _match_path(path)
    if endpoint is None:
        raise EndpointNotAllowedError(f"Path not allowed: {path!r}")
    if endpoint.method != method.upper():
        raise EndpointNotAllowedError(f"Method {method} not allowed for {path!r}")
    return endpoint

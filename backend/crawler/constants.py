"""Crawler safety constants. Plain module constants, never read from config or env."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

RATE_LIMIT_CAP_FRACTION: Final[float] = 0.8

# Hard-coded: no setting can raise it.
DAILY_CHARACTER_MAX: Final[int] = 1700  # items + tree

DEFAULT_RETRY_AFTER_SECONDS: Final[int] = 3600

POLICY_LADDER_VIEW: Final[str] = "ladder-view"
POLICY_CHARACTER: Final[str] = "backend-character-request-limit"
POLICY_ITEMS: Final[str] = "backend-item-request-limit"
# Official trade site (validation only). ASSUMED policy names and limits, from public community
# knowledge and NOT yet measured by us: the first live smoke test must confirm both. A different
# policy name in a response trips the breaker (client rule), so a wrong guess fails closed.
POLICY_TRADE_SEARCH: Final[str] = "trade-search-request-limit"
POLICY_TRADE_FETCH: Final[str] = "trade-fetch-request-limit"

# Hard-coded nightly caps of the validation job (like DAILY_CHARACTER_MAX: no setting raises them).
VALIDATION_NIGHTLY_SEARCH_MAX: Final[int] = 300
VALIDATION_NIGHTLY_FETCH_MAX: Final[int] = 1500
# The job's own minimum gap between two requests of the same kind (start pace: 1 per 5 s);
# the limiter's 80 % rule and the live headers can only make it slower.
VALIDATION_MIN_GAP_SECONDS: Final[float] = 5.0

# Measurements of 19 Nov 2026: per policy, a list of (max_hits, period_seconds).
# Reference values only: the limiter always follows the live headers. The ladder
# 15:10 rule mentioned in HANDOFF is unconfirmed (open question).
MEASURED_LIMITS: Final[Mapping[str, tuple[tuple[int, int], ...]]] = MappingProxyType(
    {
        POLICY_LADDER_VIEW: ((5, 5), (10, 10)),
        POLICY_CHARACTER: ((15, 60), (90, 1800), (180, 7200)),
        POLICY_ITEMS: ((30, 60), (90, 1800), (180, 7200)),
        POLICY_TRADE_SEARCH: ((8, 10), (15, 60), (60, 300)),
        POLICY_TRADE_FETCH: ((12, 4), (16, 12)),
    }
)

# Longest hold ever applied after a 429, whatever Retry-After says (30 days).
MAX_RETRY_AFTER_SECONDS: Final[int] = 30 * 24 * 3600

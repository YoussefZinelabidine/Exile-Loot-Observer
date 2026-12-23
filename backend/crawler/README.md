# backend/crawler/

The only code allowed to send requests to GGG: safe HTTP client, the one shared rate limiter, circuit breaker, ladder crawler, character fetcher, home-side update monitor, adaptive sampling, and the request layer of the validation searches.

- **Owner:** crawler agent.
- **Safety rules (non-negotiable, design section "Crawler → Safety rules"):**
  - Hard cap at 80% of every measured rate limit.
  - Hard-coded daily maximum of 1,700 characters (items + tree); no setting can raise it.
  - One shared rate limiter for every crawler and validation job; requests spread evenly across each window.
  - Circuit breaker: any 429 stops all jobs for at least `Retry-After` (default 1 hour) and sends a Discord alert.
  - Logged out, one machine, owner's home IP, no proxies, no IP rotation, no multiple accounts. User-Agent names the app and a contact email.
- **Development:** no live calls to GGG. Work from recorded responses and fixtures only.

## Adaptive sampling and update monitor (P4-C1)

- `sampling.py`: reorders (never adds to) the fetch queue; `ELO_ADAPTIVE_SAMPLING=0` restores the plain `priority.py` order. It has no access to the budget, limiter or breaker.
- `python -m backend.crawler.monitor [--skip-leagues] [--skip-upstream] [--force-upstream]`: reads the leagues through the shared limiter (cached 6 h in `ELO_DATA_DIR/leagues-cache.json`, no force option), writes `new-league.json` and alerts on a new challenge league (the crawler then waits in-process until 48 h after `startAt`), and checks RePoE / poe.re / skill tree versions against the active ones (`upstream-status.json`, once per 6 h). Downloads and activates nothing.

## Validation trade requests (P5-C1)

`python -m backend.crawler.validate --league <id> [--per-bucket N] [--max-searches N] [--max-fetches N]`: overnight only (01:00-06:00 local; outside it exit 1 with no marker, at 06:00 it stops), hard nightly caps of 300 searches and 1,500 fetches (constants; the options can only lower them), own lock `validate.lock`, shares the stop marker, the breaker and the hard stop. Trade search/fetch go through `SafeHttpClient` and the shared limiter (policies `trade-search-request-limit` / `trade-fetch-request-limit`: names and starting limits are ASSUMED until the first live smoke test). Listings go to `trade_listings` (migration 0005; the seller is stored only as a salted hash). Code: `trade.py` (query, pacing, parsing), `trade_store.py`, `validate.py`.

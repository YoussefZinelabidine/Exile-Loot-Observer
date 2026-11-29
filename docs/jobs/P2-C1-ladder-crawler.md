# P2-C1 · League and ladder crawler

- **Agent:** crawler agent (Sonnet) · **Status:** questions answered 2026-11-24 (all recommendations accepted, see P2-overview); waiting for "implement" go-ahead
- **Design sections:** Crawler (cycle, change detection, league reset, invalid requests); Implementation → Backend 4

## Goal

Read the league list, pick the softcore trade challenge league (never hard-coded), pull the full ladder (75 pages × 200, top 15,000) through `SafeHttpClient` only, and upsert `leagues` and `characters`.

## Files

`backend/crawler/**` (new: `leagues.py`, `ladder.py`, `run.py`) and tests. `backend/common/models.py` is read-only for this job; schema changes go through the backend agent.

## Behaviour

- League pick and new-league handling per questions 1–2. A new league is recorded with `crawl_allowed_from = first_seen + pause`.
- Ladder pages: `/api/ladders?id=<league>&offset=<n>&limit=200`. Entries without `public: true` are stored with status `skip_private` and never fetched. Account names become an HMAC (decision 10); plain names are handled per question 3.
- Upsert `level`, `class`, `experience`, `ladder_rank`, `last_seen_on_ladder`; derive "experience moved" for the fetcher.
- Any refusal from the client (breaker, hard stop, budget, policy mismatch) stops the run cleanly; no retries that bypass the client.
- Entry point and schedule per questions 4 and 7.

## Acceptance tests (offline)

Hand-written responses in the documented shapes via `httpx.MockTransport` (replaced by real recordings after the smoke test): league pick incl. zero or several matches; a full 75-page pull; private entries; a character leaving the ladder; a new league appearing (pause respected); a 429 mid-pull stops the run; Postgres tests on `elo_test`.

## Safety

Every request goes through `SafeHttpClient.create(...)` with the Postgres store. No request outside the endpoint table. No live calls (the smoke test is P2-S).

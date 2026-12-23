# P2-C2 · Character fetcher

- **Agent:** crawler agent (Sonnet) · **Status:** questions answered 2026-11-24 (all recommendations accepted, see P2-overview); waiting for "implement" go-ahead
- **Design sections:** Crawler (change detection, invalid requests, fallback); Implementation → Backend 5

## Goal

Spend the daily budget (1,700 characters) by priority: for each chosen character fetch `get-items` then `get-passive-skills`, store both gzip-compressed in `raw_gear` (latest per character and kind), and update `last_fetched` and status.

## Files

`backend/crawler/**` (new: `fetcher.py`, `priority.py`) and tests.

## Behaviour

- Priority per question 5. Characters with a `skip_*` status are never fetched.
- Private, renamed or deleted characters (404 or the API's private error) get status `skip_private` / `skip_missing` and are never retried (GGG restricts clients with many invalid requests).
- Items/tree failure handling per question 6.
- If character fetches keep failing (5 non-429 errors in a row): stop and alert (design: "if character fetches fail, stop").
- Uses the plain account names from the latest ladder pull (question 3).

## Acceptance tests (offline)

Priority order; budget exhaustion stops for the day; private and missing handling; items OK but tree failing; repeated failures stop with an alert; raw gear stored compressed with its sha256; Postgres tests on `elo_test`.

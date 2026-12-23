# Phase 2 status (2026-11-25)

All eight Phase 2 jobs are built and have passed the Opus review. The live smoke test (P2-S) has not run. Nothing in Phase 2 is committed yet.

| Job | Agent | Review |
| --- | --- | --- |
| P2-C1 League and ladder crawler | Crawler | PASS (2 rounds) |
| P2-C2 Character fetcher | Crawler | PASS (2 rounds) |
| P2-S smoke-test script (`backend/crawler/smoke.py`) | Crawler | PASS (2 rounds) — not run yet |
| P2-B1 Migration 0002 (builds, natural rates, aggregates) | Backend | PASS (2 rounds) |
| P2-B2 Build classifier | Backend | PASS (2 rounds) |
| P2-B3 Natural roll simulator | Backend | PASS (2 rounds) |
| P2-B4 Aggregation | Backend | PASS (2 rounds; every formula recomputed by hand) |
| P2-F1 Snapshot loader (TS + Rust download/cache) | Frontend | PASS (2 rounds) — Rust not compiled |
| P2-F2 Check an item screen | Frontend | PASS (2 rounds) |

Scoring parity: app and Python engines identical on 6,000 random verdicts and 2,400 market-demand calls (re-run after the per-class `low_data` change).

Checks on 2026-11-25: backend `pytest` 611 passed (Postgres tests on a throwaway `elo_test_*` database, dropped afterwards); `ruff` clean; `gen_models --check` OK. App `pnpm check` 0 errors, `pnpm test` 164 passed (2 todo), `pnpm build` OK. Main dev database untouched (0 tables).

Decisions: `docs/decisions.md`, Phase 2 section (P2-1 … P2-40).

## Before the smoke test (owner)

1. Run the migrations on the dev database: `.\.venv\Scripts\alembic.exe upgrade head` (creates the 0001 and 0002 tables, including the crawler state tables the smoke test uses).
2. Add `ELO_CONTACT_EMAIL` (project account email) and `ELO_PROJECT_URL` to `.env`.
3. Approve the run. It sends at most 6 requests (1 leagues, 1 ladder page, items + tree for 2 characters, 2 budget units), saves sanitised responses (no account or character names) and stops. Not during the first 48 h of a league launch.

## What the smoke test will confirm

Real response shapes (leagues list, ladder `{total, entries[]}` and the `public` flag, `startAt`), the policy names per endpoint, items/tree body shapes, rate-limit headers. 403 = private and 404 = missing stay assumptions until a real case is seen. The recordings replace the hand-written `ggg_shapes.py` fixtures.

## Still open

- Windows SDK → `cargo check` and first `pnpm tauri dev` (Rust download + cache commands and IPC shapes unverified).
- Public data repository for snapshots (P2-20), needed in Phase 3.
- First real static-data download (P1-B2), needed before the simulator and classifier run on real data.
- Week-one checks on real data: classifier rules (DoT tag, totals), crawler assumptions.
- Known v1 bias: demand counts rare items only (P2-40).

# P3-R2 — Commands needed to start data collection

Decision: P3-25. Two agents, separate folders, no live calls while coding. Each part gets tests, ruff on its own folder, and a fresh Opus review.

## A. Backend agent — static-data activation (`backend/importers/`)

Today `python -m backend.importers.run` downloads into `ELO_DATA_DIR` but writes nothing to the database, and nothing calls `registry.record_result`, `registry.activate` or `DataStore.set_active` outside tests. The classifier and the patch builder read only the active version (`DataStore.active_version`).

1. `backend/importers/run.py`: after the downloads, record every result in `data_versions` with `registry.record_result` (staged / rejected; unchanged and failed write nothing — existing behaviour of that function), in one `session_scope()` transaction. Update the module docstring. Still activates nothing.
2. New `python -m backend.importers.activate` (`backend/importers/activate.py`):
   - For each source (`repoe`, `poere`, `skilltree`): the candidate is its newest `staged` row (by `fetched_at`) that is newer than the active row, if any. A source with no candidate is reported "nothing to activate".
   - Cross-check before anything changes: when RePoE or poe.re has a candidate, the RePoE and poe.re versions that would be active afterwards must pass `check_patch_versions` (same game patch). If not, print why and activate nothing (exit 1).
   - Prints, per source, `active <old or none> -> <new>`; then switches each candidate: `DataStore.set_active` (folder `ACTIVE` pointer) and `registry.activate` (DB row) — the DB change committed only after all pointers are written; if a pointer write fails, nothing is committed and the error is printed (exit 1).
   - `--source <name> --version <v>`: activate that exact stored + recorded version (rollback). Runs the same RePoE/poe.re patch cross-check.
   - `--dry-run`: print the plan, change nothing.
   - Exit codes: 0 done (or nothing to do), 1 check failed / error, 2 not configured (`ELO_DATA_DIR` unset).
   - No network.
3. Tests: run records staged rows; activate picks the newest staged; refuses on patch mismatch (nothing changed, pointer and DB both untouched); rollback; dry-run changes nothing; a failing pointer write leaves the DB unchanged.

## B. Backend agent — simulator command (`backend/simulator/`)

New `python -m backend.simulator` (`backend/simulator/__main__.py` + a small `run.py`):

- Refuses (exit 2) when `ELO_DATA_DIR` is unset or there is no active RePoE / poe.re version.
- Builds the patch document in memory with `backend.snapshot.build_patch.build_patch_from_store` and takes `game_patch` and `item_classes` from it; builds tier sets and exclusion maps from the active RePoE `mods.json` / base items with `tier_sets_from_repoe` (only the item classes present in the patch's `item_classes`); runs `simulate_patch` with `SimParams()`; stores with `write_natural_rates(session, game_patch, params, rows, repoe_version=<active>)`.
- `--samples N` (trial run): uses `SimParams(samples=N)`. When N is lower than the default, the run is **not stored** unless `--store` is also given, so a quick trial never becomes the rates the aggregation picks (`newest_natural_run`). Prints the row count and the elapsed time.
- Logs progress (tier set n of m) at INFO so a 40–80 min run is visibly alive.
- Exit codes: 0 stored (or trial done), 1 error, 2 not configured.
- Tests with a small fixture store and `--samples` small: stores a run; trial without `--store` stores nothing; refusal without active data.

## C. Crawler agent — first-run caps (`backend/crawler/`)

`python -m backend.crawler.run` gains optional flags (argparse in `main(argv)`):

- `--max-cycles N`: passed to `run_forever(max_cycles=N)` (already supported).
- `--max-characters N`: total characters fetched by this process (one character = `get-items` + `get-passive-skills`, the same unit the daily budget counts). `CharacterFetcher` gets an optional `max_characters` limit for one `fetch` call; `CrawlRunner` tracks the running total across cycles and passes the remaining amount. When the total is reached, fetching stops, the current cycle finishes normally, and the process exits 0 with a log line.
- No flags = exactly today's behaviour. The caps can only lower usage: the daily budget (1,700), limiter, breaker and hard stop are unchanged and still apply first. N must be ≥ 1.
- Update the module docstring with the first-run example: `python -m backend.crawler.run --max-cycles 1 --max-characters 200`.
- Tests: cap reached mid-snapshot stops fetching and exits 0; cap across two cycles; no flags unchanged; invalid N refused.

## Rules for both agents

- Only your own folders (backend agent: `backend/importers/`, `backend/simulator/`, their tests in `backend/tests/`; crawler agent: `backend/crawler/`). Do not edit `docs/`, `shared/`, or each other's folders.
- No network, never read `.env`, never touch the main dev DB, no git writes.
- Postgres tests with your own suffix: backend `ELO_TEST_DB_SUFFIX=p3r2b`, crawler `p3r2c`.
- Anything unclear: stop and report the question.

## Done when

Full backend suite passes, `ruff check` and `ruff format --check` clean on your folders, short report of files changed.

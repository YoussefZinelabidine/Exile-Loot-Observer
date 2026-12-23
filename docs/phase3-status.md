# Phase 3 status (2026-11-29)

Everything in Phase 3 that can be built without the owner's setup steps is built and has passed the Opus review. Nothing in Phase 3 is committed yet.

| Job | Agent | State |
| --- | --- | --- |
| P3-B1 Patch-file builder | Backend | PASS (2 rounds) |
| P3-B2 Daily-file builder | Backend | PASS (2 rounds) |
| P3-B3 Publisher + nightly pipeline | Backend | PASS (2 rounds) + tidy-ups done (574 passed) |
| P3-F1 Overlay — TypeScript part + Rust spec (`app/src-tauri/OVERLAY.md`) | Frontend | PASS (3 rounds) |
| P3-F1 Overlay — Rust part | Frontend | **blocked: Windows SDK** |
| P3-E2E First end-to-end run | Orchestrator | **blocked: owner setup below** |

Checks on 2026-11-29: backend 572 passed, 105 skipped (all Postgres tests — Docker Desktop off); ruff clean; generated models up to date. App 209 passed (2 todo), 0 type errors, build OK.

Decisions: `docs/decisions.md`, Phase 3 section (P3-1 … P3-21).

## Owner setup still needed

1. **Start Docker Desktop**, then re-run `ELO_TEST_DB_SUFFIX=check .venv\Scripts\python.exe -m pytest -q` (105 Postgres tests, incl. the Phase 3 classify/aggregation/eligibility changes, have not run yet).
2. **Windows SDK** (Visual Studio Installer → Modify → "Desktop development with C++" + a Windows 11 SDK). Unblocks the overlay Rust part and the first compile of all Rust written so far.
3. **Dev database:** `.\.venv\Scripts\alembic.exe upgrade head`.
4. **`.env`:** `ELO_CONTACT_EMAIL`, `ELO_PROJECT_URL`, `ELO_DATA_DIR`, `ELO_ACCOUNT_HASH_SALT`, `ELO_DATA_REPO`, `ELO_GITHUB_TOKEN` (fine-grained: Contents read/write on the data repo only), optionally `ELO_MIN_APP_VERSION`.
5. **Public data repository** (e.g. `elo-data`).

## Then (orchestrator, with owner approval at each live step)

1. Smoke test against GGG (≤ 6 requests).
2. First real static-data download (RePoE, poe.re, skill tree) and natural-roll simulation.
3. First end-to-end run: 1 ladder pull + 200 characters → classify → aggregate → build → publish → app loads the snapshot → check a verdict.
4. Overlay Rust part (after the SDK), then an in-game test of Ctrl+D / Ctrl+Shift+D.

## 2026-11-29 live checks

- Dev DB migrated to 0002 (head). Full backend suite on Postgres: 679 passed before P3-R1.
- First live smoke test (P2-S): 6 requests, all 200, rate-limit policies match the endpoint table. Recordings in `ELO-data/smoke/2026-11-29`.
- P3-R1 (smoke findings, decision P3-24) done and reviewed (PASS): recorded fixtures, smoke 48 h guard, `category.current` warning. 704 passed, ruff clean.
- P3-R2 (decisions P3-25…P3-28) done and reviewed (PASS, A+B after one fix round): `importers.run` records downloads, `python -m backend.importers.activate`, `python -m backend.simulator`, crawler `--max-cycles` / `--max-characters`. Migration 0003 (`rolled_back` status) applied to the dev DB. 741 passed, ruff clean.

## 2026-11-30 first end-to-end run

- Crawl: 1 ladder pull (75 pages, 15,000 characters, 11,193 public) + 200 characters (199 stored, 1 missing); no 429, breaker never tripped. Speed is set by the 180-per-2-h character limits (80% cap: about one character every 50 s, ~1,700 a day).
- First pipeline run found: empty `elo-data` repo (publish HTTP 422; owner added a README) and live mods as `{description, flags}` objects (mod demand empty). Fixed by P3-R3 (decisions P3-29, P3-30), reviewed PASS after one fix round; 771 passed, ruff clean.
- Rerun on the stored crawl: 199 classified; mod demand 12,830 rows over 23 item classes. Explicit mod lines on rares/magics 80% recognised (3,163 of 3,937); the rest are never-guessed cases (influence/essence mods outside the tier sets, merged identical-stat lines, hybrid halves). Crafted, implicit and enchant lines are largely outside the patch translations (not counted in demand).
- Published to the `snapshot` release: manifest, `daily-2026-11-30-1c7b2386.json.gz` (7 KB), `patch-3.30.0.4.3-4bb73ef1.json.gz` (756 KB). The app loader read it from GitHub (status updated, checksums OK; second refresh unchanged).
- Not yet done: checking a verdict in the running app (needs the Windows SDK for the Rust build).

## 2026-12-01 continuous collection (P3-R4)

- Done and reviewed (PASS after three fix rounds; decisions P3-31…P3-33): crash exit 3, refusal 1, not configured 4, already running 5; `python -m backend.crawler.supervise` restarts only crashes, with backoff, and gives up after 6 crashes in 24 h. A stop marker (`ELO_DATA_DIR/crawler-stopped.txt`) blocks every start after a refusal, a give-up or an in-memory hard stop / rate block, until the owner deletes it. The crawler and the supervisor each hold their own lock. Daily logs are kept 30 days. Run files and owner commands are in `ops/windows/`. 844 passed, ruff clean.
- Accepted gap: a native (non-Python) crash of the crawler while it holds a stop that could not be saved because the DB was down.
- Not yet done: owner setup (Docker Desktop settings, power, registering the tasks), then the first supervised run.

## 2026-12-02 overlay Rust part (P3-F1R)

- Windows SDK 10.0.22621 installed in `D:\Windows Kits\10`; the app's Rust compiles.
- P3-F1R done and reviewed (FAIL, then PASS after two fix rounds; decisions P3-34…P3-36): copy flow, clipboard with sequence numbers, hotkeys and Esc driven by a foreground WinEvent hook, overlay shown and made click-through with raw Win32 (never activates), panel rectangle reported by the web layer, per-window command permissions. Rust 61 passed + 1 known failure; app 217 passed; clippy clean.
- Remaining review nits (accepted, not blocking): a spurious Esc error only after a 2 s native-thread stall; the sequence-number timing assumption at `EmptyClipboard`; panel `seq` after a backwards clock change on page reload.
- Separate small job: `snapshot_cache::tests::refuses_other_names` fails (`manifest.json.gz` accepted) and `cargo fmt` drift in `main.rs`, `snapshot_cache.rs`, `snapshot_download.rs` — both pre-existing.
- Not yet done: the owner's in-game checklist (`app/src-tauri/OVERLAY.md` and the P3-F1R hand-off).

## Known

- Trade-site category ids in `backend/snapshot/classes.py` are unverified.
- A "couldn't read an item" bubble appears ~0.8 s after the press (cost of the late clipboard watch).
- Until validation (Phase 5) verdicts never show KEEP (thresholds null); until the poe.ninja importer (Phase 4) uniques show "No price listed".

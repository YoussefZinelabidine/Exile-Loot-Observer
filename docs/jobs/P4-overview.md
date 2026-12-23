# Phase 4 + Phase 5: overview and job specs

Owner instruction (2026-12-23, decision P4-0): finish every remaining phase end-to-end without per-job approval; on any
open point take the recommended option and record it in `docs/decisions.md`; the orchestrator may commit on `develop`.
CLAUDE.md rules 4–8 are unchanged (no live GGG calls while coding, no secrets in code or agent context, never copy
poe.re code, free tools only, crawler safety rules).

Design sources: `specs/ELO (Exile Loot Observer) — v1 Design.md` ("What the user sees", "Stash search builder",
"Validation", "Automation"), `specs/HANDOFF.md` §4.3–4.5, §5.2, §9.2–9.5, §11, the UI mock-ups
(`specs/ELO (Exile Loot Observer) — UI Mock-ups.html`), and `docs/decisions.md` (later decisions win).

## Rules for every agent (replaces "stop and ask")

- If the spec or design leaves a point open, pick the option that is (1) safest for the player and for GGG's servers,
  (2) closest to the design text and the mock-ups, (3) simplest; carry on, and list every such choice under
  "Choices made" in your hand-off. Stop only for something that would break a safety rule.
- Work only in your own folder (crawler → `backend/crawler/`; backend → rest of `backend/` + root `pyproject.toml`,
  `alembic.ini`; frontend → `app/`). Changes needed in `shared/` (schemas, fixtures): make them, keep generated code in
  sync (`pnpm gen:types`, `python -m backend.common.gen_models`) and list them in the hand-off.
- Never read `.env`; never touch the main DB `elo_db` (tests use `ELO_TEST_DB_SUFFIX=<your job id>`); no git writes;
  no network except package installs. Record/fixture-driven tests only.
- Done = tests green (`pytest -q` with your suffix + `ruff check`/`ruff format --check` on your folder; app:
  `pnpm test`, `pnpm check`, `pnpm build`; Rust: `cargo fmt --check`, `cargo clippy -- -D warnings`, `cargo test`).

## Wave 1 (parallel)

### P4-B1 — poe.ninja economy importer (backend agent)
- `backend/economy/`: downloader for the **documented** endpoints only (§4.3): currency overview (`type=Currency`),
  item overviews `BaseType`, `UniqueWeapon`, `UniqueArmour`, `UniqueAccessory`, `UniqueJewel`, `UniqueFlask`,
  `ClusterJewel`. User-Agent from `shared/user-agents.md` (poe.ninja one, or the importer one), ≥ 1 s between requests,
  one attempt + one retry, 30 s timeout. Cache raw responses under `ELO_DATA_DIR/economy/<league>/<UTC date>/`; at most
  one download per league per 60 min (reuse the cache); a failed download keeps the previous day's cache and logs a
  warning — never fails the pipeline.
- Store in Postgres (new Alembic migration): `economy_rates(league, day, divine_chaos, …)`, `economy_items(league, day,
  kind, name, base_type, variant, ilvl, influence, links, corrupted, chaos, listing_count)`. Parse `variant` on BaseType
  lines into ilvl / influence where present (record the observed format from the fixture).
- Daily builder: fill `base_values` and `special_prices` and `currency.divine_chaos` from the newest economy day ≤ run
  date (drop lines with listing_count < 10; uniques: lowest-chaos variant per name+base unless the item text can tell
  the variant — keep the variant field). Keep the daily file under budget (cap: top 3,000 BaseType lines by chaos,
  all uniques with chaos ≥ 1).
- Pipeline: economy step before "build"; skip silently if economy is not configured or fails.
- Tests: recorded fixture JSON for each endpoint (hand-made, realistic, small), parser, variant parsing, cache reuse,
  failure → previous day, builder output validates against `shared/schema/daily.schema.json`.
- CLI: `python -m backend.economy --league <id>`.

### P4-C1 — adaptive sampling + update monitor (crawler agent)
- Adaptive sampling (§5.2): days 1–2 of a league even across ascendancy × ladder-rank bands; afterwards per build node
  (from the classifier tables, read-only) compute how much core-mod shares moved between the last two aggregation runs;
  settled nodes (move < 2 pp) refresh every 14 days, others every 7; freed budget goes to undersampled nodes (< 150
  effective accounts) and to unseen characters whose ascendancy usually maps to such a node. The budget, limiter and
  every safety rule stay exactly as they are; sampling only changes the order of the queue. Feature flag
  `ELO_ADAPTIVE_SAMPLING` default on; off = today's priority order.
- Update monitor (home side): `python -m backend.crawler.monitor` — reads the leagues endpoint **through the shared
  limiter** at most once per 6 h (cached), detects a new challenge league (writes `ELO_DATA_DIR/new-league.json` +
  Discord alert; the crawler pauses 24–48 h per §5.1 by refusing to start until 24 h after `startAt`, then switches); checks
  upstream versions (RePoE `version.txt`, poe.re `current.json`, skill tree export latest release) — not GGG — and
  writes `ELO_DATA_DIR/upstream-status.json` + an alert when they differ from the active versions. It never downloads
  or activates data (admin approves via `python -m backend.importers.run` + `activate`).
- Tests with recorded responses; no network.

### P4-F1 — Why? panel, trade search, Phase-3 app leftovers (frontend agent)
- Overlay panel "Why?" section (design "What the user sees"): raw numbers per mod (share, lift-free demand, tier), other
  builds that fit (top 3), data freshness (crawl date, accounts), wiki (`https://www.poewiki.net/wiki/<base>`) and poedb
  links, "Verdict wrong" (append a JSON line to a local log in the app data dir via a Rust command), "Copy debug info"
  (last item text, app version, snapshot date; copied by Rust).
- "Open trade search" button (panel and Check-an-item screen): opens
  `https://www.pathofexile.com/trade/search/<league>?q=<json>` in the default browser (Tauri opener) with the counted
  mods at 90 % of their values (rounded down), trade stat ids from the snapshot's trade-id map (add it to the patch
  file via the backend? — no: if the patch file has no trade ids, build the query with base type + item class only and
  list the gap). Only opens a browser; never calls the trade site.
- Leftovers: fix `snapshot_cache::tests::refuses_other_names` (`manifest.json.gz` must be refused; the manifest is
  plain `manifest.json`), `cargo fmt` drift; make the snapshot base URL default to
  `https://github.com/YoussefZinelabidine/elo-data/releases/download/snapshot` when `ELO_SNAPSHOT_BASE_URL` is unset at
  build time; hotkey registration failure (e.g. Awakened PoE Trade holds Ctrl+D) is shown to the player: an event to
  the main window + a banner "Ctrl+D is used by another program (…)" and a line in Data and settings.

## Wave 2 (frontend, one after another; backend/crawler in parallel)

- **P4-F2 What to farm** — item class + base selector, build filter (archetype / main skill), mods ranked by market
  demand with tier, share and top build, sample size and crawl date (design + mock-up).
- **P4-F3 Stash search builder** — the whole design section, incl. saved searches (5), counter, lookahead "at least 2",
  Apply in game (Rust: Ctrl+F, paste, Enter; throttled; only while PoE is foreground), optional Ctrl+1–5 hotkeys,
  overlay list, poe.re credit. Needs poe.re fragments in the patch file (backend P4-B2 below).
- **P4-F4 Data and settings + first run** — data status, verdict status, configurable hotkeys (with conflict check),
  panel position/closing, restore-clipboard toggle, saved-search toggles, notices (windowed fullscreen, English client,
  GGG disclaimer), first-run screen. Settings in tauri-plugin-store.
- **P4-F5 Packaging** — tauri updater (GitHub Releases of the code repo, updater signing key in Actions secrets),
  NSIS installer, release checklist in `docs/release.md`.
- **P4-B2 Patch file: stash fragments + trade ids** — poe.re item fragments and trade-id map matched by stat id into
  the patch file (schema change), size budget kept.
- **P4-A1 Automation** — `.github/workflows/`: tests on push (Python with a Postgres service, app Vitest + check),
  release on `v*` tag (Windows runner, installer, updater signature, size check), daily upstream check (report only, no
  GGG). Never calls GGG.
- **P4-B3 Ops** — nightly `pg_dump` (keep 7) in `nightly.cmd`; cluster-jewel lines counted as "not scored" instead of
  "unrecognised".

## Phase 5 — validation (after wave 2)

- **P5-C1 trade request layer (crawler agent)** — trade search + fetch through the shared limiter, overnight window
  only (01:00–06:00 local), start 1 search + 1 fetch / 5 s, adjust from headers at 80 %, breaker on 429, sampling by
  price range per item class (never chosen by ELO's mods), cache, listings table.
- **P5-B1 evaluation (backend agent)** — labels, time split, KEEP precision / missed-value rate / Spearman / NDCG@20,
  baselines, tuning of thresholds, `validated` + thresholds into the daily file; report in `docs/validation.md`.

# Decisions log (implementation)

Decisions made by the owner during implementation. The design decisions from planning are in the v1 design doc (`specs/`, local only); if the two disagree, the design doc wins and the difference is flagged to the owner.

| Date | Decision | Notes |
| --- | --- | --- |
| 2026-11-23 | `specs/` stays git-ignored; tracked docs and job specs live in `docs/` (job specs in `docs/jobs/`) | |
| 2026-11-23 | Python: one root `.venv` (Python 3.12), `pyproject.toml` at the repo root, installed with `pip install -e ".[dev]"`; backend code is the `backend` package (`backend.crawler`, `backend.common`, ...) | Keeps the documented path `backend/crawler/` |
| 2026-11-23 | Frontend: Tauri v2 + Svelte 5 + TypeScript + Vite + Vitest, pnpm | |
| 2026-11-23 | Skeleton code is written by the Sonnet agents; the orchestrator writes specs, docs and `shared/` | Rule 2 |
| 2026-11-23 | Agents work directly in the owner's checkout on `develop`, each only in its own folder; the owner commits after review | |
| 2026-11-23 | Dev database: Docker container `exile_loot_observer`, image `postgres:18`, port 5432 | Credentials only in `.env` |
| 2026-11-23 | Golden items: Phase 0 defines the format and a hand-written seed set (~8–10 items, all three forms); real game copies replace/extend it later; full 30–50 after the rate limiter exists (Phase 2) | |
| 2026-11-23 | Golden verdicts are scored against a synthetic fixture snapshot (made-up demand and thresholds); they test that Python and TypeScript scoring agree, not that verdicts are true | |
| 2026-11-23 | `demand_low` is computed on the server and shipped in the daily file; the app only reads it. Method chosen in the Phase 2 aggregation job | |
| 2026-11-23 | Unvalidated thresholds are `null` plus `validated: false`; the app never shows KEEP until they are set | |
| 2026-11-23 | Snapshot compression: gzip only | |
| 2026-11-23 | User-Agent format fixed in `shared/`; values from `ELO_CONTACT_EMAIL` / `ELO_PROJECT_URL`; the crawler refuses to call GGG while they are empty | |
| 2026-11-23 | Ladder rate-limit reference values: 5:5 and 10:10 (HANDOFF's 15:10 treated as a typo); re-check at the first smoke test | |
| 2026-11-23 | RePoE and poe.re data downloaded once (orchestrator, outside the repo) for real stat IDs in fixtures | RePoE 3.30.0.4.3; poe.re 3.30.0.4.3 (17bc109) |
| 2026-11-23 | Trade stat IDs for "Open trade search" come from RePoE `stat_translations.json` `trade_stats`, not poe.re's trade-ID map | poe.re's map covers only 127 stats. **Design doc to update.** |
| 2026-11-23 | A KEEP-level fit for a niche build (below `min_build_accounts`) gives PRICE CHECK and names that build | |
| 2026-11-23 | Snapshot readers (the app) ignore unknown fields; the publisher validates strictly. New optional fields need no schema version bump | |
| 2026-11-23 | Tier ladders exclude PoE Royale mods (`*Royale*` mod ids) | Found by the Phase 0 review |
| 2026-11-23 | RePoE files are served at `https://repoe-fork.github.io/<file>` (not `/data/<file>`) | **Design doc and HANDOFF to update.** |

### Phase 1 decisions (owner accepted all recommendations, 2026-11-24)

| # | Decision |
| --- | --- |
| 1 | Types are generated from the JSON Schemas (TypeScript: `json-schema-to-typescript`; Python: `datamodel-code-generator`), with a check that fails when they are out of date |
| 2 | New job P1-B4: Python scoring engine, so both engines are tested against the golden items from the start |
| 3 | Scoring rules R1–R9 as proposed in `shared/fixtures/README.md` |
| 4 | Fixture generator committed as `shared/tools/gen_fixtures.py` |
| 5 | Crawler limiter, budget and breaker state live in Postgres (advisory lock); in-memory store for tests |
| 6 | Sync `httpx` client |
| 7 | Rate cap = 80% of `min(live header limit, measured limit)` |
| 8 | Daily budget: 1 unit per character (items + tree), charged when its items request is sent; day = UTC calendar day |
| 9 | Breaker and budget state persisted |
| 10 | Character names stored plain; account names only as HMAC with the salt |
| 11 | Raw gear: latest per character and kind only |
| 12 | Agents may create and drop a separate `elo_test` database via SQL for tests; the main dev database is never touched by agents; the owner runs migrations on it |
| 13 | Downloaded static data lives in `ELO_DATA_DIR` (outside the repo), one folder per source and version |
| 14 | Skill tree from GGG's official export on GitHub |
| 15 | Ambiguous tier → best tier possible at the item level, row flagged `tier_ambiguous` |
| 16 | Hybrid mods → one row per stat, same family and tier |
| 17 | App parser reuses only Awakened PoE Trade's text-section helpers (MIT notice kept) |
| 18 | Market demand sums archetype nodes only |
| 19 | Craftable discount multiplies `demand_low` in the fit numerator only |
| 20 | Parser targets the advanced Ctrl+C format; in-game check still pending |
| 21 | Crawler derives the GGG policy (and whether a request costs budget) from the endpoint, via a hard-coded table; unknown endpoints are refused; a response whose policy header differs from the table trips the breaker and alerts |
| 22 | An active penalty in GGG's rate-limit headers is a **hard stop**: every crawler job stops, one Discord alert is sent, and nothing resumes automatically; the owner restarts it by hand (owner: "stop the server and notify me") |
| 24 | Unrecognised mod lines do not fail the item: it is scored on its known mods, the lines are listed in `unrecognised`, and the verdict carries reason `unrecognised_mods` (overlay flag). Same behaviour in the backend normaliser |
| 25 | Parsed mod values are in raw stat units (display conversions undone), matching RePoE tier ranges and the API data |
| 26 | Unidentified items: clear message ("identify this item first"), no verdict |
| 27 | Uniques skip the base lookup: identified by name, NOT SCORED + poe.ninja price whenever the name is in the price list |
| 28 | Nothing was copied from Awakened PoE Trade in P1-F1 (parser written from scratch), so no MIT notice is needed yet |
| 22a | (orchestrator, following 22) A live rate-limit rule of `0` allowed requests is treated like an active penalty: hard stop + alert. Penalty detection scans every `-State` header on its own, so a malformed header elsewhere cannot hide it. Alerts are sent even if the database write fails |
| 22b | Hard-stop flag lives in its own one-row table `crawler_hard_stop`, separate from the timed breaker; outside hits in `crawler_outside_hits` (both added to migration 0001, not yet applied anywhere) |
| 29 | KEEP's "≥ 2 core mods" counts distinct affixes (a hybrid affix = 1), not stats |
| 30 | Best buyer: among buyer-size builds meeting the KEEP condition, the highest fit; if none, the highest fit overall. Same for niche builds (any niche build meeting the KEEP condition) |
| 31 | Unvalidated / null thresholds: fit 0 with no boost stays NO BUYER; everything else is capped at PRICE CHECK |
| 32 | Item class or base not in the patch → NOT SCORED with reason `unsupported_item` |
| 33 | Cluster jewels: left as a TODO; detection and price key decided later after checking RePoE |
| 34 | What to farm: no filter or an archetype filter sums archetype nodes; a main-skill filter uses only that node |
| 35 | Bench-craftable stat list is built in the patch-builder job (Phase 3), not in P1-B2 |
| 36 | Activating a data version demotes the previous active row to `staged` (one active row; rollback through activate) |
| 37 | (orchestrator, from the P1-F2 review) Fit comparisons use an epsilon of 1e-9 (`fit ≥ threshold − 1e-9`); fit sums core stats in descending `demand_low` order, ties by stat id; duplicate core `stat_id`s in a node count once (highest `demand_low`) |
| 38 | Backend normaliser (no affix labels in character-API data): lines that could belong to a hybrid mod whose other half is not clearly present go to `unrecognised`; never a guessed tier. Strict reading (orchestrator): never store half a hybrid; a trade line the API marks as merged from several mods also goes to `unrecognised` |
| 39 | Backend normaliser: when any explicit or crafted line is unrecognised or has no known affix, `open_prefixes` / `open_suffixes` are recorded as unknown (null); the crafting-potential boost then never applies |
| 23 | Header hit counts are used conservatively: per window the limiter uses max(own recorded requests, header hits); they can only slow the crawler |

### Phase 2 decisions (owner accepted all recommendations, 2026-11-24)

Numbers refer to the questions in `docs/jobs/P2-overview.md`; every recommended answer there was accepted, plus:

| # | Decision |
| --- | --- |
| P2-20 | Snapshots are published as releases of a **separate public data repository** (e.g. `elo-data`); the code repository can stay private. The owner creates it when Phase 3 needs it; the loader uses a configurable URL until then |
| P2-24 | First live smoke test approved in principle (1 leagues request, 1 ladder page, 2 characters, through the safe client); needs `ELO_CONTACT_EMAIL` and `ELO_PROJECT_URL` in `.env`; the orchestrator asks again right before running it |
| P2-25 | Snapshot cache on disk via 4 small Rust commands (read / write / remove / list) fixed to the app's snapshot folder, names checked in Rust, atomic writes; no fs plugin |
| P2-26 | Older apps skip manifest entries of an unknown kind (forward-compatible) |
| P2-27 | The 48 h new-league pause counts from the league's official start (`startAt`), falling back to first seen |
| P2-28 | The app accepts an older daily file from the server (deliberate rollback works) |
| P2-29 | Roll simulator blocks mods sharing a RePoE mod group (exclusion map built from `mods.json` `groups`); no schema change |
| P2-30 | Aggregation stores build base shares per (base, item-level band) and mixes natural rates accordingly |
| P2-31 | (orchestrator) Each Postgres test run uses its own throwaway database (`elo_test_<suffix>` from `ELO_TEST_DB_SUFFIX`, default `elo_test`), so parallel agents can't collide; the guard still refuses any name not starting with `elo_test` |
| P2-32 | Fetcher priority: characters not refreshed for 14+ days first, then new ladder characters, then 7+ days stale, then experience moved |
| P2-33 | After 3 consecutive cycles ending in a 5-failure streak, the crawler exits 1 with an alert (manual restart) |
| P2-34 | Real items ELO doesn't score (valid Item Class / Rarity header, unknown class/base or rarity such as Currency, Gem, Divination Card) → parser error `unsupported_item` → "ELO can't score this kind of item yet."; text without an item header stays `not_an_item` |
| P2-35 | Main-skill nodes are per archetype: id `skill:<defence>-<damage>-<gem-slug>` (label stays the gem name), parent = that archetype |
| P2-36 | A trigger group (CoC, CwC, Arcanist Brand, CwDT) overrides the main skill only when it has at least as many links as the best other damage group, and only triggered spells count (not the triggering attack / channelled skill) |
| P2-37 | Effective sample sizes are measured at account level (an account's weight in a cell = the sum of its item weights there; Kish over accounts), used for effective_items, effective_obs and the α fit, so everything is in W's units |
| P2-38 | Daily file gets an optional per-class `low_data` on each build × item-class entry (`nodeDemand.low_data`); schema still unpublished, no version bump. Scoring treats it like the node flag for that class |
| P2-39 | The daily file publishes only nodes shown on their own (plus `all`); full detail stays in the database |
| P2-40 | v1 demand counts rare items only (known bias: magic jewels missing); a separate magic-item track with a 1–2 mod simulator comes later |
| P2-41 | GGG is not accepting new OAuth applications (owner contacted them, 2026-11-29). ELO proceeds without OAuth: ladder and character data from the public website endpoints (unchanged), validation (Phase 5) via low-volume overnight trade-site searches through the shared limiter. No workarounds (no borrowed credentials, proxies, extra accounts or scraping of off-limits data). Re-apply if GGG reopens applications |
| P2-note | `GGG_ACCOUNT_ID` in `.env` is not read by any code; the crawler stays logged out. The OAuth client ID/secret go in `.env` under `ELO_` names once approved |

### Phase 3 decisions (owner accepted all recommendations, 2026-11-29)

Every recommended answer in `docs/jobs/P3-overview.md` (questions 1–12) was accepted: fine-grained token on the data repo only (`ELO_GITHUB_TOKEN`); pipeline on the dev PC for now; crawler continuous + daily 04:00 UTC classify → aggregate → build → publish; daily file over 500 KB → not published, keep previous, alert; all rare-able classes scored, cluster jewels listed as not scored; empty `base_values` / `special_prices` until Phase 4; game detected by foreground process name every 500 ms and on hotkey; one copy per 500 ms, 500 ms wait, clipboard restored; bubble hides after 30 px or 4 s; panel next to the cursor on the game monitor, closes on Esc / other hotkey / focus loss; hotkeys fixed to Ctrl+D / Ctrl+Shift+D this phase; first end-to-end run = smoke test, then 1 ladder pull + 200 characters, then one published snapshot.

| # | Decision |
| --- | --- |
| P3-13 | Esc closes the panel through a global Esc shortcut registered only while the panel is open; the overlay never takes keyboard focus from the game |
| P3-14 | ~~The overlay controller runs in the main window~~ — superseded by P3-15 |
| P3-15 | (owner, after the P3-F1 review) The time-critical copy flow is one Rust command (`overlay_copy_item`): throttle, strict "game is foreground" check right before SendInput, one Ctrl+C (fresh key-down only, correct modifier handling), wait for item text, clipboard restore with retries. The foreground watcher is in Rust and pushes events. The overlay window renders and keeps the UI state; the main window tells it when a new snapshot is loaded. Not affected by WebView timer throttling |

| P3-15a | (orchestrator, safety) When sending Ctrl+C the overlay may release a held Shift but never presses a key again on the player's behalf; the overlay window never becomes foreground (WS_EX_NOACTIVATE), so only the PoE process counts as "the game" |
| P3-16 | The patch file is rebuilt and republished only when the RePoE or poe.re version changes; daily runs publish only the daily file (plus the manifest) |
| P3-18 | Nightly task pinned to 04:00 UTC ("Synchronize across time zones"); the recipe notes it runs only while logged on unless given the Windows password |
| P3-19 | Classification and aggregation use only public characters seen on the ladder in the last 14 days |
| P3-20 | After publishing, the previous generation of snapshot files is kept until the next publish |
| P3-21 | (orchestrator, from the P3-B3 review) Published data files are content-named (`patch-<game_patch>-<sha8>.json.gz`, `daily-<date>-<sha8>.json.gz`); an asset the live manifest names is never deleted or overwritten; "patch changed" = hash of the patch document without `built_at` differs from the published manifest's patch entry |
| P3-22 | ELO is fully open source under the MIT License (owner, 2026-11-29); the code repository will be made public by the owner. `ELO_PROJECT_URL` = the public code repository |
| P3-23 | Snapshots stay in a separate public `elo-data` repository (P2-20 confirmed), so the publishing token can only touch snapshot files |
| P3-17 | Backend tests validate built snapshot files with the JSON Schemas themselves (`jsonschema`, dev dependency), in addition to the generated models |
| P3-24 | After the first live smoke test (2026-11-29, 6 requests, all 200, policies match): job P3-R1 adds trimmed, anonymised recordings as crawler test fixtures; the smoke script stops after the leagues request when the picked league started less than 48 h ago (or has no `startAt`); a picked league whose `category.current` is not true raises a warning alert but crawling continues |
| P3-25 | Job P3-R2 (owner accepted all recommendations, 2026-11-29): `importers.run` records downloads in `data_versions`; activation is a manual command `python -m backend.importers.activate` (patch cross-check first, `--dry-run`, rollback by `--source/--version`); `python -m backend.simulator` runs at full precision by default, and a `--samples` trial run below the default is stored only with `--store`; `backend.crawler.run` gains `--max-cycles` and `--max-characters` caps for the first run (no flags = unchanged) |
| P3-26 | Rollback of RePoE / poe.re (owner, 2026-11-29): `importers.activate` accepts repeated `--source/--version` pairs, so both move together in one cross-checked step; a single-source RePoE or poe.re rollback stays refused when it would mismatch the other; skill tree can be rolled back alone |
| P3-27 | (owner, from the P3-R2 review) `importers.run` records an `unchanged` version as `staged` when it has no `data_versions` row yet (file hashes rebuilt from disk), so a failed or missing record never blocks activation |
| P3-28 | (owner, from the P3-R2 review) A version demoted by a rollback gets status `rolled_back` (migration 0003 widens `ck_data_versions_status`); plain `activate` skips it; naming it with `--source/--version` activates it again |
| P3-29 | (owner, 2026-11-30, after the first end-to-end run) Job P3-R3: the normaliser reads the live character-API mod shape (`{description, flags}` objects, markup `[id\|Label]` / `[Label]` reduced to the label); `crafted` / `fractured` flags route a line to the existing crafted / fractured handling; any other flag on a non-unique is reported as unrecognised (`unknown flag`); old string lists stay supported; the classifier fallback uses the same text helper. Per-line "unrecognised mod line" goes to DEBUG with one WARNING summary per aggregation and classifier run; the crawler logs progress every 25 characters. Publish 422 was the empty data repo (owner added a README) |
| P3-30 | (owner, 2026-11-30, P3-R3 gaps) An invalid mod entry is stored as `<invalid mod entry: <type>>`, reason `invalid entry`; an `explicitMods` line flagged both crafted and fractured is `conflicting flags`, not matched; the run summary is WARNING when something is unrecognised, INFO otherwise; "lines checked" counts lines the normaliser saw (reminder text skipped; classifier uniques and fallback not counted); allowed flags: `explicitMods` crafted/fractured, `craftedMods` crafted, `fracturedMods` fractured, any flag elsewhere is `unknown flag` |
| P3-31 | (owner, 2026-12-01) Continuous collection, job P3-R4: an uncaught crawler error exits 3 (refusal stays 1); `python -m backend.crawler.supervise` restarts only crashes (5→10→20→40→60 min backoff, reset after 6 h clean, gives up after 6 crashes in 24 h), never a refusal; one supervisor at a time (lock file); daily log files in `ELO_DATA_DIR/logs`, kept 30 days; Task Scheduler at log-on (no stored password) for the crawler, 04:00 UTC for the pipeline; run files in `ops/windows/` |
| P3-32 | (owner, 2026-12-01, P3-R4 review fixes) A refusal or "gave up" writes `ELO_DATA_DIR/crawler-stopped.txt` (reason, UTC time); while it exists every start (supervisor or crawler) refuses with exit 1 and an alert; the owner deletes it after reading the log. A crash whose cause chain contains a refusal counts as a refusal. The crawler holds its own lock (`crawler.lock`). Config errors exit 4 (`not configured`): not restarted, no marker. Ctrl+C lets the child exit by itself before terminating it. The log-on trigger is limited to the registering user |
| P3-33 | (owner, 2026-12-01, P3-R4 re-review) Before exiting as a crash, the crawler checks its client's in-memory stop state (hard stop, or a rate block still in force); if set it is a refusal (marker, exit 1). A marker that cannot be written is logged at ERROR and alerted ("disable the ELO crawler task"). The marker names the refusal's exception class (no message). A second Ctrl+C while the supervisor waits still stops the child |
| P3-34 | (owner, 2026-12-02, job P3-F1R) Overlay Rust part: monitor bounds and cursor position in logical pixels (CSS space); while the panel is open the web layer reports its rectangle (`overlay_set_panel_rect`) and only that area takes mouse input, the rest stays click-through; the global Esc closes the panel and is swallowed (not passed to the game). Windows SDK 10.0.22621 installed in `D:\Windows Kits\10` |
| P3-35 | (owner, 2026-12-02, P3-F1R review) The overlay is shown, hidden and made click-through with direct Win32 calls (`SW_SHOWNOACTIVATE`, `SWP_NOACTIVATE`, `GWL_EXSTYLE`), never tao's show/flag setters, so it can never activate. The copy flow accepts clipboard item text only after the clipboard sequence number changed (fixes the late watch and a locked clipboard returning the player's old item). `overlay_set_escape_active` fails if Esc cannot be registered. The overlay window may call `snapshot_cache_read` and `snapshot_cache_list` (read only). An empty previous clipboard is restored as empty. Hotkey registration stays event-driven (no extra polling). Overlay code is Windows-only (`cfg(windows)`). `app/src-tauri/permissions/autogenerated/` is build output, ignored by git. The pre-existing `refuses_other_names` failure and `cargo fmt` drift go to a separate small job |
| P3-36 | (owner, 2026-12-02, P3-F1R re-review PASS) Fix round 2 before the in-game test: a foreground event arriving while the native thread is busy is queued, not dropped; panel-rect reports are applied in order; plus the reviewer's nits (Esc timeout cleanup, style check on the toggled bits only, clipboard read only when its sequence number changed, sequence read inside the write, foreground log line). Focus grab on a panel click and flicker at the panel edge are checked in game first and fixed only if seen |

## Phase 4 and 5

| # | Decision |
| --- | --- |
| P4-0 | (owner, 2026-12-23) Finish every remaining phase end-to-end without per-job approval: take the recommended option on open points and record it here; the orchestrator may commit on `develop`. CLAUDE.md rules 4–8 unchanged. Plan and job specs: `docs/jobs/P4-overview.md` |
| P4-1 | Agents no longer stop on open points: they pick the safest / closest-to-design / simplest option and list it under "Choices made"; the orchestrator records the ones that matter here |
| P4-2 | In-game test 2026-12-04: Awakened PoE Trade also binds Ctrl+D, so ELO's hotkeys failed to register silently. ELO must tell the player (banner + settings line), and hotkeys become configurable in P4-F4 |
| P4-3 | The app's snapshot base URL defaults to the `elo-data` release when `ELO_SNAPSHOT_BASE_URL` is unset at build time (a dev build without it never loaded data) |
| P4-4 | (P4-B1, checked live 2026-12-23) poe.ninja: BaseType `variant` is influence only ("/"-joined), item level is `levelRequired`; currency rates come from the documented exchange endpoint (`core.rates.divine` → divine_chaos ≈ 230); item overviews from `stash/current/item/overview`. Daily file: base values need ≥ 10 listings, one influence at most, top 3,000; special prices need ≥ 10 listings and ≥ 1 chaos, lowest variant per name+base; economy data older than 7 days is ignored. A failed economy step never fails the pipeline |
| P4-5 | (P4-C1) Adaptive sampling only reorders the fetch queue: days 1–2 round-robin over ascendancy × rank band (≤100, ≤500, ≤2000, rest); later, nodes under 150 effective accounts go first and an ascendancy "maps" to a node at ≥ 20 classified characters and ≥ 50 % share; a node is settled when no core-mod share moved ≥ 2 pp between the last two runs (and it has core mods); settled characters are refreshed only when 14 days old. `ELO_ADAPTIVE_SAMPLING=0` turns it off |
| P4-6 | (P4-C1 review) League changeover: the crawler switches to a newer league only when it is the only match flagged `category.current` and starts later, and only 48 h after its start (waiting in-process, holding its lock, sending nothing but cached leagues reads); anything else (e.g. a mid-league trade event league) still stops with an alert. The old league's data stays. The leagues list is read through one 6 h cache shared by the crawler and the monitor, bypassed after an unexpected ladder response |
| P4-7 | Update monitor (`python -m backend.crawler.monitor`) runs from `nightly.cmd` after the pipeline, followed by a `pg_dump` backup (newest 7 kept). It reports new leagues and upstream data versions; it never downloads or activates data |
| P4-8 | (P4-F2 review) What to farm: "All builds" reads the daily file's `all` node directly (overrides decisions 18/34 for this screen; summing archetypes is only the fallback). Only nodes shown on their own are offered as filters and named as top build; top build is weighted by effective items × demand; the sample size shown is the number of players wearing that item class |
| P5-1 | (P5-C1 + review) Validation listings: `python -m backend.crawler.validate` runs only 01:00–06:00 local, through the shared limiter/breaker/hard stop, with hard-coded nightly caps of 300 searches + 1,500 fetches shared across leagues (keyed by night), its own lock, and no run during a league-changeover pause. Sampling: one search per scored trade category × price bucket (1–5, 5–20, 20–100, 100–500, 500+ chaos equivalent), rare, identified, not corrupted, priced, indexed within 1 day, status any; never chosen by ELO's mods. Up to 200 earlier listings re-checked nightly (missing → delisted). Sellers stored only as a domain-separated hash; listings kept 60 days after last seen and purged with the league. Trade policy names/limits are assumed until the first live smoke test |
| P5-2 | (P5-B1 + review) Evaluation (`python -m backend.validation`, run from `nightly.cmd` before the pipeline): labels = first-seen asking price in chaos at that day's poe.ninja rates; fresh listings only (first seen ≤ 48 h after indexed); ≤ 1c and > tune-window p99 dropped; weight = price-bucket inclusion (bucket total / sampled) × 2 if delisted within 36 h (first re-check). Snapshot = newest aggregation run before the listing day (≤ 7 days). Days split 60/40 into tune/test; X = tune-window p75 per class. Tuned per class: `keep_fit` ∈ {0.35…0.75}, `price_check_fit` ∈ {0, 0.15, 0.3}, maximising KEEP precision with missed-value ≤ 10 % and ≥ 5 KEEP; a class passes on the test window with ≥ 10 KEEP, KEEP precision above both baselines (mod count; summed shares without lift) and missed-value ≤ 10 % and no worse than the baselines. Fixed, not tuned in v1: min_build_accounts 100, craftable_discount 0, base_value_min_chaos 10, base_value_min_ilvl 84; smoothing, tier gate and tier cut-offs keep their aggregation values. Minimum data: 3 days, 200 labelled listings per class, 30 per window. Classes that fail keep null thresholds (capped at PRICE CHECK); `validated` is true when at least one class passed |
| P4-9 | (P4-B4) Mod recognition: the patch carries translations for every stat of mods that can be on worn items (item / crafted / veiled / delve / jewel / abyss / synthesis domains; unique-generation mods only when they are base implicits or enchant-like). A one-stat translation with no number and no min/max condition is a flag, value 1 (`shared/stat-handlers.json` `no_number_text`). When one text has several readings, both engines prefer readings whose stats are possible on this base (its ladders, implicits and the class's bench crafts), then stats any base uses, then all readings. A stat in no ladder of the base is kept as an untiered explicit with affix unknown (extends 38/39: never scored, never in demand, open slots unknown); a stat that is in a ladder but fits no tier stays unrecognised. Meta lines (implicit-modifiers flag, crafted-modifier limit, cannot-roll, anoint) are counted as "not a mod"; granted-effect lines (allocates, supported by, grants level, triggers) only on uniques and enchants, otherwise they stay gaps. |

Windows SDK still not installed (checked 2026-11-29): the overlay's Rust (Windows API) part waits for it; its TypeScript part starts now.

## Open questions (not decided yet)

4. Plain Ctrl+C vs Ctrl+Alt+C for the advanced item format in 3.30 (needs an in-game check). Seed fixtures use the advanced format.
8. Crawler (Phase 1): how the one shared limiter is shared across processes; sync vs async HTTP client; constructor parameters for `SafeHttpClient`, limiter, breaker and budget; whether one character (items + tree) costs 1 budget unit.
9. App: add `tauri-plugin-opener` for opening links and trade searches in the system browser (needed by Frontend step 7), now or later.
10. App: installer type: NSIS only (recommended by review) vs `bundle.targets: "all"` (current).
11. App: identifier `com.exilelootobserver.elo` is provisional; changing it later moves the app's data folder.

## Pending checks

- `cargo check` / first `pnpm tauri dev` of `app/` once the Windows SDK is installed (Rust side and the CSP are unverified until then).

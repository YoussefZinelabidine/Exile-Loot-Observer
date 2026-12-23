# Phase 2: overview (questions answered 2026-11-24; all recommendations accepted, snapshots in a separate public data repo, smoke test approved in principle)

Design: "Order and parallel work", Phase 2 — crawler: ladder crawler + character fetcher; backend: build classifier, natural roll simulator, aggregation; frontend: snapshot loader + Check an item screen. Phase 3 then builds the snapshot publisher and the overlay and does the first end-to-end run.

Nothing here starts until the owner says "implement P2-xx" (or "start Phase 2") and the questions below are answered.

| Job | Agent | Design step | Depends on |
| --- | --- | --- | --- |
| [P2-C1 League and ladder crawler](P2-C1-ladder-crawler.md) | Crawler | Backend 4 | P1-C1/C1b, P1-B1 |
| [P2-C2 Character fetcher](P2-C2-character-fetcher.md) | Crawler | Backend 5 | P2-C1 |
| [P2-B1 Migration 0002 (aggregation tables)](P2-B1-aggregation-tables.md) | Backend | Backend 9 (storage) | P1-B1 |
| [P2-B2 Build classifier](P2-B2-build-classifier.md) | Backend | Backend 7 | P1-B2 (gems, skill tree), P1-B3 |
| [P2-B3 Natural roll simulator](P2-B3-roll-simulator.md) | Backend | Backend 8 | P1-B2 (tier ladders) |
| [P2-B4 Aggregation](P2-B4-aggregation.md) | Backend | Backend 9 | P2-B1, P2-B2, P2-B3, P1-B3 |
| [P2-F1 Snapshot loader](P2-F1-snapshot-loader.md) | Frontend | Frontend 2 | P1-F1/F2, manifest schema |
| [P2-F2 Check an item screen](P2-F2-check-item-screen.md) | Frontend | Frontend 5 | P1-F1/F2, P2-F1 |
| P2-S First live smoke test | Orchestrator | Rule 4 | P2-C1, P2-C2, owner approval |

**Proposed run order:** wave 1 = P2-C1, P2-B1, P2-B3, P2-F1 · wave 2 = P2-C2, P2-B2, P2-F2 · wave 3 = P2-B4 · then P2-S (owner-approved).

## Open questions (each with a recommendation)

### Crawler

1. **Which league to crawl.** From `/api/leagues?type=main&realm=pc`: (a) the league that is not permanent (has an end date or is not Standard/Hardcore), has no `Hardcore` rule, no SSF (`NoParties`) rule and is not Ruthless; if zero or several match → stop and alert *(recommended)*; (b) a league id set by hand in `.env`.
2. **New league.** (a) Mark the old league ended and stop crawling it at once; start crawling the new one 48 h after it first appears; old raw gear and characters are deleted only by a manual command the owner runs *(recommended: no automatic deletion)*; (b) automatic wipe after the pause.
3. **Account names for fetching.** Character pages need the plain account name, but only an HMAC is stored (decision 10). (a) Keep the plain names in memory only, from the latest ladder pull; the fetcher runs in the same process, and on start-up the ladder is pulled first *(recommended)*; (b) keep them in a table that is overwritten every pull (plain names on disk); (c) store them encrypted with a key from `.env`.
4. **Ladder pull frequency.** (a) Every 3 h (75 requests, about 2 minutes at 80% of the ladder limit) *(recommended)*; (b) every 6 h; (c) once a day.
5. **Refresh rule until adaptive sampling (Phase 4).** (a) Priority: characters new to the ladder → characters whose gear is older than 7 days, stalest first → boost for characters whose experience moved; every character refreshed at least every 14 days *(recommended)*; (b) other.
6. **Items vs tree failure.** One character = items + passive tree (1 budget unit). If the tree request fails after the items succeeded: (a) store the items, mark the tree missing, retry the tree at the next refresh *(recommended)*; (b) discard both.
7. **How the crawler runs.** (a) One long-running process (`python -m backend.crawler.run`) that pulls the ladder on schedule and fetches in between, run by systemd on the server later *(recommended)*; (b) separate scheduled jobs.

### Backend

8. **Defence type.** From rough life / ES totals (items + tree): (a) Chaos Inoculation keystone → ES; else ES ≥ 1.5 × life → ES; life ≥ 1.5 × ES → life; otherwise hybrid. Flags: Mind over Matter, Eldritch Battery, Petrified Blood (from keystones/notables) *(recommended; tune in week one)*; (b) other ratio.
9. **Damage type** when the main skill has several tags: (a) priority minion → damage over time → spell → attack *(recommended)*; (b) other order.
10. **Main skill and override table.** Main skill = the active gem with the most linked supports (ties: higher gem level, then first in socket order). Override table v1 *(recommended, owner may edit)*: Cast on Critical Strike / Cast while Channelling / Arcanist Brand / Cast when Damage Taken → the triggered spell with the most links in that group; totems, mines, traps → the skill they place; aura stacker (≥ 4 auras and no damage skill with ≥ 4 links) → node `skill:aura-bot`.
11. **Item-level bands** for the roll simulator: (a) 1–67, 68–74, 75–81, 82–83, 84–85, 86+ *(recommended)*; (b) other.
12. **Mod-count distribution of rare items** for the simulator (not published by GGG): (a) gear 4 / 5 / 6 mods with probabilities 7/12, 4/12, 1/12; jewels and abyss jewels 3 / 4 mods with 1/2, 1/2; kept as parameters so validation can tune them *(recommended)*; (b) other.
13. **Tier gate in the baseline.** (a) The natural rate counts only rolls at qualifying tiers, the same gate as the observed counts *(recommended: like is compared with like)*; (b) any tier.
14. **Smoothing strength α.** (a) Fitted per level by empirical Bayes (beta-binomial method of moments), clamped to [1, 200] *(recommended)*; (b) fixed constants.
15. **`demand_low` method.** (a) Plug the 10th percentile of the Beta posterior of p_obs into the demand formula *(recommended)*; (b) Wilson 90% lower bound.
16. **Core mods.** (a) Top 8 by demand with demand > 0 and ≥ 10 effective observations (fewer if fewer qualify) *(recommended)*; (b) top 6.
17. **Demand tiers S/A/B before validation.** (a) Provisional rank-based tiers (top 2 S, next 2 A, rest of core B), marked provisional in the daily file *(recommended)*; (b) no tiers until validation.
18. **`low_data` flag.** (a) Archetype or main skill with < 50 effective accounts, or any node with < 10 effective items for that class *(recommended)*; (b) other.
19. **Where aggregates are stored.** (a) New tables per run date in Postgres (migration 0002), kept 14 days, so Phase 3's snapshot builder reads them *(recommended)*; (b) JSON files.

### Frontend

20. **Where snapshots are published (affects the app).** Release assets on a **private** repository can't be downloaded by the app without a token. (a) A separate **public** repository only for snapshot releases (e.g. `elo-data`), code stays wherever you want *(recommended)*; (b) make the main repository public; (c) decide in Phase 3 and build the loader against a configurable URL now.
21. **Release layout.** (a) One fixed release tag `snapshot` whose assets are replaced on each publish: `manifest.json`, `patch-<patch>.json.gz`, `daily-<date>.json.gz` *(recommended)*; (b) a new release per day.
22. **Download side.** GitHub release downloads have no CORS headers, so the web layer can't fetch them. (a) A small Rust command downloads bytes; TypeScript does the rest (manifest compare, SHA-256, gunzip, schema version, cache). Needs the Windows SDK to build *(recommended)*; (b) Tauri's official HTTP plugin (also Rust).
23. **Check interval.** (a) On start-up and every 3 h *(recommended)*; (b) every 6 h.

### Smoke test

24. **First live requests (rule 4).** After P2-C1/C2 pass review: the orchestrator runs, through the shared limiter, at most 1 leagues request, 1 ladder page and 2 characters (items + tree), then stops. Needs `ELO_CONTACT_EMAIL` (project account email) and `ELO_PROJECT_URL` in `.env`. (a) Yes, when ready *(recommended)*; (b) not yet.

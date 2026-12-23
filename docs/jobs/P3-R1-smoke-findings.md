# P3-R1 — Adjust the crawler to the first smoke-test findings

Owner: crawler agent. Files: `backend/crawler/` only (code and tests). Decision: P3-24.

## Source

Sanitised recordings of the first live smoke test (2026-11-29) are in the owner's data folder:
`C:\Users\Youssef\Desktop\Python training\ELO-data\smoke\2026-11-29\` (`01-leagues.json`,
`02-ladder-page.json`, `03-items-char1.json`, `04-passives-char1.json`, `05-items-char2.json`,
`06-passives-char2.json`, `summary.json`). Each file is `{url, params, status, headers, body}`.
Read them; never send any request anywhere.

What they showed:

- Rate-limit headers (real):
  - leagues + ladder, policy `ladder-view`: `X-Rate-Limit-Ip: 5:5:10,10:10:30,15:10:300`
  - get-items, `backend-item-request-limit`: `30:60:120,90:1800:600,180:7200:3600`
  - get-passive-skills, `backend-character-request-limit`: `15:60:120,90:1800:600,180:7200:3600`
  - `X-Rate-Limit-Rules: Ip`; state headers have the same number of windows.
- Leagues: 16 entries, keys `category, delveEvent, description, endAt, id, name, realm, registerAt, rules, startAt, url`. `endAt` is null for every league. The 4 Ruthless permanent leagues have no `startAt`. Permanent ids include `Solo Self-Found`, `Hardcore SSF`, `SSF Ruthless`, `Hardcore SSF Ruthless`. Challenge leagues have `category: {"id": "Coven", "current": true}`; permanent ones `{"id": "Standard"}`. Picked league: `Covens`.
- Ladder: `{total, entries[]}` (total 15000), entry keys `account, character, dead, public, rank`; private entries **omit** `public` (never `false`); `account` also has `challenges` and `twitch` objects; character ids are 64-hex strings.
- get-items: `{character: {class, lastLoginTime, league, level, name, realm}, items: [...]}`; items carry `rarity` ("Magic"/"Rare"/"Unique") and `frameTypeId` besides `frameType`.
- get-passive-skills: `{alternate_ascendancy, ascendancy, character (int), hashes, hashes_ex, items (jewels, inventoryId "PassiveJewels"), jewel_data, mastery_effects, skill_overrides}`.

## Work

1. **Recorded fixtures** in `backend/crawler/tests/fixtures/recordings/` (the repository is public):
   - `leagues.json`: the full league list body (no player data in it), as recorded.
   - `ladder-page.json`: the ladder body cut to 6 entries (mix of public and private, keep `total`), every character id replaced by a synthetic 64-hex value (e.g. sha256 of `"fixture-<n>"`), names `Char<n>` / `Account<n>#0000`; drop `challenges`/`twitch` contents (keep them as empty objects so the keys stay).
   - `items.json` and `passives.json`: one character each, cut to at most 4 items (keep one Rare, one Unique, one with `socketedItems`), `character.name` → `Char1`, item `id`s replaced by synthetic hex; passives `jewel_data` cut to one entry, `hashes` kept.
   - Headers as recorded (rate-limit headers only).
   - A loader helper in `ggg_shapes.py` (e.g. `recording(name) -> dict`).
   - Nothing in these files may contain a real character id, item id, account or character name: add a test that scans the folder for 64-hex strings not in the synthetic set.
2. **Update `ggg_shapes.py`** defaults: real 3-window header values above; `ladder_entry(public=False)` omits the key (already does — keep); `league()` gains `category` and defaults `end_at=None` for challenge leagues too, matching reality.
3. **New tests**: `parse_leagues` + `pick_league` on `recordings/leagues.json` picks `Covens`; ladder parsing of the recorded page (private = no `public` key); fetcher handling of recorded items/passives bodies; rate-limit header parsing of the recorded headers (3 windows).
4. **Smoke 48 h guard** (`smoke.py`): right after `pick_league`, if the picked league's `start_at` is None or `now - start_at < NEW_LEAGUE_PAUSE`, stop with `stopped_because = "league started less than 48 h ago"` (or "league has no start date") — no ladder or character request is sent; `summary.json` is still written. `now` from an injectable clock (default `system_clock`) so tests can drive it. Tests for both branches.
5. **`category.current`** (`leagues.py`): `LeagueInfo` gets `current: bool | None = None` (True/False from `category.current` when `category` is an object, False when `category` is an object without `current`, None when `category` is missing). `pick_league` unchanged. In `run.py`, after a successful pick, if `picked.current is not True`, send one alert `level="warning"`: `"League <id> is not marked current by GGG; crawling continues"`, then carry on. Tests for True / missing / no category.

## Rules

- No network, no `.env`, no main DB, no git writes. Format/lint only `backend/crawler/`.
- Postgres tests with `ELO_TEST_DB_SUFFIX=p3r1`.
- Do not loosen any safety rule; do not change limits, caps, or the endpoint table.
- Anything unclear: stop and report back instead of choosing.

## Done when

All crawler tests and the full backend suite pass (`ELO_TEST_DB_SUFFIX=p3r1 python -m pytest -q`), `ruff check backend/crawler` and `ruff format --check backend/crawler` are clean, and a short report lists the files changed.

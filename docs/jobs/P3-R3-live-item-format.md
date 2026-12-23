# P3-R3 — Live item format (normaliser) and first-run findings

Decision: P3-29. Found in the first end-to-end run (2026-11-30): 199 characters crawled, but `agg_mod_demand` came out empty and the log had 19,024 "unrecognised mod line" warnings (40,926 log lines). No live calls while coding: all evidence below is from the stored crawl and the 2026-11-29 smoke recording.

## What the live character API sends (survey of all 199 stored item bodies)

| Key | Entry type | Count | Notes |
| --- | --- | --- | --- |
| `explicitMods` | object `{description, flags?}` | 21,267 | crafted and fractured mods are here, marked by flags |
| `implicitMods` | object `{description, flags?}` | 1,771 | |
| `enchantMods` | string | 1,017 | cluster-jewel enchants contain `\n` |
| `utilityMods` | string | 661 | flasks |
| `craftedMods`, `fracturedMods`, `veiledMods`, eldritch keys | — | 0 | not sent at all |

Flags seen: `crafted: true` (533, Magic/Rare), `fractured: true` (176, Magic/Rare), `mutated: true` (75, Unique only), `vestigial: true` (48, implicit, Unique only).

Markup inside `description`: `[id|Label]` (655, e.g. `Allocates [wand_elemental_notable1662|Prism Weave]`) and `[Label]` (287, e.g. `[Onslaught]`). The game shows only the label.

Today `_lines` does `str(raw)`, so every object becomes the text `{'description': ...}` and nothing matches. The same `str()` is in the classifier's fallback (`backend/classifier/totals.py`, `_MOD_KEYS` loop), and `result.unrecognised` (read by the classifier's text matcher) holds those object strings too.

## A. Backend agent — normaliser and classifier (`backend/normaliser/`, `backend/classifier/totals.py`)

1. **One text helper** in the normaliser, e.g. `mod_entry_text(entry) -> str` and `mod_entry_flags(entry) -> dict`: a string is used as is; an object gives `description` and `flags` (missing / not a dict = no flags); anything else is an invalid entry (reported, not guessed). Markup is removed: `[a|B]` -> `B`, `[B]` -> `B`. The helper is used by `_lines` and by the classifier's fallback loop, so both read the same text.
2. **Flags route the line to its source.** An `explicitMods` entry with `crafted: true` is handled exactly like a `craftedMods` line today (`_crafted_lines`); with `fractured: true` exactly like a `fracturedMods` line (`_ladder_lines` with source `fractured`, and the item's `fractured` field true). The existing `craftedMods` / `fracturedMods` / `veiledMods` keys keep working (trade API and the golden fixtures still use them). Aggregation is unchanged: mod demand already counts `explicit` + `fractured`, not `crafted`.
3. **Unknown flags** (anything other than `crafted` / `fractured` on a non-unique; `mutated` and `vestigial` only appear on uniques, which have no mods): the line is reported as unrecognised with reason `unknown flag`, never matched. A flag whose value is false is no flag.
4. **`unrecognised`** holds the clean text (markup removed, never an object string).
5. **Log volume:** the per-line "unrecognised mod line" message drops to DEBUG (part B adds the summary). The other normaliser warnings (unique base not in the patch) stay.
6. Tests:
   - Each entry shape: string, object, object with flags, invalid entry; markup with and without id.
   - The same item in the old shape (`craftedMods` / `fracturedMods` strings) and in the live shape (flags) gives identical `NormalisedItem`s.
   - The recorded items fixture (`backend/crawler/tests/fixtures/recordings/items.json`, anonymised) normalises with no object-string lines in `unrecognised`.
   - The classifier fallback reads object entries.
   - The golden-fixture tests still pass unchanged.

## B. Backend agent — one summary instead of thousands of warnings (`backend/aggregation/`, `backend/classifier/`)

The aggregation run and the classifier run each log one WARNING summary at the end — lines checked, unrecognised count per reason, and the 10 most frequent unrecognised lines (text only, no character or account).

## C. Crawler agent — progress line (`backend/crawler/fetcher.py`)

One INFO line every 25 characters attempted and at the end of `fetch`: `characters fetched n (ok / private / missing / failed), daily budget used u of 1700`. No ids or names in the line.

## Not code

- **Publish HTTP 422**: the `elo-data` repo had no commits, so GitHub could not create a release. Fixed by the owner (README added, 2026-11-30). No code change.

## Rules for the agents

- Only your own folders. Backend agent: `backend/normaliser/`, `backend/classifier/`, `backend/aggregation/` and their tests. Crawler agent: `backend/crawler/`. Do not edit `docs/`, `shared/`, or each other's folders.
- No network, never read `.env`, never touch the main dev DB, no git writes.
- Postgres tests with your own suffix: backend `ELO_TEST_DB_SUFFIX=p3r3b`, crawler `p3r3c`.
- Anything unclear: stop and report the question.

## Done when

The full backend suite passes, `ruff check` and `ruff format --check` are clean on your folders, and you send a short report of the files changed. The orchestrator then reruns the pipeline on the stored crawl (no GGG requests) and checks `agg_mod_demand` and the warning summary before publishing.

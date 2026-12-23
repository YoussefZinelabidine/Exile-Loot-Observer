# P2-F2 · Check an item screen

- **Agent:** frontend agent (Sonnet) · **Status:** waiting for "implement" go-ahead
- **Design sections:** What the user sees; Implementation → Frontend 5; mock-ups (KEEP panel, other verdicts, "Why?" panel) in `specs/` (local)

## Goal

A paste box on the Check an item screen: paste item text → `parseItem` → `scoreItem` against the loaded snapshot → the full panel as in the mock-ups:
- verdict word and colour;
- mod list: counted mods highlighted with roll tier and demand tier, others greyed;
- "low data" marker, corrupted note, unrecognised-mods flag;
- messages for unidentified items, unsupported language and unsupported items;
- a basic "Why?" section: best build, its size, fit, other builds that fit, data freshness.

"Open trade search", wiki/poedb links and "Verdict wrong" come in Phase 4 (Frontend 7).

## Acceptance tests

Component tests with the golden items and the fixture snapshot; every verdict and message state renders; no network.

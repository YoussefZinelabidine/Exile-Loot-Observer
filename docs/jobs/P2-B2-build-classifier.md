# P2-B2 · Build classifier

- **Agent:** backend agent (Sonnet) · **Status:** questions answered 2026-11-24 (all recommendations accepted, see P2-overview); waiting for "implement" go-ahead
- **Design sections:** Build classification; Implementation → Backend 7

## Goal

For each fetched character:
- rough life / ES / mana totals from items (normaliser rows) and the passive tree (skill tree export, allocated nodes, tree jewels);
- keystone flags;
- main skill from socketed gems and links (RePoE `gems.json` tags), corrected by the override table;
- damage type;
- the two-level node ids `arch:<defence>-<damage>` and `skill:<gem-slug>`.

Writes `character_builds`.

## Also

A hand-review report (CSV in the data folder): character name, class, level, label, totals, main skill and its links, for the owner's week-one check (design: "hand-review classification in week one").

## Acceptance tests

Hand-written character fixtures (items + tree JSON) for: life attack, CI ES spell, hybrid, MoM / EB / Petrified Blood flags, minion, damage over time, CoC, CwC, Arcanist Brand, totem, mine, aura bot, and ties in links.

# P2-B1 · Migration 0002: classification and aggregation tables

- **Agent:** backend agent (Sonnet) · **Status:** questions answered 2026-11-24; waiting for "implement" go-ahead
- **Design sections:** Implementation → Backend 7–9; App data and size

## Goal

Tables for:
- `character_builds`: character, run date, defence, damage, flags, main skill, node ids, classifier version.
- `natural_rates`: patch, tier set, item-level band, stat id, rate, sample size.
- Aggregates per run date: `agg_build_nodes` and `agg_mod_demand`, every number stored with its sample size.

Kept 14 days (question 19).

## Files

`backend/common/models.py`, `backend/migrations/versions/0002_*.py` and tests. The owner runs the migration on the dev database after review (decision 12).

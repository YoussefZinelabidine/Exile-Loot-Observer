# P2-B4 · Aggregation

- **Agent:** backend agent (Sonnet) · **Status:** questions answered 2026-11-24 (all recommendations accepted, see P2-overview); waiting for "implement" go-ahead
- **Design sections:** Relevance formula (all); Item scoring (core mods, demand_low); Implementation → Backend 9

## Goal

Per run date:
- weights (each account's items of a class share weight 1) and effective sample sizes (Kish);
- observed shares with the tier gate;
- smoothing toward the parent (main skill → archetype → class overall → natural rate; α per question 14);
- p_exp mixed by the bases each build wears;
- lift capped at 20, demand, `demand_low` (question 15);
- core mods (question 16), provisional tiers (question 17);
- build sizes, `shown_on_own` (≥ 150 effective accounts), `low_data` (question 18).

Every number is written with its sample size into the P2-B1 tables. Market demand is not computed here (the app does it).

## Notes from the P2-B1/B3 review (2026-11-24)

- p_exp is mixed per (base, item-level band) using `agg_base_shares` (decision P2-30) and `natural_rates` keyed by (tier set, band).
- A stat with no `natural_rates` row for a tier set/band cannot roll there: use the run's floor.
- The daily file's `nodeDemand.effective_items` is `agg_node_classes.weight_sum` (W_b), not the Kish size.
- Use the tier-gate helper from `backend/scoring/score.py` (one formula everywhere).

## Acceptance tests

A synthetic population with known, hand-computable answers for every formula; smoothing at tiny and large samples; lift cap; account weighting (one account with 5 rings counts once); determinism.

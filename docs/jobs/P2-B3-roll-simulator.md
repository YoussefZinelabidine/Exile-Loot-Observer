# P2-B3 · Natural roll simulator

- **Agent:** backend agent (Sonnet) · **Status:** questions answered 2026-11-24 (all recommendations accepted, see P2-overview); waiting for "implement" go-ahead
- **Design sections:** Relevance formula (natural roll rate); Implementation → Backend 8

## Goal

Once per patch: for each base (tier set) and item-level band, the probability that a random rare carries stat m at a qualifying tier, from RePoE spawn weights. Rules: prefix/suffix limits, mod groups exclusive, tier availability by item level, natural pool only (no crafted, essence, influence-exclusive or PoE Royale mods). Monte Carlo with numpy and a fixed seed, with enough samples for ±0.1% absolute error (report the sample size used), and a small floor. Writes `natural_rates`.

## Acceptance tests

Deterministic output for a fixed seed; an analytic check on a tiny synthetic pool (two families, known weights) within tolerance; group exclusivity; item-level gating; floor applied.

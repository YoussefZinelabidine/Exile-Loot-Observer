# Validation (Phase 5)

How ELO checks its verdicts against the market, and how the result reaches the app. Decisions P5-1 and P5-2 in
`docs/decisions.md` hold the exact numbers.

## What runs, and when

| Time (local) | Task | What it does |
| --- | --- | --- |
| 01:10 | ELO validate (`ops/windows/validate.cmd`) | `python -m backend.crawler.validate`: trade searches + fetches through the one shared limiter, only between 01:00 and 06:00, hard nightly caps, circuit breaker on any 429. Samples listings per item class across price buckets (1–5, 5–20, 20–100, 100–500, 500+ chaos); never chosen by ELO's own mods. Re-checks earlier listings to see which were delisted. Stores them in `trade_listings`. |
| 05:00 | ELO nightly (`ops/windows/nightly.cmd`) | `python -m backend.validation` runs before the pipeline. When it has enough data it writes per-class thresholds to `validation_runs`, and the daily snapshot built right after carries `validated: true` and `params.thresholds.by_item_class`. |

The first nights run smoke-sized (`ELO_VALIDATE_LIMITS` in `validate.cmd`: 2 searches, 4 fetches) until the trade
policy names and limits are confirmed in the night's log. Then clear that line to use the full hard-coded caps.

## Method (short)

- **Label:** first-seen asking price, converted to chaos at that day's poe.ninja rates. Only fresh listings (first
  seen at most 48 h after `indexed`); 1c-or-less and above the tune window's 99th percentile are dropped.
- **Weight:** price-bucket inclusion (search total ÷ sampled) × 2 when the listing was gone at the first next-night
  re-check (a likely sale).
- **Scoring:** each listing is scored with the newest snapshot built *before* the day it was seen (at most 7 days
  older), so no future data leaks in.
- **Split:** days 60 % tune / 40 % test. X = tune-window 75th-percentile price per class ("worth keeping").
- **Metrics:** KEEP precision (share of KEEP items worth ≥ X), missed-value rate (share of items worth > X called NO
  BUYER), Spearman and NDCG@20 of fit against log price. Compared with two baselines that flag the same number of
  items: mod count, and summed shares without the lift.
- **Tuned per class:** `keep_fit` and `price_check_fit`. A class passes on the test window with at least 10 KEEP,
  KEEP precision above both baselines, and missed-value at most 10 % and no worse than the baselines.
- **Classes that fail** keep null thresholds: the app caps them at PRICE CHECK and says "Not validated for this item
  class yet".

## Needs before the first result

At least 3 nights of listings, 200 labelled listings per class and 30 per window. With the smoke-sized limits this
never fills: the full caps are needed (see above).

## Reading a run

Each run writes `ELO_DATA_DIR/validation/validation-<league>-<date>.md` (metrics per class, baselines, chosen thresholds,
drop counts) and one `validation_runs` row. The app's Data and settings screen shows how many item classes are
validated.

## Status (2026-12-23)

Code done and reviewed (P5-C1, P5-B1). No listings collected yet: the first overnight run is scheduled.

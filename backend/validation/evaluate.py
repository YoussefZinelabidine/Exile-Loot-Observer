"""Evaluation: labels, time split, tuning, test, baselines. Pure (no database, no network).

Rules (design "Validation", HANDOFF 11) and the choices made in P5-B1:

- Labels: price in chaos at that day's rates (the price at first sighting when the collector
  recorded it, else the current price); the listing was first seen within 48 h of its
  ``indexed`` time; prices of 1 chaos or less are dropped; above the class's 99th percentile
  dropped; a listing delisted within 36 h of first seen has weight 2 (rough "sold" signal).
- Time split by calendar day (UTC, of ``first_seen``): the first 60 % of the days (at least one,
  leaving at least one) are the tune window, the rest the test window. Everything that depends on
  data (99th percentile cut-off, X = the class's 75th percentile label, the tuned thresholds) is
  computed from the tune window only and then frozen; the test window is only scored.
- A listing first seen on day D is scored with the snapshot of the newest day before D (within 7
  days): "score from day d, test on d+1..d+7".
- Tuning grid per class: ``keep_fit`` x ``price_check_fit``. Others are fixed (see FIXED). Best =
  highest weighted KEEP precision on the tune window among settings whose missed-value rate is at
  most the cap and that flag at least MIN_KEEP_TUNE items KEEP; ties: more KEEP items, then lower
  keep_fit, then lower price_check_fit.
- A class passes when, on the test window, it flags at least MIN_KEEP_TEST items KEEP, its KEEP
  precision is higher than both baselines' (same number of items flagged by the baseline score) and
  its missed-value rate is within the cap and no worse than both baselines' (same number of
  lowest-scored items flagged NO BUYER). A class that does not pass (or has no setting inside the
  missed-value cap) is left without thresholds: null thresholds cap its verdicts at PRICE CHECK,
  which is the design's "falls back to PRICE CHECK".
"""

import json
import math
from collections import defaultdict
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from backend.scoring import score_item
from backend.validation.currency import to_chaos
from backend.validation.metrics import (
    keep_precision,
    missed_value_rate,
    ndcg_at_k,
    percentile,
    spearman,
    top_flags,
)

MAX_AGE = timedelta(hours=48)
SOLD_WITHIN = timedelta(hours=36)  # gone by the first re-check of the next night
SOLD_WEIGHT = 2.0
MIN_PRICE = 1.0  # chaos; prices <= this are dumps
CAP_PERCENTILE = 99.0
X_PERCENTILE = 75.0
TUNE_SHARE = 0.6
MIN_DAYS = 3
MIN_LABELLED = 200  # per class
MIN_WINDOW = 30  # per class and window
MIN_KEEP_TUNE = 5
MIN_KEEP_TEST = 10
MISSED_CAP = 0.10
KEEP_FIT_GRID = (0.35, 0.45, 0.55, 0.65, 0.75)
PRICE_CHECK_FIT_GRID = (0.0, 0.15, 0.3)
# Thresholds that are not tuned (null would cap every verdict). 84 is the design's item level.
FIXED = {
    "min_build_accounts": 100,
    "craftable_discount": 0.0,
    "base_value_min_chaos": 10.0,
    "base_value_min_ilvl": 84,
}
SCORED_SOURCES = ("explicit", "fractured", "crafted")


@dataclass(frozen=True)
class RawListing:
    id: str
    item_class: str
    first_seen: datetime
    indexed_at: datetime | None
    delisted_at: datetime | None
    price_amount: float | None
    price_currency: str | None
    item: dict[str, Any]  # {"item": ..., "listing": ...} as the trade fetch gave it
    # Collector columns (migration 0007); all optional.
    first_price_amount: float | None = None
    first_price_currency: str | None = None
    bucket_total: int | None = None  # results of the search the listing came from
    bucket_sampled: int | None = None  # ids fetched from that search


@dataclass(frozen=True)
class Labelled:
    id: str
    item_class: str
    day: date
    price: float  # chaos
    weight: float
    item: dict[str, Any]


def label_listings(
    raw: list[RawListing], rates_for: Callable[[date], dict[str, float] | None]
) -> tuple[list[Labelled], dict[str, int]]:
    """Apply the label rules that do not need the split. Returns the rows and drop counts."""
    dropped: dict[str, int] = defaultdict(int)
    kept: list[tuple[Labelled, float]] = []
    for r in raw:
        if r.indexed_at is None or r.first_seen - r.indexed_at > MAX_AGE:
            dropped["not_fresh"] += 1
            continue
        day = r.first_seen.date()
        if r.first_price_amount is not None and r.first_price_currency:
            amount, currency = r.first_price_amount, r.first_price_currency
        else:
            amount, currency = r.price_amount, r.price_currency
        price = to_chaos(amount, currency, rates_for(day))
        if price is None:
            dropped["no_price"] += 1
            continue
        if price <= MIN_PRICE:
            dropped["dump"] += 1
            continue
        sold = r.delisted_at is not None and r.delisted_at - r.first_seen <= SOLD_WITHIN
        inclusion = 1.0
        if r.bucket_total and r.bucket_sampled and r.bucket_total > 0 and r.bucket_sampled > 0:
            inclusion = max(r.bucket_total / r.bucket_sampled, 1.0)
        weight = inclusion * (SOLD_WEIGHT if sold else 1.0)
        kept.append((Labelled(r.id, r.item_class, day, price, weight, r.item), weight))
    totals: dict[str, list[float]] = defaultdict(list)
    for row, weight in kept:
        totals[row.item_class].append(weight)
    mean = {c: sum(w) / len(w) for c, w in totals.items()}
    out = [
        Labelled(r.id, r.item_class, r.day, r.price, w / mean[r.item_class], r.item)
        for r, w in kept
    ]
    return out, dict(dropped)


def split_days(days: list[date]) -> tuple[list[date], list[date]]:
    """First 60 % of the distinct days are the tune window; at least one day on each side."""
    days = sorted(set(days))
    n_tune = min(max(1, math.floor(len(days) * TUNE_SHARE)), len(days) - 1)
    return days[:n_tune], days[n_tune:]


@dataclass
class Sample:
    id: str
    day: date
    price: float
    weight: float
    parsed: dict[str, Any]
    key: Hashable  # which daily snapshot scores it
    mod_count: int
    share_sum: float
    sig: str = ""  # the parsed item as text: equal items score alike


@dataclass
class ClassResult:
    item_class: str
    status: str = "not_enough_data"  # validated | failed | not_enough_data
    reason: str = ""
    x_chaos: float | None = None
    cutoff_chaos: float | None = None
    tune_samples: int = 0
    test_samples: int = 0
    thresholds: dict[str, Any] | None = None
    tune: dict[str, Any] = field(default_factory=dict)
    test: dict[str, Any] = field(default_factory=dict)
    baselines: dict[str, Any] = field(default_factory=dict)
    grid: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class Evaluation:
    enough_data: bool
    reason: str = ""
    tune_days: list[date] = field(default_factory=list)
    test_days: list[date] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)
    classes: dict[str, ClassResult] = field(default_factory=dict)

    @property
    def passed(self) -> dict[str, dict[str, Any]]:
        return {
            c: r.thresholds
            for c, r in sorted(self.classes.items())
            if r.status == "validated" and r.thresholds
        }


def variant(daily: dict[str, Any], item_class: str, thresholds: dict[str, Any]) -> dict[str, Any]:
    """The daily document with validated true and these thresholds for one class."""
    params = daily["params"]
    th = {**params["thresholds"], "by_item_class": {item_class: thresholds}}
    return {**daily, "validated": True, "params": {**params, "thresholds": th}}


def _shares(daily: dict[str, Any], item_class: str) -> dict[str, float]:
    node = ((daily.get("demand") or {}).get(item_class) or {}).get("all") or {}
    return {m["stat_id"]: m["share"] for m in node.get("mods") or []}


def _full_thresholds(keep_fit: float, price_check_fit: float) -> dict[str, Any]:
    return {"keep_fit": keep_fit, "price_check_fit": price_check_fit, **FIXED}


@dataclass
class _Scored:
    result: str
    fit: float


def _score_all(
    samples: list[Sample],
    item_class: str,
    thresholds: dict[str, Any],
    patch: dict[str, Any],
    dailies: dict[Hashable, dict[str, Any]],
    cache: dict[Hashable, _Scored],
) -> list[_Scored]:
    """Verdicts of the samples. Identical items scored with the same snapshot and thresholds are
    scored once (``cache``)."""
    variants: dict[Hashable, dict[str, Any]] = {}
    th_key = tuple(sorted(thresholds.items()))
    out: list[_Scored] = []
    for s in samples:
        ck = (s.key, item_class, th_key, s.sig)
        if ck not in cache:
            if s.key not in variants:
                variants[s.key] = variant(dailies[s.key], item_class, thresholds)
            v = score_item(s.parsed, patch, variants[s.key])
            cache[ck] = _Scored(v["result"], v["fit"] or 0.0)
        out.append(cache[ck])
    return out


def _metrics(samples: list[Sample], scored: list[_Scored], x: float) -> dict[str, Any]:
    labels = [s.price for s in samples]
    weights = [s.weight for s in samples]
    keep = [v.result == "KEEP" for v in scored]
    nb = [v.result == "NO_BUYER" for v in scored]
    fits = [v.fit for v in scored]
    logs = [math.log(p) for p in labels]
    return {
        "items": len(samples),
        "keep_count": sum(keep),
        "no_buyer_count": sum(nb),
        "keep_precision": keep_precision(keep, labels, weights, x),
        "missed_value_rate": missed_value_rate(nb, labels, weights, x),
        "spearman": spearman(fits, logs),
        "ndcg_at_20": ndcg_at_k(fits, logs, 20),
    }


def _baseline(
    samples: list[Sample], scored: list[_Scored], x: float, scores: list[float]
) -> dict[str, Any]:
    labels = [s.price for s in samples]
    weights = [s.weight for s in samples]
    n_keep = sum(v.result == "KEEP" for v in scored)
    n_nb = sum(v.result == "NO_BUYER" for v in scored)
    logs = [math.log(p) for p in labels]
    return {
        "keep_precision": keep_precision(
            top_flags(scores, n_keep, highest=True), labels, weights, x
        ),
        "missed_value_rate": missed_value_rate(
            top_flags(scores, n_nb, highest=False), labels, weights, x
        ),
        "spearman": spearman(scores, logs),
        "ndcg_at_20": ndcg_at_k(scores, logs, 20),
    }


def _prepare(
    rows: list[Labelled],
    normalise: Callable[[dict[str, Any]], dict[str, Any] | None],
    daily_for: Callable[[date], tuple[Hashable, dict[str, Any]] | None],
    dailies: dict[Hashable, dict[str, Any]],
    item_class: str,
    dropped: dict[str, int],
) -> list[Sample]:
    out: list[Sample] = []
    for r in sorted(rows, key=lambda r: r.id):
        parsed = normalise(r.item)
        found = daily_for(r.day)
        if parsed is None or found is None:
            continue
        if parsed["item"].get("item_class") != item_class:
            # e.g. a Thrusting One Hand Sword stored under the one-hand sword class
            dropped["class_mismatch"] = dropped.get("class_mismatch", 0) + 1
            continue
        key, daily = found
        dailies[key] = daily
        mods = [m for m in parsed["mods"] if m.get("source") in SCORED_SOURCES]
        shares = _shares(daily, item_class)
        stats = {sid for m in mods for sid in m.get("stat_ids") or []}
        sig = json.dumps(parsed, sort_keys=True, default=str)
        out.append(
            Sample(
                r.id, r.day, r.price, r.weight, parsed, key, len(mods),
                sum(shares.get(sid, 0.0) for sid in stats), sig,
            )
        )  # fmt: skip
    return out


def evaluate(
    labelled: list[Labelled],
    *,
    patch: dict[str, Any],
    normalise: Callable[[dict[str, Any]], dict[str, Any] | None],
    daily_for: Callable[[date], tuple[Hashable, dict[str, Any]] | None],
    missed_cap: float = MISSED_CAP,
    keep_grid: tuple[float, ...] = KEEP_FIT_GRID,
    price_check_grid: tuple[float, ...] = PRICE_CHECK_FIT_GRID,
    min_labelled: int = MIN_LABELLED,
    min_window: int = MIN_WINDOW,
    min_keep_tune: int = MIN_KEEP_TUNE,
    min_keep_test: int = MIN_KEEP_TEST,
) -> Evaluation:
    days = sorted({r.day for r in labelled})
    if len(days) < MIN_DAYS:
        return Evaluation(
            False, f"not enough data: {len(days)} day(s) of listings, need {MIN_DAYS}"
        )
    tune_days, test_days = split_days(days)
    tune_set = set(tune_days)
    ev = Evaluation(True, tune_days=tune_days, test_days=test_days)
    by_class: dict[str, list[Labelled]] = defaultdict(list)
    for r in labelled:
        by_class[r.item_class].append(r)
    dailies: dict[Hashable, dict[str, Any]] = {}
    cache: dict[Hashable, _Scored] = {}

    for item_class in sorted(by_class):
        rows = by_class[item_class]
        res = ClassResult(item_class)
        ev.classes[item_class] = res
        if len(rows) < min_labelled or len({r.day for r in rows}) < MIN_DAYS:
            res.reason = f"{len(rows)} labelled listings over {len({r.day for r in rows})} days"
            continue
        tune_prices = [r.price for r in rows if r.day in tune_set]
        if len(tune_prices) < min_window:
            res.reason = f"only {len(tune_prices)} listings in the tune window"
            continue
        # Frozen from the tune window only.
        res.cutoff_chaos = percentile(tune_prices, CAP_PERCENTILE)
        kept = [r for r in rows if r.price <= res.cutoff_chaos]
        res.x_chaos = percentile([r.price for r in kept if r.day in tune_set], X_PERCENTILE)
        tune = _prepare(
            [r for r in kept if r.day in tune_set],
            normalise, daily_for, dailies, item_class, ev.dropped,
        )  # fmt: skip
        # Items the engine does not score (uniques, unsupported) are not part of the evaluation.
        # The first grid point's verdicts are reused by the grid below (the cache).
        first = _full_thresholds(keep_grid[0], price_check_grid[0])
        tune = [
            s
            for s, v in zip(
                tune, _score_all(tune, item_class, first, patch, dailies, cache), strict=True
            )
            if v.result != "NOT_SCORED"
        ]
        res.tune_samples = len(tune)
        if len(tune) < min_window:
            res.reason = f"scored listings: {len(tune)} in the tune window (need {min_window})"
            continue
        x = res.x_chaos

        best: tuple[Any, ...] | None = None
        for kf in keep_grid:
            for pc in price_check_grid:
                scored = _score_all(
                    tune, item_class, _full_thresholds(kf, pc), patch, dailies, cache
                )
                m = _metrics(tune, scored, x)
                eligible = (
                    m["keep_count"] >= min_keep_tune
                    and m["keep_precision"] is not None
                    and m["missed_value_rate"] <= missed_cap
                )
                res.grid.append({"keep_fit": kf, "price_check_fit": pc, "eligible": eligible, **m})
                if eligible:
                    rank = (-m["keep_precision"], -m["keep_count"], kf, pc)
                    if best is None or rank < best[0]:
                        best = (rank, kf, pc, m)
        if best is None:
            res.status = "failed"
            res.reason = (
                f"no setting keeps the missed-value rate within {missed_cap:.0%} "
                "with enough KEEP items"
            )
            continue
        _, kf, pc, res.tune = best  # frozen here; the test window is scored below
        res.thresholds = _full_thresholds(kf, pc)
        test = _prepare(
            [r for r in kept if r.day not in tune_set],
            normalise, daily_for, dailies, item_class, ev.dropped,
        )  # fmt: skip
        scored = _score_all(test, item_class, res.thresholds, patch, dailies, cache)
        test = [s for s, v in zip(test, scored, strict=True) if v.result != "NOT_SCORED"]
        scored = [v for v in scored if v.result != "NOT_SCORED"]
        res.test_samples = len(test)
        if len(test) < min_window:
            res.status, res.thresholds = "not_enough_data", None
            res.reason = f"scored listings: {len(test)} in the test window (need {min_window})"
            continue
        res.test = _metrics(test, scored, x)
        res.baselines = {
            "mod_count": _baseline(test, scored, x, [float(s.mod_count) for s in test]),
            "observed_share_sum": _baseline(test, scored, x, [s.share_sum for s in test]),
        }
        t, b = res.test, res.baselines
        reasons = []
        if t["keep_count"] < min_keep_test:
            reasons.append(f"only {t['keep_count']} KEEP items in the test window")
        else:
            for name, base in b.items():
                bp = base["keep_precision"] or 0.0
                if not (t["keep_precision"] or 0.0) > bp:
                    reasons.append(f"KEEP precision not above the {name} baseline")
                if t["missed_value_rate"] > base["missed_value_rate"] + 1e-12:
                    reasons.append(f"missed-value rate above the {name} baseline")
        if t["missed_value_rate"] > missed_cap:
            reasons.append(f"missed-value rate above the {missed_cap:.0%} cap in the test window")
        if reasons:
            res.status, res.reason, res.thresholds = "failed", "; ".join(reasons), None
        else:
            res.status = "validated"
    return ev


__all__ = ["Evaluation", "Labelled", "RawListing", "evaluate", "label_listings", "split_days"]

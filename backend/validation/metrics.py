"""Metrics and baselines. Pure functions on plain lists (hand-checked in the tests)."""

import math
from collections.abc import Sequence


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile (q in 0..100), like numpy's default."""
    if not values:
        raise ValueError("no values")
    data = sorted(values)
    pos = (len(data) - 1) * q / 100
    low = math.floor(pos)
    high = math.ceil(pos)
    return data[low] + (data[high] - data[low]) * (pos - low)


def _ranks(values: Sequence[float]) -> list[float]:
    """Average ranks (1-based); ties share the mean of their positions."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Spearman rank correlation; None when it is undefined (under 2 points, or a constant)."""
    if len(x) != len(y) or len(x) < 2:
        return None
    rx, ry = _ranks(x), _ranks(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sxx = sum((a - mx) ** 2 for a in rx)
    syy = sum((b - my) ** 2 for b in ry)
    if sxx == 0 or syy == 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True)) / math.sqrt(sxx * syy)


def ndcg_at_k(scores: Sequence[float], relevance: Sequence[float], k: int = 20) -> float | None:
    """NDCG@k of ranking by ``scores`` (descending, ties by original order) for ``relevance``."""
    if len(scores) != len(relevance) or not scores:
        return None
    order = sorted(range(len(scores)), key=lambda i: (-scores[i], i))

    def dcg(rels: Sequence[float]) -> float:
        return sum(r / math.log2(i + 2) for i, r in enumerate(rels[:k]))

    ideal = dcg(sorted(relevance, reverse=True))
    if ideal <= 0:
        return None
    return dcg([relevance[i] for i in order]) / ideal


def keep_precision(
    keep: Sequence[float | bool], labels: Sequence[float], weights: Sequence[float], x: float
) -> float | None:
    """Weighted share of flagged items worth at least ``x`` chaos; None when none is flagged.

    A flag may be fractional (a tied group split at a boundary, see ``top_flags``).
    """
    total = sum(f * w for f, w in zip(keep, weights, strict=True))
    if total <= 0:
        return None
    good = sum(f * w for f, v, w in zip(keep, labels, weights, strict=True) if v >= x)
    return good / total


def missed_value_rate(
    no_buyer: Sequence[float | bool], labels: Sequence[float], weights: Sequence[float], x: float
) -> float:
    """Weighted share of items worth more than ``x`` chaos that were flagged NO BUYER."""
    total = sum(w for v, w in zip(labels, weights, strict=True) if v > x)
    if total <= 0:
        return 0.0
    missed = sum(f * w for f, v, w in zip(no_buyer, labels, weights, strict=True) if v > x)
    return missed / total


def top_flags(scores: Sequence[float], n: int, *, highest: bool) -> list[float]:
    """Flag the ``n`` highest (or lowest) scores. Items tied at the boundary share the
    remaining credit equally (a fraction between 0 and 1), so the order of equal scores never
    helps or hurts a baseline."""
    flags = [0.0] * len(scores)
    if n <= 0 or not scores:
        return flags
    ordered = sorted(set(scores), reverse=highest)
    left = float(min(n, len(scores)))
    for value in ordered:
        group = [i for i, v in enumerate(scores) if v == value]
        take = min(left, float(len(group)))
        for i in group:
            flags[i] = take / len(group)
        left -= take
        if left <= 0:
            break
    return flags

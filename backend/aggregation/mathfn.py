"""Small numeric helpers for the aggregation: Kish size, smoothing, beta-binomial alpha, beta ppf.

Pure python, deterministic, no scipy.
"""

import math
from collections.abc import Iterable, Sequence


def kish(weights: Iterable[float]) -> float:
    """Kish effective sample size ``(sum w)^2 / sum w^2``; 0 for no weight."""
    total = 0.0
    squares = 0.0
    for w in weights:
        total += w
        squares += w * w
    return total * total / squares if squares > 0 else 0.0


def smooth(w: float, total: float, alpha: float, parent: float) -> float:
    """``p_obs = (w + alpha x parent) / (W + alpha)``."""
    return (w + alpha * parent) / (total + alpha)


def lift_and_demand(p_obs: float, p_exp: float, cap: float) -> tuple[float, bool, float]:
    """Lift = min(p_obs / p_exp, cap), capped flag, demand = p_obs x max(0, ln lift)."""
    if p_exp <= 0:
        raise ValueError("p_exp must be positive")
    ratio = p_obs / p_exp
    capped = ratio > cap
    lift = cap if capped else ratio
    return lift, capped, p_obs * max(0.0, math.log(lift)) if lift > 0 else 0.0


def alpha_method_of_moments(
    observations: Sequence[tuple[float, float, float]], low: float = 1.0, high: float = 200.0
) -> float:
    """Beta-binomial method of moments for the smoothing strength alpha.

    Each observation is ``(n, p_hat, p0)``: effective sample size, observed share and the parent
    estimate it is pulled toward. With prior Beta(alpha p0, alpha (1 - p0)), the variance of
    ``p_hat`` around ``p0`` is ``p0 q0 (alpha + n) / (n (alpha + 1))``. Matching the observed
    ``sum n (p_hat - p0)^2 = A`` to ``sum p0 q0 (alpha + n) = C alpha + D`` (times ``alpha + 1``)
    gives ``alpha = (D - A) / (A - C)`` with ``C = sum p0 q0`` and ``D = sum n p0 q0``.

    Data tighter than binomial noise (A <= C) means no extra spread: alpha = ``high``. Spread of
    at least D means no information in the parent: alpha = ``low``. The result is clamped.
    """
    a = c = d = 0.0
    for n, p_hat, p0 in observations:
        spread = p0 * (1 - p0)
        if n <= 0 or spread <= 0:
            continue
        a += n * (p_hat - p0) ** 2
        c += spread
        d += n * spread
    if c == 0:
        return high
    if a <= c:
        return high
    if a >= d:
        return low
    return min(high, max(low, (d - a) / (a - c)))


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction of the incomplete beta function (modified Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return h


def beta_cdf(x: float, a: float, b: float) -> float:
    """Regularised incomplete beta ``I_x(a, b)``."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    log_front = (
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    )
    front = math.exp(log_front)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def beta_ppf(q: float, a: float, b: float) -> float:
    """Inverse of ``beta_cdf`` by bisection (60 steps: far below 1e-12)."""
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if beta_cdf(mid, a, b) < q:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2

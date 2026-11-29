"""Aggregation (build-order step 9, job P2-B4).

``compute_aggregates`` is the pure maths (weights, Kish sizes, smoothing, natural-rate mixing,
lift cap, demand, demand_low, core mods, provisional tiers, build sizes). ``run_aggregation``
loads one run from the database, computes and writes the P2-B1 tables. Run it with
``python -m backend.aggregation --league <id> --date <YYYY-MM-DD> --patch <patch.json>``.
"""

from backend.aggregation.compute import (
    AggregateResult,
    CharacterObs,
    ItemObs,
    NaturalTable,
    compute_aggregates,
)
from backend.aggregation.params import AggParams
from backend.aggregation.run import AggregationError, run_aggregation

__all__ = [
    "AggParams",
    "AggregateResult",
    "AggregationError",
    "CharacterObs",
    "ItemObs",
    "NaturalTable",
    "compute_aggregates",
    "run_aggregation",
]

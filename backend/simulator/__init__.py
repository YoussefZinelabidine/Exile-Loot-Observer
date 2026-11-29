"""Natural roll simulator (build-order step 8, job P2-B3).

``simulate_patch`` turns the tier ladders of a patch into ``natural_rates``: the chance a random
rare of a tier set and item-level band carries a stat at a qualifying tier.
"""

from backend.simulator.params import SimParams, samples_for_abs_error
from backend.simulator.simulate import RateRow, gate_limit, simulate_patch, simulate_tier_set
from backend.simulator.store import tier_sets_from_repoe, write_natural_rates

__all__ = [
    "RateRow",
    "SimParams",
    "gate_limit",
    "samples_for_abs_error",
    "simulate_patch",
    "simulate_tier_set",
    "tier_sets_from_repoe",
    "write_natural_rates",
]

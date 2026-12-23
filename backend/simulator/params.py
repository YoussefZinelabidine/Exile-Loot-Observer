"""Simulator parameters. Everything the owner may tune is a parameter, not a constant in code."""

import math
from dataclasses import dataclass, field

# Owner decisions 2026-11-24 (P2-overview 11 to 13).
DEFAULT_BANDS: tuple[tuple[int, int | None], ...] = (
    (1, 67),
    (68, 74),
    (75, 81),
    (82, 83),
    (84, 85),
    (86, None),  # open-ended
)
GEAR_MOD_COUNTS: dict[int, float] = {4: 7 / 12, 5: 4 / 12, 6: 1 / 12}
JEWEL_MOD_COUNTS: dict[int, float] = {3: 1 / 2, 4: 1 / 2}
JEWEL_CLASSES = frozenset({"Jewel", "AbyssJewel"})
MAX_ITEM_LEVEL = 86  # no natural mod needs a higher item level


SIMULATOR_VERSION = "2"  # bump when the simulation logic changes


def samples_for_abs_error(abs_error: float = 0.001, z: float = 1.96) -> int:
    """Monte Carlo samples so a rate is within ``abs_error`` (absolute) at ``z`` sigma.

    Worst case p = 0.5: n = z^2 * 0.25 / abs_error^2 (960,400 for +-0.1% at 95%).
    """
    return math.ceil(z * z * 0.25 / (abs_error * abs_error))


@dataclass(frozen=True)
class SimParams:
    seed: int = 20261124
    samples: int = field(default_factory=samples_for_abs_error)  # per (tier set, band)
    floor: float = 1e-4  # smallest rate ever written
    top_fraction: float = 0.4  # tier gate (params.tier_gate of the daily file)
    always_top_tiers: int = 2
    bands: tuple[tuple[int, int | None], ...] = DEFAULT_BANDS
    gear_mod_counts: dict[int, float] = field(default_factory=lambda: dict(GEAR_MOD_COUNTS))
    jewel_mod_counts: dict[int, float] = field(default_factory=lambda: dict(JEWEL_MOD_COUNTS))
    jewel_classes: frozenset[str] = JEWEL_CLASSES
    # Item level inside a band: "uniform" draws every level of the band equally often,
    # "min" / "max" use the band's lowest / highest level (open band: max_ilvl).
    ilvl_rule: str = "uniform"
    max_ilvl: int = MAX_ITEM_LEVEL
    # Samples per numpy chunk. Mostly a memory setting, but random numbers are drawn per chunk, so
    # a different chunk size gives different (equally valid) draws for the same seed.
    chunk: int = 20000

    def mod_counts_for(self, item_class: str) -> dict[int, float]:
        return self.jewel_mod_counts if item_class in self.jewel_classes else self.gear_mod_counts

    def run_params(self) -> dict[str, object]:
        """Settings stored with a run (``natural_rate_runs.params``)."""
        return {"ilvl_rule": self.ilvl_rule, "max_ilvl": self.max_ilvl, "chunk": self.chunk}

    def validate(self) -> None:
        if not 0 <= self.floor < 1:
            raise ValueError("floor must be in [0, 1)")
        if self.samples < 1:
            raise ValueError("samples must be positive")
        if self.ilvl_rule not in ("uniform", "min", "max"):
            raise ValueError("ilvl_rule must be uniform, min or max")
        for counts in (self.gear_mod_counts, self.jewel_mod_counts):
            if abs(sum(counts.values()) - 1) > 1e-9 or min(counts) < 0:
                raise ValueError("mod count probabilities must be non-negative and sum to 1")

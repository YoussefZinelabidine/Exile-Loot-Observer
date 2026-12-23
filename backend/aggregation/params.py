"""Aggregation parameters (owner decisions P2-overview 14 to 18). Stored with every run."""

from dataclasses import dataclass


@dataclass(frozen=True)
class AggParams:
    top_fraction: float = 0.4  # tier gate (params.tier_gate of the daily file)
    always_top_tiers: int = 2
    alpha_low: float = 1.0  # smoothing strength clamp (question 14)
    alpha_high: float = 200.0
    lift_cap: float = 20.0
    demand_low_quantile: float = 0.10  # 10th percentile of the Beta posterior (question 15)
    core_size: int = 8  # top 8 by demand (question 16)
    core_min_effective_obs: float = 10.0
    tiers_s: int = 2  # provisional tiers: top 2 S, next 2 A, rest of core B (question 17)
    tiers_a: int = 2
    low_data_min_effective_accounts: float = 50.0  # question 18
    low_data_min_effective_items: float = 10.0
    min_effective_accounts_own_node: float = 150.0  # shown_on_own

    def as_json(self) -> dict[str, object]:
        return {
            "tier_gate": {
                "top_fraction": self.top_fraction,
                "always_top_tiers": self.always_top_tiers,
            },
            "alpha_clamp": [self.alpha_low, self.alpha_high],
            "lift_cap": self.lift_cap,
            "demand_low_quantile": self.demand_low_quantile,
            "core": {"size": self.core_size, "min_effective_obs": self.core_min_effective_obs},
            "items": "rare only (P2-40 bias: magic items such as magic jewels missing)",
            "effective_sizes": "account level (P2-37)",
            "tiers": {"provisional": True, "s": self.tiers_s, "a": self.tiers_a},
            "low_data": {
                "min_effective_accounts": self.low_data_min_effective_accounts,
                "min_effective_items": self.low_data_min_effective_items,
            },
            "min_effective_accounts_own_node": self.min_effective_accounts_own_node,
        }

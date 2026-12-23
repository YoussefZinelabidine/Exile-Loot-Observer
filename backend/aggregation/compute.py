"""The aggregation maths: pure functions from a population to table rows (no database).

Definitions (design "Relevance formula"; owner decisions P2-overview 14 to 18, P2-30, P2-35):

- Weights. All items of one class held by one account share a weight of 1 across the whole run
  (each item 1 / k, k = the account's items of that class over all its characters). A node's
  ``W`` is the sum of its items' weights, ``w_m`` the sum over items with a qualifying roll of
  stat m. Effective sizes are measured per ACCOUNT (P2-37): an account's weight in a cell is the
  sum of its item weights there, and the Kish size is taken over those account weights (for
  ``effective_obs`` only over the items carrying the mod). One account with ten jewels is one
  observation, and everything is in the units of W.
- Known bias (P2-40): only rare items are counted, so magic items (e.g. magic jewels) are missing.
- Tree. ``all`` -> archetype ``arch:<defence>-<damage>`` -> main skill
  ``skill:<defence>-<damage>-<gem-slug>`` (its parent is the archetype in its id).
- Smoothing. ``p_obs = (w + alpha p_parent) / (W + alpha)``. The parent of a skill is its
  archetype, of an archetype ``all``, of ``all`` the natural rate mixed by the bases worn.
  alpha is fitted per (item class, level) by beta-binomial method of moments, clamped.
- Natural rate of a node: ``p_exp(m) = sum over (base, band) of share x rate(tier set, band, m)``;
  a stat without a natural-rate row cannot roll there and gets the run's floor.
- Demand. ``lift = min(p_obs / p_exp, cap)``, ``demand = p_obs x max(0, ln lift)``. ``demand_low``
  is the same formula at the 10th percentile of the Beta posterior of the share,
  ``Beta(w + alpha p_parent, W - w + alpha (1 - p_parent))``.
- Core mods. Top ``core_size`` by demand with demand > 0 and at least ``core_min_effective_obs``
  effective observations (Kish size of the items carrying the mod); provisional tiers S, A, B by
  rank among them.
- Build sizes. A node's ``accounts`` are its distinct accounts; an account's weight in a node is
  (its characters in the node) / (its characters in the run); ``effective_accounts`` is the Kish
  size of those weights. ``shown_on_own``: effective accounts >= the own-node minimum (``all``
  always). ``low_data``: archetype or skill with fewer than 50 effective accounts. The per-class
  "fewer than 10 effective items" flag is in ``NodeClassRow.low_data``.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from backend.aggregation.mathfn import (
    alpha_method_of_moments,
    beta_ppf,
    kish,
    lift_and_demand,
    smooth,
)
from backend.aggregation.params import AggParams

ALL_NODE = "all"
_DEFENCE_LABELS = {"life": "Life", "es": "Energy Shield", "hybrid": "Hybrid"}
_DAMAGE_LABELS = {
    "attack": "Attack",
    "spell": "Spell",
    "minion": "Minion",
    "dot": "Damage over time",
}


@dataclass(frozen=True)
class CharacterObs:
    character_id: str
    account: str  # account hash
    arch_node_id: str
    skill_node_id: str | None = None
    main_skill: str | None = None  # gem name, for the skill node label


@dataclass(frozen=True)
class ItemObs:
    account: str
    character_id: str
    item_class: str
    base: str
    tier_set: str
    band_min: int
    band_max: int | None
    stats: frozenset[str]  # stats with a roll inside the tier gate


@dataclass(frozen=True)
class NaturalTable:
    rates: dict[tuple[str, int, str], float]  # (tier set, band min, stat) -> rate
    floor: float

    def __post_init__(self) -> None:
        if self.floor <= 0:
            raise ValueError("the natural-rate floor must be positive (p_exp can never be 0)")

    def rate(self, tier_set: str, band_min: int, stat_id: str) -> float:
        """A missing row cannot roll there: the run's floor."""
        return self.rates.get((tier_set, band_min, stat_id), self.floor)


@dataclass
class NodeRow:
    node_id: str
    level: str
    parent_id: str | None
    label: str
    defence: str | None
    damage: str | None
    main_skill: str | None
    characters: int
    accounts: int
    effective_accounts: float
    shown_on_own: bool
    low_data: bool


@dataclass
class NodeClassRow:
    item_class: str
    node_id: str
    items: int
    accounts: int
    weight_sum: float
    effective_items: float
    alpha: float | None
    low_data: bool


@dataclass
class BaseShareRow:
    item_class: str
    node_id: str
    ilvl_band_min: int
    ilvl_band_max: int | None
    base: str
    share: float
    weight: float
    items: int


@dataclass
class ModDemandRow:
    item_class: str
    node_id: str
    stat_id: str
    items: int
    weight: float
    effective_obs: float
    p_obs_raw: float
    p_parent: float
    alpha: float
    p_obs: float
    p_exp: float
    lift: float
    lift_capped: bool
    demand: float
    demand_low: float
    core: bool = False
    core_rank: int | None = None
    demand_tier: str | None = None


@dataclass
class AggregateResult:
    nodes: list[NodeRow] = field(default_factory=list)
    node_classes: list[NodeClassRow] = field(default_factory=list)
    base_shares: list[BaseShareRow] = field(default_factory=list)
    mods: list[ModDemandRow] = field(default_factory=list)
    alphas: dict[tuple[str, str], float] = field(default_factory=dict)  # (class, level) -> alpha
    accounts_used: int = 0
    characters_used: int = 0


def arch_of(node_id: str) -> str | None:
    """``skill:life-attack-lightning-strike`` -> ``arch:life-attack``; archetypes and all: None."""
    if not node_id.startswith("skill:"):
        return None
    defence, damage = node_id[len("skill:") :].split("-", 2)[:2]
    return f"arch:{defence}-{damage}"


def level_of(node_id: str) -> str:
    if node_id == ALL_NODE:
        return "all"
    return "archetype" if node_id.startswith("arch:") else "main_skill"


def _label(node_id: str, chars: list[CharacterObs]) -> str:
    if node_id == ALL_NODE:
        return "All builds"
    if node_id.startswith("arch:"):
        defence, damage = node_id[len("arch:") :].split("-", 1)
        return f"{_DEFENCE_LABELS.get(defence, defence)} · {_DAMAGE_LABELS.get(damage, damage)}"
    names = sorted({c.main_skill for c in chars if c.main_skill and c.skill_node_id == node_id})
    return names[0] if names else node_id


@dataclass
class _Cell:
    """Items of one class in one node."""

    weights: list[float] = field(default_factory=list)
    account_weights: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    stat_weights: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    stat_account_weights: dict[str, dict[str, float]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(float))
    )
    bases: dict[tuple[str, int, int | None], list[float]] = field(default_factory=dict)
    tier_sets: dict[str, str] = field(default_factory=dict)  # base -> tier set

    @property
    def total(self) -> float:
        return sum(self.weights)


def compute_aggregates(
    chars: list[CharacterObs],
    items: list[ItemObs],
    natural: NaturalTable,
    params: AggParams,
) -> AggregateResult:
    out = AggregateResult()
    by_char = {c.character_id: c for c in chars}
    chars_per_account = Counter(c.account for c in chars)
    out.characters_used = len(chars)
    out.accounts_used = len(chars_per_account)

    # ---- node tree and build sizes
    node_chars: dict[str, list[CharacterObs]] = {ALL_NODE: list(chars)}
    for c in chars:
        node_chars.setdefault(c.arch_node_id, []).append(c)
        if c.skill_node_id:
            node_chars.setdefault(c.skill_node_id, []).append(c)
    node_ids = [ALL_NODE, *sorted(n for n in node_chars if n != ALL_NODE)]
    node_ids.sort(key=lambda n: (["all", "archetype", "main_skill"].index(level_of(n)), n))
    for node_id in node_ids:
        members = node_chars[node_id]
        per_account = Counter(c.account for c in members)
        weights = [n / chars_per_account[a] for a, n in sorted(per_account.items())]
        eff_accounts = kish(weights)
        level = level_of(node_id)
        defence = damage = None
        if level != "all":
            arch = node_id if level == "archetype" else arch_of(node_id)
            defence, damage = arch[len("arch:") :].split("-", 1)  # type: ignore[index]
        out.nodes.append(
            NodeRow(
                node_id=node_id,
                level=level,
                parent_id=None
                if level == "all"
                else (ALL_NODE if level == "archetype" else arch_of(node_id)),
                label=_label(node_id, members),
                defence=defence,
                damage=damage,
                main_skill=_label(node_id, members) if level == "main_skill" else None,
                characters=len(members),
                accounts=len(per_account),
                effective_accounts=eff_accounts,
                shown_on_own=level == "all"
                or eff_accounts >= params.min_effective_accounts_own_node,
                low_data=level != "all" and eff_accounts < params.low_data_min_effective_accounts,
            )
        )

    # ---- item weights: an account's items of a class share weight 1
    # Only items of characters in the run count (an item without a build has no node).
    per_account_class = Counter(
        (i.account, i.item_class) for i in items if i.character_id in by_char
    )
    cells: dict[tuple[str, str], _Cell] = {}
    for item in items:
        char = by_char.get(item.character_id)
        if char is None:
            continue
        weight = 1.0 / per_account_class[(item.account, item.item_class)]
        targets = [ALL_NODE, char.arch_node_id] + (
            [char.skill_node_id] if char.skill_node_id else []
        )
        for node_id in targets:
            cell = cells.setdefault((item.item_class, node_id), _Cell())
            cell.weights.append(weight)
            cell.account_weights[item.account] += weight
            for stat in item.stats:
                cell.stat_weights[stat].append(weight)
                cell.stat_account_weights[stat][item.account] += weight
            key = (item.base, item.band_min, item.band_max)
            cell.bases.setdefault(key, []).append(weight)
            cell.tier_sets[item.base] = item.tier_set

    for item_class in sorted({c for c, _ in cells}):
        _aggregate_class(item_class, node_ids, cells, natural, params, out)
    return out


def _p_exp(cell: _Cell, stat: str, natural: NaturalTable, cache: dict[str, float]) -> float:
    if stat not in cache:
        total = cell.total
        value = 0.0
        for (base, band_min, _), weights in sorted(
            cell.bases.items(), key=lambda kv: (kv[0][0], kv[0][1])
        ):
            value += (sum(weights) / total) * natural.rate(cell.tier_sets[base], band_min, stat)
        cache[stat] = value
    return cache[stat]


def _aggregate_class(
    item_class: str,
    node_ids: list[str],
    cells: dict[tuple[str, str], _Cell],
    natural: NaturalTable,
    params: AggParams,
    out: AggregateResult,
) -> None:
    class_cells = {n: cells[(item_class, n)] for n in node_ids if (item_class, n) in cells}
    universe = sorted({s for cell in class_cells.values() for s in cell.stat_weights})
    exp_cache: dict[str, dict[str, float]] = {n: {} for n in class_cells}
    estimates: dict[str, dict[str, float]] = {}  # node -> stat -> p_obs
    parents: dict[str, dict[str, float]] = {}
    alphas: dict[str, float] = {}

    for level in ("all", "archetype", "main_skill"):
        level_nodes = [n for n in class_cells if level_of(n) == level]
        for node in level_nodes:
            if level == "all":
                parents[node] = {
                    s: _p_exp(class_cells[node], s, natural, exp_cache[node]) for s in universe
                }
            elif level == "archetype":
                parents[node] = estimates[ALL_NODE]
            else:
                parents[node] = estimates[arch_of(node)]  # type: ignore[index]
        observations: list[tuple[float, float, float]] = []
        for node in level_nodes:
            cell = class_cells[node]
            total = cell.total
            n_eff = kish(cell.account_weights.values())  # account level (P2-37)
            for stat in universe:
                w = sum(cell.stat_weights.get(stat, ()))
                observations.append((n_eff, w / total, parents[node][stat]))
        alpha = alpha_method_of_moments(observations, params.alpha_low, params.alpha_high)
        if level_nodes:
            out.alphas[(item_class, level)] = alpha
        for node in level_nodes:
            cell = class_cells[node]
            total = cell.total
            estimates[node] = {
                s: smooth(sum(cell.stat_weights.get(s, ())), total, alpha, parents[node][s])
                for s in universe
            }
            alphas[node] = alpha

    for node, cell in class_cells.items():
        total = cell.total
        alpha = alphas[node]
        n_eff = kish(cell.account_weights.values())
        out.node_classes.append(
            NodeClassRow(
                item_class,
                node,
                len(cell.weights),
                len(cell.account_weights),
                total,
                n_eff,
                alpha,
                n_eff < params.low_data_min_effective_items,
            )  # fmt: skip
        )
        for (base, band_min, band_max), weights in sorted(
            cell.bases.items(), key=lambda kv: (kv[0][0], kv[0][1])
        ):
            out.base_shares.append(
                BaseShareRow(
                    item_class,
                    node,
                    band_min,
                    band_max,
                    base,
                    sum(weights) / total,
                    sum(weights),
                    len(weights),
                )
            )
        rows: list[ModDemandRow] = []
        for stat in universe:
            weights_m = cell.stat_weights.get(stat, [])
            w = sum(weights_m)
            p_parent = parents[node][stat]
            p_obs = estimates[node][stat]
            p_exp = _p_exp(cell, stat, natural, exp_cache[node])
            lift, capped, demand = lift_and_demand(p_obs, p_exp, params.lift_cap)
            if w <= 0 and demand <= 0:
                continue
            demand_low = 0.0
            if demand > 0:
                a = w + alpha * p_parent
                b = (total - w) + alpha * (1 - p_parent)
                p_low = beta_ppf(params.demand_low_quantile, a, b)
                if p_low > 0:
                    demand_low = lift_and_demand(p_low, p_exp, params.lift_cap)[2]
            rows.append(
                ModDemandRow(
                    item_class,
                    node,
                    stat,
                    len(weights_m),
                    w,
                    kish(cell.stat_account_weights[stat].values()) if weights_m else 0.0,
                    w / total,
                    p_parent,
                    alpha,
                    p_obs,
                    p_exp,
                    lift,
                    capped,
                    demand,
                    demand_low,
                )  # fmt: skip
            )
        _mark_core(rows, params)
        out.mods.extend(rows)


def _mark_core(rows: list[ModDemandRow], params: AggParams) -> None:
    """Core mods and provisional tiers: ranked by demand, ties by stat id."""
    candidates = sorted(
        (r for r in rows if r.demand > 0 and r.effective_obs >= params.core_min_effective_obs),
        key=lambda r: (-r.demand, r.stat_id),
    )[: params.core_size]
    for rank, row in enumerate(candidates, start=1):
        row.core = True
        row.core_rank = rank
        row.demand_tier = (
            "S"
            if rank <= params.tiers_s
            else ("A" if rank <= params.tiers_s + params.tiers_a else "B")
        )


__all__ = [
    "ALL_NODE",
    "AggregateResult",
    "BaseShareRow",
    "CharacterObs",
    "ItemObs",
    "ModDemandRow",
    "NaturalTable",
    "NodeClassRow",
    "NodeRow",
    "arch_of",
    "compute_aggregates",
    "level_of",
]

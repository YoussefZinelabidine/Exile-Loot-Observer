"""Monte Carlo natural roll rates.

For one tier set (the mod families that can roll on a base, with spawn weights) and one
item-level band: the probability that a random rare carries stat m at a qualifying tier.

Rules
- The pool is the natural pool only. ``backend.importers.tiers`` already drops crafted,
  essence-only, PoE Royale and zero-weight mods, and influence-exclusive mods never match a base's
  own spawn tags; the simulator takes the ladders as given.
- A rare gets n mods (n drawn from the mod-count distribution of its class). Each mod is picked
  among the families still allowed, with probability proportional to the summed spawn weight of the
  tiers available at the item level. A family can appear once, and families sharing a RePoE mod
  group exclude each other (an explicit exclusion map); prefixes and suffixes are capped by the
  class limits. The picked tier is drawn proportional to weight among the available tiers of that
  family.
- A roll "qualifies" when its tier is within the tier gate: the best
  ``max(always_top_tiers, ceil(top_fraction x ladder length))`` tiers, the ladder being the whole
  family on that base (the same gate as the observed counts and the app).
- Stat m is hit when a qualifying roll of any family listing m (hybrids add to the pure stat) is on
  the item; an item counts once per stat.
- The item level is drawn per band according to ``ilvl_rule``. Levels with the same available tiers
  are grouped, so the number of numpy passes stays small.
"""

import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from backend.scoring.score import gate_limit
from backend.simulator.params import SimParams


@dataclass(frozen=True)
class RateRow:
    tier_set: str
    ilvl_band_min: int
    ilvl_band_max: int | None
    stat_id: str
    rate: float  # raw_rate with the floor applied
    raw_rate: float  # hits / samples
    hits: int
    samples: int


def _weights_at(
    families: list[dict[str, Any]], ilvl: int, params: SimParams
) -> tuple[np.ndarray, np.ndarray]:
    """Available weight and qualifying available weight per family at an item level."""
    available = np.zeros(len(families))
    qualifying = np.zeros(len(families))
    for i, family in enumerate(families):
        tiers = family["tiers"]
        limit = gate_limit(len(tiers), params.top_fraction, params.always_top_tiers)
        for tier in tiers:
            if tier["required_level"] <= ilvl:
                weight = tier.get("spawn_weight") or 0
                available[i] += weight
                if tier["tier"] <= limit:
                    qualifying[i] += weight
    return available, qualifying


def _band_levels(band: tuple[int, int | None], params: SimParams) -> list[int]:
    low = band[0]
    high = params.max_ilvl if band[1] is None else band[1]
    if params.ilvl_rule == "min":
        return [low]
    if params.ilvl_rule == "max":
        return [high]
    return list(range(low, high + 1))


def _segments(
    families: list[dict[str, Any]], levels: list[int], params: SimParams
) -> list[tuple[int, np.ndarray, np.ndarray, int]]:
    """Group levels with identical available tiers: ``(level, available, qualifying, count)``."""
    groups: dict[tuple, list] = {}
    for level in levels:
        available, qualifying = _weights_at(families, level, params)
        key = (tuple(available), tuple(qualifying))
        if key in groups:
            groups[key][3] += 1
        else:
            groups[key] = [level, available, qualifying, 1]
    return [tuple(g) for g in groups.values()]  # type: ignore[misc]


def _allocate(total: int, counts: list[int]) -> list[int]:
    """Split ``total`` samples across segments in proportion to their level counts."""
    weight = sum(counts)
    shares = [total * c / weight for c in counts]
    out = [int(s) for s in shares]
    order = sorted(range(len(counts)), key=lambda i: -(shares[i] - out[i]))
    for i in order[: total - sum(out)]:
        out[i] += 1
    return out


def _simulate_segment(
    rng: np.random.Generator,
    n_samples: int,
    available: np.ndarray,
    qualifying: np.ndarray,
    is_prefix: np.ndarray,
    family_stats: np.ndarray,
    excludes: np.ndarray,
    max_prefixes: int,
    max_suffixes: int,
    mod_counts: dict[int, float],
    chunk: int,
) -> np.ndarray:
    """Hit count per stat over ``n_samples`` random rares at one item level."""
    n_fam, n_stat = family_stats.shape
    hits = np.zeros(n_stat, dtype=np.int64)
    counts = np.array(sorted(mod_counts))
    probs = np.array([mod_counts[c] for c in counts])
    with np.errstate(divide="ignore", invalid="ignore"):
        qual_prob = np.where(available > 0, qualifying / available, 0.0)
    done = 0
    while done < n_samples:
        size = min(chunk, n_samples - done)
        done += size
        n_mods = rng.choice(counts, size=size, p=probs)
        taken = np.zeros((size, n_fam), dtype=bool)
        prefixes = np.zeros(size, dtype=np.int64)
        suffixes = np.zeros(size, dtype=np.int64)
        has = np.zeros((size, n_stat), dtype=bool)
        for step in range(int(counts.max())):
            active = n_mods > step
            if not active.any():
                break
            room = np.where(is_prefix[None, :], (prefixes < max_prefixes)[:, None],
                            (suffixes < max_suffixes)[:, None])  # fmt: skip
            weights = available[None, :] * (~taken & room & active[:, None])
            cum = np.cumsum(weights, axis=1)
            total = cum[:, -1]
            can = total > 0
            if not can.any():
                break
            u = rng.random(size) * total
            pick = np.minimum((cum <= u[:, None]).sum(axis=1), n_fam - 1)
            rows = np.nonzero(can)[0]
            picked = pick[rows]
            taken[rows] |= excludes[picked]  # the family and every family sharing a mod group
            is_pre = is_prefix[picked]
            prefixes[rows[is_pre]] += 1
            suffixes[rows[~is_pre]] += 1
            qualified = rng.random(rows.size) < qual_prob[picked]
            has[rows[qualified]] |= family_stats[picked[qualified]]
        hits += has.sum(axis=0)
    return hits


def simulate_tier_set(
    tier_set_id: str,
    families: dict[str, dict[str, Any]],
    item_class: str,
    max_prefixes: int,
    max_suffixes: int,
    params: SimParams,
    exclusions: Mapping[str, Iterable[str]],
) -> list[RateRow]:
    """Rates of every stat of the tier set for every item-level band.

    ``exclusions`` maps a family key to the family keys that share a mod group with it (they can
    never be on the same item). It is required: pass ``{}`` to say there are none.
    """
    params.validate()
    keys = sorted(families)
    fams = [families[k] for k in keys]
    if not fams:
        return []
    family_index = {k: i for i, k in enumerate(keys)}
    excludes = np.eye(len(keys), dtype=bool)  # a family is never picked twice
    for key, others in exclusions.items():
        for other in others:
            if key not in family_index or other not in family_index:
                raise ValueError(f"exclusion names an unknown family: {key!r} / {other!r}")
            excludes[family_index[key], family_index[other]] = True
            excludes[family_index[other], family_index[key]] = True
    stat_ids = sorted({s for f in fams for s in f["stat_ids"]})
    stat_index = {s: i for i, s in enumerate(stat_ids)}
    family_stats = np.zeros((len(fams), len(stat_ids)), dtype=bool)
    for i, fam in enumerate(fams):
        for sid in fam["stat_ids"]:
            family_stats[i, stat_index[sid]] = True
    is_prefix = np.array([f["affix"] == "prefix" for f in fams])
    mod_counts = params.mod_counts_for(item_class)

    rows: list[RateRow] = []
    for band in params.bands:
        levels = _band_levels(band, params)
        segments = _segments(fams, levels, params)
        shares = _allocate(params.samples, [seg[3] for seg in segments])
        hits = np.zeros(len(stat_ids), dtype=np.int64)
        for (level, available, qualifying, _), n in zip(segments, shares, strict=True):
            if n == 0:
                continue
            # Seeded by the cell, not by iteration order: results do not depend on what else ran.
            seed = np.random.SeedSequence(
                [params.seed, zlib.crc32(tier_set_id.encode()), band[0], level]
            )
            hits += _simulate_segment(
                np.random.default_rng(seed), n, available, qualifying, is_prefix, family_stats,
                excludes, max_prefixes, max_suffixes, mod_counts, params.chunk,
            )  # fmt: skip
        for sid in stat_ids:
            h = int(hits[stat_index[sid]])
            raw = h / params.samples
            rows.append(
                RateRow(tier_set_id, band[0], band[1], sid, max(raw, params.floor), raw, h,
                        params.samples)
            )  # fmt: skip
    return rows


def simulate_patch(
    tier_sets: dict[str, dict[str, dict[str, Any]]],
    item_classes: dict[str, dict[str, Any]],
    params: SimParams,
    exclusions: Mapping[str, Mapping[str, Iterable[str]]],
) -> list[RateRow]:
    """All tier sets of a patch. ``tier_sets`` and ``item_classes`` are in patch-file shape.

    A tier-set id is ``<item_class>|<tags>``; classes missing from ``item_classes`` are skipped.
    ``exclusions[tier_set_id]`` is the mod-group exclusion map of that tier set (see
    ``simulate_tier_set``). Patch-shaped tier sets carry no mod groups, so the map must be given
    for every tier set, explicitly (``{}`` for none); a missing entry is an error.
    """
    rows: list[RateRow] = []
    for tier_set_id in sorted(tier_sets):
        item_class = tier_set_id.split("|", 1)[0]
        info = item_classes.get(item_class)
        if info is None:
            continue
        if tier_set_id not in exclusions:
            raise ValueError(f"no mod-group exclusion map for tier set {tier_set_id!r}")
        rows.extend(
            simulate_tier_set(
                tier_set_id,
                tier_sets[tier_set_id],
                item_class,
                info["max_prefixes"],
                info["max_suffixes"],
                params,
                exclusions[tier_set_id],
            )  # fmt: skip
        )
    return rows

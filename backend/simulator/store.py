"""Tier sets from RePoE data, and writing natural rates to the database."""

from collections.abc import Iterable
from typing import Any

from sqlalchemy.orm import Session

from backend.common.models import NaturalRate, NaturalRateRun
from backend.importers.tiers import build_tier_set, tier_set_id
from backend.simulator.params import SIMULATOR_VERSION, SimParams
from backend.simulator.simulate import RateRow


def tier_sets_from_repoe(
    mods: dict[str, Any], base_items: dict[str, Any], item_classes: Iterable[str]
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, dict[str, list[str]]]]:
    """Tier sets and their mod-group exclusion maps, built with the importers' ladder code.

    One tier set per distinct (item class, spawn tags); bases with the same tags share it, so it is
    built once, from its first base. Ladders and the tier gate stay keyed by mod type (family).
    The exclusion map ``{family: [families sharing a mod group]}`` comes from ``mods.json``
    ``groups``: two types in one group can never be on the same item (P2-29).
    """
    wanted = set(item_classes)
    sets: dict[str, dict[str, dict[str, Any]]] = {}
    exclusions: dict[str, dict[str, list[str]]] = {}
    for base in base_items.values():
        if base.get("release_state") != "released" or base["item_class"] not in wanted:
            continue
        key = tier_set_id(base)
        if key in sets:
            continue
        families = build_tier_set(mods, base)
        sets[key] = families
        exclusions[key] = _exclusions(mods, families)
    return sets, exclusions


def _exclusions(mods: dict[str, Any], families: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    by_group: dict[str, set[str]] = {}
    for family_key, family in families.items():
        for tier in family["tiers"]:
            mod = mods[tier["mod_id"]]
            if "groups" not in mod:
                raise ValueError(f"mod {tier['mod_id']!r} has no 'groups' in mods.json")
            for group in mod["groups"]:
                by_group.setdefault(group, set()).add(family_key)
    out: dict[str, set[str]] = {}
    for members in by_group.values():
        for family_key in members:
            out.setdefault(family_key, set()).update(members - {family_key})
    return {k: sorted(v) for k, v in sorted(out.items()) if v}


def write_natural_rates(
    session: Session,
    patch: str,
    params: SimParams,
    rows: list[RateRow],
    repoe_version: str | None = None,
) -> NaturalRateRun:
    """Store one run and its rates. The caller owns the transaction."""
    run = NaturalRateRun(
        patch=patch,
        seed=params.seed,
        samples=params.samples,
        floor=params.floor,
        tier_gate={
            "top_fraction": params.top_fraction,
            "always_top_tiers": params.always_top_tiers,
        },
        mod_count_probs={
            "gear": {str(k): v for k, v in params.gear_mod_counts.items()},
            "jewel": {str(k): v for k, v in params.jewel_mod_counts.items()},
            "jewel_classes": sorted(params.jewel_classes),
        },
        ilvl_bands=[list(b) for b in params.bands],
        params=params.run_params(),
        simulator_version=SIMULATOR_VERSION,
        repoe_version=repoe_version,
    )
    session.add(run)
    session.flush()
    session.add_all(
        NaturalRate(
            run_id=run.id,
            tier_set=r.tier_set,
            ilvl_band_min=r.ilvl_band_min,
            ilvl_band_max=r.ilvl_band_max,
            stat_id=r.stat_id,
            rate=r.rate,
            raw_rate=r.raw_rate,
            hits=r.hits,
            samples=r.samples,
        )
        for r in rows
    )
    session.flush()
    return run

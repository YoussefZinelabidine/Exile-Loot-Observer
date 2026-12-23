"""Natural roll simulator tests: analytic checks on tiny synthetic pools, determinism, gating."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from backend.common.models import NaturalRate
from backend.simulator import (
    SimParams,
    gate_limit,
    samples_for_abs_error,
    simulate_patch,
    simulate_tier_set,
    tier_sets_from_repoe,
    write_natural_rates,
)
from backend.simulator.params import SIMULATOR_VERSION

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "importers" / "repoe"
PATCH = json.loads(
    (Path(__file__).resolve().parents[2] / "shared" / "fixtures" / "snapshot" / "patch.json")
    .read_text(encoding="utf-8")
)  # fmt: skip

SAMPLES = 200_000
TOL = 0.006  # about 5 sigma at p = 0.5 for 200k samples


def tier(n: int, level: int, weight: int, *stats: str) -> dict:
    return {
        "tier": n,
        "mod_id": f"M{n}",
        "required_level": level,
        "spawn_weight": weight,
        "stats": [{"id": s, "min": 1, "max": 2} for s in stats],
    }


def family(affix: str, stats: list[str], tiers: list[dict]) -> dict:
    return {"affix": affix, "stat_ids": stats, "tiers": tiers}


def params(**over) -> SimParams:
    base = {
        "samples": SAMPLES,
        "top_fraction": 0.5,
        "always_top_tiers": 1,
        "bands": ((60, 60),),
        "gear_mod_counts": {1: 1.0},
        "floor": 1e-4,
    }
    base.update(over)
    return SimParams(**base)


def sim(tier_set_id, families, item_class, max_prefixes, max_suffixes, p, exclusions=None):
    """``simulate_tier_set`` with no mod-group exclusions unless given (it is required there)."""
    return simulate_tier_set(
        tier_set_id, families, item_class, max_prefixes, max_suffixes, p, exclusions or {}
    )


def rates(rows) -> dict[str, float]:
    return {r.stat_id: r.rate for r in rows}


def raw(rows) -> dict[str, float]:
    return {r.stat_id: r.raw_rate for r in rows}


# A: prefix, T1 (level 50, weight 100) and T2 (level 1, weight 300); B: suffix, one tier.
POOL = {
    "prefix:A": family("prefix", ["a"], [tier(1, 50, 100, "a"), tier(2, 1, 300, "a")]),
    "suffix:B": family("suffix", ["b"], [tier(1, 1, 200, "b")]),
}


def test_sample_size_for_a_tenth_of_a_percent():
    assert samples_for_abs_error(0.001) == 960_400
    assert SimParams().samples == 960_400


def test_gate_limit():
    assert gate_limit(8, 0.4, 2) == 4
    assert gate_limit(3, 0.4, 2) == 2
    assert gate_limit(5, 0.4, 2) == 2
    assert gate_limit(2, 0.5, 1) == 1


def test_analytic_single_pick():
    # One mod: P(A) = 400/600; it is T1 with 100/400 -> 1/6. P(B) = 200/600.
    got = raw(sim("Ring|x", POOL, "Ring", 1, 1, params()))
    assert got["a"] == pytest.approx(1 / 6, abs=TOL)
    assert got["b"] == pytest.approx(1 / 3, abs=TOL)


def test_item_level_gating_removes_unavailable_tiers():
    # At item level 10 tier 1 of A (level 50) cannot roll: A never qualifies, B is 200/500.
    rows = sim("Ring|x", POOL, "Ring", 1, 1, params(bands=((10, 10),)))
    assert raw(rows)["a"] == 0.0
    assert raw(rows)["b"] == pytest.approx(0.4, abs=TOL)


def test_floor_is_applied_and_raw_rate_kept():
    rows = sim("Ring|x", POOL, "Ring", 1, 1, params(bands=((10, 10),), floor=0.01))
    a = next(r for r in rows if r.stat_id == "a")
    assert (a.raw_rate, a.rate, a.hits, a.samples) == (0.0, 0.01, 0, SAMPLES)
    default = sim("Ring|x", POOL, "Ring", 1, 1, params(bands=((10, 10),)))
    assert rates(default)["a"] == 1e-4


def test_two_mods_with_one_prefix_and_one_suffix_slot_roll_both_families():
    got = raw(sim("Ring|x", POOL, "Ring", 1, 1, params(gear_mod_counts={2: 1.0})))
    assert got["b"] == 1.0  # both slots always filled, B is its only tier
    assert got["a"] == pytest.approx(0.25, abs=TOL)  # A always picked; T1 is 100/400


def test_a_mod_group_can_only_appear_once():
    # One family, many mod slots: still one mod, so the rate is the single-pick chance (1/2),
    # not 1 - (1/2)^n.
    pool = {"prefix:A": family("prefix", ["a"], [tier(1, 1, 1, "a"), tier(2, 1, 1, "a")])}
    got = raw(sim("Ring|x", pool, "Ring", 3, 3, params(gear_mod_counts={4: 1.0})))
    assert got["a"] == pytest.approx(0.5, abs=TOL)


def test_affix_slot_limits():
    # Two prefix families, one slot: exactly one of them is on the item.
    pool = {
        "prefix:A": family("prefix", ["a"], [tier(1, 1, 1, "a")]),
        "prefix:C": family("prefix", ["c"], [tier(1, 1, 3, "c")]),
    }
    got = raw(sim("Ring|x", pool, "Ring", 1, 1, params(gear_mod_counts={2: 1.0})))
    assert got["a"] == pytest.approx(0.25, abs=TOL)
    assert got["c"] == pytest.approx(0.75, abs=TOL)
    assert got["a"] + got["c"] == pytest.approx(1.0, abs=1e-9)


def test_a_hybrid_and_a_pure_family_count_the_stat_once():
    pool = {
        "prefix:H": family(
            "prefix", ["x", "y"], [tier(1, 1, 1, "x", "y"), tier(2, 1, 1, "x", "y")]
        ),
        "suffix:P": family("suffix", ["x"], [tier(1, 1, 1, "x"), tier(2, 1, 1, "x")]),
    }
    got = raw(sim("Ring|x", pool, "Ring", 1, 1, params(gear_mod_counts={2: 1.0})))
    assert got["x"] == pytest.approx(0.75, abs=TOL)  # 1 - (1/2)(1/2), never above 1
    assert got["y"] == pytest.approx(0.5, abs=TOL)


def test_ilvl_rules_inside_a_band():
    band = ((10, 60),)  # level 50 switches A's tier 1 on: 40 levels without, 11 with
    uniform = raw(sim("Ring|x", POOL, "Ring", 1, 1, params(bands=band)))
    assert uniform["a"] == pytest.approx(11 / 51 * (1 / 6), abs=TOL)
    assert uniform["b"] == pytest.approx(40 / 51 * 0.4 + 11 / 51 / 3, abs=TOL)
    low = raw(sim("Ring|x", POOL, "Ring", 1, 1, params(bands=band, ilvl_rule="min")))
    high = raw(sim("Ring|x", POOL, "Ring", 1, 1, params(bands=band, ilvl_rule="max")))
    assert low["a"] == 0.0 and high["a"] == pytest.approx(1 / 6, abs=TOL)


def test_open_ended_band_uses_max_ilvl():
    rows = sim("Ring|x", POOL, "Ring", 1, 1, params(bands=((86, None),), ilvl_rule="uniform"))
    assert {r.ilvl_band_max for r in rows} == {None}
    assert raw(rows)["a"] == pytest.approx(1 / 6, abs=TOL)


def test_mod_count_distributions_by_class():
    six = {
        f"{aff}:F{i}": family(aff, [f"s{i}{aff[0]}"], [tier(1, 1, 1, f"s{i}{aff[0]}")])
        for aff in ("prefix", "suffix")
        for i in range(3)
    }
    p = params(gear_mod_counts={4: 7 / 12, 5: 4 / 12, 6: 1 / 12})
    # Equal weights, six families, three slots each: every family is on the item with n / 6.
    gear = raw(sim("Ring|x", six, "Ring", 3, 3, p))
    assert all(v == pytest.approx(0.75, abs=TOL) for v in gear.values())  # E[n] = 4.5
    four = {k: v for k, v in six.items() if k.endswith(("F0", "F1"))}
    jewel = raw(sim("Jewel|x", four, "Jewel", 2, 2, p))
    assert all(v == pytest.approx(0.875, abs=TOL) for v in jewel.values())  # n = 3 or 4 of 4


def test_deterministic_for_a_seed_and_independent_of_order():
    small = replace(params(), samples=5000, bands=((1, 67), (86, None)))
    one = sim("Ring|x", POOL, "Ring", 1, 1, small)
    two = sim("Ring|x", POOL, "Ring", 1, 1, small)
    assert one == two
    other = sim("Ring|x", POOL, "Ring", 1, 1, replace(small, seed=1))
    assert one != other
    classes = {"Ring": {"max_prefixes": 1, "max_suffixes": 1}}
    none = {"Ring|x": {}, "Ring|y": {}}
    forward = simulate_patch({"Ring|x": POOL, "Ring|y": POOL}, classes, small, none)
    backward = simulate_patch({"Ring|y": POOL, "Ring|x": POOL}, classes, small, none)
    assert forward == backward
    # class not in the patch: skipped
    assert simulate_patch({"Belt|x": POOL}, classes, small, {"Belt|x": {}}) == []
    with pytest.raises(ValueError, match="exclusion"):  # no silent "no groups"
        simulate_patch({"Ring|x": POOL}, classes, small, {})


def test_invalid_parameters_are_refused():
    for bad in (
        {"floor": 1.0},
        {"samples": 0},
        {"ilvl_rule": "median"},
        {"gear_mod_counts": {4: 0.5}},
    ):
        with pytest.raises(ValueError):
            sim("Ring|x", POOL, "Ring", 1, 1, params(**bad))


def test_small_chunks_still_give_valid_counts():
    # The chunk size is a memory setting; draws differ per chunk, so only the bounds are exact.
    rows = sim("Ring|x", POOL, "Ring", 1, 1, replace(params(samples=3000), chunk=7))
    assert all(0 <= r.raw_rate <= 1 and r.hits <= r.samples == 3000 for r in rows)


# ---------------------------------------------------------------- real ladder code


def test_tier_sets_from_repoe_match_the_fixture_patch_and_simulate():
    mods = json.loads((FIXTURES / "mods.json").read_text(encoding="utf-8"))
    bases = json.loads((FIXTURES / "base_items.json").read_text(encoding="utf-8"))
    sets, exclusions = tier_sets_from_repoe(mods, bases, ["Ring"])
    assert set(sets) == {"Ring|default+ring"}
    assert exclusions == {"Ring|default+ring": {}}  # one type per group in the fixture
    assert set(sets["Ring|default+ring"]) == {
        "prefix:IncreasedLife",
        "suffix:IncreasedAccuracy",
        "suffix:ChaosResistance",
    }
    small = SimParams(samples=20_000, bands=((1, 10), (86, None)), top_fraction=0.4)
    classes = {"Ring": {"max_prefixes": 3, "max_suffixes": 3}}
    rows = simulate_patch(sets, classes, small, exclusions)
    life = {r.ilvl_band_min: r for r in rows if r.stat_id == "base_maximum_life"}
    assert life[1].raw_rate == 0.0 and life[1].rate == small.floor  # no qualifying tier at 1-10
    assert life[86].raw_rate > 0.3  # 3 families, 4+ mods: usually on the item at high level


def test_simulate_the_fixture_patch_tier_sets():
    small = SimParams(samples=2000, bands=((84, 85),))
    none = {k: {} for k in PATCH["tier_sets"]}  # patch-shaped sets carry no mod groups
    rows = simulate_patch(PATCH["tier_sets"], PATCH["item_classes"], small, none)
    expected = sum(
        len({s for f in fams.values() for s in f["stat_ids"]})
        for fams in PATCH["tier_sets"].values()
    )
    assert len(rows) == expected
    assert all(small.floor <= r.rate <= 1 for r in rows)


# ---------------------------------------------------------------- database


@pytest.mark.db
def test_write_natural_rates(test_engine: Engine):
    small = replace(params(), samples=2000, bands=((1, 67), (86, None)))
    rows = sim("Ring|x", POOL, "Ring", 1, 1, small)
    with Session(test_engine) as s:
        try:
            run = write_natural_rates(s, "3.30.0.4.3", small, rows, repoe_version="3.30.0.4.3")
            stored = s.scalars(select(NaturalRate).where(NaturalRate.run_id == run.id)).all()
            assert len(stored) == len(rows) == 4
            assert run.samples == 2000 and run.seed == small.seed
            assert run.tier_gate == {"top_fraction": 0.5, "always_top_tiers": 1}
            assert run.ilvl_bands == [[1, 67], [86, None]]
            assert run.params == {"ilvl_rule": "uniform", "max_ilvl": 86, "chunk": 20000}
            assert run.simulator_version == SIMULATOR_VERSION and run.repoe_version == "3.30.0.4.3"
            open_band = [r for r in stored if r.ilvl_band_min == 86]
            assert {r.ilvl_band_max for r in open_band} == {None}
        finally:
            s.rollback()


# ---------------------------------------------------------------- mod groups (P2-29)


def test_families_sharing_a_mod_group_exclude_each_other():
    pool = {
        "prefix:A": family("prefix", ["a"], [tier(1, 1, 1, "a")]),
        "prefix:B": family("prefix", ["b"], [tier(1, 1, 1, "b")]),
        "suffix:C": family("suffix", ["c"], [tier(1, 1, 1, "c")]),
    }
    p = params(gear_mod_counts={2: 1.0})
    free = raw(sim("Ring|x", pool, "Ring", 3, 3, p))
    assert free["a"] == pytest.approx(2 / 3, abs=TOL)  # any two of three families
    shared = raw(sim("Ring|x", pool, "Ring", 3, 3, p, {"prefix:A": ["prefix:B"]}))
    assert shared["c"] == 1.0  # A and B can never both be picked, so C is always the second mod
    assert shared["a"] + shared["b"] == pytest.approx(1.0, abs=1e-9)  # exactly one of the two
    assert shared["a"] == pytest.approx(0.5, abs=TOL)


def test_unknown_family_in_an_exclusion_is_refused():
    with pytest.raises(ValueError, match="unknown family"):
        sim("Ring|x", POOL, "Ring", 1, 1, params(), {"prefix:A": ["prefix:Nope"]})


def test_tier_sets_from_repoe_builds_the_exclusion_map_from_mod_groups():
    def mod(mod_id, mod_type, groups):
        return {
            "domain": "item", "generation_type": "prefix", "type": mod_type, "name": mod_id,
            "required_level": 1, "spawn_weights": [{"tag": "ring", "weight": 100}],
            "stats": [{"id": f"s_{mod_type}", "min": 1, "max": 2}], "groups": groups,
        }  # fmt: skip

    mods = {
        "A1": mod("A1", "TypeA", ["Shared"]),
        "B1": mod("B1", "TypeB", ["Shared", "Own"]),
        "C1": mod("C1", "TypeC", ["Other"]),
    }
    bases = {
        "b": {
            "name": "Test Ring",
            "item_class": "Ring",
            "tags": ["ring"],
            "domain": "item",
            "release_state": "released",
            "drop_level": 1,
            "implicits": [],
        }  # fmt: skip
    }
    sets, exclusions = tier_sets_from_repoe(mods, bases, ["Ring"])
    tid = next(iter(sets))
    assert exclusions[tid] == {"prefix:TypeA": ["prefix:TypeB"], "prefix:TypeB": ["prefix:TypeA"]}
    del mods["C1"]["groups"]
    with pytest.raises(ValueError, match="groups"):
        tier_sets_from_repoe(mods, bases, ["Ring"])
    # ladders and the gate stay keyed by type, so the three types are three families
    assert set(sets[tid]) == {"prefix:TypeA", "prefix:TypeB", "prefix:TypeC"}


def test_open_band_default_max_ilvl_is_86():
    assert SimParams().max_ilvl == 86

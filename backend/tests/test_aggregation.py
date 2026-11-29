"""Aggregation tests: hand-computable populations for every formula, then a database run."""

import gzip
import json
import math
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from backend.aggregation import (
    AggParams,
    AggregationError,
    CharacterObs,
    ItemObs,
    NaturalTable,
    compute_aggregates,
    run_aggregation,
)
from backend.aggregation.compute import arch_of, level_of
from backend.aggregation.inputs import band_for
from backend.aggregation.mathfn import (
    alpha_method_of_moments,
    beta_cdf,
    beta_ppf,
    kish,
    lift_and_demand,
    smooth,
)
from backend.common.models import (
    AggBaseShare,
    AggBuildNode,
    AggModDemand,
    AggNodeClass,
    AggRun,
    Character,
    CharacterBuild,
    League,
    NaturalRate,
    NaturalRateRun,
    RawGear,
    hash_account_name,
)

REPO = Path(__file__).resolve().parents[2]
PATCH = json.loads(
    (REPO / "shared" / "fixtures" / "snapshot" / "patch.json").read_text(encoding="utf-8")
)
ARCH = "arch:life-attack"
SKILL = "skill:life-attack-lightning-strike"
TS = "Ring|default+ring"
FLOOR = 0.001


def natural(**rates: float) -> NaturalTable:
    return NaturalTable({(TS, 86, stat): rate for stat, rate in rates.items()}, FLOOR)


def char(cid: str, account: str, arch: str = ARCH, skill: str | None = None) -> CharacterObs:
    return CharacterObs(cid, account, arch, skill, "Lightning Strike" if skill else None)


def ring(
    cid: str, account: str, *stats: str, base: str = "Diamond Ring", band: int = 86
) -> ItemObs:
    return ItemObs(
        account, cid, "Ring", base, TS, band, None if band == 86 else band + 1, frozenset(stats)
    )


def row(result, node: str, stat: str, item_class: str = "Ring"):
    return next(
        r for r in result.mods if (r.item_class, r.node_id, r.stat_id) == (item_class, node, stat)
    )


def cell(result, node: str, item_class: str = "Ring"):
    return next(r for r in result.node_classes if (r.item_class, r.node_id) == (item_class, node))


# ---------------------------------------------------------------- the formulas


def test_kish_and_smoothing():
    assert kish([1, 1, 1, 1]) == 4
    assert kish([1, 0.5, 0.5]) == pytest.approx(4 / 1.5)
    assert kish([]) == 0
    assert smooth(1, 2, 5 / 3, 0.2) == pytest.approx(4 / 11)  # (1 + 1/3) / (2 + 5/3)
    assert smooth(0, 1000, 50, 0.3) == pytest.approx(15 / 1050)


def test_alpha_by_method_of_moments_hand_computed():
    # n = 100, p_hat 0.3 vs parent 0.2: A = 1, C = 0.16, D = 16 -> alpha = 15 / 0.84
    assert alpha_method_of_moments([(100, 0.3, 0.2)]) == pytest.approx(15 / 0.84)
    # tighter than binomial noise (A = 0.1 <= C): the parent is trusted, alpha = 200
    assert alpha_method_of_moments([(10, 0.3, 0.2)]) == 200
    # a huge gap (A >= D): the parent says nothing, alpha = 1
    assert alpha_method_of_moments([(10, 0.5, 0.2)]) == 1
    assert alpha_method_of_moments([(100, 0.9, 0.2)], low=3, high=50) == 3
    assert alpha_method_of_moments([]) == 200  # nothing to fit: clamp high
    # clamped from above when the formula gives more than the limit
    assert alpha_method_of_moments([(1000, 0.2002, 0.2)]) == 200


def test_lift_cap_and_demand():
    lift, capped, demand = lift_and_demand(0.4, 0.2, 20)
    assert (lift, capped) == (pytest.approx(2.0), False)
    assert demand == pytest.approx(0.4 * math.log(2))
    lift, capped, demand = lift_and_demand(0.5, 0.01, 20)  # ratio 50: capped at 20
    assert (lift, capped) == (20, True) and demand == pytest.approx(0.5 * math.log(20))
    assert lift_and_demand(0.1, 0.2, 20)[2] == 0  # worse than chance: never negative


def test_beta_distribution_helpers():
    assert beta_cdf(0.3, 1, 1) == pytest.approx(0.3)
    assert beta_cdf(0.5, 2, 1) == pytest.approx(0.25)  # x^2
    assert beta_cdf(0.5, 1, 2) == pytest.approx(0.75)  # 1 - (1 - x)^2
    assert beta_ppf(0.25, 2, 1) == pytest.approx(0.5, abs=1e-9)
    assert beta_ppf(0.1, 1, 1) == pytest.approx(0.1, abs=1e-9)
    assert beta_cdf(beta_ppf(0.1, 7.5, 40.2), 7.5, 40.2) == pytest.approx(0.1, abs=1e-9)


def test_band_lookup_and_node_ids():
    bands = [[1, 67], [68, 74], [86, None]]
    assert band_for(1, bands) == (1, 67) and band_for(74, bands) == (68, 74)
    assert band_for(100, bands) == (86, None) and band_for(80, bands) is None
    assert arch_of(SKILL) == ARCH and arch_of(ARCH) is None
    assert [level_of(n) for n in ("all", ARCH, SKILL)] == ["all", "archetype", "main_skill"]


# ---------------------------------------------------------------- a hand-computable population


def tiny_population():
    """Account A has five rings, all with life; account B has one ring without life."""
    chars = [char("a1", "A"), char("b1", "B")]
    items = [ring("a1", "A", "life") for _ in range(5)] + [ring("b1", "B")]
    return chars, items


def test_one_account_with_five_rings_counts_once():
    chars, items = tiny_population()
    result = compute_aggregates(chars, items, natural(life=0.2), AggParams())
    c = cell(result, "all")
    assert c.items == 6 and c.accounts == 2
    assert c.weight_sum == pytest.approx(2.0)  # 5 x 1/5 + 1 x 1, not 6
    assert c.effective_items == 2.0  # account level (P2-37): two accounts of weight 1 each
    life = row(result, "all", "life")
    assert life.weight == pytest.approx(1.0) and life.items == 5
    assert life.p_obs_raw == pytest.approx(0.5)
    assert life.effective_obs == pytest.approx(1.0)  # one account carries it: one observation


def test_smoothing_toward_natural_rate_at_the_top_and_archetype_below():
    chars, items = tiny_population()
    result = compute_aggregates(chars, items, natural(life=0.2), AggParams())
    # level all: n = 2 accounts, p_hat 0.5, parent p_exp 0.2: A = 2 x 0.09 = 0.18, C = 0.16,
    # D = 0.32 -> alpha = (0.32 - 0.18) / (0.18 - 0.16) = 7
    assert result.alphas[("Ring", "all")] == pytest.approx(7)
    life = row(result, "all", "life")
    assert life.p_parent == pytest.approx(0.2) and life.p_exp == pytest.approx(0.2)
    assert life.p_obs == pytest.approx(4 / 15)  # (1 + 7 x 0.2) / (2 + 7)
    assert life.lift == pytest.approx((4 / 15) / 0.2) and not life.lift_capped
    assert life.demand == pytest.approx((4 / 15) * math.log((4 / 15) / 0.2))
    # archetype pulls toward all: data tighter than binomial around 4/15 -> alpha 200
    assert result.alphas[("Ring", "archetype")] == 200
    arch = row(result, ARCH, "life")
    assert arch.p_parent == pytest.approx(4 / 15)
    assert arch.p_obs == pytest.approx((1 + 200 * 4 / 15) / (2 + 200))
    assert arch.p_exp == pytest.approx(0.2)


def test_demand_low_is_the_demand_formula_at_the_beta_posterior_tenth_percentile():
    params = AggParams(alpha_low=10, alpha_high=10)
    chars = [char(f"c{i}", f"acc{i}") for i in range(40)]
    items = [ring(f"c{i}", f"acc{i}", "life") for i in range(40)]
    life = row(compute_aggregates(chars, items, natural(life=0.2), params), "all", "life")
    a, b = 40 + 10 * 0.2, 0 + 10 * 0.8  # Beta(w + alpha p0, W - w + alpha (1 - p0))
    p_low = beta_ppf(0.1, a, b)
    assert beta_cdf(p_low, a, b) == pytest.approx(0.1, abs=1e-9)
    assert life.demand_low == pytest.approx(p_low * math.log(p_low / 0.2))
    assert 0 < life.demand_low < life.demand  # cautious: below the demand from the mean
    # one account: the lower bound is below chance (p_low < p_exp), so the cautious demand is 0
    tiny = compute_aggregates(*tiny_population(), natural(life=0.2), AggParams())
    assert row(tiny, "all", "life").demand > 0 and row(tiny, "all", "life").demand_low == 0


def test_tiny_samples_stay_near_the_parent_and_large_samples_follow_the_data():
    def population(accounts: int):
        chars = [char(f"c{i}", f"acc{i}") for i in range(accounts)]
        items = [ring(f"c{i}", f"acc{i}", "life") for i in range(accounts)]  # everybody has life
        return chars, items

    params = AggParams(alpha_low=20, alpha_high=20)  # fix alpha so only the sample size varies
    tiny = compute_aggregates(*population(1), natural(life=0.2), params)
    large = compute_aggregates(*population(2000), natural(life=0.2), params)
    p_tiny, p_large = row(tiny, "all", "life").p_obs, row(large, "all", "life").p_obs
    assert p_tiny == pytest.approx((1 + 20 * 0.2) / 21) and p_tiny < 0.3  # pulled toward 0.2
    assert p_large == pytest.approx((2000 + 4) / 2020) and p_large > 0.99  # data wins


def test_lift_is_capped_at_20_and_a_missing_natural_row_uses_the_floor():
    chars = [char(f"c{i}", f"acc{i}") for i in range(40)]
    items = [ring(f"c{i}", f"acc{i}", "rare_stat") for i in range(40)]  # no natural row at all
    params = AggParams(alpha_low=1, alpha_high=1)
    result = compute_aggregates(chars, items, natural(), params)
    r = row(result, "all", "rare_stat")
    assert r.p_exp == pytest.approx(FLOOR)
    assert r.lift == 20 and r.lift_capped
    assert r.demand == pytest.approx(r.p_obs * math.log(20))


def test_p_exp_is_mixed_per_base_and_band():
    chars = [char("c1", "A"), char("c2", "B"), char("c3", "C"), char("c4", "D")]
    items = [
        ring("c1", "A", "life", base="Diamond Ring", band=86),
        ring("c2", "B", "life", base="Diamond Ring", band=86),
        ring("c3", "C", "life", base="Gold Ring", band=68),
        ring("c4", "D", base="Gold Ring", band=68),
    ]
    table = NaturalTable({(TS, 86, "life"): 0.2, (TS, 68, "life"): 0.4}, FLOOR)
    result = compute_aggregates(chars, items, table, AggParams())
    shares = {(r.base, r.ilvl_band_min): r for r in result.base_shares if r.node_id == "all"}
    assert shares[("Diamond Ring", 86)].share == pytest.approx(0.5)
    assert shares[("Diamond Ring", 86)].ilvl_band_max is None
    assert shares[("Gold Ring", 68)].ilvl_band_max == 69 and shares[("Gold Ring", 68)].items == 2
    assert sum(r.share for r in shares.values()) == pytest.approx(1.0)
    assert row(result, "all", "life").p_exp == pytest.approx(0.5 * 0.2 + 0.5 * 0.4)
    # a band without a natural row cannot roll there: the floor
    sparse = NaturalTable({(TS, 86, "life"): 0.2}, FLOOR)
    mixed = compute_aggregates(chars, items, sparse, AggParams())
    assert row(mixed, "all", "life").p_exp == pytest.approx(0.5 * 0.2 + 0.5 * FLOOR)


def test_skill_nodes_smooth_toward_their_archetype():
    chars = [char("c1", "A", skill=SKILL), char("c2", "B", skill=SKILL), char("c3", "C")]
    items = [ring("c1", "A", "life"), ring("c2", "B", "life"), ring("c3", "C")]
    result = compute_aggregates(chars, items, natural(life=0.2), AggParams())
    skill = next(n for n in result.nodes if n.node_id == SKILL)
    assert (skill.level, skill.parent_id, skill.label) == (
        "main_skill",
        ARCH,
        "Lightning Strike",
    )
    assert (skill.defence, skill.damage) == ("life", "attack")
    arch_p = row(result, ARCH, "life").p_obs
    s = row(result, SKILL, "life")
    assert s.p_parent == pytest.approx(arch_p)
    alpha = result.alphas[("Ring", "main_skill")]
    assert s.p_obs == pytest.approx(smooth(2, 2, alpha, arch_p))
    assert cell(result, SKILL).items == 2 and cell(result, ARCH).items == 3


def population_with_stats(accounts: int = 30):
    """30 accounts, one ring each; stat s{i} is on the first 30 - 2 i accounts (i = 0..11)."""
    chars = [char(f"c{i}", f"acc{i}") for i in range(accounts)]
    items = []
    for a in range(accounts):
        stats = [f"s{i:02d}" for i in range(12) if a < accounts - 2 * i]
        items.append(ring(f"c{a}", f"acc{a}", *stats))
    return chars, items


def test_core_mods_top_eight_with_provisional_tiers():
    chars, items = population_with_stats()
    result = compute_aggregates(chars, items, natural(), AggParams())  # all stats at the floor
    rows = sorted(
        (r for r in result.mods if r.node_id == "all"), key=lambda r: (r.core_rank or 99, r.stat_id)
    )
    core = [r for r in rows if r.core]
    assert [r.stat_id for r in core] == [f"s{i:02d}" for i in range(8)]  # most worn first
    assert [r.core_rank for r in core] == list(range(1, 9))
    assert [r.demand_tier for r in core] == ["S", "S", "A", "A", "B", "B", "B", "B"]
    assert all(r.demand_tier is None and not r.core for r in rows if r not in core)
    assert all(r.demand > 0 for r in core)


def test_core_needs_ten_effective_observations():
    chars, items = population_with_stats(30)
    # s11 is on only 8 accounts: 8 effective observations, never core even with demand
    rare = row(compute_aggregates(chars, items, natural(), AggParams()), "all", "s11")
    assert rare.effective_obs == pytest.approx(8.0) and rare.demand > 0 and not rare.core
    few = AggParams(core_min_effective_obs=5, core_size=12)
    assert row(compute_aggregates(chars, items, natural(), few), "all", "s11").core


def test_build_sizes_shown_on_own_and_low_data():
    chars = (
        [char(f"s{i}", f"skillacc{i}", skill=SKILL) for i in range(49)]  # 49 accounts
        + [char(f"o{i}", f"otheracc{i}") for i in range(101)]  # archetype total 150
    )
    result = compute_aggregates(chars, [], natural(), AggParams())
    nodes = {n.node_id: n for n in result.nodes}
    assert (nodes[ARCH].accounts, nodes[ARCH].effective_accounts) == (150, 150)
    assert nodes[ARCH].shown_on_own and not nodes[ARCH].low_data  # 150 >= 150, 150 >= 50
    assert nodes[SKILL].accounts == 49
    assert not nodes[SKILL].shown_on_own and nodes[SKILL].low_data  # 49 < 150, 49 < 50
    assert (
        nodes["all"].shown_on_own and not nodes["all"].low_data and nodes["all"].parent_id is None
    )
    assert [n.node_id for n in result.nodes] == ["all", ARCH, SKILL]  # all, archetype, skill order


def test_effective_accounts_weight_accounts_by_their_characters_in_the_node():
    # account A has two characters: one in the skill node, one in another archetype
    chars = [
        char("a1", "A", skill=SKILL),
        char("a2", "A", arch="arch:es-spell"),
        char("b1", "B", skill=SKILL),
    ]
    result = compute_aggregates(chars, [], natural(), AggParams())
    skill = next(n for n in result.nodes if n.node_id == SKILL)
    assert skill.accounts == 2 and skill.characters == 2
    assert skill.effective_accounts == pytest.approx(kish([0.5, 1.0]))  # weights 1/2 and 1


def test_one_account_with_ten_jewels_is_one_effective_observation():  # P2-37
    chars = [char("c1", "A")]
    jewels = [
        ItemObs("A", "c1", "Jewel", "Cobalt Jewel", "Jewel|x", 86, None, frozenset({"life"}))
        for _ in range(10)
    ]
    result = compute_aggregates(chars, jewels, natural(), AggParams())
    c = cell(result, "all", "Jewel")
    assert c.items == 10 and c.accounts == 1 and c.weight_sum == pytest.approx(1.0)
    assert c.effective_items == pytest.approx(1.0) and c.low_data  # never reaches 10
    life = row(result, "all", "life", "Jewel")
    assert life.items == 10 and life.effective_obs == pytest.approx(1.0) and not life.core
    # an item without a build is ignored for the weights (no node, so no share of the account)
    stray = ItemObs("A", "ghost", "Jewel", "Cobalt Jewel", "Jewel|x", 86, None, frozenset({"life"}))
    again = compute_aggregates(chars, [*jewels, stray], natural(), AggParams())
    assert cell(again, "all", "Jewel").weight_sum == pytest.approx(1.0)


def test_natural_floor_must_be_positive():
    with pytest.raises(ValueError, match="floor"):
        NaturalTable({}, 0.0)
    with pytest.raises(ValueError):
        lift_and_demand(0.1, 0.0, 20)


def test_low_data_per_class_uses_effective_items():
    chars, items = tiny_population()
    c = cell(compute_aggregates(chars, items, natural(life=0.2), AggParams()), "all")
    assert c.low_data  # Kish 3.33 < 10
    chars, items = population_with_stats(30)
    assert not cell(compute_aggregates(chars, items, natural(), AggParams()), "all").low_data


def test_two_classes_are_separate():
    chars = [char("c1", "A"), char("c2", "B")]
    items = [
        ring("c1", "A", "life"),
        ItemObs("B", "c2", "Amulet", "Onyx Amulet", "Amulet|x", 86, None, frozenset({"life"})),
    ]
    result = compute_aggregates(chars, items, natural(life=0.2), AggParams())
    assert {r.item_class for r in result.node_classes} == {"Ring", "Amulet"}
    assert (
        cell(result, "all", "Ring").weight_sum == 1
        and cell(result, "all", "Amulet").weight_sum == 1
    )


def test_deterministic():
    chars, items = population_with_stats(30)
    one = compute_aggregates(chars, items, natural(s00=0.1), AggParams())
    two = compute_aggregates(list(chars), list(reversed(items)), natural(s00=0.1), AggParams())
    assert one.mods == two.mods and one.nodes == two.nodes
    assert one.node_classes == two.node_classes and one.base_shares == two.base_shares


# ---------------------------------------------------------------- a database run


def ring_item(*mods: str, ilvl: int = 84) -> dict:
    return {
        "name": "Test",
        "typeLine": "Diamond Ring",
        "baseType": "Diamond Ring",
        "rarity": "Rare",
        "identified": True,
        "ilvl": ilvl,
        "frameType": 2,
        "inventoryId": "Ring",
        "explicitMods": list(mods),
    }


def gz(obj: dict) -> bytes:
    return gzip.compress(json.dumps(obj).encode(), mtime=0)


BANDS = [[1, 67], [68, 74], [75, 81], [82, 83], [84, 85], [86, None]]


@pytest.fixture
def factory(test_engine: Engine):
    @contextmanager
    def session_scope():
        session = Session(test_engine, expire_on_commit=False)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return session_scope


def seed_run(factory, league: str, run_date: date, characters: list[tuple]):
    """Characters are ``(id, account, arch, skill, [items])``; returns (run id, natural run id)."""
    with factory() as s:
        s.add(League(id=league, realm="pc"))
        s.flush()
        nrun = NaturalRateRun(
            patch="3.30.0.4.3", seed=1, samples=1000, floor=0.0005,
            tier_gate={"top_fraction": 0.4, "always_top_tiers": 2}, mod_count_probs={},
            ilvl_bands=BANDS, params={}, simulator_version="2",
        )  # fmt: skip
        s.add(nrun)
        s.flush()
        for stat, rate in (("base_maximum_life", 0.25), ("base_fire_damage_resistance_%", 0.3)):
            s.add(
                NaturalRate(
                    run_id=nrun.id, tier_set=TS, ilvl_band_min=84, ilvl_band_max=85, stat_id=stat,
                    rate=rate, raw_rate=rate, hits=1, samples=1000,
                )
            )  # fmt: skip
        run = AggRun(league_id=league, run_date=run_date)
        s.add(run)
        s.flush()
        for cid, account, arch, skill, items in characters:
            s.add(
                Character(
                    id=cid,
                    league_id=league,
                    account_hash=hash_account_name(account, salt="s"),
                    character_name=cid,
                    class_="Witch",
                    level=90,
                    last_seen_on_ladder=datetime(2026, 11, 23, tzinfo=UTC),
                )  # fmt: skip
            )
            s.flush()
            s.add(
                CharacterBuild(
                    run_id=run.id,
                    character_id=cid,
                    classifier_version="1",
                    defence="life",
                    damage="attack",
                    arch_node_id=arch,
                    skill_node_id=skill,
                    main_skill="Lightning Strike" if skill else None,
                )  # fmt: skip
            )
            s.add(
                RawGear(
                    character_id=cid,
                    kind="items",
                    fetched_at=datetime(2026, 11, 22, tzinfo=UTC),
                    body=gz({"items": items}),
                    sha256="x" * 64,
                )  # fmt: skip
            )
        return run.id, nrun.id


@pytest.mark.db
def test_run_aggregation_writes_every_table_and_completes(factory):
    life = ring_item("+108 to maximum Life", "+47% to Fire Resistance")  # T1 life, T1 fire res
    plain = ring_item("+9 to maximum Life")  # life T9 of 8? outside the gate
    uniq = {**ring_item("+108 to maximum Life"), "rarity": "Unique", "frameType": 3}
    chars = [
        ("agg-it-1", "agg-acc-1", ARCH, SKILL, [life, life]),
        ("agg-it-2", "agg-acc-2", ARCH, None, [plain, uniq]),
        ("agg-it-3", "agg-acc-3", "arch:es-spell", None, [life]),
        # not eligible (P3-19): a private character and one last seen 15 days before the run
        ("agg-it-6", "agg-acc-6", ARCH, None, [life]),
        ("agg-it-7", "agg-acc-7", ARCH, None, [life]),
    ]
    run_id, nrun_id = seed_run(factory, "agg-it-league", date(2026, 11, 24), chars)
    pull, older = datetime(2026, 11, 24, 3, tzinfo=UTC), datetime(2026, 11, 23, 3, tzinfo=UTC)
    with factory() as s:
        for cid in ("agg-it-1", "agg-it-2", "agg-it-3"):
            s.get(Character, cid).last_seen_on_ladder = pull
        s.get(Character, "agg-it-6").is_public = False
        s.get(Character, "agg-it-7").last_seen_on_ladder = datetime(2026, 11, 9, tzinfo=UTC)
        for cid, seen in (("agg-it-4", pull), ("agg-it-5", older)):  # no gear fetched
            s.add(
                Character(
                    id=cid,
                    league_id="agg-it-league",
                    account_hash="h",
                    character_name=cid,
                    class_="Witch",
                    level=90,
                    last_seen_on_ladder=seen,
                )  # fmt: skip
            )
    assert run_aggregation(factory, "agg-it-league", date(2026, 11, 24), PATCH) == run_id

    with factory() as s:
        run = s.get(AggRun, run_id)
        assert run.status == "complete" and run.finished_at is not None
        assert run.patch == "3.30.0.4.3" and run.natural_run_id == nrun_id
        assert (run.characters_used, run.accounts_used) == (3, 3)
        assert run.oldest_gear_days == pytest.approx(3.0)  # fetched 22 Nov, run day 24 Nov
        assert run.params["tiers"]["provisional"] is True and run.params["lift_cap"] == 20
        # 3 public characters in the latest pull with gear, plus 1 in the pull without gear;
        # the character from an older pull is not counted
        assert run.ladder_coverage == pytest.approx(3 / 4)
        nodes = {
            n.node_id: n
            for n in s.scalars(select(AggBuildNode).where(AggBuildNode.run_id == run_id))
        }
        assert set(nodes) == {"all", ARCH, SKILL, "arch:es-spell"}
        assert nodes[SKILL].parent_id == ARCH and nodes[SKILL].label == "Lightning Strike"
        classes = {
            r.node_id: r
            for r in s.scalars(select(AggNodeClass).where(AggNodeClass.run_id == run_id))
        }
        # uniques are skipped: 2 + 1 + 1 rare rings
        assert classes["all"].items == 4 and classes["all"].accounts == 3
        assert classes[SKILL].items == 2 and classes[SKILL].accounts == 1
        assert classes["all"].weight_sum == pytest.approx(3.0)  # one per account
        shares = s.scalars(
            select(AggBaseShare).where(AggBaseShare.run_id == run_id, AggBaseShare.node_id == "all")
        ).all()
        assert [(b.base, b.ilvl_band_min, b.ilvl_band_max) for b in shares] == [
            ("Diamond Ring", 84, 85)
        ]
        life_row = s.get(AggModDemand, (run_id, "Ring", "all", "base_maximum_life"))
        # life at T1 on acc-1 (two rings, weight 1) and acc-3 (1): w = 2; the plain +9 is T9
        assert life_row.weight == pytest.approx(2.0) and life_row.p_obs_raw == pytest.approx(2 / 3)
        assert life_row.p_exp == pytest.approx(0.25)  # the band-84 rate of the tier set
        assert life_row.alpha is not None and 0 < life_row.p_obs < 1

    # re-running replaces the aggregates and leaves raw data alone
    assert run_aggregation(factory, "agg-it-league", date(2026, 11, 24), PATCH) == run_id
    with factory() as s:
        assert (
            s.scalar(
                select(func.count()).select_from(AggModDemand).where(AggModDemand.run_id == run_id)
            )
            > 0
        )
        assert (
            s.scalar(
                select(func.count())
                .select_from(RawGear)
                .where(RawGear.character_id.like("agg-it-%"))
            )
            == 5  # ineligible characters keep their raw gear: nothing is deleted
        )
        assert (
            s.scalar(
                select(func.count())
                .select_from(CharacterBuild)
                .where(CharacterBuild.run_id == run_id)
            )
            == 5
        )
        assert s.get(AggRun, run_id).status == "complete"


@pytest.mark.db
def test_a_run_without_builds_or_natural_rates_is_marked_failed(factory):
    with factory() as s:
        s.add(League(id="agg-fail-league", realm="pc"))
        s.flush()
        s.add(AggRun(league_id="agg-fail-league", run_date=date(2026, 11, 24)))
    with pytest.raises(AggregationError, match="natural rates"):
        run_aggregation(
            factory, "agg-fail-league", date(2026, 11, 24), {**PATCH, "game_patch": "0.0.0"}
        )
    with factory() as s:
        run = s.scalars(select(AggRun).where(AggRun.league_id == "agg-fail-league")).one()
        assert run.status == "failed" and run.params["error"] == "AggregationError"
    with pytest.raises(AggregationError, match="no run"):
        run_aggregation(factory, "agg-nowhere", date(2026, 11, 24), PATCH)

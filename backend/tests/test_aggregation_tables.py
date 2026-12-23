"""Migration 0002 (P2-B1): up / down on elo_test, round trips, constraints and retention."""

from datetime import UTC, date, datetime

import pytest
from alembic import command
from sqlalchemy import Engine, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.common.config import get_settings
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
    hash_account_name,
)
from backend.common.retention import prune_aggregates
from backend.conftest import _alembic_config
from backend.tests.test_models import TABLES, TABLES_0002

NOW = datetime(2026, 11, 24, tzinfo=UTC)


@pytest.mark.db
def test_downgrade_one_step_keeps_0001_and_drops_0002(test_engine: Engine):
    assert get_settings().db_name.startswith("elo_test")  # never migrate any other database
    cfg = _alembic_config()
    assert TABLES_0002 <= set(inspect(test_engine).get_table_names())
    command.downgrade(cfg, "0001")
    names = set(inspect(test_engine).get_table_names())
    assert TABLES <= names and not (TABLES_0002 & names)
    command.upgrade(cfg, "head")
    assert TABLES_0002 <= set(inspect(test_engine).get_table_names())


def seed_run(s: Session, run_date: date, league: str = "agg-test-league") -> AggRun:
    if s.get(League, league) is None:
        s.add(League(id=league, realm="pc"))
        s.flush()
    run = AggRun(league_id=league, run_date=run_date)
    s.add(run)
    s.flush()
    return run


def fill_run(s: Session, run: AggRun, character_id: str) -> None:
    s.add(
        Character(
            id=character_id,
            league_id=run.league_id,
            account_hash=hash_account_name("Acc#1", salt="test-salt"),
            character_name="Hero",
            class_="Witch",
            level=90,
        )
    )
    s.flush()
    s.add(
        CharacterBuild(
            run_id=run.id,
            character_id=character_id,
            classifier_version="1",
            defence="life",
            damage="attack",
            flags=["petrified_blood"],
            arch_node_id="arch:life-attack",
            main_skill="Lightning Strike",
            skill_node_id="skill:lightning-strike",
            main_skill_links=6,
            life_total=5000,
            es_total=100,
            mana_total=700,
        )
    )
    s.add(
        AggBuildNode(
            run_id=run.id,
            node_id="arch:life-attack",
            level="archetype",
            parent_id="all",
            label="Life - Attack",
            defence="life",
            damage="attack",
            flags=[],
            characters=10,
            accounts=9,
            effective_accounts=8.5,
            shown_on_own=True,
            low_data=False,
        )
    )
    s.add(
        AggNodeClass(
            run_id=run.id,
            item_class="Ring",
            node_id="arch:life-attack",
            items=18,
            accounts=9,
            weight_sum=9.0,
            effective_items=8.5,
            alpha=20.0,
            low_data=False,
        )
    )
    s.add(
        AggBaseShare(
            run_id=run.id,
            item_class="Ring",
            node_id="arch:life-attack",
            ilvl_band_min=86,
            ilvl_band_max=None,
            base="Diamond Ring",
            share=0.5,
            weight=4.5,
            items=9,
        )
    )
    s.add(
        AggModDemand(
            run_id=run.id,
            item_class="Ring",
            node_id="arch:life-attack",
            stat_id="base_maximum_life",
            items=12,
            weight=6.0,
            effective_obs=5.5,
            p_obs_raw=0.66,
            p_parent=0.5,
            alpha=20.0,
            p_obs=0.6,
            p_exp=0.1,
            lift=6.0,
            lift_capped=False,
            demand=1.07,
            demand_low=0.9,
            core=True,
            core_rank=1,
            demand_tier="S",
        )
    )
    s.flush()


@pytest.mark.db
def test_round_trip_of_every_new_table(test_engine: Engine):
    with Session(test_engine) as s:
        try:
            nrun = NaturalRateRun(
                patch="3.30.0.4.3",
                seed=1,
                samples=250000,
                floor=1e-4,
                tier_gate={"top_fraction": 0.4, "always_top_tiers": 2},
                mod_count_probs={"gear": {"4": 7 / 12, "5": 4 / 12, "6": 1 / 12}},
                ilvl_bands=[[1, 67], [86, None]],
                params={"ilvl_rule": "uniform", "max_ilvl": 86, "chunk": 20000},
                simulator_version="2",
                repoe_version="3.30.0.4.3",
            )
            s.add(nrun)
            s.flush()
            s.add(
                NaturalRate(
                    run_id=nrun.id,
                    tier_set="Ring|default+ring",
                    ilvl_band_min=86,
                    ilvl_band_max=None,
                    stat_id="base_maximum_life",
                    rate=0.12,
                    raw_rate=0.12,
                    hits=30000,
                    samples=250000,
                )
            )
            run = seed_run(s, date(2026, 11, 24))
            run.natural_run_id = nrun.id
            fill_run(s, run, "agg-c1")
            assert s.scalars(select(CharacterBuild.flags)).one() == ["petrified_blood"]
            assert s.scalars(select(AggModDemand.demand_tier)).one() == "S"
        finally:
            s.rollback()


@pytest.mark.db
@pytest.mark.parametrize(
    "make",
    [
        lambda run_id: CharacterBuild(
            run_id=run_id,
            character_id="agg-c1",
            classifier_version="1",
            defence="bogus",
            damage="attack",
            arch_node_id="arch:x",
        ),  # fmt: skip
        lambda run_id: AggBuildNode(
            run_id=run_id,
            node_id="n",
            level="bogus",
            label="x",
            characters=1,
            accounts=1,
            effective_accounts=1,
            shown_on_own=True,
            low_data=False,
        ),  # fmt: skip
        lambda run_id: AggBaseShare(
            run_id=run_id,
            item_class="Ring",
            node_id="n",
            ilvl_band_min=1,
            base="b",
            share=1.5,
            weight=1,
            items=1,
        ),  # fmt: skip
        lambda run_id: AggModDemand(
            run_id=run_id,
            item_class="Ring",
            node_id="n",
            stat_id="s",
            items=1,
            weight=1,
            effective_obs=1,
            p_obs_raw=1,
            p_obs=1,
            p_exp=0.1,
            lift=1,
            lift_capped=False,
            demand=0,
            demand_low=0,
            core=False,
            demand_tier="Z",
        ),  # fmt: skip
    ],
)
def test_constraints_reject_bad_rows(test_engine: Engine, make):
    with Session(test_engine) as s:
        try:
            run = seed_run(s, date(2026, 11, 24))
            s.add(
                Character(
                    id="agg-c1",
                    league_id="agg-test-league",
                    account_hash="h",
                    character_name="n",
                    class_="Witch",
                    level=1,
                )  # fmt: skip
            )
            s.flush()
            s.add(make(run.id))
            with pytest.raises(IntegrityError):
                s.flush()
        finally:
            s.rollback()


@pytest.mark.db
def test_one_run_per_league_and_date(test_engine: Engine):
    with Session(test_engine) as s:
        try:
            seed_run(s, date(2026, 11, 24))
            s.add(AggRun(league_id="agg-test-league", run_date=date(2026, 11, 24)))
            with pytest.raises(IntegrityError):
                s.flush()
        finally:
            s.rollback()


def own(s: Session, model, *runs: AggRun) -> int:
    ids = [r.id for r in runs]
    return s.scalar(select(func.count()).select_from(model).where(model.run_id.in_(ids)))


@pytest.mark.db
def test_prune_removes_old_runs_but_keeps_each_leagues_newest_complete_run(test_engine: Engine):
    today = date(2026, 12, 1)
    with Session(test_engine) as s:
        try:
            old = seed_run(s, date(2026, 11, 16), league="agg-prune-a")  # 15 days: pruned
            edge = seed_run(s, date(2026, 11, 17), league="agg-prune-a")  # exactly 14 days: kept
            lone = seed_run(s, date(2026, 11, 1), league="agg-prune-b")  # old, but league b's
            failed = seed_run(s, date(2026, 11, 2), league="agg-prune-b")  # newest complete
            for run, status in ((old, "complete"), (edge, "complete"), (lone, "complete")):
                run.status = status
            failed.status = "failed"
            fill_run(s, old, "agg-c-old")
            fill_run(s, edge, "agg-c-edge")
            fill_run(s, lone, "agg-c-lone")
            s.flush()
            assert prune_aggregates(s, today) == 2  # old (a) and the failed run (b)
            kept = {
                r.id
                for r in s.scalars(
                    select(AggRun).where(AggRun.id.in_([old.id, edge.id, lone.id, failed.id]))
                )
            }
            assert kept == {edge.id, lone.id}
            for model in (CharacterBuild, AggBuildNode, AggNodeClass, AggBaseShare, AggModDemand):
                assert own(s, model, edge, lone) == 2 and own(s, model, old) == 0
            # characters and leagues are never pruned
            assert s.get(Character, "agg-c-old") is not None
            assert s.get(League, "agg-prune-a") is not None
            with pytest.raises(ValueError):
                prune_aggregates(s, today, keep_days=0)
        finally:
            s.rollback()


@pytest.mark.db
def test_agg_runs_accept_failed_status_and_base_shares_are_per_band(test_engine: Engine):
    with Session(test_engine) as s:
        try:
            run = seed_run(s, date(2026, 11, 24), league="agg-band-league")
            run.status = "failed"
            s.flush()
            for band_min in (1, 86):  # same base, two bands: two rows
                s.add(
                    AggBaseShare(
                        run_id=run.id, item_class="Ring", node_id="n", ilvl_band_min=band_min,
                        base="Diamond Ring", share=0.5, weight=1, items=1,
                    )
                )  # fmt: skip
            s.flush()
            s.add(
                AggBaseShare(
                    run_id=run.id, item_class="Ring", node_id="n", ilvl_band_min=86,
                    base="Diamond Ring", share=0.5, weight=1, items=1,
                )
            )  # fmt: skip
            with pytest.raises(IntegrityError):
                s.flush()
        finally:
            s.rollback()


@pytest.mark.db
def test_character_builds_has_a_character_id_index_and_gear_hashes(test_engine: Engine):
    names = {i["name"] for i in inspect(test_engine).get_indexes("character_builds")}
    assert "ix_character_builds_character_id" in names
    with Session(test_engine) as s:
        try:
            run = seed_run(s, date(2026, 11, 24), league="agg-hash-league")
            fill_run(s, run, "agg-c-hash")
            build = s.get(CharacterBuild, (run.id, "agg-c-hash"))
            build.items_sha256, build.passives_sha256 = "a" * 64, "b" * 64
            s.flush()
            assert build.items_sha256 == "a" * 64
        finally:
            s.rollback()

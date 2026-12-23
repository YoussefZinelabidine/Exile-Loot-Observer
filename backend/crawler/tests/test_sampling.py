import ast
import logging
from datetime import date, timedelta
from pathlib import Path

import pytest

from backend.common.models import (
    AggBuildNode,
    AggModDemand,
    AggRun,
    Character,
    CharacterBuild,
    League,
    RawGear,
)
from backend.crawler import constants, sampling
from backend.crawler.ladder import LadderEntry
from backend.crawler.priority import prioritise
from backend.crawler.sampling import SamplingContext, adaptive_enabled, prioritise_adaptive

from .test_fetcher import Fake, add_chars, make_fetcher, snapshot
from .test_priority import cand, ids

# ---- pure ordering -----------------------------------------------------------------------------


def entry(n, cls="Witch", rank=None) -> LadderEntry:
    return LadderEntry(
        character_id=f"c{n}",
        character_name=f"H{n}",
        class_name=cls,
        level=90,
        experience=1,
        rank=rank if rank is not None else n,
        is_public=True,
        is_new=True,
        experience_moved=False,
        account_name=f"A{n}",
    )


def new_cand(n, cls="Witch", rank=None):
    from backend.crawler.priority import Candidate

    return Candidate(entry(n, cls, rank), "ok", None, None, None)


def test_flag_default_on_and_off_words() -> None:
    assert adaptive_enabled({}) is True
    assert adaptive_enabled({"ELO_ADAPTIVE_SAMPLING": "1"}) is True
    for word in ("0", "false", "No", "OFF"):
        assert adaptive_enabled({"ELO_ADAPTIVE_SAMPLING": word}) is False


def test_even_phase_round_robins_over_ascendancy_and_rank_band(clock) -> None:
    now = clock.now
    # 4 Witches at the top, 2 Duelists at the top, 1 Witch in the bottom band
    cs = [
        new_cand(1, "Witch", 1),
        new_cand(2, "Witch", 2),
        new_cand(3, "Witch", 3),
        new_cand(4, "Witch", 4),
        new_cand(5, "Duelist", 5),
        new_cand(6, "Duelist", 6),
        new_cand(7, "Witch", 9000),
    ]
    ctx = SamplingContext(crawl_started=now - timedelta(hours=5))
    order = [t.entry.character_id for t in prioritise_adaptive(cs, now, ctx)]
    assert order == ["c5", "c1", "c7", "c6", "c2", "c3", "c4"]
    assert sorted(order) == sorted(t.entry.character_id for t in prioritise(cs, now))


def test_even_phase_ends_after_two_days(clock) -> None:
    now = clock.now
    ctx = SamplingContext(crawl_started=now - timedelta(days=2, minutes=1))
    assert not ctx.in_even_phase(now)
    cs = [new_cand(1, "Witch", 1), new_cand(2, "Witch", 2), new_cand(3, "Duelist", 3)]
    assert ids(prioritise_adaptive(cs, now, ctx)) == ids(prioritise(cs, now))


def late_ctx(clock, **kw) -> SamplingContext:
    return SamplingContext(crawl_started=clock.now - timedelta(days=10), **kw)


def test_settled_stale_and_moved_are_postponed_until_overdue(clock) -> None:
    now = clock.now
    cs = [
        cand(1, now, age_days=8, items_age=8, passives_age=8),  # stale, settled node
        cand(2, now, age_days=10, items_age=10, passives_age=10),  # stale, normal node
        cand(3, now, age_days=1, moved=True, items_age=1, passives_age=1),  # moved, settled
        cand(4, now, age_days=15, items_age=15, passives_age=15),  # overdue, settled node
    ]
    ctx = late_ctx(
        clock,
        char_node={"c1": "arch:life-attack", "c3": "arch:life-attack", "c4": "arch:life-attack"},
        settled=frozenset({"arch:life-attack"}),
    )
    assert ids(prioritise_adaptive(cs, now, ctx)) == [("c4", "full"), ("c2", "full")]


def test_undersampled_nodes_go_first_among_stale_and_new(clock) -> None:
    now = clock.now
    cs = [
        new_cand(1, "Witch", 1),
        new_cand(2, "Duelist", 2),  # usually maps to an undersampled node
        cand(3, now, age_days=12, items_age=12, passives_age=12),  # stale, normal
        cand(4, now, age_days=8, items_age=8, passives_age=8),  # stale, undersampled node
        cand(5, now, age_days=2, items_age=2, passives_age=None),  # tree retry
        cand(6, now, age_days=20, items_age=20, passives_age=20),  # overdue
    ]
    ctx = late_ctx(
        clock,
        char_node={"c4": "skill:rare"},
        ascendancy_node={"Duelist": "skill:rare", "Witch": "arch:es-spell"},
        undersampled=frozenset({"skill:rare"}),
    )
    assert ids(prioritise_adaptive(cs, now, ctx)) == [
        ("c6", "full"),
        ("c2", "full"),
        ("c1", "full"),
        ("c5", "tree"),
        ("c4", "full"),
        ("c3", "full"),
    ]


def test_without_data_the_default_order_is_kept(clock) -> None:
    now = clock.now
    cs = [
        cand(1, now, age_days=8, items_age=8, passives_age=8),
        cand(2, now, age_days=1, moved=True, items_age=1, passives_age=1),
        new_cand(3),
        cand(4, now, age_days=20, items_age=20, passives_age=20),
    ]
    assert ids(prioritise_adaptive(cs, now, late_ctx(clock))) == ids(prioritise(cs, now))


def test_never_more_tasks_than_the_default(clock) -> None:
    now = clock.now
    cs = [new_cand(i, "Witch" if i % 2 else "Duelist", i * 300) for i in range(1, 40)]
    cs += [cand(100 + i, now, age_days=8 + i % 9, items_age=9, passives_age=9) for i in range(20)]
    ctx = SamplingContext(
        crawl_started=now - timedelta(hours=1),
        char_node={f"c{100 + i}": "n" for i in range(0, 20, 2)},
        settled=frozenset({"n"}),
    )
    got = {(t.entry.character_id, t.kind) for t in prioritise_adaptive(cs, now, ctx)}
    assert got <= {(t.entry.character_id, t.kind) for t in prioritise(cs, now)}


# ---- the safety rules are out of reach of this module --------------------------------------------


def test_sampling_imports_nothing_that_can_send_or_spend() -> None:
    tree = ast.parse(Path(sampling.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
    forbidden = {
        "backend.crawler.budget",
        "backend.crawler.limiter",
        "backend.crawler.http_client",
        "backend.crawler.circuit_breaker",
        "backend.crawler.constants",
        "backend.crawler.state",
        "httpx",
    }
    assert not imported & forbidden


def test_daily_maximum_is_unchanged() -> None:
    assert constants.DAILY_CHARACTER_MAX == 1700


# ---- reading the context (PostgreSQL) ----


def add_run(session, run_date, status="complete") -> AggRun:
    run = AggRun(league_id="Covens", run_date=run_date, status=status)
    session.add(run)
    session.flush()
    return run


def add_node(session, run, node_id, effective, level="archetype") -> None:
    session.add(
        AggBuildNode(
            run_id=run.id,
            node_id=node_id,
            level=level,
            label=node_id,
            characters=int(effective),
            accounts=int(effective),
            effective_accounts=effective,
            shown_on_own=True,
            low_data=effective < 150,
        )
    )


def add_mod(session, run, node_id, stat_id, p_obs, core=True) -> None:
    session.add(
        AggModDemand(
            run_id=run.id,
            item_class="Body Armour",
            node_id=node_id,
            stat_id=stat_id,
            items=10,
            weight=10.0,
            effective_obs=10.0,
            p_obs_raw=p_obs,
            p_obs=p_obs,
            p_exp=0.1,
            lift=2.0,
            lift_capped=False,
            demand=1.0,
            demand_low=0.5,
            core=core,
        )
    )


def add_build(session, run, cid, arch, skill=None) -> None:
    session.add(
        CharacterBuild(
            run_id=run.id,
            character_id=cid,
            classifier_version="t",
            defence="life",
            damage="attack",
            arch_node_id=arch,
            skill_node_id=skill,
        )
    )


@pytest.mark.db
def test_load_context_settled_undersampled_and_ascendancy(pg_session, clock) -> None:
    add_chars(pg_session, clock, 25)
    old = add_run(pg_session, date(2026, 11, 20))
    new = add_run(pg_session, date(2026, 11, 21))
    for run in (old, new):
        add_node(pg_session, run, "arch:life-attack", 400)
        add_node(pg_session, run, "arch:es-spell", 500)
        add_node(pg_session, run, "skill:rare", 40, level="main_skill")
    add_mod(pg_session, old, "arch:life-attack", "life", 0.50)
    add_mod(pg_session, new, "arch:life-attack", "life", 0.51)  # moved 1 pp: settled
    add_mod(pg_session, old, "arch:es-spell", "es", 0.40)
    add_mod(pg_session, new, "arch:es-spell", "es", 0.45)  # moved 5 pp: not settled
    add_mod(pg_session, old, "skill:rare", "x", 0.30)
    add_mod(pg_session, new, "skill:rare", "x", 0.30)  # still, but undersampled
    for i in range(1, 26):  # all 25 Witches: 24 on the attack node, one on the rare skill
        add_build(
            pg_session,
            new,
            f"char{i:05d}",
            "arch:life-attack",
            "skill:rare" if i == 25 else None,
        )
    pg_session.commit()
    ctx = sampling.load_sampling_context(pg_session, "Covens")
    assert ctx.settled == {"arch:life-attack"}
    assert ctx.undersampled == {"skill:rare"}
    assert ctx.char_node["char00001"] == "arch:life-attack"
    assert ctx.char_node["char00025"] == "skill:rare"
    assert ctx.ascendancy_node == {"Witch": "arch:life-attack"}
    assert ctx.crawl_started == clock.now


@pytest.mark.db
def test_one_run_means_nothing_settled_and_failed_runs_are_ignored(pg_session, clock) -> None:
    add_chars(pg_session, clock, 1)
    run = add_run(pg_session, date(2026, 11, 21))
    add_run(pg_session, date(2026, 11, 22), status="failed")
    add_node(pg_session, run, "arch:life-attack", 400)
    pg_session.commit()
    ctx = sampling.load_sampling_context(pg_session, "Covens")
    assert ctx.settled == frozenset() and ctx.undersampled == frozenset()


@pytest.mark.db
def test_no_runs_gives_an_empty_context(pg_session, clock) -> None:
    add_chars(pg_session, clock, 1)
    ctx = sampling.load_sampling_context(pg_session, "Covens")
    assert ctx.char_node == {} and ctx.settled == frozenset()


# ---- the fetcher ----


@pytest.fixture
def fake() -> Fake:
    return Fake()


def stale_all(session, clock, n_days=8):
    when = clock.now - timedelta(days=n_days)
    for char in session.query(Character):
        char.last_fetched = when
    for char in session.query(Character):
        for kind in ("items", "passives"):
            session.add(
                RawGear(character_id=char.id, kind=kind, fetched_at=when, body=b"", sha256="")
            )
    session.commit()


@pytest.mark.db
def test_adaptive_fetch_postpones_settled_and_spends_nothing_extra(
    pg_session, store, clock, fake
) -> None:
    entries = add_chars(pg_session, clock, 4)
    pg_session.get(League, "Covens").crawl_allowed_from = clock.now - timedelta(days=10)
    for e in entries:
        pg_session.get(Character, e.character_id).is_public = True
    stale_all(pg_session, clock)
    old = add_run(pg_session, date(2026, 11, 20))
    new = add_run(pg_session, date(2026, 11, 21))
    for run in (old, new):
        add_node(pg_session, run, "arch:life-attack", 400)
        add_node(pg_session, run, "arch:es-spell", 400)
    # chars 1-2 sit on a settled node, 3-4 on a moving one
    add_mod(pg_session, old, "arch:life-attack", "life", 0.50)
    add_mod(pg_session, new, "arch:life-attack", "life", 0.50)
    add_mod(pg_session, old, "arch:es-spell", "es", 0.30)
    add_mod(pg_session, new, "arch:es-spell", "es", 0.40)
    for i in (1, 2):
        add_build(pg_session, new, f"char{i:05d}", "arch:life-attack")
    for i in (3, 4):
        add_build(pg_session, new, f"char{i:05d}", "arch:es-spell")
    pg_session.commit()

    out = make_fetcher(pg_session, store, clock, fake, adaptive=True).fetch(
        snapshot(entries, clock)
    )
    assert out.attempted == 2 and out.stored_full == 2  # only the two unsettled ones
    assert store.budget_used(clock.now.date()) == 2  # one unit each, nothing more

    off = Fake()
    out = make_fetcher(pg_session, store, clock, off, adaptive=False).fetch(
        snapshot(entries, clock)
    )
    # today's order takes the postponed settled characters too
    assert out.attempted == 2 and sorted(set(off.names())) == ["Hero1", "Hero2"]


@pytest.mark.db
def test_adaptive_never_raises_the_budget(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 5)
    store.budget_consume(clock.now.date(), constants.DAILY_CHARACTER_MAX - 2)
    out = make_fetcher(pg_session, store, clock, fake, adaptive=True).fetch(
        snapshot(entries, clock)
    )
    assert out.stored_full == 2 and out.budget_exhausted
    assert store.budget_used(clock.now.date()) == constants.DAILY_CHARACTER_MAX


@pytest.mark.db
def test_adaptive_429_still_trips_the_breaker(pg_session, store, clock) -> None:
    from backend.crawler.errors import RateLimitedError

    from .ggg_shapes import json_response

    def limited(req):
        return json_response({"error": "x"}, 429, headers={"Retry-After": "60"})

    entries = add_chars(pg_session, clock, 3)
    with pytest.raises(RateLimitedError):
        make_fetcher(pg_session, store, clock, limited, adaptive=True).fetch(
            snapshot(entries, clock)
        )
    assert store.breaker_state().open_until is not None


@pytest.mark.db
def test_sampling_failure_falls_back_to_default_order(
    pg_session, store, clock, fake, monkeypatch, caplog
) -> None:
    def boom(session, league_id):
        raise RuntimeError("no tables")

    monkeypatch.setattr("backend.crawler.fetcher.load_sampling_context", boom)
    entries = add_chars(pg_session, clock, 2)
    with caplog.at_level(logging.WARNING):
        out = make_fetcher(pg_session, store, clock, fake, adaptive=True).fetch(
            snapshot(entries, clock)
        )
    assert out.stored_full == 2
    assert "Adaptive sampling unavailable" in caplog.text


@pytest.mark.db
def test_flag_off_by_env_uses_the_default_path(pg_session, store, clock, fake, monkeypatch) -> None:
    called = []
    monkeypatch.setattr(
        "backend.crawler.fetcher.load_sampling_context", lambda *a: called.append(1)
    )
    monkeypatch.setenv("ELO_ADAPTIVE_SAMPLING", "off")
    entries = add_chars(pg_session, clock, 2)
    out = make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))
    assert out.stored_full == 2 and called == []


def test_node_without_core_mods_is_not_settled() -> None:
    new = {("a", "Ring", "x"): 0.40}
    old = {("a", "Ring", "x"): 0.41}
    assert sampling.settled_nodes(new, old, frozenset({"a", "empty"})) == {"a"}

"""Economy importer tests: recorded (hand-made) fixtures, no network."""

import json
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from backend.common.models import AggRun, EconomyItem, EconomyRate, League
from backend.common.snapshot_models import Daily
from backend.economy.daily import economy_sections
from backend.economy.download import ALL_TYPES, fetch_league, league_dir
from backend.economy.parse import parse_currency, parse_items, parse_variant
from backend.economy.run import run_economy, run_economy_step
from backend.economy.store import MAX_AGE_DAYS, load_economy
from backend.snapshot.build_daily import build_daily_from_run
from backend.tests.schema_check import assert_valid

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)
LEAGUE = "Econ Test"


def fixture(name: str) -> dict:
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


class Net:
    """A mock poe.ninja: serves the fixtures, counts requests, can fail chosen types."""

    def __init__(self, fail=(), status=200):
        self.requests: list[httpx.Request] = []
        self.fail = set(fail)
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        kind = request.url.params["type"]
        if kind in self.fail:
            return httpx.Response(self.status, text="nope")
        return httpx.Response(200, json=fixture(kind))

    def client(self) -> httpx.Client:
        return httpx.Client(
            transport=httpx.MockTransport(self), headers={"User-Agent": "ELO/test (+https://x)"}
        )


def sleeps():
    log: list[float] = []
    return log, log.append


# ---------------------------------------------------------------- parsing


@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        (None, None),
        ("", None),
        ("Shaper", "shaper"),
        ("Shaper/Hunter", "shaper+hunter"),
        ("Hunter/Hunter", "hunter"),
        ("Synthesised", None),
        ("Shaper/mystery", None),
        (7, None),
    ],
)
def test_parse_variant(variant, expected):
    assert parse_variant(variant) == (None, expected)  # the item level is levelRequired


def test_parse_base_types():
    lines = parse_items("BaseType", fixture("BaseType"))
    assert len(lines) == 11  # the nameless line is skipped
    got = {(x.name, x.ilvl, x.influence) for x in lines}
    assert ("Stygian Vise", 86, "shaper") in got and ("Stygian Vise", 84, "elder") in got
    assert ("Hubris Circlet", 86, "hunter+warlord") in got
    assert ("Opal Ring", 84, None) in got
    assert ("Vaal Regalia", None, None) in got  # unknown variant: level not trusted
    assert all(x.base_type == x.name for x in lines)


def test_parse_live_base_type_sample():
    lines = parse_items("BaseType", fixture("BaseType.live-sample"))
    assert len(lines) == 25
    assert all(x.ilvl and 80 <= x.ilvl <= 90 for x in lines)
    multi = [x for x in lines if x.influence and "+" in x.influence]
    assert {x.influence for x in multi} >= {"shaper+hunter", "redeemer+warlord"}
    assert next(x for x in lines if x.name == "Fright Maul").ilvl == 85


def test_parse_uniques_and_cluster():
    weapons = parse_items("UniqueWeapon", fixture("UniqueWeapon"))
    assert [(w.links, w.chaos) for w in weapons] == [(None, 900.0), (6, 2800.0)]
    assert weapons[0].ilvl is None and weapons[0].base_type == "Infernal Sword"
    assert parse_items("ClusterJewel", fixture("ClusterJewel"))[0].variant == "8 passives"
    assert parse_items("BaseType", {"lines": "x"}) == []
    assert parse_items("BaseType", None) == []


def test_parse_currency():
    rates = parse_currency(fixture("Currency"))
    assert rates.divine_chaos == pytest.approx(1 / 0.004351)
    assert rates.rates["Divine Orb"] == 229.8 and rates.rates["Chaos Orb"] == 1
    assert rates.rates["Accelerating Catalyst"] == 0.4698
    assert parse_currency({}).divine_chaos is None
    fallback = {"core": {"rates": {}}, "lines": [{"id": "divine", "primaryValue": 200}]}
    assert parse_currency(fallback).divine_chaos == 200


# ---------------------------------------------------------------- download and cache


def test_download_writes_the_day_cache(tmp_path):
    net, (log, sleep) = Net(), sleeps()
    clock = [0.0]  # advances only through sleep, so each gap is exactly the wait
    result = fetch_league(
        tmp_path, LEAGUE, net.client(), now=NOW, sleep=lambda s: (sleep(s), clock.append(s)),
        monotonic=lambda: sum(clock),
    )  # fmt: skip
    assert result.downloaded == list(ALL_TYPES) and not result.failed
    assert len(net.requests) == 8
    folder = league_dir(tmp_path, LEAGUE) / "2026-12-20"
    assert sorted(p.stem for p in folder.glob("*.json")) == sorted(ALL_TYPES)
    assert all(r.headers["User-Agent"].startswith("ELO/") for r in net.requests)
    paths = {r.url.params["type"]: r.url.path for r in net.requests}
    assert paths["Currency"] == "/poe1/api/economy/exchange/current/overview"
    assert paths["BaseType"] == "/poe1/api/economy/stash/current/item/overview"
    assert log == [1.0] * 7  # 1 s between the 8 requests
    assert result.files["Currency"].day == date(2026, 12, 20)


def test_second_round_within_60_minutes_reuses_the_cache(tmp_path):
    net, (_, sleep) = Net(), sleeps()
    fetch_league(tmp_path, LEAGUE, net.client(), now=NOW, sleep=sleep)
    again = fetch_league(
        tmp_path, LEAGUE, net.client(), now=NOW + timedelta(minutes=59), sleep=sleep
    )
    assert len(net.requests) == 8 and again.reused_recent and not again.downloaded
    assert set(again.files) == set(ALL_TYPES)
    fetch_league(tmp_path, LEAGUE, net.client(), now=NOW + timedelta(minutes=61), sleep=sleep)
    assert len(net.requests) == 16


def test_failed_type_keeps_the_previous_day(tmp_path):
    _, sleep = sleeps()
    fetch_league(tmp_path, LEAGUE, Net().client(), now=NOW, sleep=sleep)
    net = Net(fail={"BaseType"}, status=500)
    result = fetch_league(tmp_path, LEAGUE, net.client(), now=NOW + timedelta(days=1), sleep=sleep)
    assert result.failed == ["BaseType"]
    assert result.files["BaseType"].day == date(2026, 12, 20)  # yesterday's cache
    assert result.files["Currency"].day == date(2026, 12, 21)
    assert sum(r.url.params["type"] == "BaseType" for r in net.requests) == 2  # one retry


def test_429_stops_the_round_without_retry(tmp_path):
    net, (_, sleep) = Net(fail={"UniqueWeapon"}, status=429), sleeps()
    result = fetch_league(tmp_path, LEAGUE, net.client(), now=NOW, sleep=sleep)
    assert len(net.requests) == 3  # Currency, BaseType, UniqueWeapon (429), then stop
    assert "UniqueWeapon" in result.failed and "ClusterJewel" in result.failed
    assert set(result.downloaded) == {"Currency", "BaseType"}


def test_garbage_response_does_not_replace_the_cache(tmp_path):
    _, sleep = sleeps()
    fetch_league(tmp_path, LEAGUE, Net().client(), now=NOW, sleep=sleep)
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")))
    result = fetch_league(tmp_path, LEAGUE, bad, now=NOW + timedelta(hours=2), sleep=sleep)
    assert len(result.failed) == 8 and result.files["BaseType"].day == date(2026, 12, 20)


def test_no_client_means_cache_only(tmp_path):
    result = fetch_league(tmp_path, LEAGUE, None, now=NOW)
    assert result.files == {} and not result.downloaded


# ---------------------------------------------------------------- the daily sections


def row(**kw):
    base = dict(id=1, name="X", base_type="X", variant=None, ilvl=None, influence=None, links=None,
                corrupted=False, chaos=5.0, listing_count=20)  # fmt: skip
    return SimpleNamespace(**{**base, **kw})


def economy(**kw):
    from backend.economy.store import EconomyData

    return EconomyData(
        **{"divine_chaos": 200.0, "base_types": [], "uniques": [], "cluster_jewels": [], **kw}
    )


def test_base_values_rules():
    rows = [
        row(name="A", base_type="A", ilvl=86, chaos=50),
        row(id=2, name="A", base_type="A", ilvl=86, chaos=55, listing_count=300),  # more listings
        row(id=3, name="A", base_type="A", ilvl=86, influence="shaper", chaos=300),
        row(id=4, name="A", base_type="A", ilvl=84, influence="hunter+warlord", chaos=900),
        row(id=5, name="B", base_type="B", ilvl=86, listing_count=9),  # too few listings
        row(id=6, name="C", base_type="C", ilvl=None),  # unknown level
        row(id=7, name="D", base_type="D", ilvl=86, corrupted=True),
    ]
    values = economy_sections(economy(base_types=rows))["base_values"]
    assert values == [
        {"base": "A", "min_ilvl": 86, "influence": None, "chaos": 55.0},
        {"base": "A", "min_ilvl": 86, "influence": "shaper", "chaos": 300.0},
    ]


def test_base_values_cap_never_cuts_a_group_and_plain_comes_first(monkeypatch):
    monkeypatch.setattr("backend.economy.daily.MAX_BASE_VALUES", 5)
    rows = [
        row(id=1, name="P", base_type="P", ilvl=82, chaos=90),  # dear 82 plain line
        row(id=2, name="P", base_type="P", ilvl=86, chaos=2),  # cheap 86 plain line
        row(id=3, name="S", base_type="S", ilvl=84, influence="shaper", chaos=900),
        row(id=4, name="S", base_type="S", ilvl=86, influence="shaper", chaos=950),
        row(id=5, name="E", base_type="E", ilvl=84, influence="elder", chaos=500),
        row(id=6, name="E", base_type="E", ilvl=86, influence="elder", chaos=600),
        row(id=7, name="Q", base_type="Q", ilvl=84, chaos=3),
    ]
    values = economy_sections(economy(base_types=rows))["base_values"]
    got = [(v["base"], v["min_ilvl"], v["influence"]) for v in values]
    assert got == [
        ("P", 82, None),
        ("P", 86, None),
        ("Q", 84, None),
        ("S", 84, "shaper"),
        ("S", 86, "shaper"),
    ]  # fmt: skip  (the elder group would cut: left out whole)


def test_base_values_default_cap_is_ten_thousand():
    from backend.economy.daily import MAX_BASE_VALUES

    assert MAX_BASE_VALUES == 10_000


def test_special_prices_rules():
    uniques = [
        row(id=1, name="Kaom", base_type="Plate", links=6, chaos=210),
        row(id=2, name="Kaom", base_type="Plate", links=None, chaos=35, variant="v"),  # lowest
        row(id=3, name="Cheap", base_type="Robe", chaos=0.4),
        row(id=4, name="Rare Thing", base_type="Ring", chaos=800, listing_count=9),
    ]
    clusters = [
        row(
            id=5, name="Large Cluster Jewel", base_type="Large Cluster Jewel", variant="8", chaos=30
        ),
        row(
            id=6, name="Large Cluster Jewel", base_type="Large Cluster Jewel", variant="12", chaos=6
        ),
    ]
    out = economy_sections(economy(uniques=uniques, cluster_jewels=clusters))
    assert out["special_prices"] == [
        {"kind": "unique", "name": "Kaom", "base": "Plate", "variant": "v", "links": None,
         "chaos": 35.0},
        {"kind": "cluster_jewel", "name": "Large Cluster Jewel", "base": "Large Cluster Jewel",
         "variant": "12", "links": None, "chaos": 6.0},
        {"kind": "cluster_jewel", "name": "Large Cluster Jewel", "base": "Large Cluster Jewel",
         "variant": "8", "links": None, "chaos": 30.0},
    ]  # fmt: skip
    assert out["currency"] == {"divine_chaos": 200.0}


def test_special_price_is_dropped_when_the_lowest_listed_line_is_under_one_chaos():
    uniques = [
        row(id=1, name="Cheap", base_type="Ring", links=None, chaos=0.5),
        row(id=2, name="Cheap", base_type="Ring", links=5, chaos=4),
    ]
    assert economy_sections(economy(uniques=uniques))["special_prices"] == []


def test_cluster_jewels_are_kept_per_variant():
    clusters = [
        row(id=1, name="L", base_type="L", variant="8 passives", chaos=30),
        row(id=2, name="L", base_type="L", variant="12 passives", chaos=6),
    ]
    out = economy_sections(economy(cluster_jewels=clusters))["special_prices"]
    assert sorted(p["variant"] for p in out) == ["12 passives", "8 passives"]


def test_no_economy_leaves_the_sections_alone():
    assert economy_sections(None) == {}
    assert "currency" not in economy_sections(economy(divine_chaos=None))


# ---------------------------------------------------------------- database


@pytest.fixture
def session_scope(test_engine: Engine):
    @contextmanager
    def scope():
        with Session(test_engine) as s:
            try:
                yield s
                s.commit()
            except Exception:
                s.rollback()
                raise

    with scope() as s:
        s.execute(delete(EconomyItem).where(EconomyItem.league == LEAGUE))
        s.execute(delete(EconomyRate).where(EconomyRate.league == LEAGUE))
    yield scope
    with scope() as s:
        s.execute(delete(EconomyItem).where(EconomyItem.league == LEAGUE))
        s.execute(delete(EconomyRate).where(EconomyRate.league == LEAGUE))
        s.execute(delete(AggRun).where(AggRun.league_id == LEAGUE))
        s.execute(delete(League).where(League.id == LEAGUE))


@pytest.mark.db
def test_run_economy_stores_and_is_idempotent(session_scope, tmp_path):
    _, sleep = sleeps()
    result = run_economy(session_scope, LEAGUE, tmp_path, Net().client(), now=NOW, sleep=sleep)
    assert result.ok and result.stored["BaseType"] == 11 and result.stored["Currency"] == 5
    run_economy(session_scope, LEAGUE, tmp_path, None, now=NOW)  # cache only, same rows
    with session_scope() as s:
        count = s.query(EconomyItem).filter_by(league=LEAGUE, kind="BaseType").count()
        rate = s.get(EconomyRate, (LEAGUE, date(2026, 12, 20)))
        divine, chaos_rate = rate.divine_chaos, rate.rates["Chaos Orb"]
        row = (
            s.query(EconomyItem)
            .filter_by(league=LEAGUE, variant="Shaper", ilvl=86, name="Stygian Vise")
            .one()
        )
        shaper = (row.ilvl, row.influence, row.base_type)
    assert count == 11 and divine == pytest.approx(229.83, abs=0.01) and chaos_rate == 1.0
    assert shaper == (86, "shaper", "Stygian Vise")


@pytest.mark.db
def test_load_economy_uses_newest_day_up_to_the_run_date(session_scope, tmp_path):
    _, sleep = sleeps()
    run_economy(session_scope, LEAGUE, tmp_path, Net().client(), now=NOW, sleep=sleep)
    with session_scope() as s:
        assert load_economy(s, LEAGUE, date(2026, 12, 19)) is None  # nothing on or before
        data = load_economy(s, LEAGUE, date(2026, 12, 22))
        assert (
            data is not None
            and data.divine_chaos == pytest.approx(229.83, abs=0.01)
            and len(data.base_types) == 11
        )
        assert len(data.uniques) == 10 and len(data.cluster_jewels) == 3
        assert (
            load_economy(s, LEAGUE, date(2026, 12, 20) + timedelta(days=MAX_AGE_DAYS + 1)) is None
        )


@pytest.mark.db
def test_failed_download_builds_from_the_previous_day(session_scope, tmp_path):
    _, sleep = sleeps()
    run_economy(session_scope, LEAGUE, tmp_path, Net().client(), now=NOW, sleep=sleep)
    bad = Net(fail=set(ALL_TYPES), status=503)
    result = run_economy(
        session_scope, LEAGUE, tmp_path, bad.client(), now=NOW + timedelta(days=1), sleep=sleep
    )
    assert len(result.fetch.failed) == 8 and result.ok  # the previous day's cache is stored again
    with session_scope() as s:
        data = load_economy(s, LEAGUE, date(2026, 12, 21))
        assert data is not None and len(data.base_types) == 11


@pytest.mark.db
def test_daily_file_with_economy_validates(session_scope, tmp_path):
    from backend.aggregation import AggParams, compute_aggregates
    from backend.aggregation.store import params_json, write_result
    from backend.tests.test_aggregation import char, natural, ring
    from backend.tests.test_snapshot_daily import PARAMS, run_data  # noqa: F401

    _, sleep = sleeps()
    run_economy(session_scope, LEAGUE, tmp_path, Net().client(), now=NOW, sleep=sleep)
    chars = [char(f"c{i}", f"acc{i}") for i in range(30)]
    items = [ring(f"c{i}", f"acc{i}", "life") for i in range(30)]
    result = compute_aggregates(chars, items, natural(life=0.2), AggParams())
    with session_scope() as s:
        s.add(League(id=LEAGUE, realm="pc"))
        s.flush()
        run = AggRun(
            league_id=LEAGUE, run_date=date(2026, 12, 20), status="complete", patch="3.30.0.4.3",
            characters_used=30, accounts_used=30, oldest_gear_days=1.5,
            params=params_json(AggParams(), result),
        )  # fmt: skip
        s.add(run)
        s.flush()
        write_result(s, run, result)
        built = build_daily_from_run(s, run.id, "3.30.0.4.3")
    doc = built.document
    assert_valid(doc, "daily")
    Daily.model_validate(doc)
    assert doc["currency"] == {"divine_chaos": 229.83}
    bases = {(b["base"], b["min_ilvl"], b["influence"]): b["chaos"] for b in doc["base_values"]}
    assert bases[("Stygian Vise", 86, "shaper")] == 320.0
    assert bases[("Stygian Vise", 86, None)] == 45.0
    assert ("Stygian Vise", 84, "elder") not in bases  # 8 listings
    assert ("Vaal Regalia", 84, None) not in bases  # unknown variant: no ilvl
    assert not any(
        b["base"] == "Hubris Circlet" and b["influence"] is None for b in doc["base_values"]
    )
    specials = {(p["name"], p["base"]): p for p in doc["special_prices"] if p["kind"] == "unique"}
    assert specials["Kaom's Heart", "Glorious Plate"]["chaos"] == 35.0
    assert ("Cheap Shirt", "Simple Robe") not in specials
    assert specials["Watcher's Eye", "Prismatic Jewel"]["variant"] == "Haste"
    clusters = {
        p["variant"]: p["chaos"] for p in doc["special_prices"] if p["kind"] == "cluster_jewel"
    }
    assert clusters == {"12 passives": 6.0, "8 passives": 30.0}


@pytest.mark.db
def test_step_never_raises(session_scope, tmp_path):
    settings = SimpleNamespace(data_dir=None, contact_email=None, project_url=None)
    assert run_economy_step(session_scope, LEAGUE, settings) is False
    settings.data_dir = tmp_path  # no project URL: cache only, nothing cached
    assert run_economy_step(session_scope, LEAGUE, settings) is False

    def broken():
        raise RuntimeError("db down")

    assert run_economy_step(broken, LEAGUE, settings) is False


def test_pipeline_runs_the_economy_step_before_the_build_and_survives_its_failure():
    from backend.pipeline import EXIT_OK, run_pipeline
    from backend.tests.test_pipeline import DAY, make_steps

    steps, calls, alerts, _ = make_steps(economy=lambda league: calls.append(f"economy {league}"))
    assert run_pipeline("Covens", DAY, steps) == EXIT_OK
    assert calls.index("economy Covens") == calls.index("build_daily") - 1

    def broken(league):
        raise RuntimeError("poe.ninja is down")

    steps, calls, alerts, _ = make_steps(economy=broken)
    assert run_pipeline("Covens", DAY, steps) == EXIT_OK
    assert "publish key=live-key" in calls and alerts == []


def test_cache_keeps_only_the_newest_seven_days(tmp_path):
    _, sleep = sleeps()
    for day in range(10):
        fetch_league(tmp_path, LEAGUE, Net().client(), now=NOW + timedelta(days=day), sleep=sleep)
    days = sorted(p.name for p in league_dir(tmp_path, LEAGUE).iterdir() if p.is_dir())
    assert days == [f"2026-12-{d}" for d in range(23, 30)]


def test_pacing_is_per_request_start_and_includes_retries(tmp_path):
    clock = [0.0]
    starts: list[float] = []

    def handler(request):
        starts.append(clock[0])
        clock[0] += 0.3  # a request takes 0.3 s
        return (
            httpx.Response(500)
            if len(starts) == 2
            else httpx.Response(200, json=fixture(request.url.params["type"]))
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetch_league(
        tmp_path, LEAGUE, client, now=NOW,
        sleep=lambda s: clock.__setitem__(0, clock[0] + s), monotonic=lambda: clock[0],
        types=("Currency", "BaseType", "UniqueWeapon"),
    )  # fmt: skip
    # Currency, BaseType (500), retry of BaseType, UniqueWeapon
    assert len(starts) == 4
    assert all(b - a >= 1.0 - 1e-9 for a, b in zip(starts, starts[1:], strict=False))


def test_4xx_is_not_retried_but_5xx_is(tmp_path):
    for status, expected in ((404, 1), (503, 2)):
        net = Net(fail={"Currency"}, status=status)
        sleep = sleeps()[1]
        folder = tmp_path / str(status)
        fetch_league(folder, LEAGUE, net.client(), now=NOW, sleep=sleep, types=("Currency",))
        assert len(net.requests) == expected


def test_a_cache_write_error_fails_only_that_type(tmp_path, monkeypatch):
    import backend.economy.download as dl

    real = dl._write_atomic

    def flaky(path, text):
        if path.name == "BaseType.json":
            raise OSError("disk full")
        real(path, text)

    monkeypatch.setattr(dl, "_write_atomic", flaky)
    result = fetch_league(tmp_path, LEAGUE, Net().client(), now=NOW, sleep=sleeps()[1])
    assert result.failed == ["BaseType"] and "Currency" in result.downloaded


@pytest.mark.db
def test_rows_older_than_30_days_are_pruned(session_scope, tmp_path):
    from backend.economy.parse import CurrencyRates
    from backend.economy.store import prune_db, store_rates

    with session_scope() as s:
        store_rates(s, LEAGUE, date(2026, 11, 1), CurrencyRates(200.0, {}))
        store_rates(s, LEAGUE, date(2026, 12, 15), CurrencyRates(210.0, {}))
        s.add(EconomyItem(league=LEAGUE, day=date(2026, 11, 1), kind="BaseType", name="x", chaos=1))
        prune_db(s, LEAGUE, date(2026, 12, 20))
    with session_scope() as s:
        assert s.query(EconomyRate).filter_by(league=LEAGUE).count() == 1
        assert s.query(EconomyItem).filter_by(league=LEAGUE).count() == 0


@pytest.mark.db
def test_a_broken_economy_read_builds_the_daily_file_without_prices(
    session_scope, tmp_path, monkeypatch
):
    from sqlalchemy.exc import ProgrammingError

    import backend.snapshot.build_daily as bd

    def boom(*args):
        raise ProgrammingError("select", {}, Exception("no table"))

    monkeypatch.setattr(bd, "load_economy", boom)
    from backend.aggregation import AggParams, compute_aggregates
    from backend.aggregation.store import params_json, write_result
    from backend.tests.test_aggregation import char, natural, ring

    chars = [char(f"c{i}", f"acc{i}") for i in range(30)]
    items = [ring(f"c{i}", f"acc{i}", "life") for i in range(30)]
    result = compute_aggregates(chars, items, natural(life=0.2), AggParams())
    with session_scope() as s:
        s.add(League(id=LEAGUE, realm="pc"))
        s.flush()
        run = AggRun(
            league_id=LEAGUE, run_date=date(2026, 12, 20), status="complete", patch="3.30.0.4.3",
            characters_used=30, accounts_used=30, oldest_gear_days=1.5,
            params=params_json(AggParams(), result),
        )  # fmt: skip
        s.add(run)
        s.flush()
        write_result(s, run, result)
        built = build_daily_from_run(s, run.id, "3.30.0.4.3")
    assert built.document["base_values"] == [] and "currency" not in built.document

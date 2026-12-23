"""Validation tests: hand-checked metrics, label rules, split, tuning, leakage, fallback, DB."""

import copy
import gzip
import hashlib
import json
import math
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from backend.validation import evaluate as ev
from backend.validation.currency import to_chaos
from backend.validation.metrics import (
    keep_precision,
    missed_value_rate,
    ndcg_at_k,
    percentile,
    spearman,
    top_flags,
)

ROOT = Path(__file__).resolve().parents[3]
FIX = ROOT / "shared" / "fixtures"
PATCH = json.loads((FIX / "snapshot" / "patch.json").read_text(encoding="utf-8"))
DAILY = json.loads((FIX / "snapshot" / "daily.json").read_text(encoding="utf-8"))
E1 = json.loads((FIX / "golden" / "001-ring-keep-life-attack" / "expected.json").read_text("utf-8"))
E4 = json.loads((FIX / "golden" / "004-boots-no-buyer" / "expected.json").read_text("utf-8"))


# ---------------------------------------------------------------- metrics (hand-checked)


def test_percentile_is_linear():
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([10], 99) == 10
    assert percentile([1, 2, 3, 4, 5], 75) == 4
    assert percentile([0, 10], 99) == pytest.approx(9.9)


def test_spearman():
    assert spearman([1, 2, 3], [10, 20, 30]) == pytest.approx(1)
    assert spearman([1, 2, 3], [3, 2, 1]) == pytest.approx(-1)
    # ranks (1, 2.5, 2.5) vs (1, 2, 3): r = 0.5 / sqrt(1.5 * 2) ... computed by hand below
    r = spearman([1, 2, 2], [1, 2, 3])
    assert r == pytest.approx(0.8660254, abs=1e-6)
    assert spearman([1, 1, 1], [1, 2, 3]) is None and spearman([1], [1]) is None


def test_ndcg_at_k():
    got = ndcg_at_k([3, 2, 1], [1, 3, 2], k=20)
    dcg = 1 + 3 / math.log2(3) + 2 / 2
    ideal = 3 + 2 / math.log2(3) + 1 / 2
    assert got == pytest.approx(dcg / ideal)
    assert ndcg_at_k([1, 2], [5, 3]) == pytest.approx(
        (3 + 5 / math.log2(3)) / (5 + 3 / math.log2(3))
    )
    assert ndcg_at_k([1, 2], [0, 0]) is None
    # only the top k count
    assert ndcg_at_k([3, 2, 1], [1, 1, 100], k=2) == pytest.approx(
        (1 + 1 / math.log2(3)) / (100 + 1 / math.log2(3))
    )


def test_keep_precision_and_missed_value_rate_with_weights():
    labels = [100, 5, 50, 80]
    weights = [1, 1, 2, 1]
    keep = [True, True, True, False]
    # flagged weights 1+1+2 = 4; worth >= 50: items 0 (1) and 2 (2) = 3
    assert keep_precision(keep, labels, weights, 50) == pytest.approx(3 / 4)
    assert keep_precision([False] * 4, labels, weights, 50) is None
    nb = [False, True, False, True]
    # worth > 50: items 0 and 3 (weight 1 + 1); item 3 is NO BUYER
    assert missed_value_rate(nb, labels, weights, 50) == pytest.approx(1 / 2)
    assert missed_value_rate(nb, labels, weights, 1000) == 0.0


def test_top_flags_shares_credit_inside_a_tied_boundary_group():
    assert top_flags([1, 3, 3, 2], 2, highest=True) == [0, 1, 1, 0]
    assert top_flags([1, 3, 3, 2], 1, highest=True) == [0, 0.5, 0.5, 0]  # the 3s share one flag
    assert top_flags([1, 3, 3, 2], 1, highest=False) == [1, 0, 0, 0]
    assert top_flags([2, 2, 2, 2], 1, highest=True) == [0.25] * 4
    assert top_flags([1, 2], 0, highest=True) == [0, 0]
    assert top_flags([1, 2], 5, highest=True) == [1, 1]
    # fractional flags feed the metrics: half of the tied pair is worth 100, half is worth 1
    flags = top_flags([5, 5, 0], 1, highest=True)
    assert keep_precision(flags, [100, 1, 1], [1, 1, 1], 50) == pytest.approx(0.5)


# ---------------------------------------------------------------- currency and labels


def test_to_chaos():
    rates = {"Divine Orb": 200.0, "Exalted Orb": 1.5, "Orb of Alchemy": 0.2, "Foo Orb": 7.0}
    assert to_chaos(3, "chaos", rates) == 3
    assert to_chaos(2, "divine", rates) == 400
    assert to_chaos(10, "exalted", rates) == 15
    assert to_chaos(5, "alch", rates) == 1.0
    assert to_chaos(1, "foo", rates) == 7.0  # slug of a rate name ("foo-orb")
    assert to_chaos(1, "mirror", rates) is None  # no rate
    assert to_chaos(1, "aegis", rates) is None
    assert to_chaos(1, "unknowncurrency", rates) is None
    assert to_chaos(0, "chaos", rates) is None and to_chaos(1, "divine", None) is None
    assert to_chaos("5", "chaos", rates) is None


T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def raw(i, *, price=50, currency="chaos", indexed=None, delisted=None, first=T0, cls="Ring"):
    return ev.RawListing(
        f"id{i}", cls, first, first - timedelta(hours=1) if indexed is None else indexed,
        delisted, price, currency, {"kind": "A"},
    )  # fmt: skip


def test_label_rules():
    rates = {"Divine Orb": 200.0}
    rows = [
        raw(1),  # kept
        raw(2, indexed=T0 - timedelta(hours=49)),  # listed too long before first seen
        raw(3, price=1),  # dump
        raw(4, price=0.5),  # dump
        raw(5, currency="divine", price=2),  # 400 chaos
        raw(6, currency="mystery"),  # unknown currency
        raw(7, delisted=T0 + timedelta(hours=30)),  # sold by the next night: weight 2
        raw(8, delisted=T0 + timedelta(hours=37)),  # delisted later: weight 1
        ev.RawListing("id9", "Ring", T0, None, None, 50, "chaos", {}),  # no indexed time
    ]
    out, dropped = ev.label_listings(rows, lambda day: rates)
    # weights 1, 1, 2, 1 (id7 sold) are scaled to mean 1: divide by 1.25
    got = {x.id: (x.price, round(x.weight, 6)) for x in out}
    assert got == {"id1": (50, 0.8), "id5": (400, 0.8), "id7": (50, 1.6), "id8": (50, 0.8)}
    assert dropped == {"not_fresh": 2, "dump": 2, "no_price": 1}
    out, dropped = ev.label_listings([raw(1, currency="divine")], lambda day: None)
    assert out == [] and dropped == {"no_price": 1}


def test_label_uses_the_first_price_and_weights_by_bucket_inclusion():
    rates = {"Divine Orb": 200.0}

    def row(i, **kw):
        base = dict(first_price_amount=None, first_price_currency=None, bucket_total=None,
                    bucket_sampled=None)  # fmt: skip
        return ev.RawListing(
            f"id{i}", kw.pop("cls", "Ring"), T0, T0 - timedelta(hours=1), kw.pop("delisted", None),
            50, "chaos", {}, **{**base, **kw},
        )  # fmt: skip

    rows = [
        row(1, first_price_amount=2, first_price_currency="divine"),  # label 400, not 50
        row(2, first_price_amount=2),  # a half-filled pair is ignored: current price
        row(3, bucket_total=100, bucket_sampled=20),  # inclusion 5
        row(4, bucket_total=10, bucket_sampled=20),  # a sample bigger than the total: 1
        row(5, bucket_total=100, bucket_sampled=0),  # no sample count: 1
        row(6, cls="Boots", bucket_total=40, bucket_sampled=10, delisted=T0 + timedelta(hours=2)),
    ]
    out, _ = ev.label_listings(rows, lambda day: rates)
    by_id = {x.id: x for x in out}
    assert by_id["id1"].price == 400 and by_id["id2"].price == 50
    # Ring weights 1, 1, 5, 1, 1 scaled to mean 1; a lone Boots listing is its own mean
    mean = (1 + 1 + 5 + 1 + 1) / 5
    assert by_id["id3"].weight == pytest.approx(5 / mean)
    assert by_id["id1"].weight == pytest.approx(1 / mean)
    assert by_id["id6"].weight == pytest.approx(1.0)
    assert sum(x.weight for x in out if x.item_class == "Ring") == pytest.approx(5)
    # inclusion and the sold weight multiply before the scaling
    out, _ = ev.label_listings(
        [row(7, bucket_total=40, bucket_sampled=10, delisted=T0 + timedelta(hours=2)), row(8)],
        lambda day: rates,
    )
    assert out[0].weight / out[1].weight == pytest.approx(8)


def test_split_days_gives_early_days_to_tuning():
    days = [date(2026, 12, d) for d in range(1, 11)]
    tune, test = ev.split_days(days[::-1] + days)
    assert tune == days[:6] and test == days[6:]
    assert ev.split_days(days[:3]) == (days[:1], days[1:3])
    assert ev.split_days(days[:2]) == (days[:1], days[1:2])


# ---------------------------------------------------------------- the evaluation


def _mod(template, stat, family=None):
    mod = {k: v for k, v in template.items() if k != "qualifies"}
    return {**mod, "stat_ids": [stat], "family": family}


EXPLICIT = [m for m in E1["mods"] if m["source"] == "explicit"]
CLEAN = [{k: v for k, v in m.items() if k != "qualifies"} for m in E4["mods"]]
PARSED = {
    "A": EXPLICIT[:3],  # life + two resistances: KEEP, fit 0.6087
    "B": EXPLICIT[:1],  # life only: PRICE CHECK (partial), fit 0.2609
    "C": CLEAN,  # no counted core mod: fit 0.1053, NO BUYER at price_check_fit 0.15 and up
    # high observed shares, never a core mod of a build (no family): NO BUYER, fit 0
    "D": [
        _mod(EXPLICIT[0], "elemental_damage_with_attack_skills_+%"),
        _mod(EXPLICIT[0], "accuracy_rating"),
        _mod(EXPLICIT[0], "base_maximum_energy_shield"),
    ],
}


def normalise(item):
    kind = item["kind"]
    if kind == "UNIQUE":
        return {"item": {**E1["item"], "rarity": "Unique"}, "mods": [], "unrecognised": []}
    return {
        "item": copy.deepcopy(E1["item"]),
        "mods": copy.deepcopy(PARSED[kind]),
        "unrecognised": [],
    }


def daily_for(day):
    return (day - timedelta(days=1), DAILY)


def synthetic(days=10, price_of=None, per_day=None):
    """Ring listings: per day 20 A, 10 B, 20 C, 20 D; ids are hashes (no order by kind)."""
    per_day = per_day or {"A": 20, "B": 10, "C": 20, "D": 20}
    default = {"A": lambda i: 40 + i % 20, "B": lambda i: 8 + i % 8, "C": lambda i: 2 + i % 5,
               "D": lambda i: 2 + i % 5}  # fmt: skip
    price_of = price_of or default
    rows = []
    for d in range(days):
        day = date(2026, 12, 1) + timedelta(days=d)
        for kind, n in per_day.items():
            for i in range(n):
                uid = hashlib.md5(f"{day}{kind}{i}".encode()).hexdigest()
                price = price_of[kind](i) if isinstance(price_of, dict) else price_of(kind, i, day)
                rows.append(ev.Labelled(uid, "Ring", day, float(price), 1.0, {"kind": kind}))
    return rows


def run(rows, **kw):
    return ev.evaluate(rows, patch=PATCH, normalise=normalise, daily_for=daily_for, **kw)


def test_a_good_class_is_validated_and_beats_both_baselines():
    result = run(synthetic())
    ring = result.classes["Ring"]
    assert ring.status == "validated", ring.reason
    assert ring.thresholds == {
        "keep_fit": 0.35,
        "price_check_fit": 0.0,
        "min_build_accounts": 100,
        "craftable_discount": 0.0,
        "base_value_min_chaos": 10.0,
        "base_value_min_ilvl": 84,
    }  # fmt: skip  (ties in precision: lower keep_fit, then lower price_check_fit)
    assert result.passed == {"Ring": ring.thresholds}
    assert ring.test["keep_precision"] > ring.baselines["observed_share_sum"]["keep_precision"]
    assert ring.test["keep_precision"] > ring.baselines["mod_count"]["keep_precision"]
    assert ring.test["missed_value_rate"] == 0.0
    assert ring.test["spearman"] > 0.5 and ring.test["ndcg_at_20"] > 0.5
    assert len(result.tune_days) == 6 and len(result.test_days) == 4
    assert len(ring.grid) == len(ev.KEEP_FIT_GRID) * len(ev.PRICE_CHECK_FIT_GRID)


def test_x_and_cutoff_come_from_the_tune_window_only():
    rows = synthetic()
    ring = run(rows).classes["Ring"]
    tune_prices = sorted(r.price for r in rows if r.day < date(2026, 12, 7))
    assert ring.cutoff_chaos == pytest.approx(percentile(tune_prices, 99))
    kept = [p for p in tune_prices if p <= ring.cutoff_chaos]
    assert ring.x_chaos == pytest.approx(percentile(kept, 75))


def test_thresholds_never_depend_on_the_test_window():
    base = run(synthetic()).classes["Ring"]

    # Wreck the test window: A items become worthless and C items very dear.
    def tampered(kind, i, day):
        late = day >= date(2026, 12, 7)
        if kind == "A":
            return 3 if late else 40 + i % 20
        if kind == "C":
            return 500 if late else 2 + i % 5
        return {"B": 8 + i % 8, "D": 2 + i % 5}[kind]

    other = run(synthetic(price_of=tampered)).classes["Ring"]
    for attr in ("x_chaos", "cutoff_chaos", "tune", "grid", "tune_samples"):
        assert getattr(other, attr) == getattr(base, attr), attr
    assert base.status == "validated" and other.status == "failed"
    assert other.thresholds is None  # a failed class carries no thresholds


def test_a_class_that_cannot_keep_missed_value_low_gets_no_thresholds():
    # D items (always NO BUYER) are as dear as A: more than 10 % of the valuable items are missed.
    def dear_d(kind, i, day):
        return {"A": 40 + i % 20, "B": 8 + i % 8, "C": 2 + i % 5, "D": 45 + i % 20}[kind]

    result = run(synthetic(price_of=dear_d))
    ring = result.classes["Ring"]
    assert ring.status == "failed" and "missed-value rate" in ring.reason
    assert ring.thresholds is None and result.passed == {}
    assert all(not g["eligible"] for g in ring.grid)


def test_a_class_that_does_not_beat_the_baseline_fails():
    # Everything is worth the same: KEEP precision cannot beat a baseline.
    result = run(synthetic(price_of=lambda kind, i, day: 10 + i % 3))
    assert result.classes["Ring"].status == "failed"
    assert result.passed == {}


def test_not_enough_data():
    assert not run(synthetic(days=2)).enough_data
    few = run(synthetic(per_day={"A": 5, "B": 2, "C": 5, "D": 5}))  # 170 listings < 200
    assert few.enough_data and few.classes["Ring"].status == "not_enough_data"
    assert few.passed == {}


def test_items_the_engine_does_not_score_are_left_out():
    rows = synthetic() + [
        ev.Labelled(f"u{i}", "Ring", date(2026, 12, 1 + i % 10), 5.0, 1.0, {"kind": "UNIQUE"})
        for i in range(50)
    ]
    ring = run(rows).classes["Ring"]
    assert ring.status == "validated"
    assert ring.tune_samples == sum(1 for r in synthetic() if r.day < date(2026, 12, 7)) - sum(
        1 for r in synthetic() if r.day < date(2026, 12, 7) and r.price > ring.cutoff_chaos
    )


def test_listings_whose_class_differs_from_the_stored_class_are_counted_and_skipped():
    def other_class(item):
        parsed = normalise({"kind": "A" if item["kind"] == "X" else item["kind"]})
        if item["kind"] == "X":
            parsed["item"]["item_class"] = "One Hand Sword"
        return parsed

    rows = synthetic() + [
        ev.Labelled(f"x{i}", "Ring", date(2026, 12, 1 + i % 10), 30.0, 1.0, {"kind": "X"})
        for i in range(40)
    ]
    result = ev.evaluate(rows, patch=PATCH, normalise=other_class, daily_for=daily_for)
    assert result.dropped["class_mismatch"] >= 40  # tune window, then the test window too
    assert result.classes["Ring"].status == "validated"


def test_identical_items_are_scored_once_per_snapshot_and_thresholds(monkeypatch):
    calls = []
    real = ev.score_item

    def counting(parsed, patch, daily):
        calls.append(1)
        return real(parsed, patch, daily)

    monkeypatch.setattr(ev, "score_item", counting)
    result = ev.evaluate(
        synthetic(), patch=PATCH, normalise=normalise, daily_for=lambda day: ("same", DAILY)
    )
    # 4 distinct item shapes x 1 snapshot x 15 grid points + the test window at one setting
    assert result.classes["Ring"].status == "validated"
    assert len(calls) <= 4 * 15


def test_the_score_uses_the_snapshot_of_an_earlier_day():
    seen = []

    def spy(day):
        seen.append(day)
        return None  # no snapshot at all

    result = ev.evaluate(synthetic(), patch=PATCH, normalise=normalise, daily_for=spy)
    assert result.classes["Ring"].status == "not_enough_data"  # nothing could be scored
    assert min(seen) == date(2026, 12, 1)


# ---------------------------------------------------------------- database and the daily file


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

    yield scope


LEAGUE = "Valid Test"


def _clean(session):
    from backend.common.models import AggRun, EconomyRate, League
    from backend.crawler.trade_store import trade_listings
    from backend.validation.store import validation_runs

    session.execute(sa.delete(trade_listings).where(trade_listings.c.league == LEAGUE))
    session.execute(sa.delete(validation_runs).where(validation_runs.c.league == LEAGUE))
    session.execute(sa.delete(EconomyRate).where(EconomyRate.league == LEAGUE))
    session.execute(sa.delete(AggRun).where(AggRun.league_id == LEAGUE))
    session.execute(sa.delete(League).where(League.id == LEAGUE))


@pytest.fixture
def clean(session_scope):
    with session_scope() as s:
        _clean(s)
    yield
    with session_scope() as s:
        _clean(s)


def _golden_trade(name):
    path = FIX / "golden" / name / "trade.json"
    return json.loads(path.read_text(encoding="utf-8"))["result"]


def _add_listings(session, n_days, per_day):
    from backend.crawler.trade_store import trade_listings

    result = _golden_trade("001-ring-keep-life-attack")
    stored = {"item": result["item"], "listing": result["listing"]}
    gz = gzip.compress(json.dumps(stored).encode("utf-8"))
    rows = []
    for d in range(n_days):
        first = datetime(2026, 12, 5 + d, 12, tzinfo=UTC)
        for i in range(per_day):
            rows.append(
                dict(
                    id=f"{d}-{i}", league=LEAGUE, item_class="Ring", bucket="b",
                    base_type="Diamond Ring", ilvl=84, price_amount=5 + (i % 40),
                    price_currency="chaos",
                    indexed_at=first - timedelta(hours=2), first_seen=first, last_seen=first,
                    seen_count=1, last_checked=first, item=gz,
                )
            )  # fmt: skip
    session.execute(sa.insert(trade_listings), rows)


def _add_snapshot(session, run_day):
    from backend.aggregation import AggParams, compute_aggregates
    from backend.aggregation.store import params_json, write_result
    from backend.common.models import AggRun, EconomyRate, League
    from backend.tests.test_aggregation import char, natural, ring

    if session.get(League, LEAGUE) is None:
        session.add(League(id=LEAGUE, realm="pc"))
        session.flush()
    chars = [char(f"c{i}", f"acc{i}") for i in range(30)]
    items = [ring(f"c{i}", f"acc{i}", "life") for i in range(30)]
    result = compute_aggregates(chars, items, natural(life=0.2), AggParams())
    run = AggRun(
        league_id=LEAGUE, run_date=run_day, status="complete", patch=PATCH["game_patch"],
        characters_used=30, accounts_used=30, oldest_gear_days=1.5,
        params=params_json(AggParams(), result),
    )  # fmt: skip
    session.add(run)
    session.flush()
    write_result(session, run, result)
    session.add(
        EconomyRate(league=LEAGUE, day=run_day, divine_chaos=200.0, rates={"Divine Orb": 200.0})
    )


@pytest.mark.db
def test_run_validation_stores_nothing_without_enough_data(session_scope, clean):
    from backend.validation.run import run_validation, summary_line
    from backend.validation.store import validation_runs

    with session_scope() as s:
        _add_snapshot(s, date(2026, 12, 4))
        _add_listings(s, n_days=2, per_day=50)
    with session_scope() as s:
        result, run_id, report = run_validation(s, LEAGUE, PATCH)
        count = s.execute(sa.select(sa.func.count()).select_from(validation_runs)).scalar_one()
    assert not result.enough_data and run_id is None and count == 0
    assert "not enough data" in report and "not enough data" in summary_line(LEAGUE, result, None)


@pytest.mark.db
def test_run_validation_end_to_end_with_real_normaliser(session_scope, clean):
    from backend.validation.run import run_validation, summary_line
    from backend.validation.store import newest_run, validation_runs

    with session_scope() as s:
        for day in range(4, 12):
            _add_snapshot(s, date(2026, 12, day))
        _add_listings(s, n_days=6, per_day=60)
    with session_scope() as s:
        result, run_id, report = run_validation(s, LEAGUE, PATCH)
        row = s.execute(sa.select(validation_runs).where(validation_runs.c.id == run_id)).one()
        stored = newest_run(s, LEAGUE, PATCH["game_patch"])
    assert result.enough_data and run_id is not None
    ring = result.classes["Ring"]
    assert ring.tune_samples + ring.test_samples > 0  # listings were normalised and scored
    assert row.listings_used == 360 and len(row.tune_days) == 3 and len(row.test_days) == 3
    assert row.classes["Ring"]["status"] == ring.status
    assert stored is not None and stored.thresholds == result.passed
    assert "# Validation report" in report and "Ring" in report
    assert f"run {run_id}" in summary_line(LEAGUE, result, run_id)


@pytest.mark.db
def test_daily_file_carries_thresholds_of_validated_classes_only(session_scope, clean):
    from sqlalchemy import select

    from backend.common.models import AggRun
    from backend.snapshot.build_daily import build_daily_from_run
    from backend.tests.schema_check import assert_valid
    from backend.validation.store import save_run

    thresholds = {
        "keep_fit": 0.55, "price_check_fit": 0.15, "min_build_accounts": 100,
        "craftable_discount": 0.0, "base_value_min_chaos": 10.0, "base_value_min_ilvl": 84,
    }  # fmt: skip
    with session_scope() as s:
        _add_snapshot(s, date(2026, 12, 20))
        run_id = s.scalars(select(AggRun).where(AggRun.league_id == LEAGUE)).one().id
        plain = build_daily_from_run(s, run_id, PATCH["game_patch"]).document
        assert plain["validated"] is False and "by_item_class" not in plain["params"]["thresholds"]
        save_run(
            s, league=LEAGUE, game_patch="old-patch", listings_used=1, tune_days=[], test_days=[],
            params={}, classes={}, thresholds={"Ring": thresholds},
        )  # fmt: skip
        other_patch = build_daily_from_run(s, run_id, PATCH["game_patch"]).document
        assert other_patch["validated"] is False  # a run made for another game patch is ignored
        save_run(
            s, league=LEAGUE, game_patch=PATCH["game_patch"], listings_used=1, tune_days=[],
            test_days=[], params={}, classes={}, thresholds={"Ring": thresholds},
        )  # fmt: skip
        doc = build_daily_from_run(s, run_id, PATCH["game_patch"]).document
        save_run(
            s, league=LEAGUE, game_patch=PATCH["game_patch"], listings_used=1, tune_days=[],
            test_days=[], params={}, classes={}, thresholds={},
        )  # fmt: skip
        newest_none = build_daily_from_run(s, run_id, PATCH["game_patch"]).document
    assert doc["validated"] is True
    assert doc["params"]["thresholds"]["by_item_class"] == {"Ring": thresholds}
    assert all(v is None for v in doc["params"]["thresholds"]["default"].values())
    assert_valid(doc, "daily")
    assert newest_none["validated"] is False  # the newest run passed nothing


@pytest.mark.db
def test_snapshots_merge_divine_chaos_and_use_only_the_current_patch(session_scope, clean):
    from backend.common.models import AggRun, EconomyRate
    from backend.validation.run import Snapshots

    with session_scope() as s:
        _add_snapshot(s, date(2026, 12, 4))
        s.execute(sa.delete(EconomyRate).where(EconomyRate.league == LEAGUE))
        s.add(EconomyRate(league=LEAGUE, day=date(2026, 12, 4), divine_chaos=210.0, rates=None))
        s.add(
            EconomyRate(league=LEAGUE, day=date(2026, 12, 5), divine_chaos=220.0, rates={"X": 1.0})
        )
        s.flush()
        old = s.scalars(sa.select(AggRun).where(AggRun.league_id == LEAGUE)).one()
        other = AggRun(
            league_id=LEAGUE, run_date=date(2026, 12, 6), status="complete", patch="old-patch",
            params=old.params,
        )  # fmt: skip
        s.add(other)
        s.flush()
        snaps = Snapshots(s, LEAGUE, PATCH["game_patch"])
        assert snaps.rates_for(date(2026, 12, 4)) == {"Divine Orb": 210.0}
        assert snaps.rates_for(date(2026, 12, 5)) == {"X": 1.0, "Divine Orb": 220.0}
        assert snaps.rates_for(date(2026, 12, 20)) is None  # older than 7 days
        assert [run_date for run_date, _ in snaps.runs] == [date(2026, 12, 4)]

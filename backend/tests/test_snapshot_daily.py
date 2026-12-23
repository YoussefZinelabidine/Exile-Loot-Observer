"""Daily-file builder tests: pure from run data, parity with the fixture file, database run."""

import gzip
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from backend.aggregation import AggParams, compute_aggregates
from backend.aggregation.store import params_json, write_result
from backend.common.models import AggRun, League
from backend.common.snapshot_models import Daily
from backend.scoring import score_item
from backend.snapshot.build_daily import build_daily_from_run, read_game_patch, within_budget
from backend.snapshot.daily import RunData, build_daily_document
from backend.snapshot.errors import BuildError
from backend.snapshot.files import build_file
from backend.tests.schema_check import assert_valid
from backend.tests.test_aggregation import char, natural, ring

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "shared" / "fixtures"
FIXTURE_DAILY = json.loads((FIX / "snapshot" / "daily.json").read_text(encoding="utf-8"))
FIXTURE_PATCH = json.loads((FIX / "snapshot" / "patch.json").read_text(encoding="utf-8"))
BUILT_AT = datetime(2026, 11, 29, 4, 0, tzinfo=UTC)
GATE = {"top_fraction": 0.4, "always_top_tiers": 2}
PARAMS = {
    "tier_gate": GATE,
    "lift_cap": 20,
    "min_effective_accounts_own_node": 150,
    "core": {"size": 8, "min_effective_obs": 10},
}
ARCH, ARCH2, SKILL, SKILL2 = (
    "arch:life-attack",
    "arch:es-spell",
    "skill:life-attack-lightning-strike",
    "skill:life-attack-cleave",
)


def node(node_id, level, parent, *, shown=True, low=False, accounts=200, eff=180.0):
    defence, damage = (None, None)
    if level != "all":
        defence, damage = (node_id.split(":")[1].split("-") + [None])[:2]
    return {
        "node_id": node_id, "level": level, "parent_id": parent, "label": node_id.upper(),
        "defence": defence, "damage": damage, "flags": None if level == "all" else [],
        "main_skill": "Cleave" if node_id == SKILL2 else None, "characters": accounts,
        "accounts": accounts, "effective_accounts": eff, "shown_on_own": shown, "low_data": low,
    }  # fmt: skip


def cell(item_class, node_id, weight=123.456, low=False):
    return {
        "item_class": item_class, "node_id": node_id, "items": 300, "accounts": 150,
        "weight_sum": weight, "effective_items": 99.0, "alpha": 20.0, "low_data": low,
    }  # fmt: skip


def mod(item_class, node_id, stat, demand, *, core=False, tier=None, low=None):
    return {
        "item_class": item_class, "node_id": node_id, "stat_id": stat, "items": 5, "weight": 3.0,
        "effective_obs": 12.3456, "p_obs_raw": 0.4, "p_parent": 0.3, "alpha": 20.0,
        "p_obs": 0.4123456789, "p_exp": 0.1, "lift": 4.0, "lift_capped": False, "demand": demand,
        "demand_low": demand / 2 if low is None else low, "core": core, "core_rank": None,
        "demand_tier": tier,
    }  # fmt: skip


def run_data(**over) -> RunData:
    base = {
        "league_id": "Covens", "run_date": date(2026, 11, 29), "status": "complete",
        "patch": "3.30.0.4.3", "characters_used": 8400, "accounts_used": 4000,
        "oldest_gear_days": 6.5432, "ladder_coverage": 0.71234,
        "params": PARAMS,
        "nodes": [
            node("all", "all", None, accounts=4000, eff=3720.0),
            node(ARCH, "archetype", "all"),
            node(ARCH2, "archetype", "all", shown=False, accounts=40, eff=39.0, low=True),
            node(SKILL, "main_skill", ARCH, low=True, accounts=160, eff=151.0),
            node(SKILL2, "main_skill", ARCH2, accounts=170, eff=160.0),  # archetype hidden
        ],
        "node_classes": [
            cell("Ring", "all"), cell("Ring", ARCH, 77.777, low=True), cell("Ring", ARCH2),
            cell("Ring", SKILL), cell("Ring", SKILL2), cell("Amulet", ARCH),
        ],
        "mods": [
            mod("Ring", ARCH, "b_stat", 0.3, core=True, tier="A"),
            mod("Ring", ARCH, "a_stat", 0.3, core=True, tier="S"),  # tie: by stat id
            mod("Ring", ARCH, "z_stat", 0.9, core=True, tier="S"),
            mod("Ring", ARCH, "zero_stat", 0.0),  # zero demand never listed
            mod("Ring", ARCH2, "hidden", 0.5),  # node not published
            mod("Ring", SKILL, "skill_stat", 0.2),
        ],
    }  # fmt: skip
    base.update(over)
    return RunData(**base)


def test_only_nodes_shown_on_their_own_and_all_are_published():
    doc = build_daily_document(run_data(), "3.30.0.4.3", BUILT_AT)
    ids = [n["id"] for n in doc["build_nodes"]]
    assert ids == ["all", ARCH, SKILL2, SKILL]  # all, archetypes, skills by id; ARCH2 is hidden
    assert all(n["shown_on_own"] for n in doc["build_nodes"])
    by_id = {n["id"]: n for n in doc["build_nodes"]}
    assert by_id["all"]["parent"] is None and "flags" not in by_id["all"]
    assert by_id[SKILL]["parent"] == ARCH and by_id[SKILL]["low_data"] is True
    assert by_id[SKILL2]["parent"] == "all"  # its archetype is not published: nearest ancestor
    assert by_id[SKILL2]["main_skill"] == "Cleave" and by_id[ARCH]["flags"] == []
    assert (by_id[ARCH]["defence"], by_id[ARCH]["damage"]) == ("life", "attack")
    assert by_id[ARCH]["effective_accounts"] == 180.0
    assert ARCH2 not in doc["demand"]["Ring"] and "hidden" not in json.dumps(doc)


def test_node_demand_uses_weight_sum_and_the_class_low_data_flag():
    ring_demand = build_daily_document(run_data(), "3.30.0.4.3", BUILT_AT)["demand"]["Ring"]
    assert ring_demand["all"]["effective_items"] == 123.46  # W_b, not the Kish size 99
    assert ring_demand[ARCH]["effective_items"] == 77.78
    assert ring_demand[ARCH]["low_data"] is True and ring_demand["all"]["low_data"] is False
    assert set(build_daily_document(run_data(), "3.30.0.4.3", BUILT_AT)["demand"]) == {
        "Ring",
        "Amulet",
    }


def test_mods_sorted_by_demand_with_core_tier_and_share():
    mods = build_daily_document(run_data(), "3.30.0.4.3", BUILT_AT)["demand"]["Ring"][ARCH]["mods"]
    assert [m["stat_id"] for m in mods] == ["z_stat", "a_stat", "b_stat"]  # demand, then stat id
    assert [m["demand_tier"] for m in mods] == ["S", "S", "A"]
    assert all(m["core"] for m in mods)
    top = mods[0]
    assert top == {
        "stat_id": "z_stat", "core": True, "demand": 0.9, "demand_low": 0.45,
        "share": 0.412346, "effective_obs": 12.35, "demand_tier": "S",
    }  # fmt: skip
    assert (
        build_daily_document(run_data(), "3.30.0.4.3", BUILT_AT)["demand"]["Amulet"][ARCH]["mods"]
        == []
    )


def test_unvalidated_thresholds_params_and_empty_prices():
    doc = build_daily_document(run_data(), "3.30.0.4.3", BUILT_AT)
    assert doc["validated"] is False
    assert doc["params"]["thresholds"] == {
        "default": dict.fromkeys(
            (
                "keep_fit",
                "price_check_fit",
                "min_build_accounts",
                "craftable_discount",
                "base_value_min_chaos",
                "base_value_min_ilvl",
            )
        )  # fmt: skip
    }
    assert doc["params"]["tier_gate"] == GATE
    assert doc["params"]["min_effective_accounts_own_node"] == 150
    assert doc["params"]["core_min_effective_obs"] == 10 and doc["params"]["stale_after_days"] == 3
    assert_valid(doc, "daily")  # the JSON Schema itself, with format checking
    # the own-node and core limits come from the run, not from constants
    other = build_daily_document(
        run_data(
            params={
                **PARAMS,
                "min_effective_accounts_own_node": 99,
                "core": {"min_effective_obs": 7},
            }
        ),
        "3.30.0.4.3",
    )
    assert other["params"]["min_effective_accounts_own_node"] == 99
    assert other["params"]["core_min_effective_obs"] == 7
    assert doc["base_values"] == [] and doc["special_prices"] == []
    assert (doc["league"], doc["patch_ref"], doc["crawl_date"]) == (
        "Covens",
        "3.30.0.4.3",
        "2026-11-29",
    )
    assert doc["built_at"] == "2026-11-29T04:00:00Z"
    assert doc["freshness"] == {
        "characters_used": 8400, "accounts_used": 4000, "oldest_gear_days": 6.54,
        "ladder_coverage": 0.7123,
    }  # fmt: skip


def test_refuses_runs_that_cannot_be_published():
    with pytest.raises(BuildError, match="not complete"):
        build_daily_document(run_data(status="building"), "3.30.0.4.3")
    with pytest.raises(BuildError, match="aggregated for patch"):
        build_daily_document(run_data(), "3.31.0.0.1")
    with pytest.raises(BuildError, match="tier_gate"):
        build_daily_document(run_data(params={}), "3.30.0.4.3")
    with pytest.raises(BuildError, match="min_effective_accounts_own_node"):
        build_daily_document(run_data(params={"tier_gate": GATE}), "3.30.0.4.3")
    with pytest.raises(BuildError, match="'all' node"):
        build_daily_document(run_data(nodes=[node(ARCH, "archetype", "all")]), "3.30.0.4.3")
    # a run without a recorded patch accepts the given one; no freshness numbers default to 0
    loose = build_daily_document(
        run_data(patch=None, oldest_gear_days=None, ladder_coverage=None), "3.30.0.4.3"
    )
    assert (
        loose["freshness"]["oldest_gear_days"] == 0 and "ladder_coverage" not in loose["freshness"]
    )


def test_valid_reproducible_file_with_sizes():
    doc = build_daily_document(run_data(), "3.30.0.4.3", BUILT_AT)
    built = build_file("daily-2026-11-29", doc, Daily, "daily file")
    again = build_file("daily-2026-11-29", doc, Daily, "daily file")
    assert built.data == again.data and built.data[4:8] == b"\x00\x00\x00\x00"
    raw = gzip.decompress(built.data)
    assert (
        built.uncompressed_bytes
        == len(raw)
        == len(json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode())
    )
    assert within_budget(built)
    bad = {**doc, "validated": "maybe"}
    with pytest.raises(BuildError, match="validated"):
        build_file("x", bad, Daily, "daily file")


def test_an_over_budget_daily_file_is_not_written(tmp_path, monkeypatch, capsys):
    import contextlib

    from backend.snapshot import build_daily
    from backend.snapshot.files import BuiltFile

    big = BuiltFile("daily-x.json.gz", b"x", "0" * 64, "1" * 64, 600_000, 2_000_000, {})
    monkeypatch.setattr(build_daily, "build_daily_from_run", lambda *a, **k: big)
    monkeypatch.setattr(build_daily, "read_game_patch", lambda path: "3.30.0.4.3")
    monkeypatch.setattr("backend.common.db.session_scope", lambda: contextlib.nullcontext())
    out = tmp_path / "out"
    code = build_daily.main(["--run", "1", "--patch", "p.json.gz", "--out", str(out)])
    assert code == 3 and not out.exists()
    assert "OVER the" in capsys.readouterr().err
    fine = BuiltFile("daily-2026-11-29-aaaaaaaa.json.gz", b"x", "0" * 64, "1" * 64, 1000, 2000, {})
    monkeypatch.setattr(build_daily, "build_daily_from_run", lambda *a, **k: fine)
    assert build_daily.main(["--run", "1", "--patch", "p.json.gz", "--out", str(out)]) == 0
    assert (out / "daily-2026-11-29-aaaaaaaa.json.gz").exists()


def test_read_game_patch(tmp_path):
    plain = tmp_path / "patch.json"
    plain.write_text(json.dumps({"game_patch": "3.30.0.4.3"}), encoding="utf-8")
    zipped = tmp_path / "patch.json.gz"
    zipped.write_bytes(gzip.compress(plain.read_bytes(), mtime=0))
    assert read_game_patch(plain) == read_game_patch(zipped) == "3.30.0.4.3"
    plain.write_text("[]", encoding="utf-8")
    with pytest.raises(BuildError, match="not a patch file"):
        read_game_patch(plain)
    with pytest.raises(BuildError, match="cannot read"):
        read_game_patch(tmp_path / "missing.json")


# ---------------------------------------------------------------- parity with the fixture daily


def fixture_run() -> RunData:
    """The fixture daily file turned back into aggregation rows."""
    nodes = [
        {
            "node_id": n["id"],
            "level": n["level"],
            "parent_id": n["parent"],
            "label": n["label"],
            "defence": n.get("defence"),
            "damage": n.get("damage"),
            "flags": n.get("flags"),
            "main_skill": n.get("main_skill"),
            "characters": n["accounts"],
            "accounts": n["accounts"],
            "effective_accounts": n["effective_accounts"],
            "shown_on_own": n["shown_on_own"],
            "low_data": n["low_data"],
        }  # fmt: skip
        for n in FIXTURE_DAILY["build_nodes"]
    ]
    classes, mods = [], []
    for item_class, by_node in FIXTURE_DAILY["demand"].items():
        for node_id, nd in by_node.items():
            classes.append(cell(item_class, node_id, nd["effective_items"]))
            for m in nd["mods"]:
                row = mod(
                    item_class,
                    node_id,
                    m["stat_id"],
                    m["demand"],
                    core=m["core"],
                    tier=m["demand_tier"],
                )
                row.update(
                    demand_low=m["demand_low"], p_obs=m["share"], effective_obs=m["effective_obs"]
                )
                mods.append(row)
    return run_data(
        patch=FIXTURE_DAILY["patch_ref"], league_id=FIXTURE_DAILY["league"], nodes=nodes,
        node_classes=classes, mods=mods,
        params={**PARAMS, "tier_gate": FIXTURE_DAILY["params"]["tier_gate"]},
    )  # fmt: skip


def test_rebuilding_the_fixture_daily_gives_the_same_demand_for_shown_nodes():
    doc = build_daily_document(fixture_run(), FIXTURE_DAILY["patch_ref"], BUILT_AT)
    shown = {n["id"] for n in FIXTURE_DAILY["build_nodes"] if n["shown_on_own"]}
    assert {n["id"] for n in doc["build_nodes"]} == shown
    for item_class, by_node in FIXTURE_DAILY["demand"].items():
        for node_id, expected in by_node.items():
            if node_id not in shown:
                assert node_id not in doc["demand"].get(item_class, {})
                continue
            got = doc["demand"][item_class][node_id]
            assert got["effective_items"] == pytest.approx(expected["effective_items"], abs=0.01)
            demands = [m["demand"] for m in got["mods"]]
            assert demands == sorted(demands, reverse=True)  # sorted by demand (ties by stat id)
            want = {m["stat_id"]: m for m in expected["mods"]}
            assert {m["stat_id"] for m in got["mods"]} == set(want)
            for g in got["mods"]:
                e = want[g["stat_id"]]
                assert g["core"] == e["core"] and g["demand_tier"] == e["demand_tier"]
                for key in ("demand", "demand_low", "share", "effective_obs"):
                    assert g[key] == pytest.approx(
                        e[key], abs=0.01 if key == "effective_obs" else 1e-6
                    )


def test_the_built_daily_file_can_be_scored_and_stays_capped():
    doc = build_daily_document(fixture_run(), FIXTURE_DAILY["patch_ref"], BUILT_AT)
    golden = json.loads(
        (FIX / "golden" / "001-ring-keep-life-attack" / "expected.json").read_text(encoding="utf-8")
    )
    verdict = score_item({"item": golden["item"], "mods": golden["mods"]}, FIXTURE_PATCH, doc)
    # thresholds are all null and validated is false: never KEEP, and the fit is still found
    assert verdict["result"] == "PRICE_CHECK" and "cap_not_validated" in verdict["reasons"]
    assert verdict["best_buyer"] == "arch:life-attack" and verdict["fit"] > 0


# ---------------------------------------------------------------- database


@pytest.mark.db
def test_build_from_a_written_aggregation_run(test_engine: Engine):
    chars = [char(f"c{i}", f"acc{i}") for i in range(30)]
    items = [ring(f"c{i}", f"acc{i}", "life") for i in range(30)]
    result = compute_aggregates(chars, items, natural(life=0.2), AggParams())
    with Session(test_engine) as s:
        try:
            s.add(League(id="snap-test-league", realm="pc"))
            s.flush()
            run = AggRun(
                league_id="snap-test-league", run_date=date(2026, 11, 29), status="complete",
                patch="3.30.0.4.3", characters_used=30, accounts_used=30, oldest_gear_days=1.5,
                params=params_json(AggParams(), result),
            )  # fmt: skip
            s.add(run)
            s.flush()
            write_result(s, run, result)
            built = build_daily_from_run(s, run.id, "3.30.0.4.3", BUILT_AT)
            assert built.name == f"daily-2026-11-29-{built.sha256[:8]}.json.gz"
            doc = built.document
            assert [n["id"] for n in doc["build_nodes"]][0] == "all"
            life = doc["demand"]["Ring"]["all"]["mods"][0]
            assert life["stat_id"] == "life" and life["share"] > 0.2
            assert doc["demand"]["Ring"]["all"]["effective_items"] == 30.0
            with pytest.raises(BuildError, match="no aggregation run"):
                build_daily_from_run(s, run.id + 10_000, "3.30.0.4.3")
            run.status = "failed"
            s.flush()
            with pytest.raises(BuildError, match="not complete"):
                build_daily_from_run(s, run.id, "3.30.0.4.3")
        finally:
            s.rollback()

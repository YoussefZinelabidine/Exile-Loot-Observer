"""Patch-file builder tests (offline, from the recorded RePoE / poe.re excerpts)."""

import copy
import gzip
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from backend.common.snapshot_models import Patch
from backend.importers import poere, repoe
from backend.importers.store import DataStore
from backend.snapshot.build_patch import build_patch_from_store
from backend.snapshot.errors import BuildError
from backend.snapshot.files import build_file
from backend.snapshot.patch import bench_craftable_stats, build_patch_document
from backend.tests.schema_check import assert_valid

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures" / "importers"
FIXTURE_PATCH = json.loads(
    (HERE.parents[1] / "shared" / "fixtures" / "snapshot" / "patch.json").read_text(
        encoding="utf-8"
    )
)
BUILT_AT = datetime(2026, 11, 29, 4, 0, tzinfo=UTC)


def repoe_json(name: str):
    return json.loads((FIX / "repoe" / name).read_text(encoding="utf-8"))


def poere_items():
    return json.loads(
        (FIX / "poere" / "Generated.Item.ENGLISH.min.json").read_text(encoding="utf-8")
    )


def document(**over):
    args = {
        "mods": repoe_json("mods.json"),
        "base_items": repoe_json("base_items.json"),
        "stat_translations": repoe_json("stat_translations.json"),
        "crafting_bench_options": repoe_json("crafting_bench_options.json"),
        "poere_items": poere_items(),
        "repoe_version": "3.30.0.4.3",
        "poere_patch": "3.30.0.4.3",
        "poere_commit": "17bc109",
        "built_at": BUILT_AT,
    }
    args.update(over)
    return build_patch_document(**args)


# ---------------------------------------------------------------- against the fixture patch


def test_fixture_excerpt_matches_the_fixture_patch_for_the_ring():
    doc = document()
    tsid = "Ring|default+ring"
    for key, family in doc["tier_sets"][tsid].items():
        assert family == FIXTURE_PATCH["tier_sets"][tsid][key], key
    assert set(doc["tier_sets"][tsid]) == {
        "prefix:IncreasedLife",
        "suffix:IncreasedAccuracy",
        "suffix:ChaosResistance",
    }
    assert doc["bases"]["Diamond Ring"] == FIXTURE_PATCH["bases"]["Diamond Ring"]
    ring = dict(doc["item_classes"]["Ring"])
    expected = dict(FIXTURE_PATCH["item_classes"]["Ring"])
    craftable = ring.pop("craftable_stat_ids")
    expected.pop("craftable_stat_ids")  # the fixture had no bench list; the builder fills it
    assert ring == expected
    assert craftable == ["base_maximum_life"]
    stats = {"base_maximum_life", "accuracy_rating", "base_chaos_damage_resistance_%"}
    fixture_translations = {t["ids"][0]: t for t in FIXTURE_PATCH["translations"]}
    built = {t["ids"][0]: t for t in doc["translations"] if t["ids"][0] in stats}
    assert set(built) == stats and all(built[s] == fixture_translations[s] for s in stats)
    for stat in stats:
        assert doc["trade_ids"][stat] == FIXTURE_PATCH["trade_ids"][stat]
    life_fragment = next(
        f
        for f in FIXTURE_PATCH["search_fragments"]["Ring"]
        if f["stat_ids"] == ["base_maximum_life"]
    )
    assert doc["search_fragments"]["Ring"] == [life_fragment]
    assert doc["sources"] == {
        "repoe_version": "3.30.0.4.3",
        "poere_patch": "3.30.0.4.3",
        "poere_commit": "17bc109",
    }
    assert doc["game_patch"] == "3.30.0.4.3" and doc["built_at"] == "2026-11-29T04:00:00Z"


def test_excluded_mods_stay_out_of_the_ladders():
    ids = {
        t["mod_id"]
        for t in document()["tier_sets"]["Ring|default+ring"]["prefix:IncreasedLife"]["tiers"]
    }
    assert not {
        i for i in ids if "Royale" in i or i in ("IncreasedLifeCrafted", "IncreasedLifeEssence")
    }


def test_markup_is_reduced_in_translations():
    translations = repoe_json("stat_translations.json")
    translations.append(
        {
            "ids": ["base_maximum_life"],
            "English": [
                {
                    "string": "[Life|Maximum Life] and [Resistances]",
                    "format": ["#"],
                    "condition": [{"min": None, "max": None, "negated": None}],
                    "index_handlers": [[]],
                }
            ],
        }
    )
    # the first entry for a stat wins, so put the marked-up entry first
    doc = document(stat_translations=[translations[-1], *translations[:-1]])
    entry = next(t for t in doc["translations"] if t["ids"] == ["base_maximum_life"])
    assert entry["english"][0]["string"] == "Maximum Life and Resistances"


# ---------------------------------------------------------------- scored classes


def synthetic_repoe():
    mods = repoe_json("mods.json")
    mods["BowPhys1"] = {
        "domain": "item", "generation_type": "prefix", "type": "PhysDamage", "name": "Heavy",
        "required_level": 1, "spawn_weights": [{"tag": "bow", "weight": 100}],
        "stats": [{"id": "local_physical_damage_+%", "min": 10, "max": 20}],
        "is_essence_only": False,
        "groups": ["PhysDamage"],
    }  # fmt: skip
    base_items = repoe_json("base_items.json")

    def base(name, item_class, tags, state="released", drop=10):
        return {
            "name": name, "item_class": item_class, "tags": tags, "domain": "item",
            "release_state": state, "drop_level": drop, "implicits": [],
        }  # fmt: skip

    base_items["bow"] = base("Short Bow", "Bow", ["bow", "default"])
    base_items["jewel"] = base("Cobalt Jewel", "Jewel", ["default", "jewel", "intjewel"])
    base_items["abyss"] = base("Ghastly Eye Jewel", "AbyssJewel", ["default", "abyss_jewel"])
    base_items["cluster"] = base(
        "Large Cluster Jewel", "Jewel", ["default", "expansion_jewel_large"]
    )
    base_items["flask"] = base("Divine Life Flask", "LifeFlask", ["flask", "default"])
    base_items["old"] = base("Old Ring", "Ring", ["default", "ring"], state="unreleased")
    return mods, base_items


def test_classes_bases_and_cluster_jewels():
    mods, base_items = synthetic_repoe()
    doc = document(mods=mods, base_items=base_items)
    classes = doc["item_classes"]
    assert set(classes) == {"Ring", "Bow", "Jewel", "AbyssJewel", "Cluster Jewel"}
    assert classes["Bow"]["trade_category"] == "weapon.bow" and classes["Bow"]["scored"] is True
    assert (
        classes["Jewel"]["bench_craftable"] is False
        and classes["Jewel"]["craftable_stat_ids"] == []
    )
    assert (classes["Jewel"]["max_prefixes"], classes["AbyssJewel"]["max_suffixes"]) == (2, 2)
    cluster = classes["Cluster Jewel"]
    assert cluster["scored"] is False and "craftable_stat_ids" not in cluster
    assert doc["bases"]["Large Cluster Jewel"]["item_class"] == "Cluster Jewel"
    assert doc["tier_sets"][doc["bases"]["Large Cluster Jewel"]["tier_set"]] == {}
    assert "Divine Life Flask" not in doc["bases"] and "Old Ring" not in doc["bases"]
    assert doc["bases"]["Short Bow"]["tier_set"] == "Bow|bow+default"
    assert "prefix:PhysDamage" in doc["tier_sets"]["Bow|bow+default"]
    assert "poere_basetype" not in classes["Bow"]  # poe.re has no Bows group in the excerpt
    assert doc["search_fragments"]["Bow"] == [] and "Cluster Jewel" not in doc["search_fragments"]


def test_a_class_without_released_bases_is_left_out():
    only_ring = {
        k: v for k, v in repoe_json("base_items.json").items() if v["item_class"] == "Ring"
    }
    assert set(document(base_items=only_ring)["item_classes"]) == {"Ring"}
    with pytest.raises(BuildError, match="no released base"):
        document(base_items={})


# ---------------------------------------------------------------- bench options


def test_bench_options_are_parsed_per_class():
    mods = repoe_json("mods.json")
    options = [
        {"actions": {"add_explicit_mod": "IncreasedLife1"}, "item_classes": ["Ring", "Amulet"]},
        {"actions": {"remove_crafted_mods": True}, "item_classes": ["Ring"]},  # not an adder
        {"mod_id": "IncreasedAccuracy1" if "IncreasedAccuracy1" in mods else "IncreasedLife1",
         "item_classes": ["Ring"]},
    ]  # fmt: skip
    got = bench_craftable_stats(options, mods, {"Ring", "Amulet", "Bow"})
    assert got["Amulet"] == ["base_maximum_life"] and "base_maximum_life" in got["Ring"]
    assert "Bow" not in got
    assert bench_craftable_stats([], mods, {"Ring"}) == {}


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"not": "a list"}, "expected a list"),
        (["text"], "expected an object"),
        ([{"item_classes": ["Ring"]}], "no 'actions' and no 'mod_id'"),
        ([{"actions": {"add_explicit_mod": "Nope"}, "item_classes": ["Ring"]}], "not in mods.json"),
        (
            [{"actions": {"add_explicit_mod": "IncreasedLife1"}, "item_classes": "Ring"}],
            "item_classes",
        ),
        (
            [{"actions": {"remove_crafted_mods": True}, "item_classes": ["Ring"]}],
            "no option adds a mod",
        ),
        (
            [{"actions": {"add_explicit_mod": "IncreasedLife1"}, "item_classes": ["Flask"]}],
            "no option lists a scored item class",
        ),
    ],
)
def test_bench_shape_mismatches_fail_loudly(options, message):
    with pytest.raises(BuildError, match=message):
        bench_craftable_stats(options, repoe_json("mods.json"), {"Ring"})


# ---------------------------------------------------------------- files


def test_built_file_is_valid_reproducible_and_sized():
    built = build_file("patch-3.30.0.4.3", document(), Patch, "patch file")
    assert_valid(built.document, "patch")  # the JSON Schema itself, with format checking
    assert_valid(document(mods=synthetic_repoe()[0], base_items=synthetic_repoe()[1]), "patch")
    again = build_file("patch-3.30.0.4.3", document(), Patch, "patch file")
    assert built.data == again.data and built.sha256 == hashlib.sha256(built.data).hexdigest()
    assert built.data[4:8] == b"\x00\x00\x00\x00"  # gzip mtime 0
    raw = gzip.decompress(built.data)
    assert built.uncompressed_bytes == len(raw) and built.compressed_bytes == len(built.data)
    expected_raw = json.dumps(built.document, separators=(",", ":"), ensure_ascii=False)
    assert raw == expected_raw.encode("utf-8")  # compact JSON
    assert json.loads(raw) == built.document
    assert built.summary().startswith("patch-3.30.0.4.3-")


def test_an_invalid_document_is_never_returned():
    bad = copy.deepcopy(document())
    bad["game_patch"] = "not-a-patch"
    with pytest.raises(BuildError, match="game_patch"):
        build_file("x", bad, Patch, "patch file")
    del bad["bases"]
    with pytest.raises(BuildError, match="not valid"):
        build_file("x", bad, Patch, "patch file")


def stored(tmp_path, *, activate: bool = True) -> DataStore:
    store = DataStore(tmp_path)
    files = {name: (FIX / "repoe" / name).read_bytes() for name in repoe.JSON_FILES}
    files["version.txt"] = b"3.30.0.4.3\n"
    store.commit("repoe", "3.30.0.4.3", files)
    meta = json.dumps({"patch": "3.30.0.4.3", "commit": "17bc109"}).encode()
    store.commit(
        "poere",
        "3.30.0.4.3",
        {
            poere.STORED_ITEM_NAME: (FIX / "poere" / poere.STORED_ITEM_NAME).read_bytes(),
            poere.META_NAME: meta,
        },
    )
    if activate:
        store.set_active("repoe", "3.30.0.4.3")
        store.set_active("poere", "3.30.0.4.3")
    return store


def test_build_from_the_data_store(tmp_path):
    built = build_patch_from_store(stored(tmp_path), BUILT_AT)
    assert built.name == f"patch-3.30.0.4.3-{built.sha256[:8]}.json.gz"
    assert built.document["sources"]["poere_commit"] == "17bc109"
    out = built.write(tmp_path / "out")
    assert out.read_bytes() == built.data


def test_a_patch_file_over_the_size_limit_is_refused(tmp_path, monkeypatch):
    store = stored(tmp_path)
    monkeypatch.setattr("backend.snapshot.build_patch.PATCH_LIMIT_BYTES", 100)
    with pytest.raises(BuildError, match="over the 100 byte limit"):
        build_patch_from_store(store)


def test_build_needs_active_versions_and_an_old_download_has_no_commit(tmp_path):
    with pytest.raises(BuildError, match="no active data version"):
        build_patch_from_store(stored(tmp_path / "a", activate=False))
    store = stored(tmp_path / "b")
    (tmp_path / "b" / "poere" / "3.30.0.4.3" / poere.META_NAME).unlink()
    assert "poere_commit" not in build_patch_from_store(store).document["sources"]


def test_text_stats_cover_non_ladder_domains_and_enchants_but_not_other_unique_mods():
    from backend.snapshot.patch import text_stats

    mods = {
        "A": {"domain": "item", "generation_type": "corrupted", "stats": [{"id": "s_corrupt"}]},
        "B": {"domain": "crafted", "generation_type": "prefix", "stats": [{"id": "s_craft"}]},
        "C": {"domain": "monster", "generation_type": "prefix", "stats": [{"id": "s_monster"}]},
        "D": {"domain": "jewel", "generation_type": "unique", "stats": [{"id": "s_unique"}]},
        "E": {"domain": "item", "generation_type": "crucible_tree", "stats": [{"id": "s_tree"}]},
        "HarvestAlternateX": {
            "domain": "item",
            "generation_type": "unique",
            "stats": [{"id": "s_harvest"}],
        },
        "ArmourEnchantmentHeistY": {
            "domain": "item",
            "generation_type": "unique",
            "stats": [{"id": "s_heist"}],
        },
        "TalismanThing": {"domain": "item", "generation_type": "unique", "stats": [{"id": "s_t"}]},
    }
    assert text_stats(mods) == {"s_corrupt", "s_craft", "s_harvest", "s_heist"}

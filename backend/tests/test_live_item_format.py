"""Live character-API item format (P3-R3 / decision P3-29): object mod entries, flags, markup."""

import copy
import json
import logging
from pathlib import Path

import pytest

from backend.aggregation.inputs import item_observation
from backend.aggregation.params import AggParams
from backend.classifier.totals import item_stats
from backend.common.snapshot_models import Patch
from backend.normaliser import NormalisedItem, Normaliser, PatchIndex, UnrecognisedSummary
from backend.normaliser.modtext import (
    mod_entry_flags,
    mod_entry_text,
    mod_entry_valid,
    strip_markup,
    true_flags,
)

REPO = Path(__file__).resolve().parents[2]
PATCH_DATA = json.loads(
    (REPO / "shared" / "fixtures" / "snapshot" / "patch.json").read_text(encoding="utf-8")
)
RECORDING = REPO / "backend" / "crawler" / "tests" / "fixtures" / "recordings" / "items.json"
LIFE = "+108 to maximum Life"
FIRE = "+30% to Fire Resistance"


@pytest.fixture(scope="module")
def patch() -> PatchIndex:
    return PatchIndex.from_patch(Patch.model_validate(PATCH_DATA))


@pytest.fixture(scope="module")
def normaliser(patch) -> Normaliser:
    return Normaliser(patch)


def ring(**extra) -> dict:
    item = {
        "name": "Test",
        "baseType": "Diamond Ring",
        "typeLine": "Diamond Ring",
        "rarity": "Rare",
        "ilvl": 84,
        "implicitMods": [],
        "explicitMods": [],
    }
    item.update(extra)
    return item


def obj(description, **flags) -> dict:
    return {"description": description, "flags": flags} if flags else {"description": description}


# ---------------------------------------------------------------- the text helper


def test_entry_shapes():
    assert mod_entry_text("plain line") == "plain line"
    assert mod_entry_text({"description": "from object"}) == "from object"
    entry = {"description": "x", "flags": {"crafted": True, "fractured": False}}
    assert mod_entry_flags(entry) == {"crafted": True, "fractured": False}
    assert true_flags(entry) == {"crafted"}  # a false value is no flag
    assert mod_entry_flags("string") == {} and mod_entry_flags({"description": "x"}) == {}
    assert mod_entry_flags({"description": "x", "flags": "nope"}) == {}
    for invalid in (None, 5, [], {}, {"description": 3}, {"flags": {}}):
        assert not mod_entry_valid(invalid) and mod_entry_text(invalid) is None


def test_markup_with_and_without_id():
    assert strip_markup("Allocates [wand_elemental_notable1662|Prism Weave]") == (
        "Allocates Prism Weave"
    )
    assert strip_markup("You have [Onslaught]") == "You have Onslaught"
    assert strip_markup("[a|B] and [C] and [d_1|E F]") == "B and C and E F"
    assert strip_markup("no markup (reminder)") == "no markup (reminder)"
    assert mod_entry_text(obj("Gain [Onslaught]")) == "Gain Onslaught"


# ---------------------------------------------------------------- the normaliser


def test_object_entries_normalise_like_strings(normaliser):
    old = normaliser.character_item(ring(explicitMods=[LIFE, FIRE]))
    live = normaliser.character_item(ring(explicitMods=[obj(LIFE), obj(FIRE)]))
    assert old == live and [m.source for m in live.mods] == ["explicit", "explicit"]


def test_markup_is_removed_and_unrecognised_is_clean_text(normaliser):
    result = normaliser.character_item(
        ring(explicitMods=[obj("Totally [x_1|Unknown] Line 5"), obj(LIFE)])
    )
    assert result.unrecognised == ["Totally Unknown Line 5"]
    assert result.unrecognised_reasons == ["no stat text matches"]
    assert "unrecognised_reasons" not in result.to_expected()
    assert result.to_expected()["unrecognised"] == ["Totally Unknown Line 5"]


def test_crafted_flag_equals_crafted_mods(normaliser):
    old = normaliser.character_item(ring(explicitMods=[LIFE], craftedMods=[FIRE]))
    live = normaliser.character_item(ring(explicitMods=[obj(LIFE), obj(FIRE, crafted=True)]))
    assert old == live
    assert [m.source for m in live.mods] == ["crafted", "explicit"]
    assert live.mods[0].affix == "suffix"
    assert (live.item["open_prefixes"], live.item["open_suffixes"]) == (2, 2)


def test_fractured_flag_equals_fractured_mods(normaliser):
    old = normaliser.character_item(ring(explicitMods=[FIRE], fracturedMods=[LIFE]))
    live = normaliser.character_item(ring(explicitMods=[obj(FIRE), obj(LIFE, fractured=True)]))
    assert old == live
    assert live.item["fractured"] is True
    assert [m.source for m in live.mods] == ["fractured", "explicit"]


def test_false_flag_is_no_flag(normaliser):
    plain = normaliser.character_item(ring(explicitMods=[LIFE]))
    flagged = normaliser.character_item(
        ring(explicitMods=[obj(LIFE, crafted=False, fractured=False, mutated=False)])
    )
    assert plain == flagged


@pytest.mark.parametrize("flag", ["mutated", "vestigial", "veiled", "something_new"])
def test_unknown_flag_is_reported_never_matched(normaliser, flag):
    result = normaliser.character_item(ring(explicitMods=[obj(LIFE, **{flag: True})]))
    assert result.mods == []
    assert result.unrecognised == [LIFE] and result.unrecognised_reasons == ["unknown flag"]
    assert result.item["open_prefixes"] is None  # an affix line could not be placed


def test_unknown_flag_next_to_a_known_one_is_unknown(normaliser):
    result = normaliser.character_item(ring(explicitMods=[obj(FIRE, crafted=True, mutated=True)]))
    assert result.mods == [] and result.unrecognised_reasons == ["unknown flag"]


def test_flags_of_other_keys_are_not_routed(normaliser):
    result = normaliser.character_item(
        ring(fracturedMods=[obj(LIFE, crafted=True)], implicitMods=[obj(FIRE, crafted=True)])
    )
    assert result.mods == [] and result.unrecognised_reasons == ["unknown flag"] * 2


def test_crafted_and_fractured_on_one_line_conflict(normaliser):
    result = normaliser.character_item(ring(explicitMods=[obj(LIFE, crafted=True, fractured=True)]))
    assert result.mods == [] and result.unrecognised_reasons == ["conflicting flags"]


def test_invalid_entries_are_reported_not_guessed(normaliser):
    result = normaliser.character_item(
        ring(explicitMods=[LIFE, 42, None, {"flags": {"crafted": True}}, {"description": 7}])
    )
    assert [m.stat_ids for m in result.mods] == [["base_maximum_life"]]
    assert result.unrecognised_reasons == ["invalid entry"] * 4
    assert result.unrecognised[0] == "<invalid mod entry: int>"
    assert all("{" not in line for line in result.unrecognised)
    assert result.item["open_prefixes"] is None


def test_multiline_descriptions_are_split(normaliser):
    result = normaliser.character_item(
        ring(explicitMods=[obj("Unknown A 1\nUnknown B 2", mutated=True)])
    )
    assert result.unrecognised == ["Unknown A 1", "Unknown B 2"]
    assert result.lines_checked == 2


def test_veiled_objects_use_the_text(normaliser):
    result = normaliser.character_item(ring(veiledMods=[obj("Veiled [Prefix]")]))
    assert result.unrecognised == ["Veiled Prefix"]
    assert result.unrecognised_reasons == ["not mapped"]


def test_unique_items_have_no_mods_whatever_the_shape(normaliser):
    item = ring(rarity="Unique", frameType=3, explicitMods=[obj(LIFE, mutated=True)])
    assert normaliser.character_item(item).unrecognised == []


def test_per_line_message_is_debug_not_warning(normaliser, caplog):
    item = ring(explicitMods=[LIFE, "Totally Unknown Line 5"])
    with caplog.at_level(logging.WARNING, logger="backend.normaliser.normalise"):
        normaliser.character_item(item)
    assert caplog.text == ""
    with caplog.at_level(logging.DEBUG, logger="backend.normaliser.normalise"):
        normaliser.character_item(item)
    assert "Diamond Ring" in caplog.text and "Totally Unknown Line 5" in caplog.text


def test_recorded_live_items_have_no_object_strings(normaliser):
    items = json.loads(RECORDING.read_text(encoding="utf-8"))["body"]["items"]
    rares = [it for it in items if it.get("rarity") == "Rare"]
    assert rares and any(isinstance(e, dict) for it in rares for e in it["explicitMods"])
    for item in rares:
        item = {**copy.deepcopy(item), "baseType": "Diamond Ring", "typeLine": "Diamond Ring"}
        result = normaliser.character_item(item)  # the test patch only knows a few bases
        assert result.lines_checked > 0
        assert all("{" not in t and "description" not in t for t in result.unrecognised)
        assert all("[" not in t for t in result.unrecognised)
        assert len(result.unrecognised) == len(result.unrecognised_reasons)


# ---------------------------------------------------------------- the classifier fallback


def test_classifier_fallback_reads_object_entries(normaliser, patch):
    live = ring(
        rarity="Unique",
        frameType=3,
        explicitMods=[obj(LIFE), obj("+20 to maximum Energy Shield", mutated=True), 5],
        implicitMods=[obj("[Onslaught]")],
    )
    old = {**live, "explicitMods": [LIFE, "+20 to maximum Energy Shield"], "implicitMods": []}
    got = item_stats(live, normaliser, patch, [])
    assert got == item_stats(old, normaliser, patch, []) and got["base_maximum_life"] == 108


def test_classifier_unrecognised_text_is_clean(normaliser, patch):
    rare = ring(explicitMods=[obj(LIFE), obj("Unknown [x|Thing] 5")])
    summary = UnrecognisedSummary()
    stats = item_stats(rare, normaliser, patch, [], summary)
    assert stats["base_maximum_life"] == 108
    assert summary.texts["Unknown Thing 5"] == 1


# ---------------------------------------------------------------- the run summaries


def test_summary_counts_reasons_and_top_lines_without_ids(normaliser, caplog):
    summary = UnrecognisedSummary()
    for _ in range(3):
        summary.add(normaliser.character_item(ring(explicitMods=[LIFE, "Unknown A 1"])))
    summary.add(normaliser.character_item(ring(explicitMods=[obj(LIFE, mutated=True)])))
    assert summary.lines_checked == 7 and summary.unrecognised == 4
    assert summary.reasons == {"no stat text matches": 3, "unknown flag": 1}
    with caplog.at_level(logging.INFO, logger="test.summary"):
        summary.log(logging.getLogger("test.summary"), "aggregation")
    [record] = caplog.records
    assert record.levelno == logging.WARNING
    text = record.getMessage()
    assert "7 mod lines checked" in text and "4 unrecognised" in text
    assert "no stat text matches: 3" in text and "unknown flag: 1" in text
    assert "3x 'Unknown A 1'" in text


def test_summary_keeps_only_the_ten_most_frequent_lines(caplog):
    summary = UnrecognisedSummary()
    lines = [f"Line {i}" for i in range(15)]
    summary.add(NormalisedItem({}, [], lines, ["r"] * 15, 15))
    summary.add(NormalisedItem({}, [], lines[:2], ["r"] * 2, 2))
    with caplog.at_level(logging.INFO, logger="test.summary"):
        summary.log(logging.getLogger("test.summary"), "classifier")
    text = caplog.records[0].getMessage()
    assert text.count("x '") == 10 and "2x 'Line 0'" in text and "'Line 14'" not in text


def test_unscored_class_and_flag_lines_are_counted_apart(caplog):
    data = copy.deepcopy(PATCH_DATA)
    data["item_classes"]["Ring"]["scored"] = False  # stands in for the cluster jewel class
    unscored = Normaliser(PatchIndex.from_patch(Patch.model_validate(data)))
    summary = UnrecognisedSummary()
    # not scored: every unrecognised line of the item, whatever it says
    summary.add(unscored.character_item(ring(explicitMods=["Adds 8 Passive Skills", "Weird 1"])))
    assert (summary.not_scored, summary.not_a_mod, summary.unrecognised) == (2, 0, 0)
    assert not summary.texts and summary.lines_checked == 2


def test_not_a_mod_lines_are_counted_apart(normaliser, caplog):
    summary = UnrecognisedSummary()
    item = ring(
        explicitMods=[LIFE, "Implicit Modifiers Cannot Be Changed", "Unknown A 1"],
    )
    result = normaliser.character_item(item)
    assert result.unrecognised == ["Implicit Modifiers Cannot Be Changed", "Unknown A 1"]
    assert result.unrecognised_kinds == ["not a mod", ""]  # the verdict still lists both lines
    summary.add(result)
    assert (summary.not_scored, summary.not_a_mod, summary.unrecognised) == (0, 1, 1)
    assert dict(summary.texts) == {"Unknown A 1": 1} and summary.lines_checked == 3
    with caplog.at_level(logging.INFO, logger="test.summary"):
        summary.log(logging.getLogger("test.summary"), "aggregation")
    text = caplog.records[0].getMessage()
    assert "0 not scored, 1 not a mod" in text and "1 unrecognised" in text
    assert "Implicit Modifiers" not in text


def test_a_run_with_only_skipped_lines_is_not_a_warning(normaliser, caplog):
    summary = UnrecognisedSummary()
    summary.add(
        normaliser.character_item(ring(explicitMods=[LIFE, "Implicit Modifiers Cannot Be Changed"]))
    )
    with caplog.at_level(logging.INFO, logger="test.summary"):
        summary.log(logging.getLogger("test.summary"), "aggregation")
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    assert "0 not scored, 1 not a mod" in caplog.records[0].getMessage()


def test_summary_without_problems_is_info(caplog):
    with caplog.at_level(logging.INFO, logger="test.summary"):
        UnrecognisedSummary().log(logging.getLogger("test.summary"), "classifier")
    assert [r.levelno for r in caplog.records] == [logging.INFO]


def test_item_observation_feeds_the_summary(normaliser, patch):
    summary = UnrecognisedSummary()
    item = ring(explicitMods=[obj(LIFE), obj("Unknown A 1", mutated=True)])
    item_observation(item, "acc", "c1", normaliser, patch, [[0, 100]], AggParams(), summary)
    assert summary.lines_checked == 2 and summary.reasons == {"unknown flag": 1}


def test_fractured_flag_sets_the_item_field_even_when_the_line_is_unmatched(normaliser):
    old = normaliser.character_item(ring(explicitMods=[FIRE], fracturedMods=["Unknown 5"]))
    live = normaliser.character_item(
        ring(explicitMods=[obj(FIRE), obj("Unknown 5", fractured=True)])
    )
    assert old.item["fractured"] is True and old == live
    conflict = normaliser.character_item(
        ring(explicitMods=[obj(LIFE, crafted=True, fractured=True)])
    )
    assert conflict.item["fractured"] is True and conflict.mods == []
    assert normaliser.character_item(ring(explicitMods=[obj(LIFE)])).item["fractured"] is False


def test_unmapped_keys_check_entries_and_flags_first(normaliser):
    result = normaliser.character_item(
        ring(
            veiledMods=["Veiled Prefix", 5, obj("Veiled Suffix", crafted=True)],
            searingExarchImplicitMods=[obj("Exarch thing", mutated=True)],
            eaterOfWorldsImplicitMods=[obj("Eater thing", mutated=False)],
        )
    )
    assert result.unrecognised_reasons == [
        "not mapped",
        "invalid entry",
        "unknown flag",
        "unknown flag",
        "not mapped",
    ]
    assert result.item["open_prefixes"] is None  # a veiled mod is an affix

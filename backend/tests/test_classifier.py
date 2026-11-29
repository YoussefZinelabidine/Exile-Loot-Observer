"""Build classifier tests: hand-written characters in the documented character-API shapes."""

import csv
import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from backend.classifier import (
    ClassifierContext,
    GemIndex,
    TreeIndex,
    classify_character,
    defence_type,
    ensure_agg_run,
    review_path,
    write_builds,
    write_review_csv,
)
from backend.classifier.skills import slug
from backend.common.models import Character, CharacterBuild, League, hash_account_name
from backend.normaliser import Normaliser, PatchIndex

HERE = Path(__file__).resolve().parent
PATCH = json.loads(
    (HERE.parents[1] / "shared" / "fixtures" / "snapshot" / "patch.json").read_text(
        encoding="utf-8"
    )
)
GEMS = GemIndex.from_json((HERE / "fixtures" / "classifier" / "gems.json").read_text("utf-8"))
TREE = TreeIndex.from_json((HERE / "fixtures" / "classifier" / "tree.json").read_text("utf-8"))
_PATCH_INDEX = PatchIndex.from_patch(PATCH)
CTX = ClassifierContext(_PATCH_INDEX, Normaliser(_PATCH_INDEX), GEMS, TREE)

CI, MOM, EB, PB, LIFE_NODE, ES_NODE = 100, 101, 102, 103, 200, 201


# ---------------------------------------------------------------- builders (character API shapes)


def gem(name: str, socket: int, *, level: int = 20, support: bool = False) -> dict:
    return {
        "typeLine": name,
        "baseType": name,
        "frameType": 4,
        "support": support,
        "socket": socket,
        "properties": [{"name": "Level", "values": [[str(level), 0]]}],
    }


def gear(inv: str, base: str, *, groups: list[int] | None = None, gems=(), mods=(), es=0, **kw):
    """A worn item. ``groups`` gives the link group of each socket; ``gems`` are ``gem()`` dicts."""
    item = {
        "name": "Test",
        "typeLine": base,
        "baseType": base,
        "rarity": "Rare",
        "identified": True,
        "ilvl": 84,
        "frameType": 2,
        "inventoryId": inv,
        "explicitMods": list(mods),
        "sockets": [{"group": g, "attr": "S"} for g in groups or []],
        "socketedItems": list(gems),
    }
    if es:
        item["properties"] = [{"name": "Energy Shield", "values": [[str(es), 1]]}]
    item.update(kw)
    return item


def group_item(inv: str, base: str, *specs, **kw) -> dict:
    """Item whose sockets come from specs: each spec is ``(group, name, support, level)``."""
    groups = [s[0] for s in specs]
    gems = [
        gem(s[1], i, support=s[2], level=s[3] if len(s) > 3 else 20) for i, s in enumerate(specs)
    ]
    return gear(inv, base, groups=groups, gems=gems, **kw)


def character(level: int = 90) -> dict:
    return {"name": "Hero", "class": "Witch", "level": level}


def passive(*hashes: int, jewels=()) -> dict:
    return {"hashes": list(hashes), "items": list(jewels)}


def classify(items, hashes=(), level=90, jewels=()):
    return classify_character(character(level), items, passive(*hashes, jewels=jewels), CTX)


SUP = "Added Fire Damage Support"


def six_link(skill: str, inv: str = "BodyArmour", base: str = "Vaal Regalia", **kw) -> dict:
    specs = [(0, skill, False)] + [(0, SUP, True)] * 5
    return group_item(inv, base, *specs, **kw)


# ---------------------------------------------------------------- defence


def test_defence_type_ratios_and_chaos_inoculation():
    assert defence_type(1000, 1500, False) == "es"  # ES >= 1.5 x life
    assert defence_type(1000, 1499, False) == "hybrid"
    assert defence_type(1500, 1000, False) == "life"  # life >= 1.5 x ES
    assert defence_type(1499, 1000, False) == "hybrid"
    assert defence_type(5000, 0, False) == "life"
    assert defence_type(5000, 100, True) == "es"  # Chaos Inoculation always wins


def test_life_attack_build():
    items = [
        six_link("Lightning Strike"),
        gear("Ring", "Diamond Ring", mods=["+108 to maximum Life"]),
    ]
    b = classify(items, [LIFE_NODE])
    # life: (38 + 12 x 90 + 108 + 40) x 1.10; no ES
    assert b.life_total == round((38 + 1080 + 108 + 40) * 1.1) and b.es_total == 0
    assert (b.defence, b.damage) == ("life", "attack")
    assert b.arch_node_id == "arch:life-attack"
    assert (b.main_skill, b.skill_node_id, b.main_skill_links) == (
        "Lightning Strike",
        "skill:life-attack-lightning-strike",
        6,
    )
    assert b.flags == [] and b.classifier_version == "1"


def test_chaos_inoculation_es_spell_build():
    items = [
        six_link("Ice Nova", es=1200),
        gear("Ring", "Diamond Ring", mods=["+108 to maximum Life"]),
    ]
    b = classify(items, [CI, ES_NODE])
    assert b.defence == "es" and b.life_total == 1  # life is 1 under CI
    assert b.es_total == round((1200 + 50) * 1.15)
    assert b.arch_node_id == "arch:es-spell" and b.skill_node_id == "skill:es-spell-ice-nova"


def test_es_ratio_without_ci_and_hybrid():
    es_build = classify([six_link("Ice Nova", es=3000)], level=80)  # life 998, ES 3000
    assert es_build.defence == "es"
    hybrid = classify([six_link("Ice Nova", es=1100)], level=80)  # 998 life, 1100 ES
    assert hybrid.defence == "hybrid" and hybrid.arch_node_id == "arch:hybrid-spell"


def test_flags_from_keystones():
    items = [six_link("Lightning Strike")]
    assert classify(items, [MOM]).flags == ["mind_over_matter"]
    assert classify(items, [EB]).flags == ["eldritch_battery"]
    assert classify(items, [PB]).flags == ["petrified_blood"]
    assert classify(items, [PB, MOM, EB]).flags == [
        "eldritch_battery",
        "mind_over_matter",
        "petrified_blood",
    ]
    assert classify(items, [999]).flags == []  # unknown node ids are skipped


def test_unique_gear_and_tree_jewels_and_abyss_jewels_count():
    unique = gear(
        "BodyArmour",
        "Vaal Regalia",
        rarity="Unique",
        frameType=3,
        explicitMods=["+120 to maximum Life", "+30 to maximum Energy Shield"],
    )
    base = classify([six_link("Lightning Strike")], level=1)
    with_unique = classify(
        [unique, six_link("Lightning Strike", inv="Helm", base="Vaal Regalia")], level=1
    )
    assert with_unique.life_total - base.life_total == 120
    jewel = {
        "name": "Storm Spark",
        "typeLine": "Cobalt Jewel",
        "baseType": "Cobalt Jewel",
        "rarity": "Rare",
        "identified": True,
        "ilvl": 80,
        "frameType": 2,
        "explicitMods": ["6% increased maximum Life", "30% increased Stun and Block Recovery"],
        "inventoryId": "PassiveJewels",
    }
    boosted = classify([six_link("Lightning Strike")], level=1, jewels=[jewel])
    assert boosted.life_total == round(base.life_total * 1.06)
    abyss = {
        "name": "Grim Eye",
        "typeLine": "Ghastly Eye Jewel",
        "baseType": "Ghastly Eye Jewel",
        "rarity": "Rare",
        "identified": True,
        "ilvl": 84,
        "frameType": 2,
        "explicitMods": ["+38 to maximum Life"],
        "socket": 0,
    }
    belt = gear("Belt", "Diamond Ring", groups=[0], socketedItems=[abyss])
    assert classify([belt], level=1).life_total - classify([], level=1).life_total == 38


def test_es_shown_on_armour_is_not_counted_twice():
    chest = gear("BodyArmour", "Vaal Regalia", es=500, mods=["+20 to maximum Energy Shield"])
    assert classify([chest], level=1).es_total == 500  # the local mod is inside the 500
    amulet = gear("Amulet", "Onyx Amulet", mods=["+20 to maximum Energy Shield"])
    assert classify([amulet], level=1).es_total == 20  # on jewellery the mod is global


# ---------------------------------------------------------------- damage type


@pytest.mark.parametrize(
    ("skill", "damage"),
    [
        ("Lightning Strike", "attack"),
        ("Ice Nova", "spell"),
        ("Raise Spectre", "minion"),  # spell + minion -> minion
        ("Essence Drain", "dot"),  # spell + dot -> dot
        ("Caustic Arrow", "dot"),  # attack + dot -> dot
    ],
)
def test_damage_priority_minion_dot_spell_attack(skill, damage):
    b = classify([six_link(skill)])
    assert b.damage == damage and b.damage_source == "tags"
    assert b.arch_node_id == f"arch:life-{damage}"


def test_default_damage_when_the_skill_has_no_damage_tag():
    unknown = group_item("BodyArmour", "Vaal Regalia", (0, "Mystery Skill", False), (0, SUP, True))
    b = classify([unknown])
    assert (b.damage, b.damage_source) == ("attack", "default")
    assert b.main_skill == "Mystery Skill"  # only active gem


# ---------------------------------------------------------------- main skill


def test_main_skill_is_the_active_gem_with_most_linked_supports():
    three = group_item("Helm", "Vaal Regalia", (0, "Cleave", False), (0, SUP, True), (0, SUP, True))
    b = classify([three, six_link("Lightning Strike")])
    assert b.main_skill == "Lightning Strike" and b.main_skill_links == 6


def test_ties_in_links_go_to_the_higher_gem_level_then_socket_order():
    higher = group_item("BodyArmour", "Vaal Regalia", (0, "Cleave", False, 18), (0, SUP, True))
    other = group_item("Helm", "Vaal Regalia", (0, "Lightning Strike", False, 21), (0, SUP, True))
    assert classify([higher, other]).main_skill == "Lightning Strike"  # level 21 > 18
    same_a = group_item("BodyArmour", "Vaal Regalia", (0, "Cleave", False), (0, SUP, True))
    same_b = group_item("Helm", "Vaal Regalia", (0, "Lightning Strike", False), (0, SUP, True))
    assert classify([same_a, same_b]).main_skill == "Cleave"  # first item in the list
    assert classify([same_b, same_a]).main_skill == "Lightning Strike"
    in_item = group_item(
        "BodyArmour", "Vaal Regalia", (0, "Cleave", False), (1, "Lightning Strike", False)
    )
    assert classify([in_item]).main_skill == "Cleave"  # lower socket first


def trigger_group(trigger: str, *spells: tuple[str, int], supports: int) -> dict:
    """A body armour whose single link group holds the trigger gem, spells and supports."""
    specs = [(0, trigger, True)] if trigger.endswith("Support") else [(0, trigger, False, 25)]
    specs += [(0, name, False, level) for name, level in spells]
    specs += [(0, SUP, True)] * supports
    return group_item("BodyArmour", "Vaal Regalia", *specs)


def test_cast_on_critical_strike_picks_the_triggered_spell():
    # 6 sockets: CoC, two spells, three supports. Equal links to the 6-link attack: it overrides.
    trigger = trigger_group(
        "Cast On Critical Strike Support", ("Ice Nova", 20), ("Frost Bomb", 21), supports=3
    )
    b = classify([six_link("Lightning Strike", inv="Helm"), trigger])
    assert b.main_skill == "Frost Bomb"  # equal links in the group: higher level
    assert b.damage == "spell" and "trigger override" in b.notes
    assert b.skill_node_id == "skill:life-spell-frost-bomb"


def test_only_triggered_spells_count_not_the_triggering_attack():  # P2-36
    trigger = trigger_group(
        "Cast On Critical Strike Support", ("Cleave", 21), ("Ice Nova", 20), supports=3
    )
    b = classify([trigger])
    assert b.main_skill == "Ice Nova" and b.damage == "spell"
    channelled = trigger_group(
        "Cast while Channelling Support", ("Lightning Strike", 22), ("Arc", 1), supports=3
    )
    assert classify([channelled]).main_skill == "Arc"


def test_a_smaller_trigger_group_does_not_override_the_main_damage_group():  # P2-36
    small = trigger_group("Cast On Critical Strike Support", ("Ice Nova", 20), supports=2)  # 4
    b = classify([six_link("Lightning Strike", inv="Helm"), small])
    assert b.main_skill == "Lightning Strike" and "trigger override" not in b.notes


def test_cast_while_channelling_and_arcanist_brand_pick_the_spell_not_the_trigger():
    cwc = trigger_group("Cast while Channelling Support", ("Arc", 20), supports=4)
    assert classify([six_link("Lightning Strike", inv="Helm"), cwc]).main_skill == "Arc"
    brand = trigger_group("Arcanist Brand", ("Ice Nova", 10), supports=4)  # Brand is level 25
    b = classify([six_link("Lightning Strike", inv="Helm"), brand])
    assert b.main_skill == "Ice Nova"  # the Brand has the higher level but is the trigger itself


def test_cast_when_damage_taken_with_utility_does_not_override():
    utility = trigger_group("Cast when Damage Taken Support", ("Immortal Call", 20), supports=3)
    b = classify([six_link("Lightning Strike", inv="Helm"), utility])
    assert b.main_skill == "Lightning Strike" and "trigger override" not in b.notes
    # a 2-link CwDT / Ice Nova group is smaller than the 6-link attack: no override (P2-36)
    damaging = group_item(
        "BodyArmour",
        "Vaal Regalia",
        (0, "Cast when Damage Taken Support", True),
        (0, "Ice Nova", False),
    )
    b = classify([six_link("Lightning Strike", inv="Helm"), damaging])
    assert b.main_skill == "Lightning Strike"
    # without a competing group the triggered spell is the main skill
    assert classify([damaging]).main_skill == "Ice Nova"


@pytest.mark.parametrize(
    ("support", "note"),
    [
        ("Spell Totem Support", "places a totem"),
        ("High-Impact Mine Support", "places a mine"),
        ("Cluster Traps Support", "places a trap"),
    ],
)
def test_totems_mines_and_traps_report_the_skill_they_place(support, note):
    placed = group_item(
        "BodyArmour", "Vaal Regalia", (0, "Ice Nova", False), (0, support, True), (0, SUP, True)
    )
    b = classify([placed])
    assert b.main_skill == "Ice Nova" and note in b.notes
    assert b.main_skill != support  # the placer support is never the main skill


def auras() -> list[dict]:
    names = ["Hatred", "Anger", "Wrath", "Determination"]
    return [
        group_item("Gloves" if i else "Boots", "Sorcerer Gloves" if i else "Sorcerer Boots",
                   (0, n, False), (0, SUP, True))
        for i, n in enumerate(names)
    ]  # fmt: skip


def test_aura_stacker_without_a_big_damage_group_is_the_aura_bot():
    three = group_item(
        "BodyArmour", "Vaal Regalia", (0, "Lightning Strike", False), (0, SUP, True), (0, SUP, True)
    )
    b = classify([*auras(), three])
    assert b.skill_node_id == "skill:life-attack-aura-bot" and b.main_skill is None
    assert b.arch_node_id == "arch:life-attack"  # damage from the best damage skill present
    only_auras = classify(auras())
    assert only_auras.skill_node_id == "skill:life-spell-aura-bot"
    assert (only_auras.damage, only_auras.damage_source) == ("spell", "default")


def test_auras_with_a_four_link_damage_skill_are_not_an_aura_bot():
    four = group_item(
        "BodyArmour", "Vaal Regalia", (0, "Lightning Strike", False), *[(0, SUP, True)] * 3
    )
    b = classify([*auras(), four])
    assert b.skill_node_id == "skill:life-attack-lightning-strike"
    three_auras = classify([*auras()[:3], six_link("Ice Nova")])
    assert three_auras.skill_node_id == "skill:life-spell-ice-nova"


def test_no_active_gem_at_all():
    b = classify([gear("Ring", "Diamond Ring", mods=["+108 to maximum Life"])])
    assert b.main_skill is None and b.skill_node_id is None
    assert b.arch_node_id == "arch:life-attack" and "no active gem" in b.notes


def test_slug():
    assert slug("Lightning Strike") == "lightning-strike"
    assert slug("Vaal Lightning Strike!") == "lightning-strike"  # Vaal X slugs as X
    assert slug("!!!") == ""


# ---------------------------------------------------------------- report and database


def test_review_csv_has_names_and_totals_but_no_accounts(tmp_path):
    build = classify([six_link("Lightning Strike")], [PB])
    path = review_path(tmp_path, date(2026, 11, 24))
    rows = [({"name": "Hero", "class": "Witch", "level": 90, "accountName": "Secret#1"}, build)]
    assert write_review_csv(path, rows) == 1
    text = path.read_text(encoding="utf-8")
    assert "Secret" not in text
    parsed = list(csv.DictReader(text.splitlines()))
    assert parsed[0]["character_name"] == "Hero" and parsed[0]["class"] == "Witch"
    assert parsed[0]["build"] == "arch:life-attack" and parsed[0]["flags"] == "petrified_blood"
    assert parsed[0]["main_skill"] == "Lightning Strike" and parsed[0]["links"] == "6"
    assert path.parent.name == "classifier"


@pytest.mark.db
def test_write_builds_creates_the_run_and_replaces_rows(test_engine: Engine):
    build = classify([six_link("Lightning Strike")], [MOM])
    other = classify([six_link("Ice Nova", es=3000)], [CI])
    with Session(test_engine) as s:
        try:
            s.add(League(id="ClassifierTestLeague", realm="pc"))
            s.flush()
            for cid in ("clf-c1", "clf-c2"):
                s.add(
                    Character(
                        id=cid,
                        league_id="ClassifierTestLeague",
                        account_hash=hash_account_name("A", salt="s"),
                        character_name=cid,
                        class_="Witch",
                        level=90,
                    )  # fmt: skip
                )
            s.flush()
            run = ensure_agg_run(s, "ClassifierTestLeague", date(2026, 11, 24))
            assert ensure_agg_run(s, "ClassifierTestLeague", date(2026, 11, 24)).id == run.id
            assert run.status == "building"
            assert write_builds(s, run, [("clf-c1", build), ("clf-c2", other)], mode="full") == 2
            # a partial pass replaces only the given rows
            assert write_builds(s, run, [("clf-c1", other)], mode="partial") == 1
            rows = {r.character_id: r for r in s.scalars(select(CharacterBuild))}
            assert (
                rows["clf-c2"].defence == "es"
                and rows["clf-c2"].skill_node_id == "skill:es-spell-ice-nova"
            )
            assert rows["clf-c1"].defence == "es" and len(rows) == 2
            assert write_builds(s, run, [], mode="partial") == 0
            # a full pass drops characters that are no longer in the run
            assert write_builds(s, run, [("clf-c1", build)], mode="full") == 1
            assert [r.character_id for r in s.scalars(select(CharacterBuild))] == ["clf-c1"]
            with pytest.raises(ValueError):
                write_builds(s, run, [], mode="sometimes")  # type: ignore[arg-type]
            assert run.classifier_version == "1"
        finally:
            s.rollback()


# ---------------------------------------------------------------- P2-B2 review fixes


def test_petrified_blood_as_a_skill_gem_or_a_tree_node_and_never_the_main_skill():
    gem_item = group_item(
        "Helm", "Vaal Regalia", (0, "Petrified Blood", False), (0, SUP, True), (0, SUP, True)
    )
    with_gem = classify([six_link("Lightning Strike"), gem_item])
    assert with_gem.flags == ["petrified_blood"] and with_gem.main_skill == "Lightning Strike"
    assert classify([six_link("Lightning Strike")], [PB]).flags == ["petrified_blood"]
    both = classify([six_link("Lightning Strike"), gem_item], [PB])
    assert both.flags == ["petrified_blood"]  # listed once


def test_gems_without_a_usable_name_never_make_a_node():
    nameless = group_item("BodyArmour", "Vaal Regalia", (0, "!!!", False), (0, SUP, True))
    b = classify([nameless])
    assert b.main_skill is None and b.skill_node_id is None
    mixed = classify([nameless, six_link("Ice Nova", inv="Helm")])
    assert mixed.skill_node_id == "skill:life-spell-ice-nova"
    assert not (mixed.skill_node_id or "").endswith("-")


def test_vaal_gems_use_the_plain_gems_tags_and_slug():
    b = classify([six_link("Vaal Lightning Strike")])
    assert b.damage == "attack" and b.damage_source == "tags"  # tags come from Lightning Strike
    assert b.skill_node_id == "skill:life-attack-lightning-strike"


def test_links_are_the_sockets_of_the_group_not_the_gems():
    # six linked sockets but only three gems socketed
    item = gear(
        "BodyArmour",
        "Vaal Regalia",
        groups=[0] * 6,
        gems=[gem("Lightning Strike", 0), gem(SUP, 1, support=True), gem(SUP, 2, support=True)],
    )
    assert classify([item]).main_skill_links == 6


def test_non_damage_tags_are_the_short_list():
    from backend.classifier import rules

    assert rules.NON_DAMAGE_TAGS == {"aura", "curse", "guard", "warcry", "banner", "mark"}

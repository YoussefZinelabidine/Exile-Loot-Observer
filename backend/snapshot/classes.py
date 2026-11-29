"""Item classes of the patch file (owner decision P3-5): data, edit here.

Keys are RePoE ``item_class`` names. A class whose poe.re group is missing from the poe.re file
simply gets no search fragments; the poe.re importer, however, rejects a file that lacks any
scored class (``importers.checks``).

Confirmed 2026-11-29 against RePoE 3.30.0.4.3 and poe.re 3.30.0.4.3: all poe.re group names below
match poe.re's real groups, and RePoE files Large, Medium and Small Cluster Jewel under item class
"Jewel" (so the name-based cluster detection is right).

STILL UNVERIFIED: the trade-site category ids (``trade_category``, e.g. ``weapon.oneaxe``). Check
them against the trade site's filters later; the cluster-jewel category is left empty.
"""

from dataclasses import dataclass

CLUSTER_KEY = "Cluster Jewel"  # our own key: RePoE files cluster jewels under another class
CLUSTER_MARKERS = ("cluster jewel",)  # base name (lower case) marks a cluster jewel


@dataclass(frozen=True)
class ClassSpec:
    key: str  # RePoE item_class (or CLUSTER_KEY)
    label: str
    poere_basetype: str | None
    trade_category: str | None
    max_prefixes: int = 3
    max_suffixes: int = 3
    bench_craftable: bool = True
    scored: bool = True


def _gear(key: str, label: str, poere: str | None, trade: str | None) -> ClassSpec:
    return ClassSpec(key, label, poere, trade)


SPECS: tuple[ClassSpec, ...] = (
    _gear("Ring", "Ring", "Rings", "accessory.ring"),
    _gear("Amulet", "Amulet", "Amulets", "accessory.amulet"),
    _gear("Belt", "Belt", "Belts", "accessory.belt"),
    _gear("Helmet", "Helmet", "Helmets", "armour.helmet"),
    _gear("Body Armour", "Body Armour", "Body Armours", "armour.chest"),
    _gear("Gloves", "Gloves", "Gloves", "armour.gloves"),
    _gear("Boots", "Boots", "Boots", "armour.boots"),
    _gear("Shield", "Shield", "Shields", "armour.shield"),
    _gear("Quiver", "Quiver", "Quivers", "armour.quiver"),
    _gear("Bow", "Bow", "Bows", "weapon.bow"),
    _gear("Claw", "Claw", "Claws", "weapon.claw"),
    _gear("Dagger", "Dagger", "Daggers", "weapon.dagger"),
    _gear("Rune Dagger", "Rune Dagger", "Rune Daggers", "weapon.runedagger"),
    _gear("One Hand Axe", "One Hand Axe", "One Hand Axes", "weapon.oneaxe"),
    _gear("One Hand Mace", "One Hand Mace", "One Hand Maces", "weapon.onemace"),
    _gear("One Hand Sword", "One Hand Sword", "One Hand Swords", "weapon.onesword"),
    _gear(
        "Thrusting One Hand Sword",
        "Thrusting Sword",
        "Thrusting One Hand Swords",
        "weapon.onesword",
    ),
    _gear("Sceptre", "Sceptre", "Sceptres", "weapon.sceptre"),
    _gear("Wand", "Wand", "Wands", "weapon.wand"),
    _gear("Staff", "Staff", "Staves", "weapon.staff"),
    _gear("Warstaff", "Warstaff", "Warstaves", "weapon.warstaff"),
    _gear("Two Hand Axe", "Two Hand Axe", "Two Hand Axes", "weapon.twoaxe"),
    _gear("Two Hand Mace", "Two Hand Mace", "Two Hand Maces", "weapon.twomace"),
    _gear("Two Hand Sword", "Two Hand Sword", "Two Hand Swords", "weapon.twosword"),
    ClassSpec("Jewel", "Jewel", "Jewels", "jewel.base", 2, 2, bench_craftable=False),
    ClassSpec(
        "AbyssJewel", "Abyss Jewel", "Abyss Jewels", "jewel.abyss", 2, 2, bench_craftable=False
    ),
    # Listed so the app recognises them, never scored (decision 33: price lookup comes later).
    ClassSpec(CLUSTER_KEY, "Cluster Jewel", None, None, 0, 0, bench_craftable=False, scored=False),
)
BY_KEY = {spec.key: spec for spec in SPECS}


def class_key_for(base_name: str, repoe_class: str) -> str | None:
    """Patch class key of a RePoE base, or None when the class is not in the patch file."""
    if any(marker in base_name.lower() for marker in CLUSTER_MARKERS):
        return CLUSTER_KEY
    return repoe_class if repoe_class in BY_KEY and repoe_class != CLUSTER_KEY else None

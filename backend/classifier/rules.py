"""Classifier rules as data. Edit this module to tune the classifier (week-one hand review).

NOT VERIFIED: the damage-over-time archetype (``DAMAGE_TAGS["dot"]``) rests on assumed tag names
until the real ``gems.json`` is pinned; check it in the week-one hand review.

Everything the owner may want to change lives here: thresholds, node names, the trigger / placer /
aura tables, tag sets. Names are matched case-insensitively against the item or node name.
"""

CLASSIFIER_VERSION = "1"

# ---------------------------------------------------------------- defence (P2-overview 8)
CHAOS_INOCULATION = "chaos inoculation"  # keystone: life is 1, so the build is an ES build
DEFENCE_RATIO = 1.5  # ES >= 1.5 x life -> es; life >= 1.5 x ES -> life; otherwise hybrid

# Keystones / notables that set a flag (flag name -> node names). Flags are shown in the review
# report and stored; they do not change the node ids.
FLAG_NODES: dict[str, tuple[str, ...]] = {
    "mind_over_matter": ("mind over matter",),
    "eldritch_battery": ("eldritch battery",),
    "petrified_blood": ("petrified blood",),
}

# ---------------------------------------------------------------- rough totals (documented formula)
# life  = (BASE_LIFE + LIFE_PER_LEVEL x level + flat life from gear, tree and tree jewels)
#         x (1 + sum of "% increased maximum Life" / 100)
# es    = (ES shown on armour pieces + flat "to maximum Energy Shield" elsewhere)
#         x (1 + sum of "% increased maximum Energy Shield" / 100)
# mana  = (BASE_MANA + MANA_PER_LEVEL x level + flat mana)
#         x (1 + sum of "% increased maximum Mana" / 100)
# Attributes, ascendancy, auras, flasks and jewel radii are ignored on purpose (keep it simple).
BASE_LIFE, LIFE_PER_LEVEL = 38, 12
BASE_MANA, MANA_PER_LEVEL = 34, 6

STAT_FLAT_LIFE = "base_maximum_life"
STAT_INC_LIFE = "maximum_life_+%"
STAT_FLAT_ES = "base_maximum_energy_shield"
STAT_LOCAL_ES = "local_energy_shield"  # already inside the ES shown on the armour piece
STAT_INC_ES = "maximum_energy_shield_+%"
STAT_FLAT_MANA = "base_maximum_mana"
STAT_INC_MANA = "maximum_mana_+%"
TOTAL_STATS = frozenset(
    {STAT_FLAT_LIFE, STAT_INC_LIFE, STAT_FLAT_ES, STAT_INC_ES, STAT_FLAT_MANA, STAT_INC_MANA}
)

# inventoryId prefixes that are not worn gear
NON_GEAR_INVENTORY = ("Flask", "PassiveJewels", "Weapon2", "Offhand2")

# ---------------------------------------------------------------- damage type (P2-overview 9)
DAMAGE_PRIORITY = ("minion", "dot", "spell", "attack")
# Gem tag -> damage type. RePoE has no damage-over-time gem tag in the game sense; these spellings
# are accepted. TO CONFIRM against the real gems.json in the week-one review.
DAMAGE_TAGS: dict[str, tuple[str, ...]] = {
    "minion": ("minion",),
    "dot": ("dot", "damage_over_time"),
    "spell": ("spell",),
    "attack": ("attack",),
}
DEFAULT_DAMAGE = "attack"  # when the main skill has none of the tags above (reported in the CSV)

# An active gem with one of these tags is not a damage skill (never the main skill by itself).
NON_DAMAGE_TAGS = frozenset({"aura", "curse", "guard", "warcry", "banner", "mark"})

# ---------------------------------------------------------------- main skill (P2-overview 10)
# Trigger gems: the triggered spell with the most links in the same group is the main skill.
TRIGGER_GEMS = frozenset(
    {
        "cast on critical strike support",
        "cast while channelling support",
        "arcanist brand",
        "cast when damage taken support",
    }
)
# Placer supports: totems, mines and traps. The skill they place is the active gem linked to
# them, which is already the main skill; the report notes the placement.
PLACER_GEMS: dict[str, str] = {
    "spell totem support": "totem",
    "ballista totem support": "totem",
    "swift assembly support": "trap",
    "cluster traps support": "trap",
    "trap support": "trap",
    "blastchain mine support": "mine",
    "high-impact mine support": "mine",
    "charged mines support": "mine",
    "remote mine support": "mine",
}
AURA_TAG = "aura"
AURA_STACKER_MIN_AURAS = 4
# a damage skill with at least this many links means "not an aura bot"
AURA_STACKER_DAMAGE_LINKS = 4
AURA_BOT_SLUG = "aura-bot"  # node id: skill:<defence>-<damage>-aura-bot
AURA_BOT_DEFAULT_DAMAGE = "spell"  # aura bot without any damage skill
VAAL_PREFIX = "vaal "  # "Vaal X" uses the tags and slug of X
TRIGGERED_TAGS = ("spell",)  # only spells are triggered (never the attack or channelled skill)
# Skill gems that set a flag when socketed (they are not the main skill).
FLAG_GEMS: dict[str, tuple[str, ...]] = {"petrified_blood": ("petrified blood",)}

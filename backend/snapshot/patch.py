"""Patch-file builder: ``shared/schema/patch.schema.json`` from RePoE and poe.re data.

Same output rules as ``shared/tools/gen_fixtures.py`` (which cut the fixture down to a few bases):
tier sets by the importers' rule (same domain, prefix or suffix, not essence-only, no Royale, first
matching spawn tag with weight above 0, best tier first), translations with ``[Id|Text]`` markup
reduced to ``Text``, trade ids from RePoE ``trade_stats`` of single-stat entries, poe.re fragments
matched by stat id. Unlike the fixture, every family of every scored base is included. Stat
texts of other mods that can appear on items (``text_stats``) are shipped too, without trade ids.

Bench-craftable stats (decision 35) come from ``crafting_bench_options.json``. The exact shape of
that file is not confirmed, so ``bench_craftable_stats`` parses it defensively and raises a
``BuildError`` naming the problem when the shape does not match what it expects:
a list of objects, each with ``actions.add_explicit_mod`` (or ``mod_id``) naming a mod of
``mods.json`` and ``item_classes`` listing RePoE item classes. Entries that only remove or reroll
crafted mods carry no ``add_explicit_mod`` and are skipped.
"""

from datetime import UTC, datetime
from typing import Any

from backend.importers.tiers import build_tier_set, tier_set_id
from backend.importers.translations import TRADE_TYPES, translation_entry
from backend.snapshot.classes import BY_KEY, CLUSTER_KEY, SPECS, class_key_for
from backend.snapshot.errors import BuildError

# Mods whose stat texts can appear on an item's lines even when no tier ladder holds them
# (P4-B4): crafted, veiled, delve, synthesis, essence, corrupted, exarch/eater and scourge
# implicits and enchantments. Unique-generation mods are left out (they are the stat texts of
# unique items and collide with real affix texts), except the enchant-like ones of the item
# domain (harvest / heist enchants, see ``ENCHANT_LIKE``). Base implicits are already covered by
# the base loop. The translations are shipped so such lines are recognised (without a tier).
TEXT_DOMAINS = frozenset(
    {
        "item", "crafted", "unveiled", "veiled", "delve", "jewel", "abyss_jewel",
        "synthesis_a", "synthesis_bonus", "synthesis_globals",
    }
)  # fmt: skip
ENCHANT_LIKE = ("Enchant", "Harvest")  # parts of the mod id of item-domain unique enchants
NO_TEXT_GENERATION = frozenset({"crucible_tree", "crucible_tree_mutation"})


def text_stats(mods: dict[str, Any]) -> set[str]:
    """Stat ids of every mod that can put a line on a wearable item (see ``TEXT_DOMAINS``)."""
    found: set[str] = set()
    for mod_id, mod in mods.items():
        if mod.get("domain") not in TEXT_DOMAINS:
            continue
        if mod.get("generation_type") in NO_TEXT_GENERATION:
            continue
        if mod.get("generation_type") == "unique" and not (
            mod.get("domain") == "item" and any(part in mod_id for part in ENCHANT_LIKE)
        ):
            continue
        found.update(stat["id"] for stat in mod.get("stats") or [])
    return found


def _bench_mod_id(entry: dict[str, Any]) -> str | None:
    actions = entry.get("actions")
    if isinstance(actions, dict):
        mod_id = actions.get("add_explicit_mod")
        if isinstance(mod_id, str):
            return mod_id
        return None  # a bench option that does not add a mod (remove, reroll, enchant)
    mod_id = entry.get("mod_id")
    return mod_id if isinstance(mod_id, str) else None


def bench_craftable_stats(
    options: Any, mods: dict[str, Any], class_keys: set[str]
) -> dict[str, list[str]]:
    """``{item class: sorted stat ids}`` of stats the crafting bench can add."""
    if not isinstance(options, list):
        raise BuildError("crafting_bench_options.json: expected a list of bench options")
    out: dict[str, set[str]] = {}
    parsed = 0
    for index, entry in enumerate(options):
        if not isinstance(entry, dict):
            raise BuildError(f"crafting_bench_options.json[{index}]: expected an object")
        if "actions" not in entry and "mod_id" not in entry:
            raise BuildError(
                f"crafting_bench_options.json[{index}]: no 'actions' and no 'mod_id' "
                "(the file shape changed?)"
            )
        mod_id = _bench_mod_id(entry)
        if mod_id is None:
            continue
        if mod_id not in mods:
            raise BuildError(
                f"crafting_bench_options.json[{index}]: mod {mod_id!r} is not in mods.json"
            )
        classes = entry.get("item_classes")
        if not isinstance(classes, list) or not all(isinstance(c, str) for c in classes):
            raise BuildError(f"crafting_bench_options.json[{index}]: 'item_classes' is not a list")
        parsed += 1
        stats = {s["id"] for s in mods[mod_id].get("stats") or []}
        for item_class in classes:
            if item_class in class_keys:
                out.setdefault(item_class, set()).update(stats)
    if options and not parsed:
        raise BuildError("crafting_bench_options.json: no option adds a mod (shape mismatch)")
    if parsed and not out:
        raise BuildError(
            "crafting_bench_options.json: no option lists a scored item class in 'item_classes' "
            "(shape mismatch)"
        )
    return {k: sorted(v) for k, v in out.items()}


def _released_bases(base_items: dict[str, Any]) -> list[tuple[str, dict[str, Any], str]]:
    """``(name, base, class key)`` of released bases in scored or listed classes, first per name."""
    seen: set[str] = set()
    out = []
    for key in sorted(base_items):
        base = base_items[key]
        if base.get("release_state") != "released" or "item_class" not in base:
            continue
        name = base["name"]
        class_key = class_key_for(name, base["item_class"])
        if class_key is None or name in seen:
            continue
        seen.add(name)
        out.append((name, base, class_key))
    return out


def build_patch_document(
    *,
    mods: dict[str, Any],
    base_items: dict[str, Any],
    stat_translations: list[dict[str, Any]],
    crafting_bench_options: Any,
    poere_items: list[dict[str, Any]],
    repoe_version: str,
    poere_patch: str,
    poere_commit: str | None = None,
    built_at: datetime | None = None,
) -> dict[str, Any]:
    bases = _released_bases(base_items)
    if not bases:
        raise BuildError("no released base of a scored class in base_items.json")

    tier_sets: dict[str, dict[str, Any]] = {}
    bases_out: dict[str, Any] = {}
    class_stats: dict[str, set[str]] = {}
    all_stats: set[str] = set()
    present: set[str] = set()
    for name, base, class_key in sorted(bases, key=lambda b: b[0]):
        present.add(class_key)
        if class_key == CLUSTER_KEY:
            tier_set = f"{CLUSTER_KEY}|{'+'.join(sorted(base['tags']))}"
            tier_sets.setdefault(tier_set, {})
            implicit_ids: list[str] = []
        else:
            tier_set = tier_set_id(base)
            if tier_set not in tier_sets:
                tier_sets[tier_set] = build_tier_set(mods, base)
            implicit_ids = [s["id"] for i in base.get("implicits") or [] for s in mods[i]["stats"]]
        stats = class_stats.setdefault(class_key, set())
        for family in tier_sets[tier_set].values():
            stats.update(family["stat_ids"])
        stats.update(implicit_ids)
        bases_out[name] = {
            "item_class": class_key,
            "tier_set": tier_set,
            "drop_level": base["drop_level"],
            "implicit_stat_ids": implicit_ids,
        }
    for stats in class_stats.values():
        all_stats |= stats

    poere_groups = {group["basetype"]: group for group in poere_items}
    craftable = bench_craftable_stats(
        crafting_bench_options, mods, {k for k in present if k != CLUSTER_KEY}
    )

    item_classes: dict[str, Any] = {}
    for spec in SPECS:
        if spec.key not in present:
            continue
        info: dict[str, Any] = {
            "scored": spec.scored,
            "label": spec.label,
            "max_prefixes": spec.max_prefixes,
            "max_suffixes": spec.max_suffixes,
            "bench_craftable": spec.bench_craftable,
        }
        if spec.scored:
            info["craftable_stat_ids"] = craftable.get(spec.key, []) if spec.bench_craftable else []
        if spec.poere_basetype and spec.poere_basetype in poere_groups:
            info["poere_basetype"] = spec.poere_basetype
        if spec.trade_category:
            info["trade_category"] = spec.trade_category
        item_classes[spec.key] = info

    entry_of: dict[str, dict[str, Any]] = {}
    for entry in stat_translations:
        if "English" not in entry:
            continue
        for stat_id in entry["ids"]:
            entry_of.setdefault(stat_id, entry)
    translations: list[dict[str, Any]] = []
    trade_ids: dict[str, dict[str, str]] = {}
    seen: set[tuple[str, ...]] = set()
    for stat_id in sorted(all_stats | text_stats(mods)):
        entry = entry_of.get(stat_id)
        if entry is None:
            continue
        key = tuple(entry["ids"])
        if key not in seen:
            seen.add(key)
            translations.append(translation_entry(entry))
        if len(entry["ids"]) == 1 and stat_id in all_stats:
            found = {
                t["type"]: t["id"]
                for t in entry.get("trade_stats") or []
                if t.get("type") in TRADE_TYPES
            }
            if found:
                trade_ids[stat_id] = found

    fragments: dict[str, list[dict[str, Any]]] = {}
    for class_key, info in item_classes.items():
        if not info["scored"]:
            continue
        group = poere_groups.get(info.get("poere_basetype", ""))
        found_fragments: list[dict[str, Any]] = []
        for category in (group or {}).get("categoryRegex") or []:
            if category["category"] not in ("prefix", "suffix"):
                continue
            for modifier in category["modifiers"]:
                ids = [s["id"] for s in modifier["stats"]]
                if ids and set(ids) <= class_stats[class_key]:
                    found_fragments.append(
                        {
                            "stat_ids": ids,
                            "affix": modifier["affixtype"].lower(),
                            "category": category["category"],
                            "text": modifier["desc"],
                            "regex": modifier["regex"],
                            "number": {
                                "before": modifier["before"],
                                "on": modifier["on"],
                                "after": modifier["after"],
                            },
                        }
                    )
        fragments[class_key] = found_fragments

    sources: dict[str, str] = {"repoe_version": repoe_version, "poere_patch": poere_patch}
    if poere_commit:
        sources["poere_commit"] = poere_commit
    stamp = (built_at or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema": "elo.patch",
        "schema_version": 1,
        "game_patch": repoe_version,
        "sources": sources,
        "built_at": stamp,
        "item_classes": item_classes,
        "bases": bases_out,
        "tier_sets": tier_sets,
        "translations": translations,
        "trade_ids": trade_ids,
        "search_fragments": fragments,
    }


__all__ = ["BY_KEY", "bench_craftable_stats", "build_patch_document"]

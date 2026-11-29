"""Main skill and damage type from socketed gems (character API ``items[*].socketedItems``).

Shapes used (character API ``get-items``): an item has ``sockets: [{"group": int, "attr": str}]``
and ``socketedItems``; a gem entry has ``socket`` (index into ``sockets``), ``typeLine``,
``support`` (true for supports), ``frameType`` 4 and ``properties`` with a ``Level`` value.

Links of a gem are the sockets of its link group on the item (``sockets[*].group``), not the number
of gems in the group.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from backend.classifier import rules


def base_gem_name(name: str) -> str:
    """``Vaal Lightning Strike`` -> ``Lightning Strike`` (tags and slug use the plain gem)."""
    if name.lower().startswith(rules.VAAL_PREFIX):
        return name[len(rules.VAAL_PREFIX) :]
    return name


def slug(name: str) -> str:
    """``Lightning Strike`` -> ``lightning-strike`` (node id suffix); ``Vaal X`` slugs as ``X``."""
    return re.sub(r"[^a-z0-9]+", "-", base_gem_name(name).lower()).strip("-")


class GemIndex:
    """RePoE ``gems.json`` by gem display name."""

    def __init__(self, gems: dict[str, Any]):
        self._by_name: dict[str, dict[str, Any]] = {}
        for entry in gems.values():
            name = (entry.get("base_item") or {}).get("display_name")
            if name:
                self._by_name[name.lower()] = entry

    @classmethod
    def from_json(cls, text: str) -> "GemIndex":
        return cls(json.loads(text))

    def _entry(self, name: str) -> dict[str, Any] | None:
        return self._by_name.get(name.lower()) or self._by_name.get(base_gem_name(name).lower())

    def tags(self, name: str) -> frozenset[str]:
        entry = self._entry(name)
        return frozenset(entry.get("tags") or []) if entry else frozenset()

    def is_support(self, name: str) -> bool | None:
        entry = self._entry(name)
        return None if entry is None else bool(entry.get("is_support"))


@dataclass(frozen=True)
class Gem:
    name: str
    level: int
    support: bool
    tags: frozenset[str]
    item_index: int
    socket: int
    group: tuple[int, int]  # (item index, link group)
    links: int  # sockets in the link group


@dataclass
class MainSkill:
    gem: Gem | None  # None for an aura bot or a character without an active gem
    slug: str | None  # gem slug, or "aura-bot"; the node id is built with defence and damage
    links: int | None
    damage: str
    damage_source: str  # "tags" or "default"
    notes: list[str] = field(default_factory=list)


def skill_node_id(defence: str, damage: str, skill_slug: str | None) -> str | None:
    """``skill:<defence>-<damage>-<slug>`` (decision P2-35); None without a skill."""
    return f"skill:{defence}-{damage}-{skill_slug}" if skill_slug else None


def _level(entry: dict[str, Any]) -> int:
    for prop in entry.get("properties") or []:
        if prop.get("name") == "Level" and prop.get("values"):
            match = re.search(r"\d+", str(prop["values"][0][0]))
            if match:
                return int(match.group())
    return 1


def socketed_gems(items: list[dict[str, Any]], gems: GemIndex) -> list[Gem]:
    """All gems in equipped items, with their link group. Gems with an empty slug are dropped."""
    out: list[Gem] = []
    for item_index, item in enumerate(items):
        if str(item.get("inventoryId", "")).startswith(rules.NON_GEAR_INVENTORY):
            continue
        sockets = item.get("sockets") or []
        for entry in item.get("socketedItems") or []:
            if entry.get("frameType") != 4 and "support" not in entry:
                continue  # a jewel in a socket, not a gem
            socket = entry.get("socket", 0)
            if not 0 <= socket < len(sockets):
                continue
            name = entry.get("typeLine") or entry.get("baseType") or ""
            if not slug(name):
                continue  # no usable name: never emit a node id from it
            support = entry.get("support")
            if support is None:
                support = bool(gems.is_support(name))
            group = sockets[socket].get("group", 0)
            out.append(
                Gem(
                    name=name,
                    level=_level(entry),
                    support=bool(support),
                    tags=gems.tags(name),
                    item_index=item_index,
                    socket=socket,
                    group=(item_index, group),
                    links=sum(1 for s in sockets if s.get("group", 0) == group),
                )
            )
    return out


def flag_gems(gems: list[Gem]) -> set[str]:
    """Flags set by socketed skill gems (Petrified Blood)."""
    names = {g.name.lower() for g in gems}
    return {flag for flag, gem_names in rules.FLAG_GEMS.items() if names & set(gem_names)}


def _is_flag_gem(gem: Gem) -> bool:
    return any(gem.name.lower() in names for names in rules.FLAG_GEMS.values())


def _is_damage_skill(gem: Gem) -> bool:
    if gem.support or gem.tags & rules.NON_DAMAGE_TAGS or _is_flag_gem(gem):
        return False
    return bool(gem.tags & {t for tags in rules.DAMAGE_TAGS.values() for t in tags})


def damage_type(tags: frozenset[str]) -> tuple[str, str]:
    """``(damage, source)``: first of minion, dot, spell, attack whose tag the gem has."""
    for damage in rules.DAMAGE_PRIORITY:
        if tags & set(rules.DAMAGE_TAGS[damage]):
            return damage, "tags"
    return rules.DEFAULT_DAMAGE, "default"


def pick_main_skill(gems: list[Gem]) -> MainSkill:
    groups: dict[tuple[int, int], list[Gem]] = {}
    for gem in gems:
        groups.setdefault(gem.group, []).append(gem)

    def supports(gem: Gem) -> int:
        return sum(1 for g in groups[gem.group] if g.support)

    def order(gem: Gem) -> tuple[int, int, int, int]:
        # most linked supports, then higher gem level, then first in socket order
        return (supports(gem), gem.level, -gem.item_index, -gem.socket)

    actives = [g for g in gems if not g.support and not _is_flag_gem(g)]
    damage_skills = [g for g in actives if _is_damage_skill(g)]
    notes: list[str] = []

    def result(gem: Gem | None, skill_slug: str | None, damage_from: Gem | None) -> MainSkill:
        damage, source = damage_type(damage_from.tags if damage_from else frozenset())
        if gem is not None and damage_from is gem:
            kinds = {
                rules.PLACER_GEMS[g.name.lower()]
                for g in groups[gem.group]
                if g.name.lower() in rules.PLACER_GEMS
            }
            if kinds:
                notes.append("places a " + "/".join(sorted(kinds)))
        return MainSkill(gem, skill_slug, gem.links if gem else None, damage, source, notes)

    # Aura stacker: enough auras and no damage skill with enough links.
    aura_names = {g.name for g in actives if rules.AURA_TAG in g.tags}
    big_damage = [g for g in damage_skills if g.links >= rules.AURA_STACKER_DAMAGE_LINKS]
    if len(aura_names) >= rules.AURA_STACKER_MIN_AURAS and not big_damage:
        best = max(damage_skills, key=order) if damage_skills else None
        notes.append(f"aura stacker ({len(aura_names)} auras)")
        main = result(None, rules.AURA_BOT_SLUG, best)
        if best is None:  # no damage skill at all
            main.damage, main.damage_source = rules.AURA_BOT_DEFAULT_DAMAGE, "default"
        return main

    # Trigger groups (P2-36): only triggered spells count, and the group must have at least as
    # many links as the best damage group that is not a trigger group.
    def in_trigger_group(gem: Gem) -> bool:
        return any(t.name.lower() in rules.TRIGGER_GEMS for t in groups[gem.group])

    triggered = [
        g
        for g in damage_skills
        if in_trigger_group(g)
        and g.name.lower() not in rules.TRIGGER_GEMS
        and g.tags & set(rules.TRIGGERED_TAGS)
    ]
    if triggered:
        best_triggered = max(triggered, key=order)
        others = [g for g in damage_skills if not in_trigger_group(g)]
        if not others or best_triggered.links >= max(g.links for g in others):
            notes.append("trigger override")
            return result(best_triggered, slug(best_triggered.name), best_triggered)

    pool = damage_skills or [g for g in actives if rules.AURA_TAG not in g.tags] or actives
    if not pool:
        return MainSkill(None, None, None, rules.DEFAULT_DAMAGE, "default", ["no active gem"])
    best = max(pool, key=order)
    return result(best, slug(best.name), best)

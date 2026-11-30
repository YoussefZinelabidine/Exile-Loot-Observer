"""Rough life, ES and mana totals (formula in ``rules.py``).

Sources: worn items (normaliser rows; uniques and lines the normaliser could not place are read
with the stat-text matcher), abyss jewels in item sockets, allocated passive nodes and tree jewels.
"""

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from backend.classifier import rules
from backend.normaliser import Normaliser, NormaliserError, PatchIndex, UnrecognisedSummary
from backend.normaliser.modtext import mod_entry_text
from backend.normaliser.normalise import SOURCE_KEYS

_MOD_KEYS = [key for key, _ in SOURCE_KEYS]


@dataclass
class Totals:
    life: int
    es: int
    mana: int
    stats: Counter[str]
    notes: list[str]


def _property_es(item: dict[str, Any]) -> int:
    for prop in item.get("properties") or []:
        if prop.get("name") == "Energy Shield" and prop.get("values"):
            match = re.search(r"\d+", str(prop["values"][0][0]))
            return int(match.group()) if match else 0
    return 0


def _add_line(line: str, patch: PatchIndex, has_local_es: bool, into: Counter[str]) -> None:
    """Add one mod line through the stat-text matcher (the first reading with a stat we use)."""
    for match in patch.match_line(line):
        for stat_id, value in zip(match.stat_ids, match.values, strict=True):
            if stat_id in (rules.STAT_LOCAL_ES, rules.STAT_FLAT_ES):
                if not has_local_es:  # on armour the ES is local and already counted
                    into[rules.STAT_FLAT_ES] += value
                return
            if stat_id in rules.TOTAL_STATS:
                into[stat_id] += value
                return


def item_stats(
    item: dict[str, Any],
    normaliser: Normaliser,
    patch: PatchIndex,
    notes: list[str],
    summary: UnrecognisedSummary | None = None,
) -> Counter[str]:
    """Life / ES / mana stat contributions of one item (or tree jewel)."""
    into: Counter[str] = Counter()
    es_on_armour = _property_es(item)
    into[rules.STAT_FLAT_ES] += es_on_armour  # local ES mods are already inside this number
    rarity = item.get("rarity") or ("Unique" if item.get("frameType") in (3, 9) else "")
    placed = False
    if rarity != "Unique":
        try:
            result = normaliser.character_item(item)
        except NormaliserError as exc:
            notes.append(f"{exc.code}: {item.get('typeLine', '?')}")
        else:
            placed = True
            if summary is not None:
                summary.add(result)
            for mod in result.mods:
                for stat_id, value in zip(mod.stat_ids, mod.values, strict=True):
                    if stat_id == rules.STAT_FLAT_ES:
                        if es_on_armour == 0:
                            into[stat_id] += value
                    elif stat_id in rules.TOTAL_STATS:
                        into[stat_id] += value
            lines = list(result.unrecognised)  # still readable by the text matcher
            for line in lines:
                _add_line(line, patch, es_on_armour > 0, into)
    if not placed:
        for key in _MOD_KEYS:
            for entry in item.get(key) or []:
                text = mod_entry_text(entry)  # same text as the normaliser; invalid entries skipped
                for line in (text or "").split("\n"):
                    _add_line(line.strip(), patch, es_on_armour > 0, into)
    return into


def compute_totals(
    character: dict[str, Any],
    items: list[dict[str, Any]],
    passive: dict[str, Any],
    tree_nodes: list[Any],
    normaliser: Normaliser,
    patch: PatchIndex,
    summary: UnrecognisedSummary | None = None,
) -> Totals:
    stats: Counter[str] = Counter()
    notes: list[str] = []
    for item in items:
        if str(item.get("inventoryId", "")).startswith(rules.NON_GEAR_INVENTORY):
            continue
        stats.update(item_stats(item, normaliser, patch, notes, summary))
        for socketed in item.get("socketedItems") or []:
            if socketed.get("frameType") != 4 and "support" not in socketed:  # abyss jewel
                stats.update(item_stats(socketed, normaliser, patch, notes, summary))
    for node in tree_nodes:
        for line in node.stats:
            _add_line(line, patch, False, stats)
    for jewel in passive.get("items") or []:
        stats.update(item_stats(jewel, normaliser, patch, notes, summary))

    level = int(character.get("level") or 1)
    life = (rules.BASE_LIFE + rules.LIFE_PER_LEVEL * level + stats[rules.STAT_FLAT_LIFE]) * (
        1 + stats[rules.STAT_INC_LIFE] / 100
    )
    es = stats[rules.STAT_FLAT_ES] * (1 + stats[rules.STAT_INC_ES] / 100)
    mana = (rules.BASE_MANA + rules.MANA_PER_LEVEL * level + stats[rules.STAT_FLAT_MANA]) * (
        1 + stats[rules.STAT_INC_MANA] / 100
    )
    return Totals(round(life), round(es), round(mana), stats, notes)

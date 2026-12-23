"""Classify one character: defence, damage, flags, main skill and node ids."""

from dataclasses import dataclass, field
from typing import Any

from backend.classifier import rules
from backend.classifier.skills import (
    GemIndex,
    flag_gems,
    pick_main_skill,
    skill_node_id,
    socketed_gems,
)
from backend.classifier.totals import compute_totals
from backend.classifier.tree import TreeIndex
from backend.normaliser import Normaliser, PatchIndex, UnrecognisedSummary


@dataclass
class ClassifierContext:
    patch: PatchIndex
    normaliser: Normaliser
    gems: GemIndex
    tree: TreeIndex
    # Collects the unrecognised mod lines of one pass; ``classify_league`` resets and logs it.
    summary: UnrecognisedSummary = field(default_factory=UnrecognisedSummary)


@dataclass
class Build:
    defence: str  # life / es / hybrid
    damage: str  # attack / spell / minion / dot
    flags: list[str]
    arch_node_id: str
    main_skill: str | None
    skill_node_id: str | None
    main_skill_links: int | None
    life_total: int
    es_total: int
    mana_total: int
    classifier_version: str = rules.CLASSIFIER_VERSION
    items_sha256: str | None = None  # raw_gear sha256 this build was classified from
    passives_sha256: str | None = None
    damage_source: str = "tags"  # "default" when the main skill had no damage tag
    notes: list[str] = field(default_factory=list)


def defence_type(life: int, es: int, chaos_inoculation: bool) -> str:
    """CI -> es; ES >= 1.5 x life -> es; life >= 1.5 x ES -> life; otherwise hybrid."""
    if chaos_inoculation:
        return "es"
    if es >= rules.DEFENCE_RATIO * life:
        return "es"
    if life >= rules.DEFENCE_RATIO * es:
        return "life"
    return "hybrid"


def classify_character(
    character: dict[str, Any],
    items: list[dict[str, Any]],
    passive: dict[str, Any],
    ctx: ClassifierContext,
) -> Build:
    """``character``: ``{"level", "class", ...}``; ``items``: ``get-items`` ``items``;
    ``passive``: the ``get-passive-skills`` response (``hashes``, ``items`` = tree jewels)."""
    nodes = ctx.tree.allocated(passive)
    names = {n.name.lower() for n in nodes}
    gems = socketed_gems(items, ctx.gems)
    flags = sorted(
        {
            flag
            for flag, node_names in rules.FLAG_NODES.items()
            if any(name in names for name in node_names)
        }
        | flag_gems(gems)  # Petrified Blood is also a skill gem
    )
    totals = compute_totals(
        character, items, passive, nodes, ctx.normaliser, ctx.patch, ctx.summary
    )
    # Chaos Inoculation sets life to 1: report that instead of the ignored life pool.
    ci = rules.CHAOS_INOCULATION in names
    life_total = 1 if ci else totals.life
    defence = defence_type(totals.life, totals.es, ci)

    main = pick_main_skill(gems)
    return Build(
        defence=defence,
        damage=main.damage,
        flags=flags,
        arch_node_id=f"arch:{defence}-{main.damage}",
        main_skill=main.gem.name if main.gem else None,
        skill_node_id=skill_node_id(defence, main.damage, main.slug),
        main_skill_links=main.links,
        life_total=life_total,
        es_total=totals.es,
        mana_total=totals.mana,
        damage_source=main.damage_source,
        notes=[*main.notes, *totals.notes],
    )

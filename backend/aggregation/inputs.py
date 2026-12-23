"""Load the population of one run from the database: builds, normalised gear, natural rates.

Reads only. Counting rare items only is a known bias (P2-40): magic items, e.g. magic jewels,
are missing. Gear comes from ``raw_gear`` (gzip JSON of the character API): ``items`` rows hold
``{"items": [...]}`` (worn items, abyss jewels in sockets) and ``passives`` rows hold tree jewels
in ``items``. Only rare items are counted (the natural baseline models rares); uniques, magic and
normal items, flasks and gems are skipped, as are items the normaliser refuses.
"""

import gzip
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.aggregation.compute import CharacterObs, ItemObs, NaturalTable
from backend.aggregation.params import AggParams
from backend.common.eligibility import eligible_conditions
from backend.common.models import (
    AggRun,
    Character,
    CharacterBuild,
    NaturalRate,
    NaturalRateRun,
    RawGear,
)
from backend.normaliser import Normaliser, NormaliserError, PatchIndex, UnrecognisedSummary
from backend.scoring.score import gate_limit

NOT_WORN = ("Flask", "Weapon2", "Offhand2")  # flasks and the weapon swap are not counted
CHUNK = 500


@dataclass
class Population:
    chars: list[CharacterObs]
    items: list[ItemObs]
    natural: NaturalTable
    characters_without_gear: int
    oldest_gear_days: float | None
    ladder_coverage: float | None


def band_for(ilvl: int, bands: list[list[int | None]]) -> tuple[int, int | None] | None:
    for low, high in bands:
        if low <= ilvl and (high is None or ilvl <= high):  # type: ignore[operator]
            return low, high  # type: ignore[return-value]
    return None


def qualifying_stats(
    mods: list[Any], tier_set: dict[str, Any], params: AggParams
) -> frozenset[str]:
    """Stats with an explicit or fractured roll inside the tier gate (the shared ``gate_limit``)."""
    stats: set[str] = set()
    for mod in mods:
        if mod.source not in ("explicit", "fractured") or mod.tier is None or not mod.family:
            continue
        family = tier_set.get(mod.family)
        if not family:
            continue
        limit = gate_limit(len(family["tiers"]), params.top_fraction, params.always_top_tiers)
        if mod.tier <= limit:
            stats.update(mod.stat_ids)
    return frozenset(stats)


def item_observation(
    item: dict[str, Any],
    account: str,
    character_id: str,
    normaliser: Normaliser,
    patch: PatchIndex,
    bands: list[list[int | None]],
    params: AggParams,
    summary: UnrecognisedSummary | None = None,
) -> ItemObs | None:
    try:
        result = normaliser.character_item(item)
    except NormaliserError:
        return None
    if summary is not None:
        summary.add(result)
    info = result.item
    if info["rarity"] != "Rare":
        return None
    class_info = patch.item_classes.get(info["item_class"])
    base_info = patch.bases.get(info["base"])
    if not class_info or not class_info.get("scored") or not base_info:
        return None
    band = band_for(info["ilvl"], bands)
    if band is None:
        return None
    tier_set = patch.tier_sets.get(base_info["tier_set"], {})
    return ItemObs(
        account,
        character_id,
        info["item_class"],
        info["base"],
        base_info["tier_set"],
        band[0],
        band[1],
        qualifying_stats(result.mods, tier_set, params),
    )


def _body(row: RawGear | None) -> dict[str, Any]:
    if row is None:
        return {}
    parsed = json.loads(gzip.decompress(row.body))
    return parsed if isinstance(parsed, dict) else {}


def _gear_items(body: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in body.get("items") or []:
        if str(item.get("inventoryId", "")).startswith(NOT_WORN):
            continue
        out.append(item)
        out.extend(
            s
            for s in item.get("socketedItems") or []
            if s.get("frameType") != 4 and "support" not in s
        )  # abyss jewels
    return out


def load_natural(session: Session, natural_run: NaturalRateRun) -> NaturalTable:
    rows = session.execute(
        select(
            NaturalRate.tier_set, NaturalRate.ilvl_band_min, NaturalRate.stat_id, NaturalRate.rate
        ).where(NaturalRate.run_id == natural_run.id)
    )
    if natural_run.floor <= 0:
        raise ValueError("natural rates need a positive floor (p_exp can never be 0)")
    return NaturalTable({(t, b, s): r for t, b, s, r in rows}, natural_run.floor)


def load_population(
    session: Session,
    run: AggRun,
    natural_run: NaturalRateRun,
    patch: PatchIndex,
    normaliser: Normaliser,
    params: AggParams,
    summary: UnrecognisedSummary | None = None,
) -> Population:
    builds = session.execute(
        select(CharacterBuild, Character.account_hash)
        .join(Character, Character.id == CharacterBuild.character_id)
        .where(CharacterBuild.run_id == run.id, *eligible_conditions(run.run_date))
        .order_by(CharacterBuild.character_id)
    ).all()
    chars = [
        CharacterObs(b.character_id, account, b.arch_node_id, b.skill_node_id, b.main_skill)
        for b, account in builds
    ]
    account_of = {c.character_id: c.account for c in chars}
    bands = natural_run.ilvl_bands

    items: list[ItemObs] = []
    with_gear: set[str] = set()
    oldest: datetime | None = None
    for start in range(0, len(chars), CHUNK):
        ids = [c.character_id for c in chars[start : start + CHUNK]]
        rows: dict[tuple[str, str], RawGear] = {
            (r.character_id, r.kind): r
            for r in session.scalars(select(RawGear).where(RawGear.character_id.in_(ids)))
        }
        for cid in ids:
            gear = rows.get((cid, "items"))
            passives = rows.get((cid, "passives"))
            if gear is None:
                continue
            with_gear.add(cid)
            if oldest is None or gear.fetched_at < oldest:
                oldest = gear.fetched_at
            raw_items = _gear_items(_body(gear)) + list(_body(passives).get("items") or [])
            for raw in raw_items:
                obs = item_observation(
                    raw, account_of[cid], cid, normaliser, patch, bands, params, summary
                )
                if obs is not None:
                    items.append(obs)

    # Coverage: public characters seen in the latest ladder pull that have fetched gear.
    latest = session.scalar(
        select(func.max(Character.last_seen_on_ladder)).where(Character.league_id == run.league_id)
    )
    in_pull: set[str] = set()
    if latest is not None:
        in_pull = set(
            session.scalars(
                select(Character.id).where(
                    Character.league_id == run.league_id,
                    Character.is_public.is_(True),
                    Character.last_seen_on_ladder == latest,
                )
            )
        )
    coverage = len(with_gear & in_pull) / len(in_pull) if in_pull else None
    run_end = datetime.combine(run.run_date + timedelta(days=1), datetime.min.time(), UTC)
    oldest_days = (run_end - oldest).total_seconds() / 86400 if oldest else None
    return Population(
        chars,
        items,
        load_natural(session, natural_run),
        len(chars) - len(with_gear),
        oldest_days,
        coverage,
    )


def newest_natural_run(session: Session, game_patch: str) -> NaturalRateRun | None:
    return session.scalars(
        select(NaturalRateRun)
        .where(NaturalRateRun.patch == game_patch)
        .order_by(NaturalRateRun.created_at.desc(), NaturalRateRun.id.desc())
        .limit(1)
    ).first()


__all__ = ["Population", "item_observation", "load_natural", "load_population"]

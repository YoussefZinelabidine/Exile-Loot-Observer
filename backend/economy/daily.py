"""Economy sections of the daily file: ``base_values``, ``special_prices``, ``currency``.

Rules (P4-B1): lines with fewer than 10 listings are dropped. Base values: not corrupted, item
level and a single (or no) influence known, one line per (base, min_ilvl, influence) (the one
with the most listings). The cap (10,000 lines) never cuts inside a (base, influence) group:
plain groups come first, then influenced ones, each ordered by their dearest line, and whole
groups are added while the total stays within the cap. Uniques and cluster jewels: one line per
key (uniques: name + base; cluster jewels: name + base + variant) with the lowest chaos (its
variant and links are kept); the line is dropped when that lowest price is below 1 chaos.

Known limitations: a unique whose only line passing the listing filter is a linked one has that
price used for unlinked items too. Cluster jewel lines carry no item level yet.
"""

from typing import Any

from backend.economy.parse import INFLUENCES
from backend.economy.store import EconomyData

MIN_LISTINGS = 10
MAX_BASE_VALUES = 10_000
MIN_SPECIAL_CHAOS = 1.0


def _chaos(value: float) -> float:
    return round(value, 2)


def _base_values(rows: list[Any]) -> list[dict[str, Any]]:
    best: dict[tuple[str, int, str | None], Any] = {}
    for r in rows:
        if r.listing_count < MIN_LISTINGS or r.corrupted or r.ilvl is None or r.chaos <= 0:
            continue
        if r.influence is not None and r.influence not in INFLUENCES:  # several influences
            continue
        base = r.base_type or r.name
        key = (base, r.ilvl, r.influence)
        if key not in best or r.listing_count > best[key].listing_count:
            best[key] = r
    groups: dict[tuple[str, str | None], list[Any]] = {}
    for (base, ilvl, influence), r in best.items():
        groups.setdefault((base, influence), []).append((ilvl, r))
    ordered = sorted(
        groups.items(),
        key=lambda kv: (
            kv[0][1] is not None,
            -max(r.chaos for _, r in kv[1]),
            kv[0][0],
            kv[0][1] or "",
        ),
    )
    out: list[dict[str, Any]] = []
    for (base, influence), lines in ordered:
        if len(out) + len(lines) > MAX_BASE_VALUES:
            continue  # never cut inside a group; a smaller later group may still fit
        out += [
            {"base": base, "min_ilvl": ilvl, "influence": influence, "chaos": _chaos(r.chaos)}
            for ilvl, r in sorted(lines, key=lambda x: x[0])
        ]
    return out


def _specials(rows: list[Any], kind: str, *, by_variant: bool = False) -> list[dict[str, Any]]:
    lowest: dict[tuple[str, str | None, str | None], Any] = {}
    for r in rows:
        if r.listing_count < MIN_LISTINGS:
            continue
        key = (r.name, r.base_type, r.variant if by_variant else None)
        rank = (r.chaos, getattr(r, "id", 0) or 0)
        if key not in lowest or rank < (lowest[key].chaos, getattr(lowest[key], "id", 0) or 0):
            lowest[key] = r
    out = []
    for (name, base, _), r in sorted(lowest.items(), key=lambda kv: tuple(x or "" for x in kv[0])):
        if r.chaos < MIN_SPECIAL_CHAOS:
            continue
        entry: dict[str, Any] = {"kind": kind, "name": name}
        if base:
            entry["base"] = base
        entry.update(variant=r.variant, links=r.links, chaos=_chaos(r.chaos))
        out.append(entry)
    return out


def economy_sections(data: EconomyData | None) -> dict[str, Any]:
    """Keys to merge into the daily document (empty when there is no economy data)."""
    if data is None:
        return {}
    out: dict[str, Any] = {
        "base_values": _base_values(data.base_types),
        "special_prices": _specials(data.uniques, "unique")
        + _specials(data.cluster_jewels, "cluster_jewel", by_variant=True),
    }
    if data.divine_chaos is not None and data.divine_chaos > 0:
        out["currency"] = {"divine_chaos": _chaos(data.divine_chaos)}
    return out

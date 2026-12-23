"""Parse poe.ninja responses into plain rows. Defensive: a bad line is skipped, never fatal.

Observed live format (Covens, 2026-12): a BaseType line has ``name`` (the base type; there is no
``baseType`` field), ``levelRequired`` (the item level), ``itemType`` and ``variant``, which is
only the influence: null, ``Shaper``, or ``/``-joined ``Shaper/Hunter``. A variant with any other
token gives ``influence=None`` and ``ilvl=None`` (the line is then left out of the daily file).
"""

import re
from dataclasses import dataclass
from typing import Any

ITEM_TYPES = (
    "BaseType",
    "UniqueWeapon",
    "UniqueArmour",
    "UniqueAccessory",
    "UniqueJewel",
    "UniqueFlask",
    "ClusterJewel",
)
UNIQUE_TYPES = ITEM_TYPES[1:6]
INFLUENCES = ("shaper", "elder", "crusader", "redeemer", "hunter", "warlord")
MAX_ILVL = 100


@dataclass(frozen=True)
class ItemLine:
    kind: str
    name: str
    base_type: str | None
    variant: str | None
    ilvl: int | None
    influence: str | None  # lower case; several influences joined with "+"
    links: int | None
    corrupted: bool
    chaos: float
    listing_count: int


@dataclass(frozen=True)
class CurrencyRates:
    divine_chaos: float | None
    rates: dict[str, float]  # currency name -> chaos equivalent


def parse_variant(variant: Any) -> tuple[int | None, str | None]:
    """``(None, influence)`` for a BaseType variant (influences lower case, joined by "+").

    The item level is not in the variant (it is ``levelRequired``), so the first value is
    always None; the pair shape is kept for callers. Unknown token -> ``(None, None)``.
    """
    if not isinstance(variant, str) or not variant.strip():
        return None, None
    influences: list[str] = []
    for token in re.split(r"[/,+]", variant):
        token = token.strip().lower()
        if not token:
            continue
        if token not in INFLUENCES:
            return None, None
        if token not in influences:
            influences.append(token)
    return None, ("+".join(influences) if influences else None)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if value == value and abs(value) != float("inf") else None


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def parse_items(kind: str, payload: Any) -> list[ItemLine]:
    lines = payload.get("lines") if isinstance(payload, dict) else None
    out: list[ItemLine] = []
    for raw in lines if isinstance(lines, list) else []:
        if not isinstance(raw, dict):
            continue
        name = _text(raw.get("name"))
        chaos = _number(raw.get("chaosValue"))
        if name is None or chaos is None or chaos < 0:
            continue
        listing = _int(raw.get("listingCount"))
        variant = _text(raw.get("variant"))
        ilvl, influence = (None, None)
        if kind == "BaseType":
            _, influence = parse_variant(variant)
            level = _int(raw.get("levelRequired"))
            known = influence is not None or not variant
            ilvl = level if known and level and 1 <= level <= MAX_ILVL else None
        links = _int(raw.get("links"))
        out.append(
            ItemLine(
                kind=kind,
                name=name,
                base_type=_text(raw.get("baseType")) or (name if kind == "BaseType" else None),
                variant=variant,
                ilvl=ilvl,
                influence=influence,
                links=links if links else None,
                corrupted=bool(raw.get("corrupted")),
                chaos=chaos,
                listing_count=listing if listing is not None and listing >= 0 else 0,
            )
        )
    return out


def parse_currency(payload: Any) -> CurrencyRates:
    """Chaos value of every currency from the exchange overview.

    ``lines[].primaryValue`` is chaos per unit and ``items[]`` gives the names. The divine rate
    is ``1 / core.rates.divine`` (primary currency chaos), else the ``divine`` line.
    """
    if not isinstance(payload, dict):
        return CurrencyRates(None, {})
    names: dict[str, str] = {}
    for item in payload.get("items") if isinstance(payload.get("items"), list) else []:
        if isinstance(item, dict) and _text(item.get("id")) and _text(item.get("name")):
            names[item["id"]] = item["name"].strip()
    values: dict[str, float] = {}
    for raw in payload.get("lines") if isinstance(payload.get("lines"), list) else []:
        if not isinstance(raw, dict):
            continue
        key = _text(raw.get("id"))
        value = _number(raw.get("primaryValue"))
        if key and value is not None and value > 0:
            values[key] = value
    core = payload.get("core") if isinstance(payload.get("core"), dict) else {}
    rates_in = core.get("rates") if isinstance(core.get("rates"), dict) else {}
    per_divine = _number(rates_in.get("divine"))
    divine: float | None = None
    if core.get("primary") == "chaos" and per_divine and per_divine > 0:
        divine = 1 / per_divine
    elif "divine" in values:
        divine = values["divine"]
    return CurrencyRates(divine, {names.get(k, k): v for k, v in values.items()})

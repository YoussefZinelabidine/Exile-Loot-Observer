"""Trade-site currency ids -> chaos, using the poe.ninja rates of the listing's day."""

import re
from typing import Any

# trade id -> poe.ninja item name (the keys of ``economy_rates.rates``)
TRADE_CURRENCY_NAMES: dict[str, str] = {
    "chaos": "Chaos Orb",
    "divine": "Divine Orb",
    "exalted": "Exalted Orb",
    "mirror": "Mirror of Kalandra",
    "alch": "Orb of Alchemy",
    "alt": "Orb of Alteration",
    "aug": "Orb of Augmentation",
    "transmute": "Orb of Transmutation",
    "regal": "Regal Orb",
    "vaal": "Vaal Orb",
    "annul": "Orb of Annulment",
    "blessed": "Blessed Orb",
    "chisel": "Cartographer's Chisel",
    "chrome": "Chromatic Orb",
    "jewellers": "Jeweller's Orb",
    "fusing": "Orb of Fusing",
    "scour": "Orb of Scouring",
    "regret": "Orb of Regret",
    "gcp": "Gemcutter's Prism",
    "chance": "Orb of Chance",
    "ancient": "Ancient Orb",
    "wisdom": "Scroll of Wisdom",
    "portal": "Portal Scroll",
    "bauble": "Glassblower's Bauble",
    "silver": "Silver Coin",
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def to_chaos(amount: Any, currency: Any, rates: dict[str, float] | None) -> float | None:
    """Chaos equivalent of a listing price; None for an unknown currency or a bad amount."""
    if rates is None or isinstance(amount, bool) or not isinstance(amount, int | float):
        return None
    if not isinstance(currency, str) or amount <= 0:
        return None
    if currency == "chaos":
        return float(amount)
    name = TRADE_CURRENCY_NAMES.get(currency)
    rate = rates.get(name) if name else None
    if rate is None:  # a currency we have no explicit name for: match the slug of a rate name
        rate = next(
            (v for k, v in rates.items() if _slug(k) in (currency, f"{currency}-orb")), None
        )
    if not isinstance(rate, int | float) or rate <= 0:
        return None
    return float(amount) * float(rate)

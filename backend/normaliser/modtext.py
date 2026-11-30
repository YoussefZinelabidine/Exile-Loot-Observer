"""Mod entry text of the character API (decision P3-29).

The live API sends ``explicitMods`` / ``implicitMods`` entries as objects
``{"description": str, "flags": {...}}``; the older shape and ``enchantMods`` are plain strings.
Descriptions carry markup: ``[id|Label]`` and ``[Label]`` show as ``Label`` in the game.
"""

import re
from typing import Any

_MARKUP = re.compile(r"\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]")


def strip_markup(text: str) -> str:
    """``[a|B]`` -> ``B`` and ``[B]`` -> ``B``."""
    return _MARKUP.sub(r"\1", text)


def mod_entry_valid(entry: Any) -> bool:
    """A string, or an object whose ``description`` is a string. Anything else is invalid."""
    if isinstance(entry, str):
        return True
    return isinstance(entry, dict) and isinstance(entry.get("description"), str)


def mod_entry_text(entry: Any) -> str | None:
    """Clean text of one entry (markup removed), or ``None`` for an invalid entry."""
    if not mod_entry_valid(entry):
        return None
    raw = entry if isinstance(entry, str) else entry["description"]
    return strip_markup(raw)


def mod_entry_flags(entry: Any) -> dict[str, Any]:
    """The flags of an object entry; a string, a missing or a non-dict ``flags`` gives ``{}``."""
    if isinstance(entry, dict) and isinstance(entry.get("flags"), dict):
        return entry["flags"]
    return {}


def true_flags(entry: Any) -> set[str]:
    """Names of the flags with a truthy value (a false value is no flag)."""
    return {str(k) for k, v in mod_entry_flags(entry).items() if v}

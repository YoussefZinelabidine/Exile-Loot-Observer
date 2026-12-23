"""Hand-review report for the owner's week-one check: one CSV row per classified character.

Columns hold character names only (never account names or hashes).
"""

import csv
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from backend.classifier.classify import Build

COLUMNS = (
    "character_name",
    "class",
    "level",
    "build",
    "skill_node",
    "defence",
    "damage",
    "damage_source",
    "flags",
    "life",
    "es",
    "mana",
    "main_skill",
    "links",
    "notes",
)


def review_path(data_dir: Path, run_date: date) -> Path:
    return Path(data_dir) / "classifier" / f"review-{run_date.isoformat()}.csv"


def write_review_csv(path: Path, rows: Iterable[tuple[dict[str, Any], Build]]) -> int:
    """Write ``(character, build)`` rows; ``character`` has ``name``, ``class`` and ``level``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        for character, build in rows:
            writer.writerow(
                [
                    character.get("name", ""),
                    character.get("class", ""),
                    character.get("level", ""),
                    build.arch_node_id,
                    build.skill_node_id or "",
                    build.defence,
                    build.damage,
                    build.damage_source,
                    " ".join(build.flags),
                    build.life_total,
                    build.es_total,
                    build.mana_total,
                    build.main_skill or "",
                    build.main_skill_links if build.main_skill_links is not None else "",
                    "; ".join(build.notes),
                ]
            )
            count += 1
    return count

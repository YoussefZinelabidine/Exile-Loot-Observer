"""Classify a whole league: every character with fetched gear gets a ``character_builds`` row.

Only public characters seen on the ladder within 14 days of the run date take part (P3-19).
A full pass: the run's earlier ``character_builds`` rows are removed first. One character that
cannot be classified is logged and skipped; it never stops the pass. Reads ``raw_gear`` (gzip JSON
of the character API) and writes only ``character_builds`` (plus the hand-review CSV).
"""

import gzip
import json
import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.classifier.classify import Build, ClassifierContext, classify_character
from backend.classifier.report import review_path, write_review_csv
from backend.classifier.skills import GemIndex
from backend.classifier.store import ensure_agg_run, write_builds
from backend.classifier.tree import TreeIndex
from backend.common.eligibility import eligible_conditions
from backend.common.models import Character, RawGear
from backend.importers import repoe
from backend.importers.store import DataStore
from backend.normaliser import Normaliser, PatchIndex, UnrecognisedSummary

logger = logging.getLogger(__name__)
CHUNK = 500


class ClassifyError(Exception):
    """The classification cannot run (missing data)."""


@dataclass
class ClassifyResult:
    run_id: int
    classified: int
    skipped: int
    review_csv: Path | None


def load_context(store: DataStore, patch_data: dict[str, Any]) -> ClassifierContext:
    """Gems from the active RePoE data and the passive tree from the active skill-tree export."""
    repoe_version = store.active_version(repoe.SOURCE)
    tree_version = store.active_version("skilltree")
    if repoe_version is None or tree_version is None:
        raise ClassifyError("RePoE and the skill tree need an active data version first")
    patch = PatchIndex.from_patch(patch_data)
    gems = GemIndex(repoe.load(store, repoe_version, "gems.json"))
    tree = TreeIndex.from_json(store.read("skilltree", tree_version, "data.json").decode("utf-8"))
    return ClassifierContext(patch, Normaliser(patch), gems, tree)


def _body(row: RawGear | None) -> dict[str, Any]:
    if row is None:
        return {}
    parsed = json.loads(gzip.decompress(row.body))
    return parsed if isinstance(parsed, dict) else {}


def classify_league(
    session: Session,
    league_id: str,
    run_date: date,
    ctx: ClassifierContext,
    *,
    data_dir: Path | None = None,
) -> ClassifyResult:
    """Full classification pass for ``league_id`` under the run of ``run_date``."""
    ctx.summary = UnrecognisedSummary()
    run = ensure_agg_run(session, league_id, run_date)
    write_builds(session, run, [], mode="full")  # clear this run's earlier rows
    classified = skipped = 0
    review: list[tuple[dict[str, Any], Build]] = []
    last_id = ""
    while True:
        characters = list(
            session.scalars(
                select(Character)
                .where(
                    Character.league_id == league_id,
                    Character.id > last_id,
                    *eligible_conditions(run_date),
                )
                .order_by(Character.id)
                .limit(CHUNK)
            )
        )
        if not characters:
            break
        last_id = characters[-1].id
        ids = [c.id for c in characters]
        gear = {
            (r.character_id, r.kind): r
            for r in session.scalars(select(RawGear).where(RawGear.character_id.in_(ids)))
        }
        builds: list[tuple[str, Build]] = []
        for character in characters:
            items_row = gear.get((character.id, "items"))
            if items_row is None:
                continue  # no gear fetched yet: nothing to classify
            passives_row = gear.get((character.id, "passives"))
            info = {
                "name": character.character_name,
                "class": character.class_,
                "level": character.level,
            }
            try:
                build = classify_character(
                    info, _body(items_row).get("items") or [], _body(passives_row), ctx
                )
            except Exception as exc:  # one bad character never stops the pass
                logger.warning("character %s skipped: %s", character.id, type(exc).__name__)
                skipped += 1
                continue
            build.items_sha256 = items_row.sha256
            build.passives_sha256 = passives_row.sha256 if passives_row else None
            builds.append((character.id, build))
            review.append((info, build))
        classified += write_builds(session, run, builds, mode="partial")
    csv_path = None
    if data_dir is not None and review:
        csv_path = review_path(data_dir, run_date)
        write_review_csv(csv_path, review)
    ctx.summary.log(logger, "classifier")
    run.classifier_version = review[0][1].classifier_version if review else run.classifier_version
    return ClassifyResult(run.id, classified, skipped, csv_path)

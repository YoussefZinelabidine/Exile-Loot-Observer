"""Database writes for the classifier: the aggregation run row and ``character_builds``."""

from collections.abc import Iterable
from datetime import date
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.classifier.classify import Build
from backend.common.models import AggRun, CharacterBuild


def ensure_agg_run(session: Session, league_id: str, run_date: date) -> AggRun:
    """The run for (league, run date): the existing row, or a new ``building`` one."""
    run = session.scalars(
        select(AggRun).where(AggRun.league_id == league_id, AggRun.run_date == run_date)
    ).first()
    if run is None:
        run = AggRun(league_id=league_id, run_date=run_date)
        session.add(run)
        session.flush()
    return run


def write_builds(
    session: Session,
    run: AggRun,
    builds: Iterable[tuple[str, Build]],
    *,
    mode: Literal["full", "partial"],
) -> int:
    """Store ``(character_id, build)`` pairs for the run. The caller owns the transaction.

    ``mode`` is explicit: ``"full"`` is a complete pass over the run, so all earlier
    ``character_builds`` rows of the run are deleted first (characters that dropped out do not
    linger); ``"partial"`` only replaces the rows of the characters given.
    """
    if mode not in ("full", "partial"):
        raise ValueError("mode must be 'full' or 'partial'")
    pairs = list(builds)
    if mode == "full":
        session.execute(delete(CharacterBuild).where(CharacterBuild.run_id == run.id))
    if not pairs:
        return 0
    if mode == "partial":
        session.execute(
            delete(CharacterBuild).where(
                CharacterBuild.run_id == run.id,
                CharacterBuild.character_id.in_([cid for cid, _ in pairs]),
            )
        )
    session.add_all(
        CharacterBuild(
            run_id=run.id,
            character_id=character_id,
            classifier_version=b.classifier_version,
            defence=b.defence,
            damage=b.damage,
            flags=b.flags,
            arch_node_id=b.arch_node_id,
            main_skill=b.main_skill,
            skill_node_id=b.skill_node_id,
            main_skill_links=b.main_skill_links,
            life_total=b.life_total,
            es_total=b.es_total,
            mana_total=b.mana_total,
            items_sha256=b.items_sha256,
            passives_sha256=b.passives_sha256,
        )
        for character_id, b in pairs
    )
    session.flush()
    if run.classifier_version != pairs[0][1].classifier_version:
        run.classifier_version = pairs[0][1].classifier_version
    return len(pairs)

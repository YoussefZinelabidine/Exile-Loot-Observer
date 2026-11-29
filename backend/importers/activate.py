"""Activate staged static data (``python -m backend.importers.activate``).

For each source (``repoe``, ``poere``, ``skilltree``) the candidate is its newest ``staged`` row
(by ``fetched_at``) that was fetched after the active row, if there is one. Before anything
changes, the RePoE and poe.re versions that would be active afterwards must be the same game
patch. Then every candidate is switched: the ``ACTIVE`` pointer folder first, the database rows
last, committed only once every pointer is written (a failure restores the pointers).

``--source <name> --version <v>`` (repeatable, each source once) activates those exact stored and
recorded versions together (rollback), with the cross-check on the combined result. Moving a source
to an older version marks the previously active row ``rolled_back``, which plain activation never
picks again. ``--dry-run`` prints the plan and changes nothing. No network.

Exit codes: 0 done (or nothing to do), 1 check failed or error, 2 ``ELO_DATA_DIR`` not set.
"""

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.common.config import get_settings
from backend.common.db import session_scope
from backend.common.logging import setup_logging
from backend.common.models import DataVersion
from backend.importers import registry
from backend.importers.checks import check_patch_versions
from backend.importers.store import DataStore

SOURCES = ("repoe", "poere", "skilltree")


@dataclass(frozen=True)
class Change:
    source: str
    old: str | None  # the active version in the database now
    new: str


class ActivateError(Exception):
    """The request cannot be carried out; the message says why."""


def find_candidate(session: Session, source: str) -> str | None:
    """Newest staged version of ``source`` that was fetched after the active one."""
    active = session.scalars(
        select(DataVersion)
        .where(DataVersion.source == source, DataVersion.status == "active")
        .order_by(DataVersion.fetched_at.desc())
        .limit(1)
    ).first()
    query = select(DataVersion).where(DataVersion.source == source, DataVersion.status == "staged")
    if active is not None:
        query = query.where(DataVersion.fetched_at > active.fetched_at)
    row = session.scalars(
        query.order_by(DataVersion.fetched_at.desc(), DataVersion.version.desc()).limit(1)
    ).first()
    return None if row is None else row.version


def plan_newest(session: Session) -> list[Change]:
    changes = []
    for source in SOURCES:
        candidate = find_candidate(session, source)
        if candidate is not None:
            changes.append(Change(source, registry.active_version(session, source), candidate))
    return changes


def plan_exact(session: Session, store: DataStore, source: str, version: str) -> list[Change]:
    row = session.get(DataVersion, (source, version))
    if row is None or row.status not in ("staged", "active", "rolled_back"):
        raise ActivateError(f"{source} {version} is not a recorded activatable version")
    if not store.has_version(source, version):
        raise ActivateError(f"{source} {version} is not stored in the data folder")
    old = registry.active_version(session, source)
    if old == version and store.active_version(source) == version:
        return []
    return [Change(source, old, version)]


def patch_pair_after(session: Session, changes: list[Change]) -> tuple[str | None, str | None]:
    """The RePoE and poe.re versions that would be active once ``changes`` are applied."""
    new = {c.source: c.new for c in changes}
    repoe_version = new.get("repoe") or registry.active_version(session, "repoe")
    poere_version = new.get("poere") or registry.active_version(session, "poere")
    return repoe_version, poere_version


def cross_check(session: Session, changes: list[Change], *, alert: bool = True) -> str | None:
    """None when fine; otherwise the reason the activation must not go ahead."""
    if not any(c.source in ("repoe", "poere") for c in changes):
        return None
    repoe_version, poere_version = patch_pair_after(session, changes)
    if repoe_version is None or poere_version is None:
        return None  # nothing to compare against yet; the patch builder needs both anyway
    same = (
        check_patch_versions(repoe_version, poere_version)
        if alert
        else repoe_version == poere_version  # a dry run sends nothing, not even an alert
    )
    if same:
        return None
    return (
        f"RePoE {repoe_version} and poe.re {poere_version} are not on the same game patch; "
        "nothing was changed"
    )


def _restore_pointers(
    store: DataStore,
    previous: dict[str, str | None],
    changes: list[Change],
    out: Callable[[str], None],
) -> None:
    new = {c.source: c.new for c in changes}
    for source, version in previous.items():
        try:
            if version is not None:
                store.set_active(source, version)
            else:
                (Path(store.root) / source / "ACTIVE").unlink(missing_ok=True)
        except Exception:
            out(f"could not restore ACTIVE pointer for {source} (now {new[source]}, was {version})")


def apply_changes(
    session: Session,
    store: DataStore,
    changes: list[Change],
    *,
    explicit: bool = False,
    out: Callable[[str], None] = print,
) -> None:
    """Write every pointer, then the database rows, then commit; any failure undoes the pointers."""
    previous = {c.source: store.active_version(c.source) for c in changes}
    try:
        for change in changes:
            store.set_active(change.source, change.new)
        for change in changes:
            registry.activate(session, change.source, change.new, explicit=explicit)
        session.commit()
    except Exception:
        session.rollback()
        _restore_pointers(store, previous, changes, out)
        raise


def run_activate(
    session: Session,
    store: DataStore,
    *,
    pairs: list[tuple[str, str]] | None = None,
    dry_run: bool = False,
    out: Callable[[str], None] = print,
) -> int:
    """Plan, check and apply; returns the exit code (0 or 1)."""
    try:
        if pairs is None:
            changes = plan_newest(session)
        else:
            changes = []
            for source, version in pairs:
                changes.extend(plan_exact(session, store, source, version))
        failure = cross_check(session, changes, alert=not dry_run)
        if failure is not None:
            out(failure)
            return 1
        planned = {c.source: c for c in changes}
        for name in SOURCES if pairs is None else [s for s, _ in pairs]:
            change = planned.get(name)
            if change is None:
                out(f"{name}: nothing to activate")
            else:
                out(f"{name}: active {change.old or 'none'} -> {change.new}")
        if dry_run:
            out("dry run: nothing was changed")
            return 0
        if changes:
            apply_changes(session, store, changes, explicit=pairs is not None, out=out)
            out("done")
    except ActivateError as exc:
        out(str(exc))
        return 1
    except Exception as exc:
        out(
            f"activation failed, nothing was committed to the database: {type(exc).__name__}: {exc}"
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.importers.activate", description=__doc__
    )
    parser.add_argument(
        "--source", action="append", help="source to set to an exact version (repeatable)"
    )
    parser.add_argument(
        "--version", action="append", help="the exact version for the matching --source"
    )
    parser.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    args = parser.parse_args(argv)
    sources, versions = args.source or [], args.version or []
    if len(sources) != len(versions):
        print("every --source needs a --version (and the other way round)", file=sys.stderr)
        return 1
    unknown = [s for s in sources if s not in SOURCES]
    if unknown:
        print(f"unknown source {unknown[0]!r}; use one of {', '.join(SOURCES)}", file=sys.stderr)
        return 1
    if len(set(sources)) != len(sources):
        print("a source may be named only once", file=sys.stderr)
        return 1
    pairs = list(zip(sources, versions, strict=True)) or None
    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.data_dir is None:
        print("ELO_DATA_DIR is not set", file=sys.stderr)
        return 2
    store = DataStore(settings.data_dir)
    with session_scope() as session:
        return run_activate(
            session,
            store,
            pairs=pairs,
            dry_run=args.dry_run,
        )


if __name__ == "__main__":
    raise SystemExit(main())

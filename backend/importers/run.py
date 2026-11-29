"""Run all three importers once (``python -m backend.importers.run``).

Downloads into ``ELO_DATA_DIR``, records every result in ``data_versions`` (``staged`` and
``rejected`` rows; ``failed`` writes nothing; an ``unchanged`` version with no row is recorded as
``staged``, files rebuilt from disk) in one transaction, and prints one
line per source. It activates nothing: activation (``store.set_active`` and
``registry.activate``) is a separate step, ``python -m backend.importers.activate``.
"""

import sys
from collections.abc import Callable

from backend.common import alerts
from backend.common.config import get_settings
from backend.common.db import session_scope
from backend.common.logging import setup_logging
from backend.common.models import DataVersion
from backend.importers import registry
from backend.importers.checks import check_patch_versions
from backend.importers.errors import ImporterError
from backend.importers.http import build_data_user_agent, make_client
from backend.importers.poere import import_poere
from backend.importers.repoe import import_repoe
from backend.importers.result import ImportResult
from backend.importers.skilltree import import_skilltree
from backend.importers.store import DataStore, sha256_hex


def _safe(source: str, run: Callable[[], ImportResult]) -> ImportResult:
    """Run one importer; any unexpected error becomes a ``failed`` result plus an alert."""
    try:
        return run()
    except Exception as exc:
        alerts.send_alert(f"{source} import crashed ({type(exc).__name__}), keeping last good copy")
        return ImportResult(source, "failed", message=type(exc).__name__)


def run_all(store: DataStore, client) -> list[ImportResult]:
    repoe = _safe("repoe", lambda: import_repoe(client, store))
    poere = _safe("poere", lambda: import_poere(client, store))
    skilltree = _safe("skilltree", lambda: import_skilltree(client, store))
    if repoe.version and poere.version:
        check_patch_versions(repoe.version, poere.version)
    return [repoe, poere, skilltree]


def _files_on_disk(store: DataStore, source: str, version: str) -> list[dict[str, str]]:
    """``[{path, sha256}]`` of a stored version, in the shape ``DataStore.commit`` returns."""
    folder = store.version_dir(source, version)
    return [
        {"path": f.name, "sha256": sha256_hex(f.read_bytes())}
        for f in sorted(folder.iterdir())
        if f.is_file()
    ]


def record_results(results: list[ImportResult], store: DataStore) -> None:
    """Write every result to ``data_versions`` in one transaction.

    An ``unchanged`` version that has no row yet (downloaded before rows were recorded) is recorded
    as ``staged`` with its files rebuilt from disk; an existing row is never touched.
    """
    with session_scope() as session:
        for result in results:
            if (
                result.status == "unchanged"
                and result.version is not None
                and store.has_version(result.source, result.version)
                and session.get(DataVersion, (result.source, result.version)) is None
            ):
                result = ImportResult(
                    result.source,
                    "staged",
                    result.version,
                    _files_on_disk(store, result.source, result.version),
                )
            registry.record_result(session, result)


def main() -> int:
    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.data_dir is None:
        print("ELO_DATA_DIR is not set", file=sys.stderr)
        return 2
    try:
        agent = build_data_user_agent(
            contact_email=settings.contact_email, project_url=settings.project_url
        )
    except ImporterError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    with make_client(agent) as client:
        store = DataStore(settings.data_dir)
        results = run_all(store, client)
    for result in results:
        print(f"{result.source}: {result.status} {result.version or ''} {result.message}".strip())
    try:
        record_results(results, store)
    except Exception as exc:
        print(
            f"could not record the results in the database: {type(exc).__name__}", file=sys.stderr
        )
        return 1
    return 0 if all(r.status != "failed" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Build the patch file from the active RePoE and poe.re data.

``python -m backend.snapshot.build_patch --out <dir>`` reads ``ELO_DATA_DIR`` (the importers' store,
active versions only), validates the result against the patch schema and writes
``patch-<game_patch>-<sha8>.json.gz`` (content-named: sha8 is the first 8 hex of the compressed
sha256). It publishes nothing.
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from backend.common.snapshot_models import Patch
from backend.importers import poere, repoe
from backend.importers.errors import ImporterError
from backend.importers.store import DataStore
from backend.snapshot.errors import BuildError
from backend.snapshot.files import PATCH_LIMIT_BYTES, BuiltFile, build_file
from backend.snapshot.patch import build_patch_document


def build_patch_from_store(store: DataStore, built_at: datetime | None = None) -> BuiltFile:
    repoe_version = store.active_version(repoe.SOURCE)
    poere_version = store.active_version(poere.SOURCE)
    if repoe_version is None or poere_version is None:
        missing = [
            s
            for s, v in ((repoe.SOURCE, repoe_version), (poere.SOURCE, poere_version))
            if v is None
        ]
        raise BuildError(f"no active data version for: {', '.join(missing)} (activate one first)")
    try:
        document = build_patch_document(
            mods=repoe.load(store, repoe_version, "mods.json"),
            base_items=repoe.load(store, repoe_version, "base_items.json"),
            stat_translations=repoe.load(store, repoe_version, "stat_translations.json"),
            crafting_bench_options=repoe.load(store, repoe_version, "crafting_bench_options.json"),
            poere_items=poere.load_items(store, poere_version),
            repoe_version=repoe_version,
            poere_patch=poere_version,
            poere_commit=poere.load_commit(store, poere_version),
            built_at=built_at,
        )
    except ImporterError as exc:
        raise BuildError(f"stored data is unreadable: {exc}") from exc
    built = build_file(f"patch-{document['game_patch']}", document, Patch, "patch file")
    if built.compressed_bytes >= PATCH_LIMIT_BYTES:
        raise BuildError(
            f"the patch file is {built.compressed_bytes} bytes compressed, over the "
            f"{PATCH_LIMIT_BYTES} byte limit; it was not written"
        )
    return built


def main(argv: list[str] | None = None) -> int:
    from backend.common.config import get_settings

    parser = argparse.ArgumentParser(
        prog="python -m backend.snapshot.build_patch", description=__doc__
    )
    parser.add_argument("--out", required=True, type=Path, help="directory for the .json.gz file")
    args = parser.parse_args(argv)
    settings = get_settings()
    if settings.data_dir is None:
        print("ELO_DATA_DIR is not set", file=sys.stderr)
        return 2
    try:
        built = build_patch_from_store(DataStore(settings.data_dir))
    except BuildError as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 1
    print(built.summary())
    path = built.write(args.out)
    print(f"written to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

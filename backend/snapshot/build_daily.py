"""Build the daily file from one complete aggregation run.

``python -m backend.snapshot.build_daily --run <id> --patch <file> --out <dir>``; ``--patch`` is the
patch file built by ``build_patch`` (``.json.gz`` or plain JSON): its ``game_patch`` becomes the
daily file's ``patch_ref``. Nothing is published; the size is reported against the 500 KB budget.
"""

import argparse
import gzip
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.common.snapshot_models import Daily
from backend.economy.store import load_economy
from backend.snapshot.daily import BUDGET_BYTES, build_daily_document, load_run
from backend.snapshot.errors import BuildError
from backend.snapshot.files import BuiltFile, build_file
from backend.validation.store import newest_run

logger = logging.getLogger(__name__)


def read_game_patch(path: Path) -> str:
    """``game_patch`` of a patch file (``.json.gz`` or plain JSON)."""
    try:
        raw = path.read_bytes()
        if path.suffix == ".gz":
            raw = gzip.decompress(raw)
        patch = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise BuildError(f"cannot read the patch file {path}: {type(exc).__name__}") from exc
    game_patch: Any = patch.get("game_patch") if isinstance(patch, dict) else None
    if not isinstance(game_patch, str):
        raise BuildError(f"{path} is not a patch file (no game_patch)")
    return game_patch


def build_daily_from_run(
    session: Session, run_id: int, game_patch: str, built_at: datetime | None = None
) -> BuiltFile:
    run = load_run(session, run_id)
    economy = None
    try:
        with session.begin_nested():
            economy = load_economy(session, run.league_id, run.run_date)
    except SQLAlchemyError:  # prices are optional (e.g. migration 0004 not applied)
        logger.warning("could not read the economy data; building without prices", exc_info=True)
    validation = None
    try:
        with session.begin_nested():
            stored = newest_run(session, run.league_id, game_patch)
        validation = stored.thresholds if stored else None
    except SQLAlchemyError:  # no validation yet (e.g. migration 0006 not applied)
        logger.warning("could not read the validation run; thresholds stay null", exc_info=True)
    document = build_daily_document(run, game_patch, built_at, economy, validation)
    return build_file(f"daily-{document['crawl_date']}", document, Daily, "daily file")


def within_budget(built: BuiltFile) -> bool:
    return built.compressed_bytes < BUDGET_BYTES


def main(argv: list[str] | None = None) -> int:
    from backend.common.db import session_scope

    parser = argparse.ArgumentParser(
        prog="python -m backend.snapshot.build_daily", description=__doc__
    )
    parser.add_argument("--run", required=True, type=int, help="agg_runs.id (status complete)")
    parser.add_argument("--patch", required=True, type=Path, help="the patch file")
    parser.add_argument("--out", required=True, type=Path, help="directory for the .json.gz file")
    args = parser.parse_args(argv)
    try:
        game_patch = read_game_patch(args.patch)
        with session_scope() as session:
            built = build_daily_from_run(session, args.run, game_patch)
    except BuildError as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 1
    print(built.summary())
    if not within_budget(built):
        print(
            f"OVER the {BUDGET_BYTES} byte budget: not written, keep the previous snapshot",
            file=sys.stderr,
        )
        return 3
    path = built.write(args.out)
    print(f"within the {BUDGET_BYTES} byte budget; written to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

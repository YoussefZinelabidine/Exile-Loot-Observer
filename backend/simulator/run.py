"""Simulate the natural roll rates of the active patch (``python -m backend.simulator``).

Reads the active RePoE and poe.re versions from ``ELO_DATA_DIR``, builds the patch document in
memory, builds the tier sets from the active RePoE files, simulates every tier set with the default
``SimParams`` and stores one ``natural_rate_runs`` run with its rates. The full run takes about
40 to 80 minutes; progress is logged at INFO (tier set n of m).

``--if-missing`` does nothing (exit 0) when the active patch already has a stored run: the nightly
pipeline uses it so a newly activated patch gets its rates before the aggregation needs them.

``--samples N`` is a trial run: with N below the default sample count the result is **not stored**
(so a quick trial never becomes the rates the aggregation picks) unless ``--store`` is given.

Exit codes: 0 stored (or trial done), 1 error, 2 not configured (no ELO_DATA_DIR, or no active
RePoE / poe.re version).
"""

import argparse
import logging
import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.common.config import get_settings
from backend.common.db import session_scope
from backend.common.logging import setup_logging
from backend.importers import poere, repoe
from backend.importers.errors import ImporterError
from backend.importers.store import DataStore
from backend.simulator.params import SimParams
from backend.simulator.simulate import RateRow, simulate_patch
from backend.simulator.store import tier_sets_from_repoe, write_natural_rates
from backend.snapshot.build_patch import build_patch_from_store
from backend.snapshot.errors import BuildError

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NOT_CONFIGURED = 2


def has_active_data(store: DataStore) -> bool:
    return store.active_version(repoe.SOURCE) is not None and (
        store.active_version(poere.SOURCE) is not None
    )


def simulate_store(store: DataStore, params: SimParams) -> tuple[str, str, list[RateRow]]:
    """``(game_patch, repoe_version, rows)`` for the active data, logging each tier set."""
    document = build_patch_from_store(store).document
    repoe_version = store.active_version(repoe.SOURCE)
    assert repoe_version is not None
    item_classes = document["item_classes"]
    tier_sets, exclusions = tier_sets_from_repoe(
        repoe.load(store, repoe_version, "mods.json"),
        repoe.load(store, repoe_version, "base_items.json"),
        item_classes,
    )
    rows: list[RateRow] = []
    total = len(tier_sets)
    for number, tier_set_id in enumerate(sorted(tier_sets), start=1):
        # One tier set per call: the same rows as one big call (cells are seeded by their own key).
        rows.extend(
            simulate_patch(
                {tier_set_id: tier_sets[tier_set_id]},
                item_classes,
                params,
                {tier_set_id: exclusions[tier_set_id]},
            )
        )
        logger.info("tier set %d of %d done: %s", number, total, tier_set_id)
    return document["game_patch"], repoe_version, rows


def has_rates(
    store: DataStore, scope: Callable[[], AbstractContextManager[Session]] = session_scope
) -> bool:
    """True when the active patch already has a stored natural rate run."""
    from backend.aggregation.inputs import newest_natural_run

    game_patch = build_patch_from_store(store).document["game_patch"]
    with scope() as session:
        return newest_natural_run(session, game_patch) is not None


def should_store(params: SimParams, default: SimParams, force: bool) -> bool:
    return force or params.samples >= default.samples


def run_simulation(
    store: DataStore,
    *,
    samples: int | None = None,
    force_store: bool = False,
    scope: Callable[[], AbstractContextManager[Session]] = session_scope,
    out: Callable[[str], None] = print,
) -> int:
    default = SimParams()
    params = default if samples is None else SimParams(samples=samples)
    try:
        params.validate()
        started = time.monotonic()
        game_patch, repoe_version, rows = simulate_store(store, params)
        elapsed = time.monotonic() - started
        stored = should_store(params, default, force_store)
        if stored:
            try:
                with scope() as session:
                    run = write_natural_rates(
                        session, game_patch, params, rows, repoe_version=repoe_version
                    )
                    run_id = run.id
            except SQLAlchemyError as exc:
                out(f"simulation done but not stored: {type(exc).__name__}")
                return EXIT_ERROR
    except (BuildError, ImporterError, ValueError, KeyError) as exc:
        out(f"simulation failed: {type(exc).__name__}: {exc}")
        return EXIT_ERROR
    out(
        f"{len(rows)} rate rows for patch {game_patch} in {elapsed:.1f} s "
        f"({params.samples} samples)"
    )
    if stored:
        out(f"stored as natural rate run {run_id}")
    else:
        out("trial run: not stored (use --store to keep it)")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.simulator", description=__doc__)
    parser.add_argument(
        "--samples", type=int, help="samples per tier set and band (default: the full run)"
    )
    parser.add_argument(
        "--store", action="store_true", help="store the run even when --samples is below default"
    )
    parser.add_argument(
        "--if-missing",
        action="store_true",
        help="do nothing when the active patch already has stored rates",
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.data_dir is None:
        print("ELO_DATA_DIR is not set", file=sys.stderr)
        return EXIT_NOT_CONFIGURED
    store = DataStore(settings.data_dir)
    if not has_active_data(store):
        print("no active RePoE / poe.re version (run backend.importers.activate)", file=sys.stderr)
        return EXIT_NOT_CONFIGURED
    if args.if_missing:
        try:
            if has_rates(store):
                print("natural rates already stored for the active patch")
                return EXIT_OK
        except (BuildError, ImporterError, SQLAlchemyError) as exc:
            print(f"rate check failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return EXIT_ERROR
    return run_simulation(store, samples=args.samples, force_store=args.store)

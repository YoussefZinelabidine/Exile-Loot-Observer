"""Run the aggregation for one league and run date. Computes and writes; never deletes raw data."""

import argparse
import json
import logging
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.aggregation.compute import compute_aggregates
from backend.aggregation.inputs import load_population, newest_natural_run
from backend.aggregation.params import AggParams
from backend.aggregation.store import finish, params_json, write_result
from backend.common.models import AggRun, NaturalRateRun
from backend.normaliser import Normaliser, PatchIndex, UnrecognisedSummary

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractContextManager[Session]]


class AggregationError(Exception):
    """The run cannot be computed (missing builds, no natural rates, ...)."""


def run_aggregation(
    session_scope: SessionFactory,
    league_id: str,
    run_date: date,
    patch_data: dict[str, Any],
    *,
    natural_run_id: int | None = None,
    params: AggParams | None = None,
) -> int:
    """Aggregate one run and return its ``agg_runs.id``.

    The run row is ``building`` while computing, ``complete`` on success and ``failed`` (with the
    error kind in ``params.error``) on any error; the error is then raised again.
    """
    params = params or AggParams()
    patch = PatchIndex.from_patch(patch_data)
    normaliser = Normaliser(patch)

    with session_scope() as session:
        run = session.scalars(
            select(AggRun).where(AggRun.league_id == league_id, AggRun.run_date == run_date)
        ).first()
        if run is None:
            raise AggregationError(f"no run for {league_id} on {run_date}: classify first")
        run.status = "building"
        run.finished_at = None
        run_id = run.id
        session.commit()

    try:
        with session_scope() as session:
            run = session.get(AggRun, run_id)
            assert run is not None
            natural_run = (
                session.get(NaturalRateRun, natural_run_id)
                if natural_run_id is not None
                else newest_natural_run(session, patch_data["game_patch"])
            )
            if natural_run is None:
                raise AggregationError("no natural rates for this patch: run the simulator first")
            summary = UnrecognisedSummary()
            population = load_population(
                session, run, natural_run, patch, normaliser, params, summary
            )
            summary.log(logger, "aggregation")
            if not population.chars:
                raise AggregationError("the run has no character_builds: classify first")
            result = compute_aggregates(
                population.chars, population.items, population.natural, params
            )
            write_result(session, run, result)
            run.patch = patch_data["game_patch"]
            run.natural_run_id = natural_run.id
            run.characters_used = result.characters_used
            run.accounts_used = result.accounts_used
            run.oldest_gear_days = population.oldest_gear_days
            run.ladder_coverage = population.ladder_coverage
            run.params = params_json(params, result)
            finish(session, run, "complete")
    except Exception as exc:
        with session_scope() as session:
            run = session.get(AggRun, run_id)
            if run is not None:
                run.params = params_json(params, error=type(exc).__name__)
                finish(session, run, "failed")
        raise
    logger.info("aggregation complete for %s %s (run %s)", league_id, run_date, run_id)
    return run_id


def main(argv: list[str] | None = None) -> int:
    from backend.common.config import get_settings
    from backend.common.db import session_scope
    from backend.common.logging import setup_logging

    parser = argparse.ArgumentParser(prog="python -m backend.aggregation", description=__doc__)
    parser.add_argument("--league", required=True)
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    parser.add_argument("--patch", required=True, type=Path, help="patch.json to score against")
    parser.add_argument("--natural-run", type=int, default=None, help="natural_rate_runs.id")
    args = parser.parse_args(argv)
    setup_logging(get_settings().log_level)
    patch_data = json.loads(args.patch.read_text(encoding="utf-8"))
    try:
        run_id = run_aggregation(
            session_scope,
            args.league,
            args.date,
            patch_data,
            natural_run_id=args.natural_run,
        )
    except AggregationError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"aggregation complete: run {run_id}")
    return 0

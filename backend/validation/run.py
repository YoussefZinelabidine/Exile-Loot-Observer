"""Validation run: load listings and snapshots from the database, evaluate, store, report.

    python -m backend.validation --league <id>

Exit codes: 0 done (also "not enough data": nothing is stored then), 1 failed, 2 not configured.
The report is written to ``<ELO_DATA_DIR>/validation/validation-<league>-<UTC date>.md``.
"""

import argparse
import gzip
import json
import logging
import re
import sys
from collections.abc import Hashable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.common.models import AggRun, EconomyRate
from backend.common.snapshot_models import Patch
from backend.crawler.trade_store import trade_listings
from backend.economy.store import load_economy
from backend.normaliser import Normaliser, PatchIndex
from backend.snapshot.daily import build_daily_document, load_run
from backend.snapshot.errors import BuildError
from backend.validation import evaluate as ev
from backend.validation.report import render_report
from backend.validation.store import save_run

logger = logging.getLogger(__name__)
DAILY_MAX_AGE_DAYS = 7  # a listing is scored with a snapshot at most this many days older
RATE_MAX_AGE_DAYS = 7


def load_raw_listings(session: Session, league: str) -> list[ev.RawListing]:
    out: list[ev.RawListing] = []
    for row in session.execute(sa.select(trade_listings).where(trade_listings.c.league == league)):
        try:
            item = json.loads(gzip.decompress(row.item))
        except (OSError, ValueError):
            continue
        if not isinstance(item, dict):
            continue
        extra = row._mapping  # columns of migration 0007 are read when the table has them
        out.append(
            ev.RawListing(
                row.id, row.item_class, row.first_seen, row.indexed_at, row.delisted_at,
                row.price_amount, row.price_currency, item,
                first_price_amount=extra.get("first_price_amount"),
                first_price_currency=extra.get("first_price_currency"),
                bucket_total=extra.get("bucket_total"),
                bucket_sampled=extra.get("bucket_sampled"),
            )
        )  # fmt: skip
    return out


class Snapshots:
    """Rates per day and the daily document of each aggregation run, built once each."""

    def __init__(self, session: Session, league: str, game_patch: str):
        self.session, self.league, self.game_patch = session, league, game_patch
        self.rates: dict[date, dict[str, float]] = {}
        for r in session.scalars(sa.select(EconomyRate).where(EconomyRate.league == league)):
            rates = dict(r.rates) if isinstance(r.rates, dict) else {}
            if "Divine Orb" not in rates and r.divine_chaos:
                rates["Divine Orb"] = r.divine_chaos
            if rates:
                self.rates[r.day] = rates
        self.runs = sorted(
            (r.run_date, r.id)
            for r in session.scalars(
                sa.select(AggRun).where(
                    AggRun.league_id == league,
                    AggRun.status == "complete",
                    AggRun.patch == game_patch,  # only snapshots of the current game patch
                )
            )
        )
        self._docs: dict[int, dict[str, Any] | None] = {}

    def rates_for(self, day: date) -> dict[str, float] | None:
        """The rates of the newest economy day on or before ``day`` (at most 7 days old)."""
        days = [d for d in self.rates if d <= day and day - d <= timedelta(days=RATE_MAX_AGE_DAYS)]
        return self.rates[max(days)] if days else None

    def daily_for(self, day: date) -> tuple[Hashable, dict[str, Any]] | None:
        """The snapshot of the newest run before ``day`` (score from d, test on d+1..d+7)."""
        eligible = [
            (d, i)
            for d, i in self.runs
            if d < day and day - d <= timedelta(days=DAILY_MAX_AGE_DAYS)
        ]
        if not eligible:
            return None
        run_id = max(eligible)[1]
        if run_id not in self._docs:
            try:
                run = load_run(self.session, run_id)
                economy = load_economy(self.session, self.league, run.run_date)
                self._docs[run_id] = build_daily_document(run, self.game_patch, None, economy)
            except BuildError as exc:
                logger.warning("no snapshot for run %s: %s", run_id, exc)
                self._docs[run_id] = None
        doc = self._docs[run_id]
        return (run_id, doc) if doc is not None else None


def make_normaliser(patch: dict[str, Any]):
    normaliser = Normaliser(PatchIndex.from_patch(Patch.model_validate(patch)))

    def normalise(stored: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return normaliser.trade_result(stored).to_expected()
        except Exception:  # one odd listing must not stop the run
            logger.debug("listing could not be normalised", exc_info=True)
            return None

    return normalise


def run_validation(
    session: Session, league: str, patch: dict[str, Any], *, now: datetime | None = None
) -> tuple[ev.Evaluation, int | None, str]:
    """Evaluate and store. Returns the evaluation, the stored run id (None: not stored), report."""
    now = now or datetime.now(UTC)
    snaps = Snapshots(session, league, patch["game_patch"])
    raw = load_raw_listings(session, league)
    labelled, dropped = ev.label_listings(raw, snaps.rates_for)
    result = ev.evaluate(
        labelled, patch=patch, normalise=make_normaliser(patch), daily_for=snaps.daily_for
    )
    result.dropped = {"loaded": len(raw), **dropped, **result.dropped}
    report = render_report(league, patch["game_patch"], result, now)
    if not result.enough_data:
        return result, None, report
    params = {
        "keep_fit_grid": list(ev.KEEP_FIT_GRID),
        "price_check_fit_grid": list(ev.PRICE_CHECK_FIT_GRID),
        "fixed": ev.FIXED,
        "missed_cap": ev.MISSED_CAP,
        "x_percentile": ev.X_PERCENTILE,
        "cap_percentile": ev.CAP_PERCENTILE,
        "dropped": result.dropped,
    }
    run_id = save_run(
        session,
        league=league,
        game_patch=patch["game_patch"],
        listings_used=len(labelled),
        tune_days=[d.isoformat() for d in result.tune_days],
        test_days=[d.isoformat() for d in result.test_days],
        params=params,
        classes={c: r.as_dict() for c, r in result.classes.items()},
        thresholds=result.passed,
    )
    return result, run_id, report


def summary_line(league: str, result: ev.Evaluation, run_id: int | None) -> str:
    if not result.enough_data:
        return f"validation {league}: {result.reason}"
    counts: dict[str, int] = {}
    for r in result.classes.values():
        counts[r.status] = counts.get(r.status, 0) + 1
    detail = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
    return f"validation {league}: run {run_id}; {detail}; thresholds for {sorted(result.passed)}"


def main(argv: list[str] | None = None) -> int:
    from backend.common.config import get_settings
    from backend.common.db import session_scope
    from backend.common.logging import setup_logging
    from backend.importers.store import DataStore
    from backend.snapshot.build_patch import build_patch_from_store

    parser = argparse.ArgumentParser(prog="python -m backend.validation", description=__doc__)
    parser.add_argument("--league", required=True)
    args = parser.parse_args(argv)
    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.data_dir is None:
        print("ELO_DATA_DIR is not set", file=sys.stderr)
        return 2
    try:
        patch = build_patch_from_store(DataStore(settings.data_dir)).document
        with session_scope() as session:
            result, run_id, report = run_validation(session, args.league, patch)
        out = Path(settings.data_dir) / "validation"
        out.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", args.league).strip("_") or "league"
        path = out / f"validation-{slug}-{datetime.now(UTC).date().isoformat()}.md"
        path.write_text(report, encoding="utf-8")
    except (BuildError, SQLAlchemyError, OSError) as exc:
        print(
            f"validation failed: {type(exc).__name__}: {(str(exc).splitlines() or [''])[0]}",
            file=sys.stderr,
        )
        return 1
    line = summary_line(args.league, result, run_id)
    logger.info(line)
    print(line)
    print(f"report: {path}")
    return 0

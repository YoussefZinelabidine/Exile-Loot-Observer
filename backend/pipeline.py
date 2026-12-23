r"""The nightly pipeline: classify -> aggregate -> economy -> build the daily file -> publish.

    python -m backend.pipeline --league <id> --date <YYYY-MM-DD | today>

The economy step (P4-B1) imports poe.ninja prices; it is optional and never stops the run.
``today`` is the current UTC date. Each step stops the run when it fails: an alert goes out, and
the aggregation run is marked ``failed`` where it applies (classify and aggregate). A failed run
publishes nothing, so the apps keep the previous snapshot. The patch file is rebuilt in memory on
every run (the classifier and the aggregation read it) but only uploaded when its content changed
(decision P3-16): its canonical JSON without ``built_at`` is hashed, and the hash of the patch
published last is kept in ``<ELO_DATA_DIR>/snapshot/published-patch.json``. The publisher also
uploads it when the release has no patch at all. A character takes part only when it is public and
was seen on the ladder within 14 days of the run date (P3-19).

Exit codes: 0 published, 1 a step failed, 2 not configured, 3 a file was over budget (kept the
previous snapshot).

Scheduling (P3-3, P3-18): 04:00 UTC every day. This module has no scheduler. Windows Task
Scheduler shows local time, but a trigger whose start time ends in ``Z`` is stored in UTC
("Synchronize across time zones"), so create the task from XML. Save this as C:\elo\nightly.xml::

    <?xml version="1.0" encoding="UTF-16"?>
    <Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
      <Triggers>
        <CalendarTrigger>
          <StartBoundary>2026-12-01T04:00:00Z</StartBoundary>
          <Enabled>true</Enabled>
          <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
        </CalendarTrigger>
      </Triggers>
      <Actions Context="Author">
        <Exec><Command>C:\elo\nightly.cmd</Command></Exec>
      </Actions>
    </Task>

and C:\elo\nightly.cmd (the folder change is what lets the program find ``.env``)::

    cd /d "C:\path\to\Exile Loot Observer"
    .venv\Scripts\python.exe -m backend.pipeline --league Covens --date today

Register it with ``schtasks /Create /TN "ELO nightly" /XML C:\elo\nightly.xml``. Created this way
the task runs ONLY WHILE YOU ARE LOGGED ON. To run it whether or not you are logged on, add
``/RU <your user> /RP <your password>`` (or choose "Run whether user is logged on or not" in the
Task Scheduler window); Windows then stores the password for the task.
"""

import argparse
import json
import logging
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from backend.aggregation.run import AggregationError, run_aggregation
from backend.classifier.run import ClassifyError, ClassifyResult, classify_league, load_context
from backend.common import alerts
from backend.common.models import AggRun
from backend.economy.run import run_economy_step
from backend.importers.store import DataStore
from backend.snapshot.build_daily import build_daily_from_run
from backend.snapshot.build_patch import build_patch_from_store
from backend.snapshot.files import BuiltFile
from backend.snapshot.publish import (
    GitHubReleases,
    PublishError,
    PublishRefused,
    PublishResult,
    make_client,
    publish,
)

logger = logging.getLogger(__name__)
SessionFactory = Callable[[], AbstractContextManager[Session]]

EXIT_OK, EXIT_FAILED, EXIT_CONFIG, EXIT_OVER_BUDGET = 0, 1, 2, 3


@dataclass
class Steps:
    """Everything the pipeline calls. Defaults are the real steps; tests pass fakes."""

    session_scope: SessionFactory
    build_patch: Callable[[], BuiltFile]
    classify: Callable[[Session, str, date, dict[str, Any]], ClassifyResult]
    aggregate: Callable[[str, date, dict[str, Any]], int]
    build_daily: Callable[[Session, int, str], BuiltFile]
    published_patch_key: Callable[[], str | None]  # content hash of the patch that is live
    record_patch: Callable[[BuiltFile], None]
    publish: Callable[[BuiltFile, BuiltFile, str | None], PublishResult]
    alert: Callable[[str], None] = lambda message: alerts.send_alert(message)
    # P4-B1: poe.ninja prices; best effort, a failure never stops the run
    economy: Callable[[str], object] = lambda league: None


def _mark_failed(steps: Steps, league: str, run_date: date, error: str) -> None:
    """Mark the run of (league, date) failed, if there is one."""
    from sqlalchemy import select

    with steps.session_scope() as session:
        run = session.scalars(
            select(AggRun).where(AggRun.league_id == league, AggRun.run_date == run_date)
        ).first()
        if run is not None:
            run.status = "failed"
            run.params = {**(run.params or {}), "error": error}


def run_pipeline(league: str, run_date: date, steps: Steps) -> int:
    """Run every step; the first failure alerts, marks the run where it applies, and stops."""

    def fail(step: str, exc: Exception, mark: bool = False, code: int = EXIT_FAILED) -> int:
        message = (
            f"nightly pipeline stopped at {step} ({league}, {run_date}): "
            f"{type(exc).__name__}: {exc}"
        )
        logger.error(message)
        try:
            steps.alert(message)
        except Exception:  # an alert must never hide the failure
            logger.exception("the alert itself failed")
        if mark:
            try:
                _mark_failed(steps, league, run_date, type(exc).__name__)
            except Exception:  # marking is best effort; the alert is already out
                logger.exception("could not mark the run failed")
        return code

    try:
        patch = steps.build_patch()
    except Exception as exc:
        return fail("the patch file", exc)
    patch_data = patch.document

    try:
        with steps.session_scope() as session:
            classified = steps.classify(session, league, run_date, patch_data)
        logger.info(
            "classified %s characters (%s skipped)", classified.classified, classified.skipped
        )
        if classified.classified == 0:
            raise ClassifyError("no character with fetched gear to classify")
    except Exception as exc:
        return fail("classification", exc, mark=True)

    try:
        run_id = steps.aggregate(league, run_date, patch_data)  # marks its own failures
    except Exception as exc:
        return fail("aggregation", exc, mark=True)

    try:
        steps.economy(league)
    except Exception:  # prices are optional: the daily file is built without new ones
        logger.warning("the economy step failed; continuing without new prices", exc_info=True)

    try:
        with steps.session_scope() as session:
            daily = steps.build_daily(session, run_id, patch_data["game_patch"])
    except Exception as exc:
        return fail("the daily file", exc)

    try:
        steps.publish(daily, patch, steps.published_patch_key())
    except PublishRefused as exc:
        return fail(
            "publishing (over budget, the previous snapshot stays)", exc, code=EXIT_OVER_BUDGET
        )
    except Exception as exc:  # PublishError and anything unexpected
        return fail("publishing", exc)
    try:
        steps.record_patch(patch)  # what is live now; a failure here only costs one re-upload
    except Exception:
        logger.exception("could not record the published patch")
    logger.info("published %s (patch %s)", daily.name, patch.name)
    return EXIT_OK


# ---------------------------------------------------------------- the real steps


def _state_path(data_dir: Path) -> Path:
    return data_dir / "snapshot" / "published-patch.json"


def published_patch_key(data_dir: Path) -> str | None:
    """Content hash of the patch file published last (None: unknown, so upload it)."""
    try:
        key = json.loads(_state_path(data_dir).read_text(encoding="utf-8")).get("content_sha256")
    except (OSError, ValueError, AttributeError):
        return None
    return key if isinstance(key, str) else None


def record_patch(data_dir: Path, patch: BuiltFile) -> None:
    path = _state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {"content_sha256": patch.content_sha256, "name": patch.name}
    path.write_text(json.dumps(state), encoding="utf-8")


def default_steps(session_scope: SessionFactory, store: DataStore, settings: Any) -> Steps:
    data_dir: Path = settings.data_dir
    client, repo = make_client(settings)
    api = GitHubReleases(client, repo)

    def classify(
        session: Session, league: str, run_date: date, patch_data: dict[str, Any]
    ) -> ClassifyResult:
        ctx = load_context(store, patch_data)
        return classify_league(session, league, run_date, ctx, data_dir=data_dir)

    def aggregate(league: str, run_date: date, patch_data: dict[str, Any]) -> int:
        return run_aggregation(session_scope, league, run_date, patch_data)

    def do_publish(daily: BuiltFile, patch: BuiltFile, key: str | None) -> PublishResult:
        return publish(
            api,
            league=daily.document["league"],
            daily=daily,
            patch=patch,
            published_patch_key=key,
            min_app_version=settings.min_app_version,
        )

    return Steps(
        session_scope=session_scope,
        build_patch=lambda: build_patch_from_store(store),
        classify=classify,
        aggregate=aggregate,
        build_daily=build_daily_from_run,
        published_patch_key=lambda: published_patch_key(data_dir),
        record_patch=lambda patch: record_patch(data_dir, patch),
        publish=do_publish,
        economy=lambda league: run_economy_step(session_scope, league, settings),
    )


def parse_date(value: str) -> date:
    if value == "today":
        return datetime.now(UTC).date()
    return date.fromisoformat(value)


def main(argv: list[str] | None = None) -> int:
    from backend.common.config import get_settings
    from backend.common.db import session_scope
    from backend.common.logging import setup_logging

    parser = argparse.ArgumentParser(prog="python -m backend.pipeline", description=__doc__)
    parser.add_argument("--league", required=True)
    parser.add_argument("--date", required=True, type=parse_date, help="YYYY-MM-DD or today (UTC)")
    args = parser.parse_args(argv)
    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.data_dir is None:
        print("ELO_DATA_DIR is not set", file=sys.stderr)
        return EXIT_CONFIG
    try:
        steps = default_steps(session_scope, DataStore(settings.data_dir), settings)
    except PublishError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG
    return run_pipeline(args.league, args.date, steps)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["AggregationError", "EXIT_OK", "Steps", "run_pipeline"]

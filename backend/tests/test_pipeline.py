"""Pipeline tests: fake steps (offline), the patch-state file, the classify pass (test DB)."""

import gzip
import json
from contextlib import contextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from backend import pipeline
from backend.classifier.run import ClassifyError, ClassifyResult, classify_league
from backend.common.models import Character, CharacterBuild, League, RawGear, hash_account_name
from backend.common.snapshot_models import Patch
from backend.pipeline import (
    EXIT_FAILED,
    EXIT_OK,
    EXIT_OVER_BUDGET,
    Steps,
    published_patch_key,
    record_patch,
    run_pipeline,
)
from backend.snapshot.errors import BuildError
from backend.snapshot.files import build_file
from backend.snapshot.publish import PublishError, PublishRefused, PublishResult
from backend.tests.test_classifier import CTX, six_link
from backend.tests.test_publish import daily_file, patch_file

DAY = date(2026, 11, 29)


class FakeRun:
    def __init__(self):
        self.status = "complete"
        self.params = {}


class FakeSession:
    def __init__(self, run):
        self.run = run

    def scalars(self, _statement):
        return SimpleNamespace(first=lambda: self.run)


def make_steps(**over):
    calls: list[str] = []
    alerts: list[str] = []
    run = FakeRun()

    @contextmanager
    def session_scope():
        yield FakeSession(run)

    def record(name, value=None):
        def step(*args, **kwargs):
            calls.append(name)
            return value

        return step

    steps = Steps(
        session_scope=session_scope,
        build_patch=record("build_patch", patch_file()),
        classify=record("classify", ClassifyResult(1, 10, 0, None)),
        aggregate=record("aggregate", 5),
        build_daily=record("build_daily", daily_file()),
        published_patch_key=lambda: calls.append("published_patch_key") or "live-key",
        record_patch=record("record_patch"),
        publish=lambda daily, patch, key: calls.append(f"publish key={key}") or PublishResult({}),
        alert=alerts.append,
    )
    for key, value in over.items():
        setattr(steps, key, value)
    return steps, calls, alerts, run


def boom(exc):
    def step(*args, **kwargs):
        raise exc

    return step


def test_the_happy_path_runs_every_step_in_order():
    steps, calls, alerts, _ = make_steps()
    assert run_pipeline("Covens", DAY, steps) == EXIT_OK
    assert calls == [
        "build_patch", "classify", "aggregate", "build_daily", "published_patch_key",
        "publish key=live-key", "record_patch",
    ]  # fmt: skip
    assert alerts == []


@pytest.mark.parametrize(
    ("stage", "exc", "expected_calls"),
    [
        ("build_patch", BuildError("no active data"), []),
        ("classify", ClassifyError("no skill tree"), ["build_patch"]),
        ("aggregate", RuntimeError("boom"), ["build_patch", "classify"]),
        ("build_daily", BuildError("not complete"), ["build_patch", "classify", "aggregate"]),
        # unexpected exception types are caught everywhere too, and named in the alert
        ("build_patch", KeyError("surprise"), []),
        ("build_daily", ValueError("surprise"), ["build_patch", "classify", "aggregate"]),
    ],
)
def test_a_failing_step_stops_the_run_and_alerts(stage, exc, expected_calls):
    steps, calls, alerts, run = make_steps(**{stage: boom(exc)})
    assert run_pipeline("Covens", DAY, steps) == EXIT_FAILED
    assert calls == expected_calls  # nothing after the failed step ran
    assert len(alerts) == 1 and "Covens" in alerts[0] and str(exc) in alerts[0]
    assert type(exc).__name__ in alerts[0]  # the alert names the exception type
    assert not any(c.startswith("publish") or c == "record_patch" for c in calls)
    # the run is marked failed where it applies (classification, aggregation)
    assert (run.status == "failed") == (stage in ("classify", "aggregate"))


def test_zero_classified_characters_stops_the_run_and_marks_it_failed():
    steps, calls, alerts, run = make_steps(classify=lambda *a: ClassifyResult(1, 0, 3, None))
    assert run_pipeline("Covens", DAY, steps) == EXIT_FAILED
    assert "aggregate" not in calls and run.status == "failed"
    assert "no character with fetched gear" in alerts[0]
    assert run.params["error"] == "ClassifyError"


def test_over_budget_keeps_the_previous_snapshot_and_alerts():
    steps, calls, alerts, run = make_steps(publish=boom(PublishRefused("daily is 600000 bytes")))
    assert run_pipeline("Covens", DAY, steps) == EXIT_OVER_BUDGET
    assert "record_patch" not in calls and run.status == "complete"  # the aggregates are fine
    assert "previous snapshot stays" in alerts[0]


def test_a_publish_error_alerts_and_does_not_record_the_patch():
    steps, calls, alerts, _ = make_steps(publish=boom(PublishError("GitHub POST: HTTP 500")))
    assert run_pipeline("Covens", DAY, steps) == EXIT_FAILED
    assert "record_patch" not in calls and "HTTP 500" in alerts[0]
    unexpected, calls, alerts, _ = make_steps(publish=boom(OSError("disk")))
    assert run_pipeline("Covens", DAY, unexpected) == EXIT_FAILED
    assert "OSError" in alerts[0] and "record_patch" not in calls


def test_a_failing_alert_never_hides_the_failure():
    def bad_alert(message):
        raise RuntimeError("discord down")

    steps, _, _, _ = make_steps(classify=boom(ClassifyError("x")), alert=bad_alert)
    assert run_pipeline("Covens", DAY, steps) == EXIT_FAILED


def test_a_failing_state_write_after_publishing_still_counts_as_published():
    steps, _, alerts, _ = make_steps(record_patch=boom(OSError("read-only")))
    assert run_pipeline("Covens", DAY, steps) == EXIT_OK and alerts == []


# ---------------------------------------------------------------- the patch state file


def test_patch_state_keeps_the_content_hash_of_the_published_patch(tmp_path):
    patch = patch_file()
    assert published_patch_key(tmp_path) is None  # nothing published yet
    record_patch(tmp_path, patch)
    assert published_patch_key(tmp_path) == patch.content_sha256
    state = json.loads((tmp_path / "snapshot" / "published-patch.json").read_text())
    assert state == {"content_sha256": patch.content_sha256, "name": patch.name}
    # the key is the content, not the build time: a rebuild of the same data has the same key
    rebuilt = build_file(
        "patch-3.30.0.4.3", {**patch.document, "built_at": "2031-01-01T00:00:00Z"}, Patch, "patch"
    )
    assert rebuilt.content_sha256 == published_patch_key(tmp_path)
    assert patch_file(poere="3.30.0.9.9").content_sha256 != published_patch_key(tmp_path)
    (tmp_path / "snapshot" / "published-patch.json").write_text("not json")
    assert published_patch_key(tmp_path) is None  # unreadable state: upload again


def test_main_needs_a_data_dir_and_parses_today(monkeypatch, capsys):
    assert pipeline.parse_date("2026-11-29") == DAY
    assert pipeline.parse_date("today") == pipeline.datetime.now(pipeline.UTC).date()
    from backend.common import config

    fake = SimpleNamespace(data_dir=None, log_level="INFO")
    monkeypatch.setattr(config, "get_settings", lambda: fake)
    assert pipeline.main(["--league", "Covens", "--date", "today"]) == pipeline.EXIT_CONFIG
    assert "ELO_DATA_DIR" in capsys.readouterr().err


# ---------------------------------------------------------------- the classify pass (test database)


def gz(obj) -> bytes:
    return gzip.compress(json.dumps(obj).encode(), mtime=0)


@pytest.mark.db
def test_classify_league_is_a_full_pass_over_characters_with_gear(test_engine: Engine, tmp_path):
    league = "pipe-test-league"
    with Session(test_engine) as s:
        try:
            s.add(League(id=league, realm="pc"))
            s.flush()
            fresh = datetime(2026, 11, 28, tzinfo=UTC)
            edge = datetime(2026, 11, 15, tzinfo=UTC)  # exactly 14 days before the run date
            stale = datetime(2026, 11, 14, 23, tzinfo=UTC)
            for cid, seen, public in (
                ("pipe-1", fresh, True),
                ("pipe-2", edge, True),
                ("pipe-3", fresh, True),
                ("pipe-4", fresh, True),
                ("pipe-private", fresh, False),
                ("pipe-stale", stale, True),
                ("pipe-unseen", None, True),
            ):
                s.add(
                    Character(
                        id=cid,
                        league_id=league,
                        account_hash=hash_account_name(cid, salt="s"),
                        character_name=f"Name {cid}",
                        class_="Witch",
                        level=90,
                        last_seen_on_ladder=seen,
                        is_public=public,
                    )  # fmt: skip
                )
            s.flush()
            at = datetime(2026, 11, 29, tzinfo=UTC)
            body = gz({"items": [six_link("Lightning Strike")]})
            gear = (
                ("pipe-1", body),
                ("pipe-2", body),
                ("pipe-4", b"not gzip"),
                ("pipe-private", body),
                ("pipe-stale", body),
                ("pipe-unseen", body),
            )
            for cid, data in gear:
                s.add(
                    RawGear(
                        character_id=cid,
                        kind="items",
                        fetched_at=at,
                        body=data,
                        sha256=f"sha-{cid}",
                    )  # fmt: skip
                )
            s.flush()
            result = classify_league(s, league, DAY, CTX, data_dir=tmp_path)
            # pipe-3 has no gear (not counted); pipe-4 has a broken body (skipped, not fatal);
            # the private, the stale (15 days) and the never-seen characters do not take part
            assert (result.classified, result.skipped) == (2, 1)
            builds = {
                b.character_id: b
                for b in s.scalars(
                    select(CharacterBuild).where(CharacterBuild.run_id == result.run_id)
                )
            }
            assert set(builds) == {"pipe-1", "pipe-2"}
            assert builds["pipe-1"].skill_node_id == "skill:life-attack-lightning-strike"
            assert (
                builds["pipe-1"].items_sha256 == "sha-pipe-1"
                and builds["pipe-1"].passives_sha256 is None
            )
            assert result.review_csv is not None and "Name pipe-1" in result.review_csv.read_text(
                "utf-8"
            )
            # a second full pass replaces the rows (pipe-2 loses its gear: its row disappears)
            s.delete(s.get(RawGear, ("pipe-2", "items")))
            s.flush()
            again = classify_league(s, league, DAY, CTX)
            assert again.run_id == result.run_id and again.classified == 1
            rows = s.scalars(select(CharacterBuild).where(CharacterBuild.run_id == again.run_id))
            assert {b.character_id for b in rows} == {"pipe-1"}
        finally:
            s.rollback()


def test_eligibility_conditions_are_public_and_seen_within_14_days():
    from backend.common.eligibility import ACTIVE_WINDOW_DAYS, eligible_conditions

    public, seen = eligible_conditions(date(2026, 11, 29))
    assert ACTIVE_WINDOW_DAYS == 14
    assert "is_public" in str(public) and "last_seen_on_ladder >=" in str(seen)
    assert seen.right.value == datetime(2026, 11, 15, tzinfo=UTC)  # 14 days before the run date

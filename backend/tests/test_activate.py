"""Static-data activation and the importer run's database records (test DB only)."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.orm import Session

from backend.common.models import DataVersion
from backend.conftest import _alembic_config
from backend.importers import activate, registry, run
from backend.importers.errors import ImporterError
from backend.importers.result import ImportResult
from backend.importers.store import DataStore

T0 = datetime(2026, 11, 20, tzinfo=UTC)
QUIET = lambda _line: None  # noqa: E731


@pytest.fixture
def session(test_engine: Engine):
    with Session(test_engine) as s:
        s.query(DataVersion).delete()
        s.commit()
        yield s
        s.rollback()
        s.query(DataVersion).delete()
        s.commit()


def add(session: Session, source: str, version: str, status: str, days: int) -> None:
    session.add(
        DataVersion(
            source=source,
            version=version,
            status=status,
            fetched_at=T0 + timedelta(days=days),
            files=[],
        )
    )
    session.commit()


def put(store: DataStore, source: str, version: str) -> None:
    store.commit(source, version, {"f.json": b"{}"})


def status_of(session: Session, source: str, version: str) -> str:
    session.expire_all()
    return session.get(DataVersion, (source, version)).status


def world(tmp_path, session: Session) -> DataStore:
    """repoe and poere: 3.29 active, 3.30 staged. skilltree: only abc, staged."""
    store = DataStore(tmp_path)
    for source in ("repoe", "poere"):
        for version in ("3.29", "3.30"):
            put(store, source, version)
        store.set_active(source, "3.29")
        add(session, source, "3.29", "active", 0)
        add(session, source, "3.30", "staged", 5)
    put(store, "skilltree", "abc")
    add(session, "skilltree", "abc", "staged", 5)
    return store


def pointers(store: DataStore) -> dict[str, str | None]:
    return {s: store.active_version(s) for s in activate.SOURCES}


UNCHANGED = {"repoe": "3.29", "poere": "3.29", "skilltree": None}


# ------------------------------------------------------------ the importer run records rows


@pytest.mark.db
def test_run_records_staged_and_rejected_rows(session, monkeypatch, tmp_path):
    @contextmanager
    def scope():
        yield session

    monkeypatch.setattr(run, "session_scope", scope)
    store = DataStore(tmp_path)
    put(store, "skilltree", "abc")
    run.record_results(
        [
            ImportResult("repoe", "staged", "3.30", [{"path": "a", "sha256": "00"}]),
            ImportResult("poere", "rejected", "3.30", message="checksum mismatch"),
            ImportResult("skilltree", "failed", message="boom"),
        ],
        store,
    )
    assert status_of(session, "repoe", "3.30") == "staged"
    assert status_of(session, "poere", "3.30") == "rejected"
    assert session.query(DataVersion).count() == 2  # failed wrote nothing


@pytest.mark.db
def test_unchanged_without_a_row_is_recorded_as_staged_from_disk(session, monkeypatch, tmp_path):
    @contextmanager
    def scope():
        yield session

    monkeypatch.setattr(run, "session_scope", scope)
    store = DataStore(tmp_path)
    listing = store.commit("repoe", "3.30", {"b.json": b"[]", "a.json": b"{}"})
    put(store, "repoe", "3.31")
    add(session, "repoe", "3.31", "active", 1)  # has a row: untouched
    results = [
        ImportResult("repoe", "unchanged", "3.30"),
        ImportResult("repoe", "unchanged", "3.31"),
        ImportResult("poere", "unchanged", "3.30"),  # not on disk: nothing to record
    ]
    run.record_results(results, store)
    row = session.get(DataVersion, ("repoe", "3.30"))
    assert row.status == "staged" and row.files == listing
    assert status_of(session, "repoe", "3.31") == "active"
    assert session.get(DataVersion, ("repoe", "3.31")).files == []
    assert session.get(DataVersion, ("poere", "3.30")) is None


# ------------------------------------------------------------------------------- activation


@pytest.mark.db
def test_activate_picks_the_newest_staged(tmp_path, session):
    store = world(tmp_path, session)
    for source in ("repoe", "poere"):  # a newer staged row beats the older one
        put(store, source, "3.31")
        add(session, source, "3.31", "staged", 9)
    lines: list[str] = []
    assert activate.run_activate(session, store, out=lines.append) == 0
    assert "repoe: active 3.29 -> 3.31" in lines
    assert "poere: active 3.29 -> 3.31" in lines
    assert "skilltree: active none -> abc" in lines
    assert pointers(store) == {"repoe": "3.31", "poere": "3.31", "skilltree": "abc"}
    assert status_of(session, "repoe", "3.31") == "active"
    assert status_of(session, "repoe", "3.29") == "staged"
    assert status_of(session, "repoe", "3.30") == "staged"


@pytest.mark.db
def test_nothing_to_activate(tmp_path, session):
    lines: list[str] = []
    assert activate.run_activate(session, DataStore(tmp_path), out=lines.append) == 0
    assert lines == [f"{s}: nothing to activate" for s in activate.SOURCES]


@pytest.mark.db
def test_a_staged_row_older_than_the_active_one_is_not_a_candidate(session):
    add(session, "repoe", "old", "staged", 0)
    add(session, "repoe", "new", "active", 3)
    assert activate.find_candidate(session, "repoe") is None


@pytest.mark.db
def test_a_patch_mismatch_changes_nothing(tmp_path, session):
    store = world(tmp_path, session)
    session.query(DataVersion).filter_by(source="poere", version="3.30").delete()
    session.commit()  # only RePoE moves on: 3.30 against poe.re 3.29
    lines: list[str] = []
    assert activate.run_activate(session, store, out=lines.append) == 1
    assert any("not on the same game patch" in line for line in lines)
    assert pointers(store) == UNCHANGED
    assert status_of(session, "repoe", "3.29") == "active"
    assert status_of(session, "repoe", "3.30") == "staged"
    assert status_of(session, "skilltree", "abc") == "staged"  # the unrelated source waits too


@pytest.mark.db
def test_rollback_of_one_source_of_the_pair_is_a_patch_mismatch(tmp_path, session):
    store = world(tmp_path, session)
    assert activate.run_activate(session, store, out=QUIET) == 0
    after = pointers(store)
    assert after == {"repoe": "3.30", "poere": "3.30", "skilltree": "abc"}
    lines: list[str] = []
    code = activate.run_activate(session, store, pairs=[("repoe", "3.29")], out=lines.append)
    assert code == 1 and pointers(store) == after
    assert status_of(session, "repoe", "3.30") == "active"


@pytest.mark.db
def test_rollback_to_an_exact_version(tmp_path, session):
    store = world(tmp_path, session)
    put(store, "skilltree", "def")
    add(session, "skilltree", "def", "staged", 1)
    assert activate.run_activate(session, store, out=QUIET) == 0
    assert pointers(store)["skilltree"] == "abc"
    lines: list[str] = []
    code = activate.run_activate(session, store, pairs=[("skilltree", "def")], out=lines.append)
    assert code == 0 and lines[0] == "skilltree: active abc -> def"
    assert pointers(store)["skilltree"] == "def"
    assert status_of(session, "skilltree", "def") == "active"
    assert status_of(session, "skilltree", "abc") == "rolled_back"  # def is older
    # the same again is a no-op
    again: list[str] = []
    assert (
        activate.run_activate(session, store, pairs=[("skilltree", "def")], out=again.append) == 0
    )
    assert again == ["skilltree: nothing to activate"]


@pytest.mark.db
def test_rollback_needs_a_recorded_and_stored_version(tmp_path, session):
    store = world(tmp_path, session)
    add(session, "skilltree", "ghost", "staged", 1)  # recorded, not on disk
    add(session, "skilltree", "bad", "rejected", 1)
    put(store, "skilltree", "bad")  # on disk, but rejected
    for version in ("nope", "ghost", "bad"):
        code = activate.run_activate(session, store, pairs=[("skilltree", version)], out=QUIET)
        assert code == 1
    assert pointers(store) == UNCHANGED


@pytest.mark.db
def test_dry_run_changes_nothing(tmp_path, session):
    store = world(tmp_path, session)
    lines: list[str] = []
    assert activate.run_activate(session, store, dry_run=True, out=lines.append) == 0
    assert "repoe: active 3.29 -> 3.30" in lines
    assert pointers(store) == UNCHANGED
    assert status_of(session, "repoe", "3.30") == "staged"
    assert status_of(session, "repoe", "3.29") == "active"


@pytest.mark.db
def test_a_failing_pointer_write_leaves_everything_unchanged(tmp_path, session, monkeypatch):
    store = world(tmp_path, session)
    real = DataStore.set_active
    calls = []

    def flaky(self, source, version):
        calls.append(source)
        if source == "poere":
            raise ImporterError("disk full")
        real(self, source, version)

    monkeypatch.setattr(DataStore, "set_active", flaky)
    lines: list[str] = []
    assert activate.run_activate(session, store, out=lines.append) == 1
    assert calls[:2] == ["repoe", "poere"]  # repoe was written before poere failed
    monkeypatch.setattr(DataStore, "set_active", real)
    assert pointers(store) == UNCHANGED  # and restored
    assert status_of(session, "repoe", "3.30") == "staged"
    assert status_of(session, "repoe", "3.29") == "active"
    assert status_of(session, "skilltree", "abc") == "staged"
    assert any("nothing was committed" in line for line in lines)


@pytest.mark.db
def test_a_failing_commit_restores_the_pointers(tmp_path, session, monkeypatch):
    store = world(tmp_path, session)

    def broken_commit():
        raise RuntimeError("db gone")

    monkeypatch.setattr(session, "commit", broken_commit)
    assert activate.run_activate(session, store, out=QUIET) == 1
    monkeypatch.undo()
    assert pointers(store) == UNCHANGED


@pytest.mark.db
def test_rolling_back_both_of_the_pair_in_one_step(tmp_path, session):
    store = world(tmp_path, session)
    assert activate.run_activate(session, store, out=QUIET) == 0
    lines: list[str] = []
    pairs = [("repoe", "3.29"), ("poere", "3.29")]
    assert activate.run_activate(session, store, pairs=pairs, out=lines.append) == 0
    assert pointers(store)["repoe"] == pointers(store)["poere"] == "3.29"
    for source in ("repoe", "poere"):
        assert status_of(session, source, "3.29") == "active"
        assert status_of(session, source, "3.30") == "rolled_back"
    # a mismatching pair is still refused as a whole
    bad = [("repoe", "3.30"), ("poere", "3.29")]
    assert activate.run_activate(session, store, pairs=bad, out=QUIET) == 1
    assert pointers(store)["repoe"] == "3.29" and status_of(session, "repoe", "3.29") == "active"


@pytest.mark.db
def test_plain_activate_skips_rolled_back_rows_but_naming_one_works(tmp_path, session):
    store = world(tmp_path, session)
    assert activate.run_activate(session, store, out=QUIET) == 0
    pairs = [("repoe", "3.29"), ("poere", "3.29")]
    assert activate.run_activate(session, store, pairs=pairs, out=QUIET) == 0
    assert activate.find_candidate(session, "repoe") is None  # 3.30 is newer but rolled back
    lines: list[str] = []
    assert activate.run_activate(session, store, out=lines.append) == 0
    assert pointers(store)["repoe"] == "3.29"
    forward = [("repoe", "3.30"), ("poere", "3.30")]
    assert activate.run_activate(session, store, pairs=forward, out=QUIET) == 0
    assert status_of(session, "repoe", "3.30") == "active"
    assert status_of(session, "repoe", "3.29") == "staged"  # moving to a newer one: not rolled back


@pytest.mark.db
def test_registry_marks_only_an_older_explicit_target_as_rolled_back(session):
    add(session, "skilltree", "old", "staged", 0)
    add(session, "skilltree", "new", "active", 3)
    registry.activate(session, "skilltree", "old")  # plain: previous goes to staged
    assert status_of(session, "skilltree", "new") == "staged"
    registry.activate(session, "skilltree", "new")
    registry.activate(session, "skilltree", "old", explicit=True)
    assert status_of(session, "skilltree", "new") == "rolled_back"
    with pytest.raises(ValueError):
        registry.activate(session, "skilltree", "new")  # plain activation refuses rolled_back


@pytest.mark.db
def test_dry_run_sends_no_alert(tmp_path, session, _no_alerts_no_webhooks):
    store = world(tmp_path, session)
    session.query(DataVersion).filter_by(source="poere", version="3.30").delete()
    session.commit()
    lines: list[str] = []
    assert activate.run_activate(session, store, dry_run=True, out=lines.append) == 1
    assert any("not on the same game patch" in line for line in lines)
    assert _no_alerts_no_webhooks == []
    assert activate.run_activate(session, store, out=QUIET) == 1  # a real run does alert
    assert len(_no_alerts_no_webhooks) == 1


@pytest.mark.db
def test_a_failed_pointer_restore_is_reported(tmp_path, session, monkeypatch):
    store = world(tmp_path, session)
    real = DataStore.set_active

    def flaky(self, source, version):
        if source == "poere" or version == "3.29":  # the write for poere and any restore fail
            raise ImporterError("disk full")
        real(self, source, version)

    monkeypatch.setattr(DataStore, "set_active", flaky)
    lines: list[str] = []
    assert activate.run_activate(session, store, out=lines.append) == 1
    assert "could not restore ACTIVE pointer for repoe (now 3.30, was 3.29)" in lines
    assert any("nothing was committed to the database" in line for line in lines)
    monkeypatch.setattr(DataStore, "set_active", real)
    assert status_of(session, "repoe", "3.29") == "active"


@pytest.mark.db
def test_migration_0003_up_and_down(test_engine):
    cfg = _alembic_config()

    def insert(status: str) -> None:
        with test_engine.begin() as c:
            c.execute(
                text(
                    "INSERT INTO data_versions (source, version, status, files) "
                    "VALUES ('repoe', 'mig', :s, '[]')"
                ),
                {"s": status},
            )

    def clear() -> None:
        with test_engine.begin() as c:
            c.execute(text("DELETE FROM data_versions WHERE version = 'mig'"))

    try:
        insert("rolled_back")
        command.downgrade(cfg, "0002")
        with test_engine.connect() as c:
            assert (
                c.execute(text("SELECT status FROM data_versions WHERE version='mig'")).scalar()
                == "staged"
            )
        clear()
        with pytest.raises(Exception, match="ck_data_versions_status"):
            insert("rolled_back")
        command.upgrade(cfg, "head")
        clear()
        insert("rolled_back")
        assert "data_versions" in inspect(test_engine).get_table_names()
    finally:
        command.upgrade(cfg, "head")
        clear()


def test_main_without_a_data_dir_exits_2(monkeypatch, capsys):
    monkeypatch.setattr(
        activate, "get_settings", lambda: SimpleNamespace(data_dir=None, log_level="INFO")
    )
    assert activate.main([]) == 2
    assert "ELO_DATA_DIR" in capsys.readouterr().err


def test_main_rejects_half_a_rollback_request(capsys):
    assert activate.main(["--source", "repoe"]) == 1
    assert activate.main(["--source", "nope", "--version", "1"]) == 1
    assert activate.main(["--source", "repoe", "--source", "poere", "--version", "1"]) == 1
    argv = ["--source", "repoe", "--version", "1", "--source", "repoe", "--version", "2"]
    assert activate.main(argv) == 1
    assert capsys.readouterr().err

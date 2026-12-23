"""The ``python -m backend.simulator`` command, on the recorded fixture store."""

import json
import logging
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from backend.aggregation.inputs import newest_natural_run
from backend.common.models import NaturalRate, NaturalRateRun
from backend.importers import poere, repoe
from backend.importers.store import DataStore
from backend.simulator import run as sim_run

FIX = Path(__file__).resolve().parent / "fixtures" / "importers"
PATCH = "3.30.0.4.3"


def stored(tmp_path, *, activate: bool = True) -> DataStore:
    store = DataStore(tmp_path)
    files = {name: (FIX / "repoe" / name).read_bytes() for name in repoe.JSON_FILES}
    files["version.txt"] = f"{PATCH}\n".encode()
    store.commit("repoe", PATCH, files)
    meta = json.dumps({"patch": PATCH, "commit": "17bc109"}).encode()
    store.commit(
        "poere",
        PATCH,
        {
            poere.STORED_ITEM_NAME: (FIX / "poere" / poere.STORED_ITEM_NAME).read_bytes(),
            poere.META_NAME: meta,
        },
    )
    if activate:
        store.set_active("repoe", PATCH)
        store.set_active("poere", PATCH)
    return store


@pytest.fixture
def scope(test_engine: Engine):
    with Session(test_engine) as s:
        s.query(NaturalRateRun).delete()
        s.commit()

    @contextmanager
    def make():
        with Session(test_engine) as session:
            yield session
            session.commit()

    yield make
    with Session(test_engine) as s:
        s.query(NaturalRateRun).delete()
        s.commit()


def runs(test_engine: Engine) -> list[NaturalRateRun]:
    with Session(test_engine) as s:
        return list(s.scalars(select(NaturalRateRun)))


@pytest.mark.db
def test_a_full_enough_run_is_stored(tmp_path, scope, test_engine, monkeypatch, caplog):
    # "default" is lowered for the test so the run stays small; the rule under test is the same
    monkeypatch.setattr(sim_run, "SimParams", _small_default(500))
    lines: list[str] = []
    with caplog.at_level(logging.INFO, logger=sim_run.logger.name):
        code = sim_run.run_simulation(stored(tmp_path), scope=scope, out=lines.append)
    assert code == 0
    (run,) = runs(test_engine)
    assert run.patch == PATCH and run.repoe_version == PATCH and run.samples == 500
    with Session(test_engine) as s:
        rows = s.scalars(select(NaturalRate).where(NaturalRate.run_id == run.id)).all()
        assert rows and {r.tier_set for r in rows} == {"Ring|default+ring"}
        assert newest_natural_run(s, PATCH).id == run.id
    assert f"{len(rows)} rate rows" in lines[0] and "stored" in lines[1]
    assert any("tier set 1 of 1" in r.message for r in caplog.records)


@pytest.mark.db
def test_has_rates_is_true_only_after_a_stored_run(tmp_path, scope, test_engine, monkeypatch):
    monkeypatch.setattr(sim_run, "SimParams", _small_default(500))
    store = stored(tmp_path)
    assert sim_run.has_rates(store, scope=scope) is False
    assert sim_run.run_simulation(store, scope=scope, out=lambda _line: None) == 0
    assert sim_run.has_rates(store, scope=scope) is True


def _small_default(samples: int):
    from backend.simulator.params import SimParams as Real

    def factory(**kwargs):
        return Real(**({"samples": samples} | kwargs))

    return factory


@pytest.mark.db
def test_a_trial_below_the_default_is_not_stored(tmp_path, scope, test_engine):
    lines: list[str] = []
    assert sim_run.run_simulation(stored(tmp_path), samples=300, scope=scope, out=lines.append) == 0
    assert runs(test_engine) == []
    assert "not stored" in lines[-1] and "rate rows" in lines[0]


@pytest.mark.db
def test_a_trial_with_store_is_stored(tmp_path, scope, test_engine):
    lines: list[str] = []
    code = sim_run.run_simulation(
        stored(tmp_path), samples=300, force_store=True, scope=scope, out=lines.append
    )
    assert code == 0
    (run,) = runs(test_engine)
    assert run.samples == 300


def test_an_invalid_sample_count_is_an_error(tmp_path):
    lines: list[str] = []
    assert sim_run.run_simulation(stored(tmp_path), samples=0, out=lines.append) == 1
    assert "failed" in lines[0]


def test_should_store_rule():
    default = sim_run.SimParams()
    assert not sim_run.should_store(sim_run.SimParams(samples=default.samples - 1), default, False)
    assert sim_run.should_store(sim_run.SimParams(samples=default.samples - 1), default, True)
    assert sim_run.should_store(default, default, False)


def test_main_refuses_without_active_data(tmp_path, monkeypatch, capsys):
    store = stored(tmp_path / "data", activate=False)
    settings = SimpleNamespace(data_dir=store.root, log_level="INFO")
    monkeypatch.setattr(sim_run, "get_settings", lambda: settings)
    assert sim_run.main(["--samples", "10"]) == 2
    assert "no active" in capsys.readouterr().err


def test_main_refuses_without_a_data_dir(monkeypatch, capsys):
    settings = SimpleNamespace(data_dir=None, log_level="INFO")
    monkeypatch.setattr(sim_run, "get_settings", lambda: settings)
    assert sim_run.main([]) == 2
    assert "ELO_DATA_DIR" in capsys.readouterr().err


def test_main_trial_runs_end_to_end_without_a_database(tmp_path, monkeypatch, capsys):
    store = stored(tmp_path)
    settings = SimpleNamespace(data_dir=store.root, log_level="INFO")
    monkeypatch.setattr(sim_run, "get_settings", lambda: settings)
    assert sim_run.main(["--samples", "200"]) == 0  # trial: never opens a session
    assert "not stored" in capsys.readouterr().out


@pytest.mark.db
def test_a_database_error_while_storing_is_reported(tmp_path):
    from sqlalchemy.exc import OperationalError

    @contextmanager
    def broken():
        raise OperationalError("insert", {}, Exception("down"))
        yield

    lines: list[str] = []
    code = sim_run.run_simulation(
        stored(tmp_path), samples=300, force_store=True, scope=broken, out=lines.append
    )
    assert code == 1 and lines == ["simulation done but not stored: OperationalError"]

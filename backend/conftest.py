"""Fixtures shared by all backend tests.

Autouse: no test can send an alert or a webhook request. ``test_engine`` serves tests that
need PostgreSQL (marked ``db``).

Only a throwaway database named ``elo_test`` or ``elo_test_<suffix>`` is ever migrated or
written to. The main database
named in the settings is never touched: the maintenance database ``postgres`` is used only to
CREATE / DROP it. ``ELO_TEST_DB_SUFFIX`` gives each parallel run its own database.
"""

import os
import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Engine, create_engine

from backend.common import alerts, db
from backend.common.config import REPO_ROOT, Settings, get_settings

TEST_DB_PREFIX = "elo_test"


def test_db_name() -> str:
    """``elo_test`` or ``elo_test_<suffix>`` from ELO_TEST_DB_SUFFIX (one database per agent)."""
    suffix = os.environ.get("ELO_TEST_DB_SUFFIX", "").strip()
    if suffix and not re.fullmatch(r"[A-Za-z0-9_]+", suffix):
        raise RuntimeError("ELO_TEST_DB_SUFFIX may only contain letters, digits and underscores")
    return TEST_DB_PREFIX + (f"_{suffix}" if suffix else "")


TEST_DB = test_db_name()


def _alembic_config() -> Config:
    return Config(str(Path(REPO_ROOT) / "alembic.ini"))


@pytest.fixture(autouse=True, scope="session")
def _testing_mode():
    """``ELO_TESTING=1`` for the whole session: database code refuses non-test names."""
    old = os.environ.get("ELO_TESTING")
    os.environ["ELO_TESTING"] = "1"
    yield
    if old is None:
        os.environ.pop("ELO_TESTING", None)
    else:
        os.environ["ELO_TESTING"] = old


@pytest.fixture(autouse=True)
def _no_alerts_no_webhooks(monkeypatch):
    """Alerts are recorded, never sent; any ``httpx.post`` (the webhook call) fails loudly."""
    sent: list[str] = []

    def fake_send_alert(message: str, *, level: str = "error") -> None:
        sent.append(message)

    def blocked_post(*args, **kwargs):
        raise RuntimeError("httpx.post is blocked in tests")

    monkeypatch.setattr(alerts, "send_alert", fake_send_alert)
    monkeypatch.setattr(httpx, "post", blocked_post)
    return sent


@pytest.fixture(scope="session")
def test_engine() -> Iterator[Engine]:
    try:
        settings = Settings()
    except Exception:
        pytest.skip("database settings are not available")
    if settings.db_name.startswith(TEST_DB_PREFIX):
        pytest.skip("the main database must not be named elo_test*")

    conn_args = {
        "host": settings.db_host,
        "port": settings.db_port,
        "user": settings.db_user,
        "password": settings.db_pass.get_secret_value(),
        "connect_timeout": 5,
    }
    try:
        admin = psycopg.connect(dbname="postgres", autocommit=True, **conn_args)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL server is not reachable")

    old_name = os.environ.get("ELO_DB_NAME")
    old_testing = os.environ.get("ELO_TESTING")
    engine: Engine | None = None
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB,))
            if cur.fetchone() is None:
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DB)))

        # Environment variables override .env, so everything below targets the test database only.
        os.environ["ELO_DB_NAME"] = TEST_DB
        os.environ["ELO_TESTING"] = "1"  # env.py refuses any other database in this mode
        get_settings.cache_clear()
        db.get_engine.cache_clear()
        db.get_sessionmaker.cache_clear()
        # safety guard before any migration
        assert get_settings().db_name == TEST_DB and TEST_DB.startswith(TEST_DB_PREFIX)

        command.upgrade(_alembic_config(), "head")
        engine = create_engine(get_settings().database_url)
        assert engine.url.database == TEST_DB and engine.url.database.startswith(TEST_DB_PREFIX)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        db.get_engine.cache_clear()
        db.get_sessionmaker.cache_clear()
        if old_name is None:
            os.environ.pop("ELO_DB_NAME", None)
        else:
            os.environ["ELO_DB_NAME"] = old_name
        if old_testing is None:
            os.environ.pop("ELO_TESTING", None)
        else:
            os.environ["ELO_TESTING"] = old_testing
        get_settings.cache_clear()
        with admin.cursor() as cur:
            cur.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(TEST_DB))
            )
        admin.close()

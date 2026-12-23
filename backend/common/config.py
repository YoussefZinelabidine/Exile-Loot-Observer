"""Application settings, read from the repo-root .env (variables prefixed ELO_)."""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

# backend/common/config.py -> repo root is three levels up.
REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ELO_",
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    db_host: str
    db_port: int = 5432
    db_name: str
    db_user: str
    db_pass: SecretStr

    account_hash_salt: SecretStr | None = None
    discord_webhook_url: SecretStr | None = None

    contact_email: str | None = None
    project_url: str | None = None

    data_dir: Path | None = None  # ELO_DATA_DIR: downloaded static data, outside the repo

    # Snapshot publishing (P3-B3): the public data repository "owner/name" and a fine-grained
    # token with Contents read and write on that repository only.
    data_repo: str | None = None
    github_token: SecretStr | None = None
    min_app_version: str = "0.0.1"  # oldest app version that can read the published files

    log_level: str = "INFO"

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_pass.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def require_account_hash_salt(settings: Settings | None = None) -> str:
    """Return the account-hash salt, or raise if it is not configured."""
    settings = settings or get_settings()
    if settings.account_hash_salt is None or not settings.account_hash_salt.get_secret_value():
        raise RuntimeError(
            "ELO_ACCOUNT_HASH_SALT is not set. Anything that hashes account names "
            "refuses to run without it; set it in the server's .env."
        )
    return settings.account_hash_salt.get_secret_value()


TEST_DB_PREFIX = "elo_test"


def under_test() -> bool:
    """True inside the test suite (``ELO_TESTING=1`` or a running pytest test)."""
    return os.environ.get("ELO_TESTING") == "1" or "PYTEST_CURRENT_TEST" in os.environ


def guard_test_database(settings: "Settings") -> None:
    """Under test, refuse any database whose name does not start with ``elo_test``."""
    if under_test() and not settings.db_name.startswith(TEST_DB_PREFIX):
        raise RuntimeError(
            f"refusing to connect to database {settings.db_name!r} while testing: "
            f"only {TEST_DB_PREFIX}* databases are allowed"
        )

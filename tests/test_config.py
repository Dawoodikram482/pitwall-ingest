"""Settings and engine creation."""

from datetime import timedelta

import pytest
from pydantic import ValidationError

from pitwall_ingest.adapters.db import create_db_engine
from pitwall_ingest.config import DEFAULT_DATABASE_URL, Settings, get_settings


def test_database_url_defaults_to_local_compose_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    settings = Settings(_env_file=None)

    assert str(settings.database_url) == DEFAULT_DATABASE_URL


def test_database_url_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db.example.com:6543/f1")

    settings = Settings(_env_file=None)

    assert settings.database_url.hosts()[0]["host"] == "db.example.com"
    assert settings.database_url.path == "/f1"


def test_non_postgres_url_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "mysql://u:p@localhost/f1")

    with pytest.raises(ValueError, match="URL scheme"):
        Settings(_env_file=None)


def test_engine_uses_the_given_url_or_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@settings-host:5432/f1")
    get_settings.cache_clear()
    try:
        assert create_db_engine().url.host == "settings-host"
        assert create_db_engine("postgresql+psycopg://u:p@other:5432/f1").url.host == "other"
    finally:
        get_settings.cache_clear()


def test_schedule_settings_and_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCHEDULE_FIRST_DELAY_MINUTES", "90")
    monkeypatch.setenv("SCHEDULE_RETRY_MINUTES", "15, 45")

    policy = Settings().schedule_policy()

    assert policy.first_delay == timedelta(minutes=90)
    assert policy.retry_delays == (timedelta(minutes=15), timedelta(minutes=45))
    assert policy.max_attempts == 3


def test_schedule_defaults_and_bad_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().schedule_policy().max_attempts == 5
    assert Settings().schedule_allow_clock_override is False
    monkeypatch.setenv("SCHEDULE_RETRY_MINUTES", "30,0")
    with pytest.raises(ValidationError, match="at least one minute"):
        Settings()


def test_schedule_sessions_and_catch_up(monkeypatch: pytest.MonkeyPatch) -> None:
    default = Settings().schedule_policy()
    assert default.sessions == frozenset({"Race", "Qualifying", "Sprint", "Sprint Qualifying"})
    assert default.catch_up == timedelta(days=3)
    monkeypatch.setenv("SCHEDULE_SESSIONS", "Race, Practice 1")
    monkeypatch.setenv("SCHEDULE_CATCH_UP_HOURS", "24")

    policy = Settings().schedule_policy()

    assert policy.sessions == frozenset({"Race", "Practice 1"})
    assert policy.catch_up == timedelta(hours=24)

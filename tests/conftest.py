"""Shared test fixtures."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from pitwall_ingest.config import Settings, get_settings

# Settings a developer typically has in .env or the shell; none of them may change a test.
_LOCAL_SETTINGS = ("INGEST_API_TOKEN", "DATABASE_URL", "SCHEDULE_ALLOW_CLOCK_OVERRIDE")


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run every test as on a fresh checkout: no .env file, no cached settings.

    Without this, a token in your .env (as the n8n stack needs) makes the API tests that
    expect an open endpoint get 401, and a test could read your real database URL.
    Tests that need a setting set it with monkeypatch.
    """
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in _LOCAL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class FakeClock:
    """Clock whose time only moves when a test advances it."""

    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(datetime(2026, 10, 11, 12, 0, tzinfo=UTC))


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """A Postgres for the database tests, which wipe it: never point this at real data.

    1. ``TEST_DATABASE_URL`` when set (CI's service container, or your own throwaway DB);
    2. otherwise a throwaway Postgres 16 started with Testcontainers (needs Docker);
    3. otherwise the database tests are skipped.
    """
    if url := os.environ.get("TEST_DATABASE_URL"):
        yield url
        return
    try:
        from testcontainers.community.postgres import PostgresContainer

        container = PostgresContainer("postgres:16-alpine", driver="psycopg")
        container.start()
    except Exception as exc:
        pytest.skip(f"no TEST_DATABASE_URL and no Docker for Testcontainers ({type(exc).__name__})")
    try:
        yield container.get_connection_url()
    finally:
        container.stop()

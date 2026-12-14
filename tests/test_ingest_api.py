"""HTTP trigger for loads and run status, with a fake loader."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from pitwall_ingest.api.app import create_app
from pitwall_ingest.services.loader import SessionLoader
from tests.fakes import RACE_KEY, FixtureSource, MemoryStore


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


def client_for(store: MemoryStore, token: str | None = None) -> TestClient:
    @asynccontextmanager
    async def factory() -> AsyncIterator[SessionLoader]:
        yield SessionLoader(FixtureSource(), store)

    return TestClient(create_app(loader_factory=factory, api_token=token))


def test_post_starts_a_load_and_the_run_can_be_polled(store: MemoryStore) -> None:
    client = client_for(store)

    response = client.post(f"/sessions/{RACE_KEY}/load")

    assert response.status_code == 202
    body = response.json()
    assert body == {"run_id": 1, "session_key": RACE_KEY, "status": "running", "run_url": "/ingestion-runs/1"}
    # TestClient runs background tasks before returning, so the load has finished.
    run = client.get(body["run_url"]).json()
    assert (run["status"], run["rows_written"]) == ("ok", 467)


def test_unknown_run_is_404(store: MemoryStore) -> None:
    assert client_for(store).get("/ingestion-runs/42").status_code == 404


def test_a_configured_token_is_required(store: MemoryStore) -> None:
    client = client_for(store, token="s3cret")  # noqa: S106 - test token

    assert client.post(f"/sessions/{RACE_KEY}/load").status_code == 401
    assert (
        client.post(f"/sessions/{RACE_KEY}/load", headers={"Authorization": "Bearer nope"}).status_code == 401
    )
    ok = client.post(f"/sessions/{RACE_KEY}/load", headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 202


def test_the_token_comes_from_the_settings(monkeypatch: pytest.MonkeyPatch, store: MemoryStore) -> None:
    from pitwall_ingest.config import get_settings

    monkeypatch.setenv("INGEST_API_TOKEN", "from-env")
    get_settings.cache_clear()
    try:

        @asynccontextmanager
        async def factory() -> AsyncIterator[SessionLoader]:
            yield SessionLoader(FixtureSource(), store)

        client = TestClient(create_app(loader_factory=factory))
        assert client.post(f"/sessions/{RACE_KEY}/load").status_code == 401
        headers = {"Authorization": "Bearer from-env"}
        assert client.post(f"/sessions/{RACE_KEY}/load", headers=headers).status_code == 202
    finally:
        get_settings.cache_clear()


def test_a_database_problem_is_a_503_not_a_500() -> None:
    from sqlalchemy.exc import OperationalError

    class BrokenStore(MemoryStore):
        def start_run(self, session_key: int) -> int:
            raise OperationalError("INSERT", {}, ConnectionError("refused"))

    @asynccontextmanager
    async def factory() -> AsyncIterator[SessionLoader]:
        yield SessionLoader(FixtureSource(), BrokenStore())

    response = TestClient(create_app(loader_factory=factory)).post(f"/sessions/{RACE_KEY}/load")

    assert response.status_code == 503
    assert "not migrated" in response.json()["detail"]

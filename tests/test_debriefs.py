"""Race debriefs (PW-19): the claiming rules, the endpoints and the CLI, all in memory."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from pitwall_ingest.api.app import create_app
from pitwall_ingest.cli import main
from pitwall_ingest.domain.debrief import STALE_AFTER, Debrief, RaceRef, may_claim
from pitwall_ingest.domain.ports import DebriefStore
from tests.fakes import MemoryDebriefStore

NOW = datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
TOKEN = "s3cret"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}
QATAR = {"session_key": 11446, "meeting_key": 1306, "meeting_name": "Qatar Grand Prix", "year": 2026}
DRAFT = {
    "title": "2026 Qatar Grand Prix: race debrief",
    "markdown": "# 2026 Qatar Grand Prix: race debrief\n\nVerstappen won.\n",
    "grounded": True,
    "details": {"sections": [{"id": "result", "grounded": True}], "llm": {"calls": 9, "tokens": 12000}},
}


def debrief(status: str, *, updated: datetime = NOW) -> Debrief:
    race = RaceRef(session_key=1, meeting_key=None, meeting_name="Test Grand Prix", year=2026)
    return Debrief(race=race, status=status, attempts=1, created_at=updated, updated_at=updated)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("existing", "force", "expected"),
    [
        (None, False, True),
        (debrief("draft"), False, False),
        (debrief("draft"), True, True),
        (debrief("failed"), False, True),
        (debrief("writing"), False, False),
        (debrief("writing", updated=NOW - STALE_AFTER - timedelta(seconds=1)), False, True),
    ],
    ids=["new", "draft", "draft-forced", "failed", "writing", "writing-abandoned"],
)
def test_may_claim(existing: Debrief | None, force: bool, expected: bool) -> None:
    assert may_claim(existing, NOW, force=force) is expected


def test_race_title() -> None:
    assert RaceRef(1, None, "Qatar Grand Prix", 2026).title == "2026 Qatar Grand Prix"


@pytest.fixture
def store() -> MemoryDebriefStore:
    return MemoryDebriefStore()


def client_for(store: MemoryDebriefStore) -> TestClient:
    @contextmanager
    def factory() -> Iterator[DebriefStore]:
        yield store

    return TestClient(create_app(debriefs_factory=factory, api_token=TOKEN, clock=lambda: NOW))


def test_claim_then_save_then_read(store: MemoryDebriefStore) -> None:
    client = client_for(store)

    first = client.post("/debriefs", json=QATAR, headers=AUTH)
    assert first.status_code == 201
    assert first.json()["go"] is True
    assert first.json()["debrief"]["status"] == "writing"
    assert first.json()["debrief"]["title"] == "2026 Qatar Grand Prix: race debrief"

    again = client.post("/debriefs", json=QATAR, headers=AUTH)
    assert again.status_code == 200
    assert again.json()["go"] is False, "one writer per race"

    saved = client.put("/debriefs/11446", json=DRAFT, headers=AUTH)
    assert saved.status_code == 200
    assert saved.json()["status"] == "draft"
    assert "markdown" not in saved.json()

    after = client.post("/debriefs", json=QATAR, headers=AUTH)
    assert after.json()["go"] is False, "a draft is not written twice"

    full = client.get("/debriefs/11446").json()
    assert full["markdown"] == DRAFT["markdown"]
    assert full["grounded"] is True
    assert full["details"]["llm"]["calls"] == 9
    assert full["written_at"] == "2026-11-30T20:00:00+00:00"

    text = client.get("/debriefs/11446/markdown")
    assert text.headers["content-type"].startswith("text/markdown")
    assert text.text == DRAFT["markdown"]

    listing = client.get("/debriefs", params={"year": 2026}).json()
    assert listing["year"] == 2026
    assert [(d["session_key"], d["status"]) for d in listing["debriefs"]] == [(11446, "draft")]
    assert "markdown" not in listing["debriefs"][0]
    assert client.get("/debriefs").json()["year"] == 2026


def test_force_writes_it_again(store: MemoryDebriefStore) -> None:
    client = client_for(store)
    client.post("/debriefs", json=QATAR, headers=AUTH)
    client.put("/debriefs/11446", json=DRAFT, headers=AUTH)

    forced = client.post("/debriefs", params={"force": "true"}, json=QATAR, headers=AUTH)

    assert forced.status_code == 201
    assert forced.json()["debrief"]["attempts"] == 2


def test_a_failure_is_kept_and_retried(store: MemoryDebriefStore) -> None:
    client = client_for(store)
    client.post("/debriefs", json=QATAR, headers=AUTH)

    failed = client.post(
        "/debriefs/11446/failed", json={"error": "llm_unavailable: all providers"}, headers=AUTH
    )
    assert failed.json()["status"] == "failed"
    assert failed.json()["error"] == "llm_unavailable: all providers"
    assert client.get("/debriefs/11446/markdown").status_code == 404

    retry = client.post("/debriefs", json=QATAR, headers=AUTH)
    assert retry.json()["go"] is True
    assert retry.json()["debrief"]["attempts"] == 2
    assert retry.json()["debrief"]["error"] is None


def test_a_late_failure_keeps_the_draft(store: MemoryDebriefStore) -> None:
    client = client_for(store)
    client.post("/debriefs", json=QATAR, headers=AUTH)
    client.put("/debriefs/11446", json=DRAFT, headers=AUTH)

    kept = client.post("/debriefs/11446/failed", json={"error": "timeout"}, headers=AUTH)

    assert kept.json()["status"] == "draft"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("put", "/debriefs/1", DRAFT),
        ("post", "/debriefs/1/failed", {"error": "x"}),
        ("get", "/debriefs/1", None),
        ("get", "/debriefs/1/markdown", None),
    ],
)
def test_unknown_race_is_404(store: MemoryDebriefStore, method: str, path: str, body: object) -> None:
    response = client_for(store).request(method, path, json=body, headers=AUTH)
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/debriefs", QATAR),
        ("put", "/debriefs/1", DRAFT),
        ("post", "/debriefs/1/failed", {"error": "x"}),
    ],
)
def test_writes_need_the_token(store: MemoryDebriefStore, method: str, path: str, body: object) -> None:
    assert client_for(store).request(method, path, json=body).status_code == 401


def test_bad_bodies_are_422(store: MemoryDebriefStore) -> None:
    client = client_for(store)
    assert client.post("/debriefs", json={**QATAR, "session_key": 0}, headers=AUTH).status_code == 422
    assert client.put("/debriefs/1", json={**DRAFT, "markdown": ""}, headers=AUTH).status_code == 422


def test_cli_list_and_show(store: MemoryDebriefStore, capsys: pytest.CaptureFixture[str]) -> None:
    @contextmanager
    def factory() -> Iterator[DebriefStore]:
        yield store

    assert main(["debrief", "list", "--year", "2026"], debriefs_factory=factory) == 0
    assert "no debriefs for 2026 yet" in capsys.readouterr().out

    race = RaceRef(11446, 1306, "Qatar Grand Prix", 2026)
    store.claim(race, NOW)
    assert main(["debrief", "show", "--session-key", "11446"], debriefs_factory=factory) == 1
    assert "is writing" in capsys.readouterr().out

    store.fail(11446, "timeout", NOW)
    assert main(["debrief", "show", "--session-key", "11446"], debriefs_factory=factory) == 1
    assert "is failed: timeout" in capsys.readouterr().out

    store.claim(race, NOW)
    store.save(11446, title="t", markdown="# Qatar\n", grounded=False, details=None, now=NOW)
    assert main(["debrief", "list", "--year", "2026"], debriefs_factory=factory) == 0
    table = capsys.readouterr().out
    assert "2026 Qatar Grand Prix" in table
    assert "draft" in table
    assert "CHECK" in table

    assert main(["debrief", "show", "--session-key", "11446"], debriefs_factory=factory) == 0
    assert capsys.readouterr().out == "# Qatar\n"
    assert main(["debrief", "show", "--session-key", "2"], debriefs_factory=factory) == 1

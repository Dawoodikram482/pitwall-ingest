"""The schedule endpoints, with an in-memory scheduler and a fixed clock."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from pitwall_ingest.api.app import create_app
from pitwall_ingest.domain.schedule import ScheduledLoad
from pitwall_ingest.services.schedule import Scheduler
from tests.fakes import RACE_KEY, FixtureSource, MemoryScheduleStore, MemoryStore

NOW = datetime(2026, 10, 11, 20, 0, tzinfo=UTC)
TOKEN = "s3cret"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def schedule() -> MemoryScheduleStore:
    return MemoryScheduleStore()


def client_for(
    schedule: MemoryScheduleStore, *, source: FixtureSource | None = None, allow_override: bool = False
) -> TestClient:
    sessions = MemoryStore()

    @asynccontextmanager
    async def factory() -> AsyncIterator[Scheduler]:
        yield Scheduler(source or FixtureSource(), sessions, schedule, loads_per_tick=10)

    app = create_app(
        scheduler_factory=factory, api_token=TOKEN, clock=lambda: NOW, allow_clock_override=allow_override
    )
    return TestClient(app)


def test_tick_loads_due_sessions_and_reports_debriefs(schedule: MemoryScheduleStore) -> None:
    body = client_for(schedule).post("/schedule/tick", headers=AUTH).json()

    assert body["busy"] is False
    assert body["calendar_sessions"] == 5
    assert len(body["attempts"]) == 5
    assert body["alerts"] == []
    assert body["debriefs"] == [
        {"session_key": RACE_KEY, "meeting_key": 1296, "meeting_name": "Singapore Grand Prix", "year": 2026}
    ]
    assert body["now"] == "2026-10-11T20:00:00+00:00"


def test_tick_reports_sessions_given_up_as_alerts(schedule: MemoryScheduleStore) -> None:
    client = client_for(schedule, source=FixtureSource(fail_on="laps"), allow_override=True)
    client.post("/schedule/tick", headers=AUTH)
    later = NOW
    body: dict[str, object] = {}
    for _ in range(4):
        later += timedelta(hours=5)
        body = client.post("/schedule/tick", headers=AUTH, json={"now": later.isoformat()}).json()

    alerts = body["alerts"]
    assert isinstance(alerts, list)
    assert {alert["session_key"] for alert in alerts} == {11378, 11379, 11383, 11384, RACE_KEY}
    assert all(alert["outcome"] == "gave_up" and alert["attempt"] == 5 for alert in alerts)


def test_tick_needs_the_token(schedule: MemoryScheduleStore) -> None:
    client = client_for(schedule)

    assert client.post("/schedule/tick").status_code == 401
    assert client.post(f"/schedule/{RACE_KEY}/reset").status_code == 401


def test_the_clock_override_is_refused_unless_allowed(schedule: MemoryScheduleStore) -> None:
    response = client_for(schedule).post("/schedule/tick", headers=AUTH, json={"now": "2026-11-01T22:00:00Z"})

    assert response.status_code == 403
    assert "SCHEDULE_ALLOW_CLOCK_OVERRIDE" in response.json()["detail"]


def test_the_clock_override_moves_the_tick(schedule: MemoryScheduleStore) -> None:
    client = client_for(schedule, allow_override=True)

    body = client.post("/schedule/tick", headers=AUTH, json={"now": "2026-10-10T20:00:00Z"}).json()

    assert body["now"] == "2026-10-10T20:00:00+00:00"
    assert RACE_KEY not in [a["session_key"] for a in body["attempts"]]


def test_a_naive_time_is_rejected(schedule: MemoryScheduleStore) -> None:
    client = client_for(schedule, allow_override=True)

    assert client.post("/schedule/tick", headers=AUTH, json={"now": "2026-10-10T20:00:00"}).status_code == 422


def test_get_schedule_lists_the_season(schedule: MemoryScheduleStore) -> None:
    client = client_for(schedule)
    assert client.get("/schedule").json() == {"year": 2026, "sessions": []}
    client.post("/schedule/tick", headers=AUTH)

    body = client.get("/schedule", params={"year": 2026}).json()

    race = body["sessions"][-1]
    assert race["session_key"] == RACE_KEY
    assert (race["meeting_name"], race["session_name"], race["state"], race["attempts"]) == (
        "Singapore Grand Prix",
        "Race",
        "done",
        1,
    )
    assert race["date_end"] == "2026-10-11T14:00:00+00:00"


def test_reset_makes_a_session_due(schedule: MemoryScheduleStore) -> None:
    client = client_for(schedule)
    client.post("/schedule/tick", headers=AUTH)

    body = client.post(f"/schedule/{RACE_KEY}/reset", headers=AUTH).json()

    assert (body["state"], body["attempts"], body["next_attempt_at"]) == (
        "waiting",
        0,
        "2026-10-11T20:00:00+00:00",
    )
    assert client.post("/schedule/1/reset", headers=AUTH).status_code == 404


def test_a_database_problem_is_503() -> None:
    class Down(MemoryScheduleStore):
        def season(self, year: int) -> list[ScheduledLoad]:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

        def get(self, session_keys: Sequence[int]) -> dict[int, ScheduledLoad]:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    @asynccontextmanager
    async def broken() -> AsyncIterator[Scheduler]:
        yield Scheduler(FixtureSource(), MemoryStore(), Down())

    client = TestClient(create_app(scheduler_factory=broken, api_token=TOKEN, allow_clock_override=False))

    assert client.get("/schedule").status_code == 503
    assert client.post("/schedule/tick", headers=AUTH).status_code == 503

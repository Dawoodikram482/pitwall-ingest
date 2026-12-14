"""The OpenF1 client against recorded responses (respx); no live calls."""

import json
import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from pitwall_ingest.adapters.openf1 import (
    OpenF1Client,
    OpenF1RequestError,
    OpenF1ResponseError,
    OpenF1UnavailableError,
    ResponseCache,
    SlidingWindowRateLimiter,
)
from pitwall_ingest.config import Settings
from pitwall_ingest.domain.ports import F1DataSource

BASE = "https://openf1.test/v1"
FIXTURES = Path(__file__).parent / "fixtures" / "openf1"
RACE = 11388


def fixture(name: str) -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads((FIXTURES / f"{name}.json").read_text())
    return data


class FixedClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class Sleeps:
    """Records waits instead of sleeping."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture
def sleeps() -> Sleeps:
    return Sleeps()


@pytest.fixture
async def client(sleeps: Sleeps, tmp_path: Path) -> AsyncIterator[OpenF1Client]:
    async with OpenF1Client(
        base_url=BASE,
        limiter=SlidingWindowRateLimiter(1000, 1000, sleep=no_sleep),
        cache=ResponseCache(tmp_path / "cache"),
        max_attempts=3,
        backoff_base=1.0,
        clock=FixedClock(datetime(2026, 12, 1, tzinfo=UTC)),
        sleep=sleeps,
        rng=random.Random(7),  # noqa: S311 - deterministic jitter for the test
    ) as openf1:
        yield openf1


def test_client_implements_the_data_source_port(client: OpenF1Client) -> None:
    assert isinstance(client, F1DataSource)


@respx.mock
@pytest.mark.parametrize(
    ("method", "endpoint", "fixture_name"),
    [
        ("drivers", "drivers", "drivers"),
        ("laps", "laps", "laps"),
        ("stints", "stints", "stints"),
        ("pit_stops", "pit", "pit"),
        ("race_control", "race_control", "race_control"),
        ("weather", "weather", "weather"),
        ("intervals", "intervals", "intervals"),
        ("positions", "position", "position"),
        ("session_results", "session_result", "session_result"),
        ("starting_grid", "starting_grid", "starting_grid"),
    ],
)
async def test_each_method_calls_its_endpoint_and_parses(
    client: OpenF1Client, method: str, endpoint: str, fixture_name: str
) -> None:
    route = respx.get(f"{BASE}/{endpoint}", params={"session_key": str(RACE)}).mock(
        return_value=httpx.Response(200, json=fixture(fixture_name))
    )

    records = await getattr(client, method)(RACE)

    assert route.call_count == 1
    assert len(records) == len(fixture(fixture_name))


@respx.mock
async def test_meetings_and_sessions(client: OpenF1Client) -> None:
    respx.get(f"{BASE}/meetings", params={"year": "2026"}).mock(
        return_value=httpx.Response(200, json=fixture("meetings"))
    )
    respx.get(f"{BASE}/sessions", params={"meeting_key": "1296"}).mock(
        return_value=httpx.Response(200, json=fixture("sessions"))
    )

    meetings = await client.meetings(2026)
    sessions = await client.sessions(1296)

    assert "Singapore Grand Prix" in {m.meeting_name for m in meetings}
    assert [s.session_name for s in sessions][-1] == "Race"


@respx.mock
async def test_404_means_no_rows(client: OpenF1Client) -> None:
    respx.get(f"{BASE}/pit").mock(return_value=httpx.Response(404, json={"detail": "No results found."}))

    assert await client.pit_stops(RACE) == []


@respx.mock
async def test_server_errors_are_retried_with_backoff(client: OpenF1Client, sleeps: Sleeps) -> None:
    route = respx.get(f"{BASE}/laps").mock(
        side_effect=[httpx.Response(502), httpx.Response(503), httpx.Response(200, json=fixture("laps"))]
    )

    laps = await client.laps(RACE)

    assert len(laps) == 70
    assert route.call_count == 3
    assert len(sleeps.waits) == 2
    assert 0 <= sleeps.waits[0] <= 1.0
    assert 0 <= sleeps.waits[1] <= 2.0
    assert client.requests_made == 3


@respx.mock
async def test_429_waits_as_long_as_retry_after_says(client: OpenF1Client, sleeps: Sleeps) -> None:
    respx.get(f"{BASE}/weather").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "Too Many Requests"}),
            httpx.Response(200, json=fixture("weather")),
        ]
    )

    await client.weather(RACE)

    assert sleeps.waits == [1.0]


@respx.mock
async def test_429_without_retry_after_uses_backoff(client: OpenF1Client, sleeps: Sleeps) -> None:
    respx.get(f"{BASE}/weather").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "soon"}),
            httpx.Response(200, json=fixture("weather")),
        ]
    )

    await client.weather(RACE)

    assert len(sleeps.waits) == 1
    assert 0 <= sleeps.waits[0] <= 1.0


@respx.mock
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (httpx.ReadTimeout("slow"), "timed out"),
        (httpx.ConnectError("down"), "connection error: ConnectError"),
    ],
)
async def test_network_failures_are_retried_until_attempts_run_out(
    client: OpenF1Client, failure: Exception, reason: str
) -> None:
    route = respx.get(f"{BASE}/laps").mock(side_effect=failure)

    with pytest.raises(OpenF1UnavailableError, match="after 3 attempts") as caught:
        await client.laps(RACE)

    assert caught.value.reason == reason
    assert route.call_count == 3


@respx.mock
async def test_a_body_that_is_not_json_is_retried(client: OpenF1Client) -> None:
    respx.get(f"{BASE}/laps").mock(
        side_effect=[httpx.Response(200, text="<html>oops"), httpx.Response(200, json=fixture("laps"))]
    )

    assert len(await client.laps(RACE)) == 70


@respx.mock
async def test_other_client_errors_raise_without_retrying(client: OpenF1Client) -> None:
    route = respx.get(f"{BASE}/laps").mock(return_value=httpx.Response(422, text="bad filter"))

    with pytest.raises(OpenF1RequestError, match="HTTP 422") as caught:
        await client.laps(RACE)

    assert (caught.value.status, caught.value.detail) == (422, "bad filter")
    assert route.call_count == 1


@respx.mock
@pytest.mark.parametrize(
    "body",
    [{"rows": []}, [{"session_key": RACE, "driver_number": "not a number", "lap_number": 1}]],
)
async def test_unexpected_data_raises_a_response_error(client: OpenF1Client, body: object) -> None:
    respx.get(f"{BASE}/laps").mock(return_value=httpx.Response(200, json=body))

    with pytest.raises(OpenF1ResponseError, match="laps"):
        await client.laps(RACE)


@respx.mock
async def test_finished_sessions_are_served_from_the_cache(client: OpenF1Client) -> None:
    respx.get(f"{BASE}/sessions").mock(return_value=httpx.Response(200, json=fixture("sessions")))
    laps = respx.get(f"{BASE}/laps").mock(return_value=httpx.Response(200, json=fixture("laps")))

    await client.sessions(1296)  # the race ended in October: finished
    first = await client.laps(RACE)
    second = await client.laps(RACE)

    assert first == second
    assert laps.call_count == 1
    assert client.cache_hits == 1


@respx.mock
async def test_sessions_that_are_not_finished_are_never_cached(tmp_path: Path) -> None:
    respx.get(f"{BASE}/sessions").mock(return_value=httpx.Response(200, json=fixture("sessions")))
    laps = respx.get(f"{BASE}/laps").mock(return_value=httpx.Response(200, json=fixture("laps")))
    during_the_race = FixedClock(datetime(2026, 10, 11, 13, 0, tzinfo=UTC))

    async with OpenF1Client(
        base_url=BASE, cache=ResponseCache(tmp_path), clock=during_the_race, sleep=no_sleep
    ) as client:
        await client.sessions(1296)
        await client.laps(RACE)
        await client.laps(RACE)

    assert laps.call_count == 2
    assert not list(tmp_path.rglob("*.json"))


@respx.mock
async def test_mark_finished_enables_the_cache_without_fetching_sessions(client: OpenF1Client) -> None:
    laps = respx.get(f"{BASE}/laps").mock(return_value=httpx.Response(200, json=fixture("laps")))

    client.mark_finished(RACE)
    await client.laps(RACE)
    await client.laps(RACE)

    assert laps.call_count == 1


def test_cache_ignores_unreadable_entries(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path)
    cache.set("laps", {"session_key": 1}, [{"a": 1}])
    path = next(tmp_path.rglob("*.json"))

    assert cache.get("laps", {"session_key": 1}) == [{"a": 1}]
    path.write_text("{not json")
    assert cache.get("laps", {"session_key": 1}) is None
    path.write_text('{"rows": "not a list"}')
    assert cache.get("laps", {"session_key": 1}) is None


def test_cache_keys_do_not_depend_on_parameter_order() -> None:
    assert ResponseCache.key("laps", {"a": 1, "b": 2}) == ResponseCache.key("laps", {"b": 2, "a": 1})
    assert ResponseCache.key("laps", {"a": 1}) != ResponseCache.key("stints", {"a": 1})


def test_a_failed_cache_write_leaves_no_partial_file(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path)

    with pytest.raises(TypeError):
        cache.set("laps", {"session_key": 1}, [{"not serialisable": object()}])

    assert list(tmp_path.rglob("*")) == [next(tmp_path.iterdir())]  # only the empty folder


async def test_from_settings_uses_the_openf1_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENF1_BASE_URL", BASE)
    monkeypatch.setenv("OPENF1_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("OPENF1_CACHE_DIR", "")

    client = OpenF1Client.from_settings(Settings(_env_file=None))

    assert client._base_url == BASE
    assert client._max_attempts == 2
    assert client._cache is None
    await client.aclose()


async def test_a_shared_http_client_is_not_closed() -> None:
    async with httpx.AsyncClient() as http:
        async with OpenF1Client(http=http):
            pass
        assert not http.is_closed


def test_max_attempts_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        OpenF1Client(max_attempts=0)


@respx.mock
async def test_single_meeting_and_session_lookups(client: OpenF1Client) -> None:
    respx.get(f"{BASE}/meetings", params={"meeting_key": "1296"}).mock(
        return_value=httpx.Response(200, json=[m for m in fixture("meetings") if m["meeting_key"] == 1296])
    )
    respx.get(f"{BASE}/meetings", params={"meeting_key": "1"}).mock(return_value=httpx.Response(404))
    race = [s for s in fixture("sessions") if s["session_key"] == RACE]
    respx.get(f"{BASE}/sessions", params={"session_key": str(RACE)}).mock(
        return_value=httpx.Response(200, json=race)
    )
    respx.get(f"{BASE}/sessions", params={"session_key": "1"}).mock(return_value=httpx.Response(404))
    laps = respx.get(f"{BASE}/laps").mock(return_value=httpx.Response(200, json=fixture("laps")))

    meeting = await client.meeting(1296)
    session = await client.session(RACE)

    assert meeting is not None
    assert meeting.meeting_name == "Singapore Grand Prix"
    assert await client.meeting(1) is None
    assert session is not None
    assert client.is_finished(session)
    assert await client.session(1) is None
    await client.laps(RACE)
    await client.laps(RACE)
    assert laps.call_count == 1  # a finished session found by key is cached too


@respx.mock
async def test_weekend_metadata_is_fetched_once_per_client(client: OpenF1Client) -> None:
    meetings = respx.get(f"{BASE}/meetings", params={"meeting_key": "1296"}).mock(
        return_value=httpx.Response(200, json=[m for m in fixture("meetings") if m["meeting_key"] == 1296])
    )
    sessions = respx.get(f"{BASE}/sessions", params={"meeting_key": "1296"}).mock(
        return_value=httpx.Response(200, json=fixture("sessions"))
    )

    for _ in range(3):
        await client.meeting(1296)
        await client.sessions(1296)

    assert (meetings.call_count, sessions.call_count) == (1, 1)


@respx.mock
async def test_a_weekend_still_running_is_fetched_again(tmp_path: Path) -> None:
    sessions = respx.get(f"{BASE}/sessions").mock(return_value=httpx.Response(200, json=fixture("sessions")))
    during_the_race = FixedClock(datetime(2026, 10, 11, 13, 0, tzinfo=UTC))

    async with OpenF1Client(base_url=BASE, clock=during_the_race, sleep=no_sleep) as client:
        await client.sessions(1296)
        await client.sessions(1296)

    assert sessions.call_count == 2

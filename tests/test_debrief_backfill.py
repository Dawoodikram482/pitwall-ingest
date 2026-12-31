"""PW-30: asking for past races' debriefs one at a time, and publishing the approved ones."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from pitwall_ingest import cli
from pitwall_ingest.domain.debrief import RaceRef
from pitwall_ingest.domain.schedule import CalendarEntry, ScheduledLoad
from pitwall_ingest.services.debrief_export import export, published, slug
from pitwall_ingest.services.debrief_requests import DebriefRequester, finished_races
from tests.fakes import MemoryDebriefStore, MemoryScheduleStore

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
SEASON = [
    (11388, "Singapore Grand Prix", datetime(2026, 10, 4, 12, tzinfo=UTC)),
    (11396, "United States Grand Prix", datetime(2026, 10, 25, 19, tzinfo=UTC)),
    (11404, "Mexico City Grand Prix", datetime(2026, 11, 1, 20, tzinfo=UTC)),
    (11412, "São Paulo Grand Prix", datetime(2026, 11, 8, 17, tzinfo=UTC)),
    (11436, "Abu Dhabi Grand Prix", datetime(2026, 12, 6, 13, tzinfo=UTC)),
    (11500, "Future Grand Prix", datetime(2027, 3, 1, 12, tzinfo=UTC)),
]
AGENT_TEXT = (
    "# {title}: race debrief\n\n_Draft written by Pit Wall on 2026-12-31 from race session {key}. "
    "Every number was checked against the race data, except where a section says otherwise._"
    "\n\n## Result\n\nVER won.\n"
)


def schedule() -> MemoryScheduleStore:
    store = MemoryScheduleStore()
    loads = [
        ScheduledLoad(
            CalendarEntry(key, 1000 + i, name, "Race", "Race", start, start + timedelta(hours=2), start.year),
            "done",
        )
        for i, (key, name, start) in enumerate(SEASON)
    ]
    qualifying = ScheduledLoad(
        CalendarEntry(
            11395, 1001, "United States Grand Prix", "Qualifying", "Qualifying", SEASON[1][2], None, 2026
        ),
        "done",
    )
    store.save([*loads, qualifying])
    return store


class FakeN8n:
    """Does what the debrief workflow does: claim, then store a draft or record a failure."""

    def __init__(self, store: MemoryDebriefStore, fail: dict[int, str] | None = None) -> None:
        self.store = store
        self.fail = fail or {}
        self.sent: list[dict[str, Any]] = []

    async def __call__(self, body: dict[str, Any]) -> None:
        self.sent.append(body)
        race = RaceRef(body["session_key"], None, body["meeting_name"], body["year"])
        _, go = self.store.claim(race, NOW, force=body["force"])
        if not go:
            return
        if race.session_key in self.fail:
            self.store.fail(race.session_key, self.fail[race.session_key], NOW)
            return
        text = AGENT_TEXT.format(title=race.title, key=race.session_key)
        self.store.save(race.session_key, title=race.title, markdown=text, grounded=True, details={}, now=NOW)


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += seconds


def requester(store: MemoryDebriefStore, send: Any, clock: Clock, timeout: float = 900.0) -> DebriefRequester:
    return DebriefRequester(
        store, send, sleep=clock.sleep, clock=clock, poll_seconds=10, timeout_seconds=timeout
    )


def test_finished_races_from_a_name_to_the_end_of_the_season() -> None:
    races = finished_races(schedule(), 2026, NOW, first="united states")
    assert [r.meeting_name for r in races] == [
        "United States Grand Prix",
        "Mexico City Grand Prix",
        "São Paulo Grand Prix",
        "Abu Dhabi Grand Prix",
    ], "races only (no qualifying), finished only, in date order"
    assert [r.session_key for r in finished_races(schedule(), 2026, NOW, first="Mexico", last="São")] == [
        11404,
        11412,
    ]
    with pytest.raises(LookupError, match=r"no 2026 race matches 'Monaco'.*Singapore Grand Prix"):
        finished_races(schedule(), 2026, NOW, first="Monaco")


async def test_each_race_is_requested_in_turn_and_waited_for() -> None:
    store = MemoryDebriefStore()
    n8n, clock = FakeN8n(store), Clock()
    races = finished_races(schedule(), 2026, NOW, first="Mexico")

    done = await requester(store, n8n, clock).run(races)

    assert [(d.race.session_key, d.result) for d in done] == [
        (11404, "written"),
        (11412, "written"),
        (11436, "written"),
    ]
    assert n8n.sent[0] == {
        "session_key": 11404,
        "meeting_name": "Mexico City Grand Prix",
        "year": 2026,
        "force": False,
    }
    assert done[0].detail == "every number checked"
    assert clock.t == 30, "one poll per race: the store said written at once"


async def test_written_races_are_skipped_unless_forced() -> None:
    store = MemoryDebriefStore()
    n8n, clock = FakeN8n(store), Clock()
    races = finished_races(schedule(), 2026, NOW, first="Abu Dhabi")
    await requester(store, n8n, clock).run(races)
    store.approve(11436, "dawood", NOW)

    again = await requester(store, n8n, clock).run(races)
    assert (again[0].result, again[0].detail) == ("skipped", "already approved")
    assert len(n8n.sent) == 1

    forced = await requester(store, n8n, clock).run(races, force=True)
    assert forced[0].result == "written"
    assert store.get(11436).attempts == 2  # type: ignore[union-attr]


async def test_a_rate_limited_failure_stops_the_rest_and_other_failures_do_not() -> None:
    store = MemoryDebriefStore()
    races = finished_races(schedule(), 2026, NOW, first="United States")
    n8n = FakeN8n(
        store, fail={11396: "agent: timed out", 11412: "every LLM provider is rate limited (HTTP 429)"}
    )

    done = await requester(store, n8n, Clock()).run(races)

    assert [(d.race.session_key, d.result) for d in done] == [
        (11396, "failed"),
        (11404, "written"),
        (11412, "failed"),
        (11436, "not sent"),
    ]
    assert done[-1].detail == "the models are rate limited; run it again later"


async def test_a_debrief_never_written_times_out() -> None:
    store = MemoryDebriefStore()

    async def lost(_: dict[str, Any]) -> None:  # n8n accepted it, nothing ever arrived
        return

    done = await requester(store, lost, Clock(), timeout=60).run(
        finished_races(schedule(), 2026, NOW, first="Abu")
    )
    assert (done[0].result, done[0].detail) == ("timed out", "not written after 1 min; see n8n's executions")


# --- export ---------------------------------------------------------------------------------------


def approved_store() -> MemoryDebriefStore:
    store = MemoryDebriefStore()
    for key, name, _ in SEASON[1:5]:
        race = RaceRef(key, None, name, 2026)
        store.claim(race, NOW)
        text = AGENT_TEXT.format(title=race.title, key=key)
        store.save(key, title=race.title, markdown=text, grounded=key != 11404, details={}, now=NOW)
    store.edit(11412, AGENT_TEXT.format(title="2026 São Paulo Grand Prix", key=11412) + "\nA note.\n", NOW)
    for key in (11396, 11404, 11412):
        store.approve(key, "dawood", NOW)
    return store


def test_export_publishes_approved_debriefs_with_their_review(tmp_path: Path) -> None:
    store = approved_store()
    races = [load.entry for load in schedule().season(2026)]

    written = export(store.season(2026), races, tmp_path)

    assert [p.path.name for p in written] == [
        "2026-10-25-united-states-grand-prix.md",
        "2026-11-01-mexico-city-grand-prix.md",
        "2026-11-08-sao-paulo-grand-prix.md",
    ]
    us = (tmp_path / "2026-10-25-united-states-grand-prix.md").read_text(encoding="utf-8")
    assert "_Draft" not in us
    assert "reviewed and approved by dawood on 2026-12-31" in us
    sao = (tmp_path / "2026-11-08-sao-paulo-grand-prix.md").read_text(encoding="utf-8")
    assert "A person edited it before approving" in sao
    index = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert (
        "| [Mexico City Grand Prix](2026-11-01-mexico-city-grand-prix.md) | approved | some flagged | no |"
        in index
    )
    assert "| [São Paulo Grand Prix](2026-11-08-sao-paulo-grand-prix.md) | approved | yes | yes |" in index
    assert "Not published yet: Abu Dhabi Grand Prix (draft)." in index


def test_drafts_can_be_exported_to_preview_and_keep_their_draft_line(tmp_path: Path) -> None:
    written = export(approved_store().season(2026), [], tmp_path, statuses=("approved", "draft"))
    assert len(written) == 4
    abu = (tmp_path / "abu-dhabi-grand-prix.md").read_text(encoding="utf-8")
    assert abu.startswith("# 2026 Abu Dhabi Grand Prix")
    assert "_Draft written by Pit Wall" in abu


def test_slug_and_text_without_a_draft_line() -> None:
    assert slug("São Paulo Grand Prix") == "sao-paulo-grand-prix"
    store = approved_store()
    plain = store.edit(11436, "# Custom\n\nNo draft line.", NOW)
    assert published(plain) == "# Custom\n\nNo draft line.\n"


# --- the commands -----------------------------------------------------------------------------------


def test_request_and_export_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, sched = MemoryDebriefStore(), schedule()
    n8n = FakeN8n(store)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"message": "Workflow was started"})

    @contextmanager
    def debriefs() -> Iterator[MemoryDebriefStore]:
        yield store

    @contextmanager
    def schedules() -> Iterator[MemoryScheduleStore]:
        yield sched

    real_client = httpx.AsyncClient

    class Client(real_client):  # type: ignore[misc, valid-type]
        """The real client on a mock transport; each request also runs the fake workflow."""

        def __init__(self, **kwargs: Any) -> None:
            super().__init__(transport=httpx.MockTransport(handler), **kwargs)

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            await n8n(kwargs["json"])
            response: httpx.Response = await super().post(url, **kwargs)
            return response

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(asyncio, "sleep", Clock().sleep)
    monkeypatch.setenv("DEBRIEF_WEBHOOK_URL", "http://n8n.test/webhook/pitwall-debrief")

    def main(*argv: str) -> int:
        return cli.main(list(argv), debriefs_factory=debriefs, schedule_store_factory=schedules)

    assert main("debrief", "request", "--year", "2026", "--from", "Mexico", "--to", "São Paulo") == 0
    out = capsys.readouterr().out
    assert "11404  2026 Mexico City Grand Prix       WRITTEN    every number checked" in out
    assert "2 of 2 done" in out
    assert seen == ["http://n8n.test/webhook/pitwall-debrief"] * 2

    assert main("debrief", "request", "--year", "2026", "--from", "Monaco") == 1
    assert "no 2026 race matches 'Monaco'" in capsys.readouterr().err

    store.approve(11404, "dawood", NOW)
    assert main("debrief", "export", "--year", "2026", "--out", str(tmp_path)) == 0
    assert (tmp_path / "2026-11-01-mexico-city-grand-prix.md").exists()
    assert "1 debrief(s)" in capsys.readouterr().out

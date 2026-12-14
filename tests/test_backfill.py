"""Backfill planning, resuming and reporting, with fakes."""

from datetime import UTC, datetime
from typing import Any

import pytest

from pitwall_ingest.services.backfill import Backfiller, is_finished
from tests.fakes import MEETING_KEY, RACE_KEY, FixtureSource, MemoryStore

AFTER_SEASON = datetime(2026, 12, 1, tzinfo=UTC)
DURING_RACE = datetime(2026, 10, 11, 12, 30, tzinfo=UTC)


class Ticks:
    """A clock that moves 10 s every time it is read."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 10.0
        return self.now


def backfiller(store: MemoryStore, now: datetime = AFTER_SEASON, **overrides: Any) -> Backfiller:
    return Backfiller(FixtureSource(**overrides), store, now=lambda: now, clock=Ticks())


async def test_plan_lists_every_finished_session_in_date_order() -> None:
    plan = await backfiller(MemoryStore()).plan(2026, 2026)

    assert [s.session_name for s in plan.to_load] == [
        "Practice 1",
        "Sprint Qualifying",
        "Sprint",
        "Qualifying",
        "Race",
    ]
    assert (plan.already_loaded, plan.not_finished) == (0, 0)


async def test_plan_can_be_limited_to_some_session_names() -> None:
    plan = await backfiller(MemoryStore()).plan(2026, 2026, session_names=["race", "Sprint"])

    assert [s.session_name for s in plan.to_load] == ["Sprint", "Race"]


async def test_sessions_that_have_not_finished_are_left_for_later() -> None:
    plan = await backfiller(MemoryStore(), now=DURING_RACE).plan(2026, 2026)

    assert "Race" not in [s.session_name for s in plan.to_load]
    assert plan.not_finished == 1


async def test_seasons_without_meetings_and_cancelled_or_future_meetings_are_skipped() -> None:
    future = {
        "meeting_key": 2,
        "year": 2026,
        "meeting_name": "Later GP",
        "date_start": "2027-03-01T00:00:00Z",
    }
    cancelled = {
        "meeting_key": 3,
        "year": 2026,
        "meeting_name": "Cancelled GP",
        "date_start": "2026-04-01T00:00:00Z",
        "is_cancelled": True,
    }
    singapore = (await FixtureSource().meetings(2026))[0].model_dump(mode="json")
    source_overrides = {"meeting": [singapore, future, cancelled]}

    plan = await backfiller(MemoryStore(), overrides=source_overrides).plan(2025, 2026)

    assert len(plan.to_load) == 5  # only Singapore's sessions; 2025 has no meetings here


async def test_a_second_run_skips_what_is_already_loaded_and_retries_failures() -> None:
    store = MemoryStore()
    store.load_status = {RACE_KEY: "loaded", 11384: "partial", 11378: "failed"}

    plan = await backfiller(store).plan(2026, 2026)

    assert plan.already_loaded == 2
    assert [s.session_name for s in plan.to_load] == ["Practice 1", "Sprint Qualifying", "Sprint"]


async def test_reload_loads_everything_again() -> None:
    store = MemoryStore()
    store.load_status = {RACE_KEY: "loaded"}

    plan = await backfiller(store).plan(2026, 2026, reload=True)

    assert (len(plan.to_load), plan.already_loaded) == (5, 0)


async def test_run_loads_the_plan_and_reports_by_status() -> None:
    store = MemoryStore()

    report = await backfiller(store).run(2026, 2026)

    assert len(report.loads) == 5
    assert report.counts == {"ok": 1, "partial": 4}  # only the race has recorded rows
    assert report.failed == []
    assert report.seconds > 0
    assert set(store.load_status) == {s.session_key for s in report.plan.to_load}

    again = await backfiller(store).run(2026, 2026)
    assert (len(again.loads), again.plan.already_loaded) == (0, 5)


async def test_failures_are_reported_and_retried_next_time() -> None:
    store = MemoryStore()

    report = await backfiller(store, fail_on="laps").run(2026, 2026, session_names=["Race"])

    assert [load.error for load in report.failed] == ["RuntimeError: laps is down"]
    retry = await backfiller(store).run(2026, 2026, session_names=["Race"])
    assert [load.status for load in retry.loads] == ["ok"]


async def test_an_inverted_year_range_is_rejected() -> None:
    with pytest.raises(ValueError, match="--from 2026 is after --to 2023"):
        await backfiller(MemoryStore()).plan(2026, 2023)


def test_a_session_counts_as_finished_30_minutes_after_it_ends() -> None:
    from pitwall_ingest.domain.f1 import Session

    session = Session(
        session_key=1,
        meeting_key=MEETING_KEY,
        session_type="Race",
        session_name="Race",
        date_start=datetime(2026, 10, 11, 12, tzinfo=UTC),
        date_end=datetime(2026, 10, 11, 14, tzinfo=UTC),
    )

    assert not is_finished(session, datetime(2026, 10, 11, 14, 29, tzinfo=UTC))
    assert is_finished(session, datetime(2026, 10, 11, 14, 30, tzinfo=UTC))
    assert not is_finished(session.model_copy(update={"date_end": None}), AFTER_SEASON)

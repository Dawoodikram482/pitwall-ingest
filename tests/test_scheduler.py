"""The scheduler with the recorded Singapore weekend, in memory."""

from datetime import UTC, datetime, timedelta

import pytest

from pitwall_ingest.domain.f1 import Session
from pitwall_ingest.domain.schedule import Policy
from pitwall_ingest.services.schedule import Scheduler
from tests.fakes import RACE_KEY, FixtureSource, MemoryScheduleStore, MemoryStore

RACE_END = datetime(2026, 10, 11, 14, 0, tzinfo=UTC)
WEEKEND_OVER = RACE_END + timedelta(hours=6)


def make(
    source: FixtureSource | None = None, *, loads_per_tick: int = 10, locked: bool = False
) -> tuple[Scheduler, MemoryStore, MemoryScheduleStore]:
    sessions, schedule = MemoryStore(), MemoryScheduleStore(locked=locked)
    return (
        Scheduler(source or FixtureSource(), sessions, schedule, loads_per_tick=loads_per_tick),
        sessions,
        schedule,
    )


async def test_a_tick_loads_every_finished_session_and_asks_for_the_race_debrief() -> None:
    scheduler, sessions, schedule = make()

    report = await scheduler.tick(WEEKEND_OVER)

    assert report.calendar_sessions == 5
    assert [a.session_key for a in report.attempts] == [11379, 11383, 11384, RACE_KEY]
    assert (schedule.loads[11378].state, schedule.loads[11378].last_status) == ("skipped", "not_scheduled")
    race = report.attempts[-1]
    assert (race.status, race.outcome, race.attempt) == ("ok", "loaded", 1)
    assert [(d.session_key, d.meeting_name, d.year) for d in report.debriefs] == [
        (RACE_KEY, "Singapore Grand Prix", 2026)
    ]
    assert schedule.loads[RACE_KEY].state == "done"
    assert sessions.load_status[RACE_KEY] == "loaded"


async def test_a_session_is_not_loaded_before_its_delay() -> None:
    scheduler, _, schedule = make()

    report = await scheduler.tick(RACE_END + timedelta(hours=1))

    assert RACE_KEY not in [a.session_key for a in report.attempts]
    assert schedule.loads[RACE_KEY].next_attempt_at == RACE_END + timedelta(hours=2)
    assert report.waiting == 4
    # The other sessions were tried (partial) and retry 30 minutes later, before the race.
    assert report.next_attempt_at == RACE_END + timedelta(hours=1, minutes=30)


async def test_partial_sessions_are_retried_and_the_debrief_is_sent_once() -> None:
    scheduler, _, schedule = make()
    first = await scheduler.tick(WEEKEND_OVER)

    assert {a.outcome for a in first.attempts[:-1]} == {"retrying"}
    soon = await scheduler.tick(WEEKEND_OVER + timedelta(minutes=10))
    assert soon.attempts == []
    retry = await scheduler.tick(WEEKEND_OVER + timedelta(minutes=30))

    assert [a.attempt for a in retry.attempts] == [2, 2, 2]
    assert retry.debriefs == []
    assert schedule.loads[11384].next_attempt_at == WEEKEND_OVER + timedelta(minutes=30) + timedelta(hours=1)


async def test_a_session_that_keeps_failing_is_given_up_with_one_alert() -> None:
    policy = Policy(retry_delays=(timedelta(minutes=30),))
    sessions, schedule = MemoryStore(), MemoryScheduleStore()
    scheduler = Scheduler(FixtureSource(fail_on="laps"), sessions, schedule, policy=policy, loads_per_tick=10)

    first = await scheduler.tick(WEEKEND_OVER)
    second = await scheduler.tick(WEEKEND_OVER + timedelta(minutes=30))
    third = await scheduler.tick(WEEKEND_OVER + timedelta(hours=5))

    assert first.alerts == []
    assert {a.session_key for a in second.alerts} == {11379, 11383, 11384, RACE_KEY}
    assert all(a.status == "failed" and a.error for a in second.alerts)
    assert third.attempts == []
    assert schedule.loads[RACE_KEY].state == "gave_up"
    assert sessions.load_status[RACE_KEY] == "partial"
    assert second.debriefs == []


async def test_sessions_loaded_before_are_not_loaded_again() -> None:
    scheduler, sessions, schedule = make()
    sessions.load_status[RACE_KEY] = "loaded"

    report = await scheduler.tick(WEEKEND_OVER)

    assert RACE_KEY not in [a.session_key for a in report.attempts]
    assert schedule.loads[RACE_KEY].state == "done"
    assert report.debriefs == []


async def test_loads_per_tick_caps_the_work_and_the_rest_waits() -> None:
    scheduler, _, _ = make(loads_per_tick=2)

    first = await scheduler.tick(WEEKEND_OVER)
    second = await scheduler.tick(WEEKEND_OVER + timedelta(minutes=1))

    assert [a.session_key for a in first.attempts] == [11379, 11383]
    assert [a.session_key for a in second.attempts] == [11384, RACE_KEY]


async def test_a_tick_does_nothing_while_another_one_runs() -> None:
    scheduler, _, schedule = make(locked=True)

    report = await scheduler.tick(WEEKEND_OVER)

    assert report.busy
    assert report.attempts == []
    assert schedule.loads == {}


async def test_the_stored_schedule_is_used_when_the_calendar_is_down() -> None:
    scheduler, sessions, schedule = make()
    await scheduler.tick(RACE_END - timedelta(days=3))
    down = Scheduler(FixtureSource(fail_on="sessions"), sessions, schedule, loads_per_tick=10)

    report = await down.tick(WEEKEND_OVER)

    assert report.calendar_error is not None
    assert "sessions is down" in report.calendar_error
    assert RACE_KEY in schedule.loads


async def test_cancelled_sessions_stop_waiting() -> None:
    scheduler, sessions, schedule = make()
    await scheduler.tick(RACE_END - timedelta(days=3))
    rows = FixtureSource()._rows("sessions", Session)
    cancelled = [r.model_dump(mode="json") | {"is_cancelled": r.session_key == RACE_KEY} for r in rows]
    again = Scheduler(FixtureSource(overrides={"sessions": cancelled}), sessions, schedule, loads_per_tick=10)

    report = await again.tick(WEEKEND_OVER)

    assert RACE_KEY not in [a.session_key for a in report.attempts]
    assert (schedule.loads[RACE_KEY].state, schedule.loads[RACE_KEY].last_status) == ("skipped", "cancelled")


async def test_a_moved_session_moves_its_attempt() -> None:
    scheduler, sessions, schedule = make()
    await scheduler.tick(RACE_END - timedelta(days=3))
    rows = FixtureSource()._rows("sessions", Session)
    later = RACE_END + timedelta(hours=3)
    moved = [
        r.model_dump(mode="json") | ({"date_end": later.isoformat()} if r.session_key == RACE_KEY else {})
        for r in rows
    ]

    await Scheduler(FixtureSource(overrides={"sessions": moved}), sessions, schedule).sync([2026], RACE_END)

    assert schedule.loads[RACE_KEY].next_attempt_at == later + timedelta(hours=2)


async def test_season_and_reset() -> None:
    scheduler, _, schedule = make(FixtureSource(fail_on="laps"))
    await scheduler.tick(WEEKEND_OVER)

    assert [load.session_key for load in scheduler.season(2026)][-1] == RACE_KEY
    assert scheduler.season(2025) == []
    again = scheduler.reset(RACE_KEY, WEEKEND_OVER)
    assert (again.state, again.attempts, again.next_attempt_at) == ("waiting", 0, WEEKEND_OVER)
    with pytest.raises(LookupError, match="not in the schedule"):
        scheduler.reset(1, WEEKEND_OVER)
    assert schedule.loads[RACE_KEY].attempts == 0


async def test_a_tick_in_early_january_also_refreshes_last_season() -> None:
    scheduler, _, _ = make()

    report = await scheduler.tick(datetime(2027, 1, 1, 6, 0, tzinfo=UTC))

    assert report.calendar_sessions == 5


async def test_a_first_tick_long_after_the_weekend_skips_it_as_history() -> None:
    scheduler, _, schedule = make()

    report = await scheduler.tick(RACE_END + timedelta(days=20))

    assert report.attempts == []
    assert report.debriefs == []
    assert {load.last_status for load in schedule.loads.values()} == {"missed", "not_scheduled"}
    assert report.waiting == 0


async def test_a_weekend_seen_in_advance_is_loaded_even_after_a_long_sleep() -> None:
    scheduler, _, schedule = make()
    await scheduler.tick(RACE_END - timedelta(days=3))

    report = await scheduler.tick(RACE_END + timedelta(days=20))

    assert RACE_KEY in [a.session_key for a in report.attempts]
    assert schedule.loads[RACE_KEY].state == "done"


async def test_practice_can_be_added_to_the_schedule() -> None:
    sessions, schedule = MemoryStore(), MemoryScheduleStore()
    with_practice = Policy(sessions=frozenset({"Practice 1", "Race"}))
    scheduler = Scheduler(FixtureSource(), sessions, schedule, policy=with_practice, loads_per_tick=10)

    report = await scheduler.tick(WEEKEND_OVER)

    assert [a.session_key for a in report.attempts] == [11378, RACE_KEY]
    assert schedule.loads[11384].last_status == "not_scheduled"

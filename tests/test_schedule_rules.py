"""The scheduling rules, case by case (no clock, no database)."""

from datetime import UTC, datetime, timedelta

import pytest

from pitwall_ingest.domain import schedule as rules
from pitwall_ingest.domain.schedule import CalendarEntry, Policy, ScheduledLoad

END = datetime(2026, 11, 1, 21, 0, tzinfo=UTC)
POLICY = Policy()


def entry(name: str = "Race", end: datetime | None = END) -> CalendarEntry:
    return CalendarEntry(
        session_key=11000,
        meeting_key=1300,
        meeting_name="Mexico City Grand Prix",
        session_name=name,
        session_type="Race",
        date_start=END - timedelta(hours=2),
        date_end=end,
        year=2026,
    )


def waiting(attempts: int = 0) -> ScheduledLoad:
    return ScheduledLoad(
        entry=entry(), state="waiting", attempts=attempts, next_attempt_at=END + POLICY.first_delay
    )


def test_the_default_policy_retries_for_several_hours() -> None:
    assert POLICY.max_attempts == 5
    assert sum(POLICY.retry_delays, timedelta()) == timedelta(hours=7, minutes=30)


def test_a_new_session_is_first_tried_two_hours_after_it_ends() -> None:
    load = rules.plan(entry(), POLICY, already_loaded=False)

    assert (load.state, load.attempts) == ("waiting", 0)
    assert load.next_attempt_at == END + timedelta(hours=2)
    assert not rules.is_due(load, END + timedelta(hours=1, minutes=59))
    assert rules.is_due(load, END + timedelta(hours=2))


def test_a_session_already_loaded_is_done() -> None:
    load = rules.plan(entry(), POLICY, already_loaded=True)

    assert (load.state, load.next_attempt_at, load.last_status) == ("done", None, "ok")
    assert not rules.is_due(load, END + timedelta(days=1))


def test_a_session_without_an_end_time_waits_for_one() -> None:
    load = rules.plan(entry(end=None), POLICY, already_loaded=False)

    assert load.next_attempt_at is None
    assert not rules.is_due(load, END + timedelta(days=30))
    moved = rules.refresh(load, entry(), POLICY)
    assert moved.next_attempt_at == END + POLICY.first_delay


def test_a_moved_session_moves_its_first_attempt_but_not_a_retry() -> None:
    later = entry(end=END + timedelta(hours=3))

    assert rules.refresh(waiting(), later, POLICY).next_attempt_at == later.date_end + POLICY.first_delay  # type: ignore[operator]
    retried = rules.refresh(waiting(attempts=1), later, POLICY)
    assert retried.next_attempt_at == waiting().next_attempt_at
    assert retried.entry == later


def test_ok_is_done_and_counts_the_attempt() -> None:
    decision = rules.after_attempt(waiting(), run_id=7, status="ok", now=END, policy=POLICY)

    assert decision.outcome == "loaded"
    assert (decision.load.state, decision.load.attempts, decision.load.last_run_id) == ("done", 1, 7)
    assert decision.load.next_attempt_at is None


@pytest.mark.parametrize("status", ["failed", "partial"])
def test_failed_and_partial_are_retried_with_growing_waits(status: str) -> None:
    load = waiting()
    now = END + POLICY.first_delay
    waits = []
    for _ in range(POLICY.max_attempts - 1):
        decision = rules.after_attempt(load, run_id=1, status=status, now=now, policy=POLICY)
        assert decision.outcome == "retrying"
        assert decision.load.next_attempt_at is not None
        waits.append(decision.load.next_attempt_at - now)
        load = decision.load
        now = decision.load.next_attempt_at

    assert waits == list(POLICY.retry_delays)
    assert load.attempts == POLICY.max_attempts - 1


def test_after_the_last_retry_a_failure_is_given_up() -> None:
    decision = rules.after_attempt(waiting(attempts=4), run_id=9, status="failed", now=END, policy=POLICY)

    assert decision.outcome == "gave_up"
    assert (decision.load.state, decision.load.attempts, decision.load.next_attempt_at) == (
        "gave_up",
        5,
        None,
    )


def test_after_the_last_retry_partial_data_is_kept() -> None:
    decision = rules.after_attempt(waiting(attempts=4), run_id=9, status="partial", now=END, policy=POLICY)

    assert decision.outcome == "loaded"
    assert (decision.load.state, decision.load.last_status) == ("done", "partial")


def test_only_races_get_a_debrief() -> None:
    assert ScheduledLoad(entry=entry("Race"), state="done").gets_debrief
    assert not ScheduledLoad(entry=entry("Sprint"), state="done").gets_debrief
    assert not ScheduledLoad(entry=entry("Qualifying"), state="done").gets_debrief


def test_reset_makes_a_session_due_now_from_scratch() -> None:
    given_up = ScheduledLoad(entry=entry(), state="gave_up", attempts=5, last_status="failed")

    again = rules.reset(given_up, END)

    assert (again.state, again.attempts, again.next_attempt_at) == ("waiting", 0, END)
    assert rules.is_due(again, END)

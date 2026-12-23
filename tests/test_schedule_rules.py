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
    load = rules.plan(entry(), POLICY, now=END, already_loaded=False)

    assert (load.state, load.attempts) == ("waiting", 0)
    assert load.next_attempt_at == END + timedelta(hours=2)
    assert not rules.is_due(load, END + timedelta(hours=1, minutes=59))
    assert rules.is_due(load, END + timedelta(hours=2))


def test_a_session_already_loaded_is_done() -> None:
    load = rules.plan(entry(), POLICY, now=END, already_loaded=True)

    assert (load.state, load.next_attempt_at, load.last_status) == ("done", None, "ok")
    assert not rules.is_due(load, END + timedelta(days=1))


def test_a_session_without_an_end_time_waits_for_one() -> None:
    load = rules.plan(entry(end=None), POLICY, now=END, already_loaded=False)

    assert load.next_attempt_at is None
    assert not rules.is_due(load, END + timedelta(days=30))
    moved = rules.refresh(load, entry(), POLICY, now=END)
    assert moved.next_attempt_at == END + POLICY.first_delay


def test_a_moved_session_moves_its_first_attempt_but_not_a_retry() -> None:
    new_end = END + timedelta(hours=3)
    later = entry(end=new_end)

    assert rules.refresh(waiting(), later, POLICY, now=END).next_attempt_at == new_end + POLICY.first_delay
    retried = rules.refresh(waiting(attempts=1), later, POLICY, now=END)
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


def test_history_is_skipped_as_missed_when_first_seen() -> None:
    three_days = END + POLICY.catch_up

    assert rules.plan(entry(), POLICY, now=three_days, already_loaded=False).state == "waiting"
    old = rules.plan(entry(), POLICY, now=three_days + timedelta(seconds=1), already_loaded=False)
    assert (old.state, old.last_status, old.next_attempt_at) == ("skipped", "missed", None)
    assert not rules.is_due(old, three_days + timedelta(days=1))


def test_a_known_session_is_never_missed_however_late_the_tick() -> None:
    a_week_later = END + timedelta(days=7)

    late = rules.refresh(waiting(), entry(), POLICY, now=a_week_later)

    assert late.state == "waiting"
    assert rules.is_due(late, a_week_later)


@pytest.mark.parametrize("name", ["Practice 1", "Practice 3", "Day 2"])
def test_practice_and_testing_are_not_scheduled_by_default(name: str) -> None:
    load = rules.plan(entry(name), POLICY, now=END, already_loaded=False)

    assert (load.state, load.last_status) == ("skipped", "not_scheduled")


def test_the_session_list_can_change_both_ways() -> None:
    practice = entry("Practice 1")
    with_practice = Policy(sessions=frozenset({"Race", "Practice 1"}))
    skipped = rules.plan(practice, POLICY, now=END, already_loaded=False)

    planned = rules.refresh(skipped, practice, with_practice, now=END)
    dropped = rules.refresh(planned, practice, POLICY, now=END)

    assert (planned.state, planned.next_attempt_at) == ("waiting", END + POLICY.first_delay)
    assert (dropped.state, dropped.last_status) == ("skipped", "not_scheduled")
    old = rules.refresh(skipped, practice, with_practice, now=END + timedelta(days=10))
    assert (old.state, old.last_status) == ("skipped", "missed")


def test_other_states_are_kept_by_refresh() -> None:
    for kept in (
        ScheduledLoad(entry=entry(), state="done", last_status="ok"),
        ScheduledLoad(entry=entry(), state="gave_up", attempts=5),
        ScheduledLoad(entry=entry(), state="skipped", last_status="missed"),
        ScheduledLoad(entry=entry(), state="skipped", last_status="cancelled"),
    ):
        assert rules.refresh(kept, entry(), POLICY, now=END).state == kept.state


def test_reset_overrides_a_skip() -> None:
    missed = rules.skipped(entry(), "missed")

    again = rules.reset(missed, END)

    assert (again.state, again.next_attempt_at) == ("waiting", END)

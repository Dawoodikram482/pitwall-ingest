"""The post-session load schedule: when to load a session, and what to do after an attempt.

Pure rules, no I/O, so every case is tested without a clock or a database:

- A session is first loaded ``first_delay`` after it ends (OpenF1 serves it as free,
  historical data 30 minutes after the end; a couple of hours more lets late data settle).
- An attempt that ``failed``, or loaded ``partial`` data (quality warnings, often because
  data was still arriving), is retried after the next delay in ``retry_delays``.
- Once every retry is used, a failed session is given up (an alert goes out and the
  session is marked partial); a partial one keeps what it loaded.

Retries count attempts, not wall-clock time: a laptop that was asleep for a night makes
its attempts when it wakes up instead of giving up on sessions it never tried.

The schedule is for sessions as they happen, not for history. A session that had already
ended more than ``catch_up`` ago (3 days) when the scheduler first saw it is skipped as
``missed``: loading past seasons is the backfill's job (PW-10), done on purpose, not
something a timer should start. A session the scheduler knew about before it ended is
never missed, however late the next tick comes. Session
types not in the policy (practice, by default) are skipped as ``not_scheduled``. A reset
plans any session again, skipped or not.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

State = Literal["waiting", "done", "gave_up", "skipped"]
"""waiting: an attempt is planned at ``next_attempt_at``; done: loaded; gave_up: retries used
up; skipped: not loaded on purpose, the reason in ``last_status`` (missed, not_scheduled,
cancelled)."""

Skip = Literal["missed", "not_scheduled", "cancelled"]
"""Why a session is skipped: too old when first seen, a type not scheduled, cancelled."""

DEFAULT_SESSIONS = frozenset({"Race", "Qualifying", "Sprint", "Sprint Qualifying"})
"""Session names loaded automatically by default: everything but practice and testing."""

Outcome = Literal["loaded", "retrying", "gave_up"]
"""What one attempt led to, as reported to the workflow."""

DEBRIEF_SESSIONS = frozenset({"Race"})
"""Sessions that get a post-race debrief once they are loaded (PW-19)."""


@dataclass(frozen=True)
class Policy:
    """When to try, and how often to retry."""

    first_delay: timedelta = timedelta(hours=2)
    retry_delays: tuple[timedelta, ...] = (
        timedelta(minutes=30),
        timedelta(hours=1),
        timedelta(hours=2),
        timedelta(hours=4),
    )
    sessions: frozenset[str] = DEFAULT_SESSIONS
    """Session names (as OpenF1 names them) that are loaded automatically."""
    catch_up: timedelta = timedelta(days=3)
    """A session first seen longer than this after it ended is history: skipped as missed."""

    @property
    def max_attempts(self) -> int:
        """The first attempt plus one per retry delay."""
        return 1 + len(self.retry_delays)

    def covers(self, entry: "CalendarEntry") -> bool:
        """True if this kind of session is loaded automatically."""
        return entry.session_name in self.sessions


@dataclass(frozen=True)
class CalendarEntry:
    """One session of the race calendar."""

    session_key: int
    meeting_key: int
    meeting_name: str
    session_name: str
    session_type: str
    date_start: datetime
    date_end: datetime | None
    year: int


@dataclass(frozen=True)
class ScheduledLoad:
    """A calendar session and where it stands in the schedule."""

    entry: CalendarEntry
    state: State
    attempts: int = 0
    next_attempt_at: datetime | None = None
    last_run_id: int | None = None
    last_status: str | None = None

    @property
    def session_key(self) -> int:
        """The OpenF1 session key."""
        return self.entry.session_key

    @property
    def gets_debrief(self) -> bool:
        """True for sessions that get a post-race debrief."""
        return self.entry.session_name in DEBRIEF_SESSIONS


@dataclass(frozen=True)
class Decision:
    """The schedule's state after an attempt, and what to tell the workflow."""

    load: ScheduledLoad
    outcome: Outcome


def skipped(entry: CalendarEntry, reason: Skip) -> ScheduledLoad:
    """A session the schedule will not load, and why."""
    return ScheduledLoad(entry=entry, state="skipped", last_status=reason)


def plan(entry: CalendarEntry, policy: Policy, *, now: datetime, already_loaded: bool) -> ScheduledLoad:
    """The schedule of a session seen in the calendar for the first time.

    In order: loaded before (by hand or by a backfill) is done; a type not in the policy is
    skipped (not_scheduled); one that ended more than ``catch_up`` ago is skipped (missed);
    otherwise it waits for its first attempt, or for an end time if it has none.
    """
    if already_loaded:
        return ScheduledLoad(entry=entry, state="done", last_status="ok")
    if not policy.covers(entry):
        return skipped(entry, "not_scheduled")
    if entry.date_end is not None and now - entry.date_end > policy.catch_up:
        return skipped(entry, "missed")
    first = entry.date_end + policy.first_delay if entry.date_end else None
    return ScheduledLoad(entry=entry, state="waiting", next_attempt_at=first)


def refresh(load: ScheduledLoad, entry: CalendarEntry, policy: Policy, *, now: datetime) -> ScheduledLoad:
    """Apply calendar and policy changes to a session that has not been tried yet.

    A waiting session's first attempt moves with its end time, and it is skipped if its
    type is no longer scheduled. It is never skipped for being late: the scheduler knew
    about it in time, so it catches up. A session skipped as not_scheduled is planned again
    when its type is added to the policy. Every other state is kept.
    """
    updated = replace(load, entry=entry)
    if load.state == "waiting" and load.attempts == 0:
        if not policy.covers(entry):
            return skipped(entry, "not_scheduled")
        first = entry.date_end + policy.first_delay if entry.date_end else None
        return replace(updated, next_attempt_at=first)
    if load.state == "skipped" and load.last_status == "not_scheduled" and policy.covers(entry):
        return plan(entry, policy, now=now, already_loaded=False)
    return updated


def is_due(load: ScheduledLoad, now: datetime) -> bool:
    """True when the session is waiting and its attempt time has come."""
    return load.state == "waiting" and load.next_attempt_at is not None and load.next_attempt_at <= now


def after_attempt(
    load: ScheduledLoad, *, run_id: int, status: str, now: datetime, policy: Policy
) -> Decision:
    """The new schedule after an attempt ended with ``status`` (ok, partial or failed)."""
    attempts = load.attempts + 1
    tried = replace(load, attempts=attempts, last_run_id=run_id, last_status=status)
    if status == "ok":
        return Decision(replace(tried, state="done", next_attempt_at=None), "loaded")
    if attempts < policy.max_attempts:
        retry_at = now + policy.retry_delays[attempts - 1]
        return Decision(replace(tried, state="waiting", next_attempt_at=retry_at), "retrying")
    if status == "partial":
        return Decision(replace(tried, state="done", next_attempt_at=None), "loaded")
    return Decision(replace(tried, state="gave_up", next_attempt_at=None), "gave_up")


def reset(load: ScheduledLoad, now: datetime) -> ScheduledLoad:
    """Schedule a session again from scratch, due now (a manual retry, or a demo)."""
    return replace(load, state="waiting", attempts=0, next_attempt_at=now)

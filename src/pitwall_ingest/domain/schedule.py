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
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

State = Literal["waiting", "done", "gave_up"]
"""waiting: an attempt is planned at ``next_attempt_at``; done: loaded; gave_up: retries used up."""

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

    @property
    def max_attempts(self) -> int:
        """The first attempt plus one per retry delay."""
        return 1 + len(self.retry_delays)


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


def plan(entry: CalendarEntry, policy: Policy, *, already_loaded: bool) -> ScheduledLoad:
    """The schedule of a session seen in the calendar for the first time.

    A session loaded before (by hand or by a backfill) is done; one without an end time yet
    waits until the calendar gives it one.
    """
    if already_loaded:
        return ScheduledLoad(entry=entry, state="done", last_status="ok")
    first = entry.date_end + policy.first_delay if entry.date_end else None
    return ScheduledLoad(entry=entry, state="waiting", next_attempt_at=first)


def refresh(load: ScheduledLoad, entry: CalendarEntry, policy: Policy) -> ScheduledLoad:
    """Apply calendar changes (a new end time, a renamed session) to a waiting session.

    The first attempt moves with the end time; a session already tried keeps its retry time.
    """
    updated = replace(load, entry=entry)
    if load.state == "waiting" and load.attempts == 0:
        first = entry.date_end + policy.first_delay if entry.date_end else None
        updated = replace(updated, next_attempt_at=first)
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

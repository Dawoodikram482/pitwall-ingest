"""The scheduler: load every session automatically after it ends (PW-9).

n8n calls :meth:`Scheduler.tick` every 15 minutes. A tick

1. refreshes the race calendar from the data source (two requests per season),
2. loads the sessions whose attempt time has come (a few per tick, oldest first),
3. records each outcome with the retry rules of :mod:`pitwall_ingest.domain.schedule`, and
4. reports what the workflow has to do next: alerts for sessions given up, debriefs for
   races that finished loading.

All state lives in the database, so n8n only needs a timer: a tick missed while the laptop
slept is made up by the next one, and two ticks never run at once (an advisory lock).
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from agent_core import get_logger

from pitwall_ingest.domain import schedule as rules
from pitwall_ingest.domain.f1 import Meeting, Session
from pitwall_ingest.domain.ports import F1DataSource, ScheduleStore, SessionStore
from pitwall_ingest.domain.schedule import CalendarEntry, Outcome, Policy, ScheduledLoad
from pitwall_ingest.services.loader import SessionLoader

log = get_logger(__name__)

# Seasons refreshed by a tick: this one, and last year's during the first days of January.
LOOKBACK = timedelta(days=2)


@dataclass
class Attempt:
    """One load attempt made by a tick."""

    session_key: int
    meeting_name: str
    session_name: str
    year: int
    attempt: int
    run_id: int
    status: str
    outcome: Outcome
    next_attempt_at: datetime | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class Debrief:
    """A race that finished loading: the workflow asks for its debrief (PW-19)."""

    session_key: int
    meeting_key: int
    meeting_name: str
    year: int


@dataclass
class TickReport:
    """What one tick did, and what the workflow does next."""

    now: datetime
    busy: bool = False
    calendar_sessions: int = 0
    calendar_error: str | None = None
    attempts: list[Attempt] = field(default_factory=list)
    debriefs: list[Debrief] = field(default_factory=list)
    waiting: int = 0
    next_attempt_at: datetime | None = None

    @property
    def alerts(self) -> list[Attempt]:
        """Sessions given up in this tick: each one is reported exactly once."""
        return [attempt for attempt in self.attempts if attempt.outcome == "gave_up"]


class Scheduler:
    """Keeps the calendar's sessions loaded."""

    def __init__(
        self,
        source: F1DataSource,
        sessions: SessionStore,
        schedule: ScheduleStore,
        *,
        policy: Policy | None = None,
        loads_per_tick: int = 3,
    ) -> None:
        """Load from ``source`` into ``sessions``, tracking attempts in ``schedule``."""
        self._source = source
        self._sessions = sessions
        self._schedule = schedule
        self._loader = SessionLoader(source, sessions)
        self.policy = policy or Policy()
        self._loads_per_tick = loads_per_tick

    async def sync(self, years: Sequence[int]) -> int:
        """Bring the schedule in line with the calendar of ``years``; return the sessions seen."""
        entries: list[CalendarEntry] = []
        cancelled: set[int] = set()
        for year in years:
            meetings = {m.meeting_key: m for m in await self._source.meetings(year)}
            for session in await self._source.season_sessions(year):
                meeting = meetings.get(session.meeting_key)
                if session.is_cancelled or (meeting is not None and meeting.is_cancelled):
                    cancelled.add(session.session_key)
                    continue
                entries.append(_entry(session, meeting, year))
        keys = [e.session_key for e in entries] + sorted(cancelled)
        known = self._schedule.get(keys)
        new_keys = [e.session_key for e in entries if e.session_key not in known]
        statuses = self._sessions.load_statuses(new_keys)
        changed: list[ScheduledLoad] = []
        for entry in entries:
            existing = known.get(entry.session_key)
            if existing is None:
                already = statuses.get(entry.session_key) == "loaded"
                changed.append(rules.plan(entry, self.policy, already_loaded=already))
            elif (updated := rules.refresh(existing, entry, self.policy)) != existing:
                changed.append(updated)
        for key in cancelled:
            if (existing := known.get(key)) is not None and existing.state == "waiting":
                changed.append(replace(existing, state="done", next_attempt_at=None, last_status="cancelled"))
        self._schedule.save(changed)
        log.info("calendar synced", years=list(years), sessions=len(entries), changed=len(changed))
        return len(entries)

    async def tick(self, now: datetime) -> TickReport:
        """Refresh the calendar, make the attempts that are due, and report."""
        report = TickReport(now=now)
        with self._schedule.exclusive() as acquired:
            if not acquired:
                log.info("scheduler tick skipped: another tick is running")
                report.busy = True
                return report
            years = sorted({now.year, (now - LOOKBACK).year})
            try:
                report.calendar_sessions = await self.sync(years)
            except Exception as exc:  # the stored schedule still works without a fresh calendar
                report.calendar_error = f"{type(exc).__name__}: {exc}"[:300]
                log.exception("calendar sync failed; using the stored schedule")
            for load in self._schedule.due(now, self._loads_per_tick):
                report.attempts.append(await self._attempt(load, now, report))
            waiting = [load for load in self._schedule.season(now.year) if load.state == "waiting"]
            report.waiting = len(waiting)
            upcoming = [load.next_attempt_at for load in waiting if load.next_attempt_at]
            report.next_attempt_at = min(upcoming) if upcoming else None
        log.info(
            "scheduler tick finished",
            attempts=len(report.attempts),
            alerts=len(report.alerts),
            debriefs=len(report.debriefs),
            waiting=report.waiting,
        )
        return report

    async def _attempt(self, load: ScheduledLoad, now: datetime, report: TickReport) -> Attempt:
        result = await self._loader.load_session(load.session_key)
        decision = rules.after_attempt(
            load, run_id=result.run_id, status=result.status, now=now, policy=self.policy
        )
        self._schedule.save([decision.load])
        entry = load.entry
        if decision.outcome == "gave_up":
            self._sessions.set_load_status(load.session_key, "partial")
            log.warning(
                "scheduled load given up", session_key=load.session_key, attempts=decision.load.attempts
            )
        elif decision.outcome == "loaded" and load.gets_debrief:
            report.debriefs.append(
                Debrief(
                    session_key=entry.session_key,
                    meeting_key=entry.meeting_key,
                    meeting_name=entry.meeting_name,
                    year=entry.year,
                )
            )
        return Attempt(
            session_key=entry.session_key,
            meeting_name=entry.meeting_name,
            session_name=entry.session_name,
            year=entry.year,
            attempt=decision.load.attempts,
            run_id=result.run_id,
            status=result.status,
            outcome=decision.outcome,
            next_attempt_at=decision.load.next_attempt_at,
            error=result.error,
            warnings=result.warnings,
        )

    def season(self, year: int) -> list[ScheduledLoad]:
        """The stored schedule of one season."""
        return self._schedule.season(year)

    def reset(self, session_key: int, now: datetime) -> ScheduledLoad:
        """Plan a session again from scratch, due now.

        Raises:
            LookupError: The session is not in the schedule (run a tick first).
        """
        found = self._schedule.get([session_key]).get(session_key)
        if found is None:
            raise LookupError(f"session {session_key} is not in the schedule; a tick adds the calendar")
        again = rules.reset(found, now)
        self._schedule.save([again])
        return again


def _entry(session: Session, meeting: Meeting | None, year: int) -> CalendarEntry:
    return CalendarEntry(
        session_key=session.session_key,
        meeting_key=session.meeting_key,
        meeting_name=meeting.meeting_name if meeting else f"meeting {session.meeting_key}",
        session_name=session.session_name,
        session_type=session.session_type,
        date_start=session.date_start,
        date_end=session.date_end,
        year=session.year or year,
    )

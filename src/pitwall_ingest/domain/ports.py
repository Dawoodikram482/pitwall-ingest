"""Ports: interfaces the domain needs from the outside world.

Adapters implement these, so services can be tested with fakes and
external systems can be swapped without touching business logic.
"""

from collections.abc import Sequence
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from pitwall_ingest.domain.debrief import Debrief, RaceRef
from pitwall_ingest.domain.f1 import (
    Driver,
    GridSlot,
    Interval,
    Lap,
    Meeting,
    PitStop,
    Position,
    RaceControlMessage,
    Session,
    SessionResult,
    Stint,
    WeatherSample,
)
from pitwall_ingest.domain.schedule import ScheduledLoad


class Clock(Protocol):
    """Source of the current time."""

    def now(self) -> datetime:
        """Return the current time as a timezone-aware datetime."""
        ...


@runtime_checkable
class F1DataSource(Protocol):
    """Where F1 session data comes from (ADR 3: OpenF1 today).

    Every method returns an empty list when the source has no rows, never raises for that.
    A second source (for example FastF1) would implement this same interface.
    """

    requests_made: int
    """Requests sent to the source so far, for the ingestion run log."""

    async def meetings(self, year: int) -> list[Meeting]:
        """Race weekends of one season."""
        ...

    async def meeting(self, meeting_key: int) -> Meeting | None:
        """One race weekend, or None if the source does not know it."""
        ...

    async def session(self, session_key: int) -> Session | None:
        """One session, or None if the source does not know it."""
        ...

    async def season_sessions(self, year: int) -> list[Session]:
        """Every session of one season, in one request (the race calendar)."""
        ...

    async def sessions(self, meeting_key: int) -> list[Session]:
        """Sessions of one race weekend."""
        ...

    async def drivers(self, session_key: int) -> list[Driver]:
        """Drivers in a session, with their team."""
        ...

    async def laps(self, session_key: int) -> list[Lap]:
        """Every lap by every driver."""
        ...

    async def stints(self, session_key: int) -> list[Stint]:
        """Tyre stints."""
        ...

    async def pit_stops(self, session_key: int) -> list[PitStop]:
        """Pit stops."""
        ...

    async def race_control(self, session_key: int) -> list[RaceControlMessage]:
        """Race control messages."""
        ...

    async def weather(self, session_key: int) -> list[WeatherSample]:
        """Weather samples."""
        ...

    async def intervals(self, session_key: int) -> list[Interval]:
        """Gap samples for every driver."""
        ...

    async def positions(self, session_key: int) -> list[Position]:
        """Position changes."""
        ...

    async def session_results(self, session_key: int) -> list[SessionResult]:
        """Final classification."""
        ...

    async def starting_grid(self, qualifying_session_key: int) -> list[GridSlot]:
        """Starting grid; keyed by the qualifying session, as the source returns it."""
        ...


class SessionStore(Protocol):
    """Where loaded sessions are written (Postgres today)."""

    def start_run(self, session_key: int) -> int:
        """Record that a load started; return the run id."""
        ...

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        requests: int,
        rows_written: int,
        warnings: list[str],
        error: str | None = None,
    ) -> None:
        """Record how a load ended: ok, partial or failed."""
        ...

    def save_session(self, tables: dict[str, list[dict[str, Any]]]) -> int:
        """Upsert all rows of one session in one transaction; return rows written."""
        ...

    def set_load_status(self, session_key: int, status: str) -> None:
        """Set a session's ``load_status`` (loaded, partial, failed), if the session exists."""
        ...

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        """One ingestion run as a dict, or None."""
        ...

    def load_statuses(self, session_keys: Sequence[int]) -> dict[int, str]:
        """``load_status`` of those sessions that are already in the store."""
        ...


class ScheduleStore(Protocol):
    """Where the post-session load schedule is kept (Postgres today)."""

    def exclusive(self) -> AbstractContextManager[bool]:
        """Hold the scheduler lock while the block runs; yields False if another tick holds it."""
        ...

    def get(self, session_keys: Sequence[int]) -> dict[int, ScheduledLoad]:
        """The schedule of those sessions that have one."""
        ...

    def save(self, loads: Sequence[ScheduledLoad]) -> None:
        """Insert or update these schedule rows."""
        ...

    def due(self, now: datetime, limit: int) -> list[ScheduledLoad]:
        """Waiting sessions whose attempt time has come, oldest first."""
        ...

    def season(self, year: int) -> list[ScheduledLoad]:
        """The schedule of one season, in session order."""
        ...


class DebriefStore(Protocol):
    """Where race debriefs are kept (Postgres today)."""

    def claim(self, race: RaceRef, now: datetime, *, force: bool = False) -> tuple[Debrief, bool]:
        """Start writing a race's debrief unless it is written or being written; (debrief, go)."""
        ...

    def save(
        self,
        session_key: int,
        *,
        title: str,
        markdown: str,
        grounded: bool | None,
        details: dict[str, Any] | None,
        now: datetime,
    ) -> Debrief | None:
        """Store a written debrief as a draft; None if the race was never claimed."""
        ...

    def fail(self, session_key: int, error: str, now: datetime) -> Debrief | None:
        """Record a failed attempt; None if the race was never claimed."""
        ...

    def get(self, session_key: int) -> Debrief | None:
        """One race's debrief."""
        ...

    def season(self, year: int) -> list[Debrief]:
        """One season's debriefs, newest first."""
        ...

    def edit(self, session_key: int, markdown: str, now: datetime) -> Debrief:
        """Replace a draft's text; LookupError if there is none, ReviewError if not a draft."""
        ...

    def approve(self, session_key: int, by: str, now: datetime) -> Debrief:
        """Approve a draft's current text; LookupError or ReviewError as for edit."""
        ...

    def reopen(self, session_key: int, now: datetime) -> Debrief:
        """Make an approved debrief a draft again; LookupError, or ReviewError if not approved."""
        ...

"""Ports: interfaces the domain needs from the outside world.

Adapters implement these, so services can be tested with fakes and
external systems can be swapped without touching business logic.
"""

from datetime import datetime
from typing import Protocol, runtime_checkable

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

    async def meetings(self, year: int) -> list[Meeting]:
        """Race weekends of one season."""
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

"""Test doubles for the loader's ports: a source that serves a recorded race, a store in memory."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter

from pitwall_ingest.domain.debrief import Debrief, RaceRef, ReviewAction, check_review, may_claim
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
from pitwall_ingest.domain.schedule import ScheduledLoad, is_due

RACE_FIXTURE = Path(__file__).parent / "fixtures" / "race_11388"
RACE_KEY = 11388
QUALIFYING_KEY = 11384
MEETING_KEY = 1296


class FixtureSource:
    """Serves the 2026 Singapore GP (drivers 1, 5 and 44) from recorded files.

    ``overrides`` replaces an endpoint's rows; ``fail_on`` makes one endpoint raise.
    """

    def __init__(
        self,
        directory: Path = RACE_FIXTURE,
        overrides: dict[str, list[dict[str, Any]]] | None = None,
        fail_on: str | None = None,
    ) -> None:
        self._directory = directory
        self._overrides = overrides or {}
        self._fail_on = fail_on
        self.requests_made = 0

    def _rows[ModelT: BaseModel](self, name: str, model: type[ModelT]) -> list[ModelT]:
        self.requests_made += 1
        if name == self._fail_on:
            raise RuntimeError(f"{name} is down")
        if name in self._overrides:
            rows = self._overrides[name]
        else:
            rows = json.loads((self._directory / f"{name}.json").read_text())
        return TypeAdapter(list[model]).validate_python(rows)  # type: ignore[valid-type]

    async def meetings(self, year: int) -> list[Meeting]:
        return [m for m in self._rows("meeting", Meeting) if m.year == year]

    async def meeting(self, meeting_key: int) -> Meeting | None:
        return next((m for m in self._rows("meeting", Meeting) if m.meeting_key == meeting_key), None)

    async def sessions(self, meeting_key: int) -> list[Session]:
        return [s for s in self._rows("sessions", Session) if s.meeting_key == meeting_key]

    async def season_sessions(self, year: int) -> list[Session]:
        return [s for s in self._rows("sessions", Session) if (s.year or s.date_start.year) == year]

    async def session(self, session_key: int) -> Session | None:
        return next((s for s in self._rows("sessions", Session) if s.session_key == session_key), None)

    async def drivers(self, session_key: int) -> list[Driver]:
        return self._for(session_key, "drivers", Driver)

    async def laps(self, session_key: int) -> list[Lap]:
        return self._for(session_key, "laps", Lap)

    async def stints(self, session_key: int) -> list[Stint]:
        return self._for(session_key, "stints", Stint)

    async def pit_stops(self, session_key: int) -> list[PitStop]:
        return self._for(session_key, "pit", PitStop)

    async def race_control(self, session_key: int) -> list[RaceControlMessage]:
        return self._for(session_key, "race_control", RaceControlMessage)

    async def weather(self, session_key: int) -> list[WeatherSample]:
        return self._for(session_key, "weather", WeatherSample)

    async def intervals(self, session_key: int) -> list[Interval]:
        return self._for(session_key, "intervals", Interval)

    async def positions(self, session_key: int) -> list[Position]:
        return self._for(session_key, "position", Position)

    async def session_results(self, session_key: int) -> list[SessionResult]:
        return self._for(session_key, "session_result", SessionResult)

    async def starting_grid(self, qualifying_session_key: int) -> list[GridSlot]:
        return self._rows("starting_grid", GridSlot) if qualifying_session_key == QUALIFYING_KEY else []

    def _for[ModelT: BaseModel](self, session_key: int, name: str, model: type[ModelT]) -> list[ModelT]:
        """Only the race has recorded data; other sessions are empty."""
        rows = self._rows(name, model)
        return rows if session_key == RACE_KEY else []


class MemoryStore:
    """Implements SessionStore in memory, recording every call."""

    def __init__(self, fail_save: bool = False) -> None:
        self.runs: dict[int, dict[str, Any]] = {}
        self.saved: list[dict[str, list[dict[str, Any]]]] = []
        self.load_status: dict[int, str] = {}
        self._fail_save = fail_save

    def start_run(self, session_key: int) -> int:
        run_id = len(self.runs) + 1
        self.runs[run_id] = {"id": run_id, "session_key": session_key, "status": "running"}
        return run_id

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
        self.runs[run_id].update(
            status=status, requests=requests, rows_written=rows_written, warnings=warnings, error=error
        )

    def save_session(self, tables: dict[str, list[dict[str, Any]]]) -> int:
        if self._fail_save:
            raise ConnectionError("database is down")
        self.saved.append(tables)
        return sum(len(rows) for rows in tables.values())

    def set_load_status(self, session_key: int, status: str) -> None:
        self.load_status[session_key] = status

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        return self.runs.get(run_id)

    def load_statuses(self, session_keys: Sequence[int]) -> dict[int, str]:
        return {key: status for key, status in self.load_status.items() if key in session_keys}


class MemoryScheduleStore:
    """Implements ScheduleStore in memory; ``locked`` simulates another tick holding the lock."""

    def __init__(self, locked: bool = False) -> None:
        self.loads: dict[int, ScheduledLoad] = {}
        self.locked = locked
        self.saves = 0

    @contextmanager
    def exclusive(self) -> Iterator[bool]:
        yield not self.locked

    def get(self, session_keys: Sequence[int]) -> dict[int, ScheduledLoad]:
        return {key: load for key, load in self.loads.items() if key in session_keys}

    def save(self, loads: Sequence[ScheduledLoad]) -> None:
        self.saves += 1
        for load in loads:
            self.loads[load.session_key] = load

    def due(self, now: datetime, limit: int) -> list[ScheduledLoad]:
        ready = [load for load in self.loads.values() if is_due(load, now)]
        ready.sort(key=lambda load: (load.next_attempt_at or now, load.session_key))
        return ready[:limit]

    def season(self, year: int) -> list[ScheduledLoad]:
        loads = [load for load in self.loads.values() if load.entry.year == year]
        return sorted(loads, key=lambda load: (load.entry.date_start, load.session_key))


class MemoryDebriefStore:
    """Implements DebriefStore in memory, with the same claiming rules as Postgres."""

    def __init__(self) -> None:
        self.debriefs: dict[int, Debrief] = {}

    def claim(self, race: RaceRef, now: datetime, *, force: bool = False) -> tuple[Debrief, bool]:
        existing = self.debriefs.get(race.session_key)
        if existing is not None and not may_claim(existing, now, force=force):
            return existing, False
        claimed = Debrief(
            race=race,
            status="writing",
            attempts=(existing.attempts + 1) if existing else 1,
            created_at=existing.created_at if existing else now,
            updated_at=now,
            title=existing.title if existing else None,
            markdown=existing.markdown if existing else None,
            grounded=existing.grounded if existing else None,
            details=existing.details if existing else None,
            written_at=existing.written_at if existing else None,
        )
        self.debriefs[race.session_key] = claimed
        return claimed, True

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
        existing = self.debriefs.get(session_key)
        if existing is None:
            return None
        saved = replace(
            existing,
            status="draft",
            title=title,
            markdown=markdown,
            agent_markdown=markdown,
            edited_at=None,
            approved_at=None,
            approved_by=None,
            grounded=grounded,
            details=details,
            error=None,
            written_at=now,
            updated_at=now,
        )
        self.debriefs[session_key] = saved
        return saved

    def fail(self, session_key: int, error: str, now: datetime) -> Debrief | None:
        existing = self.debriefs.get(session_key)
        if existing is None or existing.status in ("draft", "approved"):
            return existing
        failed = replace(existing, status="failed", error=error[:2000], updated_at=now)
        self.debriefs[session_key] = failed
        return failed

    def get(self, session_key: int) -> Debrief | None:
        return self.debriefs.get(session_key)

    def season(self, year: int) -> list[Debrief]:
        found = [d for d in self.debriefs.values() if d.race.year == year]
        return sorted(found, key=lambda d: (-d.created_at.timestamp(), d.race.session_key))

    def edit(self, session_key: int, markdown: str, now: datetime) -> Debrief:
        return self._review(session_key, "edit", markdown=markdown, edited_at=now, updated_at=now)

    def approve(self, session_key: int, by: str, now: datetime) -> Debrief:
        return self._review(
            session_key, "approve", status="approved", approved_at=now, approved_by=by, updated_at=now
        )

    def reopen(self, session_key: int, now: datetime) -> Debrief:
        return self._review(
            session_key, "reopen", status="draft", approved_at=None, approved_by=None, updated_at=now
        )

    def _review(self, session_key: int, action: ReviewAction, **values: Any) -> Debrief:
        existing = self.debriefs.get(session_key)
        if existing is None:
            raise LookupError(f"no debrief for session {session_key}")
        check_review(existing, action)
        changed = replace(existing, **values)
        self.debriefs[session_key] = changed
        return changed

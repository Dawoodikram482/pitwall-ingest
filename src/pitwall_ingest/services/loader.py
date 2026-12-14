"""Load one session, or a whole race weekend, from the data source into the store.

The loader only knows the two ports (``F1DataSource`` and ``SessionStore``), so it is
tested with fakes and does not care that the source is OpenF1 and the store Postgres.

Every load writes an ``ingestion_runs`` row:

- ``ok``: everything loaded and every quality check passed;
- ``partial``: loaded, but quality checks raised warnings (listed on the run);
- ``failed``: nothing was written for the session (the error is recorded).
"""

import time
from dataclasses import dataclass, field
from typing import Any

import structlog
from agent_core import correlation_scope, get_logger

from pitwall_ingest.domain import quality
from pitwall_ingest.domain.f1 import Session
from pitwall_ingest.domain.ports import F1DataSource, SessionStore
from pitwall_ingest.domain.transform import SessionData, build_rows

log = get_logger(__name__)

# The grid for a race comes from the qualifying session of the same weekend.
GRID_SOURCE = {
    "Race": ("Qualifying",),
    "Sprint": ("Sprint Qualifying", "Sprint Shootout"),
}

RUN_TO_SESSION_STATUS = {"ok": "loaded", "partial": "partial", "failed": "failed"}


ERROR_LIMIT = 300


def _short_error(exc: Exception) -> str:
    """The error's type and first line, at most 300 characters (full detail is in the logs).

    Database errors otherwise carry the whole SQL statement and every parameter.
    """
    first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    text = f"{type(exc).__name__}: {first_line}"
    return text if len(text) <= ERROR_LIMIT else text[: ERROR_LIMIT - 3] + "..."


class SessionNotFoundError(LookupError):
    """The source does not know the requested session or meeting."""


@dataclass
class LoadReport:
    """The outcome of loading one session."""

    run_id: int
    session_key: int
    status: str
    session_name: str | None = None
    rows_written: int = 0
    requests: int = 0
    seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


class SessionLoader:
    """Fetches, transforms, checks and stores sessions."""

    def __init__(self, source: F1DataSource, store: SessionStore) -> None:
        """Load from ``source`` into ``store``."""
        self._source = source
        self._store = store

    def start(self, session_key: int) -> int:
        """Open an ingestion run without loading yet; used by the HTTP trigger."""
        return self._store.start_run(session_key)

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        """One ingestion run, for status polling."""
        return self._store.get_run(run_id)

    async def load_session(self, session_key: int, run_id: int | None = None) -> LoadReport:
        """Load one session; never raises for source or data problems, it reports them.

        Every log line written during the load, including the OpenF1 client's, carries the
        run id, the session key and a correlation id ``load-<run id>``.
        """
        run_id = run_id if run_id is not None else self._store.start_run(session_key)
        with (
            correlation_scope(f"load-{run_id}"),
            structlog.contextvars.bound_contextvars(run_id=run_id, session_key=session_key),
        ):
            return await self._load(session_key, run_id)

    async def _load(self, session_key: int, run_id: int) -> LoadReport:
        started = time.perf_counter()
        requests_before = self._source.requests_made
        report = LoadReport(run_id=run_id, session_key=session_key, status="failed")
        try:
            data, grid_key = await self._fetch(session_key)
            report.session_name = data.session.session_name
            rows = build_rows(data, grid_session_key=grid_key)
            report.warnings = rows.warnings + quality.check(data, rows)
            report.rows_written = self._store.save_session(rows.tables)
            report.status = "partial" if report.warnings else "ok"
        except SessionNotFoundError as exc:
            report.error = _short_error(exc)
            log.warning("session load failed", error=str(exc))
        except Exception as exc:  # every other failure is recorded on the run, with a traceback
            report.error = _short_error(exc)
            log.exception("session load failed")
        report.requests = self._source.requests_made - requests_before
        report.seconds = round(time.perf_counter() - started, 2)
        self._store.finish_run(
            run_id,
            status=report.status,
            requests=report.requests,
            rows_written=report.rows_written,
            warnings=report.warnings,
            error=report.error,
        )
        self._store.set_load_status(session_key, RUN_TO_SESSION_STATUS[report.status])
        log.info(
            "session load finished",
            status=report.status,
            rows=report.rows_written,
            requests=report.requests,
            warnings=len(report.warnings),
        )
        return report

    async def load_meeting(self, meeting_key: int) -> list[LoadReport]:
        """Load every session of a race weekend, in order; skips cancelled sessions."""
        sessions = [s for s in await self._source.sessions(meeting_key) if not s.is_cancelled]
        if not sessions:
            raise SessionNotFoundError(f"no sessions found for meeting {meeting_key}")
        return [
            await self.load_session(session.session_key)
            for session in sorted(sessions, key=lambda s: s.date_start)
        ]

    async def _fetch(self, session_key: int) -> tuple[SessionData, int | None]:
        source = self._source
        session = await source.session(session_key)
        if session is None:
            raise SessionNotFoundError(f"session {session_key} not found")
        meeting = await source.meeting(session.meeting_key)
        if meeting is None:
            raise SessionNotFoundError(f"meeting {session.meeting_key} not found")
        data = SessionData(
            meeting=meeting,
            session=session,
            drivers=await source.drivers(session_key),
            laps=await source.laps(session_key),
            stints=await source.stints(session_key),
            pit_stops=await source.pit_stops(session_key),
            race_control=await source.race_control(session_key),
            weather=await source.weather(session_key),
            intervals=await source.intervals(session_key),
            positions=await source.positions(session_key),
            results=await source.session_results(session_key),
        )
        grid_key = await self._grid_session_key(session)
        if grid_key is not None:
            data.grid = await source.starting_grid(grid_key)
        return data, grid_key

    async def _grid_session_key(self, session: Session) -> int | None:
        """The qualifying session whose grid this race starts from, if any."""
        names = GRID_SOURCE.get(session.session_name)
        if not names:
            return None
        for candidate in await self._source.sessions(session.meeting_key):
            if candidate.session_name in names:
                return candidate.session_key
        return None

"""Postgres implementation of the :class:`~pitwall_ingest.domain.ports.ScheduleStore` port."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, RowMapping, func, select, text
from sqlalchemy.dialects.postgresql import insert

from pitwall_ingest.adapters.db.models import Base
from pitwall_ingest.domain.schedule import CalendarEntry, ScheduledLoad, State

# An arbitrary, fixed key for pg_try_advisory_lock: only one scheduler tick runs at a time,
# even with two ingest services (or n8n and the CLI) on the same database.
SCHEDULER_LOCK_KEY = 9_000_009


class PostgresScheduleStore:
    """Keeps ``scheduled_loads`` and the scheduler lock in Postgres."""

    def __init__(self, engine: Engine) -> None:
        """Use ``engine`` for every query."""
        self._engine = engine
        self._table = Base.metadata.tables["scheduled_loads"]

    @contextmanager
    def exclusive(self) -> Iterator[bool]:
        """A session-level advisory lock, released when the block ends (or the connection dies)."""
        with self._engine.connect() as conn:
            acquired = bool(
                conn.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": SCHEDULER_LOCK_KEY}).scalar()
            )
            try:
                yield acquired
            finally:
                if acquired:
                    conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": SCHEDULER_LOCK_KEY})
                conn.commit()

    def get(self, session_keys: Sequence[int]) -> dict[int, ScheduledLoad]:
        """The schedule of those sessions that have one."""
        if not session_keys:
            return {}
        table = self._table
        with self._engine.connect() as conn:
            rows = (
                conn.execute(select(table).where(table.c.session_key.in_(list(session_keys))))
                .mappings()
                .all()
            )
        return {int(row["session_key"]): _to_load(row) for row in rows}

    def save(self, loads: Sequence[ScheduledLoad]) -> None:
        """Upsert every row in one transaction."""
        if not loads:
            return
        table = self._table
        rows = [_to_row(load) for load in loads]
        statement = insert(table).values(rows)
        updated: dict[str, Any] = {
            name: statement.excluded[name] for name in rows[0] if name != "session_key"
        }
        updated["updated_at"] = func.now()
        with self._engine.begin() as conn:
            conn.execute(statement.on_conflict_do_update(index_elements=["session_key"], set_=updated))

    def due(self, now: datetime, limit: int) -> list[ScheduledLoad]:
        """Waiting sessions whose time has come, the longest-waiting first."""
        table = self._table
        query = (
            select(table)
            .where(table.c.state == "waiting", table.c.next_attempt_at <= now)
            .order_by(table.c.next_attempt_at, table.c.session_key)
            .limit(limit)
        )
        with self._engine.connect() as conn:
            return [_to_load(row) for row in conn.execute(query).mappings().all()]

    def season(self, year: int) -> list[ScheduledLoad]:
        """One season's schedule, in session order."""
        table = self._table
        query = select(table).where(table.c.year == year).order_by(table.c.date_start, table.c.session_key)
        with self._engine.connect() as conn:
            return [_to_load(row) for row in conn.execute(query).mappings().all()]


def _to_row(load: ScheduledLoad) -> dict[str, Any]:
    entry = load.entry
    return {
        "session_key": entry.session_key,
        "meeting_key": entry.meeting_key,
        "meeting_name": entry.meeting_name,
        "session_name": entry.session_name,
        "session_type": entry.session_type,
        "year": entry.year,
        "date_start": entry.date_start,
        "date_end": entry.date_end,
        "state": load.state,
        "attempts": load.attempts,
        "next_attempt_at": load.next_attempt_at,
        "last_run_id": load.last_run_id,
        "last_status": load.last_status,
    }


def _to_load(row: RowMapping) -> ScheduledLoad:
    entry = CalendarEntry(
        session_key=int(row["session_key"]),
        meeting_key=int(row["meeting_key"]),
        meeting_name=str(row["meeting_name"]),
        session_name=str(row["session_name"]),
        session_type=str(row["session_type"]),
        date_start=_utc(row["date_start"]),
        date_end=_utc(row["date_end"]) if row["date_end"] else None,
        year=int(row["year"]),
    )
    state: State = row["state"]
    return ScheduledLoad(
        entry=entry,
        state=state,
        attempts=int(row["attempts"]),
        next_attempt_at=_utc(row["next_attempt_at"]) if row["next_attempt_at"] else None,
        last_run_id=int(row["last_run_id"]) if row["last_run_id"] is not None else None,
        last_status=row["last_status"],
    )


def _utc(value: datetime) -> datetime:
    """In UTC whatever the database session's time zone is."""
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)

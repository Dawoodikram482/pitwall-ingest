"""Postgres implementation of the :class:`~pitwall_ingest.domain.ports.SessionStore` port."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, Table, delete, select, update
from sqlalchemy.dialects.postgresql import insert

from pitwall_ingest.adapters.db.models import Base
from pitwall_ingest.domain.transform import TABLE_ORDER

# Rows per INSERT statement; keeps every statement well under Postgres' 65,535 parameters.
CHUNK_SIZE = 1000

# Tables derived entirely by the loader: replaced per session instead of upserted, so a
# period that disappears from the source also disappears from the database.
REPLACED_TABLES = ("safety_car_periods",)

# Upsert target for tables whose primary key is not the natural key.
CONFLICT_COLUMNS = {"race_control": ("session_key", "date", "message")}


class PostgresSessionStore:
    """Writes sessions and ingestion runs to Postgres.

    Every session is written in one transaction, with ``INSERT ... ON CONFLICT DO UPDATE``
    on each table's natural key, so loading the same session twice leaves the same rows.
    """

    def __init__(self, engine: Engine) -> None:
        """Use ``engine`` for every write."""
        self._engine = engine
        self._tables = Base.metadata.tables

    def start_run(self, session_key: int) -> int:
        """Insert a ``running`` ingestion run and return its id.

        Earlier runs of the same session still marked ``running`` were interrupted (Ctrl+C,
        a crash, a closed laptop); they are closed as ``failed`` first, so the log stays true.
        """
        runs = self._tables["ingestion_runs"]
        with self._engine.begin() as conn:
            conn.execute(
                update(runs)
                .where(runs.c.session_key == session_key, runs.c.status == "running")
                .values(
                    status="failed",
                    finished_at=datetime.now(UTC),
                    error="abandoned: interrupted before it finished; a newer load started",
                )
            )
            run_id = conn.execute(
                runs.insert().values(session_key=session_key).returning(runs.c.id)
            ).scalar_one()
        return int(run_id)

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
        """Close the run with its outcome."""
        runs = self._tables["ingestion_runs"]
        with self._engine.begin() as conn:
            conn.execute(
                update(runs)
                .where(runs.c.id == run_id)
                .values(
                    status=status,
                    finished_at=datetime.now(UTC),
                    requests=requests,
                    rows_written=rows_written,
                    warnings=warnings,
                    error=error,
                )
            )

    def save_session(self, tables: dict[str, list[dict[str, Any]]]) -> int:
        """Upsert every table of one session in a single transaction."""
        written = 0
        session_key = tables["sessions"][0]["session_key"]
        with self._engine.begin() as conn:
            for name in TABLE_ORDER:
                rows = tables.get(name, [])
                table = self._tables[name]
                if name in REPLACED_TABLES:
                    conn.execute(delete(table).where(table.c.session_key == session_key))
                for start in range(0, len(rows), CHUNK_SIZE):
                    chunk = rows[start : start + CHUNK_SIZE]
                    conn.execute(_upsert(table, chunk, CONFLICT_COLUMNS.get(name)))
                written += len(rows)
        return written

    def set_load_status(self, session_key: int, status: str) -> None:
        """Set ``sessions.load_status``; does nothing if the session was never written."""
        sessions = self._tables["sessions"]
        with self._engine.begin() as conn:
            conn.execute(
                update(sessions).where(sessions.c.session_key == session_key).values(load_status=status)
            )

    def load_statuses(self, session_keys: Sequence[int]) -> dict[int, str]:
        """``load_status`` of the given sessions that exist in the database."""
        if not session_keys:
            return {}
        sessions = self._tables["sessions"]
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(sessions.c.session_key, sessions.c.load_status).where(
                    sessions.c.session_key.in_(list(session_keys))
                )
            ).all()
        return {int(key): str(status) for key, status in rows}

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        """One ingestion run, or None."""
        runs = self._tables["ingestion_runs"]
        with self._engine.connect() as conn:
            row = conn.execute(select(runs).where(runs.c.id == run_id)).mappings().first()
        return dict(row) if row else None


def _upsert(table: Table, rows: Sequence[dict[str, Any]], conflict: Sequence[str] | None) -> Any:  # noqa: ANN401 - SQLAlchemy statement
    """``INSERT ... ON CONFLICT (natural key) DO UPDATE SET every other column``."""
    statement = insert(table).values(list(rows))
    key = list(conflict) if conflict else [column.name for column in table.primary_key.columns]
    changing = {
        column.name: statement.excluded[column.name]
        for column in table.columns
        if column.name not in key and column.name in rows[0] and not column.primary_key
    }
    if not changing:
        return statement.on_conflict_do_nothing(index_elements=key)
    return statement.on_conflict_do_update(index_elements=key, set_=changing)

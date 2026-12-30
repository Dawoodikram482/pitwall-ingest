"""Postgres implementation of the :class:`~pitwall_ingest.domain.ports.DebriefStore` port."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, RowMapping, select, update
from sqlalchemy.dialects.postgresql import insert

from pitwall_ingest.adapters.db.models import Base
from pitwall_ingest.domain.debrief import Debrief, RaceRef, ReviewAction, Status, check_review, may_claim


class PostgresDebriefStore:
    """Keeps ``debriefs`` in Postgres; a claim is one transaction with a row lock."""

    def __init__(self, engine: Engine) -> None:
        """Use ``engine`` for every query."""
        self._engine = engine
        self._table = Base.metadata.tables["debriefs"]

    def claim(self, race: RaceRef, now: datetime, *, force: bool = False) -> tuple[Debrief, bool]:
        """Start writing this race's debrief if nobody is or has; return it and whether to go.

        The row is locked while deciding, so two requests for the same race at once give one
        ``True`` and one ``False``.
        """
        table = self._table
        where = table.c.session_key == race.session_key
        with self._engine.begin() as conn:
            inserted = conn.execute(
                insert(table)
                .values(
                    session_key=race.session_key,
                    meeting_key=race.meeting_key,
                    meeting_name=race.meeting_name,
                    year=race.year,
                    status="writing",
                    attempts=1,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["session_key"])
                .returning(table.c.session_key)
            ).first()
            if inserted is None:
                existing = _to_debrief(
                    conn.execute(select(table).where(where).with_for_update()).mappings().one()
                )
                if not may_claim(existing, now, force=force):
                    return existing, False
                conn.execute(
                    update(table)
                    .where(where)
                    .values(
                        status="writing",
                        attempts=table.c.attempts + 1,
                        error=None,
                        meeting_key=race.meeting_key if race.meeting_key is not None else table.c.meeting_key,
                        meeting_name=race.meeting_name,
                        year=race.year,
                        updated_at=now,
                    )
                )
            claimed = conn.execute(select(table).where(where)).mappings().one()
        return _to_debrief(claimed), True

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
        """Store the written debrief as a draft; None if the race was never claimed.

        A rewrite starts the review over: the new text is the agent's own, unedited and not
        approved.
        """
        return self._set(
            session_key,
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

    def fail(self, session_key: int, error: str, now: datetime) -> Debrief | None:
        """Record that writing failed; a draft or approved text already there is kept."""
        table = self._table
        with self._engine.begin() as conn:
            current = conn.execute(select(table.c.status).where(table.c.session_key == session_key)).scalar()
        if current is None:
            return None
        if current in ("draft", "approved"):
            return self.get(session_key)
        return self._set(session_key, status="failed", error=error[:2000], updated_at=now)

    def get(self, session_key: int) -> Debrief | None:
        """One race's debrief, if there is one."""
        table = self._table
        with self._engine.connect() as conn:
            row = conn.execute(select(table).where(table.c.session_key == session_key)).mappings().first()
        return _to_debrief(row) if row else None

    def season(self, year: int) -> list[Debrief]:
        """One season's debriefs, newest first."""
        table = self._table
        query = (
            select(table).where(table.c.year == year).order_by(table.c.created_at.desc(), table.c.session_key)
        )
        with self._engine.connect() as conn:
            return [_to_debrief(row) for row in conn.execute(query).mappings().all()]

    def edit(self, session_key: int, markdown: str, now: datetime) -> Debrief:
        """Replace a draft's text with a person's edit; the agent's text is kept."""
        return self._review(session_key, "edit", markdown=markdown, edited_at=now, updated_at=now)

    def approve(self, session_key: int, by: str, now: datetime) -> Debrief:
        """Approve the draft's current text, recording who and when."""
        return self._review(
            session_key, "approve", status="approved", approved_at=now, approved_by=by, updated_at=now
        )

    def reopen(self, session_key: int, now: datetime) -> Debrief:
        """Make an approved debrief a draft again, to edit and approve anew."""
        return self._review(
            session_key, "reopen", status="draft", approved_at=None, approved_by=None, updated_at=now
        )

    def _review(self, session_key: int, action: ReviewAction, **values: Any) -> Debrief:  # noqa: ANN401
        """Check the state and apply ``values`` in one transaction, with the row locked."""
        table = self._table
        where = table.c.session_key == session_key
        with self._engine.begin() as conn:
            row = conn.execute(select(table).where(where).with_for_update()).mappings().first()
            if row is None:
                raise LookupError(f"no debrief for session {session_key}")
            check_review(_to_debrief(row), action)
            conn.execute(update(table).where(where).values(**values))
            return _to_debrief(conn.execute(select(table).where(where)).mappings().one())

    def _set(self, session_key: int, **values: Any) -> Debrief | None:  # noqa: ANN401 - column values
        table = self._table
        with self._engine.begin() as conn:
            changed = conn.execute(
                update(table).where(table.c.session_key == session_key).values(**values)
            ).rowcount
        return self.get(session_key) if changed else None


def _to_debrief(row: RowMapping) -> Debrief:
    status: Status = row["status"]
    return Debrief(
        race=RaceRef(
            session_key=int(row["session_key"]),
            meeting_key=row["meeting_key"],
            meeting_name=str(row["meeting_name"]),
            year=int(row["year"]),
        ),
        status=status,
        attempts=int(row["attempts"]),
        created_at=_utc(row["created_at"]),
        updated_at=_utc(row["updated_at"]),
        title=row["title"],
        markdown=row["markdown"],
        grounded=row["grounded"],
        details=row["details"],
        error=row["error"],
        written_at=_utc(row["written_at"]) if row["written_at"] else None,
        agent_markdown=row["agent_markdown"],
        edited_at=_utc(row["edited_at"]) if row["edited_at"] else None,
        approved_at=_utc(row["approved_at"]) if row["approved_at"] else None,
        approved_by=row["approved_by"],
    )


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)

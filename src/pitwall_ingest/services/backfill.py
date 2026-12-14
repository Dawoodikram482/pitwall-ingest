"""Backfill: load every finished session of a range of seasons.

Resumable: sessions already ``loaded`` or ``partial`` in the store are skipped, so a backfill
that stopped (closed laptop, network, Ctrl+C) picks up where it left off when run again.
Sessions that ``failed`` are tried again. ``reload=True`` loads everything again.

Pacing comes from the OpenF1 client's rate limiter (28 requests a minute), so a backfill
never needs its own throttling. A session costs 11 to 13 requests, so each one takes about
25 seconds once the limiter is the bottleneck; progress and an ETA are logged after every
session.
"""

import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from agent_core import get_logger

from pitwall_ingest.domain.f1 import Session
from pitwall_ingest.domain.ports import F1DataSource, SessionStore
from pitwall_ingest.services.loader import LoadReport, SessionLoader

log = get_logger(__name__)

# OpenF1 serves a session as live (paid tier) until 30 minutes after it ends.
FINISHED_AFTER = timedelta(minutes=30)
SKIPPED_STATUSES = frozenset({"loaded", "partial"})


@dataclass
class BackfillPlan:
    """What a backfill will do: the sessions to load, and how many it skips."""

    to_load: list[Session] = field(default_factory=list)
    already_loaded: int = 0
    not_finished: int = 0


@dataclass
class BackfillReport:
    """The outcome of a backfill."""

    first_year: int
    last_year: int
    plan: BackfillPlan
    loads: list[LoadReport] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def counts(self) -> Counter[str]:
        """Loads per status: ok, partial, failed."""
        return Counter(load.status for load in self.loads)

    @property
    def failed(self) -> list[LoadReport]:
        """The loads that failed, to retry or investigate."""
        return [load for load in self.loads if load.status == "failed"]


def is_finished(session: Session, now: datetime) -> bool:
    """True once OpenF1 serves the session as historical (free) data."""
    return session.date_end is not None and session.date_end + FINISHED_AFTER <= now


class Backfiller:
    """Loads seasons of sessions through a :class:`SessionLoader`."""

    def __init__(
        self,
        source: F1DataSource,
        store: SessionStore,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Backfill from ``source`` into ``store``; ``now`` and ``clock`` are replaceable in tests."""
        self._source = source
        self._store = store
        self._loader = SessionLoader(source, store)
        self._now = now
        self._clock = clock

    async def plan(
        self,
        first_year: int,
        last_year: int,
        *,
        session_names: Sequence[str] | None = None,
        reload: bool = False,
    ) -> BackfillPlan:
        """Find every session to load, in date order, without loading anything."""
        if first_year > last_year:
            raise ValueError(f"--from {first_year} is after --to {last_year}")
        wanted = {name.casefold() for name in session_names} if session_names else None
        now = self._now()
        candidates: list[Session] = []
        plan = BackfillPlan()
        for year in range(first_year, last_year + 1):
            for meeting in await self._source.meetings(year):
                if meeting.is_cancelled or meeting.date_start > now:
                    continue
                for session in await self._source.sessions(meeting.meeting_key):
                    if session.is_cancelled:
                        continue
                    if wanted is not None and session.session_name.casefold() not in wanted:
                        continue
                    if not is_finished(session, now):
                        plan.not_finished += 1
                        continue
                    candidates.append(session)
        statuses = {} if reload else self._store.load_statuses([s.session_key for s in candidates])
        for session in sorted(candidates, key=lambda s: s.date_start):
            if statuses.get(session.session_key) in SKIPPED_STATUSES:
                plan.already_loaded += 1
            else:
                plan.to_load.append(session)
        log.info(
            "backfill planned",
            first_year=first_year,
            last_year=last_year,
            to_load=len(plan.to_load),
            already_loaded=plan.already_loaded,
            not_finished=plan.not_finished,
        )
        return plan

    async def run(
        self,
        first_year: int,
        last_year: int,
        *,
        session_names: Sequence[str] | None = None,
        reload: bool = False,
    ) -> BackfillReport:
        """Plan, then load every planned session, logging progress and an ETA."""
        started = self._clock()
        plan = await self.plan(first_year, last_year, session_names=session_names, reload=reload)
        report = BackfillReport(first_year=first_year, last_year=last_year, plan=plan)
        total = len(plan.to_load)
        loading_started = self._clock()
        for done, session in enumerate(plan.to_load, start=1):
            load = await self._loader.load_session(session.session_key)
            report.loads.append(load)
            elapsed = self._clock() - loading_started
            remaining = total - done
            log.info(
                "backfill progress",
                done=done,
                total=total,
                session_key=session.session_key,
                session=f"{session.year or session.date_start.year} {session.session_name}",
                status=load.status,
                eta_minutes=round(elapsed / done * remaining / 60, 1),
            )
        report.seconds = round(self._clock() - started, 1)
        counts = report.counts
        log.info(
            "backfill finished",
            loaded=total,
            ok=counts["ok"],
            partial=counts["partial"],
            failed=counts["failed"],
            skipped=plan.already_loaded,
            seconds=report.seconds,
        )
        return report

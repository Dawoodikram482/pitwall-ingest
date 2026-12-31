"""Composition root: builds the real loader from the settings.

The only module that knows which adapters implement which ports. The CLI and the HTTP
API both get their loader from here; tests pass their own factory instead.
"""

from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    asynccontextmanager,
    contextmanager,
)

from pitwall_ingest.adapters.db import create_db_engine
from pitwall_ingest.adapters.db.debrief_store import PostgresDebriefStore
from pitwall_ingest.adapters.db.schedule_store import PostgresScheduleStore
from pitwall_ingest.adapters.db.store import PostgresSessionStore
from pitwall_ingest.adapters.openf1 import OpenF1Client
from pitwall_ingest.config import Settings, get_settings
from pitwall_ingest.domain.ports import DebriefStore, ScheduleStore
from pitwall_ingest.services.backfill import Backfiller
from pitwall_ingest.services.loader import SessionLoader
from pitwall_ingest.services.schedule import Scheduler

LoaderFactory = Callable[[], AbstractAsyncContextManager[SessionLoader]]
BackfillerFactory = Callable[[], AbstractAsyncContextManager[Backfiller]]
SchedulerFactory = Callable[[], AbstractAsyncContextManager[Scheduler]]
DebriefsFactory = Callable[[], AbstractContextManager[DebriefStore]]
ScheduleStoreFactory = Callable[[], AbstractContextManager[ScheduleStore]]


@asynccontextmanager
async def open_loader(settings: Settings | None = None) -> AsyncIterator[SessionLoader]:
    """A loader backed by OpenF1 and Postgres; closes both when done."""
    settings = settings or get_settings()
    engine = create_db_engine(str(settings.database_url))
    try:
        async with OpenF1Client.from_settings(settings) as client:
            yield SessionLoader(client, PostgresSessionStore(engine))
    finally:
        engine.dispose()


@asynccontextmanager
async def open_backfiller(settings: Settings | None = None) -> AsyncIterator[Backfiller]:
    """A backfiller backed by OpenF1 and Postgres; closes both when done."""
    settings = settings or get_settings()
    engine = create_db_engine(str(settings.database_url))
    try:
        async with OpenF1Client.from_settings(settings) as client:
            yield Backfiller(client, PostgresSessionStore(engine))
    finally:
        engine.dispose()


@asynccontextmanager
async def open_scheduler(settings: Settings | None = None) -> AsyncIterator[Scheduler]:
    """A scheduler backed by OpenF1 and Postgres, with the retry rules from the settings."""
    settings = settings or get_settings()
    engine = create_db_engine(str(settings.database_url))
    try:
        async with OpenF1Client.from_settings(settings) as client:
            yield Scheduler(
                client,
                PostgresSessionStore(engine),
                PostgresScheduleStore(engine),
                policy=settings.schedule_policy(),
                loads_per_tick=settings.schedule_loads_per_tick,
            )
    finally:
        engine.dispose()


@contextmanager
def open_schedule_store(settings: Settings | None = None) -> Iterator[ScheduleStore]:
    """The stored race calendar in Postgres, without OpenF1 (no tick)."""
    settings = settings or get_settings()
    engine = create_db_engine(str(settings.database_url))
    try:
        yield PostgresScheduleStore(engine)
    finally:
        engine.dispose()


@contextmanager
def open_debriefs(settings: Settings | None = None) -> Iterator[DebriefStore]:
    """The debrief store in Postgres."""
    settings = settings or get_settings()
    engine = create_db_engine(str(settings.database_url))
    try:
        yield PostgresDebriefStore(engine)
    finally:
        engine.dispose()

"""Composition root: builds the real loader from the settings.

The only module that knows which adapters implement which ports. The CLI and the HTTP
API both get their loader from here; tests pass their own factory instead.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from pitwall_ingest.adapters.db import create_db_engine
from pitwall_ingest.adapters.db.store import PostgresSessionStore
from pitwall_ingest.adapters.openf1 import OpenF1Client
from pitwall_ingest.config import Settings, get_settings
from pitwall_ingest.services.backfill import Backfiller
from pitwall_ingest.services.loader import SessionLoader

LoaderFactory = Callable[[], AbstractAsyncContextManager[SessionLoader]]
BackfillerFactory = Callable[[], AbstractAsyncContextManager[Backfiller]]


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

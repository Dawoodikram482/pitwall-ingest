"""The schedule store and a full tick on a real Postgres.

Uses the ``database_url`` fixture (conftest): ``TEST_DATABASE_URL``, else Testcontainers,
else skipped.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text

from pitwall_ingest.adapters.db.schedule_store import PostgresScheduleStore
from pitwall_ingest.adapters.db.store import PostgresSessionStore
from pitwall_ingest.domain.schedule import CalendarEntry, ScheduledLoad
from pitwall_ingest.services.schedule import Scheduler
from tests.fakes import RACE_KEY, FixtureSource
from tests.test_migrations import make_alembic_config

pytestmark = pytest.mark.postgres

END = datetime(2026, 10, 11, 14, 0, tzinfo=UTC)


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    config = make_alembic_config(database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    yield engine
    engine.dispose()
    command.downgrade(config, "base")


def load(key: int, *, state: str = "waiting", at: datetime | None = END, year: int = 2026) -> ScheduledLoad:
    entry = CalendarEntry(
        session_key=key,
        meeting_key=1,
        meeting_name="Test Grand Prix",
        session_name="Race",
        session_type="Race",
        date_start=END - timedelta(hours=2) + timedelta(minutes=key),
        date_end=END,
        year=year,
    )
    return ScheduledLoad(entry=entry, state=state, next_attempt_at=at)  # type: ignore[arg-type]


def test_save_get_due_and_season_round_trip(engine: Engine) -> None:
    store = PostgresScheduleStore(engine)
    store.save(
        [load(3, at=END + timedelta(hours=1)), load(1), load(2, state="done", at=None), load(4, year=2025)]
    )

    assert store.get([]) == {}
    assert set(store.get([1, 2, 99])) == {1, 2}
    assert store.get([1])[1] == load(1)
    assert [x.session_key for x in store.due(END, 10)] == [1, 4]
    assert [x.session_key for x in store.due(END + timedelta(hours=1), 1)] == [1]
    assert [x.session_key for x in store.season(2026)] == [1, 2, 3]
    store.save([])


def test_save_updates_in_place(engine: Engine) -> None:
    store = PostgresScheduleStore(engine)
    store.save([load(1)])
    store.save(
        [ScheduledLoad(entry=load(1).entry, state="gave_up", attempts=5, last_run_id=9, last_status="failed")]
    )

    again = store.get([1])[1]
    assert (again.state, again.attempts, again.last_run_id, again.next_attempt_at) == ("gave_up", 5, 9, None)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM scheduled_loads")).scalar() == 1


def test_only_one_tick_holds_the_lock(engine: Engine) -> None:
    first, second = PostgresScheduleStore(engine), PostgresScheduleStore(engine)

    with first.exclusive() as held:
        assert held
        with second.exclusive() as also:
            assert not also
    with second.exclusive() as later:
        assert later


async def test_a_full_tick_on_postgres(engine: Engine) -> None:
    sessions, schedule = PostgresSessionStore(engine), PostgresScheduleStore(engine)
    scheduler = Scheduler(FixtureSource(), sessions, schedule, loads_per_tick=10)

    report = await scheduler.tick(END + timedelta(hours=6))
    again = await scheduler.tick(END + timedelta(hours=6, minutes=5))

    assert [d.session_key for d in report.debriefs] == [RACE_KEY]
    assert again.attempts == []
    race = schedule.get([RACE_KEY])[RACE_KEY]
    assert (race.state, race.attempts, race.last_status) == ("done", 1, "ok")
    assert sessions.load_statuses([RACE_KEY]) == {RACE_KEY: "loaded"}
    assert schedule.get([RACE_KEY])[RACE_KEY].entry.date_end == END


def test_times_come_back_in_utc_whatever_the_session_zone(engine: Engine) -> None:
    PostgresScheduleStore(engine).save([load(1)])
    zoned = create_engine(engine.url, connect_args={"options": "-c timezone=Europe/Amsterdam"})
    try:
        got = PostgresScheduleStore(zoned).get([1])[1]
    finally:
        zoned.dispose()

    assert got.next_attempt_at == END
    assert got.next_attempt_at is not None
    assert got.next_attempt_at.utcoffset() == timedelta(0)
    assert got.entry.date_start.utcoffset() == timedelta(0)


def test_migration_0003_skips_what_0_7_0_planned_by_mistake(database_url: str) -> None:
    config = make_alembic_config(database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "0002")
    engine = create_engine(database_url)
    rows = [
        (1, "Practice 1", "10 days", 0),  # practice, untried: not scheduled
        (2, "Race", "10 days", 0),  # history, untried: missed
        (3, "Race", "1 day", 0),  # recent, untried: still waiting
        (4, "Race", "10 days", 2),  # history that 0.7.0 already retried: missed too
        (5, "Race", "1 day", 2),  # recent and mid-retry: kept
    ]
    with engine.begin() as conn:
        for key, name, age, attempts in rows:
            conn.execute(
                text(
                    "INSERT INTO scheduled_loads (session_key, meeting_key, meeting_name, session_name,"
                    " session_type, year, date_start, date_end, state, attempts, next_attempt_at)"
                    " VALUES (:k, 1, 'Test GP', :n, 'Race', 2026, now() - CAST(:a AS interval),"
                    " now() - CAST(:a AS interval), 'waiting', :t, now())"
                ),
                {"k": key, "n": name, "a": age, "t": attempts},
            )
    try:
        command.upgrade(config, "head")
        with engine.connect() as conn:
            states = conn.execute(
                text("SELECT session_key, state, last_status FROM scheduled_loads ORDER BY 1")
            ).all()
    finally:
        engine.dispose()
        command.downgrade(config, "base")

    assert [tuple(row) for row in states] == [
        (1, "skipped", "not_scheduled"),
        (2, "skipped", "missed"),
        (3, "waiting", None),
        (4, "skipped", "missed"),
        (5, "waiting", None),
    ]

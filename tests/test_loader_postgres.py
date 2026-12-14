"""End to end on a real Postgres: load the recorded Singapore race twice.

Uses the ``database_url`` fixture (conftest): ``TEST_DATABASE_URL``, else Testcontainers,
else skipped.
"""

from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text

from pitwall_ingest.adapters.db.store import PostgresSessionStore
from pitwall_ingest.services.loader import SessionLoader
from tests.fakes import RACE_KEY, FixtureSource
from tests.test_migrations import make_alembic_config

pytestmark = pytest.mark.postgres

TABLES = (
    "meetings",
    "sessions",
    "session_drivers",
    "laps",
    "stints",
    "pit_stops",
    "race_control",
    "safety_car_periods",
    "weather",
    "session_results",
    "starting_grid",
)


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    config = make_alembic_config(database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    yield engine
    engine.dispose()
    command.downgrade(config, "base")


def counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {t: int(conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one()) for t in TABLES}  # noqa: S608


def one(engine: Engine, sql: str) -> tuple[object, ...]:
    with engine.connect() as conn:
        return tuple(conn.execute(text(sql)).one())


async def test_loading_a_race_twice_leaves_identical_rows(engine: Engine) -> None:
    loader = SessionLoader(FixtureSource(), PostgresSessionStore(engine))

    first = await loader.load_session(RACE_KEY)
    after_first = counts(engine)
    second = await loader.load_session(RACE_KEY)

    assert (first.status, second.status) == ("ok", "ok")
    assert counts(engine) == after_first
    assert after_first == {
        "meetings": 1,
        "sessions": 1,
        "session_drivers": 3,
        "laps": 132,
        "stints": 5,
        "pit_stops": 2,
        "race_control": 155,
        "safety_car_periods": 2,
        "weather": 160,
        "session_results": 3,
        "starting_grid": 3,
    }


async def test_every_run_is_recorded(engine: Engine) -> None:
    loader = SessionLoader(FixtureSource(), PostgresSessionStore(engine))
    await loader.load_session(RACE_KEY)
    await loader.load_session(RACE_KEY)

    with engine.connect() as conn:
        runs = conn.execute(
            text(
                "SELECT status, rows_written, requests, warnings, finished_at > started_at"
                " FROM ingestion_runs ORDER BY id"
            )
        ).all()

    assert [tuple(run) for run in runs] == [("ok", 467, 13, [], True)] * 2
    assert one(engine, "SELECT load_status FROM sessions") == ("loaded",)


async def test_derived_columns_are_stored(engine: Engine) -> None:
    await SessionLoader(FixtureSource(), PostgresSessionStore(engine)).load_session(RACE_KEY)

    # Driver 44 pits at the end of lap 18 and goes out on a used set for stint 2.
    assert one(
        engine,
        "SELECT is_pit_in_lap, is_pit_out_lap, stint_number, tyre_age FROM laps"
        " WHERE driver_number = 44 AND lap_number IN (18, 19) ORDER BY lap_number LIMIT 1",
    ) == (True, False, 1, 17)
    assert one(
        engine,
        "SELECT is_pit_out_lap, stint_number, tyre_age FROM laps"
        " WHERE driver_number = 44 AND lap_number = 19",
    ) == (True, 2, 3)
    # Driver 5's retirement lap: no time, no stint.
    assert one(
        engine, "SELECT lap_duration, stint_number FROM laps WHERE driver_number = 5 AND lap_number = 8"
    ) == (None, None)
    assert one(engine, "SELECT count(*) FROM safety_car_periods WHERE kind = 'VSC'") == (2,)


async def test_a_partial_load_is_written_and_flagged(engine: Engine) -> None:
    source = FixtureSource(overrides={"pit": []})

    report = await SessionLoader(source, PostgresSessionStore(engine)).load_session(RACE_KEY)

    assert report.status == "partial"
    assert one(engine, "SELECT load_status FROM sessions") == ("partial",)
    assert one(engine, "SELECT status, jsonb_array_length(warnings) FROM ingestion_runs") == ("partial", 1)


async def test_a_failed_load_writes_nothing_but_the_run(engine: Engine) -> None:
    report = await SessionLoader(FixtureSource(fail_on="weather"), PostgresSessionStore(engine)).load_session(
        RACE_KEY
    )

    assert report.status == "failed"
    assert sum(counts(engine).values()) == 0
    assert one(engine, "SELECT status, error FROM ingestion_runs") == (
        "failed",
        "RuntimeError: weather is down",
    )


async def test_load_statuses_and_abandoned_runs(engine: Engine) -> None:
    store = PostgresSessionStore(engine)
    interrupted = store.start_run(RACE_KEY)  # never finished, like a Ctrl+C

    report = await SessionLoader(FixtureSource(), store).load_session(RACE_KEY)

    assert store.load_statuses([RACE_KEY, 1]) == {RACE_KEY: "loaded"}
    assert store.load_statuses([]) == {}
    abandoned = store.get_run(interrupted)
    assert abandoned is not None
    assert abandoned["status"] == "failed"
    assert str(abandoned["error"]).startswith("abandoned")
    assert report.status == "ok"

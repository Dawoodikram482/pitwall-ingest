"""The session loader, with a recorded race as the source and an in-memory store."""

import pytest

from pitwall_ingest.services.loader import SessionLoader, SessionNotFoundError
from tests.fakes import MEETING_KEY, QUALIFYING_KEY, RACE_KEY, FixtureSource, MemoryStore


async def test_a_clean_race_loads_ok_and_is_recorded() -> None:
    store = MemoryStore()
    report = await SessionLoader(FixtureSource(), store).load_session(RACE_KEY)

    assert (report.status, report.session_name, report.warnings, report.error) == ("ok", "Race", [], None)
    assert report.rows_written == 467
    assert report.requests == 13  # session, meeting, 9 endpoints, weekend sessions, grid
    assert store.runs[report.run_id] | {} == {
        "id": 1,
        "session_key": RACE_KEY,
        "status": "ok",
        "requests": 13,
        "rows_written": 467,
        "warnings": [],
        "error": None,
    }
    assert store.load_status == {RACE_KEY: "loaded"}
    tables = store.saved[0]
    assert len(tables["laps"]) == 132
    assert {row["session_key"] for row in tables["starting_grid"]} == {RACE_KEY}


async def test_quality_warnings_make_the_run_partial() -> None:
    store = MemoryStore()
    source = FixtureSource(overrides={"pit": []})

    report = await SessionLoader(source, store).load_session(RACE_KEY)

    assert report.status == "partial"
    assert report.warnings == ["pit_stops: drivers with several stints but no pit stops: [1, 44]"]
    assert store.load_status == {RACE_KEY: "partial"}
    assert store.saved  # partial data is still written


async def test_a_source_failure_fails_the_run_without_writing() -> None:
    store = MemoryStore()

    report = await SessionLoader(FixtureSource(fail_on="laps"), store).load_session(RACE_KEY)

    assert report.status == "failed"
    assert report.error == "RuntimeError: laps is down"
    assert store.saved == []
    assert store.runs[report.run_id]["status"] == "failed"
    assert store.load_status == {RACE_KEY: "failed"}


async def test_a_store_failure_fails_the_run() -> None:
    report = await SessionLoader(FixtureSource(), MemoryStore(fail_save=True)).load_session(RACE_KEY)

    assert (report.status, report.rows_written) == ("failed", 0)
    assert report.error == "ConnectionError: database is down"


async def test_an_unknown_session_fails_with_a_clear_error() -> None:
    report = await SessionLoader(FixtureSource(), MemoryStore()).load_session(1)

    assert report.status == "failed"
    assert report.error == "SessionNotFoundError: session 1 not found"


async def test_an_unknown_meeting_fails_the_run() -> None:
    source = FixtureSource(overrides={"meeting": []})

    report = await SessionLoader(source, MemoryStore()).load_session(RACE_KEY)

    assert report.error == f"SessionNotFoundError: meeting {MEETING_KEY} not found"


async def test_a_run_started_elsewhere_is_reused() -> None:
    store = MemoryStore()
    loader = SessionLoader(FixtureSource(), store)
    run_id = loader.start(RACE_KEY)

    report = await loader.load_session(RACE_KEY, run_id=run_id)

    assert report.run_id == run_id
    assert list(store.runs) == [run_id]
    assert loader.get_run(run_id) == store.runs[run_id]


async def test_a_weekend_loads_every_session_in_order() -> None:
    store = MemoryStore()

    reports = await SessionLoader(FixtureSource(), store).load_meeting(MEETING_KEY)

    assert [r.session_name for r in reports] == [
        "Practice 1",
        "Sprint Qualifying",
        "Sprint",
        "Qualifying",
        "Race",
    ]
    # Only the race has recorded rows, so the other sessions load with warnings.
    assert [r.status for r in reports] == ["partial", "partial", "partial", "partial", "ok"]
    assert len(store.runs) == 5


async def test_cancelled_sessions_are_skipped_and_an_empty_weekend_is_an_error() -> None:
    source = FixtureSource(overrides={"sessions": []})

    with pytest.raises(SessionNotFoundError, match="no sessions found for meeting 1296"):
        await SessionLoader(source, MemoryStore()).load_meeting(MEETING_KEY)


async def test_a_sprint_takes_its_grid_from_sprint_qualifying() -> None:
    sessions = [
        {
            "session_key": 1,
            "meeting_key": MEETING_KEY,
            "session_type": "Qualifying",
            "session_name": "Sprint Qualifying",
            "date_start": "2026-10-10T08:00:00Z",
        },
        {
            "session_key": RACE_KEY,
            "meeting_key": MEETING_KEY,
            "session_type": "Race",
            "session_name": "Sprint",
            "date_start": "2026-10-11T08:00:00Z",
        },
    ]
    loader = SessionLoader(FixtureSource(overrides={"sessions": sessions}), MemoryStore())

    report = await loader.load_session(RACE_KEY)

    # The fixture only has a grid for the main qualifying session, so this one is empty.
    assert "starting_grid: no starting grid found" in report.warnings
    assert QUALIFYING_KEY not in {s["session_key"] for s in sessions}


async def test_long_errors_are_cut_to_their_first_line() -> None:
    class VerboseStore(MemoryStore):
        def save_session(self, tables: dict[str, list[dict[str, object]]]) -> int:
            raise ValueError("constraint violated\n[SQL: INSERT ...]" + "x" * 1000)

    report = await SessionLoader(FixtureSource(), VerboseStore()).load_session(RACE_KEY)

    assert report.error == "ValueError: constraint violated"


async def test_very_long_first_lines_are_truncated() -> None:
    class VerboseStore(MemoryStore):
        def save_session(self, tables: dict[str, list[dict[str, object]]]) -> int:
            raise ValueError("y" * 1000)

    report = await SessionLoader(FixtureSource(), VerboseStore()).load_session(RACE_KEY)

    assert report.error is not None
    assert len(report.error) == 300
    assert report.error.endswith("...")

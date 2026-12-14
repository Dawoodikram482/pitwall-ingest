"""Data-quality checks: each problem becomes a warning, never an exception."""

from pitwall_ingest.domain import quality
from pitwall_ingest.domain.f1 import PitStop, SessionResult, Stint
from pitwall_ingest.domain.transform import SessionData, build_rows
from tests.fakes import FixtureSource
from tests.test_transform import lap, race

S = 11388


def warnings_for(data: SessionData, grid_key: int | None = 11384) -> list[str]:
    rows = build_rows(data, grid_session_key=grid_key)
    return quality.check(data, rows)


def stint(driver: int, number: int, start: int, end: int) -> Stint:
    return Stint(session_key=S, driver_number=driver, stint_number=number, lap_start=start, lap_end=end)


def result(driver: int, laps: int, **flags: bool) -> SessionResult:
    return SessionResult(session_key=S, driver_number=driver, number_of_laps=laps, **flags)


def clean_race() -> SessionData:
    from pitwall_ingest.domain.f1 import GridSlot

    return race(
        laps=[lap(1, n, n * 100, 100) for n in range(1, 4)],
        stints=[stint(1, 1, 1, 3)],
        results=[result(1, 3)],
        grid=[GridSlot(session_key=11384, driver_number=1, position=1)],
    )


def test_a_clean_race_has_no_warnings() -> None:
    assert warnings_for(clean_race()) == []


async def test_the_recorded_singapore_race_has_no_warnings() -> None:
    source = FixtureSource()
    session = await source.session(S)
    meeting = await source.meeting(1296)
    assert session is not None
    assert meeting is not None
    data = SessionData(
        meeting=meeting,
        session=session,
        drivers=await source.drivers(S),
        laps=await source.laps(S),
        stints=await source.stints(S),
        pit_stops=await source.pit_stops(S),
        results=await source.session_results(S),
        grid=await source.starting_grid(11384),
    )

    assert warnings_for(data) == []


def test_missing_laps_against_the_classification_are_reported() -> None:
    data = clean_race()
    data.results = [result(1, 5)]

    assert warnings_for(data) == ["laps: fewer laps than the classification says for drivers 1 (3 of 5)"]


def test_completed_laps_outside_any_stint_are_reported() -> None:
    data = clean_race()
    data.stints = [stint(1, 1, 1, 2)]

    assert warnings_for(data) == ["stints: completed laps outside any stint for drivers 1 (1)"]


def test_a_retirement_lap_without_a_stint_is_fine() -> None:
    data = clean_race()
    data.laps.append(lap(1, 4, 400, None))

    assert warnings_for(data) == []


def test_several_stints_without_pit_stops_are_reported() -> None:
    data = clean_race()
    data.stints = [stint(1, 1, 1, 2), stint(1, 2, 3, 3)]

    assert warnings_for(data) == ["pit_stops: drivers with several stints but no pit stops: [1]"]
    data.pit_stops = [PitStop(session_key=S, driver_number=1, lap_number=2, date=data.session.date_start)]
    assert warnings_for(data) == []


def test_zero_or_negative_lap_times_are_cleared_before_writing() -> None:
    data = clean_race()
    data.laps[1] = lap(1, 2, 200, -5)
    rows = build_rows(data, grid_session_key=11384)

    warnings = quality.check(data, rows)

    assert rows.tables["laps"][1]["lap_duration"] is None
    assert warnings[0] == "laps: cleared 1 zero or negative lap times: [(1, 2)]"


def test_impossibly_fast_laps_are_reported() -> None:
    data = clean_race()
    data.laps.append(lap(1, 4, 400, 20))
    data.results = [result(1, 4)]
    data.stints = [stint(1, 1, 1, 4)]

    assert warnings_for(data) == ["laps: 1 lap times under half the median (100.0 s): [(1, 4)]"]


def test_missing_results_and_grid_are_reported_for_races() -> None:
    data = clean_race()
    data.results = []

    assert warnings_for(data, grid_key=None) == [
        "results: the source returned no classification",
        "starting_grid: no starting grid found",
    ]


def test_practice_sessions_skip_the_race_only_checks() -> None:
    data = clean_race()
    data.session = data.session.model_copy(update={"session_name": "Practice 1", "session_type": "Practice"})
    data.results = []
    data.stints = [stint(1, 1, 1, 1), stint(1, 2, 2, 3)]  # no pit stops: fine outside a race

    assert warnings_for(data, grid_key=None) == []


def test_empty_drivers_laps_or_stints_are_reported() -> None:
    no_drivers = clean_race()
    no_drivers.drivers = []
    no_laps = clean_race()
    no_laps.laps = []
    no_stints = clean_race()
    no_stints.stints = []

    assert warnings_for(no_drivers)[0].startswith("drivers: the source returned no drivers")
    assert warnings_for(no_laps) == ["laps: the source returned no laps"]
    assert "stints: the source returned no stints" in warnings_for(no_stints)


def test_stints_that_end_before_they_start_are_dropped_before_writing() -> None:
    data = clean_race()
    data.stints = [stint(1, 1, 1, 3), stint(1, 2, 3, 2)]
    rows = build_rows(data, grid_session_key=11384)

    warnings = quality.check(data, rows)

    assert [s["stint_number"] for s in rows.tables["stints"]] == [1]
    assert warnings == ["stints: dropped 1 stints that end before they start: [(1, 2, 3, 2)]"]
